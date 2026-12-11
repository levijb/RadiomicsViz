"""Validate study-wide image and ROI paths using the installed Compute launcher."""

import argparse
import csv
import hashlib
import json
import os
import shlex
import subprocess
import sysconfig
from importlib import metadata
from pathlib import Path

import numpy as np
import SimpleITK as sitk
import yaml


VISITS = (("S001", "20261201"), ("S001", "20261208"), ("S002", "20261201"))
MODALITIES = ("T1", "FLAIR")
KEY_FIELDS = ("subject_id", "session_id", "region_id", "modality")
FEATURE_PREFIXES = (
    "original_", "log-", "wavelet-", "square_", "squareroot_", "logarithm_",
    "exponential_", "gradient_", "lbp-3D",
)
MEAN = "original_firstorder_Mean"
LANDMARK_XYZ = (11, 11, 13)
ORIGIN = (31.25, -24.5, 17.75)
DIRECTION = (0, -1, 0, 1, 0, 0, 0, 0, 1)


def _project(layout, external):
    if layout == "bids":
        discovery, subject_regex = "sub-*", r"^sub-(?P<subject>S[0-9]+)$"
        sessions, session_regex = "ses-*", r"^ses-(?P<session>[0-9]{8})$"
        t1 = "{subject}/{session}/anat/{subject}_{session}_T1w.nii.gz"
        flair = "{subject}/{session}/anat/{subject}_{session}_FLAIR.nii.gz"
        mask = "{subject}/{session}/anat/tumor.nii.gz"
    elif layout == "default":
        discovery, subject_regex = "Subjects/*", r"^(?P<subject>S[0-9]+)$"
        sessions, session_regex = "20*", r"^(?P<session>[0-9]{8})$"
        t1 = "Subjects/{subject}/{session}/T1/{subject}_{session}_T1_*.nii.gz"
        flair = "Subjects/{subject}/{session}/FLAIR/{subject}_{session}_FLAIR_*.nii.gz"
        mask = "Subjects/{subject}/{session}/tumor.nii.gz"
    else:
        discovery, subject_regex = "cohort/patient-*", r"^patient-(?P<subject>S[0-9]+)$"
        sessions, session_regex = "timepoint-*", r"^timepoint-(?P<session>[0-9]{8})$"
        t1 = "cohort/{subject}/{session}/aligned/N4_T1.nii.gz"
        flair = "cohort/{subject}/{session}/aligned/N4_FLAIR.nii.gz"
        mask = "cohort/{subject}/{session}/aligned/tumor.nii.gz"
    roots = {"data_root": "../images", "output_root": "../output"}
    if external:
        roots["mask_root"] = "../segmentations"
        mask = "{subject_id}/{session_id}/tumor.nii.gz"
    return {
        "schema_version": 2,
        **roots,
        "subjects": {"discovery_pattern": discovery, "id_regex": subject_regex},
        "sessions": {
            "mode": "discovered",
            "default_session_id": None,
            "discovery_pattern": sessions,
            "id_regex": session_regex,
        },
        "modalities": {"T1": {"image_pattern": t1}, "FLAIR": {"image_pattern": flair}},
        "regions": {"analysis_type": "region", "region_masks": {"tumor": mask}},
        "space_id": "native",
        "allow_nonreference_spacing": False,
    }


def _write_image(path, values, origin=ORIGIN):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = sitk.GetImageFromArray(values)
    image.SetOrigin(origin)
    image.SetDirection(DIRECTION)
    image.SetSpacing((1.0, 1.0, 1.0))
    sitk.WriteImage(image, str(path), useCompression=True)


