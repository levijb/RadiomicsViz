"""Chromium regressions for report ordering, map inventory, and background recovery."""

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import page_at, server, viewer_process
from manual_workspace import SHAPE, displayed, masks, pick, ready, volume
from map_folder import TRACE
from open_viewer import PICKER_DRIVER
from results_integrity import hold_response, refresh, released, wait_held
from zone_fixtures import indexed


def reports(browser, work, exe):
    root = work / "results"
    fixture = indexed(root)
    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    for id_, name, text in (("a", "QC A", "FIRST QC"), ("b", "QC B", "SECOND QC")):
        path = f"reports/{id_}.txt"
        (root / path).write_text(text, encoding="utf-8")
        spec["artifacts"].append(dict(id=id_, name=name, path=path, role="recorded_qc"))
    fixture.source.write_text(json.dumps(spec), encoding="utf-8")

    with server(exe, fixture.args, work) as url, page_at(browser, url) as page:
        metadata = page.request.get(urljoin(url, "/api/results")).json()
        rid = next(report["id"] for report in metadata["artifacts"] if report["name"] == "QC A")
        path = f"/api/results/report/run/{rid}"
        panel = page.locator("#results-report")
        first = page.get_by_role("button", name="QC A", exact=True)
        second = page.get_by_role("button", name="QC B", exact=True)

        def race(action=None, status=200):
            with hold_response(page, path):
                first.click()
                wait_held(page, status)
                if action:
                    action()
                    expect(panel).to_be_hidden()
                second.click()
                expect(panel).to_have_text("SECOND QC")
            released(page)
            expect(panel).to_have_text("SECOND QC")

        race()
        route = "**" + path
        page.route(route, lambda request: request.fulfill(status=422, json={"message": "Old QC failure"}))
        race(status=422)
        page.unroute(route)
        race(lambda: refresh(page))

        regions = page.locator("#results-region")
        next_region = metadata["regions"][1]["id"]
        race(lambda: regions.select_option(next_region))
        with hold_response(page, path):
            first.click()
            wait_held(page)
            page.evaluate('document.dispatchEvent(new Event("viewer-study-stale"))')
            expect(panel).to_be_hidden()
        released(page)
        expect(panel).to_be_empty()
        print("QC B survived delayed QC A success and error. Refresh, region changes and stale-study events invalidated pending reports.")


def manual(browser, work, python):
    root = work / "manual"
    a = volume(root, "Available A.nii", np.full(SHAPE, 10, np.int16))
    b = volume(root, "Missing B.nii", np.full(SHAPE, 90, np.int16))
    keep = volume(root, "A mask.nii", np.full(SHAPE, 7, np.uint8))
    drop = volume(root, "A unchecked mask.nii", np.full(SHAPE, 2, np.uint8))
    other = volume(root, "B mask.nii", np.full(SHAPE, 5, np.uint8))
    first = volume(root / "maps", "First map.nii", np.full(SHAPE, 41.25, np.float32))
    second = volume(root / "maps", "Second map.nii", np.full(SHAPE, 12.5, np.float32))
    choices = work / "choices.json"
    choices.write_text(json.dumps({
        "image": [[a], [b]], "segmentation": [[keep, drop], [other]], "map-folder": [[first.parent]],
    }, default=str), encoding="utf-8")
    trace = work / "trace.txt"
    env = dict(os.environ, RVZ_TEST_VOLUME_TRACE=str(trace))
    command = [python, "-I", "-c", TRACE + PICKER_DRIVER, choices, work / "calls"]
    with viewer_process(command, work, env=env) as url, page_at(browser, url) as page:
        pick(page, "Open background image…")
        ready(page, a.name)
        pick(page, "Add mask / segmentation…")
        displayed(page, keep.name)
        dropped = displayed(page, drop.name)
        select = page.locator("#manual-map")
        readout = page.locator("#readout")
        with hold_response(page, "/api/files"):
            pick(page, "Add folder…")
            wait_held(page)
            masks(page, drop.name, False)
            expect(dropped).to_have_count(0)
            expect(page.locator("#file-status")).to_contain_text("Added 2 of 2 map files")
        released(page)
        expect(select.locator("option")).to_have_text(["Select a map", first.name, second.name])
        expect(select).to_have_value("")
        expect(page.locator("#manual-mask-files input:checked")).to_have_count(1)
        expect(readout).to_contain_text(f"{keep.name}  |  Label: 7")
        expect(readout).not_to_contain_text(drop.name)
        logged = trace.read_text(encoding="utf-8")
        assert f"voxels {first.name}" not in logged and f"voxels {second.name}" not in logged
        select.select_option(label=first.name)
        displayed(page, first.name)
        expect(readout).to_contain_text(f"{first.name}  |  Voxel value: 41.25")
        print("Delayed folder response listed both maps once, kept the latest mask selection, and decoded a map only on selection.")

        pick(page, "Open background image…")
        ready(page, b.name)
        pick(page, "Add mask / segmentation…")
        displayed(page, other.name)
        b.unlink()
        page.reload()
        expect(page.locator("#manual-message")).to_contain_text("volume file is missing")
        history = page.locator("#manual-background")
        expect(history).to_be_enabled()
        expect(history.locator("option")).to_have_text(["None", a.name, b.name])
        expect(select).to_be_disabled()
        expect(page.locator("#manual-masks")).to_be_disabled()
        expect(page.locator("#world-go")).to_be_disabled()
        history.select_option(label=a.name)
        ready(page, a.name)
        expect(page.locator("#background-readout")).to_have_text(f"{a.name}  |  Voxel intensity: 10")
        expect(readout).to_contain_text(f"{keep.name}  |  Label: 7")
        expect(readout).to_contain_text(f"{first.name}  |  Voxel value: 41.25")
        expect(readout).not_to_contain_text(other.name)
        expect(readout).not_to_contain_text(drop.name)
        print("Background A remained selectable after B went missing and restored its own mask, map, and intensity.")


def main(exe, python):
    with tempfile.TemporaryDirectory(prefix="rvz-review-interactions-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        reports(browser, work, exe)
        manual(browser, work, python)
        browser.close()


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
