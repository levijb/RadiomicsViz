"""The cut through the 3D view: where it lies, what it takes away, and what it leaves alone."""

import json
import re
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, observe_renderer, page_at, server, viewer_process
from compare_view import WATCH, go
from display_controls import enter, settled, tone
from large_view import shown
from manual_workspace import SHAPE, displayed, pick, ready, sample, snapshot, volume
from open_viewer import PICKER_DRIVER
from save_picture import options, save
from shortcuts import crosshair
from workspace_requests import results_index

NAMES = ("Cut from left to right", "Cut from back to front", "Cut from bottom to top")
# The camera on the right, in front and above, and on the opposite side of each.
CAMERAS = (((270, 0), (90, 0)), ((180, 0), (0, 0)), ((0, 90), (0, -90)))
# The middle, in mm, of a dark block on the line through the image's center along each axis. The scan around it is
# as bright as can be, and so hides what lies behind it.
BLOCKS = (4, -4, 4)
# The color in the middle of the 3D view, seen from a side.
MIDDLE = """([id, camera]) => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, gl = viewer.gl;
  [viewer.scene.renderAzimuth, viewer.scene.renderElevation] = camera;
  viewer.drawScene();
  const tile = viewer.screenSlices.find(tile => tile.axCorSag === viewer.sliceTypeRender);
  const [x, y, w, h] = tile.leftTopWidthHeight, pixel = new Uint8Array(4);
  gl.readPixels(Math.round(x + w / 2), gl.drawingBufferHeight - Math.round(y + h / 2), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return Array.from(pixel.slice(0, 3));
}"""


def make_files(root):
    scan = np.zeros(SHAPE, np.int16)
    scan[1:24, 1:24, 1:24] = 200
    for axis, middle in enumerate(BLOCKS):
        block = [slice(10, 15)] * 3
        block[axis] = slice(middle + 10, middle + 15)
        scan[tuple(block)] = 70
    mask = np.zeros(SHAPE, np.uint8)
    # Near the right side, before the blocks when the camera is there.
    mask[19:21, 9:16, 9:16] = 1
    return {"scan": volume(root, "Scan.nii", scan), "second": volume(root, "Second.nii", scan, (-5, 0, 0)),
            "mask": volume(root, "Mask.nii", mask)}


def middle(page, camera, viewer="gl"):
    return page.evaluate(MIDDLE, [viewer, list(camera)])


def dark(color):
    return color[0] < 210


def at(page, value):
    """Put the cut at a place in mm with its slider, which counts voxels."""
    page.locator("#cut-depth").fill(str(value + 12))


def window(page, name="Scan.nii"):
    contrast = tone(page.locator("#results-sidebar"), name)
    enter(contrast["low"], 0)
    enter(contrast["high"], 200)
    settled(page)


