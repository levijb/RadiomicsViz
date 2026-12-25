"""Verify that the installed File-menu viewer binds requests to the displayed study."""

import json
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, viewer_process
from fixtures import direct_files, snapshot_tree, write_csv, write_json
from open_viewer import PICKER_DRIVER
from zone_click import assert_selected, click_label, field, setup
from zone_fixtures import FEATURE, indexed


def bundle(root, name, mean):
    fixture = indexed(root / name)
    index = json.loads(fixture.source.read_text(encoding="utf-8"))
    index["run"]["id"] = "Synthetic " + name
    write_json(fixture.source, index)
    write_json(fixture.source.parent / "reports/qc.json", {"message": f"Synthetic study {name} QC"})
    main, flair, peripheral, decoys = fixture.rows()
    write_csv(fixture.table, [*decoys, peripheral, flair, {**main, FEATURE: mean}])
    return fixture


def pick(page, action):
    page.locator("#viewer-file summary").click()
    page.get_by_role("button", name=action if action == "Clear workspace" else action + "…", exact=True).click()


def open_bundle(page, name, fixture):
    pick(page, "Open Compute results")
    expect(page.locator("#results-run")).to_contain_text(f"Synthetic {name} ·")
    setup(page, fixture)
    background = page.locator("#results-image")
    background.select_option(label="None")
    expect(background).to_have_value("")
    expect(page.locator("#zone-selection")).to_be_visible()  # It is hidden while the labels load.
    expect(page.locator("#results-legend")).to_contain_text("2 central_habitat")


