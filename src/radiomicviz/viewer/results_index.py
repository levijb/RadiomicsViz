"""Read version 1 results metadata and resolve paths and selectors within a bundle."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from flask import Response, jsonify, request, send_file

from ._frames import FrameStore, frame_metadata, frame_number
from ._tables import RowLookupError
from ._volumes import VolumeError
from .catalog import CatalogError, stable_id
from .inputs import _inspect_source, overlaps
from .zones import ZONE_KEY, ZoneBinding, ZoneScope

_VOLUMES = {"image", "mask", "labels", "map"}
_REPORTS = {"recorded_qc", "summary", "provenance"}
_UNAVAILABLE = {"not recorded", "producer integrity mismatch", "recorded artifact unreadable",
                "recorded table invalid"}
_ROW_DIAGNOSTICS = {
    "different_habitat": "The recorded measurements belong to a different habitat completion.",
    "unverified_feature_row": "The recorded row could not be verified against the displayed habitat.",
}
_MAX_RECORD = 16 * 1024 * 1024


class ResultsIndexError(CatalogError):
    """The index is structurally invalid."""


class TableChoiceRequired(RowLookupError):
    """The click matches selectors in more than one declared table."""


def _require(condition, message):
    if not condition:
        raise ResultsIndexError("Results index: " + message)


def _object(value, field):
    _require(isinstance(value, dict), f"{field} must be an object.")
    return value


def _list(value, field):
    _require(isinstance(value, list), f"{field} must be an array.")
    return value


def _text(value, field):
    _require(isinstance(value, str) and bool(value.strip()), f"{field} must be a nonempty string.")
    return value


def _relative(value):
    value = _text(value, "artifact path")
    _require(not any(char in value for char in "\\:\0") and
             all(part not in ("", ".", "..") for part in value.split("/")),
             "artifact paths must be contained relative paths using forward slashes.")
    return value


def _contained(root, relative):
    try:
        path = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError):
        raise ResultsIndexError("Results index: artifact path cannot be resolved.") from None
    _require(path.is_relative_to(root), "artifact path resolves outside the bundle.")
    return path


@dataclass(frozen=True)
class Artifact:
    id: str
    role: str
    relative: str | None
    sources: tuple[str, ...]
    fields: dict
    labels: dict[str, str]
    bindings: tuple[ZoneBinding, ...]
    row_diagnostics: dict[tuple[str, str], dict]

    @property
    def frames(self):
        return self.fields.get("frames", 1)

    @property
    def frame_source(self):
        if mapping := self.fields.get("frame_map"):
            return mapping["source"]
        return self.sources[0] if len(self.sources) == 1 else None

    def display_name(self, scrub_text):
        if "name" in self.fields:
            return scrub_text(self.fields["name"])
        return self.fields.get("modality") or scrub_text(self.id)


def _artifacts(records, root):
    result = {}
    for fields in _list(records, "artifacts"):
        fields = _object(fields, "artifact")
        aid = _text(fields.get("id"), "artifact id")
        role = _text(fields.get("role"), "artifact role")
        for field in ("name", "modality", "method", "variant"):
            if field in fields:
                _text(fields[field], "artifact " + field)
        _require(aid not in result, "duplicate artifact ID within its scope.")
        relative = None
        has_path, has_external = "path" in fields, "external" in fields
        _require(not (has_path and has_external), "an artifact cannot have both path and external.")
        if role in _VOLUMES | _REPORTS | {"table"}:
            observation = fields.get("export_observation")
            _require(has_path or has_external or
                     isinstance(observation, str) and observation in _UNAVAILABLE,
                     "a known artifact role requires a locator or an unavailability diagnostic.")
        if has_path:
            relative = _relative(fields["path"])
            _contained(root, relative)
        if has_external:
            locator = _object(fields["external"], "external locator")
            _text(locator.get("root"), "external root")
            _relative(locator.get("path"))
        _require(not ("source" in fields and "sources" in fields), "use source or sources for an artifact.")
        sources = [fields["source"]] if "source" in fields else _list(fields.get("sources", []), "sources")
        sources = tuple(_text(source, "source ID") for source in sources)
        _require(len(set(sources)) == len(sources), "duplicate source reference.")
        labels, bindings = {}, []
        if role in _VOLUMES:
            _text(fields.get("space"), "volume space")
            frames = fields.get("frames", 1)
            _require(type(frames) is int and frames > 0, "frames must be a positive integer.")
        if role == "image":
            _text(fields.get("modality"), "image modality")
        if role == "labels":
            labels = _object(fields.get("labels", {}), "labels")
            _require(all(re.fullmatch(r"-?(0|[1-9][0-9]*)", key) and isinstance(value, str)
                         for key, value in labels.items()), "labels must map integer strings to names.")
            for item in _list(fields.get("zone_bindings", []), "zone_bindings"):
                item = _object(item, "zone binding")
                label = item.get("mask_label_value")
                _require(type(label) is int and label != 0, "a zone binding needs a nonzero integer label.")
                zone = _text(item.get("zone_id"), "zone ID")
                bindings.append(ZoneBinding(label, zone, labels.get(str(label), f"Label {label}")))
            if bindings:
                _text(fields.get("method"), "label method")
                _text(fields.get("variant"), "label variant")
        diagnostics = {}
        bound_zones = {binding.zone_id for binding in bindings}
        for issue in _list(fields.get("row_diagnostics", []), "row diagnostics"):
            issue = _object(issue, "row diagnostic")
            zone = _text(issue.get("zone_id"), "diagnostic zone")
            modality = _text(issue.get("modality"), "diagnostic modality")
            reason = _text(issue.get("reason"), "diagnostic reason")
            key = zone, modality
            _require(zone in bound_zones and key not in diagnostics and reason in _ROW_DIAGNOSTICS,
                     "row diagnostic needs a unique bound zone, modality and supported reason.")
            for name in ("recorded_status", "recorded_reason"):
                _require(isinstance(issue.get(name, ""), str), "diagnostic recorded QC must be text.")
            diagnostics[key] = issue
        result[aid] = Artifact(aid, role, relative, sources, fields, labels, tuple(bindings), diagnostics)
    return result


def _check_sources(artifacts):
    pending = {aid: set(artifact.sources) for aid, artifact in artifacts.items()}
    _require(all(deps <= artifacts.keys() for deps in pending.values()), "dangling artifact reference.")
    try:
        TopologicalSorter(pending).prepare()
    except CycleError:
        raise ResultsIndexError("Results index: cyclic artifact references.") from None
    for artifact in artifacts.values():
        if "frame_map" not in artifact.fields:
            continue
        mapping = _object(artifact.fields["frame_map"], "frame map")
        driver = _text(mapping.get("source"), "frame map source")
        _require(driver in artifact.sources and artifacts[driver].role == "image",
                 "frame map driver must be a declared source image.")
        frames = _list(mapping.get("overlay_frame_by_source_frame"), "frame mapping")
        _require(len(frames) == artifacts[driver].frames and
                 all(item is None or type(item) is int and 0 <= item < artifact.frames for item in frames),
                 "frame mapping length or indices do not match declared frames.")


@dataclass(frozen=True)
class Selector:
    table: Artifact
    source: str
    key: dict[str, str]

    def read(self, index, tables, generation):
        if (availability := index.availability(self.table)) != "present":
            raise RowLookupError(f"The recorded table is unavailable ({availability}).")
        path = index.path(self.table)
        table = tables.get(path, generation=generation) if path is not None else None
        if table is None:
            raise RowLookupError("The recorded table is unavailable.")
        return table.exact_row(tuple(self.key), tuple(self.key.values()))


@dataclass(frozen=True)
class Region:
    key: tuple[str, str, str]
    artifacts: dict[str, Artifact]
    selectors: tuple[Selector, ...]

    def zone_selectors(self, artifact, key):
        return (item for item in self.selectors if item.source == artifact.id and
                all(item.key.get(name) == value for name, value in key.items()))


@lru_cache(maxsize=1)
def _index_signature():
    """Read the discriminator from the same schema shipped to result producers."""
    schema = Path(__file__).with_name("results-v1.schema.json")
    if not schema.is_file():  # Source tree or editable install
        schema = Path(__file__).resolve().parents[3] / "contract" / schema.name
    properties = json.loads(schema.read_text(encoding="utf-8"))["properties"]
    return properties["format"]["const"], properties["version"]["const"]


class ResultsIndex:
    def __init__(self, path: Path, *, source_roots=None):
        self.root = (path if path.is_dir() else path.parent).resolve()
        self.source_roots = {name: Path(directory).resolve() for name, directory in (source_roots or {}).items()}
        self.reconnected = {}
        _require(path.is_dir() or path.name == "results.json", "expected a results folder or results.json.")
        index = _contained(self.root, "results.json")
        try:
            _require(index.stat().st_size <= _MAX_RECORD, "index exceeds the size limit.")
            data = json.loads(index.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            if isinstance(exc, ResultsIndexError):
                raise
            raise ResultsIndexError("Results index: cannot read results.json as JSON.") from None
        data = _object(data, "index")
        format_id, version = _index_signature()
        _require(data.get("format") == format_id and type(data.get("version")) is int and
                 data["version"] == version, "unsupported format or version.")
        run = _object(data.get("run"), "run")
        self.run = {key: _text(run.get(key), "run " + key) for key in ("id", "producer", "producer_version")}
        protocol = _object(run.get("protocol"), "protocol")
        self.run["protocol"] = {key: _text(protocol.get(key), "protocol " + key) for key in ("id", "version")}
        if "sha256" in protocol:
            digest = _text(protocol["sha256"], "protocol SHA-256")
            _require(re.fullmatch("[0-9a-f]{64}", digest), "invalid protocol SHA-256.")
            self.run["protocol"]["sha256"] = digest
        self.artifacts = _artifacts(data.get("artifacts", []), self.root)
        _check_sources(self.artifacts)
        row_keys = {}
        for artifact in self.artifacts.values():
            if artifact.role == "table":
                fields = tuple(_text(value, "row_key column") for value in _list(
                    artifact.fields.get("row_key"), "row_key"))
                _require(bool(fields) and len(set(fields)) == len(fields), "row_key must contain unique columns.")
                row_keys[artifact.id] = fields
        self.regions = {}
        for value in _list(data.get("regions"), "regions"):
            entry = _object(value, "region")
            key = tuple(_text(entry.get(field), field) for field in ("subject", "session", "roi"))
            rid = stable_id(*key, length=24)
            _require(rid not in self.regions, "duplicate subject/session/ROI.")
            artifacts = _artifacts(entry.get("artifacts"), self.root)
            _check_sources(artifacts)
            selectors = []
            for item in _list(entry.get("table_rows", []), "table_rows"):
                item = _object(item, "table selector")
                table = _text(item.get("table"), "selector table")
                source = _text(item.get("source"), "selector source")
                _require(table in row_keys and source in artifacts, "table selector has an unknown table or source.")
                columns = row_keys[table]
                values = _list(item.get("key"), "selector key")
                _require(len(values) == len(columns) and all(isinstance(value, str) for value in values),
                         "selector key must supply one string per key column.")
                by_name = dict(zip(columns, values))
                _require(tuple(by_name.get(field) for field in ZONE_KEY[:3]) == key,
                         "table selector key does not belong to its region.")
                if artifacts[source].bindings:
                    _require(set(ZONE_KEY) <= by_name.keys(), "a zone table needs every zone key column.")
                selectors.append(Selector(self.artifacts[table], source, by_name))
            self.regions[rid] = Region(key, artifacts, tuple(selectors))

    def path(self, artifact):
        if artifact.relative is not None:
            return _contained(self.root, artifact.relative)
        if (path := self.reconnected.get(id(artifact))) is not None:
            return path
        locator = artifact.fields.get("external")
        if locator and (root := self.source_roots.get(locator["root"])) is not None:
            return _contained(root, locator["path"])
        return None

    def availability(self, artifact):
        if artifact.role not in _VOLUMES | _REPORTS | {"table"}:
            return "unsupported role"
        observation = artifact.fields.get("export_observation")
        if isinstance(observation, str) and observation in _UNAVAILABLE:
            return observation
        external = artifact.fields.get("external")
        if external:
            if (issue := self.source_evidence(artifact)) is not None:
                return issue
            if id(artifact) not in self.reconnected and external["root"] not in self.source_roots:
                return "external root unbound"
        try:
            path = self.path(artifact)
        except ResultsIndexError:
            return "path outside declared root"
        if path is None or not path.is_file():
            return "missing"
        expected = artifact.fields.get("producer_fingerprint")
        if isinstance(expected, dict) and not _matches_source(path, expected):
            return "source integrity mismatch" if artifact.role == "image" else "producer integrity mismatch"
        snapshot = artifact.fields.get("export_fingerprint")
        if not isinstance(expected, dict) and isinstance(snapshot, dict) and not _matches_source(path, snapshot):
            return "export snapshot integrity mismatch"
        return "present"

    @staticmethod
    def source_evidence(artifact):
        if artifact.fields.get("fingerprint_state") == "conflict":
            return "producer fingerprint conflict"
        expected = artifact.fields.get("producer_fingerprint")
        digest = expected.get("sha256") if isinstance(expected, dict) else None
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return "producer fingerprint unavailable"
        return None

    def reconnect(self, artifact, value):
        if (issue := self.source_evidence(artifact)) is not None:
            return issue
        if not isinstance(value, str) or not Path(value).is_absolute():
            return "Enter an absolute path on the viewer host."
        try:
            source = Path(value).resolve(strict=True)
            if not source.is_file():
                return "missing"
            if not _matches_source(source, artifact.fields["producer_fingerprint"]):
                return "source integrity mismatch"
            _inspect_artifact(artifact, source)
        except FileNotFoundError:
            return "missing"
        except (OSError, RuntimeError, ValueError):
            return "source unreadable"
        except VolumeError as error:
            return error.message
        self.reconnected[id(artifact)] = source
        return "present"


def _matches_source(path, expected):
    try:
        if "size_bytes" in expected and path.stat().st_size != expected["size_bytes"]:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == expected.get("sha256")
    except OSError:
        return False


def _inspect_artifact(artifact, path):
    grid, revision = _inspect_source(path)
    if artifact.frames != grid.frames:
        raise VolumeError("frame", "Declared frame count differs from the NIfTI header.")
    return grid, revision


def _public_integrity(artifact, scrub):
    fields = artifact.fields
    result = {}
    for key in ("producer_fingerprint", "export_fingerprint"):
        if isinstance(fields.get(key), dict):
            result[key] = {name: fields[key][name] for name in ("sha256", "size_bytes") if name in fields[key]}
    if fields.get("fingerprint_state") in ("conflict", "unavailable"):
        result["fingerprint_state"] = fields["fingerprint_state"]
    if isinstance(fields.get("export_observation"), str):
        result["export_observation"] = scrub(fields["export_observation"])
    for key, attributes in (("producer_claims", ("sha256", "size_bytes")), ("producer_issues", ("reason",))):
        if isinstance(fields.get(key), list):
            records = []
            for item in fields[key]:
                if isinstance(item, dict) and isinstance(item.get("record"), str):
                    public = {name: item[name] for name in attributes if name in item}
                    if "reason" in public:
                        public["reason"] = scrub(public["reason"])
                    records.append({**public, "record": scrub(item["record"])})
            result[key] = records
    return result


def _indexed_text_scrubber(regions, visible_keys):
    """Build a scrubber for free text containing recorded region identifiers."""
    role_index = {"subject": 0, "session": 1, "roi": 2, "region": 2}
    scoped_aliases = {region.key: visible_keys[rid] for rid, region in regions.items()}
    replacements = {}
    aliases_by_role = ({}, {}, {})
    for rid in sorted(regions):
        for slot, (original, alias) in enumerate(zip(regions[rid].key, visible_keys[rid])):
            replacements.setdefault(original, alias)
            aliases_by_role[slot].setdefault(original, alias)

    # Consider letters and digits part of a token. Allow separators such as
    # underscores in paths, while keeping T1 and 017 intact when the ID is 1.
    start, end = r"(?<![^\W_])", r"(?![^\W_])"
    identifiers = "|".join(map(re.escape, sorted(replacements, key=len, reverse=True)))
    token = re.compile(rf"{start}(?:{identifiers}){end}")
    scope = re.compile(start + r"[ \t]*/[ \t]*".join([f"({identifiers})"] * 3) + end)
    tagged = re.compile(
        rf"{start}(?i:(subject|session|roi|region)(?:[ _]id)?)"
        rf"(?:[ \t]*[:=#][ \t]*|[ \t]+)[\"']?({identifiers})(?![^\W_]|\.\d)"
    )

    def scrub_for(rid=None):
        key = regions[rid].key if rid is not None else None
        aliases = visible_keys[rid] if rid is not None else ()
        local = dict(zip(key, aliases)) if key is not None else {}

        def scrub(value):
            text = str(value)
            # A bare number is ambiguous in prose. Replace it only in a
            # recorded subject/session/ROI path or after an explicit ID label.
            references = {}
            for match in tagged.finditer(text):
                role, identifier = match.groups()
                slot = role_index[role.lower()]
                alias = aliases[slot] if key and key[slot] == identifier else aliases_by_role[slot].get(identifier)
                if alias is not None:
                    references[match.span(2)] = alias
            for match in scope.finditer(text):
                region_aliases = scoped_aliases.get(match.groups())
                if region_aliases is not None:
                    for group, alias in enumerate(region_aliases, start=1):
                        references[match.span(group)] = alias

            def replace(match):
                identifier = match[0]
                if match.span() in references:
                    return references[match.span()]
                return identifier if identifier.isdecimal() else local.get(identifier, replacements[identifier])

            return token.sub(replace, text)

        return scrub

    return scrub_for


def register_results(app, index, volumes, tables, *, blind, cache_mb):
    """Expose only declared, region-scoped artifact IDs through the shared server."""
    frames = FrameStore(cache_mb)
    generation = 0
    cache_lock = threading.Lock()

    def cache_generation():
        with cache_lock:
            return generation
    visible_keys = {
        rid: tuple("R-" + stable_id(*region.key[:i])[:6] for i in (1, 2, 3)) if blind else region.key
        for rid, region in index.regions.items()
    }
    scrub_for = _indexed_text_scrubber(index.regions, visible_keys) if blind and index.regions else lambda _rid=None: str

    region_layers = {
        rid: {stable_id(rid, artifact.id): artifact for artifact in region.artifacts.values()}
        for rid, region in index.regions.items()
    }
    run_artifacts = {stable_id("run", item.id): item for item in index.artifacts.values()}

    def inspect(artifact):
        return _inspect_artifact(artifact, index.path(artifact))

    def paired_source(background, expected=None):
        try:
            grid, revision = inspect(background)
        except VolumeError as error:
            raise VolumeError("source_unavailable", error.message) from error
        if expected is not None and expected != revision:
            raise VolumeError("source_unavailable", "Source geometry changed. Refresh files before viewing this frame.")
        return grid, revision

    def paired_frame(rid, artifact, grid, background_id):
        background = region_layers[rid].get(background_id)
        if (background is None or background.role != "image" or
                artifact.fields["space"] != background.fields["space"] or
                (artifact.sources and background.id not in artifact.sources)):
            raise VolumeError("space", "The layer has no common declared space with this image.")
        availability = index.availability(background)
        if availability != "present":
            raise VolumeError("source_unavailable", availability)
        other, revision = paired_source(background, request.args.get("source_revision"))
        if (grid.series or other.series) and background.id not in artifact.sources:
            raise VolumeError("space", "The overlay has no declared source image for this sequence.")
        if grid.units != other.units or not overlaps(grid, other):
            raise VolumeError("space", "The layer has incompatible units or disjoint physical extents.")
        source_frame = frame_number(request.args.get("source_frame"), other.frames)
        mapping = artifact.fields.get("frame_map")
        frame = 0
        if mapping and mapping["source"] == background.id:
            frame = mapping["overlay_frame_by_source_frame"][source_frame]
            if frame is None:
                raise VolumeError("frame", "No overlay for this frame.")
        elif grid.series or mapping:
            raise VolumeError("frame", "No declared frame correspondence. Inspect this layer independently.")
        return background, revision, source_frame, frame

    def describe(lid, artifact, rid=None):
        scrub = scrub_for(rid)
        selectors = index.regions[rid].selectors if rid is not None else ()
        modalities = {item.key["modality"] for item in selectors
                      if item.source == artifact.id and "modality" in item.key}
        modalities.update(modality for _, modality in artifact.row_diagnostics)
        scientific_fields = {field: artifact.fields.get(field) for field in ("modality", "method", "variant")}
        availability = index.availability(artifact)
        frame_info = {}
        if artifact.role in _VOLUMES:
            frame_info = {"frames": artifact.frames, "sources": [stable_id(rid, source) for source in artifact.sources]}
            if availability == "present":
                try:
                    path = index.path(artifact)
                    grid, revision = _inspect_artifact(artifact, path)
                    frame_info.update(frame_metadata(grid.series), revision=revision)
                    if artifact.role == "image" and not blind:
                        frame_info["filename"] = path.name
                except VolumeError as error:
                    availability = error.message
            if mapping := artifact.fields.get("frame_map"):
                frame_info["frame_map"] = {
                    "source": stable_id(rid, mapping["source"]),
                    "overlay_frame_by_source_frame": mapping["overlay_frame_by_source_frame"],
                }
        return {
            "id": lid, "name": artifact.display_name(scrub),
            "role": artifact.role if artifact.role in _VOLUMES | _REPORTS | {"table"} else scrub(artifact.role),
            **scientific_fields, **frame_info, "availability": availability,
            # Opaque: the page only needs to know whether two layers declare the same space.
            "space": stable_id("space", artifact.fields["space"]) if "space" in artifact.fields else None,
            "reconnectable": artifact.role == "image" and "external" in artifact.fields,
            **_public_integrity(artifact, scrub),
            "labels": {label: scrub(name) for label, name in artifact.labels.items()},
            "bindings": [binding.public(scrub) for binding in artifact.bindings],
            "measurement_modalities": [{"id": modality, "name": modality} for modality in sorted(modalities)],
        }

    @app.route("/api/results", methods=["GET", "POST"])
    def results():
        nonlocal generation
        if request.method == "POST":
            with cache_lock:
                generation += 1
                volumes.invalidate(generation)
                tables.invalidate(generation)
                frames.invalidate(generation)
        scrub = scrub_for()
        run = {**index.run, "id": scrub(index.run["id"]), "producer": scrub(index.run["producer"])}
        protocol = index.run["protocol"]
        run["protocol"] = {**protocol, "id": scrub(protocol["id"])}
        return jsonify(run=run, artifacts=[
            describe(lid, artifact) for lid, artifact in run_artifacts.items()
        ], regions=[
            {"id": rid, "key": visible_keys[rid], "layers": [
                describe(lid, artifact, rid) for lid, artifact in layers.items()
            ]}
            for rid, layers in region_layers.items()
        ])

    @app.get("/api/results/<rid>/layer/<lid>")
    def result_layer(rid, lid):
        requested_generation = cache_generation()
        artifact = region_layers.get(rid, {}).get(lid)
        if artifact is None or artifact.role not in _VOLUMES:
            return jsonify(message="Unknown volume artifact."), 404
        availability = index.availability(artifact)
        if availability != "present":
            return jsonify(message=availability), 404
        path = index.path(artifact)
        grid, revision = inspect(artifact)
        if request.args.get("revision", revision) != revision:
            raise VolumeError("changed", "File geometry changed. Refresh files before viewing this frame.")
        frame = frame_number(request.args.get("frame"), grid.frames)
        background_id = request.args.get("background")
        background = None
        background_revision = None
        if background_id:
            background, background_revision, _, frame = paired_frame(rid, artifact, grid, background_id)

        def validate():
            if inspect(artifact)[1] != revision:
                raise VolumeError("changed", "File geometry changed. Refresh files before viewing this frame.")
            if background:
                paired_source(background, background_revision)

        if grid.series:
            return frames.response(path, lid, grid.series, frame,
                                   discrete=artifact.role in {"mask", "labels"}, validate=validate,
                                   generation=requested_generation, client=request.environ.get("werkzeug.socket"))
        kind, payload, _ = volumes.layer(path, expected_geometry=grid.geometry, label_map=artifact.role == "labels",
                                         mask=artifact.role == "mask", generation=requested_generation)
        validate()
        return send_file(payload, mimetype="application/octet-stream", conditional=False) if kind == "file" else (
            Response(payload, mimetype="application/octet-stream")
        )

    @app.post("/api/results/<rid>/layer/<lid>/reconnect")
    def reconnect(rid, lid):
        artifact = region_layers.get(rid, {}).get(lid)
        if artifact is None or artifact.role != "image" or "external" not in artifact.fields:
            return jsonify(message="Unknown external image artifact."), 404
        body = request.get_json(silent=True)
        value = body.get("path") if isinstance(body, dict) else None
        status = index.reconnect(artifact, value)
        return jsonify(message=status), 200 if status == "present" else 422

    @app.get("/api/results/<rid>/layer/<lid>/zone")
    def result_zone(rid, lid):
        requested_generation = cache_generation()
        artifact = region_layers.get(rid, {}).get(lid)
        if artifact is None or artifact.role != "labels" or index.availability(artifact) != "present":
            return jsonify(message="The selected label layer is unavailable."), 404
        region = index.regions[rid]
        scrub = scrub_for(rid)
        modality = request.args.get("modality")
        requested_table = request.args.get("table")
        background_id = request.args.get("background")
        scope = ZoneScope(region.key, artifact.fields.get("method", ""), artifact.fields.get("variant", ""),
                          artifact.bindings)
        context = {}
        selected_source_frame = None

        def lookup(key):
            nonlocal selected_source_frame
            frame_key = None
            if background_id and request.args.get("source_frame") is not None:
                grid, _ = inspect(artifact)
                source, _, source_frame, _ = paired_frame(rid, artifact, grid, background_id)
                if source.id == artifact.frame_source:
                    frame_key = str(source_frame)
            matches = {}
            requires_frame = False
            for selector in region.zone_selectors(artifact, key):
                recorded_frame = selector.key.get("source_frame")
                if recorded_frame is not None and recorded_frame != frame_key:
                    requires_frame = True
                    continue
                matches.setdefault(stable_id("run", selector.table.id), []).append(selector)
            if not matches:
                if requires_frame and frame_key is None:
                    raise RowLookupError("Frame-specific rows require the declared source image and frame.")
                issue = artifact.row_diagnostics.get((key["zone_id"], key["modality"]))
                if issue is not None:
                    if "recorded_status" in issue:
                        context["historical_qc"] = {"status": issue["recorded_status"],
                                                    "reason": scrub(issue.get("recorded_reason", ""))}
                    raise RowLookupError(_ROW_DIAGNOSTICS[issue["reason"]])
                raise RowLookupError("No recorded row selector matches the selected key.")
            names = {tid: selectors[0].table.display_name(scrub) for tid, selectors in matches.items()}
            choices = {}
            for tid, name in sorted(names.items(), key=lambda item: (item[1], item[0])):
                label = f"{name} ({tid})" if list(names.values()).count(name) > 1 else name
                choices[tid] = {"id": tid, "name": label}
            context["tables"] = list(choices.values())
            if requested_table is None and len(choices) > 1:
                raise TableChoiceRequired("Choose a table for the selected zone.")
            selected = requested_table if requested_table is not None else next(iter(choices))
            if selected not in matches:
                raise RowLookupError("The selected table has no recorded row selector for this key.")
            selectors = matches[selected]
            context["table"] = {**choices[selected], **_public_integrity(selectors[0].table, scrub)}
            if len(selectors) != 1:
                raise RowLookupError("Multiple recorded row selectors match the selected key in this table.")
            selector = selectors[0]
            selected_source_frame = selector.key.get("source_frame")
            return selector.read(index, tables, requested_generation)

        try:
            selection = scope.select(request.args.get("label"), modality, lookup,
                                     visible_region=visible_keys[rid], scrub_text=scrub)
            if selected_source_frame is not None:
                selection["identity"]["source_frame"] = selected_source_frame
            return jsonify(**selection, **context)
        except TableChoiceRequired as error:
            return jsonify(message=str(error), **context), 409
        except (RowLookupError, ResultsIndexError) as error:
            return jsonify(message=scrub(error), **context), 422

    @app.get("/api/results/report/<rid>/<lid>")
    def result_report(rid, lid):
        records = run_artifacts if rid == "run" else region_layers.get(rid, {})
        artifact = records.get(lid)
        if blind or artifact is None or artifact.role not in _REPORTS or index.availability(artifact) != "present":
            return jsonify(message="Recorded report is unavailable."), 404
        path = index.path(artifact)
        try:
            if path.stat().st_size <= _MAX_RECORD:
                return jsonify(text=path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            pass
        return jsonify(message="Recorded report cannot be read or exceeds the size limit."), 422
