"""The slice sheet: which slices it shows, where they are, and what a click, a key and the wheel do there."""

import json
import re
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from compare_view import WATCH, go
from display_controls import enter, settled, tone
from large_view import shown
from manual_workspace import SHAPE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from save_picture import options, save
from workspace_requests import results_index

# Every slice of the sheet: its label with its color, its box on the page, and the color in its middle.
SHEET = """id => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, {canvas, gl} = viewer;
  const context = document.getElementById(id === "gl-compare" ? "slice-crosshairs-compare" : "slice-crosshairs").getContext("2d");
  const own = context.fillText, labels = [], letters = [];
  context.fillText = (text, x, y) => {
    (/ /.test(text) ? labels : letters).push([text, context.fillStyle]);
    own.call(context, text, x, y);
  };
  viewer.drawScene();
  delete context.fillText;
  const bounds = canvas.getBoundingClientRect(), scale = bounds.width / canvas.width, pixel = new Uint8Array(4);
  const tiles = Object.fromEntries(viewer.screenSlices.map(tile => {
    const [x, y, w, h] = tile.leftTopWidthHeight, across = x + w / 2, down = y + h / 2;
    gl.readPixels(Math.floor(across), gl.drawingBufferHeight - 1 - Math.floor(down), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
    return [tile.number, {box: [bounds.left + Math.min(x, x + w) * scale, bounds.top + y * scale, Math.abs(w) * scale, h * scale],
      middle: [bounds.left + across * scale, bounds.top + down * scale], color: pixel[0], type: tile.axCorSag}];
  }));
  return {labels, letters, tiles};
}"""
# Where one slice of the sheet shows a place, in page coordinates.
SPOT = """([id, number, world]) => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, {canvas} = viewer;
  const bounds = canvas.getBoundingClientRect(), scale = bounds.width / canvas.width;
  const tile = viewer.screenSlices.find(tile => tile.number === number), [x, y, w, h] = tile.leftTopWidthHeight;
  const [u, v] = viewer.swizzleVec3MM(world, tile.axCorSag);
  return [(x + (u - tile.leftTopMM[0]) / tile.fovMM[0] * w) * scale + bounds.left,
    (y + (1 - (v - tile.leftTopMM[1]) / tile.fovMM[1]) * h) * scale + bounds.top];
}"""
# Whether the annotations have a line within two pixels of a place on the page.
LINE = """([x, y]) => {
  const canvas = document.getElementById("slice-crosshairs"), bounds = canvas.getBoundingClientRect();
  const scale = canvas.width / bounds.width;
  const {data} = canvas.getContext("2d").getImageData((x - bounds.left) * scale - 2, (y - bounds.top) * scale - 2, 5, 5);
  return Array.from({length: 25}, (_, index) => data[index * 4 + 3]).some(alpha => alpha > 60);
}"""
PLAIN, MARKED = "#c3cde2", "#ffd34d"


def value(world):
    """The scan's value at a place, in the part that is not empty."""
    x, y, z = (part + 12 for part in world)
    return 40 + 2 * x + 3 * y + 4 * z


def make_files(root):
    x, y, z = np.meshgrid(*map(np.arange, SHAPE), indexing="ij")
    scan = np.where((abs(x - 12) < 10) & (abs(y - 12) < 9) & (z > 3) & (z < 22), 40 + 2 * x + 3 * y + 4 * z, 0)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 10:15] = 1
    short = scan[:, :, 8:].astype(np.int16)
    return {"scan": volume(root, "Scan.nii", scan.astype(np.int16)), "mask": volume(root, "Mask.nii", mask),
            # The same values five mm further to the right, without the lowest eight slices.
            "second": volume(root, "Second.nii", short, (5, 0, 8))}


def sheet(page, viewer="gl"):
    settled(page)
    return page.evaluate(SHEET, viewer)


def places(found):
    return [float(text.split()[1]) for text, _ in found["labels"]]


