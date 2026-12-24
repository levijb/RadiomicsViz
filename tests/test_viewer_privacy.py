"""Machine paths never reach the page. Blind mode also hides recorded identifiers, and nothing else."""

import csv
from pathlib import PurePosixPath, PureWindowsPath

import nibabel as nib
import numpy as np
import pytest

pytest.importorskip("flask")

from acceptance import fixtures as support  # noqa: E402
from radiomicviz.viewer import create_app  # noqa: E402
from radiomicviz.viewer._privacy import identifier_scrubber, path_scrubber  # noqa: E402
from radiomicviz.viewer.app import build_app  # noqa: E402

NAMED = {"a": ("sub-001", "ses-01", "lesion_001"), "b": ("sub-001", "ses-02", "lesion_001"),
         "c": ("sub-0012", "ses-01", "liver")}
NUMBERED = {"a": ("1", "2", "3"), "b": ("1", "5", "3"), "c": ("017", "2", "4")}
ALIASES = {"a": ("S001", "E01", "R0001"), "b": ("S001", "E02", "R0002"), "c": ("S002", "E01", "R0003")}


@pytest.mark.parametrize("keys, text, rid, expected", [
    (NAMED, "sub-001 / ses-02 / lesion_001 failed", None, "S001 / E02 / R0002 failed"),
    (NAMED, "sub-001__ses-01__lesion_001__T1", None, "S001__E01__R0001__T1"),
    (NAMED, "sub-0012_ses-01_T1w.nii.gz, sub-0013", None, "S002_E01_T1w.nii.gz, sub-0013"),
    # A name that several regions share gets an alias only when the region is known.
    (NAMED, "lesion_001 is small", None, "<region> is small"),
    (NAMED, "lesion_001 is small", "b", "R0002 is small"),
    (NAMED, "| sub-0012 | ses-01 | liver | 64 |", None, "| S002 | E01 | R0003 | 64 |"),
    (NAMED, "sublesion_0010 delivery", None, "sublesion_0010 delivery"),
    # Numbers stay, unless the text says that they are identifiers.
    (NUMBERED, "T1: 1 of 3 zones, 1.5 mm, 0.1, 0.017, 2.0 and 10", "a", "T1: 1 of 3 zones, 1.5 mm, 0.1, 0.017, 2.0 and 10"),
    (NUMBERED, "1/2/3 and 1__5__3__T1", None, "S001/E01/R0001 and S001__E02__R0002__T1"),
    (NUMBERED, "subject 1, session_id=5, ROI: '4', sub-1_ses-2", None, "subject S001, session_id=E02, ROI: 'R0003', sub-S001_ses-E01"),
    (NUMBERED, "region 3", None, "region <region>"),
    (NUMBERED, "region 3, region 3.5", "a", "region R0001, region 3.5"),
    (NUMBERED, "subjects/1/sessions/5/regions/3/mask.nii.gz", "b", "subjects/S001/sessions/E02/regions/R0002/mask.nii.gz"),
    (NUMBERED, "masks\\1\\2\\out.csv", "a", "masks\\S001\\E01\\out.csv"),
    (NUMBERED, "Patient 017 has 3 lesions", None, "Patient S002 has 3 lesions"),
    (NUMBERED, "", None, ""),
])
def test_identifiers_are_replaced_as_whole_words(keys, text, rid, expected):
    assert identifier_scrubber(keys, ALIASES)(text, rid) == expected


WINDOWS = [(PureWindowsPath("C:/study/out"), "<out>"), (PureWindowsPath("C:/study/out/data"), None)]
POSIX = [(PurePosixPath("/work/My Study/out"), "<out>"), (PurePosixPath("/data"), "<data>")]


