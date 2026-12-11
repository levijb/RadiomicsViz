"""Synthetic SAMSEG contract, with an optional installed-CLI extraction check."""

import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import CompletedProcess, run
from threading import Barrier

import nibabel as nib
import numpy as np
import pytest
import yaml
from click.testing import CliRunner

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
