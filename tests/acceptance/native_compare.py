"""Independently compare saved November and split producer outputs."""

import argparse
import csv
import hashlib
import json
import math
import shutil
import tempfile
from pathlib import Path

import numpy as np
import SimpleITK as sitk

PRESETS = {
    "roi-allfeatures-bin32.yaml": "cd2f3e1da1028daaec55b5573b7e2d986b7f34302617452103724d94ff0f942b",
    "voxelwise-original-bin32.yaml": "ae781c704fd5688bd5ecf9f0a8083464e3981d21dbd2f1bd2a1e31ec48eb5cde",
}
SCALAR_SCHEMA = "f4ea6da5d5191bfb24ad81f05cf7792d7c853294e460fcaf959621c00f02240e"
MAP_SCHEMA = "3c94d68cd7905ad9dd58a8055419796a345c50a426e54ec1f0d401ddeccc9134"
MEAN, ENTROPY, JOINT = "original_firstorder_Mean", "original_firstorder_Entropy", "original_glcm_JointAverage"
MODALITIES = ("T1", "FLAIR")
IDENTITY = ("subject_id", "session_id", "region_id", "variant", "modality")
ZONE_KEY = (*IDENTITY, "method", "zone_id")
WHOLE = Path("tables/whole/b32/whole_region.csv")
HABITAT = Path("tables/habitat_features/b32/habitat_features.csv")
INDEX = Path("tables/habitats/b32/habitat_index.csv")
ATOL, RTOL = 1e-8, 1e-6


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        return reader.fieldnames, list(reader)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ordered_hash(names):
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()


def matching_schema(names, count, digest, description):
    assert len(names) == len(set(names)) == count and ordered_hash(names) == digest, (
        f"{description} schema: {len(names)} names, SHA-256 {ordered_hash(names)}"
    )


def feature_columns(fields):
    classes = {"shape", "firstorder", "glcm", "glrlm", "glszm", "gldm", "ngtdm"}
    # Both native cohort writers put the ordered feature block after identity and diagnostics.
    for index, name in enumerate(fields):
        parts = name.rsplit("_", 2)
        if len(parts) == 3 and parts[1] in classes:
            return fields[index:]
    return []


def scalar_rows(root, table):
    fields, rows = read_csv(root / table)
    names = feature_columns(fields)
    matching_schema(names, 1834, SCALAR_SCHEMA, str(table))
    keys = ZONE_KEY if table == HABITAT else IDENTITY
    indexed = {}
    for row in rows:
        if table == HABITAT and row["method"] != "fixed_k2":
            continue
        key = tuple(row[field] for field in keys)
        assert key not in indexed and None not in key and not row.get("error"), f"{table} unexpected or duplicate {key}"
        if table == HABITAT:
            assert row["zone_status"] == "complete", key
        indexed[key] = row
    return names, indexed


def compare_scalars(reference, candidate, key):
    greatest = 0.0
    for table in (WHOLE, HABITAT):
        left_names, left = scalar_rows(reference, table)
        right_names, right = scalar_rows(candidate, table)
        full = {(*key, "b32", modality) for modality in MODALITIES}
        expected = {(*item, "fixed_k2", zone) for item in full for zone in ("0", "1")} if table == HABITAT else full
        assert left.keys() == right.keys() == expected and left_names == right_names, (
            f"{table} row keys: expected {expected}, reference {list(left)}, candidate {list(right)}"
        )
        for identity in sorted(expected):
            for feature in (MEAN, ENTROPY, JOINT):
                a, b = float(left[identity][feature]), float(right[identity][feature])
                delta, limit = abs(b - a), ATOL + RTOL * abs(a)
                assert math.isfinite(a) and math.isfinite(b) and delta <= limit, (
                    f"{table} scalar {identity} {feature}: November {a}, candidate {b}, allowed {limit}"
                )
                greatest = max(greatest, delta)
    return greatest


def geometry(left, right, description):
    assert left.GetDimension() == right.GetDimension() == 3, f"{description} dimension"
    assert left.GetSize() == right.GetSize(), f"{description} size: {left.GetSize()} vs {right.GetSize()}"
    for field, tolerance in (("Spacing", 1e-5), ("Origin", 1e-5), ("Direction", 1e-6)):
        a, b = getattr(left, "Get" + field)(), getattr(right, "Get" + field)()
        assert np.allclose(a, b, rtol=0, atol=tolerance), f"{description} {field.lower()}: {a} vs {b}, allowed {tolerance}"


