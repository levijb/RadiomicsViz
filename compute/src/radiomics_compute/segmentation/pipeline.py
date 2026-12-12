"""Run SAMSEG in isolation and publish an immutable, one-visit mask project."""

from __future__ import annotations

import glob
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path

import nibabel as nib
import numpy as np
import yaml

from radiomics_compute._integrity import file_fingerprint, fingerprint_matches, sha256_file
from radiomics_compute.config._common import load_yaml_mapping
from radiomics_compute.config.project import ProjectConfig, parse_project_config
from radiomics_compute.manifest.builder import _safe_identifier, _spacing_is_reference
from radiomics_compute.policy import MINIMUM_REGION_VOXELS
from radiomics_compute.segmentation.backend import backend_environment, preflight
from radiomics_compute.segmentation.inputs import (
    SelectedImage, nifti_stem, read_grid, require_matching_grid, select_images,
)
from radiomics_compute.segmentation.registration import (
    REGISTRATION_RECORD_TYPE, register_flair, registration_identity,
)


_MASK_MAX_CORNER_DRIFT_MM = 0.01
_MASK_MAX_AXIS_DISPLACEMENT_VOXELS = 0.01
_REGISTRATION_IMAGE_HASHES = ("fixed_t1", "registered_flair", "moving_flair")


@dataclass(frozen=True)
class SamsegResult:
    directory: Path
    extraction_project: Path | None
    warnings: list[str]
    reused: bool = False


