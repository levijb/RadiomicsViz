"""Keyboard shortcuts of the Multi viewer: slices, voxels, frames, view mode, crosshairs, zoom, and hiding overlays."""

import json
import math
import sys
import tempfile
import traceback
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, resize, server, viewer_process
from compare_view import WATCH
from manual_workspace import SHAPE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from workspace_requests import results_index

VOXEL = 1 / SHAPE[0]
CROSSHAIR = "() => Array.from(window.nativeAcceptanceViewer.scene.crosshairPos)"
# Where a pane shows the crosshair, in page coordinates, and a place a little beside it.
SPOT = """([id, pane]) => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, canvas = viewer.canvas;
  const {pos} = viewer.frac2canvasPosWithTile(viewer.scene.crosshairPos, viewer["sliceType" + pane]);
  const bounds = canvas.getBoundingClientRect();
  return [bounds.left + pos[0] * bounds.width / canvas.width, bounds.top + pos[1] * bounds.height / canvas.height];
}"""
# How many pixels of a pane are not gray, in the picture that the viewer draws. A scan alone is gray.
COLORED = """pane => {
  const viewer = window.nativeAcceptanceViewer, gl = viewer.gl;
  const tile = viewer.screenSlices.find(tile => tile.axCorSag === viewer["sliceType" + pane]);
  const [left, top, width, height] = tile.leftTopWidthHeight.map(Math.round);
  const x = Math.min(left, left + width), wide = Math.abs(width);
  viewer.drawScene();
  const pixels = new Uint8Array(wide * height * 4);
  gl.readPixels(x, gl.drawingBufferHeight - top - height, wide, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
  let colored = 0;
  for (let at = 0; at < pixels.length; at += 4) {
    if (Math.max(pixels[at], pixels[at + 1], pixels[at + 2]) - Math.min(pixels[at], pixels[at + 1], pixels[at + 2]) > 12) colored++;
  }
  return colored;
}"""


# The middle of a pane, in page coordinates.
MIDDLE = """pane => {
  const viewer = window.nativeAcceptanceViewer, canvas = viewer.canvas;
  const tile = viewer.screenSlices.find(tile => tile.axCorSag === viewer["sliceType" + pane]);
  const [left, top, width, height] = tile.leftTopWidthHeight;
  const bounds = canvas.getBoundingClientRect();
  return [bounds.left + (left + width / 2) * bounds.width / canvas.width,
    bounds.top + (top + height / 2) * bounds.height / canvas.height];
}"""
# The color that the axial pane has at the crosshair, in the picture that the viewer draws.
DRAWN = """() => {
  const viewer = window.nativeAcceptanceViewer, gl = viewer.gl;
  viewer.drawScene();
  const {pos} = viewer.frac2canvasPosWithTile(viewer.scene.crosshairPos, viewer.sliceTypeAxial);
  const pixel = new Uint8Array(4);
  gl.readPixels(Math.round(pos[0]), gl.drawingBufferHeight - Math.round(pos[1]), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return Array.from(pixel.slice(0, 3));
}"""