def cut(page, files):
    """The cut lies where it says, on either side, follows the crosshair, and leaves the slices alone."""
    off, choices = page.get_by_role("button", name="No cut"), [page.get_by_role("button", name=name) for name in NAMES]
    for choice in (off, *choices):
        expect(choice).to_be_disabled()
    pick(page, "Open background image…")
    shown(page)
    window(page)
    controls, place = page.locator("#cut-controls"), page.locator("#cut-place")
    expect(off).to_have_attribute("aria-pressed", "true")
    expect(controls).to_be_hidden()
    points = [(0, 0, 0), (4, 0, 0), (0, -4, 0), (8, 8, 0)]
    before = sample(page, points)
    view = page.get_by_role("button", name="3D", exact=True)
    view.click()

    for axis, choice in enumerate(choices):
        off.click()
        whole = [middle(page, camera) for camera in CAMERAS[axis]]
        for side, camera in enumerate(CAMERAS[axis]):
            # From wherever the camera is, a new cut opens the part that it sees.
            off.click()
            assert middle(page, camera) == whole[side]
            choice.click()
            expect(choice).to_have_attribute("aria-pressed", "true")
            expect(off).to_have_attribute("aria-pressed", "false")
            expect(place).to_have_text("RAS"[axis] + " 0 mm")
            assert page.evaluate("() => window.nativeAcceptanceViewer.cut.flip") == bool(side)
            # Before the block, in it and past it, as the camera sees it.
            for step, expected in ((-6, False), (0, True), (4, False)) if side else ((6, False), (0, True), (-4, False)):
                at(page, BLOCKS[axis] + step)
                expect(place).to_have_text("RAS"[axis] + f" {BLOCKS[axis] + step} mm")
                assert dark(middle(page, camera)) == expected, (axis, side, step, middle(page, camera))
        # The part that was taken away, now alone.
        at(page, BLOCKS[axis])
        page.get_by_role("button", name="Flip side").click()
        assert dark(middle(page, CAMERAS[axis][0])) and not dark(middle(page, CAMERAS[axis][1]))

    # The wheel and the right mouse button do what they do without a cut.
    choices[0].click()
    at(page, BLOCKS[0])
    held = page.evaluate("() => JSON.stringify(window.nativeAcceptanceViewer.cut)")
    box = page.locator("#gl").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    size = page.evaluate("() => window.nativeAcceptanceViewer.scene.volScaleMultiplier")
    page.mouse.wheel(0, 120)
    page.wait_for_function("size => window.nativeAcceptanceViewer.scene.volScaleMultiplier !== size", arg=size)
    page.mouse.down(button="right")
    page.mouse.move(box["x"] + box["width"] / 2 + 60, box["y"] + box["height"] / 2 + 30, steps=4)
    page.mouse.up(button="right")
    assert page.evaluate("() => JSON.stringify(window.nativeAcceptanceViewer.cut)") == held
    assert page.evaluate("() => window.nativeAcceptanceViewer.scene.clipPlaneDepthAziElevs") == [[2, 0, 0]]
    page.locator("#results-zoom-reset").click()

    # A double-click on the cut goes to the place that is seen there.
    face = CAMERAS[0][int(page.evaluate("() => window.nativeAcceptanceViewer.cut.flip"))]
    assert dark(middle(page, face))
    page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.locator("#background-voxel-value")).to_contain_text("Voxel intensity: 70")
    clicked = page.evaluate("() => Array.from(window.nativeAcceptanceViewer.frac2mm(window.nativeAcceptanceViewer.scene.crosshairPos, 0, true))")
    assert abs(clicked[0] - BLOCKS[0]) <= 1.5 and max(map(abs, clicked[1:3])) <= 1.5, clicked

    # A saved picture has the cut.
    page.get_by_role("button", name="Save picture…").click()
    choice = options(page)
    choice["bar"].uncheck()
    choice["crosshairs"].uncheck()
    choice["size"]("1×").click()
    _, read = save(page, [(0.5, 0.5)])
    assert dark(read["colors"][0]), read
    snapshot(page, "cut-3d")

    # The slices are whole, whatever the cut takes away.
    page.get_by_role("button", name="Multi", exact=True).click()
    go(page, [0, 0, 0])
    assert sample(page, points) == before
    snapshot(page, "cut-multi")

    # It goes with the crosshair on request, until it is put somewhere else.
    follow = page.get_by_role("checkbox", name="Follow the crosshair")
    expect(place).to_have_text(f"R {BLOCKS[0]} mm")
    follow.check()
    expect(place).to_have_text("R 0 mm")
    click_world(page, [-6, 2, 0])
    expect(place).to_have_text("R -6 mm")
    expect(page.locator("#cut-depth")).to_have_value("6")
    choices[2].click()
    expect(place).to_have_text("S 0 mm")
    go(page, [-6, 2, 7])
    expect(place).to_have_text("S 7 mm")
    page.locator("#cut-depth").press("ArrowLeft")
    expect(follow).not_to_be_checked()
    expect(place).to_have_text("S 6 mm")
    go(page, [0, 0, 0])
    expect(place).to_have_text("S 6 mm")
    off.click()
    expect(controls).to_be_hidden()
    view.click()
    assert middle(page, CAMERAS[2][0]) == whole[0]
    print("Cut: its place, both sides, the crosshair, a double-click, the wheel and saved pictures.")