def marked(found):
    return [text for text, color in found["labels"] if color == MARKED]


def position(page, *world):
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + ", ".join(map(str, world)))


def opened(page):
    pick(page, "Open background image…")
    shown(page)
    contrast = tone(page.locator("#results-sidebar"), "Scan.nii")
    enter(contrast["low"], 0)
    enter(contrast["high"], 255)
    page.get_by_role("button", name="Sheet", exact=True).click()


def slices(page, files):
    """The sheet has the slices that its controls say, and each one shows its own place."""
    mode, multi = page.get_by_role("button", name="Sheet", exact=True), page.get_by_role("button", name="Multi", exact=True)
    expect(mode).to_be_disabled()
    opened(page)
    controls, note = page.locator("#sheet-controls"), page.locator("#sheet-note")
    first, last, count = (page.locator("#sheet-" + name) for name in ("first", "last", "count"))
    expect(mode).to_have_attribute("aria-pressed", "true")
    expect(multi).to_have_attribute("aria-pressed", "false")
    expect(controls).to_be_visible()
    expect(page.locator("#cut")).to_be_hidden()
    # It starts with the slices that have something in them. There are 18, fewer than it would show.
    found = sheet(page)
    assert places(found) == list(range(-8, 10)), found["labels"]
    expect(first).to_have_value("-8")
    expect(last).to_have_value("9")
    expect(page.locator("#sheet-number")).to_have_text("18")
    expect(note).to_contain_text("Every slice, 1 mm apart.")
    assert [text for text, _ in found["letters"]] == ["L", "R", "A", "P"], found["letters"]
    for number, z in enumerate(range(-8, 10)):
        assert abs(found["tiles"][str(number)]["color"] - value((0, 0, z))) <= 1, (z, found["tiles"][str(number)])
    boxes = [tile["box"] for tile in found["tiles"].values()]
    for index, (x, y, w, h) in enumerate(boxes):
        for left, top, wide, high in boxes[index + 1:]:
            assert x + w <= left + 1 or left + wide <= x + 1 or y + h <= top + 1 or top + high <= y + 1, boxes
    snapshot(page, "slice-sheet")

    # Fewer slices are spread over the same range, and are larger.
    count.fill("6")
    found = sheet(page)
    assert places(found) == [-8, -5, -1, 2, 6, 9] and boxes[0][2] < found["tiles"]["0"]["box"][2], found["labels"]
    expect(note).to_contain_text("One slice every 3.4 mm.")
    for number, z in enumerate(places(found)):
        assert abs(found["tiles"][str(number)]["color"] - value((0, 0, z))) <= 1
    # A range is typed in mm. It ends at slices that the image has, in either order.
    enter(first, 4.4)
    assert places(sheet(page)) == [4, 5, 6, 7, 8, 9]
    enter(last, -99)
    expect(first).to_have_value("-12")
    expect(last).to_have_value("4")
    assert places(sheet(page)) == [-12, -9, -6, -2, 1, 4]
    first.fill("")
    first.press("Enter")
    expect(first).to_have_value("-12")
    # Each direction has a range of its own.
    for name, axis, ends in (("Coronal", 1, [-8, 8]), ("Sagittal", 0, [-9, 9])):
        page.get_by_role("button", name=name, exact=True).click()
        found = sheet(page)
        assert [places(found)[0], places(found)[-1]] == ends and found["labels"][0][0].startswith("RAS"[axis]), found
        for number, place in enumerate(places(found)):
            # The middle of a slice in this direction lies at 0 in the other two.
            world = [0, 0, 0]
            world[axis] = place
            assert abs(found["tiles"][str(number)]["color"] - value(world)) <= 1, (name, place, found)
    page.get_by_role("button", name="Axial", exact=True).click()
    expect(last).to_have_value("4")
    multi.click()
    expect(controls).to_be_hidden()
    expect(page.locator("#cut")).to_be_visible()
    assert not sheet(page)["labels"]
    print("Slices: their number, range, direction, places and values.")


