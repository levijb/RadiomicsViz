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
from radiomicviz.viewer.zones import ZoneBinding, ZoneScope  # noqa: E402

NAMED = {"a": ("sub-001", "ses-01", "lesion_001"), "b": ("sub-001", "ses-02", "lesion_001"),
         "c": ("sub-0012", "ses-01", "liver")}
NUMBERED = {"a": ("1", "2", "3"), "b": ("1", "5", "3"), "c": ("017", "2", "4")}
LONG = {"a": ("100234", "20210304", "128"), "b": ("ABC12", "2", "tumor"), "c": ("ABC12", "20210304", "4321")}
ZEROS = {"a": ("017", "05", "3")}
PUNCTUATED = {"a": ("A#1", "(L)", "_2"), "b": ("12E34", "(R)", "#3")}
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
    (NUMBERED, "subject / 1, region / 4 / T1", None, "subject / S001, region / R0003 / T1"),
    (NUMBERED, "sigma_0.017 mm, volume_1.017", "c", "sigma_0.017 mm, volume_1.017"),
    (PUNCTUATED, "T1_2, T1(L), mask#3, _2x and 12E34", None, "T1R0001, T1E01, maskR0002, _2x and S001"),
    (NUMBERED, 'patient1, sub1T1, session 5, {"subject_id": "1", "roi_id": 4}', None,
     'patientS001, subS001T1, session E02, {"subject_id": "S001", "roi_id": R0003}'),
    (NUMBERED, "Subjects: 1, sessions 5, k2, 3D and 1mm, region 3D, roi_3D, roi_3x3x3, sub-1mm", "a",
     "Subjects: 1, sessions 5, k2, 3D and 1mm, region 3D, roi_3D, roi_3x3x3, sub-1mm"),
    # The path of a file does not hold measurements.
    (NUMBERED, "1_T1.nii.gz, 1_5_3.nii, MR017.nii, patient017T1.nii, 5.017.T1.nii, 1/b2/T1.nii", None,
     "S001_T1.nii.gz, S001_E02_R0002.nii, MRS002.nii, patientS002T1.nii, E02.S002.T1.nii, S001/b2/T1.nii"),
    (NUMBERED, "run 3f017bc9-1d, 017bc9, 1017 and T017", None, "run 3f017bc9-1d, 017bc9, 1017 and T017"),
    # A longer name also counts inside a word.
    (LONG, "ABC12T1, patientABC12, XABC12, ABC123, tumorMask, tumors", "b",
     "S001T1, patientS001, XABC12, ABC123, R0002Mask, tumors"),
    # A long number is an identifier, but in a text about one region only that region's.
    (LONG, "100234: 1100234 voxels, 0.100234, x100234", None, "S001: 1100234 voxels, 0.100234, xS001"),
    (LONG, "100234: 128 mm, b128, 4321 voxels", "a", "S001: R0001 mm, b128, 4321 voxels"),
    (LONG, "128 mm, 100234 voxels, subject 100234, 100234/T1.nii", "b",
     "128 mm, S001 voxels, subject S001, S001/T1.nii"),
    (LONG, "12345.128 mm3, 100234.5 ml, 2.5e-128", "a", "12345.128 mm3, 100234.5 ml, 2.5e-128"),
    (LONG, "T1_100234.2mm.nii, 100234.20210304, ses_20210304.1, a/100234.1/b", "a",
     "T1_S001.2mm.nii, S001.E01, ses_E01.1, a/S001.1/b"),
    (ZEROS, "2.5e-05, 1E05, 017.3 and scan_017.2, patient_017.3T.nii, sub-017.5, 2E-017", None,
     "2.5e-05, 1E05, S001.3 and scan_S001.2, patient_S001.3T.nii, sub-S001.5, 2E-S001"),
    (NUMBERED, "", None, ""),
])
def test_identifiers_are_replaced_as_whole_words(keys, text, rid, expected):
    assert identifier_scrubber(keys, ALIASES)(text, rid) == expected