def overlays(page, files):
    """A mask stays whole before the cut, or is cut with the scan."""
    pick(page, "Open background image…")
    shown(page)
    window(page)
    pick(page, "Add mask / segmentation…")
    displayed(page, "Mask.nii")
    page.get_by_role("button", name="3D", exact=True).click()
    camera = CAMERAS[0][0]
    middle(page, camera)
    page.get_by_role("button", name=NAMES[0]).click()
    at(page, 0)
    colored = lambda color: max(color) - min(color) > 25
    assert colored(middle(page, camera)), middle(page, camera)
    snapshot(page, "cut-mask-whole")
    page.get_by_role("checkbox", name="Cut the overlays too").check()
    assert not colored(middle(page, camera)), middle(page, camera)
    # A double-click finds what is seen there, and not the mask that was cut away.
    box = page.locator("#gl").bounding_box()
    page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.locator("#position")).not_to_have_text("Position (RAS mm)  0, 0, 0")
    assert abs(crosshair(page)[0] - 11.5) <= 2, crosshair(page)
    page.get_by_role("checkbox", name="Cut the overlays too").uncheck()
    page.mouse.dblclick(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_function("() => window.nativeAcceptanceViewer.scene.crosshairPos[0] > 0.7")
    page.get_by_role("checkbox", name="Cut the overlays too").check()
    # Behind the cut, the mask is there either way.
    at(page, 9)
    assert colored(middle(page, camera)), middle(page, camera)
    page.get_by_role("checkbox", name="Cut the overlays too").uncheck()
    assert colored(middle(page, camera)), middle(page, camera)
    print("Overlays: whole or cut, as chosen.")


def beside(page, files):
    """Two scans side by side are cut in one place, also when their grids differ."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")
    window(page)
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")
    window(page, "Second.nii")
    page.get_by_role("button", name="3D", exact=True).click()
    middle(page, CAMERAS[0][0])
    page.get_by_role("button", name=NAMES[0]).click()
    at(page, BLOCKS[0])
    settled(page)
    assert page.evaluate("() => JSON.stringify(window.viewers.gl.cut) === JSON.stringify(window.viewers['gl-compare'].cut)")
    # The second scan's block lies five mm further to the left, so the same place is in the scan's bright part.
    assert dark(middle(page, CAMERAS[0][0])) and not dark(middle(page, CAMERAS[0][0], "gl-compare"))
    at(page, BLOCKS[0] - 5)
    settled(page)
    assert not dark(middle(page, CAMERAS[0][0])) and dark(middle(page, CAMERAS[0][0], "gl-compare"))
    snapshot(page, "cut-side-by-side")
    # A turn of the second scan's camera turns both, and moves neither cut.
    middle(page, (200, 20), "gl-compare")
    assert page.evaluate("() => window.viewers.gl.scene.renderAzimuth") == 200
    expect(page.locator("#cut-place")).to_have_text(f"R {BLOCKS[0] - 5} mm")
    page.get_by_role("button", name="No cut").click()
    settled(page)
    assert page.evaluate("() => window.viewers['gl-compare'].cut") is None
    print("Side by side: one cut through both scans.")


def results_view(page, _):
    """The results workspace has the same cut."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    page.get_by_role("button", name="3D", exact=True).click()
    before = middle(page, CAMERAS[1][0])
    # The scan is of one value, so only its mask is seen. The cut goes through the mask's back.
    page.get_by_role("button", name=NAMES[1]).click()
    expect(page.locator("#cut-place")).to_contain_text("A ")
    assert middle(page, CAMERAS[1][0]) == before
    page.get_by_role("checkbox", name="Cut the overlays too").check()
    page.locator("#cut-depth").fill("5")
    assert middle(page, CAMERAS[1][0]) != before
    # Without an image there is nothing to cut. The cut is back with the next image.
    controls, place, image = page.locator("#cut-controls"), page.locator("#cut-place"), page.locator("#results-image")
    page.get_by_role("button", name=NAMES[0]).click()
    held = place.inner_text()
    assert held in ("R 0 mm", "R -1 mm"), held
    page.locator("#results-overlay").select_option(index=0)
    image.select_option(label="None")
    expect(controls).to_be_hidden()
    expect(page.get_by_role("button", name="No cut")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="No cut").click()
    image.select_option(label="T1")
    expect(controls).to_be_visible()
    expect(place).to_have_text(held)
    # An image that starts further to the right is cut at its crosshair.
    image.select_option(label="PD")
    expect(place).to_have_text(re.compile("^R 3[12] mm$"))
    page.get_by_role("button", name="No cut").click()
    settled(page)
    assert page.evaluate("() => window.nativeAcceptanceViewer.cut") is None
    print("Results workspace: the same cut.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-cut-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {cut: {"image": ["scan"]}, overlays: {"image": ["scan"], "segmentation": ["mask"]},
                 beside: {"image": ["scan"], "compare": ["second"]}}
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