def run_samseg(
    project: ProjectConfig, *, subject: str, visit: str, mode: str, lesion: bool,
    t1: Path | None, flair: Path | None, measure_flair: bool, aligned: bool,
    publication_record: Path | None, registration_record: Path | None,
    executable: str, output_root: Path | None, roi: tuple[str, ...], seed: int, threads: int,
    coregister: bool = False,
) -> SamsegResult:
    root = (output_root or (project.resolved_output_root / "samseg")).expanduser().resolve()
    _check_output_directory(root, project)
    paired = mode == "t1-flair"
    if coregister and aligned:
        raise ValueError("--coregister and --aligned are mutually exclusive.")
    if coregister and (not paired or registration_record is not None):
        raise ValueError("--coregister requires --mode t1-flair. Supply --registration-record with --aligned.")
    if flair is not None and not (paired or measure_flair):
        raise ValueError("--flair requires --mode t1-flair or --measure-flair.")
    if paired or measure_flair:
        if not (aligned or coregister):
            raise ValueError(
                "Confirm prior anatomical T1/FLAIR co-registration with --aligned, "
                "or use --coregister for paired segmentation. "
                "Matching headers alone cannot establish anatomical alignment."
            )
    elif aligned or registration_record:
        raise ValueError("Registration options require paired segmentation or --measure-flair.")
    roles = {"T1": t1}
    if paired or measure_flair:
        roles["FLAIR"] = flair
    images, publication = select_images(project, subject, visit, roles, publication_record)
    registration, record_verification = _registration_record(registration_record, images)
    segmentation_images = images if paired else images[:1]
    backend = preflight(executable, lesion)
    mappings = _label_mapping(roi, backend.pop("labels"))
    options = {
        "mode": mode, "pallidum_separate": paired, "coregister": False, "threads": threads,
        "lesion": lesion, "seed": seed if lesion else None,
        "lesion_settings": {
            "mask_pattern": [0, 1], "threshold": 0.3, "samples": 50, "burnin": 50,
            "pseudo_samples": [500, 500], "rho": 50, "mask_structure": "Cortex", "shape_model": True,
        } if lesion else None,
    }
    identity = {
        "schema_version": 1, "subject": subject, "visit": visit,
        "inputs": [{"role": image.role, "path": str(image.path), "sha256": image.sha256} for image in images],
        "segmentation_roles": [image.role for image in segmentation_images],
        "backend": backend, "options": options, "label_mapping": mappings,
        "alignment": {"confirmed": aligned, "registration": registration},
        "extraction": {
            "space_id": project.space_id, "allow_nonreference_spacing": project.allow_nonreference_spacing,
        },
    }
    if coregister:
        identity["alignment"]["rigid"] = registration_identity()
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode("utf-8")).hexdigest()
    scope = root / subject / visit / digest
    if scope.resolve() != scope:
        raise ValueError("Choose a SAMSEG output scope without redirected subject, visit or digest directories.")
    name = "SAMSEG_" + "_".join(identity["segmentation_roles"]) + "__"
    name += "__".join(nifti_stem(image.path) for image in segmentation_images)
    if not lesion:
        name += "_no_lesion"
    destination = scope / name
    _check_output_directory(destination, project)
    image_files = {image.role: Path("images", subject, visit, image.role, image.path.name) for image in images}
    source_files = image_files.copy()
    registration_files = {}
    if coregister:
        flair_name = image_files["FLAIR"].name
        source_files["FLAIR"] = Path("registration", "original-flair", flair_name)
        image_files["FLAIR"] = image_files["FLAIR"].with_name(nifti_stem(image_files["FLAIR"]) + ".nii.gz")
        registration_files = {
            "fixed_t1": image_files["T1"], "moving_flair": source_files["FLAIR"],
            "registered_flair": image_files["FLAIR"], "transform": Path("registration/t1-to-flair.tfm"),
            "coverage_mask": Path("registration/flair-coverage.nii.gz"),
        }
    mask_files = {name: Path("masks", subject, visit, f"{name}.nii.gz") for name in mappings}
    required_files = {
        "seg.mgz", "samseg.log",
        *(path.as_posix() for path in image_files.values()), *(path.as_posix() for path in mask_files.values()),
        *(path.as_posix() for path in registration_files.values()),
    }
    if destination.exists() or destination.is_symlink():
        return _reuse_run(destination, identity, required_files, registration_files, image_files["T1"])

    scope.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".samseg-", dir=scope) as private:
        stage = Path(private) / name
        stage.mkdir(mode=0o700)
        input_info = _snapshot_images(
            stage, destination, images, source_files, project.allow_nonreference_spacing, coregister,
        )
        rigid = None
        coverage = None
        if coregister:
            rigid = register_flair(
                *(stage / registration_files[key]
                  for key in ("fixed_t1", "moving_flair", "registered_flair", "transform", "coverage_mask")),
            )
            rigid["files"] = {key: path.as_posix() for key, path in registration_files.items()}
            input_info[1] = _describe_image(
                stage, destination, images[1], image_files["FLAIR"], rigid["sha256"]["registered_flair"],
            )
            require_matching_grid(input_info[0][0], input_info[1][0], "T1 and registered FLAIR")
            coverage = np.asanyarray(nib.load(stage / registration_files["coverage_mask"]).dataobj)
        native = Path(private) / "native"
        argv = [
            backend["executable"], "--input", *(str(stage / image_files[image.role]) for image in segmentation_images),
            "--output", str(native), "--threads", str(threads),
        ]
        if not lesion:
            argv.extend(("--atlas", backend["atlas"]["path"]))
        if paired:
            argv.append("--pallidum-separate")
        if lesion:
            argv.extend(("--lesion", "--lesion-mask-pattern", "0", "1", "--random-seed", str(seed)))
        if sha256_file(Path(argv[0])) != backend["executable_sha256"]:
            raise ValueError("SAMSEG executable changed after preflight.")
        start = time.monotonic()
        with (stage / "samseg.log").open("w", encoding="utf-8") as log:
            result = subprocess.run(argv, cwd=private, env=backend_environment(), stdout=log, stderr=subprocess.STDOUT)
        elapsed = time.monotonic() - start
        if result.returncode or not (native / "seg.mgz").is_file():
            tail = _log_tail(stage / "samseg.log")
            raise ValueError(f"SAMSEG did not produce seg.mgz (exit {result.returncode}).\n{tail}")
        (native / "seg.mgz").rename(stage / "seg.mgz")
        masks, label_geometry = _write_masks(stage, destination, mappings, mask_files, input_info, coverage)
        for image in images:
            if sha256_file(stage / source_files[image.role]) != image.sha256 or sha256_file(image.path) != image.sha256:
                raise ValueError(f"The selected {image.role} changed during SAMSEG. Rerun with stable inputs.")
        if rigid is not None and any(
            sha256_file(stage / path) != rigid["sha256"][key] for key, path in registration_files.items()
        ):
            raise ValueError("A registration artifact changed during SAMSEG. Rerun with stable inputs.")
        extraction = _extraction_plan(masks)
        project_name = extraction["project"]
        files = required_files
        if project_name:
            _write_project(stage, subject, visit, project, image_files,
                           {name: mask_files[name] for name in extraction["regions"]})
            files = required_files | {project_name}
        warnings = [
            f"{name}: atlas label {mask['label_id']} ({mask['label_name']}) has "
            f"{mask['voxel_count']} voxels. Mask retained. Extraction requires at least {MINIMUM_REGION_VOXELS}."
            for name, mask in masks.items() if name not in extraction["regions"]
        ]
        record = {
            "run_identity": digest, "identity": identity, "publication": publication,
            "inputs": [details for _, details in input_info], "arguments": argv,
            "runtime_seconds": elapsed, "masks": masks, "warnings": warnings, "extraction": extraction,
            "label_geometry": label_geometry,
            "artifacts": {key: file_fingerprint(stage / key, recorded_path=destination / key)
                          for key in sorted(files)},
        }
        if rigid is not None:
            record["registration"] = rigid
        if record_verification is not None:
            record["registration_record_verification"] = record_verification
        (stage / "samseg.json").write_text(json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        if destination.exists() or destination.is_symlink():
            return _reuse_run(destination, identity, required_files, registration_files, image_files["T1"])
        try:
            stage.rename(destination)
        except OSError:
            if not (destination.exists() or destination.is_symlink()):
                raise
            return _reuse_run(destination, identity, required_files, registration_files, image_files["T1"])
    return SamsegResult(destination, destination / project_name if project_name else None, warnings)


def _check_output_directory(path: Path, project: ProjectConfig) -> None:
    for name, root in (("data_root", project.resolved_data_root), ("mask_root", project.resolved_mask_root)):
        if path.is_relative_to(root):
            raise ValueError(f"Choose a SAMSEG output directory outside the source {name}.")


def _registration_record(path: Path | None, images: list[SelectedImage]) -> tuple[dict | None, str | None]:
    if path is None:
        return None, None
    raw = path.read_bytes()
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("The registration record must be a JSON object.")
    provenance = {"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(), "record": record}
    evidence = record if _is_compute_registration(record) else record.get("registration")
    if not _is_compute_registration(evidence):
        if "run_identity" in record and "identity" in record:
            raise ValueError("Incomplete Compute registration record. The SAMSEG receipt has no rigid registration.")
        return provenance, "operator_statement"

    hashes = evidence.get("sha256")
    for key in _REGISTRATION_IMAGE_HASHES:
        digest = hashes.get(key) if isinstance(hashes, dict) else None
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
            raise ValueError(f"Incomplete Compute registration record. Expected a valid sha256.{key}.")
    by_role = {image.role: image.sha256 for image in images}
    for role, key in (("T1", "fixed_t1"), ("FLAIR", "registered_flair")):
        if hashes[key].lower() != by_role[role]:
            raise ValueError(f"Registration record SHA-256 mismatch for selected {role} (sha256.{key}).")
    return provenance, "hash_verified"


def _is_compute_registration(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    settings = record.get("settings")
    hashes = record.get("sha256")
    return (
        record.get("record_type") == REGISTRATION_RECORD_TYPE
        or (isinstance(hashes, dict) and any(key in hashes for key in _REGISTRATION_IMAGE_HASHES))
        or "registered_fixed_fov_coverage" in record
        or (isinstance(settings, dict) and settings.get("method") == "SimpleITK Euler3D rigid")
    )


def _label_mapping(roi: tuple[str, ...], labels: dict[str, int]) -> dict[str, dict]:
    by_id = {label_id: name for name, label_id in labels.items()}
    by_name = {name.casefold(): name for name in labels}
    names = set()
    mapping = {}
    for entry in roi:
        name, separator, label = entry.partition("=")
        if not separator or not label or not _safe_identifier(name):
            raise ValueError(f"Invalid ROI {entry!r}. Use --roi NAME=ATLAS_LABEL or --roi NAME=LABEL_ID.")
        if name.casefold() in names:
            raise ValueError(f"Duplicate ROI name: {name!r}")
        names.add(name.casefold())
        label_name = by_id.get(int(label)) if re.fullmatch(r"[0-9]+", label) else by_name.get(label.casefold())
        if label_name is None:
            raise ValueError(f"Unknown label {label!r} in the effective SAMSEG atlas (ROI {name!r}).")
        mapping[name] = {"label_id": labels[label_name], "label_name": label_name}
    return dict(sorted(mapping.items()))


def _snapshot_images(
    stage: Path, destination: Path, images: list[SelectedImage], files: dict,
    allow_spacing: bool, coregister: bool,
):
    result = []
    for image in images:
        path = stage / files[image.role]
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(image.path, path)
        if sha256_file(path) != image.sha256:
            raise ValueError(f"The selected {image.role} changed during copying. Rerun with stable inputs.")
        grid, details = _describe_image(stage, destination, image, files[image.role], image.sha256)
        is_registration_source = coregister and image.role == "FLAIR"
        if not (allow_spacing or is_registration_source or _spacing_is_reference(grid.spacing)):
            raise ValueError(
                f"{image.role} spacing is outside Compute's 1 mm reference spacing. "
                "Use a reference grid or set allow_nonreference_spacing: true in the input project."
            )
        result.append((grid, details))
    if len(result) == 2 and not coregister:
        require_matching_grid(result[0][0], result[1][0], "T1 and FLAIR")
    return result


def _describe_image(stage: Path, destination: Path, image: SelectedImage, file: Path, sha256: str):
    path = stage / file
    grid = read_grid(path, image.role)
    geometry = asdict(grid)
    del geometry["path"]
    return grid, {
        "role": image.role, "selection": image.selection, "selected_path": str(image.path),
        "staged_path": str(path), "geometry_lps": geometry,
        "fingerprint": file_fingerprint(path, recorded_path=destination / file, sha256=sha256),
    }


def _write_masks(
    stage: Path, destination: Path, mappings: dict, files: dict, input_info: list, coverage: np.ndarray | None,
) -> tuple[dict, dict]:
    segmentation = nib.load(stage / "seg.mgz")
    values = np.asanyarray(segmentation.dataobj)
    if values.ndim != 3 or not np.issubdtype(values.dtype, np.integer):
        raise ValueError("SAMSEG seg.mgz must contain a scalar 3D integer label map.")
    affine, label_geometry = _mask_affine(segmentation, input_info[0][0].path)
    masks = {}
    for name, mapping in mappings.items():
        voxels = (values == mapping["label_id"]).astype(np.uint8)
        count = int(np.count_nonzero(voxels))
        path = stage / files[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        image = nib.Nifti1Image(voxels, affine)
        image.set_qform(affine, code=1)
        image.set_sform(affine, code=1)
        image.header.set_xyzt_units(xyz="mm")
        nib.save(image, path)
        grid = read_grid(path, f"ROI {name}")
        for reference, details in input_info:
            require_matching_grid(reference, grid, f"{details['role']} and ROI {name}")
        masks[name] = {
            **mapping, "voxel_count": count,
            "fingerprint": file_fingerprint(path, recorded_path=destination / files[name]),
        }
        if coverage is not None:
            covered = int(np.count_nonzero(voxels & coverage))
            if count >= MINIMUM_REGION_VOXELS and covered != count:
                raise ValueError(f"Registered FLAIR covers {covered} of {count} voxels in ROI {name!r}.")
            masks[name]["registered_flair_covered_voxels"] = covered
    return masks, label_geometry


def _mask_affine(segmentation: nib.MGHImage, fixed_path: Path) -> tuple[np.ndarray, dict]:
    fixed = nib.load(fixed_path)
    if segmentation.shape != fixed.shape:
        raise ValueError(f"SAMSEG seg.mgz shape {segmentation.shape} differs from the T1 shape {fixed.shape}.")
    # SAMSEG writes its labels in the first input's voxel array. Its MGZ writer
    # can round the orientation and center, producing a tiny world-coordinate drift.
    corners = np.array(list(product(*[(0, size - 1) for size in fixed.shape])))
    native = nib.affines.apply_affine(segmentation.affine, corners)
    reference = nib.affines.apply_affine(fixed.affine, corners)
    distances = np.linalg.norm(native - reference, axis=1)
    delta_voxels = nib.affines.apply_affine(np.linalg.inv(fixed.affine), native) - corners
    drift = float(distances.max())
    displacement = float(np.max(np.abs(delta_voxels)))
    if not (drift <= _MASK_MAX_CORNER_DRIFT_MM and displacement <= _MASK_MAX_AXIS_DISPLACEMENT_VOXELS):
        raise ValueError(
            f"SAMSEG seg.mgz grid differs from T1: maximum corner drift {drift:.6f} mm "
            f"(limit {_MASK_MAX_CORNER_DRIFT_MM:g} mm), maximum per-axis displacement "
            f"{displacement:.6f} voxel (limit {_MASK_MAX_AXIS_DISPLACEMENT_VOXELS:g} voxel)."
        )
    return fixed.affine, {
        "mask_grid": "T1", "max_corner_drift_mm": drift, "max_axis_displacement_voxels": displacement,
    }


def _write_project(stage: Path, subject: str, visit: str, project: ProjectConfig, images: dict, masks: dict) -> None:
    def literal(name: str) -> str:
        return glob.escape(name).replace("{", "{{").replace("}", "}}")

    document = {
        "schema_version": 2, "data_root": "images", "mask_root": "masks", "output_root": "extraction",
        "subjects": {"discovery_pattern": literal(subject), "id_regex": f"^(?P<subject>{re.escape(subject)})$"},
        "sessions": {
            "mode": "discovered", "discovery_pattern": literal(visit),
            "id_regex": f"^(?P<session>{re.escape(visit)})$",
        },
        "modalities": {role: {"image_pattern": f"{{subject_id}}/{{session_id}}/{role}/{literal(path.name)}"}
                       for role, path in images.items()},
        "regions": {
            "analysis_type": "region",
            "region_masks": {name: f"{{subject_id}}/{{session_id}}/{literal(path.name)}" for name, path in masks.items()},
        },
        "space_id": project.space_id, "allow_nonreference_spacing": project.allow_nonreference_spacing,
    }
    path = stage / "project.yaml"
    parse_project_config(document, source=path)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _extraction_plan(masks: dict) -> dict:
    regions = []
    for name, mask in masks.items():
        count = mask["voxel_count"]
        if type(count) is not int or count < 0:
            raise ValueError(f"Invalid recorded voxel count for {name!r}.")
        if count >= MINIMUM_REGION_VOXELS:
            regions.append(name)
    return {"project": "project.yaml" if regions else None, "regions": sorted(regions)}


def _reuse_run(
    directory: Path, identity: dict, required_files: set[str], registration_files: dict[str, Path],
    fixed_file: Path,
) -> SamsegResult:
    try:
        complete = directory / "samseg.json"
        record = json.loads(complete.read_text(encoding="utf-8"))
        artifacts = record["artifacts"]
        input_roles = [entry["role"] for entry in record["inputs"]]
        masks = record["masks"]
        extraction = _extraction_plan(masks)
        legacy = "extraction" not in record
        project_name = extraction["project"]
        files = required_files | {"project.yaml"} if legacy or project_name else required_files
        if (
            directory.is_symlink() or complete.is_symlink() or record["identity"] != identity
            or record["run_identity"] != directory.parent.name or artifacts.keys() != files
            or input_roles != [entry["role"] for entry in identity["inputs"]]
            or masks.keys() != identity["label_mapping"].keys()
            or (not legacy and record["extraction"] != extraction)
            or not isinstance(record["warnings"], list)
            or not all(
                (directory / name).resolve().is_relative_to(directory.resolve())
                and fingerprint_matches(artifacts[name], directory / name)
                for name in files
            )
        ):
            raise ValueError("identity or artifact fingerprints do not match")
        _mask_affine(nib.load(directory / "seg.mgz"), directory / fixed_file)
        if registration_files:
            rigid = record["registration"]
            expected = {key: path.as_posix() for key, path in registration_files.items()}
            if (
                rigid["settings"] != identity["alignment"]["rigid"] or rigid["files"] != expected
                or rigid["sha256"] != {key: artifacts[file]["sha256"] for key, file in expected.items()}
            ):
                raise ValueError("registration provenance or artifact fingerprints do not match")
        extraction_project = directory / project_name if project_name else None
        if legacy and extraction_project is not None and len(extraction["regions"]) != len(masks):
            extraction_project = _legacy_extraction_project(extraction_project, extraction["regions"])
        return SamsegResult(directory, extraction_project, record["warnings"], reused=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError(
            f"Cannot verify existing SAMSEG result at {directory}. Move it aside before retrying. {exc}"
        ) from exc


def _legacy_extraction_project(original: Path, names: list[str]) -> Path:
    document = load_yaml_mapping(original)
    regions = document["regions"]["region_masks"]
    document["regions"]["region_masks"] = {name: regions[name] for name in names}
    destination = original.with_name("project.extractable.yaml")
    parse_project_config(document, source=destination)
    text = yaml.safe_dump(document, sort_keys=False)
    if destination.is_symlink() or (destination.exists() and destination.read_text(encoding="utf-8") != text):
        raise ValueError(f"Existing derived extraction project differs from verified run: {destination}")
    if not destination.exists():
        # Concurrent readers derive identical bytes from the same verified project.
        with tempfile.TemporaryDirectory(prefix=".extractable-", dir=original.parent) as staging:
            pending = Path(staging) / destination.name
            pending.write_text(text, encoding="utf-8")
            pending.replace(destination)
    return destination


def _log_tail(path: Path) -> str:
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 4000))
        return stream.read().decode("utf-8", errors="replace").strip()
