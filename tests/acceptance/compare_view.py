"""Two scans side by side: one place, one zoom and one view mode in both viewers, each with its own contrast."""

import json
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, masks, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER, layer_panel
from workspace_requests import results_index

# The landmark in RAS, and two places that only one of the scans reaches.
LANDMARK = (4, -3, 0)
ONLY_FIRST, ONLY_SECOND = (10, 2, 0), (-15, 2, 0)
WATCH = """() => {
  window.viewers = {};
  const prototype = window.niivue.Niivue.prototype, original = prototype.createOnLocationChange;
  prototype.createOnLocationChange = function (...args) {
    const result = original.apply(this, args);
    window.viewers[this.canvas.id] = this;
    window.nativeAcceptanceViewer = window.viewers.gl || this;
    return result;
  };
}"""
SPOT = """([id, world]) => {
  const viewer = window.viewers[id];
  const found = viewer.frac2canvasPosWithTile(viewer.mm2frac(world, 0, true), viewer.sliceTypeAxial);
  return found && viewer.screenSlices[found.tileIndex].axCorSag === viewer.sliceTypeAxial ? found.pos : null;
}"""
RANGES = "id => window.viewers[id].volumes.map(volume => [volume.cal_min, volume.cal_max])"
CAMERA = "id => Array.from(window.viewers[id].scene.pan2Dxyzmm)"


def make_files(root):
    first = np.full(SHAPE, 60, np.int16)
    first[16, 9, 12] = 200
    # The second scan starts 5 mm further left, so its center and its edges lie elsewhere.
    second = np.full(SHAPE, 70, np.int16)
    second[21, 9, 12] = 180
    far = volume(root, "Far.nii", first, (70, 0, 0))
    cine = volume(root, "Cine.nii", np.repeat(first[..., None], 3, axis=3))
    mask = np.zeros(SHAPE, np.uint8)
    mask[14:19, 7:12, 10:15] = 1
    flow = volume(root, "Flow.nii", np.repeat(first[..., None], 3, axis=3).astype(np.float32))
    return {"first": volume(root, "First.nii", first), "second": volume(root, "Second.nii", second, (-5, 0, 0)),
            "far": far, "cine": cine, "mask": volume(root, "Mask.nii", mask), "flow": flow}


def watch(page, name):
    ready(page, name)
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")


def both(page):
    expect(page.locator("#view-compare")).to_be_visible()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")


def go(page, world):
    for axis, value in zip("ras", world):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + ", ".join(map(str, world)))


def spot(page, viewer, world):
    return page.evaluate(SPOT, [viewer, list(world)])


def same_spot(page, world):
    """The place lies at one spot of both canvases, which have one size."""
    first, second = spot(page, "gl", world), spot(page, "gl-compare", world)
    assert first and second and all(abs(a - b) <= 1 for a, b in zip(first, second)), (world, first, second)
    return first


def click(page, viewer, world):
    x, y = spot(page, viewer, world)
    box = page.locator("#" + viewer).bounding_box()
    page.mouse.click(box["x"] + x, box["y"] + y)


def brightness(page, viewer, world):
    """The canvas's color at a place, and one voxel beside it."""
    x, y = spot(page, viewer, world)
    box = page.locator("#" + viewer).bounding_box()
    return page.evaluate("""async ([png, points]) => {
      const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
      const canvas = new OffscreenCanvas(image.width, image.height), context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      return points.map(([x, y]) => context.getImageData(Math.round(x), Math.round(y), 1, 1).data[0]);
    }""", [__import__("base64").b64encode(page.locator("#" + viewer).screenshot()).decode("ascii"),
           [[x, y], [x, y - box["height"] / 12]]])


