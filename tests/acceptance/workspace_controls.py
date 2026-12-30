"""Controls of the manual and results workspaces keep their state and say what they can do."""

import json
import sys
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, server, viewer_process
from manual_workspace import SHAPE, displayed, masks, pick, ready, volume
from open_viewer import PICKER_DRIVER, layer_panel
from results_integrity import hold_response, wait_held
from workspace_requests import file_paths, reconnect_path, results_index, results_start


def oriented(root, name, degrees, spacing=(0.46875, 0.46875, 3)):
    """A background and a mask on a grid turned about S by an exact angle."""
    turn = np.radians(degrees)
    affine = np.eye(4)
    affine[:2, :2] = [[np.cos(turn), -np.sin(turn)], [np.sin(turn), np.cos(turn)]]
    affine[:3, :3] = affine[:3, :3] @ np.diag(spacing)
    paths = []
    for suffix, dtype in (("", np.int16), (" mask", np.uint8)):
        image = nib.Nifti1Image(np.ones((8, 8, 8), dtype), affine)
        image.header.set_xyzt_units("mm")
        paths.append(root / f"{name}{suffix}.nii")
        image.to_filename(paths[-1])
    return paths


def orientation(page, _):
    for name, spacing, rows in (
        ("Straight", "0.46875, 0.46875, 3", ("1 0 0", "0 1 0", "0 0 1")),
        ("Tilted", "0.46875, 0.46875, 3", ("0.999986 -0.005236 0", "0.005236 0.999986 0", "0 0 1")),
        # Four decimals would show this tilt as an axis-aligned image.
        ("Barely tilted", "0.46875, 0.46875, 3", ("1 -0.000035 0", "0.000035 1 0", "0 0 1")),
    ):
        pick(page, "Open background image…")
        ready(page, name + ".nii")
        pick(page, "Add mask / segmentation…")
        panel = displayed(page, name + " mask.nii")
        panel.get_by_text("Spatial geometry information").click()
        text = panel.locator("pre").inner_text().split("\n\n")[0]
        assert f"\nSpacing {spacing}\n" in text and text.endswith("Orientation\n" + "\n".join(rows)), text


def panels_survive(page, _):
    pick(page, "Open background image…")
    ready(page, "Cine.nii")
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, "One.nii")
    expect(layer_panel(page, "Labels.nii")).to_have_count(1)
    details = panel.locator("details")
    panel.get_by_text("Spatial geometry information").click()
    expect(details).to_have_attribute("open", "")

    def step(index):
        page.locator("#frame-index").evaluate("""(slider, value) => {
          slider.value = value;
          slider.dispatchEvent(new Event("input", {bubbles: true}));
        }""", str(index))
        expect(page.locator("#frame-position")).to_have_text(f"{index + 1} / 3")

    inspect = layer_panel(page, "Labels.nii").get_by_role("button", name="Inspect independently")
    inspect.focus()
    step(1)
    expect(details).to_have_attribute("open", "")
    expect(inspect).to_be_focused()
    inspect.press("Enter")
    back = layer_panel(page, "Labels.nii").get_by_role("button", name="Return to background")
    expect(back).to_be_focused()
    back.press("Enter")
    expect(inspect).to_be_focused()
    masks(page, "Labels.nii", False)
    expect(layer_panel(page, "Labels.nii")).to_have_count(0)
    expect(details).to_have_attribute("open", "")
    masks(page, "Labels.nii", True)
    expect(layer_panel(page, "Labels.nii")).to_have_count(1)
    assert page.locator("#manual-layers legend").all_inner_texts() == ["One.nii", "Labels.nii"]

    slider = panel.get_by_role("slider")
    slider.scroll_into_view_if_needed()
    box = slider.bounding_box()

    def at(value):
        return box["x"] + 8 + (box["width"] - 16) * value, box["y"] + box["height"] / 2

    page.mouse.move(*at(0.65))
    page.mouse.down()
    page.mouse.move(*at(0.4))
    expect(slider).to_have_value("0.4")
    step(2)
    page.mouse.move(*at(0.1), steps=3)
    page.mouse.up()
    expect(slider).to_have_value("0.1")
    expect(panel.locator(".manual-style > label output")).to_have_text("0.10")
    page.wait_for_function("""() => {
      const volume = window.nativeAcceptanceViewer.volumes[1];
      return Math.abs(volume.opacity - 0.1) < 1e-6;
    }""")
    # Appearance controls act on the volume now shown, not on the one the panel was made for.
    panel.get_by_role("checkbox", name="Show layer").uncheck()
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes[1].opacity === 0")


def paired_frames(page, _):
    """A paired sequence gets a new volume for each frame. Its panel must follow."""
    pick(page, "Open background image…")
    ready(page, "Cine.nii")
    pick(page, "Add mask / segmentation…")
    panel = layer_panel(page, "Labels.nii")
    panel.get_by_role("button", name="Confirm same-order frames").click()
    displayed(page, "Labels.nii")
    trigger = panel.locator(".color-trigger")
    trigger.focus()
    page.locator("#frame-index").evaluate("""slider => {
      slider.value = 1;
      slider.dispatchEvent(new Event("input", {bubbles: true}));
    }""")
    expect(page.locator("#frame-position")).to_have_text("2 / 3")
    expect(panel.locator(".color-trigger")).to_be_focused()
    panel.get_by_role("slider").fill("0.2")
    page.wait_for_function("""() => {
      const volumes = window.nativeAcceptanceViewer.volumes;
      return volumes.some(volume => Math.abs(volume.opacity - 0.2) < 1e-6);
    }""")