def visits(page, files):
    """A click goes to a slice, a double-click opens it, and the way back leads to the sheet."""
    opened(page)
    page.locator("#sheet-count").fill("6")
    mode = page.get_by_role("button", name="Sheet", exact=True)
    page.locator("#results-crosshairs").check()
    go(page, [0, 0, 0])
    # The crosshair is between the slices at -1 and 2, nearer to the first.
    found = sheet(page)
    assert marked(found) == ["S -1"], found["labels"]
    page.mouse.click(*page.evaluate(SPOT, ["gl", 4, [3, -5, 6]]))
    position(page, 3, -5, 6)
    expect(page.locator("#background-voxel-value")).to_contain_text(f"Voxel intensity: {value((3, -5, 6))}")
    found = sheet(page)
    assert marked(found) == ["S 6"]
    # The crosshair is in that slice only.
    x, y, w, h = found["tiles"]["4"]["box"]
    at = page.evaluate(SPOT, ["gl", 4, [3, -5, 6]])
    assert page.evaluate(LINE, [at[0], y + 12]) and page.evaluate(LINE, [x + w - 12, at[1]])
    other = page.evaluate(SPOT, ["gl", 3, [3, -5, 2]])
    assert not page.evaluate(LINE, [other[0], found["tiles"]["3"]["box"][1] + 12])

    # The wheel and the arrows go through the image one slice at a time.
    page.mouse.move(*at)
    page.mouse.wheel(0, 120)
    expect(page.locator("#position")).not_to_have_text(re.compile("6$"))
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#position")).to_have_text(re.compile(r"mm\)  4, -5, [57]$"))

    # Zoom is for all slices, about the place under the pointer.
    page.keyboard.down("Control")
    page.mouse.wheel(0, -240)
    page.keyboard.up("Control")
    settled(page)
    near = page.evaluate(SPOT, ["gl", 4, [3, -5, 6]])
    # A browser gives the pointer's place in whole pixels, which the zoom enlarges.
    assert all(abs(a - b) < 2.5 for a, b in zip(near, at)), (near, at)
    assert page.evaluate(SPOT, ["gl", 0, [8, 0, -8]])[0] - page.evaluate(SPOT, ["gl", 0, [0, 0, -8]])[0] > 8 * w / 25 * 1.2
    page.locator("#results-zoom-reset").click()

    # A double-click opens the slice where it was clicked, and leaves the contrast alone.
    page.mouse.dblclick(*page.evaluate(SPOT, ["gl", 1, [-4, 2, -5]]))
    position(page, -4, 2, -5)
    settled(page)
    large = page.evaluate("() => [window.nativeAcceptanceViewer.large, window.nativeAcceptanceViewer.sheet]")
    assert large == [0, None], large
    expect(tone(page.locator("#results-sidebar"), "Scan.nii")["high"]).to_have_value("255")
    expect(mode).to_have_attribute("aria-pressed", "true")
    page.locator("#gl").focus()
    page.keyboard.press("Escape")
    assert len(sheet(page)["labels"]) == 6 and marked(sheet(page)) == ["S -5"]
    # F opens the slice under the pointer, also beside the image itself.
    x, y, w, h = sheet(page)["tiles"]["5"]["box"]
    page.mouse.move(x + w - 2, y + 4)
    page.keyboard.press("f")
    position(page, -4, 2, 9)
    page.get_by_role("button", name="Show all views").click()
    assert marked(sheet(page)) == ["S 9"]
    page.keyboard.press("1")
    expect(page.get_by_role("button", name="Multi", exact=True)).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Enlarge the axial slice").click()
    page.keyboard.press("Escape")
    expect(page.get_by_role("button", name="Multi", exact=True)).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("3")
    expect(mode).to_have_attribute("aria-pressed", "true")
    print("Visits: click, double-click, F, Escape, the wheel, the arrows and zoom.")


