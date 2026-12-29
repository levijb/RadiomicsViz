"""One large view: a pane's button or F makes it fill the viewer, and brings all of them back."""

import json
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, resize, server, viewer_process
from compare_view import WATCH
from manual_workspace import SHAPE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from shortcuts import crosshair, point, press
from workspace_requests import results_index

PANES = ("Coronal", "Sagittal", "Axial", "Render")
NAMES = {"Coronal": "Enlarge the coronal slice", "Sagittal": "Enlarge the sagittal slice",
         "Axial": "Enlarge the axial slice", "Render": "Enlarge the 3D view"}
# The panes on display, each with its box in page coordinates and how many screen pixels one mm takes.
TILES = """id => {
  const viewer = window.viewers?.[id] || window.nativeAcceptanceViewer, canvas = viewer.canvas;
  const bounds = canvas.getBoundingClientRect(), scale = bounds.width / canvas.width;
  const names = ["Coronal", "Sagittal", "Axial", "Render"];
  return Object.fromEntries(viewer.screenSlices.map(tile => {
    const [x, y, w, h] = tile.leftTopWidthHeight;
    const name = names.find(name => viewer["sliceType" + name] === tile.axCorSag);
    return [name, {box: [bounds.left + Math.min(x, x + w) * scale, bounds.top + y * scale, Math.abs(w) * scale, h * scale],
      perMM: name === "Render" ? 0 : Math.abs(w / tile.fovMM[0]) * scale}];
  }));
}"""