def linked(page, files):
    """One place, one zoom, one view mode. Each scan has its own contrast and its own line in the readout."""
    add = page.get_by_role("button", name="Browse for a scan to show side by side")
    chooser, name = page.locator("#manual-compare"), page.locator("#compare-name")
    expect(add).to_be_disabled()
    expect(chooser).to_be_disabled()
    pick(page, "Open background image…")
    watch(page, "First.nii")
    expect(add).to_be_enabled()
    expect(chooser).to_be_disabled()
    expect(page.locator("#view-compare")).to_be_hidden()
    alone = page.locator("#gl").bounding_box()

    add.click()
    both(page)
    expect(name).to_have_text("Second.nii")
    expect(page.locator("#view-name")).to_have_text("First.nii")
    expect(page.locator("#compare-link")).to_be_visible()
    expect(chooser.locator("option:checked")).to_have_text("Second.nii")
    expect(chooser).to_be_enabled()
    left, right = page.locator("#gl").bounding_box(), page.locator("#gl-compare").bounding_box()
    assert left["width"] == right["width"] and left["height"] == right["height"] == alone["height"], (left, right)
    assert abs(left["width"] * 2 + 2 - alone["width"]) <= 1 and right["x"] > left["x"] + left["width"], (left, right)
    # Three slices in each viewer, and the axial one is the largest.
    panes = page.evaluate("""() => Object.values(window.viewers).map(viewer => viewer.screenSlices.map(tile =>
      [tile.axCorSag, Math.abs(tile.leftTopWidthHeight[2])]))""")
    assert all(sorted(kind for kind, _ in viewer) == [0, 1, 2] for viewer in panes), panes
    assert all(max(viewer, key=lambda pane: pane[1])[0] == 0 for viewer in panes), panes

    go(page, LANDMARK)
    expect(page.locator("#background-readout")).to_have_text("First.nii  |  Voxel intensity: 200")
    expect(page.locator("#readout")).to_contain_text("Second.nii  |  Voxel intensity: 180")
    same_spot(page, LANDMARK)
    snapshot(page, "two-scans-side-by-side")
    page.locator("#results-crosshairs").uncheck()
    for viewer in ("gl", "gl-compare"):
        here, beside = brightness(page, viewer, LANDMARK)
        assert here > beside + 40, (viewer, here, beside)
    page.locator("#results-crosshairs").check()

    # A click in the second viewer moves the first one, and the other way round.
    click(page, "gl-compare", (-8, 6, 0))
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  -8, 6, 0")
    expect(page.locator("#readout")).to_contain_text("Second.nii  |  Voxel intensity: 70")
    click(page, "gl", LANDMARK)
    expect(page.locator("#readout")).to_contain_text("Second.nii  |  Voxel intensity: 180")

    # The zoom control, a pane's own zoom and a drag with the middle button reach both viewers.
    page.locator("#results-zoom").fill("2")
    page.wait_for_function("() => window.viewers['gl-compare'].scene.pan2Dxyzmm[3] === 2")
    wide = same_spot(page, LANDMARK)
    box = page.locator("#gl-compare").bounding_box()
    page.mouse.move(box["x"] + wide[0], box["y"] + wide[1])
    page.keyboard.down("Control")
    page.mouse.wheel(0, -300)
    page.keyboard.up("Control")
    page.wait_for_function("() => window.viewers.gl.paneCameras.size === 1")
    assert same_spot(page, LANDMARK) != wide
    page.locator("#results-zoom-reset").click()
    page.wait_for_function("() => window.viewers['gl-compare'].paneCameras.size === 0")
    centered = same_spot(page, LANDMARK)
    box = page.locator("#gl").bounding_box()
    page.mouse.move(box["x"] + centered[0], box["y"] + centered[1])
    page.mouse.down(button="middle")
    page.mouse.move(box["x"] + centered[0] + 40, box["y"] + centered[1] + 25, steps=4)
    page.mouse.up(button="middle")
    moved = same_spot(page, LANDMARK)
    assert abs(moved[0] - centered[0] - 40) <= 2 and abs(moved[1] - centered[1] - 25) <= 2, (centered, moved)
    page.locator("#results-zoom-reset").click()
    assert same_spot(page, LANDMARK) == centered

    page.get_by_role("button", name="3D", exact=True).click()
    page.wait_for_function("() => Object.values(window.viewers).every(v => v.opts.sliceType === v.sliceTypeRender)")
    page.get_by_role("button", name="Multi", exact=True).click()
    page.wait_for_function("() => Object.values(window.viewers).every(v => v.opts.sliceType === v.sliceTypeMultiplanar)")

    # A place that one scan does not reach.
    go(page, ONLY_FIRST)
    expect(page.locator("#readout")).to_contain_text("Second.nii  |  outside this image")
    expect(name).to_have_text("Second.nii (outside this image)")
    expect(page.locator("#view-compare")).to_have_class("view is-outside")
    click(page, "gl-compare", ONLY_SECOND)
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  -12, 2, 0")
    expect(page.locator("#readout")).to_contain_text("Second.nii  |  Voxel intensity: 70")
    expect(page.locator("#view-compare")).to_have_class("view")

    # Each scan has its own contrast, which the page keeps.
    panel = page.locator("#compare-panel fieldset")
    expect(panel.locator("legend")).to_have_text("Second.nii")
    # Its spatial information says where its own grid starts.
    panel.get_by_text("Spatial geometry information", exact=True).click()
    expect(panel.locator("pre")).to_have_text(
        "Second.nii · 25 × 25 × 25 · mm\nOrigin RAS -17, -12, -12\nSpacing 1, 1, 1\nOrientation\n1 0 0\n0 1 0\n0 0 1",
        use_inner_text=True)
    panel.get_by_text("Spatial geometry information", exact=True).click()
    low = panel.get_by_role("spinbutton", name="Second.nii contrast low", exact=True)
    high = panel.get_by_role("spinbutton", name="Second.nii contrast high", exact=True)
    before = page.evaluate(RANGES, "gl")
    for field, value in ((low, 65), (high, 150)):
        field.fill(str(value))
        field.press("Enter")
    assert page.evaluate(RANGES, "gl-compare") == [[65, 150]] and page.evaluate(RANGES, "gl") == before
    go(page, LANDMARK)
    page.reload()
    watch(page, "First.nii")
    both(page)
    expect(low).to_have_value("65")
    assert page.evaluate(RANGES, "gl-compare") == [[65, 150]]
    go(page, LANDMARK)
    same_spot(page, LANDMARK)

    # Masks stay with the first viewer, and the crosshairs can be put away in both.
    pick(page, "Add mask / segmentation…")
    displayed(page, "Mask.nii")
    page.wait_for_function("() => window.viewers.gl.volumes.length === 2")
    assert page.evaluate("() => window.viewers['gl-compare'].volumes.length") == 1
    page.locator("#results-crosshairs").uncheck()
    lines = page.evaluate("""() => ["slice-crosshairs", "slice-crosshairs-compare"].map(id => {
      const canvas = document.getElementById(id);
      const {data} = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
      let red = 0;
      for (let at = 0; at < data.length; at += 4) if (data[at] === 191 && !data[at + 1] && data[at + 3]) red++;
      return red;
    })""")
    assert lines == [0, 0], lines

    # A scan that cannot be shown is no longer chosen, and the page says why.
    changed = {"status": 409, "json": {"message": "File geometry changed."}}
    notice = page.locator("#manual-message")
    chooser.select_option(label="None")
    expect(page.locator("#view-compare")).to_be_hidden()
    page.route("**/api/files/*beside=1*", lambda route: route.fulfill(**changed))
    chooser.select_option(label="Second.nii")
    expect(notice).to_have_text("Second.nii — File geometry changed.")
    expect(chooser.locator("option:checked")).to_have_text("None")
    expect(page.locator("#view-compare")).to_be_hidden()
    page.unroute("**/api/files/*beside=1*")
    # The same answer changes nothing if it comes after the choice was withdrawn.
    held = []
    page.route("**/api/files/*beside=1*", lambda route: held.append(route))
    with page.expect_request("**/api/files/*beside=1*"):
        chooser.select_option(label="Second.nii")
    expect(notice).to_be_empty()
    chooser.select_option(label="None")
    held[0].fulfill(**changed)
    page.unroute("**/api/files/*beside=1*")
    page.evaluate("() => new Promise(done => setTimeout(done, 300))")
    expect(notice).to_be_empty()
    expect(page.locator("#view-compare")).to_be_hidden()
    chooser.select_option(label="Second.nii")
    both(page)
    # A scan that is picked again while it is listed is the one that the list names.
    chooser.select_option(label="None")
    expect(page.locator("#view-compare")).to_be_hidden()
    add.click()
    both(page)
    expect(chooser.locator("option")).to_have_text(["None", "Second.nii"])
    expect(chooser.locator("option:checked")).to_have_text("Second.nii")

    # Another background has no second scan until one is chosen for it. The first one gets it back.
    page.locator("#manual-background").select_option(label="Second.nii")
    watch(page, "Second.nii")
    expect(page.locator("#view-compare")).to_be_hidden()
    expect(chooser.locator("option:checked")).to_have_text("None")
    page.locator("#manual-background").select_option(label="First.nii")
    watch(page, "First.nii")
    both(page)
    chooser.select_option(label="None")
    expect(page.locator("#view-compare")).to_be_hidden()
    expect(page.locator("#view-name")).to_be_hidden()
    expect(page.locator("#readout")).not_to_contain_text("Second.nii")
    page.wait_for_function("width => document.getElementById('gl').getBoundingClientRect().width === width",
                           arg=alone["width"])
    print("Two scans: one place and one zoom in both, own contrast, places that one of them does not reach, "
          "and the choice kept for each background.")