def layers(page, files):
    """Masks, outlines, the radiological view and saved pictures."""
    opened(page)
    page.locator("#sheet-count").fill("6")
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, "Mask.nii")
    filled = sheet(page)
    panel.get_by_role("button", name="Outline", exact=True).click()
    lined = sheet(page)
    # The mask reaches from -2 to 2, so the slices at -1 and 2 have it.
    changed = [number for number in filled["tiles"] if filled["tiles"][number]["color"] != lined["tiles"][number]["color"]]
    assert changed == ["2", "3"], (filled["tiles"], lined["tiles"])
    edges = [page.evaluate(LINE, page.evaluate(SPOT, ["gl", number, [4.5, 1, z]])) for number, z in enumerate((-8, -5, -1, 2, 6, 9))]
    assert edges == [False, False, True, True, False, False], edges
    snapshot(page, "slice-sheet-outline")
    # Another width draws the same lines again, and does not look for them again.
    page.evaluate("""() => {
      const own = Path2D.prototype.moveTo;
      window.traced = 0;
      Path2D.prototype.moveTo = function (...args) { window.traced += 1; own.apply(this, args); };
    }""")
    panel.get_by_role("slider", name="Mask.nii line width").fill("4")
    settled(page)
    assert page.evaluate("() => window.traced") == 0
    page.locator("#sheet-count").fill("18")
    settled(page)
    assert page.evaluate("() => window.traced") > 0
    page.locator("#sheet-count").fill("6")
    before = page.evaluate(SPOT, ["gl", 2, [6, 0, -1]])
    page.locator("#results-radiological").check()
    found = sheet(page)
    assert [text for text, _ in found["letters"]][:2] == ["R", "L"], found["letters"]
    x, _, w, _ = found["tiles"]["2"]["box"]
    after = page.evaluate(SPOT, ["gl", 2, [6, 0, -1]])
    assert abs(before[0] + after[0] - 2 * (x + w / 2)) < 1.5, (before, after)
    page.locator("#results-radiological").uncheck()

    # The picture has the same slices in the same places.
    found, box = sheet(page), page.locator("#gl").bounding_box()
    page.get_by_role("button", name="Save picture…").click()
    choice = options(page)
    choice["bar"].uncheck()
    choice["size"]("2×").click()
    middles = [[(tile["middle"][0] - box["x"]) / box["width"], (tile["middle"][1] - box["y"]) / box["height"]]
               for tile in found["tiles"].values()]
    _, read = save(page, middles)
    for color, tile in zip(read["colors"], found["tiles"].values()):
        assert abs(color[0] - tile["color"]) <= 2, (read["colors"], found["tiles"])
    assert len(sheet(page)["tiles"]) == 6
    print("Layers: masks, outlines, the radiological view and pictures.")


