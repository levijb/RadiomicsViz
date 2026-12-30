"""Verify lazy, read-only quantitative map folder imports in the installed viewer."""

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, viewer_process
from fixtures import snapshot_tree
from manual_workspace import SHAPE, displayed, footer, pick, ready, sample, snapshot, volume
from open_viewer import PICKER_DRIVER


TRACE = """
import os
from pathlib import Path
from radiomicviz.viewer import inputs, manual
from radiomicviz.viewer._volumes import VolumeStore
trace = Path(os.environ["RVZ_TEST_VOLUME_TRACE"])
inspect = inputs._inspect_source
layer = VolumeStore.layer
def log(kind, path):
    with trace.open("a", encoding="utf-8") as stream:
        print(kind, path.name, file=stream)
def inspect_source(path):
    log("header", path)
    return inspect(path)
def read_layer(self, path, **kwargs):
    log("voxels", path)
    return layer(self, path, **kwargs)
inputs._inspect_source = manual._inspect_source = inspect_source
VolumeStore.layer = read_layer
"""


def files(root):
    base_name = "An unusually long synthetic background filename for checking the toolbar readout.nii"
    base = volume(root, base_name, np.indices(SHAPE).sum(axis=0).astype(np.int16))
    alternate = volume(root, "Alternate.nii", np.ones(SHAPE, np.int16))
    mask = volume(root, "ROI.nii", np.ones(SHAPE, np.uint8))
    folder_a = root / "thalamus" / "voxelwise" / "b32" / "T1"
    folder_b = root / "lesions" / "voxelwise" / "b32" / "T1"
    x = np.indices(SHAPE)[0].astype(np.float32)
    for folder, values in [(folder_a, (x - 12) * 2 + 6.25), (folder_b, x ** 2 / 2 + 34.25)]:
        volume(folder, "Map 000.nii", values)
        for index in range(1, 91):
            volume(folder, f"Map {index:03d}.nii", np.full(SHAPE, -7.5, np.float32))
        volume(folder, "Map 091.NII", np.full(SHAPE, 41.25, np.float32))
    failures = root / "Invalid candidates"
    broken = volume(failures, "Map broken.nii", np.zeros(SHAPE, np.float32))
    with broken.open("r+b") as handle:
        handle.truncate(352)
    volume(failures, "Map disjoint.nii", np.ones(SHAPE, np.float32), (90, 0, 0))
    (folder_a / "features.json").write_text("{}", encoding="utf-8")
    volume(folder_a, "Nested/Nested map.nii", np.ones(SHAPE, np.float32))
    loose = volume(root, "Loose mean.nii", np.full(SHAPE, 13.5, np.float32))
    unsupported = root / "Unsupported folder"
    unsupported.mkdir()
    (unsupported / "ignored.csv").write_text("value", encoding="utf-8")
    empty = root / "Empty folder"
    empty.mkdir()
    try:
        (folder_a / "Map external link.nii").symlink_to(loose)
    except OSError as error:
        print(f"External-link fixture skipped because the host blocked file links: {error.winerror if os.name == 'nt' else error.errno}")
    choices = {"image": [[base], [alternate]], "segmentation": [[mask]],
               "map-folder": [[folder_a], [folder_b], [folder_a], [folder_b], [],
                              [empty], [unsupported], [failures]],
               "map": [[loose]]}
    return choices, base, mask, loose


