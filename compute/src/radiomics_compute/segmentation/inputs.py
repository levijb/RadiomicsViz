"""One-visit discovery, selection and physical-grid validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath

import nibabel as nib
import numpy as np

from radiomics_compute._integrity import sha256_file
from radiomics_compute.config.project import ProjectConfig
from radiomics_compute.manifest.builder import (
    _Collector, _ImageInfo, _discover_sessions, _discover_subjects,
    _geometry_differences, _geometry_matches, _match_pattern, _read_image_info,
)


@dataclass(frozen=True)
class SelectedImage:
    role: str
    path: Path
    sha256: str
    selection: str


def nifti_stem(path: Path) -> str:
    for extension in (".nii.gz", ".nii"):
        if path.name.casefold().endswith(extension) and len(path.name) > len(extension):
            return path.name[:-len(extension)]
    raise ValueError(f"Expected a .nii or .nii.gz file: {path}")


def select_images(
    project: ProjectConfig, subject: str, visit: str, requested: dict[str, Path | None],
    publication: Path | None,
) -> tuple[list[SelectedImage], dict | None]:
    collect = _Collector()
    subjects = dict(_discover_subjects(project, collect))
    subject_path = subjects.get(subject)
    if subject_path is None or any(
        error.error_code == "duplicate_subject_id" and error.subject_id.casefold() == subject.casefold()
        for error in collect.errors
    ):
        raise ValueError(f"Expected exactly one configured subject with ID {subject!r}.")
    sessions = _discover_sessions(project, subject_path, subject, collect, masks_beside_images=False)
    session = next((item for item in sessions if item.session_id == visit), None)
    if session is None or any(
        error.error_code == "duplicate_session_id" and error.session_id.casefold() == visit.casefold()
        for error in collect.errors
    ):
        raise ValueError(f"Expected exactly one configured visit with ID {visit!r} for {subject!r}.")

    visit_folders = {subject_path / session.session_name}
    if project.sessions.mode == "single":
        visit_folders.add(subject_path)
    document, receipt, record_error = _read_publication(publication, subject, visit, visit_folders)
    selected = []
    for role, explicit in requested.items():
        if explicit is not None:
            path = explicit.expanduser().absolute()
            nifti_stem(path)
            selected.append(SelectedImage(role, path, sha256_file(path), "explicit"))
            continue
        matches = [modality for modality in project.modalities if modality.name.casefold() == role.casefold()]
        flag = "--t1" if role == "T1" else "--flair"
        if len(matches) != 1:
            raise ValueError(f"Expected one configured {role} modality. Select a file with {flag}.")
        collect = _Collector()
        candidates = _match_pattern(
            project.resolved_data_root, matches[0].image_pattern, session, collect, "image",
        )
        if collect.errors:
            raise ValueError(collect.errors[0].message)
        if len(candidates) == 1:
            path = candidates[0]
            nifti_stem(path)
            selected.append(SelectedImage(role, path, sha256_file(path), "configured"))
            continue
        recorded = _recorded_selection(document, publication, role, candidates)
        if recorded is not None:
            selected.append(recorded)
            continue
        choices = "\n".join(f"  {path}" for path in candidates) or "  (none)"
        note = f"\nPublication record: {record_error or 'no unique verified selection'}." if publication else ""
        raise ValueError(f"{role} matched {len(candidates)} configured paths. Select one with {flag}.\n{choices}{note}")

    if len(selected) == 2 and selected[0].path.samefile(selected[1].path):
        raise ValueError("T1 and FLAIR must be different files.")
    return selected, receipt if any(image.selection == "publication" for image in selected) else None


def _read_publication(path: Path | None, subject: str, visit: str, visit_folders: set[Path]):
    if path is None:
        return {}, None, None
    try:
        resolved = path.resolve(strict=True)
        if resolved.parent not in visit_folders:
            raise ValueError("the record must be inside the configured visit")
        raw = resolved.read_bytes()
        document = json.loads(raw)
        if not isinstance(document, dict) or (document.get("subject_id"), document.get("session")) != (subject, visit):
            raise ValueError("subject or visit does not match")
        if not isinstance(document.get("files"), list):
            raise ValueError("the files list is missing")
    except (OSError, ValueError) as exc:
        return {}, None, str(exc)
    return document, {"path": str(resolved), "sha256": sha256(raw).hexdigest()}, None


def _recorded_selection(document: dict, publication: Path | None, role: str, candidates: list[Path]):
    if not document or not candidates:
        return None
    directory = publication.resolve().parent
    roles = document.get("roles")
    decision = roles.get(role) if isinstance(roles, dict) else None
    if not isinstance(decision, dict) or decision.get("outcome") not in {"selected", "selected_fallback"}:
        return None
    selected = []
    for entry in document["files"]:
        if not isinstance(entry, dict) or entry.get("role") != role:
            continue
        if entry.get("fate") not in {"selected", "selected_derived"} or entry.get("status") == "omitted":
            continue
        if "candidate_id" in entry and entry["candidate_id"] != decision.get("candidate_id"):
            continue
        locator = entry.get("path")
        if not isinstance(locator, str):
            continue
        relative = PurePosixPath(locator.replace("\\", "/"))
        if (
            relative.is_absolute() or not relative.parts or ".." in relative.parts
            or PureWindowsPath(locator).drive or relative.parts[0].casefold() == "other"
        ):
            continue
        try:
            path = (directory / relative).resolve(strict=True)
            nifti_stem(path)
        except (OSError, ValueError):
            continue
        if path in candidates and path.is_relative_to(directory):
            selected.append((path, entry.get("source_sha256")))
    if len(selected) == 1:
        path, digest = selected[0]
        if path.is_file() and digest == sha256_file(path):
            return SelectedImage(role, path, digest, "publication")
    return None


def read_grid(path: Path, role: str) -> _ImageInfo:
    collect = _Collector()
    info = _read_image_info(path, {}, collect, "image")
    if info is None:
        raise ValueError(f"{role}: {collect.errors[0].message}")
    if info.dimension != 3 or info.components != 1:
        raise ValueError(f"{role} must be a scalar 3D NIfTI: {path}")
    image = nib.load(path)
    if len(image.shape) != 3:
        raise ValueError(f"{role} must be a scalar 3D NIfTI: {path}")
    # Check the affine that NIfTI readers may use against Compute's LPS grid.
    lps = np.diag([-1, -1, 1, 1])
    affine = lps @ image.affine
    columns = affine[:3, :3]
    spacing = np.linalg.norm(columns, axis=0)
    if not np.isfinite(affine).all() or not np.all(spacing > 0):
        raise ValueError(f"{role} has an invalid voxel-to-world affine: {path}")
    grid = _ImageInfo(path, 3, image.shape, tuple(spacing), tuple(affine[:3, 3]),
                      tuple((columns / spacing).ravel()), 1)
    require_matching_grid(info, grid, f"{role} NIfTI and Compute")
    return info


def require_matching_grid(reference: _ImageInfo, other: _ImageInfo, description: str) -> None:
    if not _geometry_matches(reference, other):
        differences = ", ".join(_geometry_differences(reference, other))
        raise ValueError(f"{description} grids differ in {differences}. Supply images on the same physical grid.")
