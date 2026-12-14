"""Verify lazy, read-only quantitative map folder imports in the installed viewer."""

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import page_at, viewer_process
from fixtures import snapshot_tree
from manual_workspace import SHAPE, displayed, footer, pick, ready, snapshot, volume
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
    base_name = "An unusually long synthetic background filename for checking the footer readout.nii"
    base = volume(root, base_name, np.indices(SHAPE).sum(axis=0).astype(np.int16))
    alternate = volume(root, "Alternate.nii", np.ones(SHAPE, np.int16))
    folder = root / "Feature maps"
    values = np.full(SHAPE, -7.5, np.float32)
    first = volume(folder, "Map 000.nii", values)
    for index in range(1, 91):
        volume(folder, f"Map {index:03d}.nii", values)
    last = volume(folder, "Map 091 lower.nii", np.full(SHAPE, 41.25, np.float32))
    last = last.rename(folder / "Map 091.NII")
    broken = volume(folder, "Map broken.nii", values)
    with broken.open("r+b") as handle:
        handle.truncate(352)
    far = volume(folder, "Map disjoint.nii", values, (90, 0, 0))
    (folder / "features.json").write_text("{}", encoding="utf-8")
    volume(folder, "Nested/Nested map.nii", values)
    duplicate = volume(root, "Second folder/Map 000.nii", np.full(SHAPE, 13.5, np.float32))
    empty = root / "Empty folder"
    empty.mkdir()
    (empty / "ignored.csv").write_text("value", encoding="utf-8")
    try:
        (folder / "Map external link.nii").symlink_to(duplicate)
    except OSError as error:
        print(f"External-link fixture skipped because Windows blocked file links: {error.winerror if os.name == 'nt' else error.errno}")
    choices = {"image": [[base], [alternate]],
               "map-folder": [[folder], [folder], [], [empty], [duplicate.parent]],
               "map": [[duplicate]]}
    return choices, base, first, last, broken, far


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-map-folder-") as temp, sync_playwright() as pw:
        work = Path(temp)
        root = work / "synthetic"
        choices, base, first, last, broken, far = files(root)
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
                maps = page.locator("#manual-map")
                status = page.locator("#file-status")
                readout = page.locator("#readout")
                page.get_by_role("button", name="Browse for quantitative map").click()
                page.get_by_role("button", name="Add folder…", exact=True).click()
                expect(status).to_contain_text("Added 94 of 94 map files")
                expect(status).to_contain_text("Skipped")
                expect(maps.locator("option")).to_have_count(95)
                expect(maps).to_have_value("")
                names = maps.locator("option").all_text_contents()
                assert names[1:93] == [f"Map {i:03d}.nii" for i in range(91)] + [last.name], names
                assert not any(name.startswith(("Nested", "Map external link")) for name in names)
                assert "header Map " not in trace.read_text(encoding="utf-8")
                assert "voxels Map " not in trace.read_text(encoding="utf-8")
                token = page.locator("body").get_attribute("data-study")
                catalogue = page.request.get(urljoin(page.url, "/api/files"), headers={"X-RadiomicsViz-Study": token})
                assert catalogue.ok and "Feature maps" not in catalogue.text()
                assert all("size" not in entry for entry in catalogue.json()["files"] if entry["kind"] == "map")

                maps.click()
                if page.evaluate("CSS.supports('appearance: base-select')"):
                    page.wait_for_function("() => document.querySelector('#manual-map').matches(':open')")
                    snapshot(page, "manual-map-folder-list")
                    page.keyboard.press("Escape")
                maps.select_option(label=first.name)
                displayed(page, first.name)
                expect(readout).to_contain_text(f"{first.name}  |  Voxel value: -7.5")
                for axis, value in zip("ras", ("-2.5", "1.5", "0")):
                    page.locator(f"#world-{axis}").fill(value)
                page.locator("#world-a").press("Enter")
                expect(readout).to_contain_text("World (RAS mm)  -2.5, 1.5, 0")
                expect(readout).to_contain_text(f"{first.name}  |  Voxel value: -7.5")
                footer(page)
                expect(page.locator("#background-readout")).to_contain_text(base.name)
                maps.select_option(label=last.name)
                displayed(page, last.name)
                expect(readout).to_contain_text(f"{last.name}  |  Voxel value: 41.25")

                for failure, diagnostic in ((broken, "voxel data are truncated"), (far, "disjoint physical extents")):
                    maps.select_option(label=failure.name)
                    expect(page.locator("#manual-message")).to_contain_text(diagnostic)
                    expect(maps.locator("option:checked")).to_have_text(last.name)
                    expect(readout).to_contain_text(f"{last.name}  |  Voxel value: 41.25")
                pick(page, "Add folder…")
                expect(status).to_contain_text("Added 0 of 94")
                expect(maps.locator("option")).to_have_count(95)
                expect(maps.locator("option:checked")).to_have_text(last.name)
                with page.expect_response("**/api/open/map-folder") as canceled:
                    pick(page, "Add folder…")
                assert canceled.value.json()["cancelled"]
                expect(status).to_be_empty()
                expect(readout).to_contain_text(f"{last.name}  |  Voxel value: 41.25")
                pick(page, "Add folder…")
                expect(status).to_contain_text("No supported top-level maps found")
                expect(readout).to_contain_text(f"{last.name}  |  Voxel value: 41.25")
                pick(page, "Add folder…")
                expect(maps.locator("option")).to_have_count(96)
                expect(maps.locator("option:checked")).to_have_text(last.name)
                expect(maps.locator("option").last).to_have_text("Map 000.nii (2)")
                pick(page, "Add file…")
                displayed(page, "Map 000.nii (2)")
                expect(readout).to_contain_text("Map 000.nii (2)  |  Voxel value: 13.5")
                expect(maps.locator("option")).to_have_count(96)
                pick(page, "Open background image…")
                ready(page, "Alternate.nii")
                expect(maps.locator("option")).to_have_count(96)
                expect(maps).to_have_value("")
                page.locator("#manual-background").select_option(label=base.name)
                ready(page, base.name)
                expect(maps.locator("option:checked")).to_have_text("Map 000.nii (2)")
                expect(readout).to_contain_text("Map 000.nii (2)  |  Voxel value: 13.5")
                tested = trace.read_text(encoding="utf-8").splitlines()
                assert {line for line in tested if line.startswith("voxels Map ")} == {
                    f"voxels {first.name}", f"voxels {last.name}", f"voxels {broken.name}",
                }, tested
                assert "header Map 050.nii" not in tested
                print("Folder import indexed 92 valid maps plus individual failures without voxel reads. "
                      "First and last selected maps, signed RAS landmark, duplicate aliases, cancellation, "
                      "failure rollback, and background history verified.", flush=True)
        finally:
            browser.close()
        assert snapshot_tree(root) == before


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(strict=True))
