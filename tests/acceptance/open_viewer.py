"""Drive the installed File menu in Chromium with synthetic picker responses."""

import json
import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, observe_renderer, page_at, viewer_process
from fixtures import direct_files, snapshot_tree
from zone_click import central, click_label, setup
from zone_fixtures import indexed


PICKER_DRIVER = """
import json, sys, time
from pathlib import Path
from unittest.mock import patch
from radiomicviz.cli import main
responses = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
calls = Path(sys.argv[2])
def choose(role):
    with calls.open("a", encoding="utf-8") as log:
        print(role, file=log)
    choice = responses[role].pop(0)
    if isinstance(choice, dict):
        deadline = time.monotonic() + 15
        while not Path(choice["release"]).exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("test picker was not released")
            time.sleep(0.025)
        choice = choice["paths"]
    return [Path(path) for path in choice]
with patch("radiomicviz.viewer.desktop_picker.choose_paths", choose), patch("webbrowser.open"):
    main(args=["view"])
"""


def layer_panel(page, name):
    return page.locator("#manual-layers fieldset").filter(
        has=page.locator("legend").get_by_text(name, exact=True),
    )


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-open-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        study = work / "test study"
        scans = study / "scans"
        layers = study / "segmentation output"
        layers.mkdir(parents=True)
        direct_files(scans)
        for name in ("left.nii.gz", "zones.nii.gz", "cropped.nrrd"):
            (scans / name).rename(layers / name)
        fixture = indexed(study / "bundle")
        fixture.write_rows(adverse=True)
        before = snapshot_tree(study)
        choices = work / "choices.json"
        calls = work / "dialog calls.txt"
        release = work / "cancel-initial-picker"
        image, missing = scans / "image.nii.gz", scans / "absent.nii.gz"
        choices.write_text(json.dumps({
            "image": [{"release": release, "paths": []}, [missing], [image], [], [missing], [image]],
            "segmentation": [[layers / "left.nii.gz"], [layers / "zones.nii.gz"], []],
            "map": [[layers / "cropped.nrrd"]],
            "results": [[scans], [fixture.source.parent], []],
        }, default=str), encoding="utf-8")

        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            command = [python, "-I", "-c", PICKER_DRIVER, choices, calls]
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                menu = page.locator("#viewer-file summary")
                status = page.locator("#file-status")
                multi = page.get_by_role("button", name="Multi", exact=True)
                canvas = page.get_by_label("Image viewer")
                canvas_status = page.locator("#canvas-status")
                idle = "Drop a file here, or click File to begin."

                def pick(action):
                    menu.click()
                    page.get_by_role("button", name=action + "…", exact=True).click()

                def pick_and_watch_load(action, resource):
                    pending = []
                    page.route(resource, lambda route: pending.append(route), times=1)
                    with page.expect_request(resource):
                        pick(action)
                    expect(canvas_status).to_be_visible()
                    expect(canvas_status).to_have_text("Loading…")
                    assert page.evaluate("window.canvasMessages") == ["Loading…"]
                    route, = pending
                    route.continue_()
                    expect(canvas_status).to_be_hidden()

                expect(multi).to_have_attribute("aria-pressed", "true")
                expect(canvas).to_be_visible()
                expect(page.locator("#readout")).to_be_empty()
                assert canvas.bounding_box()["height"] > page.viewport_size["height"] * 0.85
                assert menu.bounding_box()["x"] < page.get_by_role("heading", level=1).bounding_box()["x"]
                expect(page.locator(".results-canvas")).to_have_css("background-color", "rgb(0, 0, 0)")
                expect(canvas_status).to_be_visible()
                expect(canvas_status).to_have_text(idle)
                assert canvas_status.evaluate("""status => {
                  const range = document.createRange();
                  range.selectNodeContents(status);
                  const text = range.getBoundingClientRect();
                  const canvas = document.getElementById("gl").getBoundingClientRect();
                  return Math.abs((text.left + text.right - canvas.left - canvas.right) / 2) <= 1
                    && Math.abs((text.top + text.bottom - canvas.top - canvas.bottom) / 2) <= 1;
                }"""), "Idle message should be centered over the canvas"
                if screenshot := os.environ.get("RVZ_EMPTY_VIEWER_SCREENSHOT"):
                    page.screenshot(path=screenshot)
                assert not calls.exists()
                menu.click()
                expect(page.get_by_role("button", name="Add mask / segmentation…", exact=True)).to_be_disabled()
                menu.press("Escape")
                assert not calls.exists()

                pick("Open background image")
                expect(status).to_contain_text("Select a file/folder in file explorer")
                expect(canvas_status).to_have_text(idle)
                release.touch()
                expect(status).to_be_empty()
                expect(canvas_status).to_have_text(idle)
                pick("Open background image")
                expect(status).to_contain_text("Choose it again")
                expect(canvas_status).to_have_text(idle)

                page.add_init_script("""
                  window.canvasMessages = [];
                  new MutationObserver(() => {
                    const status = document.getElementById("canvas-status");
                    if (status && !status.hidden && window.canvasMessages.at(-1) !== status.textContent) {
                      window.canvasMessages.push(status.textContent);
                    }
                  }).observe(document, {subtree: true, childList: true, attributes: true, attributeFilter: ["hidden"]});
                """)
                pick_and_watch_load("Open background image", "**/api/files/*")
                expect(page.locator("#world-go")).to_be_enabled()
                expect(page.locator("#background-readout")).to_contain_text(image.name)
                displayed = canvas.screenshot()
                pick("Open background image")
                expect(status).to_be_empty()
                expect(canvas_status).to_be_hidden()
                expect(page.locator("#image-name")).to_have_text(image.name)
                assert canvas.screenshot() == displayed, "Cancel should preserve the displayed image"
                expect(multi).to_have_attribute("aria-pressed", "true")
                observe_renderer(page)
                for action, name, value in (
                    ("Add mask / segmentation", "left.nii.gz", 1),
                    ("Add mask / segmentation", "zones.nii.gz", 7),
                    ("Add file", "cropped.nrrd", 41.25),
                ):
                    pick(action)
                    panel = layer_panel(page, name)
                    expect(panel.locator(".color-trigger")).to_be_visible()
                    expect(panel.locator(".layer-warning")).to_have_count(0)
                    click_world(page, (18, -12, 38))
                    expect(page.locator("#position")).to_have_text("Position (RAS mm)  18, -12, 38")
                    expect(page.locator("#background-readout")).to_have_text("image.nii.gz  |  Voxel intensity: 87")
                    quantity = "Voxel value" if action == "Add file" else "Label"
                    expect(page.locator("#readout")).to_contain_text(f"{name}  |  {quantity}: {value}")
                expect(page.locator("#manual-layers fieldset")).to_have_count(3)
                pick("Add mask / segmentation")
                expect(status).to_be_empty()
                pick("Open background image")
                expect(status).to_contain_text("selection is no longer available")
                pick("Open Compute results")
                expect(status).to_contain_text("Results index")
                expect(page.locator("#manual-layers fieldset")).to_have_count(3)
                expect(layer_panel(page, "left.nii.gz").locator(".color-trigger")).to_be_visible()
                print("Empty Multi workspace and File menu. Loose overlay readouts 1, 7, 41.25, with cancellation and invalid selection recovery.")

                pick_and_watch_load("Open Compute results", "**/api/results")
                expect(page.locator("#results-region option")).to_have_count(2)
                expect(multi).to_have_attribute("aria-pressed", "true")
                setup(page, fixture)
                click_label(page, 3)
                central(page, fixture)
                page.get_by_role("button", name="qc", exact=True).click()
                expect(page.locator("#results-report")).to_contain_text("Synthetic indexed QC record")
                pick("Open Compute results")
                expect(status).to_be_empty()
                central(page, fixture)
                pick("Open background image")
                expect(page.locator("#world-go")).to_be_enabled()
                expect(page.locator("#manual-layers fieldset")).to_have_count(3)
                expect(page.locator("#zone-result")).to_have_count(0)
                expect(page.locator("#results-report")).to_have_count(0)
                expect(page.locator("#readout")).not_to_contain_text("Fixed k2")
                expect(menu).to_be_visible()
                print("Results: recorded QC and label 2 / zone 1 / T1 Mean 12.5. Cancel kept the measurement. Manual layers restored without recorded results.")

                menu.click()
                page.get_by_role("button", name="Clear workspace", exact=True).click()
                expect(canvas_status).to_be_visible()
                expect(canvas_status).to_have_text(idle)
                expect(page.locator("#readout")).to_be_empty()
                print("Centered idle message, image and results loading without an idle flash, "
                      "initial and subsequent cancellation, invalid selection recovery, and idle after Clear workspace.")
        finally:
            browser.close()
        assert snapshot_tree(study) == before


if __name__ == "__main__":
    check(installed(sys.argv[1]))