def make_files(root):
    scan = np.broadcast_to((40 + 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 8:17] = 1
    return {"scan": volume(root, "Scan.nii", scan), "second": volume(root, "Second.nii", scan + 20, (-5, 0, 0)),
            "mask": volume(root, "Mask.nii", mask)}


def shown(page):
    ready(page, "Scan.nii")
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")


def tiles(page, viewer="gl"):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    return page.evaluate(TILES, viewer)


def button(page, name, host="#view-main"):
    return page.locator(host).get_by_role("button", name=name, exact=True)


def buttons(page, files):
    """Every pane has a button in its corner. The pane alone is larger, works as before, and has the way back."""
    expect(page.locator(".pane-button:visible")).to_have_count(0)
    pick(page, "Open background image…")
    shown(page)
    pick(page, "Add mask / segmentation…")
    displayed(page, "Mask.nii").get_by_role("button", name="Outline", exact=True).click()
    quad = tiles(page)
    assert sorted(quad) == sorted(PANES)
    for pane, name in NAMES.items():
        x, y, w, h = quad[pane]["box"]
        box = button(page, name).bounding_box()
        # In the pane's own quarter of the image, right of the slice's middle and above it.
        assert box["x"] > x + w / 2 and box["y"] < y + h / 2, (pane, quad[pane], box)
    snapshot(page, "large-view-all")
    back = button(page, "Show all views")
    for pane in ("Axial", "Coronal", "Sagittal"):
        button(page, NAMES[pane]).click()
        alone = tiles(page)
        assert list(alone) == [pane] and alone[pane]["perMM"] > 1.6 * quad[pane]["perMM"], (pane, quad, alone)
        area = page.locator("#gl").bounding_box()
        x, y, w, h = alone[pane]["box"]
        assert x >= area["x"] and y >= area["y"] and x + w <= area["x"] + area["width"] + 1
        assert max(w / area["width"], h / area["height"]) > 0.95, (alone, area)
        expect(page.locator(".pane-button:visible")).to_have_count(1)
        # The button that was pressed keeps the keyboard, and is the way back.
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Show all views"
        expect(page.locator("#results-multi")).to_have_attribute("aria-pressed", "true")
        if pane == "Axial":
            snapshot(page, "large-view-axial")
        back.click()
        assert tiles(page) == quad
        expect(button(page, NAMES[pane])).to_be_focused()

    # A click, the wheel and Ctrl with the wheel act on the slice as they do among the others.
    button(page, NAMES["Axial"]).click()
    page.mouse.click(*point(page, "Axial"))
    assert crosshair(page) == [12, 12, 12]
    x, y = point(page, "Axial")
    scale = tiles(page)["Axial"]["perMM"]
    page.mouse.click(x + 4 * scale, y - 3 * scale)
    assert crosshair(page) == [16, 15, 12]
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  4, 3, 0")
    page.mouse.wheel(0, 100)
    page.wait_for_function("() => Math.round(window.nativeAcceptanceViewer.scene.crosshairPos[2] * 25 - 0.5) !== 12")
    page.locator("#world-go").click()
    # Also with the pointer on the button, which lies over the image.
    back.hover(position={"x": 3, "y": 12})
    page.mouse.wheel(0, 100)
    page.wait_for_function("() => Math.round(window.nativeAcceptanceViewer.scene.crosshairPos[2] * 25 - 0.5) !== 12")
    page.keyboard.down("Control")
    page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    assert tiles(page)["Axial"]["perMM"] > 1.3 * scale
    page.locator("#results-zoom-reset").click()
    assert abs(tiles(page)["Axial"]["perMM"] - scale) < 1e-6
    page.locator("#world-go").click()

    # A drag that ends on the button is still the image's: it sets the contrast from the box, and nothing more.
    low = page.locator("#manual-scan").get_by_label("Low", exact=False).first
    before = low.input_value()
    corner = back.bounding_box()
    page.mouse.move(corner["x"] - 60, corner["y"] + 80)
    page.mouse.down(button="right")
    page.mouse.move(corner["x"] - 20, corner["y"] + 40)
    page.mouse.move(corner["x"] + 3, corner["y"] + 12)
    page.evaluate("() => addEventListener('contextmenu', event => { window.menuKept = event.defaultPrevented; })")
    page.mouse.up(button="right")
    assert page.evaluate("window.menuKept") in (True, None)
    back.dispatch_event("contextmenu")
    assert page.evaluate("window.menuKept") is True
    expect(low).not_to_have_value(before)
    assert list(tiles(page)) == ["Axial"]
    assert page.evaluate("() => window.nativeAcceptanceViewer.uiData.isDragging") is False
    at = crosshair(page)
    page.mouse.move(corner["x"] - 60, corner["y"] + 80)
    assert crosshair(page) == at

    # A double-click counts once, although the first click moves the panes under the pointer.
    ranges = "() => [window.nativeAcceptanceViewer.volumes[0].cal_min, window.nativeAcceptanceViewer.volumes[0].cal_max]"
    window = page.evaluate(ranges)
    box = back.bounding_box()
    page.mouse.dblclick(box["x"] + 12, box["y"] + 12)
    assert tiles(page) == quad and crosshair(page) == at
    box = button(page, NAMES["Axial"]).bounding_box()
    page.mouse.dblclick(box["x"] + 12, box["y"] + 12)
    assert list(tiles(page)) == ["Axial"] and crosshair(page) == at and page.evaluate(ranges) == window
    # The next click is a new one.
    page.mouse.click(*point(page, "Axial"))
    page.wait_for_timeout(600)

    # The slice still fills the viewer after the window, the sidebar or the layers change.
    resize(page, 900, 700)
    assert list(tiles(page)) == ["Axial"]
    page.locator("#results-sidebar-toggle").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer.canvas.width === window.nativeAcceptanceViewer.canvas.offsetWidth")
    wide = tiles(page)
    area = page.locator("#gl").bounding_box()
    assert list(wide) == ["Axial"] and wide["Axial"]["box"][3] > 0.95 * area["height"], (wide, area)
    page.locator("#results-sidebar-toggle").click()
    resize(page, 1200, 900)
    # Multi brings all of them back too.
    page.get_by_role("button", name="Multi", exact=True).click()
    assert tiles(page) == quad

    # In a narrow window the sidebar lies over the image, and over the buttons.
    resize(page, 540, 760)
    covered = page.evaluate("""() => {
      const sidebar = document.getElementById("results-sidebar").getBoundingClientRect();
      return Array.from(document.querySelectorAll(".pane-button:not([hidden])"), button => {
        const box = button.getBoundingClientRect(), x = box.left + 12, y = box.top + 12;
        return x < sidebar.right && Boolean(document.elementFromPoint(x, y)?.closest(".pane-button"));
      });
    }""")
    assert covered and not any(covered), covered
    resize(page, 1200, 900)
    assert tiles(page) == quad

    # The 3D view on its own is the 3D mode.
    button(page, NAMES["Render"]).click()
    solid = page.get_by_role("button", name="3D", exact=True)
    expect(solid).to_have_attribute("aria-pressed", "true")
    assert list(tiles(page)) == ["Render"]
    back.click()
    expect(solid).to_have_attribute("aria-pressed", "false")
    assert tiles(page) == quad
    solid.click()
    expect(back).to_be_visible()
    page.get_by_role("button", name="Multi", exact=True).click()
    pick(page, "Clear workspace")
    expect(page.locator("#canvas-status")).to_have_text("Drop a file here, or click File to begin.")
    expect(page.locator(".pane-button:visible")).to_have_count(0)
    print("Buttons: each pane fills the viewer on its own and comes back, and clicks, wheel and zoom stay right.")


def keys(page, files):
    """F enlarges the pane under the pointer or brings all of them back. Escape only brings them back."""
    pick(page, "Open background image…")
    shown(page)
    page.mouse.click(*point(page, "Axial"))
    for pane in ("Coronal", "Axial", "Sagittal"):
        point(page, pane)
        page.keyboard.press("f")
        assert list(tiles(page)) == [pane]
        page.keyboard.press("Shift+F")
        assert len(tiles(page)) == 4
        point(page, pane)
        page.keyboard.press("f")
        page.keyboard.press("Escape")
        assert len(tiles(page)) == 4
        page.keyboard.press("Escape")
        assert len(tiles(page)) == 4
    # Beside a slice that is narrower than its pane, the pane is still under the pointer.
    area = page.locator("#gl").bounding_box()
    page.mouse.move(area["x"] + 10, area["y"] + area["height"] / 2 + 12)
    page.keyboard.press("f")
    assert list(tiles(page)) == ["Axial"]
    page.keyboard.press("f")
    x, y, w, h = tiles(page)["Render"]["box"]
    page.mouse.move(x + w / 2, y + h / 2)
    page.keyboard.press("f")
    expect(page.locator("#results-3d")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(page.locator("#results-multi")).to_have_attribute("aria-pressed", "true")
    # With the pointer elsewhere the keys act on the pane that they used last, and on the one on display.
    title = page.locator("#results-view-title").bounding_box()
    point(page, "Coronal")
    press(page, "ArrowUp", [12, 13, 12])
    page.keyboard.press("f")
    assert list(tiles(page)) == ["Coronal"]
    page.mouse.move(title["x"] + 5, title["y"] + 5)
    press(page, "ArrowDown", [12, 12, 12])
    page.keyboard.press("Escape")
    button(page, NAMES["Sagittal"]).focus()
    page.keyboard.press("Enter")
    assert list(tiles(page)) == ["Sagittal"]
    press(page, "ArrowUp", [13, 12, 12])
    # Escape closes an open popup and leaves the view.
    page.keyboard.press("?")
    expect(page.locator("#shortcut-list")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#shortcut-list")).to_be_hidden()
    assert list(tiles(page)) == ["Sagittal"]
    # The File menu too, wherever the keyboard is in it.
    page.locator("#viewer-file summary").click()
    page.keyboard.press("Tab")
    page.keyboard.press("Escape")
    expect(page.locator("#viewer-file")).not_to_have_attribute("open", "")
    assert list(tiles(page)) == ["Sagittal"]
    field = page.locator("#world-r")
    field.press("f")
    field.press("Escape")
    assert list(tiles(page)) == ["Sagittal"]
    # A button that is put away while it has the keyboard hands it to the image.
    button(page, "Show all views").focus()
    page.keyboard.press("2")
    assert page.evaluate("document.activeElement.id") == "gl"
    page.keyboard.press("1")
    assert len(tiles(page)) == 4
    print("Keys: F for the pane under the pointer, F or Escape for all of them, and Escape closes a popup first.")


def beside(page, files):
    """Side by side, the same pane fills both viewers at the same scale, whichever one was asked."""
    pick(page, "Open background image…")
    ready(page, "Scan.nii")
    page.evaluate(WATCH)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.viewers.gl?.volumes.length > 0")
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    page.wait_for_function("() => window.viewers['gl-compare']?.volumes.length === 1")
    before = tiles(page), tiles(page, "gl-compare")
    for host, pane in (("#view-main", "Coronal"), ("#view-compare", "Axial"), ("#view-compare", "Sagittal")):
        button(page, NAMES[pane], host).click()
        first, second = tiles(page), tiles(page, "gl-compare")
        assert list(first) == list(second) == [pane]
        assert abs(first[pane]["perMM"] - second[pane]["perMM"]) < 1e-3, (first, second)
        # The axial slice has the whole width already.
        assert first[pane]["perMM"] > before[0][pane]["perMM"] * (0.9 if pane == "Axial" else 1.5)
        # The names of the scans and the switch between them stay clear.
        top = first[pane]["box"][1] - page.locator("#gl").bounding_box()["y"]
        assert top >= 29, top
        # So does the letter at the slice's left edge, from the button that folds the sidebar.
        fold = page.locator("#results-sidebar-toggle").bounding_box()
        assert first[pane]["box"][0] >= fold["x"] + fold["width"], (first, fold)
        if pane == "Axial":
            snapshot(page, "large-view-side-by-side")
        button(page, "Show all views", "#view-main" if host == "#view-compare" else "#view-compare").click()
        assert (tiles(page), tiles(page, "gl-compare")) == before
    point(page, "Axial", "gl-compare")
    page.keyboard.press("f")
    assert list(tiles(page)) == list(tiles(page, "gl-compare")) == ["Axial"]
    # Closed and opened again, the second viewer shows what the first one shows.
    page.locator("#manual-compare").select_option("")
    expect(page.locator("#view-compare")).to_be_hidden()
    assert list(tiles(page)) == ["Axial"]
    page.locator("#manual-compare").select_option(label="Second.nii")
    expect(page.locator("#view-compare")).to_be_visible()
    page.wait_for_function("() => window.viewers['gl-compare'].screenSlices.length === 1")
    assert list(tiles(page, "gl-compare")) == ["Axial"]
    print("Side by side: one pane fills both viewers at one scale, from either one.")


def picture(page, files):
    """A saved picture has the one slice, larger, and no buttons are touched while it is drawn."""
    pick(page, "Open background image…")
    shown(page)
    button(page, NAMES["Axial"]).click()
    # Remember every change of a button from here on.
    page.evaluate("""() => {
      window.touched = 0;
      const watch = new MutationObserver(changes => { window.touched += changes.length; });
      for (const node of document.querySelectorAll(".pane-button")) watch.observe(node, {attributes: true, subtree: true});
    }""")
    page.get_by_role("button", name="Save picture…", exact=True).click()
    expect(page.locator("#save-picture-options")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("button", name="Save PNG", exact=True).click()
    assert Path(download.value.path()).read_bytes()[:4] == b"\x89PNG"
    assert list(tiles(page)) == ["Axial"] and page.evaluate("window.touched") == 0
    print("Save picture: the slice alone.")


def results_view(page, _):
    """The results workspace has the same buttons and keys."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    button(page, NAMES["Coronal"]).click()
    assert list(tiles(page)) == ["Coronal"]
    page.keyboard.press("Escape")
    assert len(tiles(page)) == 4
    print("Results workspace: the same buttons and keys.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-large-view-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            buttons: {"image": ["scan"], "segmentation": ["mask"]},
            keys: {"image": ["scan"]},
            beside: {"image": ["scan"], "compare": ["second"]},
            picture: {"image": ["scan"]},
        }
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
