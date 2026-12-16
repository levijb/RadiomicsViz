"""Frozen November layout and synthetic 3D landmarks, independent of both packages."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import struct
from pathlib import Path

import nibabel as nib
import numpy as np
import SimpleITK as sitk

SHAPE = (12, 12, 12)
ROI_FEATURES = ("original_shape_Elongation", "original_firstorder_Mean")
KEYS = [("sub-001", "ses-01", "lesion_001"), ("sub-001", "ses-01", "lesion_002"),
        ("sub-002", "ses-01", "lesion_001")]
STAGES = ("whole", "voxelwise", "habitats", "habitat_features")
REPORT = "Amber kestrel: synthetic November report 731."
PARTIAL_REASON = "Zone 2 had insufficient finite voxels."


def write_volume(path: Path, array: np.ndarray, *, spacing=(1.0, 1.0, 1.0),
                 origin=(0.0, 0.0, 0.0), direction=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = sitk.GetImageFromArray(array)
    image.SetSpacing(tuple(float(value) for value in spacing))
    image.SetOrigin(tuple(float(value) for value in origin))
    if direction is not None:
        image.SetDirection(tuple(float(value) for value in direction))
    sitk.WriteImage(image, str(path))
    return path


def texture(seed: int) -> np.ndarray:
    z, y, x = np.indices(SHAPE, dtype=np.float32)
    rng = np.random.default_rng(seed)
    return (20 * x + 7 * np.sin(y) + 3 * z + rng.normal(0, 1, SHAPE)).astype(np.float32) + 50


def block_mask(corner: tuple[int, int, int], count: int) -> np.ndarray:
    mask = np.zeros(SHAPE, dtype=np.uint8)
    coordinates = np.argwhere(np.ones((4, 4, 4), dtype=bool))[:count] + np.asarray(corner)
    mask[tuple(coordinates.T)] = 1
    return mask


def snapshot_tree(*roots: Path) -> dict[str, tuple[int, int, str]]:
    """Every file and directory entry below the roots: (size, mtime_ns, sha256)."""
    result = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir"
            result[str(path)] = (stat.st_size if path.is_file() else 0, stat.st_mtime_ns, digest)
    return result


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_handmade_manifest(root, keys, *, modalities=("FLAIR", "T1")):
    data = root / "data"
    manifest = root / "output/manifest/regions_manifest.csv"
    rows = []
    # Keep identifiers out of paths: some tests deliberately use unsafe identifiers.
    images = {mod: write_volume(data / f"{mod}.nii.gz", texture(i))
              for i, mod in enumerate(modalities)}
    for index, (subject, session, region) in enumerate(keys):
        mask = write_volume(data / f"roi-{index}.nii.gz", block_mask((4, 4, 4), 64))
        for modality, image in images.items():
            row = dict(subject_id=subject, session_id=session, region_id=region,
                       region_type="lesion", modality=modality, label=1, space_id="native")
            for kind, path in (("image", image), ("mask", mask)):
                row[kind + "_path"] = str(path)
                row[kind + "_size_bytes"] = path.stat().st_size
                row[kind + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            rows.append(row)
    write_csv(manifest, rows)
    write_json(manifest.with_name("run_metadata.json"), {
        "stage": "manifest", "status": "complete", "data_root": str(data),
        "output_root": str(manifest.parent.parent), "reference_status": "reference-compatible",
    })
    return manifest


def region_path(manifest, key):
    subject, session, region = key
    return manifest.parent.parent / "subjects" / subject / "sessions" / session / "regions" / region


def write_stages(manifest, stages, *, reference="reference-compatible"):
    """Write fixed examples of the November records without calling a producer."""
    root = manifest.parent.parent
    whole_rows, zones = [], []
    with manifest.open(encoding="utf-8", newline="") as handle:
        entries = list(csv.DictReader(handle))
    for index, row in enumerate(entries):
        identity = {key: row[key] for key in ("subject_id", "session_id", "region_id", "modality")}
        region = region_path(manifest, list(identity.values())[:3])
        mod = row["modality"]
        marker = dict(status="complete", reference_status=reference, mask_voxels=64)
        if "whole" in stages:
            write_json(region / "radiomics/whole/b32" / mod / "completion.json", marker)
            whole_rows.append({**identity, "error": "", ROI_FEATURES[0]: 0.5, ROI_FEATURES[1]: index + 12.5})
        if "voxelwise" in stages:
            target = region / "radiomics/voxelwise/b32" / mod
            write_json(target / "completion.json", {**marker, "map_names": [ROI_FEATURES[1]]})
            write_volume(target / (ROI_FEATURES[1] + ".nrrd"), texture(3)[4:8, 4:8, 4:8], origin=(4, 4, 4))
        if "habitats" in stages and mod == "T1":
            write_json(region / "habitats/reference/b32/completion.json", marker)
            for method in ("fixed_k2/b32", "adaptive_k1to3/b32", "geometric_1mm"):
                for name in ("mask.nii.gz", "mask_source_grid.nii.gz"):
                    write_volume(region / "habitats" / method / name, block_mask((4, 4, 4), 64))
        if "habitat_features" in stages:
            write_json(region / "habitat_features/fixed_k2/b32" / mod / "completion.json", marker)
            zones.append({**identity, "method": "fixed_k2", "zone_id": "0", "zone_status": "complete",
                          "zone_name": "peripheral_habitat", "source_zone_voxels": 32, ROI_FEATURES[1]: 14})
    if whole_rows:
        write_csv(root / "tables/whole/b32/whole_region.csv", whole_rows)
    if zones:
        write_csv(root / "tables/habitat_features/b32/habitat_features.csv", zones)
    for stage in stages:
        write_json(root / "qc" / f"{stage}_b32_run_metadata.json",
                   dict(status="complete", protocol_id="synthetic-protocol", protocol_version="1"))


def build_tree(root, stages=STAGES):
    manifest = write_handmade_manifest(root, KEYS)
    write_stages(manifest, stages)
    return manifest, manifest.parent.parent


def build_combined_tree(root):
    manifest, output = build_tree(root, ("whole",))
    directory = output / "materialized_regions/sub-001/ses-01/lesion/.materialization"
    write_json(directory / "complete.json", dict(mode="connected_components", connectivity=26,
               regions=[dict(region_id="lesion_002", n_voxels=20)], excluded_regions=[dict(n_voxels=1)]))
    write_json(directory / "provenance.json", {"connectivity": 26})
    write_csv(directory / "inventory.csv", [{"region_id": "lesion_002", "n_voxels": 20}])
    return manifest, output


def partial_november(root):
    manifest = write_handmade_manifest(root, KEYS[:1])
    write_stages(manifest, ("whole",))
    region = region_path(manifest, KEYS[0])
    write_json(region / "habitat_features/fixed_k2/b32/T1/completion.json",
               {"status": "complete_with_failures",
                "zones": [{"zone_id": "0", "status": "complete", "error": ""},
                          {"zone_id": "1", "status": "failed", "error": PARTIAL_REASON}]})
    (region / "radiomics/voxelwise/b32/T1").mkdir(parents=True)
    table = manifest.parent.parent / "tables/whole/b32/whole_region.csv"
    report = table.parent / "summary/whole_summary.md"
    report.parent.mkdir()
    report.write_text(REPORT, encoding="utf-8")
    return manifest, table, report


def direct_files(root):
    root.mkdir()
    affine = np.diag([2., 2., 2., 1.])
    affine[:3, 3] = [10., -20., 30.]

    def save(name, array, transform=affine):
        image = nib.Nifti1Image(array, transform)
        image.header.set_xyzt_units("mm")
        nib.save(image, root / name)

    image = np.indices((9, 9, 9)).sum(axis=0).astype(np.int16)
    image[4, 4, 4], image[6, 4, 4] = 87, 123
    save("image.nii.gz", image)
    for name, x, value in (("left.nii.gz", 4, 1), ("right.nii.gz", 6, 1), ("zones.nii.gz", 4, 7)):
        array = np.zeros(image.shape, dtype=np.uint8)
        array[x, 4, 4] = value
        save(name, array)
    # Crop starts at source voxel (3, 3, 3); NRRD uses LPS, NIfTI uses RAS.
    crop = np.zeros((3, 3, 3), dtype=np.float32)
    crop[1, 1, 1] = 41.25
    write_volume(root / "cropped.nrrd", crop, spacing=(2, 2, 2), origin=(-16, 14, 36),
                 direction=(-1, 0, 0, 0, -1, 0, 0, 0, 1))
    distant = affine.copy()
    distant[0, 3] += 1000
    save("distant.nii.gz", image, distant)
    save("singular.nii", image)
    with (root / "singular.nii").open("r+b") as handle:
        handle.seek(280)  # zero the first sform row
        handle.write(bytes(16))
    header = nib.Nifti1Header()
    header.set_data_shape((4000, 4000, 4000))
    header["vox_offset"] = 352
    with gzip.open(root / "oversized.nii.gz", "wb") as handle:
        handle.write(header.binaryblock + bytes(68))


def geometry_edit_files(root):
    direct_files(root)
    base = root / "image.nii"
    nib.save(nib.load(root / "image.nii.gz"), base)
    return base, root / "cropped.nrrd"


def patch_origin(path, *, before, after):
    """Change one header field in place and restore the exact original mtime."""
    stat = path.stat()
    original = path.read_bytes()
    if path.suffix == ".nii":
        # NIfTI-1 srow_x translation, little endian in this fixture.
        offset = 292
        old, new = struct.pack("<f", before), struct.pack("<f", after)
    else:
        old, new = (f"space origin: ({x},14,36)".encode() for x in (before, after))
        offset = original.index(old)
    assert original[offset:offset + len(old)] == old and len(old) == len(new)
    with path.open("r+b") as handle:
        handle.seek(offset)
        handle.write(new)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    updated = path.stat()
    assert (updated.st_size, updated.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)
    assert path.read_bytes() != original


def write_boundary_labels(path, first_label):
    labels = np.zeros((9, 9, 9), dtype=np.uint32)
    labels[4, 4, 4:6] = (first_label, first_label + 1)
    return write_volume(path, labels, spacing=(2, 2, 2), origin=(-10, 20, 30),
                        direction=(-1, 0, 0, 0, -1, 0, 0, 0, 1))


def file_sha256(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))