def dialog_open(page, release):
    background = page.locator("#manual-background")
    browse = page.get_by_role("button", name="Browse for background")
    masks_button = page.get_by_role("button", name="Browse for mask or segmentation")
    openers = [browse, masks_button, page.locator("#manual-map-add"), page.locator("#manual-map-shortcut"), background]
    for name in ("Straight.nii", "Tilted.nii"):
        browse.click()
        ready(page, name)
    masks_button.click()
    expect(page.locator("#file-status")).to_have_text("Select a file/folder in file explorer")
    for control in openers:
        expect(control).to_be_disabled()
    # Finishing other work must not turn them back on.
    for name in ("3D", "Multi"):
        page.get_by_role("button", name=name, exact=True).evaluate("button => button.click()")
    expect(page.locator("#manual-masks")).to_be_enabled()
    release.touch()
    for control in openers:
        expect(control).to_be_enabled()
    expect(masks_button).to_be_focused()


def dialog_during_load(page, release):
    """A render that finishes while the dialog is open leaves the pickers disabled."""
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    pick(page, "Add mask / segmentation…")
    displayed(page, "One.nii")
    masks(page, "One.nii", False)
    path = file_paths(page)["One.nii"]
    page.reload()
    ready(page, "T1.nii")
    with hold_response(page, path):
        masks(page, "One.nii", True)
        wait_held(page)
        page.get_by_role("button", name="Browse for mask or segmentation").click()
        expect(page.locator("#manual-background")).to_be_disabled()
    displayed(page, "One.nii")
    expect(page.locator("#manual-background")).to_be_disabled()
    expect(page.get_by_role("button", name="Browse for background")).to_be_disabled()
    release.touch()
    expect(page.locator("#manual-background")).to_be_enabled()


def background_none(page, _):
    none = page.locator("#manual-background option").first
    expect(none).to_have_text("None")
    expect(none).to_be_enabled()
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    expect(none).to_have_text("None")
    expect(none).to_be_disabled()
    assert none.evaluate("option => option.hidden")
    expect(page.locator("#manual-background option:checked")).to_have_text("T1.nii")


def region_focus(page, _):
    results_start(page)
    regions = page.locator("#results-region")
    regions.focus()
    for index in (1, 2):
        page.keyboard.press("ArrowDown")
        expect(regions).to_be_enabled()
        expect(regions).to_be_focused()
        assert regions.evaluate("select => select.selectedIndex") == index
    refresh = page.get_by_role("button", name="Refresh files")
    refresh.focus()
    page.keyboard.press("Enter")
    expect(refresh).to_be_enabled()
    expect(refresh).to_be_focused()
    # Focus the user has moved elsewhere stays there.
    with hold_response(page, "/api/results"):
        refresh.click()
        wait_held(page)
        zoom = page.locator("#results-zoom")
        zoom.focus()
    expect(refresh).to_be_enabled()
    expect(zoom).to_be_focused()


def reconnect_focus(page, external):
    """A reconnect that finishes during a region change leaves the focus to the region list."""
    results_start(page)
    regions, submit = page.locator("#results-region"), page.locator("#reconnect-submit")
    page.locator("#reconnect-path").fill(str(external))
    waiting = []
    with hold_response(page, reconnect_path(page)):
        submit.click()
        wait_held(page)
        page.route("**/api/results/*/layer/*", lambda route: route.continue_() if waiting else waiting.append(route))
        regions.focus()
        page.keyboard.press("ArrowDown")
        expect(regions).to_be_disabled()
    expect(submit).to_be_enabled()
    # The region's first image was held back, so its controls are still disabled.
    expect(regions).to_be_disabled()
    waiting[0].continue_()
    expect(regions).to_be_enabled()
    expect(regions).to_be_focused()


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-workspace-controls-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        root = work / "manual"
        t1 = volume(root, "T1.nii", np.random.default_rng(0).integers(1, 90, SHAPE).astype(np.int16))
        one = volume(root, "One.nii", np.ones(SHAPE, np.uint8))
        cine = volume(root, "Cine.nii", np.random.default_rng(1).integers(1, 90, (*SHAPE, 3)).astype(np.int16))
        labels = volume(root, "Labels.nii", np.random.default_rng(2).integers(0, 4, (*SHAPE, 3)).astype(np.uint8))
        straight, tilted, barely = (oriented(root, name, degrees) for name, degrees in
                                    (("Straight", 0), ("Tilted", 0.3), ("Barely tilted", 0.002)))
        release = work / "release"
        held = {"release": release, "paths": []}
        plans = {
            orientation: ([straight, tilted, barely], [straight, tilted, barely]),
            panels_survive: ([cine], [[one, labels]]),
            paired_frames: ([cine], [[labels]]),
            dialog_open: ([straight, tilted], [held]),
            dialog_during_load: ([t1], [[one], held]),
            background_none: ([t1], []),
        }
        index, external = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def manual(check):
            images, overlays = plans[check]
            first = [[item[0]] if isinstance(item, list) else [item] for item in images]
            second = [[item[1]] if item in (straight, tilted, barely) else item for item in overlays]
            responses = work / "choices.json"
            responses.write_text(json.dumps({"image": first, "segmentation": second}, default=str), encoding="utf-8")
            release.unlink(missing_ok=True)
            command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "calls"]
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                check(page, release)

        def results(check):
            with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
                check(page, external)

        try:
            for check, run in [*((check, manual) for check in plans), (region_focus, results), (reconnect_focus, results)]:
                if selected and check.__name__ not in selected:
                    continue
                try:
                    run(check)
                    print("passed", check.__name__, flush=True)
                except Exception as error:
                    print("FAILED", check.__name__, str(error)[:1500], flush=True)
                    failures.append(check.__name__)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
