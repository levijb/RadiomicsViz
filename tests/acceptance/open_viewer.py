"""Drive the installed File menu in Chromium with synthetic picker responses."""

import json
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import click_world, observe_renderer, page_at, viewer_process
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
        choices.write_text(json.dumps({
            "image": [[scans / "image.nii.gz"], [scans / "absent.nii.gz"], [scans / "image.nii.gz"]],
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

                def pick(action):
                    menu.click()
                    page.get_by_role("button", name=action + "…", exact=True).click()

                expect(multi).to_have_attribute("aria-pressed", "true")
                expect(canvas).to_be_visible()
                expect(page.locator("#readout")).to_be_empty()
                assert canvas.bounding_box()["height"] > page.viewport_size["height"] * 0.85
                assert menu.bounding_box()["x"] < page.get_by_role("heading", level=1).bounding_box()["x"]
                expect(page.locator(".results-canvas")).to_have_css("background-color", "rgb(0, 0, 0)")
                assert not calls.exists()
                menu.click()
                expect(page.get_by_role("button", name="Add mask / segmentation…", exact=True)).to_be_disabled()
                menu.press("Escape")
                assert not calls.exists()

                pick("Open background image")
                expect(page.locator("#world-go")).to_be_enabled()
                expect(multi).to_have_attribute("aria-pressed", "true")
                observe_renderer(page)
                for action, name, value in (
                    ("Add mask / segmentation", "left.nii.gz", 1),
                    ("Add mask / segmentation", "zones.nii.gz", 7),
                    ("Add quantitative map", "cropped.nrrd", 41.25),
                ):
                    pick(action)
                    panel = layer_panel(page, name)
                    panel.get_by_role("button", name="Confirm aligned space").click()
                    expect(panel.locator(".manual-relationship")).to_have_text("Showing " + name)
                    click_world(page, (18, -12, 38))
                    expect(page.locator("#readout")).to_contain_text("World (RAS mm)  18, -12, 38")
                    expect(page.locator("#readout")).to_contain_text("image.nii.gz  87")
                    expect(page.locator("#readout")).to_contain_text(f"{name}  {value}")
                expect(page.locator("#manual-layers fieldset")).to_have_count(3)
                pick("Add mask / segmentation")
                expect(status).to_be_empty()
                pick("Open background image")
                expect(status).to_contain_text("selection is no longer available")
                pick("Open Compute results")
                expect(status).to_contain_text("Results index")
                expect(page.locator("#manual-layers fieldset")).to_have_count(3)
                expect(layer_panel(page, "left.nii.gz").locator(".manual-relationship")).to_have_text("Showing left.nii.gz")
                print("Empty Multi workspace and File menu. Loose overlay readouts 1, 7, 41.25, with cancellation and invalid selection recovery.")

                pick("Open Compute results")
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
        finally:
            browser.close()
        assert snapshot_tree(study) == before


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
