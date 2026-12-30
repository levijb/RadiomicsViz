"""Save picture: the views drawn again at the size asked for, with the marks chosen, as a PNG download."""

import base64
import json
import struct
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, resize, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from workspace_requests import results_index

RED, LETTER = [191, 0, 0], [224, 230, 242]
# What a picture holds: its size, how many pixels have the crosshair's or the letters' color, and the colors at
# some points given as shares of its width and height.
READ = """async ([png, points]) => {
  const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
  const canvas = new OffscreenCanvas(image.width, image.height), context = canvas.getContext("2d");
  context.drawImage(image, 0, 0);
  const {data} = context.getImageData(0, 0, image.width, image.height);
  const count = ([r, g, b]) => {
    let found = 0;
    for (let at = 0; at < data.length; at += 4) if (data[at] === r && data[at + 1] === g && data[at + 2] === b) found++;
    return found;
  };
  return {size: [image.width, image.height], red: count([191, 0, 0]), letters: count([224, 230, 242]),
    coral: count([245, 112, 96]),
    colors: points.map(([x, y]) => Array.from(context.getImageData(Math.floor(x * image.width),
      Math.floor(y * image.height), 1, 1).data.slice(0, 3)))};
}"""


def make_files(root):
    scan = volume(root, "Scan.nii", np.broadcast_to((40 + 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16))
    second = volume(root, "Second.nii", np.broadcast_to((280 - 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16))
    values = np.broadcast_to(((np.arange(25) - 12) * 5)[:, None, None], SHAPE).astype(np.float32)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 8:17] = 1
    return {"scan": scan, "second": second, "map": volume(root, "Signed map.nii", values),
            "mask": volume(root, "Mask.nii", mask)}


def shown(page):
    ready(page, "Scan.nii")
    page.locator("#results-crosshairs").check()
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")


def settled(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def save(page, points=()):
    """Press Save PNG and read the picture that the browser downloads."""
    with page.expect_download() as download:
        page.get_by_role("button", name="Save PNG", exact=True).click()
    content = Path(download.value.path()).read_bytes()
    assert content[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", content[16:24])
    read = page.evaluate(READ, [base64.b64encode(content).decode("ascii"), [list(point) for point in points]])
    return download.value.suggested_filename, read


def box(page, selector="#gl"):
    return page.locator(selector).evaluate("element => [element.clientWidth, element.clientHeight]")


def options(page):
    popup = page.locator("#save-picture-options")
    return {"popup": popup, "letters": popup.get_by_role("checkbox", name="Direction letters"),
            "crosshairs": popup.get_by_role("checkbox", name="Crosshairs"),
            "bar": popup.get_by_role("checkbox", name="Color bar"), "note": popup.locator("#save-picture-note"),
            "size": lambda text: popup.get_by_role("button", name=text, exact=True)}


def pictures(page, files):
    """The picture has the page's panes at one, two or four times their size, with the marks that are ticked."""
    button = page.get_by_role("button", name="Save picture…", exact=True)
    expect(button).to_be_disabled()
    pick(page, "Open background image…")
    shown(page)
    expect(button).to_be_enabled()
    pick(page, "Add file…")
    displayed(page, "Signed map.nii")
    pick(page, "Add mask / segmentation…")
    mask = displayed(page, "Mask.nii")
    mask.get_by_role("slider", name="Mask.nii opacity", exact=True).fill("1")
    mask.get_by_role("button", name="Outline", exact=True).click()
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 3")
    settled(page)
    width, height = box(page)
    before = page.locator(".results-canvas").screenshot()
    backing = page.evaluate("() => [window.nativeAcceptanceViewer.canvas.width, window.nativeAcceptanceViewer.canvas.height]")
    # Voxel centers of the axial pane on the page, as shares of the canvas, with their colors there.
    spots = page.evaluate("""() => {
      const viewer = window.nativeAcceptanceViewer, canvas = viewer.canvas;
      return [[3, 12], [12, 20], [20, 5]].map(([column, row]) => {
        const {pos} = viewer.frac2canvasPosWithTile([(column + 0.5) / 25, (row + 0.5) / 25, 0.5], viewer.sliceTypeAxial);
        return [pos[0] / canvas.width, pos[1] / canvas.height];
      });
    }""")
    page.locator("#results-crosshairs").uncheck()
    settled(page)
    on_page = page.evaluate(READ, [base64.b64encode(page.locator("#gl").screenshot()).decode("ascii"), spots])["colors"]
    page.locator("#results-crosshairs").check()

    button.click()
    choice = options(page)
    expect(choice["popup"]).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    # It starts as the page is: crosshairs and color bar on, and twice the size.
    for name in ("letters", "crosshairs", "bar"):
        expect(choice[name]).to_be_checked()
    expect(choice["size"]("2×")).to_have_attribute("aria-pressed", "true")
    expect(choice["note"]).to_have_text(f"{2 * width + 184} × {2 * height} pixels")
    preview = page.locator("#save-picture-preview").evaluate("canvas => [canvas.width, canvas.height]")
    snapshot(page, "save-picture")
    assert preview[0] <= 520 and abs(preview[0] / preview[1] - (width + 92) / height) < 0.02, preview

    name, full = save(page)
    assert name == "radiomicviz-Scan.png" and full["size"] == [2 * width + 184, 2 * height], (name, full["size"])
    assert full["red"] > 2000 and full["letters"] > 100, full
    expect(choice["popup"]).to_be_hidden()
    expect(button).to_be_focused()
    # The page itself is as it was.
    settled(page)
    assert page.evaluate("() => [window.nativeAcceptanceViewer.canvas.width, window.nativeAcceptanceViewer.canvas.height]") == backing
    assert page.locator(".results-canvas").screenshot() == before

    # Without the marks and the bar, at the page's own size: only the panes, with the colors of the page.
    button.click()
    for name in ("letters", "crosshairs", "bar"):
        choice[name].uncheck()
    choice["size"]("1×").click()
    expect(choice["note"]).to_have_text(f"{width} × {height} pixels")
    name, bare = save(page, spots)
    assert bare["size"] == [width, height] and bare["red"] == 0 and bare["letters"] == 0, bare
    assert bare["colors"] == on_page, (bare["colors"], on_page)
    # The outline of the mask is part of the image, not a mark.
    assert bare["coral"] > 100, bare

    # Four times the size, with the bar again: the same colors at the same places.
    # The crosshairs and the bar start as the page has them each time. The letters stay as they were left.
    button.click()
    expect(choice["crosshairs"]).to_be_checked()
    expect(choice["bar"]).to_be_checked()
    expect(choice["letters"]).not_to_be_checked()
    choice["crosshairs"].uncheck()
    choice["letters"].check()
    choice["size"]("4×").click()
    expect(choice["note"]).to_have_text(f"{4 * width + 368} × {4 * height} pixels")
    scaled = [[x * 4 * width / (4 * width + 368), y] for x, y in spots]
    strip = [[(4 * width + 368 - 4 * 66) / (4 * width + 368), share] for share in (0.3, 0.6, 0.9)]
    name, large = save(page, [*scaled, *strip])
    assert large["size"] == [4 * width + 368, 4 * height] and large["red"] == 0 and large["letters"] > 400, large
    assert large["colors"][:3] == on_page, (large["colors"], on_page)
    ramp = large["colors"][3:]
    assert len({tuple(color) for color in ramp}) == 3 and all(max(color) > 60 for color in ramp), ramp
    page.keyboard.press("Escape")
    print("Pictures of", [width, height], "at 1, 2 and 4 times: marks and color bar as ticked, the page's colors, "
          "and the page unchanged.")


def side_by_side(page, files):
    """Two viewers make one picture, each under its scan's name."""
    pick(page, "Open background image…")
    shown(page)
    page.get_by_role("button", name="Browse for a scan to show side by side").click()
    expect(page.locator("#compare-name")).to_have_text("Second.nii")
    page.wait_for_function("() => document.getElementById('gl-compare').width > 0")
    settled(page)
    (left, height), (right, _) = box(page), box(page, "#gl-compare")
    page.get_by_role("button", name="Save picture…", exact=True).click()
    choice = options(page)
    choice["bar"].uncheck()
    choice["size"]("1×").click()
    expect(choice["note"]).to_have_text(f"{left + right + 2} × {height} pixels")
    # The left half shows a scan that brightens to the right, the right half one that darkens. Each has
    # its name on a dark label in its upper left corner.
    row, total = 0.3, left + right + 2
    labels = [(11 / total, 16 / height), ((left + 2 + 11) / total, 16 / height)]
    name, both = save(page, [(0.1, row), (0.4, row), (0.6, row), (0.9, row), *labels])
    assert name == "radiomicviz-Scan_and_Second.png" and both["size"] == [left + right + 2, height], (name, both)
    first, second = both["colors"][:2], both["colors"][2:4]
    assert first[0][0] < first[1][0] and second[0][0] > second[1][0], both["colors"]
    assert all(color == [19, 27, 48] for color in both["colors"][4:]), both["colors"][4:]
    print("Side by side: one picture of both viewers,", both["size"], "named after both scans.")


def limits(page, files):
    """The popup follows the page while it is open, offers the sizes that can be made, and says when one failed."""
    pick(page, "Open background image…")
    shown(page)
    settled(page)
    button = page.get_by_role("button", name="Save picture…", exact=True)
    choice, problem = options(page), page.locator("#save-picture-problem")
    downloads = []
    page.on("download", lambda download: downloads.append(download))
    look = lambda: page.locator("#save-picture-preview").evaluate("canvas => canvas.toDataURL()")
    pressed = lambda: [choice["size"](text).get_attribute("aria-pressed") for text in ("1×", "2×", "4×")]
    width, height = box(page)

    # An open popup draws nothing while the page is at rest.
    page.evaluate("""() => {
      window.copies = 0;
      const original = CanvasRenderingContext2D.prototype.drawImage;
      CanvasRenderingContext2D.prototype.drawImage = function (...args) {
        window.copies++;
        return original.apply(this, args);
      };
    }""")
    button.click()
    choice["size"]("4×").click()
    expect(choice["note"]).to_have_text(f"{4 * width + 368} × {4 * height} pixels")
    settled(page)
    drawn = page.evaluate("() => window.copies")
    page.evaluate("() => new Promise(done => setTimeout(done, 400))")
    assert page.evaluate("() => window.copies") == drawn > 0, drawn

    # Another slice, reached with the wheel while the popup is open, is the one that the preview shows.
    before = look()
    x, y = page.evaluate("""() => {
      const viewer = window.nativeAcceptanceViewer;
      return viewer.frac2canvasPosWithTile([0.3, 0.5, 0.5], viewer.sliceTypeAxial).pos.map(value => value / devicePixelRatio);
    }""")
    area = page.locator("#gl").bounding_box()
    page.mouse.move(area["x"] + x, area["y"] + y)
    page.mouse.wheel(0, 300)
    page.wait_for_function("before => document.getElementById('save-picture-preview').toDataURL() !== before", arg=before)
    expect(choice["popup"]).to_be_visible()

    # A window too wide for four times its size: the largest size that can be made is in use, and the one
    # that was asked for comes back with a window that has room for it.
    resize(page, 2700, 600)
    wide, low = box(page)
    assert 4 * wide > 8192 >= 2 * wide, wide
    expect(choice["note"]).to_have_text(f"{2 * wide + 184} × {2 * low} pixels")
    expect(choice["size"]("4×")).to_be_disabled()
    assert pressed() == ["false", "true", "false"], pressed()
    name, picture = save(page)
    assert picture["size"] == [2 * wide + 184, 2 * low], picture["size"]
    button.click()
    assert pressed() == ["false", "true", "false"], pressed()
    resize(page, 1200, 900)
    expect(choice["note"]).to_have_text(f"{4 * width + 368} × {4 * height} pixels")
    expect(choice["size"]("4×")).to_be_enabled()
    assert pressed() == ["false", "false", "true"], pressed()

    # A drawing that the browser makes smaller than asked is not saved as if it were whole.
    del downloads[:]
    page.evaluate("""() => Object.defineProperty(window.nativeAcceptanceViewer.gl, "drawingBufferWidth",
      {configurable: true, get() { return Math.min(this.canvas.width, 3000); }})""")
    assert 4 * width > 3000 >= 2 * width, width
    choice["size"]("4×").focus()
    page.get_by_role("button", name="Save PNG", exact=True).click()
    expect(problem).to_have_text("The browser could not make a picture this large. 2× is selected now.")
    expect(choice["popup"]).to_be_visible()
    expect(choice["size"]("4×")).to_be_disabled()
    assert pressed() == ["false", "true", "false"], pressed()
    expect(choice["note"]).to_have_text(f"{2 * width + 184} × {2 * height} pixels")
    name, picture = save(page)
    assert picture["size"] == [2 * width + 184, 2 * height] and len(downloads) == 1, (picture["size"], downloads)
    page.evaluate("() => delete window.nativeAcceptanceViewer.gl.drawingBufferWidth")

    # Neither is a picture that the browser cannot pack. The popup says so each time it is opened again.
    button.click()
    expect(problem).to_be_hidden()
    expect(choice["size"]("4×")).to_be_enabled()
    page.evaluate("""() => {
      const prototype = HTMLCanvasElement.prototype;
      prototype.packed = prototype.toBlob;
      prototype.toBlob = function (done) { setTimeout(() => done(null), 50); };
    }""")
    choice["size"]("1×").click()
    page.get_by_role("button", name="Save PNG", exact=True).click()
    expect(problem).to_have_text("The browser could not make this picture.")
    expect(choice["popup"]).to_be_visible()
    choice["letters"].uncheck()
    expect(problem).to_be_hidden()

    # A second press while the browser is still packing the picture saves nothing more.
    page.evaluate("""() => {
      const prototype = HTMLCanvasElement.prototype;
      prototype.toBlob = function (...args) { setTimeout(() => prototype.packed.apply(this, args), 400); };
    }""")
    with page.expect_download():
        page.get_by_role("button", name="Save PNG", exact=True).dblclick()
    expect(choice["popup"]).to_be_hidden()
    page.evaluate("() => new Promise(done => setTimeout(done, 800))")
    assert len(downloads) == 2, downloads
    page.evaluate("() => { HTMLCanvasElement.prototype.toBlob = HTMLCanvasElement.prototype.packed; }")
    print("An open popup follows the wheel and the window, uses the largest size that fits, and reports a picture "
          "that the browser could not make.")


def results_picture(page, _):
    """The results workspace saves pictures too."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 2")
    button = page.get_by_role("button", name="Save picture…", exact=True)
    expect(button).to_be_enabled()
    width, height = box(page)
    button.click()
    # This scan has one value, so there is no color bar to add.
    expect(options(page)["bar"]).to_be_disabled()
    name, picture = save(page)
    assert name == "radiomicviz-t1.png" and picture["size"] == [2 * width, 2 * height], (name, picture["size"])
    print("Results workspace: a picture named after the background.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-picture-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            pictures: {"image": ["scan"], "map": ["map"], "segmentation": ["mask"]},
            side_by_side: {"image": ["scan"], "compare": ["second"]},
            limits: {"image": ["scan"]},
        }
        index, _ = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_picture):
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