def examine_inventory(page):
    token = page.locator("body").get_attribute("data-study")
    response = page.request.get(urljoin(page.url, "/api/files"), headers={"X-RadiomicsViz-Study": token})
    assert response.ok
    return response.json()


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-map-folder-") as temp, sync_playwright() as pw:
        work = Path(temp)
        root = work / "synthetic"
        choices, base, mask, loose = files(root)
        before = snapshot_tree(root)
        responses, trace = work / "choices.json", work / "trace.txt"
        responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
        env = dict(os.environ, RVZ_TEST_VOLUME_TRACE=str(trace))
        command = [python, "-I", "-c", TRACE + PICKER_DRIVER, responses, work / "calls"]
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            with viewer_process(command, work, env=env) as address, page_at(browser, address) as page:
                pick(page, "Open background image…")
                ready(page, base.name)
                pick(page, "Add mask / segmentation…")
                displayed(page, mask.name)
                maps = page.locator("#manual-map")
                folder = page.locator("#manual-map-collection")
                status = page.locator("#file-status")
                label = page.locator("#manual-map-description")
                readout = page.locator("#readout")
                feature = "Map 000.nii"
                center = (0, 0, 0)
                page.locator("#world-go").click()

                page.get_by_role("button", name="Add folder or file", exact=True).click()
                page.get_by_role("button", name="Add folder…", exact=True).click()
                expect(status).to_contain_text("Added 92 of 92 map files")
                expect(status).to_contain_text("Skipped")
                expect(folder.locator("option:checked")).to_have_text("T1")
                expected = ["Select a map", *[f"Map {n:03d}.nii" for n in range(91)], "Map 091.NII"]
                expect(maps.locator("option")).to_have_text(expected)
                assert "header Map " not in trace.read_text(encoding="utf-8")
                assert "voxels Map " not in trace.read_text(encoding="utf-8")
                maps.select_option(label=feature)
                displayed(page, feature).get_by_role("slider", name=feature + " opacity", exact=True).fill("1")
                expect(status).not_to_contain_text("Select a map to display it")
                expect(status).to_contain_text("Skipped")
                expect(status).to_have_attribute("data-severity", "warning")
                expect(readout).to_contain_text("Map 000.nii  |  Voxel value: 6.25")
                expect(readout).to_contain_text("ROI.nii  |  Label: 1")
                a_pixel = sample(page, [center])[0]

                pick(page, "Add folder…")
                expect(folder.locator("option:checked")).to_have_text("T1 · lesions")
                expect(folder.locator("option")).to_have_text(["T1 · thalamus", "T1 · lesions"])
                expect(maps.locator("option")).to_have_text(expected)
                expect(maps).to_have_value("")
                expect(label).to_have_text("Displayed · T1 · thalamus · Map 000.nii")
                expect(readout).to_contain_text("Voxel value: 6.25")
                inventory = examine_inventory(page)
                all_maps = [entry for entry in inventory["files"] if entry["kind"] == "map"]
                assert len({entry["id"] for entry in all_maps}) == 184
                assert all("size" not in entry for entry in all_maps)
                assert "voxels Map 050.nii" not in trace.read_text(encoding="utf-8")
                if page.evaluate("CSS.supports('appearance: base-select')"):
                    folder.click()
                    page.wait_for_function("() => document.querySelector('#manual-map-collection').matches(':open')")
                    snapshot(page, "map-two-folder-chooser")
                    page.keyboard.press("Escape")
                    maps.click()
                    page.wait_for_function("() => document.querySelector('#manual-map').matches(':open')")
                    snapshot(page, "map-feature-chooser")
                    page.keyboard.press("Escape")
                maps.select_option(label=feature)
                expect(label).to_have_text("Displayed · T1 · lesions · Map 000.nii")
                expect(readout).to_contain_text("Voxel value: 106.25")
                expect(readout).to_contain_text("ROI.nii  |  Label: 1")
                assert sample(page, [center])[0] != a_pixel
                snapshot(page, "map-folder-b-displayed")

                pick(page, "Add folder…")
                expect(status).to_have_text("Folder already loaded · 92 maps available. Skipped 1 unsupported or unavailable files."
                                            if not (choices["map-folder"][0][0] / "Map external link.nii").is_symlink()
                                            else "Folder already loaded · 92 maps available. Skipped 2 unsupported or unavailable files.")
                expect(folder.locator("option:checked")).to_have_text("T1 · thalamus")
                expect(maps).to_have_value("")
                maps.select_option(label=feature)
                expect(readout).to_contain_text("Voxel value: 6.25")
                assert sample(page, [center])[0] == a_pixel
                pick(page, "Add folder…")
                expect(status).to_have_text("Folder already loaded · 92 maps available")
                expect(status).not_to_have_attribute("data-severity", "error")
                assert status.evaluate("element => !element.getAnimations().length")
                expect(folder.locator("option:checked")).to_have_text("T1 · lesions")
                expect(maps.locator("option")).to_have_count(93)

                with page.expect_response("**/api/open/map-folder") as canceled:
                    pick(page, "Add folder…")
                assert canceled.value.json()["cancelled"]
                expect(status).to_be_empty()
                expect(label).to_have_text("Displayed · T1 · thalamus · Map 000.nii")
                for diagnostic in ("The folder is empty", "No supported top-level maps"):
                    pick(page, "Add folder…")
                    expect(status).to_contain_text(diagnostic)
                    expect(readout).to_contain_text("Voxel value: 6.25")

                pick(page, "Add folder…")
                expect(folder.locator("option:checked")).to_have_text("Invalid candidates")
                for failure, diagnostic in (("Map broken.nii", "voxel data are truncated"),
                                             ("Map disjoint.nii", "disjoint physical extents")):
                    maps.select_option(label=failure)
                    expect(page.locator("#manual-message")).to_contain_text(diagnostic)
                    expect(maps).to_have_value("")
                    expect(label).to_have_text("Displayed · T1 · thalamus · Map 000.nii")
                pick(page, "Add file…")
                displayed(page, loose.name)
                expect(label).to_have_text(f"Displayed · Individual maps · {loose.name}")
                expect(readout).to_contain_text("Voxel value: 13.5")
                for axis, value in zip("ras", ("-2.5", "1.5", "0")):
                    page.locator(f"#world-{axis}").fill(value)
                page.locator("#world-a").press("Enter")
                expect(page.locator("#position")).to_have_text("Position (RAS mm)  -2.5, 1.5, 0")
                footer(page)
                expect(page.locator("#background-readout")).to_contain_text(base.name)
                pick(page, "Open background image…")
                ready(page, "Alternate.nii")
                expect(maps).to_have_value("")
                page.locator("#manual-background").select_option(label=base.name)
                ready(page, base.name)
                expect(label).to_have_text(f"Displayed · Individual maps · {loose.name}")
                expect(readout).to_contain_text("Voxel value: 13.5")
                expect(readout).to_contain_text("ROI.nii  |  Label: 1")
                tested = trace.read_text(encoding="utf-8").splitlines()
                assert {line for line in tested if line.startswith("voxels Map ")} == {
                    "voxels Map 000.nii", "voxels Map broken.nii",
                }, tested
                assert "header Map 050.nii" not in tested

            responses.write_text(json.dumps({"image": [[base]], "map-folder": choices["map-folder"][:2]},
                                            default=str), encoding="utf-8")
            blind = PICKER_DRIVER.replace('main(args=["view"])', 'main(args=["view", "--blind"])')
            with viewer_process([python, "-I", "-c", blind, responses, work / "blind-calls"], work) as address:
                with page_at(browser, address) as page:
                    pick(page, "Open background image…")
                    ready(page, "image 1")
                    for number in (1, 2):
                        pick(page, "Add folder…")
                        expect(page.locator("#manual-map-collection option:checked")).to_have_text(f"Folder {number}")
                    page.locator("#manual-map").select_option(label="map 93")
                    expect(page.locator("#manual-map-description")).to_have_text("Displayed · Folder 2 · map 93")
                    response = json.dumps(examine_inventory(page))
                    assert all(term not in response for term in ("thalamus", "lesions", "Map 000.nii", str(root)))
            print("184 distinct map files, folder A → B → A → B, exact 6.25 / 106.25 pixels and values, "
                  "retained ROI, lazy reads, neutral blind labels, errors, cancellation and background history verified.")
        finally:
            browser.close()
        assert snapshot_tree(root) == before


if __name__ == "__main__":
    check(installed(sys.argv[1]))