def beside(page, files):
    """Two scans show the same places, also where one of them has no slice."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")
    page.get_by_role("button", name="Sheet", exact=True).click()
    page.locator("#sheet-count").fill("6")
    first, second = sheet(page), sheet(page, "gl-compare")
    assert places(first) == places(second) == [-8, -5, -1, 2, 6, 9], (first, second)
    # The second scan starts at -4. The two slices before that are empty, and say so by their place alone.
    assert list(first["tiles"]) == ["0", "1", "2", "3", "4", "5"] and list(second["tiles"]) == ["2", "3", "4", "5"]
    corner = page.evaluate("() => ['gl', 'gl-compare'].map(id => document.getElementById(id).getBoundingClientRect().left)")
    for number, z in ((2, -1), (5, 9)):
        here, there = (page.evaluate(SPOT, [viewer, number, [3, 4, z]]) for viewer in ("gl", "gl-compare"))
        assert abs(here[0] - corner[0] - there[0] + corner[1]) <= 1 and abs(here[1] - there[1]) <= 1, (here, there)
    page.mouse.click(*page.evaluate(SPOT, ["gl-compare", 4, [3, 4, 6]]))
    position(page, 3, 4, 6)
    assert marked(sheet(page)) == marked(sheet(page, "gl-compare")) == ["S 6"]
    snapshot(page, "slice-sheet-side-by-side")
    # Opening a slice of the second scan opens it in both.
    page.mouse.dblclick(*page.evaluate(SPOT, ["gl-compare", 3, [3, 4, 2]]))
    position(page, 3, 4, 2)
    settled(page)
    assert page.evaluate("() => ['gl', 'gl-compare'].map(id => window.viewers[id].large)") == [0, 0]
    page.keyboard.press("Escape")
    assert len(sheet(page, "gl-compare")["labels"]) == 6
    # Unlinked, each scan has a crosshair of its own, and opening a slice moves that of its own scan.
    where = """() => ['gl', 'gl-compare'].map(id => {
      const {scene} = window.viewers[id];
      return Array.from(window.viewers[id].frac2mm(scene.crosshairPos, 0, true)).slice(0, 3).map(Math.round);
    })"""
    page.get_by_role("button", name="Linked", exact=True).click()
    page.mouse.move(*page.evaluate(SPOT, ["gl-compare", 5, [0, 0, 9]]))
    page.keyboard.press("f")
    settled(page)
    assert page.evaluate(where) == [[3, 4, 2], [3, 4, 9]], page.evaluate(where)
    page.keyboard.press("f")
    settled(page)
    page.mouse.dblclick(*page.evaluate(SPOT, ["gl", 1, [1, 2, -5]]))
    settled(page)
    assert page.evaluate(where) == [[1, 2, -5], [3, 4, 9]], page.evaluate(where)
    page.keyboard.press("f")
    page.get_by_role("button", name="Unlinked", exact=True).click()
    page.get_by_role("button", name="Multi", exact=True).click()
    settled(page)
    assert page.evaluate("() => window.viewers['gl-compare'].sheet") is None
    print("Side by side: the same places in both scans.")


def results_view(page, _):
    """The results workspace has the same sheet, for whichever image is on display."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    page.get_by_role("button", name="Sheet", exact=True).click()
    count, first, image = page.locator("#sheet-count"), page.locator("#sheet-first"), page.locator("#results-image")
    count.fill("8")
    # A scan of one value has nothing that stands out, so all of its slices are in the range.
    expect(first).to_have_value("-20")
    assert len(places(sheet(page))) == 8
    page.get_by_role("button", name="Sagittal", exact=True).click()
    expect(first).to_have_value("-20")
    # Another grid has places of its own.
    image.select_option(label="PD")
    expect(first).to_have_value("12")
    assert places(sheet(page))[0] == 12 and len(places(sheet(page))) == 8
    # Without an image, the controls have nothing to do.
    page.locator("#results-overlay").select_option(index=0)
    image.select_option(label="None")
    expect(page.locator("#world-go")).to_be_disabled()
    count.fill("5")
    enter(first, 3)
    page.get_by_role("button", name="Axial", exact=True).click()
    # Labels on their own: a small one with a low number counts as much as the others.
    page.locator("#results-overlay").select_option(index=1)
    expect(first).to_have_value("-17")
    expect(page.locator("#sheet-last")).to_have_value("4")
    image.select_option(label="T1")
    expect(page.locator("#world-go")).to_be_enabled()
    # The same grid keeps its range.
    expect(first).to_have_value("-17")
    assert len(places(sheet(page))) == 5
    print("Results workspace: the same sheet.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-sheet-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {slices: {"image": ["scan"]}, visits: {"image": ["scan"]},
                 layers: {"image": ["scan"], "segmentation": ["mask"]}, beside: {"image": ["scan"], "compare": ["second"]}}
        index, _ = results_index(work / "results")
        labels = np.zeros((40, 40, 40), np.int16)
        labels[15:25, 15:25, 15:25] = 2035
        labels[20, 20, 3:15] = 7
        volume(index.parent, "roi.nii", labels, (-8, -8, -8))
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
