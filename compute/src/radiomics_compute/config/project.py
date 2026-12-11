"""Project configuration (``project.yaml``): where analysis-ready inputs are laid out.

The project file describes input discovery only. It does not hold scientific settings
(those belong to the protocol). All configured images must already be preprocessed,
co-registered with their region masks and ready for radiomics.
Loading checks the schema strictly: unknown keys, missing keys, wrong types and
inconsistent combinations are errors. Paths are not checked for existence here; that
happens when the manifest is built.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from radiomics_compute.config._common import Checker, load_yaml_mapping

PROJECT_SCHEMA_VERSION = 2
SUPPORTED_PROJECT_SCHEMA_VERSIONS = (1, 2)

SESSION_MODES = ("single", "discovered")
REGION_MODES = ("per_region_masks", "labeled_map", "connected_components")
ANALYSIS_TYPES = ("lesion", "region")

_TOP_LEVEL_KEYS = (
    "schema_version",
    "data_root",
    "output_root",
    "sessions",
    "subjects",
    "modalities",
    "regions",
    "space_id",
    "allow_nonreference_spacing",
)
_PATH_PLACEHOLDERS = ("subject", "session", "subject_id", "session_id")
_SUBJECT_REQUIRED = (("subject", "subject_id"),)
_DISCOVERED_REQUIRED = (*_SUBJECT_REQUIRED, ("session", "session_id"))


@dataclass(frozen=True)
class SessionSpec:
    """How sessions are identified.

    ``single``: one session per subject, recorded as ``default_session_id``.
    ``discovered``: session directories are found inside each subject directory with
    ``discovery_pattern`` and named by the ``session`` group of ``id_regex``.
    """

    mode: str
    default_session_id: str | None
    discovery_pattern: str | None
    id_regex: str | None


@dataclass(frozen=True)
class SubjectSpec:
    """How subject directories are found under the data root and named."""

    discovery_pattern: str
    id_regex: str


@dataclass(frozen=True)
class ModalitySpec:
    """Where one analysis-ready modality image is found for each session."""

    name: str
    image_pattern: str


@dataclass(frozen=True)
class NamedRegionSpec:
    """One named binary region mask in a version 2 project."""

    name: str
    mask_pattern: str


@dataclass(frozen=True)
class RegionSpec:
    """How region masks are supplied or materialized.

    Version 2 first distinguishes lesion analysis from named-region analysis. Lesions
    use ``per_region_masks``, ``labeled_map``, or ``connected_components``. Named regions
    use the ``region_masks`` dictionary and are read directly as binary label-1 masks.
    """

    analysis_type: str
    mode: str
    region_type: str
    mask_pattern: str | None
    id_regex: str | None
    label: int | None
    connectivity: int | None
    region_masks: tuple[NamedRegionSpec, ...] = ()

    @property
    def input_patterns(self) -> tuple[str, ...]:
        """Every configured mask path pattern used during session discovery."""
        if self.mode == "named_region_masks":
            return tuple(region.mask_pattern for region in self.region_masks)
        return (self.mask_pattern,) if self.mask_pattern is not None else ()


@dataclass(frozen=True)
class ProjectConfig:
    """A validated ``project.yaml``.

    Relative ``data_root``, ``mask_root``, and ``output_root`` values are interpreted
    relative to the directory that contains the project file (``source.parent``).
    """

    schema_version: int
    data_root: str
    output_root: str
    sessions: SessionSpec
    subjects: SubjectSpec
    modalities: tuple[ModalitySpec, ...]
    regions: RegionSpec
    space_id: str
    allow_nonreference_spacing: bool
    source: Path | None = None
    mask_root: str | None = None

    @property
    def resolved_data_root(self) -> Path:
        return self._resolve_root(self.data_root)

    @property
    def resolved_mask_root(self) -> Path:
        """Return the effective root for configured input masks."""
        return self._resolve_root(self.mask_root or self.data_root)

    @property
    def resolved_output_root(self) -> Path:
        return self._resolve_root(self.output_root)

    def _resolve_root(self, value: str) -> Path:
        path = Path(value).expanduser()
        if path.is_absolute():
            return path.resolve()
        if self.source is None:
            raise ValueError("a relative root requires the project file path")
        return (self.source.resolve().parent / path).resolve()


def load_project_config(path: str | Path) -> ProjectConfig:
    """Load and validate a project file.

    Raises:
        ConfigError: Listing every problem found in the file.
    """
    path = Path(path)
    return parse_project_config(load_yaml_mapping(path), source=path)


def parse_project_config(data: dict[str, Any], source: Path | None = None) -> ProjectConfig:
    """Validate an already-parsed project mapping.

    Raises:
        ConfigError: Listing every problem found in ``data``.
    """
    check = Checker()
    check.keys(data, "", required=_TOP_LEVEL_KEYS, optional=("mask_root",))

    schema_version = None
    if "schema_version" in data:
        schema_version = check.integer(data["schema_version"], "schema_version")
        if schema_version is not None and schema_version not in SUPPORTED_PROJECT_SCHEMA_VERSIONS:
            check.add(
                "schema_version",
                f"unsupported version {schema_version} (this release reads versions 1 and 2)",
            )
            schema_version = None

    data_root = check.string(data["data_root"], "data_root") if "data_root" in data else None
    mask_root = check.string(data.get("mask_root"), "mask_root", optional=True)
    output_root = check.string(data["output_root"], "output_root") if "output_root" in data else None
    space_id = check.identifier(data["space_id"], "space_id") if "space_id" in data else None
    allow_nonreference = (
        check.boolean(data["allow_nonreference_spacing"], "allow_nonreference_spacing")
        if "allow_nonreference_spacing" in data
        else None
    )

    sessions = _parse_sessions(check, data["sessions"]) if "sessions" in data else None
    subjects = _parse_subjects(check, data["subjects"]) if "subjects" in data else None
    session_required = sessions is not None and sessions.mode == "discovered"
    modalities = (
        _parse_modalities(check, data["modalities"], session_required) if "modalities" in data else None
    )
    regions = (
        _parse_regions(check, data["regions"], session_required, schema_version)
        if "regions" in data
        else None
    )

    check.raise_if_errors(str(source) if source is not None else "project configuration")
    return ProjectConfig(
        schema_version=schema_version,
        data_root=data_root,
        output_root=output_root,
        sessions=sessions,
        subjects=subjects,
        modalities=modalities,
        regions=regions,
        space_id=space_id,
        allow_nonreference_spacing=allow_nonreference,
        source=source,
        mask_root=mask_root,
    )


def _parse_sessions(check: Checker, value: Any) -> SessionSpec | None:
    section = check.mapping(value, "sessions")
    if section is None:
        return None
    check.keys(
        section,
        "sessions",
        required=("mode",),
        optional=("default_session_id", "discovery_pattern", "id_regex"),
    )
    mode = check.choice(section.get("mode"), "sessions.mode", SESSION_MODES) if "mode" in section else None
    default_id = section.get("default_session_id")
    pattern = section.get("discovery_pattern")
    id_regex = section.get("id_regex")

    if mode == "single":
        default_id = check.identifier(default_id, "sessions.default_session_id")
        for key, current in (("discovery_pattern", pattern), ("id_regex", id_regex)):
            if current is not None:
                check.add(f"sessions.{key}", "must be null when sessions.mode is 'single'")
        pattern = id_regex = None
    elif mode == "discovered":
        if default_id is not None:
            check.add("sessions.default_session_id", "must be null when sessions.mode is 'discovered'")
        default_id = None
        pattern = check.string(pattern, "sessions.discovery_pattern")
        id_regex = check.regex(id_regex, "sessions.id_regex", group="session")
    else:
        return None
    return SessionSpec(mode=mode, default_session_id=default_id, discovery_pattern=pattern, id_regex=id_regex)


def _parse_subjects(check: Checker, value: Any) -> SubjectSpec | None:
    section = check.mapping(value, "subjects")
    if section is None:
        return None
    check.keys(section, "subjects", required=("discovery_pattern", "id_regex"))
    pattern = check.string(section.get("discovery_pattern"), "subjects.discovery_pattern")
    id_regex = check.regex(section.get("id_regex"), "subjects.id_regex", group="subject")
    if pattern is None or id_regex is None:
        return None
    return SubjectSpec(discovery_pattern=pattern, id_regex=id_regex)


def _parse_modalities(check: Checker, value: Any, session_required: bool) -> tuple[ModalitySpec, ...] | None:
    section = check.mapping(value, "modalities")
    if section is None:
        return None
    if not section:
        check.add("modalities", "at least one modality is required")
        return None
    required_placeholders = _DISCOVERED_REQUIRED if session_required else _SUBJECT_REQUIRED

    parsed: list[ModalitySpec] = []
    for name, entry in section.items():
        where = f"modalities.{name}"
        modality = check.identifier(name, where)
        body = check.mapping(entry, where)
        if body is None or modality is None:
            continue
        check.keys(body, where, required=("image_pattern",))
        image = check.path_template(
            body.get("image_pattern"),
            f"{where}.image_pattern",
            allowed=_PATH_PLACEHOLDERS,
            required=required_placeholders,
        )
        if image is None:
            continue
        parsed.append(ModalitySpec(name=modality, image_pattern=image))
    if len(parsed) != len(section):
        return None
    return tuple(parsed)


def _parse_regions(
    check: Checker,
    value: Any,
    session_required: bool,
    schema_version: int | None,
) -> RegionSpec | None:
    if schema_version == 1:
        return _parse_regions_v1(check, value, session_required)
    return _parse_regions_v2(check, value, session_required)


def _parse_regions_v2(check: Checker, value: Any, session_required: bool) -> RegionSpec | None:
    section = check.mapping(value, "regions")
    if section is None:
        return None
    check.keys(
        section,
        "regions",
        required=("analysis_type",),
        optional=("lesion", "region_masks"),
    )
    analysis_type = (
        check.choice(section["analysis_type"], "regions.analysis_type", ANALYSIS_TYPES)
        if "analysis_type" in section
        else None
    )
    if analysis_type == "lesion":
        if "region_masks" in section:
            check.add(
                "regions.region_masks",
                "must be omitted when regions.analysis_type is 'lesion'",
            )
        if "lesion" not in section:
            check.add("regions.lesion", "required when regions.analysis_type is 'lesion'")
            return None
        return _parse_lesion_regions(check, section["lesion"], session_required)
    if analysis_type == "region":
        if "lesion" in section:
            check.add(
                "regions.lesion",
                "must be omitted when regions.analysis_type is 'region'",
            )
        if "region_masks" not in section:
            check.add("regions.region_masks", "required when regions.analysis_type is 'region'")
            return None
        return _parse_named_regions(check, section["region_masks"], session_required)
    return None


def _parse_named_regions(
    check: Checker,
    value: Any,
    session_required: bool,
) -> RegionSpec | None:
    section = check.mapping(value, "regions.region_masks")
    if section is None:
        return None
    if not section:
        check.add("regions.region_masks", "at least one named region is required")
        return None
    required_placeholders = _DISCOVERED_REQUIRED if session_required else _SUBJECT_REQUIRED
    parsed: list[NamedRegionSpec] = []
    names: dict[str, str] = {}
    for raw_name, raw_pattern in section.items():
        where = f"regions.region_masks.{raw_name}"
        name = check.identifier(raw_name, where)
        pattern = check.path_template(
            raw_pattern,
            where,
            allowed=_PATH_PLACEHOLDERS,
            required=required_placeholders,
        )
        if name is None or pattern is None:
            continue
        key = name.casefold()
        if key in names:
            check.add(where, f"aliases region name {names[key]!r} on a case-insensitive filesystem")
            continue
        names[key] = name
        parsed.append(NamedRegionSpec(name=name, mask_pattern=pattern))
    if len(parsed) != len(section):
        return None
    return RegionSpec(
        analysis_type="region",
        mode="named_region_masks",
        region_type="region",
        mask_pattern=None,
        id_regex=None,
        label=1,
        connectivity=None,
        region_masks=tuple(parsed),
    )


def _parse_lesion_regions(
    check: Checker,
    value: Any,
    session_required: bool,
) -> RegionSpec | None:
    section = check.mapping(value, "regions.lesion")
    if section is None:
        return None
    return _parse_lesion_body(
        check,
        section,
        session_required,
        path="regions.lesion",
        region_type="lesion",
        analysis_type="lesion",
    )


def _parse_regions_v1(check: Checker, value: Any, session_required: bool) -> RegionSpec | None:
    section = check.mapping(value, "regions")
    if section is None:
        return None
    return _parse_lesion_body(
        check,
        section,
        session_required,
        path="regions",
        region_type=None,
        analysis_type=None,
    )


def _parse_lesion_body(
    check: Checker,
    section: dict[str, Any],
    session_required: bool,
    *,
    path: str,
    region_type: str | None,
    analysis_type: str | None,
) -> RegionSpec | None:
    legacy = region_type is None
    check.keys(
        section,
        path,
        required=(
            ("mode", "region_type", "mask_pattern", "id_regex", "label")
            if legacy
            else ("mode", "mask_pattern", "id_regex", "label")
        ),
        optional=("connectivity",),
    )
    mode = (
        check.choice(section["mode"], f"{path}.mode", REGION_MODES)
        if "mode" in section
        else None
    )
    if legacy:
        region_type = (
            check.identifier(section["region_type"], f"{path}.region_type")
            if "region_type" in section
            else None
        )
        analysis_type = "lesion" if region_type == "lesion" else "region"
    mask = (
        check.path_template(
            section["mask_pattern"],
            f"{path}.mask_pattern",
            allowed=_PATH_PLACEHOLDERS,
            required=_DISCOVERED_REQUIRED if session_required else _SUBJECT_REQUIRED,
        )
        if "mask_pattern" in section
        else None
    )
    raw_regex = section.get("id_regex")
    raw_label = section.get("label")
    raw_connectivity = section.get("connectivity")
    id_regex: str | None = None
    label: int | None = None
    connectivity: int | None = None

    if mode == "per_region_masks":
        id_regex = check.regex(raw_regex, f"{path}.id_regex", group="region")
        label = check.integer(raw_label, f"{path}.label", minimum=1)
        if raw_connectivity is not None:
            check.add(
                f"{path}.connectivity",
                f"must be null or omitted when {path}.mode is 'per_region_masks'",
            )
    elif mode == "labeled_map":
        if raw_regex is not None:
            check.add(f"{path}.id_regex", f"must be null when {path}.mode is 'labeled_map'")
        if raw_label is not None:
            check.add(f"{path}.label", f"must be null when {path}.mode is 'labeled_map'")
        if raw_connectivity is not None:
            check.add(f"{path}.connectivity", f"must be null when {path}.mode is 'labeled_map'")
    elif mode == "connected_components":
        if raw_regex is not None:
            check.add(
                f"{path}.id_regex",
                f"must be null when {path}.mode is 'connected_components'",
            )
        label = check.integer(raw_label, f"{path}.label", minimum=1)
        connectivity = check.integer(raw_connectivity, f"{path}.connectivity")
        if connectivity is not None and connectivity not in (6, 26):
            check.add(f"{path}.connectivity", "must be either 6 or 26")
            connectivity = None

    if None in (mode, region_type, mask):
        return None
    if mode == "per_region_masks" and None in (id_regex, label):
        return None
    if mode == "connected_components" and None in (label, connectivity):
        return None
    return RegionSpec(
        analysis_type=analysis_type,
        mode=mode,
        region_type=region_type,
        mask_pattern=mask,
        id_regex=id_regex,
        label=label,
        connectivity=connectivity,
    )