@pytest.mark.parametrize("columns, text, expected", [
    ("patient SUBJID subjid pid ScanID scanid subject_label patient_number mrn unit_key", "100", "S001"),
    ("patient|Subject No|case number", "100.0", "S001"),
    ("session baseline_session ses", "2", "E01"),
    ("region roiid lesion_id", "3", "R0001"),
    ("matched_patient reference_subject_id", "18", "S002"),
    ("prior_session_id scan_date note", "20260101", "E05"),
    ("patient", "100;3", "S001;R0001"),
    ("scan_id volume_id source_volume measured_value note", "100_T1", "S001_T1"),
    ("accession note", "02", "E01"),
    ("measured_value threshold n_voxels image_volume diagnostics_Size", "54321", "54321"),
    ("n_slices n_subjects mask_voxels voxels_in_region voxels_per_lesion volume_mm3", "100", "100"),
    ("n_subjects habitat_valid patient_age patient_weight_kg grid zone_id zone_name label", "3", "3"),
    ("measured_value image_size diagnostics_Mask_Size", "size=(100, 100, 3)", "size=(100, 100, 3)"),
    ("threshold", ">=100 voxels", ">=100 voxels"),
    ("p diagnostics_Mean session", "2.5e-02", "2.5e-02"),
])
def test_a_table_column_tells_identifiers_from_measurements(columns, text, expected):
    aliases = {**ALIASES, "c": ("S002", "E05", "R0003")}
    scrub = identifier_scrubber({"a": ("100", "02", "3"), "c": ("018", "20260101", "54321")}, aliases)
    for column in columns.split("|") if "|" in columns else columns.split():
        assert (column, scrub(text, "a", column)) == (column, expected)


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
    ((), "file:/home/name/x.nii, file:///home/name/x.nii", "<path>, <path>"),
    ((), "mask:/srv/a/b.nii ->/srv/a/b.nii done./srv/a/b", "mask:<path> -><path> done.<path>"),
    ((), "//server/Private Name/scan.nii, \\\\?\\C:\\Users\\O'Private\\x", "<path>, <path>"),
    ((), "cannot open /srv/Private Name/a b/scan.nii: denied", "cannot open <path>: denied"),
    ((), "C:/Users/Private Name/Private Scan.nii.gz is bad", "<path> is bad"),
    ((), "[/srv/a/b.nii] and T1/FLAIR, `/srv/a/b`", "[<path>] and T1/FLAIR, `<path>`"),
    ((), "\\\\?\\UNC\\server\\share\\Private Name\\x.nii is bad", "<path> is bad"),
    ((), "/srv/2026-01-02T10:22:33/a*/x?/b.nii: bad", "<path>: bad"),
    ((), "/srv/Private A. Name T1 of 2026/scan (1).nii: bad", "<path>: bad"),
    # The words after a path stay, unless they lead to a file name.
    ((), "folder /srv/a/b is not writable (see docs/help), D:/a/b differs from T1/FLAIR",
     "folder <path> is not writable (see docs/help), <path> differs from T1/FLAIR"),
    ((), "/srv/a/b does not match /srv/a/c.nii. /srv/a/b failed. See a.log", "<path> does not match <path>. <path> failed. See a.log"),
    ((), "/srv/a/b has no scan.nii", "<path>"),
    ((), "(/srv/a/b) has no scan.nii", "(<path>) has no scan.nii"),
    ((), "/srv/Study (2026) Private Name/scan.nii is bad", "<path> is bad"),
    ((), "'/srv/O'Private/x.nii' or \"file:///srv/Private Name/x\"", "'<path>' or \"<path>\""),
    # Text that only looks like a path stays.
    ((), "T1/FLAIR and/or 1/2/3, 3 mm/s, subjects/a/b, https://example.org/a/b, a \\ b",
     "T1/FLAIR and/or 1/2/3, 3 mm/s, subjects/a/b, https://example.org/a/b, a \\ b"),
    ((), "../a/b, ./a/b, http://localhost:8080/a/b, a \\\\ b", "../a/b, ./a/b, http://localhost:8080/a/b, a \\\\ b"),
    ([(PurePosixPath("data"), "<data>"), (PurePosixPath("/"), "<root>")], "the data/header do not match",
     "the data/header do not match"),
])
def test_machine_paths_are_hidden(roots, text, expected):
    assert path_scrubber(roots)(text) == expected