def roi_on(grid, roi):
    assert np.allclose(grid.GetDirection(), roi.GetDirection(), rtol=0, atol=1e-6)
    assert np.allclose(grid.GetSpacing(), roi.GetSpacing(), rtol=0, atol=1e-5)
    start = roi.TransformPhysicalPointToIndex(grid.GetOrigin())
    assert np.allclose(roi.TransformIndexToPhysicalPoint(start), grid.GetOrigin(), rtol=0, atol=1e-5)
    stop = np.asarray(start) + grid.GetSize()
    assert min(start) >= 0 and np.all(stop <= roi.GetSize())
    region = tuple(slice(begin, end) for begin, end in zip(start[::-1], stop[::-1]))
    mask = sitk.GetArrayFromImage(roi) != 0
    cropped = mask[region]
    assert cropped.sum() == mask.sum()
    return cropped


def region_path(key):
    subject, session, roi = key
    return Path("subjects", subject, "sessions", session, "regions", roi)


def compare_maps(reference, candidate, region, roi):
    counts = {}
    for modality in MODALITIES:
        folders = [root / region / "radiomics/voxelwise/b32" / modality for root in (reference, candidate)]
        schemas = []
        for directory in folders:
            record = read_json(directory / "completion.json")
            names = record["map_names"]
            matching_schema(names, 92, MAP_SCHEMA, f"{modality} voxelwise")
            assert set(names) == {item.stem for item in directory.glob("*.nrrd")}, f"{modality} voxelwise map file set"
            assert record["map_count"] == 92 and record["status"] == "complete"
            assert record["preset_id"] == "voxelwise-original-bin32"
            assert record["preset_sha256"] == PRESETS["voxelwise-original-bin32.yaml"]
            schemas.append(names)
        assert schemas[0] == schemas[1]
        for feature in (MEAN, JOINT):
            name = f"{modality} {feature}"
            left, right = (sitk.ReadImage(str(folder / f"{feature}.nrrd")) for folder in folders)
            geometry(left, right, name)
            a, b = map(sitk.GetArrayFromImage, (left, right))
            for classify in (np.isfinite, np.isnan, np.isposinf, np.isneginf):
                pattern_a, pattern_b = classify(a), classify(b)
                mismatch = pattern_a != pattern_b
                assert not mismatch.any(), f"{name} {classify.__name__} pattern at XYZ {tuple(np.argwhere(mismatch)[0][::-1])}"
            finite = np.isfinite(a)
            count = int(np.count_nonzero(finite & roi_on(left, roi)))
            assert count > 0, f"{name} needs finite ROI data in the November fixture"
            limit = ATOL + RTOL * np.abs(a[finite])
            delta = np.abs(b[finite] - a[finite])
            worst = np.argmax(delta / limit)
            if delta[worst] > limit[worst]:
                voxel = tuple(int(n) for n in np.argwhere(finite)[worst][::-1])
                world = left.TransformIndexToPhysicalPoint(voxel)
                raise AssertionError(f"{name} voxel XYZ {voxel} LPS {world}: November {a[finite][worst]}, "
                                     f"candidate {b[finite][worst]}, allowed {limit[worst]}")
            counts[name] = {"finite_inside_roi": count, "max_abs_delta": float(delta.max())}
    return counts


def compare_masks(reference, candidate, region, key, roi, t1):
    bindings = []
    for root in (reference, candidate):
        rows = [row for row in read_csv(root / INDEX)[1] if row["method"] == "fixed_k2"]
        assert len(rows) == 2 and all(tuple(row[k] for k in IDENTITY[:3]) == key and row["variant"] == "b32"
                                      for row in rows), "fixed_k2 index identity"
        bindings.append({row["mask_label_value"]: (row["zone_id"], row["zone_name"], int(row["n_voxels"]))
                         for row in rows})
    assert bindings[0] == bindings[1] and {k: v[0] for k, v in bindings[0].items()} == {"1": "0", "2": "1"}
    for name in ("mask.nii.gz", "mask_source_grid.nii.gz"):
        left, right = (sitk.ReadImage(str(root / region / "habitats/fixed_k2/b32" / name))
                       for root in (reference, candidate))
        geometry(left, right, f"fixed_k2 {name}")
        a, b = map(sitk.GetArrayFromImage, (left, right))
        assert np.issubdtype(a.dtype, np.integer) and np.issubdtype(b.dtype, np.integer)
        assert set(np.unique(a)) == {0, 1, 2} and set(np.unique(b)) == {0, 1, 2}
        mismatch = a != b
        assert not mismatch.any(), f"fixed_k2 {name} labels differ at XYZ {tuple(np.argwhere(mismatch)[0][::-1])}"
        assert np.array_equal(a > 0, roi_on(left, roi))
        assert all(int(np.count_nonzero(a == int(label))) == info[2] for label, info in bindings[0].items())
        if name == "mask_source_grid.nii.gz":
            geometry(t1, left, "fixed_k2 source grid against T1")
    return bindings[0]


