"""Radiological view: the patient's left on the right of the axial and coronal slices, and nothing else changed."""

import json
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from compare_view import WATCH, brightness, click, same_spot
from large_view import NAMES, button
from manual_workspace import SHAPE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from shortcuts import crosshair, point
from workspace_requests import results_index

SWITCH = "#results-radiological"
# A bright spot in the patient's right, front and upper quarter, inside the mask.
SPOT = (7, 4, 2)
# Where a pane shows a place, in page coordinates, with the color that the viewer's own picture has there.
PLACE = """([id, pane, world]) => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, canvas = viewer.canvas, gl = viewer.gl;
  const {pos} = viewer.frac2canvasPosWithTile(viewer.mm2frac(world, 0, true), viewer["sliceType" + pane]);
  viewer.drawScene();
  const pixel = new Uint8Array(4), bounds = canvas.getBoundingClientRect();
  gl.readPixels(Math.round(pos[0]), gl.drawingBufferHeight - Math.round(pos[1]), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return {at: [bounds.left + pos[0] * bounds.width / canvas.width, bounds.top + pos[1] * bounds.height / canvas.height],
    color: Array.from(pixel.slice(0, 3))};
}"""
# The middle of a pane, in page coordinates.
MIDDLE = """pane => {
  const viewer = window.nativeAcceptanceViewer, canvas = viewer.canvas, bounds = canvas.getBoundingClientRect();
  const [x, y, w, h] = viewer.screenSlices.find(tile => tile.axCorSag === viewer["sliceType" + pane]).leftTopWidthHeight;
  return [bounds.left + (x + w / 2) * bounds.width / canvas.width, bounds.top + (y + h / 2) * bounds.height / canvas.height];
}"""
# The text that the annotations draw, with its place as a share of the canvas's width.
LETTERS = """() => {
  const context = document.getElementById("slice-crosshairs").getContext("2d"), own = context.fillText, found = [];
  context.fillText = (text, x, y) => { found.push([text, x, y]); own.call(context, text, x, y); };
  window.nativeAcceptanceViewer.drawScene();
  delete context.fillText;
  return found;
}"""


def make_files(root):
    scan = np.full(SHAPE, 60, np.int16)
    # Bright on the patient's right only, so that a mirrored picture without mirrored letters would show.
    scan[17:22, 11:19, 12:17] = 200
    mask = np.zeros(SHAPE, np.uint8)
    mask[17:22, 11:19, 12:17] = 1
    return {"scan": volume(root, "Scan.nii", scan), "second": volume(root, "Second.nii", scan + 5, (-5, 0, 0)),
            "mask": volume(root, "Mask.nii", mask)}


def place(page, pane, world, viewer="gl"):
    # In the slice that the pane shows while the crosshair is at 0, 0, 0.
    world = list(world)
    world[("Sagittal", "Coronal", "Axial").index(pane)] = 0
    return page.evaluate(PLACE, [viewer, pane, list(world)])