@pytest.mark.parametrize("roots, text, expected", [
    # Below a known folder the rest stays readable, unless the folder has no placeholder.
    (WINDOWS, r"C:\study\out\qc\errors.csv and C:/study/out/qc", r"<out>\qc\errors.csv and <out>/qc"),
    (WINDOWS, r"C:\study\out\data\Private Name\scan.nii is missing", "<path> is missing"),
    (WINDOWS, r"C:\study\out2\scan.nii", "<path>"),
    (POSIX, "/work/My Study/out/qc: /data/a/b.nii, /data2/a/b.nii", "<out>/qc: <data>/a/b.nii, <path>"),
    # Other folders are hidden, also with spaces, in quotes, repeated backslashes and network shares.
    ((), r"cannot open C:\Users\Private Name\a b\scan.nii: denied", "cannot open <path>: denied"),
    ((), r"No such file: 'C:\\Users\\Private Name\\my scan.nii'", "No such file: '<path>'"),
    ((), r"\\server\Private Name\scan.nii and D:/a/scan.nii", "<path> and <path>"),
    ((), 'open("/srv/Private Name/scan.nii") failed', 'open("<path>") failed'),
    ((), "/srv/labs/x/scan.nii (see /home/name/x)", "<path> (see <path>)"),
    ((), "D:/a: b. C:\\a. /srv/a/b.", "<path>: b. <path>. <path>."),
    # Text that only looks like a path stays.
    ((), "T1/FLAIR and/or 1/2/3, 3 mm/s, subjects/a/b, https://example.org/a/b, a \\ b",
     "T1/FLAIR and/or 1/2/3, 3 mm/s, subjects/a/b, https://example.org/a/b, a \\ b"),
    ([(PurePosixPath("data"), "<data>"), (PurePosixPath("/"), "<root>")], "the data/header do not match",
     "the data/header do not match"),
])
def test_machine_paths_are_hidden(roots, text, expected):
    assert path_scrubber(roots)(text) == expected


def test_a_volume_does_not_name_its_file(tmp_path):
    path = tmp_path / "sub-777_T1w.nii.gz"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4), np.float32), np.eye(4)), path)
    client = build_app(None, image=path, blind=True, access_token="test-token").test_client()
    client.get("/?token=test-token")
    layer, = client.get("/api/files").get_json()
    with client.get(f"/api/files/{layer['id']}?revision={layer['revision']}") as response:
        assert response.data == path.read_bytes()
        assert layer["title"] == "image 1" and "sub-777" not in str(response.headers)


def test_blind_mode_with_numbered_subjects(tmp_path):
    keys = [("1", "2", "3"), ("1", "2", "4"), ("6", "2", "3")]
    manifest = support.write_handmade_manifest(tmp_path / "study", keys)
    support.write_stages(manifest, ("whole",))
    root = manifest.parent.parent
    source = tmp_path / "study/data/Private Name/scan.nii.gz"
    table = root / "tables/whole/b32/whole_region.csv"
    with table.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    support.write_csv(table, [{**row, "unit_key": "__".join((row["subject_id"], row["session_id"], row["region_id"], row["modality"])),
                               "mask_voxels": "64", "source_image": str(source).replace(" ", "_")} for row in rows])
    support.write_csv(manifest.with_name("input_checks.csv"), [
        dict(subject_id="1", session_id="2", region_id="3", check_id="region_voxel_count", status="WARN", modality="T1",
             measured_value="64", threshold="0.1", message="subject 1 has 3 small zones in 1.5 mm")])
    support.write_json(root / "materialized_regions/1/2/lesion/.materialization/complete.json", dict(
        mode="connected_components", connectivity=6, minimum_region_voxels=2, source_mask=str(source),
        regions=[dict(region_id="3", component_id=1, n_voxels=61)], excluded_regions=[dict(region_id="5", n_voxels=1)]))
    app = create_app(manifest, access_token="test-token", blind=True)
    client = app.test_client()
    client.get("/?token=test-token")
    region = next(row for row in client.get("/api/regions").get_json()["regions"] if row["voxels"])
    assert (region["subject"], region["session"], region["region"]) == ("S001", "E01", "R0001")

    detail = client.get(f"/api/region/{region['rid']}")
    assert detail.status_code == 200
    check, = detail.get_json()["input_checks"]
    assert (check["measured_value"], check["threshold"]) == ("64", "0.1")
    assert check["message"] == "subject S001 has 3 small zones in 1.5 mm"
    record = detail.get_json()["materialization"]
    assert (record["connectivity"], record["region"]["component_id"], record["region"]["n_voxels"]) == (6, 1, 61)
    assert record["source_mask"] == "hidden" and record["excluded_regions"] == [{"region_id": "region", "n_voxels": 1}]

    shown = client.get(f"/api/region/{region['rid']}/features/whole?modality=T1").get_json()
    identity = {item["name"]: item["text"] for item in shown["identity"]}
    assert identity["unit_key"] == "S001__E01__R0001__T1" and identity["mask_voxels"] == "64"
    assert identity["source_image"] == "<path>" and identity["subject_id"] == "S001"
    row, = client.get("/api/qc").get_json()["rows"]
    assert row["message"] == check["message"] and row["measured_value"] == "64"

    # Aliases follow a rescan.
    support.write_csv(manifest, [row for row in csv.DictReader(manifest.open(encoding="utf-8")) if row["subject_id"] == "6"])
    client.post("/api/rescan")
    assert [row["subject"] for row in client.get("/api/regions").get_json()["regions"]] == ["S001"]
