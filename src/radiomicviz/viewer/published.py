"""Browse the visit manifests written by MRI DICOM Pipeline's publisher."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ._volumes import is_nifti
from .catalog import CatalogError


ROLE_LABELS = {"T1_POST": "Postcontrast T1 (T1_POST)"}
ROLE_ID = re.compile(r"[A-Za-z0-9_-]+")
SELECTIONS = {"selected", "selected_fallback", "kept_all"}
PUBLISHED_FATES = {"selected", "selected_derived", "kept", "companion"}
NO_SELECTION = {
    "missing": "no matching scan",
    "no_eligible_candidate": "no eligible scan",
    "review_required": "publisher review required",
    "excluded": "excluded by the publisher",
}
# Windows device names, matched as PurePath.is_reserved() matched them before Python 3.15 removed it.
RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    port + digit for port in ("COM", "LPT") for digit in "123456789\xb9\xb2\xb3"})


@dataclass(frozen=True)
class PublishedImage:
    path: Path
    title: str


def _inside(path: Path, directory: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved.is_relative_to(directory) else None


def _visits(root: Path, *, bids: bool):
    container = root if bids else _inside(root / "Subjects", root)
    if container is None or not container.is_dir():
        return []
    result = []
    for subject in sorted(container.iterdir()):
        if subject.name.startswith(".") or (bids and not (subject.name.startswith("sub-") and subject.name[4:])):
            continue
        if _inside(subject, root) is None or not subject.is_dir():
            continue
        visits = []
        for visit in sorted(subject.iterdir()):
            if visit.name.startswith(".") or (bids and not (visit.name.startswith("ses-") and visit.name[4:])):
                continue
            directory = _inside(visit, root)
            if directory is None or not directory.is_dir():
                continue
            manifest = directory / (".selection.json" if bids else "selection.json")
            label = visit.name[4:] if bids else visit.name
            visits.append((label, directory, manifest))
        if visits:
            result.append((subject.name[4:] if bids else subject.name, visits))
    return result


def _has_manifests(subjects) -> bool:
    return any(_contained_file(manifest, directory) for _, visits in subjects for _, directory, manifest in visits)


def _contained_file(path: Path, directory: Path) -> bool:
    resolved = _inside(path, directory)
    return resolved is not None and resolved.is_file()


def _reserved(part: str) -> bool:
    return part.partition(".")[0].partition(":")[0].rstrip(" ").upper() in RESERVED_NAMES


def _relative_path(value: str) -> PurePosixPath | None:
    path = PurePosixPath(value.replace("\\", "/"))
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or any(":" in part or "\0" in part or _reserved(part) for part in path.parts)):
        return None
    return path


def _outcomes(roles):
    if not isinstance(roles, dict):
        return {}
    return {role: decision["outcome"] for role, decision in roles.items()
            if ROLE_ID.fullmatch(role) and isinstance(decision, dict) and isinstance(decision.get("outcome"), str)}


class DatasetCatalog:
    """A snapshot of the publication tree. Images are opened lazily by opaque ID."""

    def __init__(self, dataset: Path, *, blind: bool = False) -> None:
        self.images: dict[str, PublishedImage] = {}
        self.subjects: list[dict] = []
        try:
            root = Path(dataset).resolve(strict=True)
            default, bids = _visits(root, bids=False), _visits(root, bids=True)
        except (OSError, RuntimeError, ValueError):
            raise CatalogError("Cannot read the dataset directory. Check the path and permissions.") from None
        has_default, has_bids = _has_manifests(default), _has_manifests(bids)
        if has_default and has_bids:
            raise CatalogError("The dataset matches both publication layouts. Point --dataset at a root "
                               "containing only one layout.")
        if not (has_default or has_bids):
            reports = ("selection.csv", "selection_volumes.csv", "selection_run.json", ".bids_export.json")
            hint = ""
            if any(_contained_file(root / name, root) for name in reports):
                hint = ("This may be report-only output. Publish the visits with MRI DICOM Pipeline select --publish, "
                        "then open the publication root. ")
            raise CatalogError(hint + "No visit publication manifests found. Point --dataset at the root containing "
                               "Subjects/<subject>/<visit>/selection.json or "
                               "sub-<subject>/ses-<visit>/.selection.json.")
        for subject_number, (label, visits) in enumerate(bids if has_bids else default, start=1):
            subject = {"id": secrets.token_hex(8), "label": f"S{subject_number:03d}" if blind else label, "visits": []}
            for visit_number, (label, directory, manifest) in enumerate(visits, start=1):
                images, messages = self._read_visit(directory, manifest, blind=blind)
                subject["visits"].append({"id": secrets.token_hex(8), "label": f"V{visit_number:02d}" if blind else label,
                                          "images": images, "messages": messages})
            self.subjects.append(subject)

    def _read_visit(self, directory: Path, manifest: Path, *, blind: bool):
        try:
            safe_manifest = _inside(manifest, directory)
            if safe_manifest is None:
                return [], ["The visit manifest points outside the visit folder."]
            document = json.loads(safe_manifest.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return [], ["The visit publication manifest is missing. Check the published folder or republish this visit."]
        except (OSError, ValueError):
            return [], ["The visit publication manifest cannot be read. Check or republish this visit."]
        if not isinstance(document, dict) or not isinstance(document.get("files"), list):
            return [], ["The visit manifest needs a files list. Check or republish this visit."]

        images, messages = [], []
        selected_roles = set()
        outcomes = _outcomes(document.get("roles"))
        seen = set()
        for entry in document["files"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                messages.append("A file entry has no published path.")
                continue
            locator = entry["path"]
            if not is_nifti(Path(locator)) or locator in seen or entry.get("status") == "omitted":
                continue
            seen.add(locator)
            role = entry.get("role")
            if not isinstance(role, str) or not ROLE_ID.fullmatch(role):
                role = "UNCLASSIFIED"
            fate = entry.get("fate")
            relative = _relative_path(locator)
            other = ((relative is not None and relative.parts[0].casefold() == "other")
                     or (isinstance(fate, str) and fate not in PUBLISHED_FATES)
                     or outcomes.get(role) in NO_SELECTION)
            label = ROLE_LABELS.get(role, role)
            if other:
                label = f"OTHER · {label}"
            elif outcomes.get(role) == "selected_fallback":
                label += " (selected fallback)"
            detail = f"Image {len(images) + 1}" if blind else str(relative) if relative else "invalid path"
            title = f"{label} · {detail}"
            path = _inside(directory / relative, directory) if relative else None
            available = path is not None and path.is_file()
            if path is None:
                messages.append(f"{label} has an unsafe path. Published image paths must stay inside the visit folder.")
            elif not available:
                messages.append(f"{title} is missing from the published folder.")
            image_id = secrets.token_hex(8)
            images.append({"id": image_id, "label": title + ("" if available else " (unavailable)"),
                           "available": available})
            if available:
                self.images[image_id] = PublishedImage(path, title)
                if not other:
                    selected_roles.add(role)

        for role, outcome in sorted(outcomes.items()):
            label = ROLE_LABELS.get(role, role)
            if role in selected_roles:
                continue
            if outcome in SELECTIONS:
                messages.append(f"{label} has no available selected image in this visit.")
            elif role in {"T1", "T1_POST", "FLAIR"} and outcome in NO_SELECTION:
                messages.append(f"{label} has no selected image ({NO_SELECTION[outcome]}).")
        if not any(image["available"] for image in images):
            messages.append("No published NIfTI images are available in this visit.")
        return images, list(dict.fromkeys(messages))