def flipped_scan(root):
    # Its first and third voxel axes run towards the left and towards the feet.
    affine = np.diag([-1.0, 1.0, -1.0, 1.0])
    affine[:3, 3] = [12, -12, 12]
    values = np.broadcast_to((40 + 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16)
    image = nib.Nifti1Image(values, affine)
    image.header.set_xyzt_units("mm")
    image.to_filename(root / "Flipped.nii")
    return root / "Flipped.nii"


def make_files(root):
    scan = np.broadcast_to((40 + 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 8:17] = 1
    values = np.zeros(SHAPE, np.float32)
    values[3:8, 3:8, 8:17] = 30
    # An even number of voxels each way, so that the middle of the image lies between two of them. Its values
    # rise from slice to slice.
    even = np.broadcast_to((40 + 10 * np.arange(24))[None, None, :], (24, 24, 24)).astype(np.int16)
    return {"scan": volume(root, "Scan.nii", scan), "second": volume(root, "Second.nii", scan + 20),
            "even": volume(root, "Even.nii", even), "flipped": flipped_scan(root),
            "mask": volume(root, "Mask.nii", mask), "map": volume(root, "Spot map.nii", values),
            "cine": volume(root, "Cine.nii", np.repeat(scan[..., None], 3, axis=3))}


def shown(page, name):
    ready(page, name)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")


def crosshair(page):
    return [round(value / VOXEL - 0.5) for value in page.evaluate(CROSSHAIR)]


def point(page, pane, viewer="gl"):
    """Move the pointer onto a pane, where it shows the crosshair."""
    x, y = page.evaluate(SPOT, [viewer, pane])
    page.mouse.move(x, y)
    return x, y


def press(page, key, expected):
    page.keyboard.press(key)
    page.wait_for_function("expected => JSON.stringify((" + CROSSHAIR + ")().map(value => Math.round(value * %d - 0.5)))"
                           " === JSON.stringify(expected)" % SHAPE[0], arg=expected)


def moving(page, files):
    """The arrows move the crosshair by one voxel: through the slices of the pane under the pointer, or across it."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    page.mouse.click(*point(page, "Axial"))
    assert page.evaluate("document.activeElement.id") == "gl"
    assert crosshair(page) == [12, 12, 12]
    readout = page.locator("#position")
    press(page, "ArrowUp", [12, 12, 13])
    expect(readout).to_contain_text("Position (RAS mm)  0, 0, 1")
    press(page, "ArrowDown", [12, 12, 12])
    press(page, "ArrowDown", [12, 12, 11])
    press(page, "ArrowUp", [12, 12, 12])
    # Right is to the right on the screen, whichever side of the head the pane shows there.
    before = page.evaluate(SPOT, ["gl", "Axial"])
    page.keyboard.press("ArrowRight")
    page.wait_for_function("before => (" + SPOT + ")(['gl', 'Axial'])[0] > before + 2", arg=before[0])
    there = crosshair(page)
    assert there[1:] == [12, 12] and abs(there[0] - 12) == 1, there
    press(page, "ArrowLeft", [12, 12, 12])
    expect(readout).to_contain_text("Position (RAS mm)  0, 0, 0")
    # The coronal pane's slices lie along the second axis, the sagittal pane's along the first.
    point(page, "Coronal")
    press(page, "ArrowUp", [12, 13, 12])
    point(page, "Sagittal")
    press(page, "ArrowDown", [11, 13, 12])
    # With the pointer elsewhere, the keys stay with the pane that they used last.
    title = page.locator("#results-view-title").bounding_box()
    page.mouse.move(title["x"] + 5, title["y"] + 5)
    press(page, "ArrowUp", [12, 13, 12])
    # The edge of the image is as far as it goes.
    page.mouse.click(*point(page, "Axial"))
    for _ in range(14):
        page.keyboard.press("ArrowUp")
    press(page, "ArrowUp", [12, 13, 24])
    page.locator("#world-go").click()
    assert crosshair(page) == [12, 12, 12]

    # Zoomed in, the crosshair leaves the part of the slice that the pane shows. The keys still move it.
    page.locator("#results-zoom").fill("3")
    expect(page.locator("#results-zoom-value")).to_have_text("3.00×")
    # The image gets the keys back without a click, which would move the crosshair.
    page.locator("#gl").focus()
    page.mouse.move(*page.evaluate(MIDDLE, "Axial"))
    page.keyboard.press("ArrowRight")
    way = crosshair(page)[0] - 12
    assert abs(way) == 1, way
    for _ in range(14):
        page.keyboard.press("ArrowRight")
    press(page, "ArrowRight", [24 if way > 0 else 0, 12, 12])
    for _ in range(3):
        page.keyboard.press("ArrowLeft")
    press(page, "ArrowLeft", [20 if way > 0 else 4, 12, 12])
    page.locator("#results-zoom-reset").click()
    print("Arrows: one voxel through the slices of the pane under the pointer, across it, no further than the edge, "
          "and also where a zoomed pane does not show the crosshair.")


def centers(page, files):
    """A step ends in the middle of a voxel, also from the middle of an image with an even number of them."""
    pick(page, "Open background image…")
    ready(page, "Even.nii")
    # The image opens with its crosshair in the middle, which lies between voxels 11 and 12. So does this place.
    for axis in "ras":
        page.locator("#world-" + axis).fill("-0.5")
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")
    assert all(abs(value - 0.5) < 1e-4 for value in page.evaluate(CROSSHAIR)), page.evaluate(CROSSHAIR)
    page.locator("#gl").focus()
    page.mouse.move(*page.evaluate(MIDDLE, "Axial"))
    value = page.locator("#background-readout")
    depth = None
    for key, step in (("ArrowUp", 1), ("ArrowUp", 1), ("ArrowDown", -1), ("ArrowDown", -1), ("ArrowDown", -1)):
        page.keyboard.press(key)
        at = page.evaluate(CROSSHAIR)[2] * 24 - 0.5
        slice_ = round(at)
        assert abs(at - slice_) < 1e-4, (key, at)
        # The first step leaves one of the two voxels that the crosshair lay between.
        assert slice_ in (12, 13) if depth is None else slice_ == depth + step, (key, depth, slice_)
        depth = slice_
        # The value in the readout and the slice on screen are the same slice's.
        expect(value).to_have_text(f"Even.nii  |  Voxel intensity: {40 + 10 * slice_}")
        drawn = page.evaluate(DRAWN)
        page.evaluate("depth => { window.nativeAcceptanceViewer.scene.crosshairPos = [0.5, 0.5, depth]; }",
                      (slice_ + 0.5) / 24)
        assert page.evaluate(DRAWN) == drawn, (key, slice_, drawn)
    for key in ("ArrowRight", "ArrowLeft"):
        page.keyboard.press(key)
    # Across the pane too. The axis that no key has used is where it was.
    across, untouched, _ = [value * 24 for value in page.evaluate(CROSSHAIR)]
    assert abs(across % 1 - 0.5) < 1e-4 and abs(untouched - 12) < 1e-3, (across, untouched)
    print("An image with an even number of voxels: every step ends in the middle of a voxel.")


def controls(page, files):
    """Keys for the view mode, the crosshairs, the zoom and the list of keys press the page's own controls."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    page.mouse.click(*point(page, "Axial"))
    lines, zoom = page.locator("#results-crosshairs"), page.locator("#results-zoom-value")
    multi, solid = (page.get_by_role("button", name=name, exact=True) for name in ("Multi", "3D"))
    expect(lines).not_to_be_checked()
    page.keyboard.press("c")
    expect(lines).to_be_checked()
    page.keyboard.press("Shift+C")
    expect(lines).not_to_be_checked()
    expect(zoom).to_have_text("1.00×")
    page.keyboard.press("+")
    expect(zoom).to_have_text("1.10×")
    page.keyboard.press("=")
    expect(zoom).to_have_text("1.20×")
    page.keyboard.press("-")
    expect(zoom).to_have_text("1.10×")
    page.keyboard.press("r")
    expect(zoom).to_have_text("1.00×")
    page.keyboard.press("2")
    expect(solid).to_have_attribute("aria-pressed", "true")
    # The 3D view has no slices to step through.
    before = crosshair(page)
    for key in ("ArrowUp", "ArrowRight"):
        page.keyboard.press(key)
    page.wait_for_timeout(100)
    assert crosshair(page) == before
    page.keyboard.press("1")
    expect(multi).to_have_attribute("aria-pressed", "true")
    # The keys press the same controls while the sidebar is folded away.
    fold = page.locator("#results-sidebar-toggle")
    fold.click()
    expect(page.locator("#results-sidebar")).to_be_hidden()
    page.mouse.click(*point(page, "Axial"))
    page.keyboard.press("c")
    page.keyboard.press("+")
    page.keyboard.press("2")
    fold.click()
    expect(lines).to_be_checked()
    expect(zoom).to_have_text("1.10×")
    expect(solid).to_have_attribute("aria-pressed", "true")
    multi.click()
    page.locator("#results-zoom-reset").click()
    page.mouse.click(*point(page, "Axial"))
    page.keyboard.press("c")
    expect(lines).not_to_be_checked()

    # The list of keys opens with "?" and with its button, and closes the same way or with Escape.
    listed, opener = page.locator("#shortcut-list"), page.get_by_role("button", name="Keyboard shortcuts", exact=True)
    expect(listed).to_be_hidden()
    page.keyboard.press("?")
    expect(listed).to_be_visible()
    expect(opener).to_have_attribute("aria-expanded", "true")
    for key in ("↑", "←", "H", "C", "?"):
        expect(listed.locator("kbd").filter(has_text=key).first).to_be_visible()
    snapshot(page, "keyboard-shortcuts")
    # The keys still work while the list is open.
    page.keyboard.press("c")
    expect(lines).to_be_checked()
    page.keyboard.press("c")
    page.keyboard.press("?")
    expect(listed).to_be_hidden()
    opener.click()
    expect(listed).to_be_visible()
    page.keyboard.press("Escape")
    expect(listed).to_be_hidden()
    expect(opener).to_have_attribute("aria-expanded", "false")
    # A narrow window has no room for the button in its header, which stays as tall as it was. The key
    # still shows the list, inside the window.
    resize(page, 390, 760)
    expect(opener).to_be_hidden()
    header = page.locator(".topbar").bounding_box()["height"]
    page.locator("#gl").focus()
    page.keyboard.press("?")
    expect(listed).to_be_visible()
    box = listed.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] >= 0, box
    assert page.locator(".topbar").bounding_box()["height"] == header
    page.keyboard.press("?")
    expect(listed).to_be_hidden()
    resize(page, 1200, 900)
    expect(opener).to_be_visible()

    # A key that is typed into a field, used on a slider or pressed with Ctrl is not a shortcut.
    before = crosshair(page)
    field = page.locator("#world-r")
    field.fill("")
    field.press("2")
    field.press("ArrowUp")
    expect(multi).to_have_attribute("aria-pressed", "true")
    assert field.input_value() in {"2", "3"} and crosshair(page) == before
    field.fill("0")
    slider = page.locator("#results-zoom")
    slider.focus()
    slider.press("ArrowRight")
    expect(zoom).to_have_text("1.05×")
    slider.press("c")
    slider.press("r")
    expect(zoom).to_have_text("1.05×")
    expect(lines).not_to_be_checked()
    page.locator("#results-zoom-reset").click()
    page.mouse.click(*point(page, "Axial"))
    for key in ("Control+c", "Alt+c", "Control+ArrowUp"):
        page.keyboard.press(key)
    expect(lines).not_to_be_checked()
    assert crosshair(page) == before
    # An open "Spatial geometry information" keeps the keyboard, but has no use for these keys.
    grid = page.locator("#manual-scan fieldset").get_by_text("Spatial geometry information", exact=True)
    grid.click()
    expect(page.locator("#manual-scan details")).to_have_attribute("open", "")
    assert page.evaluate("document.activeElement.tagName") == "SUMMARY"
    point(page, "Axial")
    press(page, "ArrowUp", [before[0], before[1], before[2] + 1])
    press(page, "ArrowDown", before)
    page.keyboard.press("c")
    expect(lines).to_be_checked()
    page.keyboard.press("c")
    expect(lines).not_to_be_checked()
    grid.click()
    page.mouse.click(*point(page, "Axial"))
    # Nor is one that is pressed while a popup or the File menu is open.
    page.get_by_role("button", name="Save picture…", exact=True).click()
    expect(page.locator("#save-picture-options")).to_be_visible()
    for key in ("c", "2", "ArrowUp"):
        page.keyboard.press(key)
    page.keyboard.press("Escape")
    expect(page.locator("#save-picture-options")).to_be_hidden()
    page.locator("#viewer-file summary").click()
    for key in ("c", "2", "ArrowUp"):
        page.keyboard.press(key)
    page.keyboard.press("Escape")
    expect(lines).not_to_be_checked()
    expect(multi).to_have_attribute("aria-pressed", "true")
    assert crosshair(page) == before
    print("Keys: crosshairs, zoom, view mode and the list. Fields, sliders, popups and Ctrl keep their own keys.")


def hiding(page, files):
    """H hides every overlay for as long as it is held, in the slices and in the 3D view."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    pick(page, "Add mask / segmentation…")
    mask = displayed(page, "Mask.nii")
    pick(page, "Add file…")
    displayed(page, "Spot map.nii")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 3")
    page.mouse.click(*point(page, "Axial"))
    colored = lambda: {pane: page.evaluate(COLORED, pane) for pane in ("Axial", "Coronal", "Render")}
    outlined = lambda: page.locator("#slice-crosshairs").evaluate("""canvas => {
      const {data} = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
      let found = 0;
      // The first label's color, a coral red, at whatever opacity. The letters are nearly white.
      for (let at = 0; at < data.length; at += 4) if (data[at + 3] && data[at] > 200 && data[at + 1] < 160 && data[at + 2] < 140) found++;
      return found;
    }""")
    opacities = "() => window.nativeAcceptanceViewer.volumes.map(volume => volume.opacity)"
    for style in ("Filled", "Outline"):
        mask.get_by_role("button", name=style, exact=True).click()
        page.mouse.click(*point(page, "Axial"))
        page.wait_for_function("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
        before, lines, settings = colored(), outlined(), page.evaluate(opacities)
        assert all(count > 50 for count in before.values()) and (lines > 50) == (style == "Outline"), (before, lines)
        page.keyboard.down("h")
        page.wait_for_function("() => window.nativeAcceptanceViewer.overlaysHidden === true")
        assert colored() == {"Axial": 0, "Coronal": 0, "Render": 0} and outlined() == 0, (style, colored(), outlined())
        # Nothing about the layers has changed, and other keys still work meanwhile.
        assert page.evaluate(opacities) == settings
        page.keyboard.press("ArrowUp")
        assert colored() == {"Axial": 0, "Coronal": 0, "Render": 0}
        page.keyboard.press("ArrowDown")
        page.keyboard.up("h")
        page.wait_for_function("() => window.nativeAcceptanceViewer.overlaysHidden === false")
        assert colored() == before and outlined() == lines, (style, colored(), before)
    # A key that is still down when the window loses the keyboard is taken as released.
    page.keyboard.down("h")
    page.wait_for_function("() => window.nativeAcceptanceViewer.overlaysHidden === true")
    page.evaluate("() => window.dispatchEvent(new Event('blur'))")
    page.wait_for_function("() => window.nativeAcceptanceViewer.overlaysHidden === false")
    page.keyboard.up("h")
    assert colored() == before
    print("H: the overlays and outlines are gone from the slices and the 3D view while it is held, and back afterwards.")


def gestures(page, files):
    """The wheel moves one slice, and five with Shift. With Ctrl, or as a pinch, it zooms the slice under the pointer."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    page.mouse.click(*point(page, "Axial"))
    camera = """() => {
      const viewer = window.nativeAcceptanceViewer;
      return {panes: Array.from(viewer.paneCameras, ([pane, camera]) => [pane, camera[3]]), shared: viewer.scene.pan2Dxyzmm[3],
        solid: viewer.scene.volScaleMultiplier, pixels: devicePixelRatio, page: visualViewport.scale};
    }"""
    under = """([x, y]) => {
      const viewer = window.nativeAcceptanceViewer, canvas = viewer.canvas, bounds = canvas.getBoundingClientRect();
      const at = [(x - bounds.left) * canvas.width / bounds.width, (y - bounds.top) * canvas.height / bounds.height];
      const tile = viewer.screenSlices.findIndex(tile => tile.axCorSag === viewer.sliceTypeAxial);
      return Array.from(viewer.screenXY2TextureFrac(at[0], at[1], tile)).slice(0, 2);
    }"""

    def turn(delta, key=None, sideways=False):
        if key:
            page.keyboard.down(key)
        page.mouse.wheel(delta if sideways else 0, 0 if sideways else delta)
        if key:
            page.keyboard.up(key)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

    hint = page.locator(".zoom-heading label")
    expect(hint).to_have_text("Zoom (Ctrl + scroll)")
    expect(hint).to_have_attribute("title", "Ctrl + scroll, or a pinch on a touchpad, zooms the slice under the pointer. "
                                   "Shift + scroll moves 5 slices at a time.")
    start = page.evaluate(camera)
    assert start["panes"] == [] and start["shared"] == 1, start
    # A place beside the crosshair, which must stay under the pointer while the slice grows around it.
    x, y = page.evaluate(SPOT, ["gl", "Axial"])
    spot = (x + 40, y - 25)
    page.mouse.move(*spot)
    held = page.evaluate(under, list(spot))
    turn(-100, "Control")
    zoomed = page.evaluate(camera)
    assert len(zoomed["panes"]) == 1 and zoomed["panes"][0][0] == 0, zoomed
    assert abs(zoomed["panes"][0][1] - math.exp(0.35)) < 1e-6, zoomed
    assert all(abs(a - b) < 2e-3 for a, b in zip(page.evaluate(under, list(spot)), held))
    # Only that slice has grown: the Zoom control, the 3D view and the page are as they were.
    assert {key: zoomed[key] for key in ("shared", "solid", "pixels", "page")} == \
        {key: start[key] for key in ("shared", "solid", "pixels", "page")}, (start, zoomed)
    expect(page.locator("#results-zoom-value")).to_have_text("1.00×")
    # A pinch arrives as small turns of the wheel with Ctrl: the slice follows the fingers.
    for _ in range(5):
        turn(-8, "Control")
    pinched = page.evaluate(camera)["panes"][0][1]
    assert abs(pinched - math.exp(0.35 + 0.4)) < 1e-6, pinched
    turn(8, "Control")
    assert abs(page.evaluate(camera)["panes"][0][1] - math.exp(0.35 + 0.32)) < 1e-6
    assert all(abs(a - b) < 2e-3 for a, b in zip(page.evaluate(under, list(spot)), held))

    # The wheel alone moves one slice and leaves the zoom, and with Shift it moves five the same way.
    before = crosshair(page)
    turn(100)
    one = crosshair(page)[2] - before[2]
    assert abs(one) == 1 and crosshair(page)[:2] == before[:2], (before, crosshair(page))
    turn(100, "Shift")
    assert crosshair(page)[2] == before[2] + 6 * one
    # Some browsers report the wheel with Shift as a sideways one.
    turn(-100, "Shift", sideways=True)
    assert crosshair(page)[2] == before[2] + one
    assert abs(page.evaluate(camera)["panes"][0][1] - math.exp(0.35 + 0.32)) < 1e-6
    # No further than the last slice, in the middle of its voxel.
    for _ in range(4):
        turn(100 * one, "Shift")
    assert crosshair(page)[2] == 24 and abs(page.evaluate(CROSSHAIR)[2] - 24.5 / 25) < 1e-6
    page.locator("#results-zoom-reset").click()
    assert page.evaluate(camera)["panes"] == []

    # Over the 3D view the wheel and the pinch are NiiVue's own, which zooms that view.
    page.mouse.move(*page.evaluate(MIDDLE, "Render"))
    solid = page.evaluate(camera)
    turn(-8, "Control")
    after = page.evaluate(camera)
    assert after["solid"] != solid["solid"] and after["panes"] == [] and after["shared"] == 1, (solid, after)
    assert (after["pixels"], after["page"]) == (solid["pixels"], solid["page"])
    page.keyboard.press("2")
    page.mouse.move(*page.evaluate(MIDDLE, "Render"))
    turn(-8, "Control")
    assert page.evaluate(camera)["solid"] != after["solid"]
    page.keyboard.press("1")
    print("Wheel: one slice, five with Shift, and a zoom of the slice under the pointer with Ctrl or a pinch. "
          "The 3D view keeps its own zoom.")


def flipped(page, files):
    """In an image whose voxels run the other way, the wheel with Shift goes the way the wheel alone does."""
    pick(page, "Open background image…")
    shown(page, "Flipped.nii")
    for pane, axis in (("Axial", 2), ("Coronal", 1), ("Sagittal", 0)):
        page.mouse.click(*point(page, pane))
        before, start = crosshair(page), page.evaluate(CROSSHAIR)[axis]
        page.mouse.wheel(0, 100)
        page.wait_for_function("start => (" + CROSSHAIR + ")()[%d] !== start" % axis, arg=start)
        one = crosshair(page)[axis] - before[axis]
        assert abs(one) == 1, (pane, before, crosshair(page))
        page.keyboard.down("Shift")
        page.mouse.wheel(0, 100)
        page.keyboard.up("Shift")
        assert crosshair(page)[axis] == before[axis] + 6 * one, (pane, before, crosshair(page))
    print("A flipped image: the wheel with Shift goes the way the wheel alone does, in every pane.")


def frames(page, files):
    """Comma and full stop step through the frames of a 4D image."""
    pick(page, "Open background image…")
    shown(page, "Cine.nii")
    page.mouse.click(*point(page, "Axial"))
    position = page.locator("#frame-position")
    expect(position).to_have_text("1 / 3")
    for key, frame in ((".", 2), (".", 3), (".", 3), (",", 2), (",", 1), (",", 1)):
        page.keyboard.press(key)
        expect(position).to_have_text(f"{frame} / 3")
    print("Frames: full stop for the next one, comma for the one before.")


def beside(page, files):
    """With two scans side by side, the keys act on the viewer under the pointer, and the other one follows."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")
    page.mouse.click(*point(page, "Axial"))
    both = "() => ['gl', 'gl-compare'].map(id => Array.from(window.viewers[id].scene.crosshairPos).map(value => Math.round(value * 25 - 0.5)))"
    assert page.evaluate(both) == [[12, 12, 12], [12, 12, 12]]
    point(page, "Axial", "gl-compare")
    page.keyboard.press("ArrowUp")
    page.wait_for_function("() => JSON.stringify((" + both + ")()) === '[[12,12,13],[12,12,13]]'")
    point(page, "Coronal", "gl-compare")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("() => JSON.stringify((" + both + ")()) === '[[12,11,13],[12,11,13]]'")
    point(page, "Sagittal")
    page.keyboard.press("ArrowUp")
    page.wait_for_function("() => JSON.stringify((" + both + ")()) === '[[13,11,13],[13,11,13]]'")
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  1, -1, 1")
    print("Side by side: the keys move the viewer under the pointer, and the other one goes with it.")


def results_keys(page, _):
    """The results workspace has the same keys."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    page.mouse.click(*point(page, "Axial"))
    lines = page.locator("#results-crosshairs")
    expect(lines).to_be_checked()
    page.keyboard.press("c")
    expect(lines).not_to_be_checked()
    before = page.evaluate(CROSSHAIR)
    page.keyboard.press("ArrowUp")
    page.wait_for_function("before => (" + CROSSHAIR + ")()[2] > before", arg=before[2])
    assert page.evaluate(COLORED, "Axial") > 50
    page.keyboard.down("h")
    page.wait_for_function("() => window.nativeAcceptanceViewer.overlaysHidden === true")
    assert page.evaluate(COLORED, "Axial") == 0
    page.keyboard.up("h")
    page.keyboard.press("?")
    expect(page.locator("#shortcut-list")).to_be_visible()
    page.keyboard.press("?")
    # A list that the page switches off while it loads gets the keyboard back. Its keys are not the image's
    # meanwhile.
    region = page.locator("#results-region")
    region.focus()
    page.evaluate("() => { window.giveBack = keepFocus(); document.getElementById('results-region').disabled = true; }")
    # The browser takes the keyboard from a control that was switched off when it next draws the page.
    page.wait_for_function("() => document.activeElement === document.body")
    before = page.evaluate(CROSSHAIR)
    for key in ("ArrowDown", "ArrowUp", "ArrowUp", "c"):
        page.keyboard.press(key)
    page.wait_for_timeout(100)
    assert page.evaluate(CROSSHAIR) == before
    expect(lines).not_to_be_checked()
    page.evaluate("() => { document.getElementById('results-region').disabled = false; window.giveBack(); }")
    assert page.evaluate("document.activeElement.id") == "results-region"
    print("Results workspace: the same keys.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-shortcuts-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            moving: {"image": ["scan"]},
            centers: {"image": ["even"]},
            controls: {"image": ["scan"]},
            hiding: {"image": ["scan"], "segmentation": ["mask"], "map": ["map"]},
            gestures: {"image": ["scan"]},
            flipped: {"image": ["flipped"]},
            frames: {"image": ["cine"]},
            beside: {"image": ["scan"], "compare": ["second"]},
        }
        index, _ = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_keys):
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