def drawn(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def sides(page):
    """For each pane with L and R, whether R stands on the right."""
    found = page.evaluate(LETTERS)
    lefts, rights = ([(x, round(y)) for text, x, y in found if text == letter] for letter in "LR")
    assert len(lefts) == len(rights) == 2, found
    result = []
    for x, y in lefts:
        other, = [there for there, row in rights if row == y]
        result.append(other > x)
    return result


def slices(page, files):
    """The slices, letters, outlines and crosshair are mirrored together, and a place keeps its value."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")
    switch = page.locator(SWITCH)
    expect(switch).not_to_be_checked()
    pick(page, "Add mask / segmentation…")
    mask = displayed(page, "Mask.nii")
    mask.get_by_role("button", name="Outline", exact=True).click()
    drawn(page)
    mirror = tuple([-SPOT[0], *SPOT[1:]])
    before = {pane: (place(page, pane, SPOT), place(page, pane, mirror)) for pane in ("Axial", "Coronal", "Sagittal")}
    middle = {pane: page.evaluate(MIDDLE, pane) for pane in before}
    assert sides(page) == [True, True]
    solid = page.evaluate("() => [window.nativeAcceptanceViewer.scene.renderAzimuth, window.nativeAcceptanceViewer.scene.renderElevation]")
    switch.check()
    drawn(page)
    assert sides(page) == [False, False]
    for pane, (spot, other) in before.items():
        now, there = place(page, pane, SPOT), place(page, pane, mirror)
        if pane == "Sagittal":
            assert now == spot and there == other, (pane, spot, now)
            continue
        # The same place in the patient, and so the same color, as far from the pane's middle on its other side.
        assert abs(now["at"][0] - middle[pane][0] + spot["at"][0] - middle[pane][0]) < 1.5, (pane, spot, now)
        assert abs(now["at"][1] - spot["at"][1]) < 0.5 and now["at"][0] < there["at"][0], (pane, now, there)
        assert now["color"] == spot["color"] and there["color"] == other["color"], (pane, spot, now)
    assert solid == page.evaluate("() => [window.nativeAcceptanceViewer.scene.renderAzimuth, window.nativeAcceptanceViewer.scene.renderElevation]")

    # A click goes to the place that the picture shows there.
    page.mouse.click(*place(page, "Axial", SPOT)["at"])
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + ", ".join(map(str, (SPOT[0], SPOT[1], 0))))
    expect(page.locator("#background-voxel-value")).to_contain_text("Voxel intensity: 200")
    # The outline is where the mask is: at the edges of its box, on the picture's left.
    lines = page.evaluate("""([low, high]) => {
      const canvas = document.getElementById("slice-crosshairs"), viewer = window.nativeAcceptanceViewer;
      const across = [low, high].map(x => viewer.frac2canvasPosWithTile(viewer.mm2frac([x, 4, 0], 0, true), viewer.sliceTypeAxial).pos);
      return across.map(([x, y]) => {
        const {data} = canvas.getContext("2d").getImageData(Math.round(x) - 2, Math.round(y) - 6, 5, 1);
        return Array.from({length: 5}, (_, i) => data[i * 4 + 3]).some(alpha => alpha > 60);
      });
    }""", [4.5, 9.5])
    assert lines == [True, True], lines
    snapshot(page, "radiological-view")

    # The arrows go the way they point, which is now towards the patient's left.
    at = crosshair(page)
    point(page, "Axial")
    page.keyboard.press("ArrowRight")
    assert crosshair(page) == [at[0] - 1, *at[1:]]
    page.keyboard.press("ArrowLeft")
    assert crosshair(page) == at
    # Zooming a slice keeps the place under the pointer there.
    x, y = place(page, "Axial", (2, 6, 0))["at"]
    page.mouse.move(x, y)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -120)
    page.keyboard.up("Control")
    drawn(page)
    assert all(abs(a - b) < 1 for a, b in zip(place(page, "Axial", (2, 6, 0))["at"], (x, y)))
    page.locator("#results-zoom-reset").click()

    # The switch lasts for as long as the tab is open, and works on a slice that fills the viewer.
    page.reload()
    expect(switch).to_be_checked()
    observe_renderer(page)
    expect(page.locator("#world-go")).to_be_enabled()
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    assert sides(page) == [False, False]
    button(page, NAMES["Axial"]).click()
    drawn(page)
    left, right = place(page, "Axial", SPOT)["at"], place(page, "Axial", mirror)["at"]
    assert left[0] < right[0]
    switch.uncheck()
    drawn(page)
    left, right = place(page, "Axial", SPOT)["at"], place(page, "Axial", mirror)["at"]
    assert left[0] > right[0]
    page.get_by_role("button", name="Multi", exact=True).click()
    assert sides(page) == [True, True]
    print("Slices: pictures, letters, outlines, crosshair, clicks, arrows and zoom are mirrored together.")


def beside(page, files):
    """Two scans side by side are mirrored together, also when their centers differ."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")
    page.locator(SWITCH).check()
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")
    same = (3, 4, 0)
    drawn(page)
    first = same_spot(page, same)
    assert brightness(page, "gl-compare", (2, 4, 0))[0] > brightness(page, "gl-compare", (-3, 4, 0))[0]
    page.locator("#results-zoom").fill("1.6")
    drawn(page)
    same_spot(page, same)
    page.locator("#results-zoom-reset").click()
    # A click in either viewer takes both to the place that it shows.
    click(page, "gl-compare", (-6, 2, 0))
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  -6, 2, 0")
    snapshot(page, "radiological-view-side-by-side")
    page.locator(SWITCH).uncheck()
    drawn(page)
    assert same_spot(page, same) != first
    print("Side by side: both scans are mirrored together, at any zoom.")


def results_view(page, _):
    """The results workspace has the same switch."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    assert sides(page) == [True, True]
    page.locator(SWITCH).check()
    assert sides(page) == [False, False]
    print("Results workspace: the same switch.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-radiological-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {slices: {"image": ["scan"], "segmentation": ["mask"]}, beside: {"image": ["scan"], "compare": ["second"]}}
        index, _ = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_view):
                if selected and check.__name__ not in selected:
                    continue
                try:
                    if check in plans:
                        choices = {role: [[files[name]] for name in names] for role, names in plans[check].items()}
                        responses = work / "choices.json"
                        responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
                        command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "calls"]
                        with viewer_process(command, work) as url, page_at(browser, url) as page:
                            check(page, files)
                    else:
                        with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
                            check(page, files)
                    print("passed", check.__name__, flush=True)
                except Exception:
                    # The lines of this file, then the error itself.
                    trace = traceback.format_exc().splitlines()
                    here = [line.strip() for line in trace if Path(__file__).name in line]
                    print("FAILED", check.__name__, *here, *trace[-6:], sep="\n", flush=True)
                    failures.append(check.__name__)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