@pytest.mark.parametrize("text, normal, blind", [
    ("/srv/Private Name/sub-01 failed", "<path> failed", "<path> failed"),
    ("/srv/Proj. Name/scan.nii is bad", "<path>. Name/scan.nii is bad", "<path> is bad"),
    ("/srv/Private, Name/scan.nii is bad", "<path>, Name/scan.nii is bad", "<path> is bad"),
    ("/srv/Chris' Data/scan.nii is bad", "<path>' Data/scan.nii is bad", "<path> is bad"),
    ("/srv/a/b (Private Name) c/x.nii is bad", "<path> (Private Name) c/x.nii is bad", "<path> is bad"),
    ("Data: C:/Users/Private Middle Name/study", "Data: <path> Middle Name/study", "Data: <path>"),
    ("/srv/private de Name/study failed", "<path> de Name/study failed", "<path> failed"),
    ("/srv/a/Study 2026 cohort/Private Name/T1 failed", "<path> 2026 cohort/Private Name/T1 failed", "<path> failed"),
    ("`/srv/a/Private de Name` to (/srv/a/b.raw) or [C:/a b.raw]",) + ("`<path>` to (<path>) or [<path> b.raw]",) * 2,
    ("/srv/Brain Lesion Study/Private Name/scan.nii is bad", "<path> is bad", "<path> is bad"),
    ("/srv/a/private de Li/T1 or /srv/private de Öztürk/x", "<path> de Li/T1 or <path> de Öztürk/x", "<path> or <path>"),
    ("Compare `whole`/habitat features in `tables`",) * 3,
    ("/srv/a/b, Subject 12: empty", "<path>, Subject 12: empty", "<path>, Subject 12: empty"),
    ("/srv/a/Private Name", "<path> Name", "<path>"),
    ("/srv/a differs from T1/FLAIR", "<path> differs from T1/FLAIR", "<path> differs from T1/FLAIR"),
    ("/srv/a/b.nii: T1/FLAIR differ", "<path>: T1/FLAIR differ", "<path>: T1/FLAIR differ"),
    ("Files in /srv/a were read. 12 of 40 failed. ADC is in mm2/s.",) + (
        "Files in <path> were read. 12 of 40 failed. ADC is in mm2/s.",) * 2,
    ("See /srv/out. The T1/FLAIR masks differ.",) + ("See <path>. The T1/FLAIR masks differ.",) * 2,
])
def test_blind_mode_hides_what_may_belong_to_a_path(text, normal, blind):
    assert (path_scrubber()(text), path_scrubber(blind=True)(text)) == (normal, blind)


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

    # A measurement can equal the subject's own number, and another column can repeat that number.
    support.write_csv(manifest, [{**row, "subject_id": "100"} for row in csv.DictReader(manifest.open(encoding="utf-8"))])
    named = {"patient": "100", "Subject No": "100.0", "session": "02", "ScanID": "100", "volume_id": "100_T1"}
    measured = {"mask_voxels": "100", "n_slices": "100", "habitat_valid": "2", "voxels_in_region": "3", "p": "100e-02",
                "image_size": "(100, 64, 2)", "diagnostics_Mask_Size": "(100, 64, 2)", "diagnostics_Mean": "100.5"}
    support.write_csv(table, [{**row, "subject_id": "100", **named, **measured, "diagnostics_Image": source} for row in rows])
    support.write_csv(manifest.with_name("input_checks.csv"), [
        dict(subject_id="100", session_id="2", region_id="3", check_id="region_voxel_count", status="WARN", modality="T1",
             measured_value="size=(100, 64)", threshold=">=100 voxels", message="100: no voxels")])
    client.post("/api/rescan")
    row, = client.get("/api/qc").get_json()["rows"]
    assert [row[key] for key in ("measured_value", "threshold", "message")] == [
        "size=(100, 64)", ">=100 voxels", "S001: no voxels"]
    shown = client.get(f"/api/region/{row['rid']}/features/whole?modality=T1").get_json()
    cells = {item["name"]: item["text"] for item in shown["identity"] + shown["diagnostics"]}
    assert [cells[name] for name in named] == ["S001", "S001", "E01", "S001", "S001_T1"]
    assert {name: cells[name] for name in measured} == measured and cells["diagnostics_Image"] == "<path>"
    support.write_csv(manifest, [{**row, "subject_id": key[0]} for row, key in zip(
        csv.DictReader(manifest.open(encoding="utf-8")), [key for key in keys for _ in range(2)])])

    # Aliases follow a rescan.
    support.write_csv(manifest, [row for row in csv.DictReader(manifest.open(encoding="utf-8")) if row["subject_id"] == "6"])
    client.post("/api/rescan")
    assert [row["subject"] for row in client.get("/api/regions").get_json()["regions"]] == ["S001"]


def test_aliases_differ_from_recorded_names(tmp_path):
    keys = [("S001", "e01", "R0001"), ("S002", "e01", "R0002"), ("S004", "Ex1", "R0003")]
    client = create_app(support.write_handmade_manifest(tmp_path, keys), access_token="test-token", blind=True).test_client()
    client.get("/?token=test-token")
    assert [tuple(row[role] for role in ("subject", "session", "region"))
            for row in client.get("/api/regions").get_json()["regions"]] == [
        ("Sx001", "Exx01", "Rx0001"), ("Sx002", "Exx01", "Rx0002"), ("Sx003", "Exx01", "Rx0003")]


def test_a_zone_has_the_same_id_in_the_list_and_when_selected():
    binding = ZoneBinding(2, "core of ABC12", "core")
    scrub = identifier_scrubber({"a": ("ABC12", "02", "3")}, ALIASES)
    selected = ZoneScope(("ABC12", "02", "3"), "fixed_k2", "b16", (binding,)).select(
        2, "T1", lambda key: {}, visible_region=ALIASES["a"], scrub_text=scrub)
    assert binding.public(scrub)["zone_id"] == selected["identity"]["zone_id"] == "core of S001"


def test_a_long_run_of_slashes_takes_no_time():
    text = "\\" * 100_000 + " " + "/" * 100_000
    assert path_scrubber()(text) == text