def qc(page):
    with page.expect_response(lambda response: "/api/results/report/" in response.url) as report:
        page.get_by_role("button", name="qc", exact=True).click()
    return report.value


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-study-tabs-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        root = work / "studies"
        a = bundle(root, "A", "12.5")
        b = bundle(root, "B", "88.75")
        first_files, second_files = root / "first files", root / "second files"
        direct_files(first_files)
        direct_files(second_files)
        second_image = (second_files / "image.nii.gz").rename(second_files / "second image.nii.gz")
        before = snapshot_tree(root)
        choices = work / "choices.json"
        calls = work / "dialog calls.txt"
        release = work / "release-delayed-picker"
        choices.write_text(json.dumps({
            "results": [[a.source.parent], [b.source.parent]],
            "image": [[first_files / "image.nii.gz"], [second_image]],
            "segmentation": [[second_files / "left.nii.gz"]],
            "map-folder": [{"release": release, "paths": [first_files]}],
        }, default=str), encoding="utf-8")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            command = [python, "-I", "-c", PICKER_DRIVER, choices, calls]
            with viewer_process(command, work) as url, page_at(browser, url) as tab1:
                open_bundle(tab1, "A", a)
                click_label(tab1, 3)
                assert_selected(tab1, zone="1", name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value="12.5")
                assert qc(tab1).status == 200
                expect(tab1.locator("#results-report")).to_contain_text("Synthetic study A QC")
                region_and_layer = ("#results-region", "#results-overlay")
                a_ids = [tab1.locator(control).input_value() for control in region_and_layer]

                tab2 = tab1.context.new_page()
                errors = []
                tab2.on("pageerror", lambda error: errors.append(str(error)))
                tab2.goto(tab1.url)
                expect(tab2.locator("#results-run")).to_contain_text("Synthetic A ·")
                open_bundle(tab2, "B", b)
                assert [tab2.locator(control).input_value() for control in region_and_layer] == a_ids

                tab1.bring_to_front()
                tab1.evaluate("""() => {
                  const request = window.requestAnimationFrame, cancel = window.cancelAnimationFrame;
                  const token = -815;
                  const state = window.pendingOpacity = {canceled: false};
                  window.cancelAnimationFrame = id => {
                    if (id === token) state.canceled = true;
                    else cancel(id);
                  };
                  window.requestAnimationFrame = callback => {
                    state.pending = callback;
                    return token;
                  };
                  try {
                    const range = document.querySelector("[data-results-layer=overlay] [data-opacity]");
                    range.value = ".15";
                    range.dispatchEvent(new Event("input", {bubbles: true}));
                  } finally {
                    window.requestAnimationFrame = request;
                  }
                }""")
                assert tab1.evaluate("() => Boolean(window.pendingOpacity.pending)")
                with tab1.expect_response(lambda response: "/zone?" in response.url) as zone:
                    click_label(tab1, 3)
                zone_response = zone.value
                expect(tab1.locator("#study-status")).to_contain_text("Reload")
                assert tab1.evaluate("window.pendingOpacity.canceled"), "A stale study left a pending repaint"
                expect(tab1.locator("#readout")).to_be_empty()
                expect(tab1.locator("#results-report")).to_be_empty()
                report_response = qc(tab1)
                expect(tab1.locator("#results-report")).to_be_hidden()
                print(f"Tab 1 (A) after opening B: zone HTTP {zone_response.status}, "
                      f"QC HTTP {report_response.status}, measurement {field(tab1, FEATURE).all_text_contents()}, "
                      f"report {tab1.locator('#results-report').text_content()!r}.", flush=True)

                tab2.bring_to_front()
                click_label(tab2, 3)
                assert_selected(tab2, zone="1", name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value="88.75")
                assert qc(tab2).status == 200
                expect(tab2.locator("#results-report")).to_contain_text("Synthetic study B QC")
                print("Tab 2 (B): label 2, zone 1, T1 Mean 88.75 and synthetic study B QC.", flush=True)

                assert zone_response.status == report_response.status == 409
                assert zone_response.json()["error"] == report_response.json()["error"] == "stale_study"
                expect(tab1.locator("#results-run")).to_contain_text("Synthetic A ·")
                expect(tab1.locator("#zone-result")).to_be_empty()
                expect(tab1.locator("#results-report")).to_be_empty()
                expect(tab1.locator("#study-status")).to_contain_text("Reload")
                tab1.reload()
                expect(tab1.locator("#results-run")).to_contain_text("Synthetic B ·")

                pick(tab1, "Open background image")
                overlay1 = tab1.locator("#manual-map")
                expect(overlay1).to_be_enabled()
                tab2.reload()
                expect(tab2.locator("#manual-map")).to_be_enabled()
                pick(tab2, "Open background image")
                overlay2 = tab2.locator("#manual-map")
                expect(tab2.locator("#image-name")).to_have_text(second_image.name)
                expect(overlay2).to_be_enabled()
                assert calls.read_text(encoding="utf-8").splitlines() == ["results", "results", "image", "image"]
                with tab1.expect_response(lambda response: response.url.endswith("/api/open/segmentation")) as mask:
                    pick(tab1, "Add mask / segmentation")
                assert mask.value.status == 409
                assert mask.value.json()["error"] == "stale_study"
                expect(tab1.locator("#study-status")).to_contain_text("Reload")
                assert calls.read_text(encoding="utf-8").splitlines() == ["results", "results", "image", "image"]
                expect(tab2.locator("#manual-mask-options input")).to_have_count(0)
                pick(tab2, "Add mask / segmentation")
                expect(tab2.locator("#manual-mask-options input:checked")).to_have_count(1)
                expect(tab2.locator("#readout")).to_contain_text("left.nii.gz")
                assert calls.read_text(encoding="utf-8").splitlines()[-1] == "segmentation"
                tab2.locator("#manual-background").select_option(label="image.nii.gz")
                expect(tab2.locator("#image-name")).to_have_text("image.nii.gz")
                with tab1.expect_response(lambda response: response.url.endswith("/api/open/segmentation")) as old:
                    pick(tab1, "Add mask / segmentation")
                assert old.value.json()["error"] == "stale_study"
                tab1.reload()
                expect(tab1.locator("#manual-map")).to_be_enabled()
                with tab1.expect_response("**/api/open/map-folder") as late:
                    with tab1.expect_request("**/api/open/map-folder"):
                        pick(tab1, "Add folder")
                    deadline = time.monotonic() + 5
                    while "map-folder" not in calls.read_text(encoding="utf-8").splitlines():
                        assert time.monotonic() < deadline, "The delayed picker did not start"
                        time.sleep(0.025)
                    pick(tab2, "Clear workspace")
                    expect(tab2.locator("#manual-background option")).to_have_count(1)
                    release.touch()
                assert late.value.json()["error"] == "stale_study"
                expect(tab2.locator("#manual-mask-options input")).to_have_count(0)
                expect(tab2.locator("#readout")).to_be_empty()
                expect(tab2.locator("#manual-map option")).to_have_count(1)
                assert not errors, errors
                print("Stale loose tab could not open a picker or add an overlay. Active tab added its mask. "
                      "Switch-away-and-back kept the old tab stale, and Clear rejected a delayed map-folder picker.")
        finally:
            browser.close()
        assert snapshot_tree(root) == before


if __name__ == "__main__":
    check(installed(sys.argv[1]))
