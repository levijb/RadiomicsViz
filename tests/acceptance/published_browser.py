"""Browse independently renamed, synthetic publications using the installed wheel."""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import page_at, server
from fixtures import snapshot_tree

VISIT = "20261201"
LATER_VISIT = "20261208"
EMPTY_VISIT = "20261210"
LANDMARK = (2, 3, 1)
WORLD = (38, -14, 72)
AFFINE = np.array([[0, -2, 0, 44], [3, 0, 0, -20], [0, 0, 4, 68], [0, 0, 0, 1]])


def write_scan(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    series = isinstance(value, tuple)
    image = np.zeros((5, 5, 5, len(value)) if series else (5, 5, 5), dtype=np.int16)
    image[LANDMARK] = value
    nifti = nib.Nifti1Image(image, AFFINE)
    nifti.header.set_xyzt_units("mm", "sec")
    nib.save(nifti, path)


def publication(root, *, bids):
    def visit(subject, date, scans, *, empty=False):
        prefix = f"sub-{subject}_ses-{date}"
        folder = root / f"sub-{subject}" / f"ses-{date}" if bids else root / "Subjects" / subject / date
        folder.mkdir(parents=True)
        sessions = [date, date + "_2"] if date == VISIT and subject == "S002" else [date]
        manifest = {"subject_id": subject, "session": date, "sessions": [
            {"session": source, "conversion_receipt_id": f"synthetic-{source}"} for source in sessions],
            "roles": {}, "files": [], "omitted": []}
        if bids:
            manifest["layout"] = "bids"
        for role, token, suffix, value, fate, source_session in scans:
            default_dir = f"OTHER/{role}" if fate == "alternative" else role
            path = (f"{prefix}_{suffix}" if bids else f"{subject}_{date}_{role}_{token}.nii.gz")
            path = f"{'dwi' if role == 'DWI' else 'anat'}/{path}" if bids else f"{default_dir}/{path}"
            source = f"Subjects/{subject}/{source_session}/{role}/{token}.nii.gz"
            entry = {"path": path, "source": source, "role": role, "fate": fate}
            if value is not None:
                write_scan(folder / path, value)
            if bids and fate == "alternative":
                # BIDS omits extras. The unlisted T1-looking file tests that browsing never glob-falls back.
                manifest["omitted"].append({"source": source, "reason": "not_selected"})
                continue
            if bids:
                entry.update(status="standard", candidate_id=token)
            manifest["files"].append(entry)
            if fate != "alternative":
                manifest["roles"][role] = {"outcome": "kept_all" if fate == "kept" else "selected",
                                           "candidate_id": token}
        if empty:
            manifest["roles"]["T1"] = {"outcome": "review_required"}
        (folder / (".selection.json" if bids else "selection.json")).write_text(
            json.dumps(manifest), encoding="utf-8")

    visit("S001", VISIT, [("T1", "first-subject", "T1w.nii.gz", 327, "selected", VISIT)])
    visit("S002", VISIT, [
        ("T1", "chosen", "T1w.nii.gz", 137, "selected", VISIT),
        ("T1_POST", "post", "ce-gad_T1w.nii.gz", 211, "selected", VISIT),
        ("FLAIR", "afternoon", "FLAIR.nii.gz", 43, "selected", VISIT + "_2"),
        ("DWI", "acq-a_run-01", "acq-a_run-01_dwi.nii.gz", (17, 31), "kept", VISIT + "_2"),
        ("DWI", "acq-b_run-02", "acq-b_run-02_dwi.nii.gz", (20, 33), "kept", VISIT + "_2"),
        ("T1", "decoy", "run-99_T1w.nii.gz", 999, "alternative", VISIT),
    ])
    visit("S002", LATER_VISIT, [
        ("T1", "absent-file", "T1w.nii.gz", None, "selected", LATER_VISIT),
        ("FLAIR", "follow-up", "FLAIR.nii.gz", 58, "selected", LATER_VISIT),
        ("T1", "decoy", "run-99_T1w.nii.gz", 998, "alternative", LATER_VISIT),
    ])
    visit("S002", EMPTY_VISIT, [], empty=True)


def choose(page, field, label):
    box = page.locator(f"#dataset-{field}")
    option = box.locator("option:enabled").filter(has_text=label)
    expect(option).to_have_count(1)
    with page.expect_navigation(wait_until="load"):
        box.select_option(value=option.get_attribute("value"))


def sample(page, role, value):
    expect(page.locator("#readout")).to_contain_text(role)
    for axis, coordinate in zip("ras", WORLD):
        page.locator(f"#world-{axis}").fill(str(coordinate))
    page.locator("#world-go").click()
    readout = page.locator("#readout")
    expect(readout).to_contain_text("Position (RAS mm)  38, -14, 72")
    expect(readout).to_contain_text(re.compile(rf"^{role}.*  {value}$", re.MULTILINE))


def browse(browser, exe, work, root, *, bids):
    with server(exe, ["--dataset", root], work) as url, page_at(browser, url) as page:
        expect(page.locator("#dataset-subject option:enabled")).to_have_text(["Choose a subject", "S001", "S002"])
        choose(page, "subject", re.compile(r"^S001$"))
        choose(page, "visit", re.compile(rf"^{VISIT}$"))
        choose(page, "image", re.compile(r"^T1 ·"))
        sample(page, "T1", 327)
        choose(page, "subject", re.compile(r"^S002$"))
        expect(page.locator("#dataset-visit option:enabled")).to_have_text(
            ["Choose a visit", VISIT, LATER_VISIT, EMPTY_VISIT])
        choose(page, "visit", re.compile(rf"^{VISIT}$"))
        choose(page, "image", re.compile(r"^T1 ·"))
        sample(page, "T1", 137)
        print(f"Chromium {browser.version} read S002/{VISIT}/T1 = 137 at RAS {WORLD} in {root.name}.", flush=True)
        choose(page, "image", re.compile(r"^Postcontrast T1"))
        sample(page, "Postcontrast T1", 211)
        choices = page.locator("#dataset-image option:enabled")
        expect(choices.filter(has_text=re.compile(r"^DWI ·"))).to_have_count(2)
        choose(page, "image", re.compile(r"^DWI ·.*acq-b_run-02"))
        sample(page, "DWI", 20)
        page.locator("#frame-index").press("ArrowRight")
        expect(page.locator("#frame-position")).to_contain_text("2 / 2")
        sample(page, "DWI", 33)
        choose(page, "visit", re.compile(rf"^{LATER_VISIT}$"))
        # Back returns to the last image, and the choosers name it again.
        page.go_back()
        sample(page, "DWI", 20)
        expect(page.locator("#dataset-visit option:checked")).to_have_text(VISIT)
        expect(page.locator("#dataset-image option:checked")).to_contain_text("acq-b_run-02")
        page.go_forward()
        expect(page.locator("#dataset-visit option:checked")).to_have_text(LATER_VISIT)
        expect(choices.filter(has_text=re.compile(r"^T1 ·"))).to_have_count(0)
        expect(page.locator("#dataset-status")).to_contain_text("T1 has no available selected image")
        expect(page.locator("#gl")).to_have_count(0)
        expect(choices.filter(has_text="OTHER")).to_have_count(0 if bids else 1)
        if not bids:
            choose(page, "image", re.compile(r"^OTHER · T1 ·"))
            sample(page, "OTHER · T1", 998)
        choose(page, "image", re.compile(r"^FLAIR ·"))
        sample(page, "FLAIR", 58)
        choose(page, "visit", re.compile(rf"^{EMPTY_VISIT}$"))
        expect(page.locator("#dataset-image")).to_be_disabled()
        expect(page.locator("#dataset-status")).to_contain_text("No published NIfTI images")
        expect(page.locator("#gl")).to_have_count(0)


def main(exe):
    with tempfile.TemporaryDirectory(prefix="published-browser-") as temp, sync_playwright() as runtime:
        work = Path(temp)
        browser = runtime.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for bids, name in [(False, "renamed archive one"), (True, "renamed archive two")]:
                original = work / ("BIDS" if bids else "Selected")
                root = work / name
                publication(original, bids=bids)
                original.rename(root)
                before = snapshot_tree(root)
                browse(browser, exe, work, root, bids=bids)
                assert snapshot_tree(root) == before, name
                report = work / (name + " reports")
                report.mkdir()
                (report / "selection_volumes.csv").write_text(
                    "role,selected_path,published\nT1,planned-T1.nii.gz,false\n", encoding="utf-8")
                before = snapshot_tree(report)
                diagnostic = subprocess.run([exe, "view", "--dataset", report, "--no-browser"], cwd=work,
                                            capture_output=True, text=True, timeout=30)
                assert diagnostic.returncode == 1, diagnostic
                assert "report-only" in diagnostic.stderr and "--publish" in diagnostic.stderr, diagnostic
                assert "http://" not in diagnostic.stdout and snapshot_tree(report) == before
        finally:
            browser.close()
        print("Both publication trees unchanged. T1 alternatives, empty visits, and report-only output verified.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
