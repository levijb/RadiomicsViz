"""A mask as outlines: lines along its voxel edges in the slices, no fill there, and a filled 3D view."""

import base64
import json
import sys
import tempfile
import traceback
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from workspace_requests import results_index

CORAL, CYAN = [245, 112, 96], [53, 213, 218]
# Screen positions of world points in one pane, and the pane's box, in canvas pixels.
SPOTS = """([points, plane]) => {
  const viewer = window.nativeAcceptanceViewer, kind = viewer["sliceType" + plane];
  return points.map(world => {
    const found = viewer.frac2canvasPosWithTile(viewer.mm2frac(world, 0, true), kind);
    return found && viewer.screenSlices[found.tileIndex].axCorSag === kind ? found.pos : null;
  });
}"""
COLORS = """async ([png, runs]) => {
  const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
  const canvas = new OffscreenCanvas(image.width, image.height), context = canvas.getContext("2d");
  context.drawImage(image, 0, 0);
  return runs.map(([x, y, width, height]) => {
    const {data} = context.getImageData(Math.round(x), Math.round(y), Math.max(1, Math.round(width)),
      Math.max(1, Math.round(height)));
    return Array.from({length: data.length / 4}, (_, index) => Array.from(data.slice(index * 4, index * 4 + 3)));
  });
}"""


def make_files(root):
    scan = volume(root, "Scan.nii", np.full(SHAPE, 100, np.int16))
    # A small map behind the masks: on the scan's whole grid, its zeros would be painted over them.
    region = np.zeros(SHAPE, np.uint8)
    region[6:13, 8:17, 8:17] = 1
    region[13:19, 8:17, 8:17] = 2
    other = np.zeros(SHAPE, np.uint8)
    other[20:23, 8:17, 8:17] = 1
    values = np.linspace(40, 60, 9, dtype=np.float32)[:, None, None] * np.ones((9, 3, 9), np.float32)
    # 2 mm voxels that start half a voxel off the scan's grid.
    affine = np.diag([2.0, 2.0, 2.0, 1.0])
    affine[:3, 3] = [-8.5, -8.5, -8.5]
    coarse = nib.Nifti1Image(np.ones((4, 4, 4), np.uint8), affine)
    coarse.header.set_xyzt_units("mm")
    coarse.to_filename(root / "Coarse.nii")
    # The same block turned by 30 degrees about the S axis.
    turn = np.radians(30)
    tilted_affine = np.eye(4)
    tilted_affine[:2, :2] = [[np.cos(turn), -np.sin(turn)], [np.sin(turn), np.cos(turn)]]
    tilted_affine[:3, 3] = tilted_affine[:3, :3] @ [-4.5, -4.5, -4.5]
    tilted = nib.Nifti1Image(np.ones((10, 10, 10), np.uint8), tilted_affine)
    tilted.header.set_xyzt_units("mm")
    tilted.to_filename(root / "Tilted.nii")
    # A scan whose slices are tilted by 10 degrees about the R axis, with a slab in its middle slice.
    lean = np.radians(10)
    leaning = np.eye(4)
    leaning[1:3, 1:3] = [[np.cos(lean), -np.sin(lean)], [np.sin(lean), np.cos(lean)]]
    leaning[:3, 3] = -leaning[:3, :3] @ [12, 12, 12]
    slab = np.zeros(SHAPE, np.uint8)
    slab[6:19, 3:22, 12] = 1
    for name, values in (("Leaning.nii", np.full(SHAPE, 100, np.int16)), ("Slab.nii", slab)):
        image = nib.Nifti1Image(values, leaning)
        image.header.set_xyzt_units("mm")
        image.to_filename(root / name)
    # A scan with an even number of slices, and a mask in each of the two middle ones.
    even = np.eye(4)
    even[:3, 3] = -12
    for name, slice_ in (("Even.nii", None), ("Upper.nii", 12), ("Lower.nii", 11)):
        values = np.zeros((24, 24, 24), np.uint8) if slice_ else np.full((24, 24, 24), 100, np.int16)
        if slice_:
            values[6:18, 6:18, slice_] = 1
        image = nib.Nifti1Image(values, even)
        image.header.set_xyzt_units("mm")
        image.to_filename(root / name)
    # A mask on the scan's grid whose file does not say what its units are.
    nib.Nifti1Image(region, even).to_filename(root / "Unitless.nii")
    extra = {name.lower(): root / (name + ".nii") for name in ("Leaning", "Slab", "Even", "Upper", "Lower", "Unitless")}
    return {**extra,
            "scan": scan, "region": volume(root, "Region.nii", region), "other": volume(root, "Other.nii", other),
            "map": volume(root, "Map.nii", values, (8, 20, 8)), "coarse": root / "Coarse.nii",
            "tilted": root / "Tilted.nii"}