def _fixture(work, layout, external, *, visits=VISITS):
    inputs = work / "images"
    masks = work / "segmentations" if external else inputs
    z, y, x = np.indices((27, 25, 23), dtype=np.int32)
    t1_texture = (13*x + 7*y + 17*z + 3*x*y + y*z) % 31 - 15
    flair_texture = (7*x + 19*y + 11*z + 5*x*z + 2*y*z) % 37 - 18
    fixtures = {}
    for index, (subject, session) in enumerate(visits):
        if layout == "bids":
            prefix = f"sub-{subject}_ses-{session}"
            visit = inputs / f"sub-{subject}" / f"ses-{session}" / "anat"
            t1_path = visit / f"{prefix}_T1w.nii.gz"
            flair_path = visit / f"{prefix}_FLAIR.nii.gz"
            decoy = visit / f"{prefix}_acq-post_T1w.nii.gz"
        elif layout == "default":
            visit = inputs / "Subjects" / subject / session
            prefix = f"{subject}_{session}"
            tokens = {role: hashlib.sha256(f"{prefix}/{role}".encode()).hexdigest()[:16]
                      for role in ("T1", "FLAIR", "alternate")}
            t1_path = visit / "T1" / f"{prefix}_T1_{tokens['T1']}.nii.gz"
            flair_path = visit / "FLAIR" / f"{prefix}_FLAIR_{tokens['FLAIR']}.nii.gz"
            decoy = visit / "OTHER" / "T1" / f"{prefix}_T1_{tokens['alternate']}.nii.gz"
        else:
            visit = inputs / "cohort" / f"patient-{subject}" / f"timepoint-{session}" / "aligned"
            t1_path = visit / "N4_T1.nii.gz"
            flair_path = visit / "N4_FLAIR.nii.gz"
            decoy = visit / "N4_T1_postcontrast.nii.gz"
        mask_path = (masks / subject / session if external else visit) / "tumor.nii.gz"
        roi = ((x - 10 - index)**2 / 49 + (y - 12 + index)**2 / 42.25 + (z - 13)**2 / 36) <= 1
        t1 = 62 + 41*index + 1.5*x + 0.5*y + 0.25*z + 28*(x >= 10) + 0.375*t1_texture
        flair = 87 + 53*index + 0.25*x + 0.75*y + 1.25*z + 19*(y + z >= 25) + 0.5*flair_texture
        _write_image(mask_path, roi.astype(np.uint8))
        _write_image(decoy, t1.astype(np.float32) + 1000)
        for modality, path, values in (("T1", t1_path, t1), ("FLAIR", flair_path, flair)):
            _write_image(path, values.astype(np.float32))
            fixtures[subject, session, "tumor", modality] = (path, mask_path, values, roi)
    return fixtures


def _write_project(path, project):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(project, sort_keys=False), encoding="utf-8")


