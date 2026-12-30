"""Dropped files and NiiVue's hidden keys leave every kind of page alone. Mouse contrast and panning can be undone."""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from fixtures import build_tree, direct_files
from manual_workspace import SHAPE, displayed, make_files, pick, ready, volume
from open_viewer import PICKER_DRIVER
from workspace_requests import results_index


STATE = """() => {
  const {volumes, opts, scene} = window.nativeAcceptanceViewer;
  return {volumes: volumes.map(volume => volume.id), view: opts.sliceType, drag: opts.dragMode,
    planes: scene.clipPlaneDepthAziElevs.map(plane => [...plane]), camera: [...scene.pan2Dxyzmm],
    turn: [scene.renderAzimuth, scene.renderElevation], crosshair: [...scene.crosshairPos]};
}"""
WINDOW = """() => {
  const {cal_min, cal_max} = window.nativeAcceptanceViewer.volumes[0];
  return [cal_min, cal_max];
}"""
# V, C and P change the view and the clip plane, M the drag mode, H, J, K, L, Ctrl+U and Ctrl+D the crosshair or the
# 3D camera, the arrows the frame, and ? opens a message with NiiVue's version.
KEYS = ("v", "c", "p", "m", "h", "j", "k", "l", "Control+u", "Control+d", "ArrowRight", "?")
PAGE_KEYS = ("j", "k", "n", "p", "o", "r")
# The Multi viewer has keys of its own, which shortcuts.py checks.
WORKSPACE_KEYS = tuple(key for key in KEYS if key not in ("c", "h", "ArrowRight", "?"))


def image_point(page, x, y):
    """Screen position of a point of the displayed axial slice, as fractions of the image."""
    page.locator("#gl").scroll_into_view_if_needed()
    return page.evaluate("""([x, y]) => {
      const viewer = window.nativeAcceptanceViewer, canvas = viewer.canvas;
      const {pos} = viewer.frac2canvasPosWithTile([x, y, viewer.scene.crosshairPos[2]], viewer.sliceTypeAxial);
      const bounds = canvas.getBoundingClientRect();
      return [bounds.left + pos[0] * bounds.width / canvas.width, bounds.top + pos[1] * bounds.height / canvas.height];
    }""", [x, y])


def drag(page, start, end, button):
    page.mouse.move(*image_point(page, *start))
    page.mouse.down(button=button)
    page.mouse.move(*image_point(page, *end), steps=5)
    page.mouse.up(button=button)


def state(page):
    page.wait_for_function("() => Boolean(window.nativeAcceptanceViewer)")
    return page.evaluate(STATE)


def check_drop(page, path, *places):
    """Drag a real file onto the image and onto the page beside it, or onto these places."""
    page.evaluate("""() => {
      window.openedByNiivue = 0;
      window.niivue.Niivue.prototype.handleFilesDrop = async () => { window.openedByNiivue++; };
    }""")
    session = page.context.new_cdp_session(page)
    data = {"items": [], "files": [str(path)], "dragOperationsMask": 1}
    before, address = state(page), page.url
    for selector in places or ("#gl", "h1"):
        box = page.locator(selector).bounding_box()
        point = {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2}
        for kind in ("dragEnter", "dragOver", "drop"):
            session.send("Input.dispatchDragEvent", {"type": kind, **point, "data": data})
        page.wait_for_timeout(200)
        assert page.url == address, "The dropped file replaced the page"
        assert page.evaluate("window.openedByNiivue") == 0, "NiiVue opened the dropped file"
        assert state(page) == before, (before, state(page))
    session.detach()


def check_keys(page, keys=KEYS, *, solid=False):
    # A click gives the image the keyboard focus, as it does for a person.
    if solid:
        page.locator("#gl").click()
    else:
        page.mouse.click(*image_point(page, 0.5, 0.5))
    before = state(page)
    assert page.evaluate("document.activeElement.id") == "gl"
    messages = []

    def close(dialog):
        messages.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", close)
    for key in keys:
        page.keyboard.press(key)
        page.wait_for_timeout(70)  # NiiVue ignores a second key within 50 ms.
        assert state(page) == before, (key, before, state(page))
    page.remove_listener("dialog", close)
    assert not messages, messages