def apart(page, files):
    """The switch between the viewers gives each scan a crosshair of its own, and brings them together again."""
    pick(page, "Open background image…")
    watch(page, "First.nii")
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    both(page)
    switch = page.get_by_role("button", name="Linked", exact=True)
    place, readout, first = page.locator("#position"), page.locator("#readout"), page.locator("#background-readout")
    expect(switch).to_have_attribute("aria-pressed", "true")
    go(page, LANDMARK)
    same_spot(page, LANDMARK)
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 180")
    switch.click()
    switch = page.get_by_role("button", name="Unlinked", exact=True)
    expect(switch).to_have_attribute("aria-pressed", "false")
    # Its line of the readout says where the second scan's own crosshair is.
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 180  |  RAS 4, -3, 0")
    click(page, "gl-compare", (-8, 6, 0))
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 70  |  RAS -8, 6, 0")
    expect(place).to_have_text("Position (RAS mm)  4, -3, 0")
    expect(first).to_have_text("First.nii  |  Voxel intensity: 200")
    # A new layer in the first viewer draws both again. The second scan stays where it is.
    pick(page, "Add mask / segmentation…")
    displayed(page, "Mask.nii")
    page.wait_for_function("() => window.viewers.gl.volumes.length === 2")
    expect(readout).to_have_text("Mask.nii  |  Label: 1\nSecond.nii  |  Voxel intensity: 70  |  RAS -8, 6, 0")
    masks(page, "Mask.nii", False)
    page.wait_for_function("() => window.viewers.gl.volumes.length === 1")
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 70  |  RAS -8, 6, 0")
    # The first scan moves on its own too, also to a place that the second one does not reach.
    click(page, "gl", (2, 2, 0))
    expect(place).to_have_text("Position (RAS mm)  2, 2, 0")
    expect(first).to_have_text("First.nii  |  Voxel intensity: 60")
    go(page, ONLY_FIRST)
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 70  |  RAS -8, 6, 0")
    expect(page.locator("#view-compare")).to_have_class("view")
    expect(page.locator("#compare-name")).to_have_text("Second.nii")
    # The keys and the wheel move the viewer under the pointer alone.
    x, y = spot(page, "gl-compare", (-8, 6, 0))
    box = page.locator("#gl-compare").bounding_box()
    page.mouse.move(box["x"] + x, box["y"] + y)
    page.keyboard.press("ArrowUp")
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 70  |  RAS -8, 6, 1")
    page.keyboard.press("ArrowDown")
    expect(place).to_have_text("Position (RAS mm)  " + ", ".join(map(str, ONLY_FIRST)))
    # Zoom and the view mode are still those of both.
    page.locator("#results-zoom").fill("2")
    page.wait_for_function("() => window.viewers['gl-compare'].scene.pan2Dxyzmm[3] === 2")
    page.locator("#results-zoom-reset").click()
    page.wait_for_function("() => window.viewers['gl-compare'].scene.pan2Dxyzmm[3] === 1")
    # The page keeps the choice. The second scan starts where the first one is, and goes its own way from there.
    go(page, LANDMARK)
    page.reload()
    watch(page, "First.nii")
    expect(page.locator("#view-compare")).to_be_visible()
    expect(page.locator("#compare-name")).to_have_text("Second.nii")
    # A step there and back with the keys, so that this check has the second viewer to read from.
    box = page.locator("#gl-compare").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.3)
    expect(readout).to_contain_text("RAS 4, -3, 0")
    page.keyboard.press("ArrowUp")
    expect(readout).to_contain_text("RAS 4, -3, 1")
    page.keyboard.press("ArrowDown")
    both(page)
    expect(switch).to_have_attribute("aria-pressed", "false")
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 180  |  RAS 4, -3, 0")
    click(page, "gl-compare", (-8, 6, 0))
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 70  |  RAS -8, 6, 0")
    expect(place).to_have_text("Position (RAS mm)  4, -3, 0")
    # Linked again, the second scan comes to where the first one is.
    switch.click()
    expect(page.get_by_role("button", name="Linked", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(readout).to_have_text("Second.nii  |  Voxel intensity: 180")
    same_spot(page, LANDMARK)
    click(page, "gl-compare", (-8, 6, 0))
    expect(place).to_have_text("Position (RAS mm)  -8, 6, 0")
    print("The switch between two scans: a crosshair for each, the same zoom, and back to one place.")


def refused(page, files):
    """Only another 3D scan that overlaps the background can be shown beside it."""
    pick(page, "Open background image…")
    watch(page, "First.nii")
    add = page.get_by_role("button", name="Browse for a scan to show side by side")
    status = page.locator("#file-status")
    for reason in ("disjoint physical extents", "4D sequence", "That is the background itself"):
        add.click()
        expect(status).to_contain_text(reason)
        expect(page.locator("#view-compare")).to_be_hidden()
    expect(page.locator("#manual-compare option")).to_have_count(1)
    # A sequence as the background keeps its frames while a 3D scan lies beside it.
    pick(page, "Open background image…")
    watch(page, "Cine.nii")
    page.locator("#manual-compare").select_option(label="First.nii")
    both(page)
    for frame in (1, 2):
        page.locator("#frame-index").fill(str(frame))
        expect(page.locator("#frame-position")).to_have_text(f"{frame + 1} / 3")
        expect(page.locator("#view-compare")).to_be_visible()
    go(page, LANDMARK)
    expect(page.locator("#readout")).to_contain_text("First.nii  |  Voxel intensity: 200")
    # The first viewer is named after what it shows, also a map that is inspected on its own.
    first = page.locator("#view-name")
    expect(first).to_have_text("Cine.nii")
    pick(page, "Add file…")
    panel = layer_panel(page, "Flow.nii")
    panel.get_by_role("button", name="Inspect independently", exact=True).click()
    expect(first).to_have_text("Flow.nii")
    panel.get_by_role("button", name="Return to background", exact=True).click()
    expect(first).to_have_text("Cine.nii")
    print("Refused beside the background: a scan elsewhere, a sequence, and the background itself.")


def results_pair(page, _):
    """A results bundle offers the other images of the visit that declare the same space."""
    expect(page.locator("#world-go")).to_be_enabled()
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    chooser = page.locator("#results-compare")
    expect(chooser.locator("option")).to_have_text(["None", "FLAIR", "PD"])
    chooser.select_option(label="FLAIR")
    both(page)
    expect(page.locator("#compare-name")).to_have_text("FLAIR")
    expect(page.locator("#view-name")).to_have_text("T1")
    go(page, (5, 3, 2))
    expect(page.locator("#readout")).to_contain_text("FLAIR  |  Voxel intensity: 50")
    same_spot(page, (5, 3, 2))
    panel = page.locator("#compare-panel fieldset")
    expect(panel.locator("legend")).to_have_text("FLAIR")
    # A results bundle tells the page nothing about a grid, so the file's header does.
    panel.get_by_text("Spatial geometry information", exact=True).click()
    expect(panel.locator("pre")).to_contain_text("FLAIR · ")
    expect(panel.locator("pre")).to_contain_text("Origin RAS ")
    expect(panel.locator("pre")).not_to_contain_text("mm")
    # A background that cannot be shown brings back the one before, with the scan beside it.
    message = page.locator("#results-message")
    page.locator("#results-image").select_option(label="DWI (external root unbound)")
    expect(message).to_contain_text("external root unbound")
    expect(page.locator("#image-name")).to_have_text("t1.nii")
    expect(chooser.locator("option:checked")).to_have_text("FLAIR")
    both(page)
    # Refreshing the files empties the first viewer for a moment. The second scan comes back with it,
    # also one that was chosen just before.
    refresh = page.locator("#results-rescan")
    for scan in ("FLAIR", "PD"):
        chooser.select_option(label=scan)
        refresh.click()
        expect(refresh).to_be_enabled()
        both(page)
        expect(page.locator("#compare-name")).to_contain_text(scan)
        expect(message).to_be_empty()
    chooser.select_option(label="FLAIR")
    expect(page.locator("#compare-name")).to_have_text("FLAIR")
    # The image that becomes the background is no longer offered beside itself.
    page.locator("#results-image").select_option(label="FLAIR")
    expect(page.locator("#image-name")).to_have_text("flair.nii")
    expect(chooser.locator("option")).to_have_text(["None", "T1", "PD"])
    expect(page.locator("#view-compare")).to_be_hidden()
    chooser.select_option(label="T1")
    both(page)
    expect(page.locator("#view-name")).to_have_text("FLAIR")
    page.locator("#results-overlay").select_option(label="ROI")
    expect(page.locator("#view-compare")).to_be_visible()
    chooser.select_option(label="None")
    expect(page.locator("#view-compare")).to_be_hidden()
    print("Results workspace: the visit's other images in the same space, side by side.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-compare-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            linked: {"image": ["first"], "compare": ["second", "second"], "segmentation": ["mask"]},
            apart: {"image": ["first"], "compare": ["second"], "segmentation": ["mask"]},
            refused: {"image": ["first", "cine"], "compare": ["far", "cine", "first"], "map": ["flow"]},
        }
        index, _ = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_pair):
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