def _run(executable, work, *args, fail=False):
    argv = list(map(str, (executable, *args)))
    print("+", shlex.join(argv), flush=True)
    run = subprocess.run(
        argv,
        cwd=work,
        env={**os.environ, "ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    if run.stdout:
        print(run.stdout, end="", flush=True)
    if run.stderr:
        print(run.stderr, end="", flush=True)
    assert (run.returncode != 0) == fail, (argv, run.returncode)
    return run.stdout + run.stderr


def _csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _fingerprint(path):
    content = path.read_bytes()
    return {"size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}


def _snapshot(*roots):
    return {
        path: (path.stat().st_mtime_ns, _fingerprint(path) if path.is_file() else None)
        for root in roots for path in (root, *root.rglob("*"))
    }


def _index(rows, expected):
    indexed = {tuple(row[field] for field in KEY_FIELDS): row for row in rows}
    assert len(indexed) == len(rows) and indexed.keys() == expected.keys()
    return indexed


def _check_manifest(manifest, fixtures, data_root, mask_root):
    rows = _index(_csv(manifest), fixtures)
    assert _csv(manifest.with_name("errors.csv")) == []
    run = _json(manifest.with_name("run_metadata.json"))
    assert Path(run["data_root"]) == data_root
    assert Path(run.get("mask_root", run["data_root"])) == mask_root
    for key, (image, mask, _, _) in fixtures.items():
        row = rows[key]
        for role, path in (("image", image), ("mask", mask)):
            fingerprint = _fingerprint(path)
            assert Path(row[f"{role}_path"]) == path, (key, role, row)
            assert row[f"{role}_sha256"] == fingerprint["sha256"], (key, role, row)
            assert int(row[f"{role}_size_bytes"]) == fingerprint["size_bytes"], (key, role, row)
    mask_count = len({mask for _, mask, _, _ in fixtures.values()})
    for role, count in (("image", len(fixtures)), ("mask", mask_count)):
        assert len({row[f"{role}_sha256"] for row in rows.values()}) == count


def _extraction_units(output, stage, fixtures):
    report = _json(output / "qc" / f"{stage}_b32_run_metadata.json")
    assert report["status"] == "complete" and report["completed"] == len(fixtures), report
    paths = {tuple(item["unit_key"].split("__")): Path(item["output_dir"]) for item in report["unit_results"]}
    assert paths.keys() == fixtures.keys() and len(report["unit_results"]) == len(fixtures)
    for key, directory in paths.items():
        completion = _json(directory / "completion.json")
        assert completion["status"] == "complete" and completion["reference_status"] == "reference-compatible"
        for role, path in zip(("image", "mask"), fixtures[key][:2]):
            observed = completion[f"input_{role}"]
            assert Path(observed["path"]) == path
            assert all(observed[field] == value for field, value in _fingerprint(path).items())
    return paths


def _check_extraction(output, fixtures, baseline):
    _extraction_units(output, "whole", fixtures)
    voxels = _extraction_units(output, "voxelwise", fixtures)
    rows = _index(_csv(output / "tables/whole/b32/whole_region.csv"), fixtures)
    features = {key: {name: float(value) for name, value in row.items() if name.startswith(FEATURE_PREFIXES)}
                for key, row in rows.items()}
    feature_count = _json(output / "qc/whole_b32_run_metadata.json")["feature_count"]
    assert all(len(row) == feature_count for row in features.values())
    maps = {key: {path.name: path for path in directory.glob("*.nrrd")} for key, directory in voxels.items()}
    for key, directory in voxels.items():
        completion = _json(directory / "completion.json")
        assert maps[key].keys() == {f"{name}.nrrd" for name in completion["map_names"]}
    first = (*VISITS[0], "tumor", "T1")
    for key, (image, _, values, roi) in fixtures.items():
        expected_mean = float(values[roi].mean())
        observed_mean = features[key][MEAN]
        np.testing.assert_allclose(observed_mean, expected_mean, rtol=0, atol=1e-6, err_msg=str(key))
        x, y, z = LANDMARK_XYZ
        assert roi[z, y, x]
        kernel = np.s_[z - 1:z + 2, y - 1:y + 2, x - 1:x + 2]
        expected_voxel = float(values[kernel][roi[kernel]].mean())
        physical = sitk.ReadImage(str(image)).TransformIndexToPhysicalPoint(LANDMARK_XYZ)
        mean_map = sitk.ReadImage(str(voxels[key] / f"{MEAN}.nrrd"))
        index = mean_map.TransformPhysicalPointToIndex(physical)
        np.testing.assert_allclose(mean_map.TransformIndexToPhysicalPoint(index), physical, rtol=0, atol=1e-6)
        observed_voxel = float(mean_map[index])
        np.testing.assert_allclose(observed_voxel, expected_voxel, rtol=0, atol=1e-6, err_msg=str(key))
        if key == first:
            print(f"{output.parent.name} validated {len(fixtures)} keys and fingerprints per stage; "
                  f"{'/'.join(first)} whole Mean={observed_mean:.9f}, "
                  f"voxel Mean={observed_voxel:.9f} at LPS {physical}", flush=True)

    if baseline is not None:
        base_features, base_maps = baseline
        byte_equal = 0
        map_count = 0
        for key in fixtures:
            assert features[key].keys() == base_features[key].keys()
            names = sorted(features[key])
            np.testing.assert_allclose([features[key][name] for name in names],
                                       [base_features[key][name] for name in names], rtol=0, atol=1e-9,
                                       err_msg=str(key))
            assert maps[key].keys() == base_maps[key].keys()
            for name, path in maps[key].items():
                map_count += 1
                earlier = base_maps[key][name]
                if _fingerprint(path) == _fingerprint(earlier):
                    byte_equal += 1
                    continue
                actual, expected = sitk.ReadImage(str(path)), sitk.ReadImage(str(earlier))
                assert actual.IsSameImageGeometryAs(expected), (key, name)
                np.testing.assert_array_equal(sitk.GetArrayFromImage(actual), sitk.GetArrayFromImage(expected),
                                              err_msg=f"{key} {name}")
        print(f"{output.parent.name} matched A on all {feature_count} whole features per unit and "
              f"{map_count} voxel maps ({byte_equal} matching fingerprints).", flush=True)
    return features, maps


def _check_export(executable, work, manifest, fixtures):
    bundle = work / "bundle"
    _run(executable, work, "export", "--manifest", manifest, "--output", bundle, "--include-source", "T1")
    exported = _json(bundle / "results.json")["regions"]
    assert {(region["subject"], region["session"], region["roi"]) for region in exported} == {
        (subject, session, "tumor") for subject, session in VISITS
    }
    for region in exported:
        key = (region["subject"], region["session"], region["roi"], "T1")
        source = fixtures[key][1]
        asset, = (artifact for artifact in region["artifacts"] if artifact["role"] == "mask")
        assert asset["producer_fingerprint"] == _fingerprint(source)
        assert (bundle / asset["path"]).read_bytes() == source.read_bytes()
        print(f"Export verified {'/'.join(key[:3])}: {asset['path']} ({_fingerprint(source)['sha256']})", flush=True)


def _case(executable, root, name, layout, external, baseline=None, *, manifest_only=False):
    work = root / name
    project = work / "config" / "project.yaml"
    output = work / "output"
    _write_project(project, _project(layout, external))
    fixtures = _fixture(work, layout, external)
    roots = [work / "images"] + ([work / "segmentations"] if external else [])
    before = _snapshot(*roots)
    manifest = output / "manifest/regions_manifest.csv"
    _run(executable, root, "manifest", "--project", project, "--write")
    _check_manifest(manifest, fixtures, roots[0], roots[-1])
    if manifest_only:
        assert _snapshot(*roots) == before
        print(f"{name} validated {len(fixtures)} manifest keys in a preprocessing tree", flush=True)
        return None
    for stage in ("whole", "voxelwise"):
        _run(executable, root, stage, "--manifest", manifest, "--variant", "b32", "--jobs", "1")
    result = _check_extraction(output, fixtures, baseline)
    if name == "D":
        _check_export(executable, work, manifest, fixtures)
        for input_root in roots:
            destination = input_root / "must-not-be-created"
            message = _run(executable, root, "manifest", "--project", project,
                           "--output-root", destination, "--write", fail=True)
            assert "output_root" in message and str(input_root) in message and not destination.exists()
            message = _run(executable, root, "export", "--manifest", manifest,
                           "--output", destination, fail=True)
            assert "outside" in message and not destination.exists()
    assert _snapshot(*roots) == before, f"Compute changed the inputs for {name}"
    return result


def _check_default_publication(executable, root):
    work = root / "default-publication"
    images, masks = work / "images", work / "segmentations"
    project = work / "config" / "project.yaml"
    visits = VISITS[:2]
    _write_project(project, _project("default", True))
    fixtures = _fixture(work, "default", True, visits=visits)
    before = _snapshot(images, masks)
    _run(executable, root, "manifest", "--project", project, "--write")
    _check_manifest(work / "output/manifest/regions_manifest.csv", fixtures, images, masks)
    assert _snapshot(images, masks) == before
    for key, (image, mask, _, _) in fixtures.items():
        print(f"Verified {'/'.join(key)}: {image.relative_to(images)} and {mask.relative_to(masks)}", flush=True)

    subject, session = visits[-1]
    image, _, values, _ = fixtures[subject, session, "tumor", "T1"]
    duplicate = image.with_name(f"{subject}_{session}_T1_fedcba9876543210.nii.gz")
    _write_image(duplicate, values.astype(np.float32) + 1)
    before = _snapshot(images, masks)
    output = work / "ambiguous-output"
    message = _run(executable, root, "manifest", "--project", project, "--output-root", output,
                   "--write", fail=True)
    assert f"FAIL [{subject}/{session}/T1] image_ambiguous" in message and "matched 2 files" in message
    manifest = output / "manifest"
    assert not (manifest / "regions_manifest.csv").exists()
    error, = _csv(manifest / "errors.csv")
    assert (error["error_code"], error["subject_id"], error["session_id"], error["modality"]) == (
        "image_ambiguous", subject, session, "T1",
    )
    assert {Path(path) for path in error["path"].split("; ")} == {image, duplicate}
    assert _snapshot(images, masks) == before
    print("Verified that OTHER/T1 was excluded and that two selected T1 files block the manifest.", flush=True)


def _check_diagnostic(executable, root, problem):
    work = root / problem
    config = _project("bids", True)
    fixtures = _fixture(work, "bids", True)
    subject, session = VISITS[1]
    image, mask, values, roi = fixtures[subject, session, "tumor", "T1"]
    if problem == "missing-mask":
        mask.unlink()
        code, region, modalities = "region_mask_missing", "tumor", {""}
    elif problem == "ambiguous-mask":
        _write_image(mask.with_name("tumor_review.nii.gz"), roi.astype(np.uint8))
        config["regions"]["region_masks"]["tumor"] = "{subject_id}/{session_id}/tumor*.nii.gz"
        code, region, modalities = "region_mask_ambiguous", "tumor", {""}
    elif problem == "shifted-mask":
        _write_image(mask, roi.astype(np.uint8), origin=(ORIGIN[0] + 1.0, *ORIGIN[1:]))
        code, region, modalities = "mask_image_geometry", "tumor", set(MODALITIES)
    elif problem == "missing-image":
        image.unlink()
        code, region, modalities = "image_missing", "", {"T1"}
    else:
        _write_image(image.with_name(image.name.replace("_T1w", "_run-2_T1w")), values.astype(np.float32))
        config["modalities"]["T1"]["image_pattern"] = "{subject}/{session}/anat/{subject}_{session}*_T1w.nii.gz"
        for decoy in (work / "images").rglob("*_acq-post_T1w.nii.gz"):
            decoy.unlink()
        code, region, modalities = "image_ambiguous", "", {"T1"}
    project = work / "config" / "project.yaml"
    _write_project(project, config)
    message = _run(executable, root, "manifest", "--project", project, "--write", fail=True)
    assert f"{subject}/{session}" in message and code in message
    manifest = work / "output" / "manifest"
    assert not (manifest / "regions_manifest.csv").exists()
    errors = _csv(manifest / "errors.csv")
    assert {(row["error_code"], row["subject_id"], row["session_id"], row["region_id"], row["modality"])
            for row in errors} == {(code, subject, session, region, modality) for modality in modalities}
    if problem == "shifted-mask":
        assert all("origin" in row["message"].lower() for row in errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="Installed radiomics-compute launcher")
    parser.add_argument("work", type=Path, help="New folder for generated fixtures and stage outputs")
    parser.add_argument("--default-publication-only", action="store_true",
                        help="Run only the two-visit default publication manifest check")
    args = parser.parse_args()
    root = args.work.resolve()
    root.mkdir(parents=True, exist_ok=False)
    executable = args.executable.resolve(strict=True)
    dist = metadata.distribution("radiomics-compute")
    package = dist.locate_file("radiomics_compute/cli.py").resolve(strict=True)
    assert not package.is_relative_to(Path(__file__).resolve().parents[2])
    source = json.loads(dist.read_text("direct_url.json") or "{}")
    assert source.get("url", "").endswith(".whl") and "archive_info" in source, source
    assert executable.parent == Path(sysconfig.get_path("scripts")).resolve(), executable
    print(f"Testing installed {dist.metadata['Name']} {dist.version} at {package}", flush=True)
    _check_default_publication(executable, root)
    if args.default_publication_only:
        raise SystemExit(0)
    baseline = _case(executable, root, "A", "default", False)
    _case(executable, root, "B", "default", True, baseline)
    _case(executable, root, "C", "bids", False, baseline)
    _case(executable, root, "D", "bids", True, baseline)
    _case(executable, root, "preprocessing", "preprocessing", True, manifest_only=True)
    for problem in ("missing-mask", "ambiguous-mask", "shifted-mask", "missing-image", "ambiguous-image"):
        _check_diagnostic(executable, root, problem)
    print("Verified equivalent whole features and voxel maps across A–D and all diagnostics.", flush=True)
