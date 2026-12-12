"""Synthetic SAMSEG contract, with an optional installed-CLI extraction check."""

import csv
import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import CompletedProcess, run
from threading import Barrier

import nibabel as nib
import numpy as np
import pytest
import SimpleITK as sitk
import yaml
from click.testing import CliRunner
from scipy.spatial.transform import Rotation

from radiomics_compute._integrity import file_fingerprint, sha256_file
from radiomics_compute.cli import main
from radiomics_compute.config import load_project_config
from radiomics_compute.segmentation import _samseg_probe, pipeline


T1 = "acq-A_run-01_T1w.nii.gz"
FLAIR = "acq-B_run-02_FLAIR.nii"
ROI = np.s_[5:9, 6:10, 7:12]
SHAPE = (24, 25, 26)
ANGLE = np.deg2rad(23)
AFFINE = np.array([
    [np.cos(ANGLE), -np.sin(ANGLE), 0, -12],
    [np.sin(ANGLE), np.cos(ANGLE), 0, 3],
    [0, 0, 1, 19],
    [0, 0, 0, 1],
])
VALUES = np.arange(np.prod(SHAPE), dtype=np.float32).reshape(SHAPE)


def _save(path, *, offset=0, affine=AFFINE):
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(VALUES + offset, affine), path)
    return path


@pytest.fixture
def study(tmp_path):
    folder = tmp_path / "images/sub-S001/ses-V01/anat"
    t1, flair = _save(folder / T1), _save(folder / FLAIR, offset=100)
    project = tmp_path / "project.yaml"
    project.write_text(yaml.safe_dump({
        "schema_version": 2, "data_root": "images", "mask_root": "missing-masks", "output_root": "output",
        "subjects": {"discovery_pattern": "sub-*", "id_regex": "^sub-(?P<subject>S[0-9]+)$"},
        "sessions": {"mode": "discovered", "discovery_pattern": "ses-*", "id_regex": "^ses-(?P<session>V[0-9]+)$"},
        "modalities": {
            "T1": {"image_pattern": "{subject}/{session}/anat/*_T1w.nii*"},
            "FLAIR": {"image_pattern": "{subject}/{session}/anat/*_FLAIR.nii*"},
        },
        "regions": {"analysis_type": "region", "region_masks": {"roi": "{subject_id}/{session_id}/roi.nii.gz"}},
        "space_id": "native", "allow_nonreference_spacing": False,
    }), encoding="utf-8")
    return project, t1, flair


@pytest.fixture
def stub(monkeypatch, tmp_path):
    executable = tmp_path / "stub"
    executable.write_text("synthetic backend fixture", encoding="utf-8")
    invocations = []

    def preflight(command, lesion):
        return {
            "version": "0.4a0", "executable": str(executable), "executable_sha256": sha256_file(executable),
            "atlas": {"path": "fixture-atlas"},
            "labels": {"Left-Thalamus": 10, "Right-Thalamus": 49, **({"Lesions": 99} if lesion else {})},
        }

    def backend(argv, **kwargs):
        if argv[0] != str(executable):
            return run(argv, **kwargs)
        invocations.append(argv)
        t1 = nib.load(argv[argv.index("--input") + 1])
        labels = np.zeros(t1.shape, dtype=np.int16)
        labels[ROI] = 10
        output = Path(argv[argv.index("--output") + 1])
        output.mkdir()
        nib.save(nib.MGHImage(labels, t1.affine), output / "seg.mgz")
        return CompletedProcess(argv, 0)

    monkeypatch.setattr(pipeline, "preflight", preflight)
    monkeypatch.setattr(pipeline.subprocess, "run", backend)
    return invocations


def _command(project, *options):
    return CliRunner().invoke(main, [
        "segment", "samseg", "--project", str(project), "--subject", "S001", "--visit", "V01",
        "--roi", "thalamus=Left-Thalamus", *map(str, options),
    ])


def _published(project, *options):
    result = _command(project, *options)
    assert result.exit_code == 0, result.output
    path = _result_directory(result.output)
    return path, json.loads((path / "samseg.json").read_text())


def _result_directory(output):
    project_file = next(line.removeprefix("Extraction project: ")
                        for line in output.splitlines() if line.startswith("Extraction project: "))
    return Path(project_file).parent


def _as_legacy_run(path, record):
    """Recreate a completed receipt and YAML from before ROI filtering."""
    project_path = path / "project.yaml"
    if project_path.exists():
        project = yaml.safe_load(project_path.read_text())
    else:
        example = Path(__file__).resolve().parents[1] / "docs/samseg-project.example.yaml"
        project = yaml.safe_load(example.read_text())
    project["regions"]["region_masks"] = {
        name: f"{{subject_id}}/{{session_id}}/{name}.nii.gz" for name in record["masks"]
    }
    project_path.write_text(yaml.safe_dump(project), encoding="utf-8")
    record.pop("extraction", None)
    record["artifacts"]["project.yaml"] = file_fingerprint(project_path)
    receipt = path / "samseg.json"
    receipt.write_text(json.dumps(record), encoding="utf-8")
    return {file: sha256_file(file) for file in (project_path, receipt)}