def check_mouse(page, reset):
    """The right button sets the contrast and a double-click restores it. The middle button pans until the reset."""
    window, camera = page.evaluate(WINDOW), state(page)["camera"]
    drag(page, (0.02, 0.02), (0.55, 0.55), "right")
    page.wait_for_function("before => JSON.stringify((" + WINDOW + ")()) !== JSON.stringify(before)", arg=window)
    page.mouse.dblclick(*image_point(page, 0.5, 0.5))
    page.wait_for_function("before => JSON.stringify((" + WINDOW + ")()) === JSON.stringify(before)", arg=window)
    drag(page, (0.4, 0.4), (0.6, 0.7), "middle")
    assert state(page)["camera"] != camera, "The middle button should pan the slices"
    reset.click()
    assert state(page)["camera"] == camera, (camera, state(page)["camera"])


def manual(browser, python, work, dropped):
    choices, _, _ = make_files(work / "manual")
    responses = work / "manual-choices.json"
    responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
    command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "manual-calls"]
    with viewer_process(command, work) as url, page_at(browser, url) as page:
        pick(page, "Open background image…")
        ready(page, "T1.nii")
        pick(page, "Add mask / segmentation…")
        displayed(page, "Sparse segmentation.nii")
        # This page takes files, but not at its edge (drop_files.py).
        check_drop(page, dropped, "h1")
        expect(page.locator("#image-name")).to_have_text("T1.nii")
        check_keys(page, WORKSPACE_KEYS)
        check_mouse(page, page.get_by_role("button", name="Reset zoom"))
        # The 3D view has its own keys, which turn it.
        page.get_by_role("button", name="3D", exact=True).click()
        check_keys(page, WORKSPACE_KEYS, solid=True)
        expect(page.get_by_role("button", name="3D", exact=True)).to_have_attribute("aria-pressed", "true")
    print("File menu: a file dropped at the edge, NiiVue's keys and panning leave no change behind.")


def results(browser, exe, work, dropped):
    index, _ = results_index(work / "results")
    with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        expect(page.locator("#world-go")).to_be_enabled()
        page.locator("#results-image").select_option(label="FLAIR")
        expect(page.locator("#image-name")).to_have_text("flair.nii")
        page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")
        check_drop(page, dropped)
        check_keys(page, WORKSPACE_KEYS)
    print("Results: a dropped file and NiiVue's keys leave no change behind.")


def direct(browser, exe, work, dropped):
    root = work / "direct"
    direct_files(root)
    args = ["--simple", "--image", root / "image.nii.gz", "--mask", root / "left.nii.gz"]
    with server(exe, args, work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        expect(page.locator("#overlay")).to_be_enabled()
        page.locator("#overlay").select_option(label="mask · left.nii.gz")
        page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
        check_drop(page, dropped)
        check_keys(page)
        check_mouse(page, page.get_by_role("button", name="Reset view"))
    print("Direct volumes: a dropped file, NiiVue's keys and panning leave no change behind.")


def manifest(browser, exe, work, dropped):
    path, _ = build_tree(work / "tree")
    with server(exe, ["--manifest", path], work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        page.wait_for_function("() => document.body.dataset.ready === 'true'")
        page.get_by_role("tab", name="Regions").click()
        page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 3")
        check_drop(page, dropped)
        check_keys(page, [key for key in KEYS if key not in PAGE_KEYS])
        check_mouse(page, page.get_by_role("button", name="Reset view"))
        # The page has its own J and K, which change the region. On the first region K has nothing to do.
        page.mouse.click(*image_point(page, 0.4, 0.4))
        before, title = state(page), page.locator("#region-title").inner_text()
        page.keyboard.press("k")
        page.wait_for_timeout(70)
        assert state(page) == before, (before, state(page))
        page.keyboard.press("j")
        expect(page.locator("#region-title")).not_to_have_text(title)
    print("Manifest: a dropped file, NiiVue's keys and panning leave no change behind. J and K only change the region.")


def main(exe, python, *selected):
    cases = {"manual": (manual, python), "results": (results, exe), "direct": (direct, exe), "manifest": (manifest, exe)}
    with tempfile.TemporaryDirectory(prefix="viewer-stray-input-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        dropped = volume(work / "elsewhere", "Dropped.nii", np.full(SHAPE, 99, np.int16))
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for name in selected or cases:
                check, command = cases[name]
                check(browser, command, work, dropped)
        finally:
            browser.close()


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