def start(page, name="Scan.nii"):
    pick(page, "Open background image…")
    shown(page, name)


def shown(page, name="Scan.nii"):
    ready(page, name)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")


def settled(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def spots(page, points, plane="Axial"):
    return page.evaluate(SPOTS, [[list(point) for point in points], plane])


def colors(page, runs):
    settled(page)
    png = base64.b64encode(page.locator("#gl").screenshot()).decode("ascii")
    return page.evaluate(COLORS, [png, runs])


def at(page, points, plane="Axial"):
    """The color at each world point of a pane."""
    return [run[0] for run in colors(page, [[x, y, 1, 1] for x, y in spots(page, points, plane)])]


def near(color, wanted, tolerance=40):
    return max(abs(a - b) for a, b in zip(color, wanted)) <= tolerance


def across(page, first, second, wanted, plane="Axial", plain=(0, 0, 0)):
    """How wide a line of one color is, in pixels, on the straight run between two world points of a pane.

    A line's edge covers part of a pixel, so each pixel counts for its share of the line's color.
    """
    (x0, y0), (x1, y1) = spots(page, [first, second], plane)
    run, = colors(page, [[min(x0, x1), min(y0, y1), abs(x1 - x0) + 1, abs(y1 - y0) + 1]])
    line = [a - b for a, b in zip(wanted, plain)]
    length = sum(channel * channel for channel in line)
    shares = [sum((a - b) * channel for a, b, channel in zip(color, plain, line)) / length for color in run]
    return sum(share for share in shares if share > 0.1)


def wide(page, first, second, wanted, width, plane="Axial"):
    found = across(page, first, second, wanted, plane)
    if abs(found - width) > 0.4:
        (x0, y0), (x1, y1) = spots(page, [first, second], plane)
        run, = colors(page, [[min(x0, x1), min(y0, y1), abs(x1 - x0) + 1, abs(y1 - y0) + 1]])
        raise AssertionError((first, second, plane, found, width, [color for color in run if any(color)]))


def style(panel, name):
    return panel.get_by_role("group", name=name + " style").get_by_role


def outlined(page, files):
    """Voxel edges in the three slices, at the width chosen, with nothing inside and the 3D view as before."""
    start(page)
    plain = at(page, [(0, 0, 0)])[0]
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, "Region.nii")
    displayed(page, "Other.nii")
    pick(page, "Add file…")
    displayed(page, "Map.nii")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 4")
    panel.get_by_role("slider", name="Region.nii opacity", exact=True).fill("1")
    button = style(panel, "Region.nii")
    expect(button("button", name="Filled", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(panel.get_by_role("slider", name="Region.nii line width")).to_have_count(0)
    # Voxel centers of label 1, label 2, the other mask and the map. The first label ends at R -6.5 and A -4.5.
    inside = [(-3, 0, 0), (4, 0, 0), (9, 0, 0), (0, 9, 0)]
    filled = at(page, inside)
    assert near(filled[0], CORAL, 3) and near(filled[1], CYAN, 3) and plain not in filled, (filled, plain)
    render = page.evaluate("""() => {
      const viewer = window.nativeAcceptanceViewer;
      return viewer.screenSlices.find(tile => tile.axCorSag === viewer.sliceTypeRender).leftTopWidthHeight;
    }""")
    solid = colors(page, [render])[0]

    button("button", name="Outline", exact=True).click()
    expect(button("button", name="Outline", exact=True)).to_have_attribute("aria-pressed", "true")
    width = panel.get_by_role("slider", name="Region.nii line width")
    expect(width).to_have_value("2")
    lined = at(page, inside)
    snapshot(page, "mask-outlines")
    assert lined[:2] == [plain, plain] and lined[2:] == filled[2:], (lined, filled, plain)
    # A run across an edge meets a line of two pixels, in the color of the label on that side.
    for first, second, color in (((-9, 0, 0), (-4, 0, 0), CORAL), ((4, 0, 0), (7, 0, 0), CYAN),
                                 ((-3, -7, 0), (-3, -2, 0), CORAL), ((-3, 2, 0), (-3, 7, 0), CORAL)):
        wide(page, first, second, color, 2)
    for plane, first, second in (("Coronal", (-9, 0, 0), (-4, 0, 0)), ("Coronal", (-3, 0, 2), (-3, 0, 7)),
                                 ("Sagittal", (0, -7, 0), (0, -2, 0)), ("Sagittal", (0, 0, 2), (0, 0, 7))):
        wide(page, first, second, CORAL, 2, plane)
    # Where the two labels meet, the line has one of their colors.
    meeting = at(page, [(0.5, 0, 0)])[0]
    assert near(meeting, CORAL, 60) or near(meeting, CYAN, 60), meeting
    assert colors(page, [render])[0] == solid, "The 3D view should stay filled"

    width.fill("4")
    expect(panel.locator(".outline-style output")).to_have_text("4 px")
    wide(page, (-9, 0, 0), (-4, 0, 0), CORAL, 4)
    # The mask's last slice has an outline too, and the next one has nothing.
    page.locator("#world-s").fill("4")
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  0, 0, 4")
    assert at(page, [(-3, 0, 4)])[0] == plain
    wide(page, (-9, 0, 4), (-4, 0, 4), CORAL, 4)
    page.locator("#world-s").fill("5")
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  0, 0, 5")
    wide(page, (-9, 0, 5), (-4, 0, 5), CORAL, 0)
    page.locator("#world-s").fill("0")
    page.locator("#world-go").click()

    # The lines take the layer's color and opacity, and go with it when it is hidden.
    panel.locator(".color-trigger").click()
    panel.get_by_role("button", name="Solid color · White", exact=True).click()
    wide(page, (-9, 0, 0), (-4, 0, 0), [255, 255, 255], 4)
    half = [(255 + plain[0]) // 2] * 3
    panel.get_by_role("slider", name="Region.nii opacity", exact=True).fill("0.5")
    wide(page, (-9, 0, 0), (-4, 0, 0), half, 4)
    panel.get_by_role("checkbox", name="Show layer", exact=True).uncheck()
    wide(page, (-9, 0, 0), (-4, 0, 0), half, 0)
    assert colors(page, [render])[0] != solid
    panel.get_by_role("checkbox", name="Show layer", exact=True).check()

    # The style is kept for the next visit, and Filled brings the fill back.
    page.reload()
    shown(page)
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 4")
    expect(button("button", name="Outline", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(width).to_have_value("4")
    assert at(page, inside)[:2] == [plain, plain]
    wide(page, (-9, 0, 0), (-4, 0, 0), half, 4)
    button("button", name="Filled", exact=True).click()
    assert plain not in at(page, inside)
    assert page.evaluate("() => window.nativeAcceptanceViewer.outlines.slices") is None
    print("Outline: two-pixel and four-pixel lines on the voxel edges of three slices, nothing inside, "
          "other layers and the 3D view filled, kept on reload.")


def condensed(page, files):
    """The two buttons share a line with "Show layer", and a note about units alone takes one line."""
    start(page)
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, "Unitless.nii")
    group = panel.get_by_role("group", name="Unitless.nii style", exact=True)
    expect(group).to_be_visible()
    # The scan has one value: no contrast to set, but its grid to read.
    scan = page.locator("#manual-scan fieldset")
    expect(scan.locator("legend")).to_have_text("Scan.nii")
    expect(scan.locator(".tone")).to_be_hidden()
    scan.get_by_text("Spatial geometry information", exact=True).click()
    expect(scan.locator("pre")).to_contain_text("Scan.nii · 25 × 25 × 25 · mm")
    scan.get_by_text("Spatial geometry information", exact=True).click()
    expect(panel.get_by_text("Style", exact=True)).to_have_count(0)
    middle = lambda box: box["y"] + box["height"] / 2
    label, buttons = panel.locator(".layer-show .results-check").bounding_box(), group.bounding_box()
    assert buttons["x"] >= label["x"] + label["width"] and abs(middle(buttons) - middle(label)) < 3, (label, buttons)
    inner = panel.locator(".manual-style").bounding_box()
    assert abs(buttons["x"] + buttons["width"] - inner["x"] - inner["width"]) < 2, (buttons, inner)
    # The line's width comes below, and the buttons stay where they are.
    group.get_by_role("button", name="Outline", exact=True).click()
    width = panel.get_by_role("slider", name="Unitless.nii line width")
    expect(width).to_be_visible()
    assert group.bounding_box() == buttons and width.bounding_box()["y"] > buttons["y"] + buttons["height"]
    group.get_by_role("button", name="Filled", exact=True).click()
    expect(width).to_be_hidden()
    # A narrow sidebar puts the buttons on a line of their own instead of squeezing the words.
    lines = """element => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return new Set(Array.from(range.getClientRects(), box => Math.round(box.top))).size;
    }"""
    warning = panel.locator(".layer-warning")
    expect(warning).to_have_text("Spatial units are unspecified.")
    assert warning.evaluate(lines) == 1
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    snapshot(page, "mask-style-beside-show-layer")
    print("A mask's Filled and Outline sit beside Show layer, and the note about units alone has one line.")


def other_grids(page, files):
    """A mask on its own grid is outlined along its own voxels, also when that grid is tilted."""
    start(page)
    plain = at(page, [(0, 0, 0)])[0]
    pick(page, "Add mask / segmentation…")
    coarse = displayed(page, "Coarse.nii")
    coarse.get_by_role("slider", name="Coarse.nii opacity", exact=True).fill("1")
    style(coarse, "Coarse.nii")("button", name="Outline", exact=True).click()
    # Its voxels are 2 mm wide, from -9.5 to -1.5: off the scan's own edges at -9.5, -8.5 and so on.
    page.locator("#world-s").fill("-5")
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  0, 0, -5")
    assert at(page, [(-5, -5, -5)])[0] == plain
    wide(page, (-12, -5, -5), (-7, -5, -5), CORAL, 2)
    wide(page, (-4, -5, -5), (1, -5, -5), CORAL, 2)
    edges = spots(page, [(-9.5, -5, -5), (-1.5, -5, -5)])
    run, = colors(page, [[edges[0][0] - 3, edges[0][1], edges[1][0] - edges[0][0] + 7, 1]])
    hits = [index - 3 for index, color in enumerate(run) if near(color, CORAL, 90)]
    span = edges[1][0] - edges[0][0]
    assert hits and all(min(abs(hit), abs(hit - span)) <= 2 for hit in hits), (hits, span)

    pick(page, "Add mask / segmentation…")
    tilted = displayed(page, "Tilted.nii")
    coarse.get_by_role("checkbox", name="Show layer", exact=True).uncheck()
    tilted.get_by_role("slider", name="Tilted.nii opacity", exact=True).fill("1")
    page.locator("#world-s").fill("0")
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  0, 0, 0")
    whole = at(page, [(0, 0, 0), (0, 6, 0), (6, 0, 0)])
    assert near(whole[0], CYAN, 3) and whole[1] == whole[2] == plain, whole
    style(tilted, "Tilted.nii")("button", name="Outline", exact=True).click()
    assert at(page, [(0, 0, 0)])[0] == plain
    # A square of 10 mm turned by 30 degrees: its edges cross the R axis 5 / cos 30 = 5.77 mm from the center.
    for first, second in (((2, 0, 0), (9, 0, 0)), ((-9, 0, 0), (-2, 0, 0)), ((0, 2, 0), (0, 9, 0))):
        assert 1.5 <= across(page, first, second, CYAN) <= 4, (first, second, across(page, first, second, CYAN))
    (left, row), (right, _) = spots(page, [(2, 0, 0), (9, 0, 0)])
    run, = colors(page, [[left, row, right - left + 1, 1]])
    hit = next(index for index, color in enumerate(run) if near(color, CYAN, 90))
    assert abs(hit / (right - left) * 7 + 2 - 5.77) < 0.5, hit
    print("Outlines follow a coarser grid's own voxel edges, and a tilted grid's edges within half a millimeter.")


def voxels(page, points, size=25):
    """Screen positions of voxel centers of the background in the axial pane, which shows their slice."""
    return page.evaluate("""([points, size]) => {
      const viewer = window.nativeAcceptanceViewer;
      return points.map(voxel => viewer.frac2canvasPosWithTile(voxel.map(index => (index + 0.5) / size),
        viewer.sliceTypeAxial).pos);
    }""", [[list(point) for point in points], size])


def leaning_scan(page, files):
    """On a tilted scan the lines surround the voxels of the slice on display, out to its far edges."""
    start(page, "Leaning.nii")
    plain = at(page, [(0, 0, 0)])[0]
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, "Slab.nii")
    panel.get_by_role("slider", name="Slab.nii opacity", exact=True).fill("1")
    # The slab fills columns 6 to 18 and rows 3 to 21 of the middle slice, and no other slice.
    inside = [(7, 4, 12), (17, 20, 12), (12, 12, 12)]
    found = colors(page, [[x, y, 1, 1] for x, y in voxels(page, inside)])
    assert all(near(run[0], CORAL, 3) for run in found), found
    style(panel, "Slab.nii")("button", name="Outline", exact=True).click()
    found = colors(page, [[x, y, 1, 1] for x, y in voxels(page, inside)])
    assert all(run[0] == plain for run in found), (found, plain)
    for first, second in (((12, 0, 12), (12, 5, 12)), ((12, 19, 12), (12, 24, 12)),
                          ((3, 4, 12), (8, 4, 12)), ((16, 20, 12), (21, 20, 12))):
        (x0, y0), (x1, y1) = voxels(page, [first, second])
        run, = colors(page, [[min(x0, x1), min(y0, y1), abs(x1 - x0) + 1, abs(y1 - y0) + 1]])
        line = sum(share for share in (sum(a * b for a, b in zip(color, CORAL)) / sum(c * c for c in CORAL)
                                       for color in run) if share > 0.1)
        assert abs(line - 2) <= 0.4, (first, second, line)
    print("A scan tilted by 10 degrees: the outline is that of its own slice, also 9 voxels from the crosshair.")


def between_slices(page, files):
    """With the crosshair on the border of two slices, the outline is that of the slice which is shown."""
    start(page, "Even.nii")
    pick(page, "Add mask / segmentation…")
    panels = {name: displayed(page, name + ".nii") for name in ("Upper", "Lower")}
    for name, panel in panels.items():
        panel.get_by_role("slider", name=name + ".nii opacity", exact=True).fill("1")
    for position in ((0, 0, -0.5), (0.5, 0.5, -0.5), (0, 0, 0), (0, 0, -1)):
        for axis, value in zip("ras", position):
            page.locator("#world-" + axis).fill(str(value))
        page.locator("#world-go").click()
        expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + ", ".join(map(str, position)))
        center, edge = (0, 0, position[2]), ((-9, 0, position[2]), (-4, 0, position[2]))
        for panel in panels.values():
            panel.get_by_role("button", name="Filled", exact=True).click()
        filled = at(page, [center])[0]
        assert near(filled, CORAL, 3) or near(filled, CYAN, 3), (position, filled)
        for panel in panels.values():
            panel.get_by_role("button", name="Outline", exact=True).click()
        assert at(page, [center])[0] == [0, 0, 0]
        mine = CORAL if near(filled, CORAL, 3) else CYAN
        (x0, y0), (x1, _) = spots(page, edge)
        run, = colors(page, [[x0, y0, x1 - x0 + 1, 1]])
        assert abs(across(page, *edge, mine) - 2) <= 0.4 and near(max(run, key=sum), mine), (position, filled, run)
    print("On the border between two slices, Filled and Outline show the same slice's mask.")


def results_masks(page, _):
    """The results workspace outlines its ROI mask and a label overlay."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    page.locator("#results-crosshairs").uncheck()
    roi = page.locator('[data-results-layer="roi"]')
    background = page.locator('[data-results-layer="image"]')
    expect(background.locator(".outline-choice")).to_be_hidden()
    roi.locator("[data-opacity]").fill("1")
    inside, edge = (0, 0, 0), ((-9, 0, 0), (-2, 0, 0))
    filled = at(page, [inside])[0]
    style(roi, "ROI")("button", name="Outline", exact=True).click()
    lined = at(page, [inside])[0]
    assert lined != filled, (filled, lined)
    wide(page, *edge, filled, 2)
    # As the overlay, the same mask has a style of its own.
    page.locator("#results-roi").select_option(value="")
    page.locator("#results-overlay").select_option(label="ROI")
    overlay = page.locator('[data-results-layer="overlay"]')
    expect(overlay.locator(".color-trigger")).to_be_visible()
    expect(style(overlay, "ROI")("button", name="Outline", exact=True)).to_have_attribute("aria-pressed", "true")
    overlay.locator("[data-opacity]").fill("1")
    assert at(page, [inside])[0] == lined
    wide(page, *edge, CORAL, 2)
    style(overlay, "ROI")("button", name="Filled", exact=True).click()
    assert near(at(page, [inside])[0], CORAL, 3)
    # Without a background the mask is the first layer, which has no tissue under it: no style to choose.
    style(overlay, "ROI")("button", name="Outline", exact=True).click()
    page.locator("#results-image").select_option(value="")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
    expect(overlay.locator(".color-trigger")).to_be_visible()
    expect(overlay.locator(".outline-choice")).to_be_hidden()
    expect(overlay.locator(".outline-style")).to_be_hidden()
    assert near(at(page, [inside])[0], CORAL, 3)
    print("Results workspace: the ROI mask and a mask overlay as outlines.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-outlines-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            outlined: {"image": [["scan"]], "segmentation": [["region", "other"]], "map": [["map"]]},
            condensed: {"image": [["scan"]], "segmentation": [["unitless"]]},
            other_grids: {"image": [["scan"]], "segmentation": [["coarse"], ["tilted"]]},
            leaning_scan: {"image": [["leaning"]], "segmentation": [["slab"]]},
            between_slices: {"image": [["even"]], "segmentation": [["upper", "lower"]]},
        }
        index, _ = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_masks):
                if selected and check.__name__ not in selected:
                    continue
                try:
                    if check in plans:
                        choices = {role: [[files[name] for name in names] for names in picks]
                                   for role, picks in plans[check].items()}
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