def _installed_command(executable, cwd, *args):
    result = run([executable, *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("options", "name"), [
    ((), "SAMSEG_T1__acq-A_run-01_T1w_no_lesion"),
    (("--mode", "t1-flair", "--aligned"), "SAMSEG_T1_FLAIR__acq-A_run-01_T1w__acq-B_run-02_FLAIR_no_lesion"),
    (("--mode", "t1-flair", "--aligned", "--lesion"), "SAMSEG_T1_FLAIR__acq-A_run-01_T1w__acq-B_run-02_FLAIR"),
])
def test_names_flags_and_oblique_labels(study, stub, options, name):
    project, t1, flair = study
    path, receipt = _published(project, *options, "--roi", "empty=49")
    assert path.name == name
    assert path.parent.name == receipt["run_identity"]
    assert path.parent.parent.parent.name == "S001"
    (args,) = stub
    assert "--coregister" not in args
    assert "--affine-coregistration" not in args
    paired, lesion = "--mode" in options, "--lesion" in options
    passed = args[args.index("--input") + 1:args.index("--output")]
    assert [Path(p).name for p in passed] == [t1.name] + ([flair.name] if paired else [])
    assert ("--pallidum-separate" in args) == paired
    assert ("--lesion" in args) == lesion
    if lesion:
        assert args[-6:] == ["--lesion", "--lesion-mask-pattern", "0", "1", "--random-seed", "12345"]
    assert receipt["inputs"][0]["fingerprint"]["sha256"] == sha256_file(t1)

    mask = nib.load(path / "masks/S001/V01/thalamus.nii.gz")
    expected = np.zeros(SHAPE, dtype=np.uint8)
    expected[ROI] = 1
    assert mask.get_data_dtype() == np.uint8
    np.testing.assert_array_equal(np.asarray(mask.dataobj), expected)
    for landmark in ((5, 6, 7), (8, 9, 11), (17, 3, 2)):
        np.testing.assert_allclose(nib.affines.apply_affine(mask.affine, landmark),
                                   nib.affines.apply_affine(AFFINE, landmark), atol=1e-5, rtol=0)
    assert receipt["masks"]["thalamus"]["voxel_count"] == 80
    assert receipt["masks"]["empty"]["voxel_count"] == 0
    assert "has 0 voxels" in receipt["warnings"][0]
    unknown = _command(project, "--roi", "unknown=123456")
    assert unknown.exit_code == 1 and "Unknown label" in unknown.output


@pytest.mark.parametrize("layout", ["default", "bids"])
def test_explicit_unique_and_publication_selection(study, stub, layout):
    project, t1, _ = study
    if layout == "default":
        inputs = yaml.safe_load(project.read_text())
        inputs["subjects"] = {"discovery_pattern": "Subjects/*", "id_regex": "^(?P<subject>S[0-9]+)$"}
        inputs["sessions"].update(discovery_pattern="V*", id_regex="^(?P<session>V[0-9]+)$")
        inputs["modalities"]["T1"]["image_pattern"] = "Subjects/{subject}/{session}/T1/*_T1_*.nii.gz"
        project.write_text(yaml.safe_dump(inputs))
        folder = project.parent / "images/Subjects/S001/V01/T1"
        t1 = _save(folder / "S001_V01_T1_3caaa9ae5d52b263.nii.gz")
        another = _save(folder / "S001_V01_T1_6a5a0fe72d51d077.nii.gz", offset=1)
        publication = folder.parent / "selection.json"
    else:
        another = _save(t1.with_name("sub-S001_ses-V01_acq-X_run-07_T1w.nii.gz"), offset=1)
        publication = t1.parent.parent / ".selection.json"
    unresolved = _command(project)
    assert unresolved.exit_code == 1
    assert f"{t1}" in unresolved.output and f"{another}" in unresolved.output and "--t1" in unresolved.output
    assert not stub
    selection = {
        "subject_id": "S001", "session": "V01",
        "roles": {"T1": {"outcome": "selected", "candidate_id": "selected-one"}},
        "files": [{
            "role": "T1", "fate": "selected", "path": t1.relative_to(publication.parent).as_posix(),
            "source_sha256": sha256_file(t1), "candidate_id": "selected-one",
        }],
    }
    for key, wrong in (("subject_id", "S002"), ("session", "V02")):
        publication.write_text(json.dumps(selection | {key: wrong}))
        assert _command(project, "--publication-record", publication).exit_code == 1
    for key, wrong in (("role", "FLAIR"), ("path", "../elsewhere.nii"), ("source_sha256", "f" * 64)):
        publication.write_text(json.dumps(selection | {"files": [selection["files"][0] | {key: wrong}]}))
        assert _command(project, "--publication-record", publication).exit_code == 1
    publication.write_text(json.dumps(selection))
    path, record = _published(project, "--publication-record", publication)
    assert record["inputs"][0]["selection"] == "publication" and record["publication"]["sha256"] == sha256_file(publication)
    explicit, record = _published(project, "--t1", another)
    assert path != explicit and record["inputs"][0]["selection"] == "explicit"
    assert explicit.name == f"SAMSEG_T1__{another.name[:-7]}_no_lesion"


def test_identical_names_changed_bytes_and_verified_reruns(study, stub):
    project, t1, _ = study
    other = _save(project.parent / "explicit" / t1.name)
    first, record = _published(project, "--t1", t1)
    second, _ = _published(project, "--t1", other)
    assert sha256_file(other) == sha256_file(t1)
    assert first.name == second.name and first != second
    assert _published(project, "--t1", t1)[0] == first
    assert len(stub) == 2
    _save(t1, offset=55)
    third, _ = _published(project, "--t1", t1)
    assert third not in {first, second}
    assert sha256_file(Path(record["inputs"][0]["fingerprint"]["path"])) == record["inputs"][0]["fingerprint"]["sha256"]
    (first / "seg.mgz").write_bytes(b"interrupted or changed")
    _save(t1)
    failed = _command(project, "--t1", t1)
    assert failed.exit_code == 1 and "Cannot verify existing SAMSEG result" in failed.output
    assert len(stub) == 3
    with_dots = _save(other.with_name("Acq-A.v2_run-01_T1w.nii"))
    fourth, _ = _published(project, "--t1", with_dots)
    assert fourth.name == "SAMSEG_T1__Acq-A.v2_run-01_T1w_no_lesion"


def test_alignment_required_and_shifted_origin(study, stub):
    project, _, flair = study
    assert "requires paired T1 and FLAIR" in _command(project, "--lesion").output
    assert "Confirm prior anatomical" in _command(project, "--mode", "t1-flair").output
    shifted = AFFINE.copy()
    shifted[0, 3] += 2
    _save(flair, affine=shifted)
    for options in (("--mode", "t1-flair"), ("--measure-flair",)):
        result = _command(project, *options, "--aligned")
        assert result.exit_code == 1 and "grids differ in origin" in result.output
    assert not stub


def test_missing_lesion_dependencies(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "tensorflow", None)
    with pytest.raises(ValueError, match=r"Lesion preflight failed.*tensorflow-cpu==2\.15\.1"):
        _samseg_probe._lesion_resources(Path("unused"))


def test_input_changes_during_backend(study, stub, monkeypatch):
    project, t1, _ = study
    backend = pipeline.subprocess.run

    def changed(args, **kwargs):
        result = backend(args, **kwargs)
        _save(t1, offset=14)
        return result

    monkeypatch.setattr(pipeline.subprocess, "run", changed)
    result = _command(project)
    assert result.exit_code == 1 and "selected T1 changed during SAMSEG" in result.output
    assert not list(project.parent.glob("output/**/samseg.json"))


def test_output_root_outside_both_input_roots(study, stub):
    project, _, _ = study
    image_root = project.parent / "images"
    mask_root = project.parent / "missing-masks"
    _save(mask_root / "S001/V01/existing.nii.gz")

    def snapshot(root):
        return {
            p.relative_to(root): (p.stat().st_mtime_ns, sha256_file(p) if p.is_file() else None)
            for p in (root, *root.rglob("*"))
        }

    before = {root: snapshot(root) for root in (image_root, mask_root)}
    for root, key in ((image_root, "data_root"), (mask_root, "mask_root")):
        for destination in (root, root / "nested" / "runs"):
            result = _command(project, "--output-root", destination)
            assert result.exit_code == 1 and key in result.output
            assert {root: snapshot(root) for root in before} == before
    assert not stub

    external = project.parent / "external"
    path, _ = _published(project, "--output-root", external)
    assert path.is_relative_to(external)
    assert {root: snapshot(root) for root in before} == before


@pytest.mark.parametrize("legacy", [False, True])
def test_empty_lesion_does_not_block_installed_extraction(study, stub, legacy):
    executable = os.environ.get("RADIOMICS_COMPUTE_ACCEPTANCE")
    if not executable:
        pytest.skip("set RADIOMICS_COMPUTE_ACCEPTANCE to the installed radiomics-compute executable")
    project, t1, flair = study
    options = ("--mode", "t1-flair", "--aligned", "--lesion", "--roi", "lesions=99")
    path, record = _published(project, *options)
    before = _as_legacy_run(path, record) if legacy else {}
    result = _command(project, *options)
    assert result.exit_code == 0 and "Reused verified SAMSEG run" in result.output
    assert len(stub) == 1
    extraction_project = path / ("project.extractable.yaml" if legacy else "project.yaml")
    if legacy:
        assert str(extraction_project) in result.output
        invalid_output = project.parent / "unfiltered-output"
        invalid = run([
            executable, "manifest", "--project", str(path / "project.yaml"),
            "--output-root", str(invalid_output), "--write",
        ], cwd=project.parent, capture_output=True, text=True, timeout=120)
        assert invalid.returncode == 1 and "mask_empty" in invalid.stdout
        assert not (invalid_output / "manifest/regions_manifest.csv").exists()
    _installed_command(executable, project.parent, "manifest", "--project", extraction_project, "--write")
    manifest = path / "extraction/manifest/regions_manifest.csv"
    _installed_command(executable, project.parent, "whole", "--manifest", manifest)
    with manifest.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(row["region_id"], row["modality"]) for row in rows] == [
        ("thalamus", "FLAIR"), ("thalamus", "T1"),
    ]
    with (path / "extraction/tables/whole/b32/whole_region.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 and {row["region_id"] for row in rows} == {"thalamus"}
    source = {"T1": t1, "FLAIR": flair}
    for row in rows:
        expected = np.asarray(nib.load(source[row["modality"]]).dataobj)[ROI].mean(dtype=np.float64)
        assert float(row["original_firstorder_Mean"]) == pytest.approx(expected, abs=1e-8)
    for name, label_id, count in (("thalamus", 10, 80), ("lesions", 99, 0)):
        mask = path / "masks/S001/V01" / f"{name}.nii.gz"
        details = record["masks"][name]
        assert (details["label_id"], details["voxel_count"]) == (label_id, count)
        assert np.count_nonzero(np.asarray(nib.load(mask).dataobj)) == count
        assert details["fingerprint"]["sha256"] == sha256_file(mask)
    assert all(sha256_file(file) == digest for file, digest in before.items())


@pytest.mark.parametrize("legacy", [False, True])
def test_all_empty_preserves_segmentation_without_extraction_project(study, stub, legacy):
    project, _, _ = study
    options = [
        "segment", "samseg", "--project", str(project), "--subject", "S001", "--visit", "V01",
        "--mode", "t1-flair", "--aligned", "--lesion", "--roi", "lesions=99",
    ]
    first = CliRunner().invoke(main, options)
    assert first.exit_code == 0, first.output
    assert "No ROIs to extract" in first.output and "Extraction project:" not in first.output
    receipt, = (project.parent / "output").rglob("samseg.json")
    record = json.loads(receipt.read_text())
    path = receipt.parent
    assert nib.load(path / "seg.mgz").get_data_dtype().kind == "i"
    mask = path / "masks/S001/V01/lesions.nii.gz"
    assert record["masks"]["lesions"]["label_id"] == 99
    assert record["masks"]["lesions"]["voxel_count"] == 0
    assert record["masks"]["lesions"]["fingerprint"]["sha256"] == sha256_file(mask)
    assert not (path / "project.yaml").exists()
    before = _as_legacy_run(path, record) if legacy else {}
    second = CliRunner().invoke(main, options)
    assert second.exit_code == 0 and "Reused verified SAMSEG run" in second.output
    assert "No ROIs to extract" in second.output and "Extraction project:" not in second.output
    assert not (path / "project.extractable.yaml").exists()
    assert all(sha256_file(file) == digest for file, digest in before.items())
    assert len(stub) == 1


def test_interrupted_and_concurrent_publication(study, stub, monkeypatch):
    project, _, _ = study
    backend = pipeline.subprocess.run

    def interrupted(args, **kwargs):
        backend(args, **kwargs)
        return CompletedProcess(args, -15)

    monkeypatch.setattr(pipeline.subprocess, "run", interrupted)
    failed = _command(project)
    assert failed.exit_code == 1 and "exit -15" in failed.output
    assert not list(project.parent.glob("output/**/samseg.json"))
    assert not list(project.parent.glob("output/**/.samseg-*"))

    start = Barrier(2, timeout=10)

    def concurrent(args, **kwargs):
        start.wait()
        return backend(args, **kwargs)

    monkeypatch.setattr(pipeline.subprocess, "run", concurrent)

    def segment(_):
        return pipeline.run_samseg(
            load_project_config(project), subject="S001", visit="V01", mode="t1", lesion=False,
            t1=None, flair=None, measure_flair=False, aligned=False, publication_record=None, registration_record=None,
            executable="stub", output_root=None, roi=("thalamus=10",), seed=12345, threads=1,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(segment, range(2))
    assert first.directory == second.directory and first.reused != second.reused
    assert len(list(project.parent.glob("output/**/samseg.json"))) == 1


def test_installed_manifest_and_whole_mean(study, stub):
    executable = os.environ.get("RADIOMICS_COMPUTE_ACCEPTANCE")
    if not executable:
        pytest.skip("set RADIOMICS_COMPUTE_ACCEPTANCE to the installed radiomics-compute executable")
    project, t1, flair = study
    registration = project.with_name("registration.json")
    registration.write_text('{"method": "synthetic identity transform"}')
    path, record = _published(project, "--measure-flair", "--aligned", "--registration-record", registration)
    assert record["identity"]["segmentation_roles"] == ["T1"]
    assert len(record["inputs"]) == 2
    assert record["identity"]["alignment"]["registration"]["sha256"] == sha256_file(registration)
    assert record["registration_record_verification"] == "operator_statement"
    assert [Path(arg).name for arg in stub[0][2:stub[0].index("--output")]] == [t1.name]
    example = Path(__file__).resolve().parents[1] / "docs/samseg-project.example.yaml"
    assert yaml.safe_load((path / "project.yaml").read_text()) == yaml.safe_load(example.read_text())
    changed = _save(project.parent / "other" / t1.name, offset=58)
    another, _ = _published(project, "--t1", changed)
    assert another != path

    _installed_command(executable, project.parent, "manifest", "--project", path / "project.yaml", "--write")
    manifest = path / "extraction/manifest/regions_manifest.csv"
    with manifest.open(newline="") as stream:
        rows = {row["modality"]: row for row in csv.DictReader(stream)}
    assert rows.keys() == {"T1", "FLAIR"}
    mask_path = path / "masks/S001/V01/thalamus.nii.gz"
    for role, source in (("T1", t1), ("FLAIR", flair)):
        row = rows[role]
        assert row["image_sha256"] == sha256_file(source)
        assert Path(row["mask_path"]) == mask_path
        assert row["mask_sha256"] == sha256_file(mask_path)
    _installed_command(executable, project.parent, "whole", "--manifest", manifest)
    with (path / "extraction/tables/whole/b32/whole_region.csv").open(newline="") as stream:
        observed = {row["modality"]: float(row["original_firstorder_Mean"]) for row in csv.DictReader(stream)}
    for role, source in (("T1", t1), ("FLAIR", flair)):
        independent = np.asarray(nib.load(source).dataobj)[ROI].mean(dtype=np.float64)
        assert observed[role] == pytest.approx(independent, abs=1e-8)


_RIGID_ROI = np.s_[24:30, 26:31, 21:27]
_LANDMARK_TOLERANCE_MM = 1.25


def _rigid_pair(t1, flair, matching_headers):
    """Sample two contrast models in physical RAS mm, with known tissue correspondence."""
    shape = (56, 59, 53)
    center = np.array([27.5, 29., 26.])
    rotation = Rotation.from_euler("xyz", [3.2, -4.0, 5.1], degrees=True).as_matrix()
    translation = np.array([3.1, -2.7, 2.4])
    fixed = np.eye(4)
    moving = fixed.copy()
    if not matching_headers:
        moving[:3, :3] = np.diag([1.10, 1.12, 1.15])
        moving[:3, 3] = [-2.5, -3.0, -3.0]

    def sample(coords, contrast):
        geometries = [
            (center, (22, 24, 20)),
            ((26, 29, 25), (16, 18, 15)),
            ((22, 30, 28), (7, 11, 4)),
            ((32, 32, 27), (4, 8, 4)),
            ((24, 22, 20), (5, 4, 6)),
            ((37, 40, 31), (5, 3, 6)),
            ((16, 32, 35), (4, 6, 4)),
            ((32, 20, 36), (4, 4, 3)),
        ]
        values = np.zeros(coords.shape[:-1], dtype=np.float32)
        for (offset, radius), value in zip(geometries, contrast):
            values[(((coords - offset) / radius) ** 2).sum(axis=-1) < 1] = value
        return values

    xyz = np.moveaxis(np.indices(shape, dtype=np.float64), 0, -1)
    t1_values = sample(xyz, (45, 94, 12, 12, 64, 73, 83, 68))
    moving_xyz = nib.affines.apply_affine(moving, xyz)
    flair_values = sample((moving_xyz - center - translation) @ rotation + center,
                          (64, 39, 7, 7, 94, 116, 75, 111))
    nib.save(nib.Nifti1Image(t1_values, fixed), t1)
    nib.save(nib.Nifti1Image(flair_values, moving), flair)
    landmarks = np.array([[22, 30, 28], [32, 32, 27], [24, 22, 20], [37, 40, 31], [32, 20, 36]])
    expected = (landmarks - center) @ rotation.T + center + translation
    return landmarks, expected


@pytest.mark.parametrize("matching_headers", [True, False])
def test_rigid_recovers_landmarks_and_binds_registered_flair(study, stub, monkeypatch, matching_headers):
    project, t1, flair = study
    landmarks, expected = _rigid_pair(t1, flair, matching_headers)
    original_hashes = {path: sha256_file(path) for path in (t1, flair)}
    backend = pipeline.subprocess.run
    backend_hashes = {}

    def identify_backend_inputs(args, **kwargs):
        result = backend(args, **kwargs)
        if "--input" in args:
            fixed, moving = args[args.index("--input") + 1:args.index("--output")]
            backend_hashes.update(T1=sha256_file(Path(fixed)), FLAIR=sha256_file(Path(moving)))
            image = nib.load(fixed)
            labels = np.zeros(image.shape, dtype=np.int16)
            labels[_RIGID_ROI] = 10
            nib.save(nib.MGHImage(labels, image.affine), Path(args[args.index("--output") + 1]) / "seg.mgz")
        return result

    monkeypatch.setattr(pipeline.subprocess, "run", identify_backend_inputs)
    options = ("--mode", "t1-flair", "--coregister")
    if not matching_headers:
        options += ("--lesion",)
    path, receipt = _published(project, *options)
    suffix = "_no_lesion" if matching_headers else ""
    assert path.name == f"SAMSEG_T1_FLAIR__acq-A_run-01_T1w__acq-B_run-02_FLAIR{suffix}"
    assert "--coregister" not in receipt["arguments"]
    assert ("--lesion" in receipt["arguments"]) == (not matching_headers)
    assert receipt["identity"]["alignment"]["rigid"]["method"] == "SimpleITK Euler3D rigid"
    provenance = receipt["registration"]
    files = {key: path / rel for key, rel in provenance["files"].items()}
    assert provenance["sha256"] == {key: sha256_file(file) for key, file in files.items()}
    assert files["moving_flair"].name == flair.name
    assert provenance["sha256"]["moving_flair"] == original_hashes[flair]
    assert files["registered_flair"].name == "acq-B_run-02_FLAIR.nii.gz"
    assert files["registered_flair"] != files["moving_flair"]
    assert {p: sha256_file(p) for p in original_hashes} == original_hashes
    assert backend_hashes["T1"] == original_hashes[t1]
    assert backend_hashes["FLAIR"] == provenance["sha256"]["registered_flair"] != original_hashes[flair]
    assert receipt["masks"]["thalamus"]["registered_flair_covered_voxels"] == 180
    registered = nib.load(files["registered_flair"])
    assert registered.get_data_dtype() == np.float32 and registered.shape == nib.load(t1).shape
    np.testing.assert_allclose(registered.affine, nib.load(t1).affine, atol=1e-5, rtol=0)

    ras_to_lps = np.array([-1., -1., 1.])
    transform = sitk.ReadTransform(str(files["transform"]))
    assert len(transform.GetParameters()) == 6
    measured = np.array([transform.TransformPoint(p * ras_to_lps) for p in landmarks]) * ras_to_lps
    before = float(np.linalg.norm(landmarks - expected, axis=1).max())
    after = float(np.linalg.norm(measured - expected, axis=1).max())
    print(f"matching_headers={matching_headers}: maximum landmark error {before:.3f} -> {after:.3f} mm")
    assert before > 3.0 and after <= _LANDMARK_TOLERANCE_MM

    result = _command(project, *options)
    assert result.exit_code == 0 and "Reused verified SAMSEG run" in result.output
    assert len(stub) == 1
    executable = os.environ.get("RADIOMICS_COMPUTE_ACCEPTANCE")
    if executable and matching_headers:
        _installed_command(executable, project.parent, "manifest", "--project", path / "project.yaml", "--write")
        manifest = path / "extraction/manifest/regions_manifest.csv"
        _installed_command(executable, project.parent, "whole", "--manifest", manifest, "--allow-nonreference")
        with manifest.open(newline="") as stream:
            row, = [row for row in csv.DictReader(stream) if row["modality"] == "FLAIR"]
        assert Path(row["image_path"]) == files["registered_flair"]
        assert row["image_sha256"] == backend_hashes["FLAIR"]
        with (path / "extraction/tables/whole/b32/whole_region.csv").open(newline="") as stream:
            row, = [row for row in csv.DictReader(stream) if row["modality"] == "FLAIR"]
        mean = np.asarray(registered.dataobj)[_RIGID_ROI].mean(dtype=np.float64)
        print(f"Registered FLAIR thalamus Mean: {row['original_firstorder_Mean']} vs independent {mean:.10f}")
        assert float(row["original_firstorder_Mean"]) == pytest.approx(mean, abs=1e-8)
        transform_file = files["transform"]
        transform_file.write_bytes(transform_file.read_bytes() + b"\n# changed")
        invalid = _command(project, *options)
        assert invalid.exit_code == 1 and "Cannot verify existing SAMSEG result" in invalid.output
        assert len(stub) == 1


def test_rigid_rejects_disjoint_flair_and_incompatible_flags(study, stub):
    project, _, flair = study
    assert "mutually exclusive" in _command(project, "--mode", "t1-flair", "--coregister", "--aligned").output
    assert "requires --mode t1-flair" in _command(project, "--coregister").output
    distant = AFFINE.copy()
    distant[0, 3] += 500
    _save(flair, affine=distant)
    result = _command(project, "--mode", "t1-flair", "--coregister")
    assert result.exit_code == 1 and "requires at least 60% overlap" in result.output
    assert not stub
    assert not list((project.parent / "output").rglob("samseg.json"))


def test_rigid_rejects_roi_outside_registered_coverage(study, stub, monkeypatch):
    project, t1, flair = study
    _rigid_pair(t1, flair, matching_headers=True)
    backend = pipeline.subprocess.run

    def segmentation_at_flair_boundary(args, **kwargs):
        result = backend(args, **kwargs)
        if "--input" in args:
            fixed = nib.load(args[args.index("--input") + 1])
            labels = np.zeros(fixed.shape, dtype=np.int16)
            labels[-4:, 24:28, 22:26] = 10
            nib.save(nib.MGHImage(labels, fixed.affine), Path(args[args.index("--output") + 1]) / "seg.mgz")
        return result

    monkeypatch.setattr(pipeline.subprocess, "run", segmentation_at_flair_boundary)
    result = _command(project, "--mode", "t1-flair", "--coregister")
    assert result.exit_code == 1 and "Registered FLAIR covers" in result.output
    assert len(stub) == 1
    assert not list((project.parent / "output").rglob("samseg.json"))


def test_verify_aligned_registration_by_content_before_backend_or_reuse(study, stub, monkeypatch):
    project, t1, flair = study
    _rigid_pair(t1, flair, matching_headers=True)
    generated, receipt = _published(project, "--mode", "t1-flair", "--coregister")
    evidence = receipt["registration"]
    registered = project.parent / "offered" / (generated / evidence["files"]["registered_flair"]).name
    registered.parent.mkdir()
    shutil.copyfile(generated / evidence["files"]["registered_flair"], registered)
    record = project.with_name("registration.json")
    record.write_text(json.dumps(evidence), encoding="utf-8")
    assert evidence["sha256"]["moving_flair"] != sha256_file(registered)
    opts = ("--mode", "t1-flair", "--aligned", "--flair", registered, "--registration-record", record)

    aligned, publication = _published(project, *opts)
    assert publication["registration_record_verification"] == "hash_verified"
    initial = {p: (p.stat().st_mtime_ns, sha256_file(p) if p.is_file() else None)
               for p in (project.parent / "output").rglob("*")}
    reusable = _command(project, *opts)
    assert reusable.exit_code == 0 and "Reused verified SAMSEG run" in reusable.output
    assert _result_directory(reusable.output) == aligned and len(stub) == 2

    for role, image_path in (("T1", t1), ("FLAIR", registered)):
        original = image_path.read_bytes()
        image = nib.load(image_path)
        values = np.asarray(image.dataobj).copy()
        values[26, 28, 24] += 1
        nib.save(nib.Nifti1Image(values, image.affine, image.header.copy()), image_path)
        np.testing.assert_array_equal(nib.load(image_path).affine, image.affine)
        with monkeypatch.context() as skip:
            skip.setattr(pipeline, "preflight", lambda *_: pytest.fail("Rejected records must precede preflight"))
            skip.setattr(pipeline, "_reuse_run", lambda *_: pytest.fail("Rejected records must precede reuse"))
            rejected = _command(project, *opts)
        assert rejected.exit_code == 1 and f"SHA-256 mismatch for selected {role}" in rejected.output
        image_path.write_bytes(original)
    assert {p: (p.stat().st_mtime_ns, sha256_file(p) if p.is_file() else None)
            for p in (project.parent / "output").rglob("*")} == initial

    relocated = project.parent / "relocated"
    relocated.mkdir()
    for image_path in (t1, registered):
        shutil.copyfile(image_path, relocated / image_path.name)
    moved, publication = _published(
        project, "--mode", "t1-flair", "--aligned", "--t1", relocated / t1.name,
        "--flair", relocated / registered.name, "--registration-record", generated / "samseg.json",
    )
    assert moved != aligned and publication["registration_record_verification"] == "hash_verified"
    assert len(stub) == 3


@pytest.mark.parametrize("checksum_as_mapping", [False, True])
def test_operator_note_with_qc_document_checksum(study, stub, checksum_as_mapping):
    project, _, _ = study
    qc = project.with_name("review.txt")
    qc.write_text("Reviewed both images on the T1 grid.", encoding="utf-8")
    checksum = sha256_file(qc)
    note = {"qc_document": qc.name, "sha256": {qc.name: checksum} if checksum_as_mapping else checksum}
    record = project.with_name("operator-note.json")
    record.write_text(json.dumps(note), encoding="utf-8")
    _, receipt = _published(project, "--mode", "t1-flair", "--aligned", "--registration-record", record)
    assert receipt["registration_record_verification"] == "operator_statement"
    assert receipt["identity"]["alignment"]["registration"]["record"] == note
    assert len(stub) == 1


@pytest.mark.parametrize(("missing", "identifier"), [
    ("sha256", {"record_type": "radiomics-compute-rigid-registration"}),
    ("sha256", {"settings": {"method": "SimpleITK Euler3D rigid"}}),
    ("fixed_t1", {}),
    ("registered_flair", {}),
    ("moving_flair", {}),
])
def test_reject_incomplete_compute_registration_record(study, stub, missing, identifier):
    project, t1, flair = study
    evidence = {**identifier, "sha256": {
        "fixed_t1": sha256_file(t1), "registered_flair": sha256_file(flair), "moving_flair": "0" * 64,
    }}
    if missing == "sha256":
        evidence.pop(missing)
    else:
        evidence["sha256"].pop(missing)
    record = project.with_name("incomplete.json")
    record.write_text(json.dumps(evidence), encoding="utf-8")
    result = _command(project, "--mode", "t1-flair", "--aligned", "--registration-record", record)
    assert result.exit_code == 1 and "Incomplete Compute registration record" in result.output
    assert "sha256." + ("fixed_t1" if missing == "sha256" else missing) in result.output
    assert not stub and not (project.parent / "output").exists()


@pytest.mark.parametrize("origin_shift_mm", [0.001, 0.25])
def test_native_mgz_roundoff_uses_t1_grid_without_accepting_shift(study, stub, monkeypatch, origin_shift_mm):
    project, t1, _ = study
    backend = pipeline.subprocess.run

    def shifted_mgz(args, **kwargs):
        result = backend(args, **kwargs)
        if "--input" in args:
            output = Path(args[args.index("--output") + 1]) / "seg.mgz"
            segmentation = nib.load(output)
            affine = segmentation.affine.copy()
            affine[0, 3] += origin_shift_mm
            nib.save(nib.MGHImage(np.array(segmentation.dataobj), affine), output)
        return result

    monkeypatch.setattr(pipeline.subprocess, "run", shifted_mgz)
    result = _command(project)
    if origin_shift_mm > 0.01:
        assert result.exit_code == 1 and "maximum corner drift 0.250000 mm (limit 0.01 mm)" in result.output
        assert not list((project.parent / "output").rglob("samseg.json"))
        return
    assert result.exit_code == 0, result.output
    path = _result_directory(result.output)
    receipt = json.loads((path / "samseg.json").read_text())
    assert receipt["label_geometry"]["mask_grid"] == "T1"
    assert receipt["label_geometry"]["max_corner_drift_mm"] == pytest.approx(origin_shift_mm, abs=2e-5)
    native = nib.load(path / "seg.mgz")
    mask = nib.load(path / "masks/S001/V01/thalamus.nii.gz")
    np.testing.assert_array_equal(np.asarray(native.dataobj) == 10, np.asarray(mask.dataobj) == 1)
    np.testing.assert_allclose(mask.affine, nib.load(t1).affine, atol=1e-6, rtol=0)


def test_reject_native_rotation_that_passes_compute_component_tolerance(study, stub, monkeypatch):
    project, t1, _ = study
    shape = (256, 70, 9)
    nib.save(nib.Nifti1Image(np.zeros(shape, dtype=np.float32), np.eye(4)), t1)
    path, receipt = _published(project)
    rotated = np.eye(4)
    rotated[:3, :3] = Rotation.from_rotvec([0, 0, 0.000085]).as_matrix()
    native = path / "seg.mgz"
    nib.save(nib.MGHImage(np.zeros(shape, dtype=np.int16), rotated), native)
    general_check = project.with_name("native-grid.nii.gz")
    nib.save(nib.Nifti1Image(np.zeros(shape, dtype=np.uint8), nib.load(native).affine), general_check)
    pipeline.require_matching_grid(pipeline.read_grid(t1, "T1"), pipeline.read_grid(general_check, "ROI"), "General")

    # Simulate an older completed result with internally consistent artifact hashes.
    receipt["artifacts"]["seg.mgz"] = file_fingerprint(native)
    (path / "samseg.json").write_text(json.dumps(receipt), encoding="utf-8")
    reused = _command(project)
    assert reused.exit_code == 1 and "Cannot verify existing SAMSEG result" in reused.output
    assert len(stub) == 1

    backend = pipeline.subprocess.run

    def rotated_mgz(args, **kwargs):
        result = backend(args, **kwargs)
        if "--input" in args:
            shutil.copyfile(native, Path(args[args.index("--output") + 1]) / "seg.mgz")
        return result

    monkeypatch.setattr(pipeline.subprocess, "run", rotated_mgz)
    fresh = project.parent / "outside"
    rejected = _command(project, "--output-root", fresh)
    assert rejected.exit_code == 1 and not list(fresh.rglob("samseg.json"))
    for result in (reused, rejected):
        match = re.search(r"maximum corner drift ([0-9.]+) mm", result.output)
        assert match and float(match.group(1)) == pytest.approx(0.0225, abs=0.00005)


def test_native_mask_shape_and_voxel_limits(study):
    _, t1, _ = study
    with pytest.raises(ValueError, match=r"shape \(25, 25, 26\) differs from the T1 shape \(24, 25, 26\)"):
        pipeline._mask_affine(nib.MGHImage(np.zeros((25, 25, 26), dtype=np.int16), AFFINE), t1)

    spacing = np.diag([0.5, 1.0, 1.0, 1.0])
    _save(t1, affine=spacing)
    native = spacing.copy()
    native[0, 3] = 0.006
    with pytest.raises(ValueError, match=r"corner drift 0\.0060.*per-axis displacement 0\.0120"):
        pipeline._mask_affine(nib.MGHImage(np.zeros(SHAPE, dtype=np.int16), native), t1)