def compare(reference, candidate, reference_package, candidate_package, t1_path, roi_path):
    for package in (reference_package, candidate_package):
        for name, expected in PRESETS.items():
            assert sha(package / "presets" / name) == expected, f"installed preset {package / name}"
    _, entries = read_csv(reference / "manifest/regions_manifest.csv")
    assert len(entries) == 2
    key, = {tuple(row[k] for k in IDENTITY[:3]) for row in entries}
    package_roots = [reference, candidate]
    region = region_path(key)
    for root in package_roots:
        for stage in ("whole", "voxelwise", "habitats", "habitat_features"):
            meta = read_json(root / "qc" / f"{stage}_b32_run_metadata.json")
            assert meta["status"] == "complete" and meta["reference_compatible"] is True and not meta["reference_deviations"], (
                f"{stage} reference status"
            )
        habitats = read_json(root / region / "habitats/reference/b32/completion.json")
        assert habitats["voxelwise_preset_id"] == "voxelwise-original-bin32"
        assert habitats["voxelwise_preset_sha256"] == PRESETS["voxelwise-original-bin32.yaml"]
        for modality in MODALITIES:
            for folder in (region / "radiomics/whole/b32", region / "habitat_features/fixed_k2/b32"):
                record = read_json(root / folder / modality / "completion.json")
                assert record["preset_id"] == "roi-allfeatures-bin32"
                assert record["preset_sha256"] == PRESETS["roi-allfeatures-bin32.yaml"]
    left_seed, right_seed = (read_json(root / region / "habitats/reference/b32/completion.json")["scientific_config"]
                             for root in package_roots)
    assert left_seed == right_seed and left_seed["kmeans_seed"] == 42
    t1, roi = sitk.ReadImage(str(t1_path)), sitk.ReadImage(str(roi_path))
    return {
        "scalar_max_abs_delta": compare_scalars(reference, candidate, key),
        "maps": compare_maps(reference, candidate, region, roi),
        "fixed_k2": compare_masks(reference, candidate, region, key, roi, t1),
        "scalar_names": 1834, "maps_per_modality": 92, "key": key,
    }


def prove_detection(reference, candidate, reference_package, candidate_package, t1, roi, work, key):
    def rewrite_csv(path, change):
        with path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.reader(file))
        change(rows)
        with path.open("w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows(rows)

    def rename(rows):
        rows[0][rows[0].index(MEAN)] = MEAN + "Renamed"

    def offset(rows):
        column = rows[0].index(MEAN)
        rows[1][column] = str(float(rows[1][column]) + 1)

    def swap(path):
        image = sitk.ReadImage(str(path))
        labels = sitk.GetArrayFromImage(image)
        revised = sitk.GetImageFromArray(np.where(labels != 0, 3 - labels, labels).astype(labels.dtype))
        revised.CopyInformation(image)
        sitk.WriteImage(revised, str(path))

    def shift(path):
        image = sitk.ReadImage(str(path))
        x, y, z = image.GetOrigin()
        image.SetOrigin((x + 0.125, y, z))
        sitk.WriteImage(image, str(path))

    region = region_path(key)
    cases = (
        ("renamed column", WHOLE, lambda path: rewrite_csv(path, rename), "schema"),
        ("out-of-tolerance value", WHOLE, lambda path: rewrite_csv(path, offset), " scalar "),
        ("swapped labels", region / "habitats/fixed_k2/b32/mask.nii.gz", swap, "labels differ"),
        ("shifted origin", region / "habitats/fixed_k2/b32/mask_source_grid.nii.gz", shift, "origin"),
    )
    failures = {}
    for test, relative, mutate, expected in cases:
        with tempfile.TemporaryDirectory(dir=work, prefix="fault-") as folder:
            copied = Path(folder) / "results"
            shutil.copytree(candidate, copied)
            mutate(copied / relative)
            try:
                compare(reference, copied, reference_package, candidate_package, t1, roi)
            except AssertionError as error:
                assert expected in str(error), (test, str(error))
                failures[test] = str(error)
            else:
                raise AssertionError(f"Checker accepted {test}")
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("reference", "candidate", "reference_package", "candidate_package", "t1", "roi", "report"):
        parser.add_argument(arg, type=Path)
    opts = parser.parse_args()
    args = (opts.reference, opts.candidate, opts.reference_package, opts.candidate_package, opts.t1, opts.roi)
    result = compare(*args)
    result["detected_faults"] = prove_detection(*args, opts.report.parent, result["key"])
    record = json.dumps(result, indent=2)
    opts.report.write_text(record + "\n", encoding="utf-8")
    print(record)
