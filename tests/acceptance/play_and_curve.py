"""The frames of a 4D image play, and a curve shows one voxel's stored values in all of them."""

import json
import sys
import tempfile
import traceback
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, server, viewer_process
from display_controls import enter, tone
from frames_4d import write_index
from manual_workspace import displayed, pick, ready, snapshot
from open_viewer import PICKER_DRIVER, layer_panel
from results_integrity import hold_response, released, wait_held

SHAPE, FRAMES = (20, 18, 12), 8
# Turned axes, with a voxel size of its own for each. A curve of the wrong voxel would show.
AFFINE = np.array([[0, 2.0, 0, -18], [-1.5, 0, 0, 14], [0, 0, 3, -16], [0, 0, 0, 1]])
CURVE, PLAY, SLIDER, SHOWN = "#frame-curves", "#frame-play", "#frame-index", "#frame-position"


def write(path, data, *, timing=False, slope=None, inter=0.0, affine=AFFINE):
    image = nib.Nifti1Image(data, affine)
    image.header.set_xyzt_units("mm", "sec" if timing else "unknown")
    if timing:
        image.header["pixdim"][4] = 2.5
        image.header["toffset"] = 1.25
    if slope is not None:
        # Written by hand, because nibabel would choose a scaling of its own.
        image.header["scl_slope"], image.header["scl_inter"] = slope, inter
        image.header.set_data_offset(352)
        path.write_bytes(image.header.binaryblock + bytes(4) + data.tobytes(order="F"))
    else:
        image.to_filename(path)
    return path


def make_files(root):
    root.mkdir()
    noise = np.random.default_rng(5)
    rise = np.linspace(0, 1, FRAMES)
    dynamic = (noise.integers(100, 300, SHAPE)[..., None] + noise.integers(200, 900, SHAPE)[..., None] * rise
               + noise.integers(0, 50, (*SHAPE, FRAMES))).astype(np.int16)
    scaled = noise.random((*SHAPE, FRAMES)).astype(np.float32)
    scaled[..., 3] = np.nan
    # Two frames and a bit, of a declared 2 ** 40.
    header = nib.Nifti2Header()
    header.set_data_dtype(np.int16)
    header.set_data_shape((*SHAPE, 2**40))
    header.set_zooms((1.5, 2, 3, 1))
    header.set_sform(AFFINE, 1)
    header.set_xyzt_units("mm")
    header.set_data_offset(544)
    endless = root / "Endless.nii"
    endless.write_bytes(header.binaryblock + bytes(4) + dynamic[..., :2].tobytes(order="F") + bytes(10))
    small = AFFINE.copy()
    small[:3, 3] += AFFINE[:3, :3] @ (5, 5, 3)
    return {
        "dynamic": write(root / "Dynamic.nii.gz", dynamic, timing=True),
        "scaled": write(root / "Scaled.nii", dynamic, slope=0.25, inter=-10.0),
        "unscaled": write(root / "Unscaled.nii", dynamic, slope=0, inter=50),
        "map": write(root / "Map.nii", scaled[5:15, 5:13, 3:9], affine=small),
        "still": write(root / "Still.nii", dynamic[..., 0]),
        "single": write(root / "Single.nii", dynamic[..., :1]),
        "damaged": root / "Damaged.nii",
        "endless": endless,
    }


def value_under(page):
    return page.locator("#background-voxel-value").inner_text().rsplit(": ", 1)[1]


def settled(page):
    expect(page.locator(".frame-curve.is-waiting")).to_have_count(0)


def rested(page):
    """The frame that was asked for last is on display. After Pause, that one can still be loading."""
    page.wait_for_function("() => window.framesShown.at(-1)?.[1] > window.frameAsked")


def watch_frames(page):
    """Note each frame that is put on display, with the time, and each loading message while they play."""
    page.evaluate("""() => {
      const shown = document.getElementById("frame-position"), status = document.getElementById("canvas-status");
      window.framesShown = [];
      window.frameAsked = 0;
      document.getElementById("frame-index").addEventListener("input", () => { window.frameAsked = performance.now(); });
      window.loadingShown = 0;
      const playing = () => document.getElementById("frame-play").getAttribute("aria-label") === "Pause";
      new MutationObserver(() => {
        if (shown.textContent.includes(" / ")) window.framesShown.push([shown.textContent, performance.now()]);
        else if (playing()) window.loadingShown++;
      }).observe(shown, {childList: true});
      new MutationObserver(() => { if (!status.hidden && playing()) window.loadingShown++; })
        .observe(status, {attributes: true});
    }""")


def play(page, files):
    """Frames follow each other from the one on display, over the end, until somebody wants to look at one."""
    pick(page, "Open background image…")
    ready(page, "Dynamic.nii.gz")
    button, slider, shown = page.locator(PLAY), page.locator(SLIDER), page.locator(SHOWN)
    expect(shown).to_have_text("1 / 8 · 1.25 sec")
    expect(button).to_have_accessible_name("Play")
    height = page.locator("header").first.bounding_box()["height"]
    high = tone(page.locator("#manual-scan"), "Dynamic.nii.gz")["high"]
    enter(high, 900)
    page.locator("#frame-speed").select_option("10")
    slider.fill("5")
    expect(shown).to_have_text("6 / 8 · 13.75 sec")
    watch_frames(page)
    button.click()
    expect(button).to_have_accessible_name("Pause")
    page.wait_for_function("() => window.framesShown.length >= 12")
    button.click()
    expect(button).to_have_accessible_name("Play")
    rested(page)
    frames = page.evaluate("window.framesShown")
    numbers = [int(text.split(" / ")[0]) for text, _ in frames]
    assert numbers == [(6 + i) % 8 + 1 for i in range(len(numbers))], numbers
    # Not faster than asked for. How fast they really are is up to the computer.
    assert (frames[10][1] - frames[0][1]) / 10 > 90, frames
    assert page.evaluate("window.loadingShown") == 0
    assert page.locator("header").first.bounding_box()["height"] == height
    page.wait_for_timeout(400)
    assert len(page.evaluate("window.framesShown")) == len(frames), "The frames go on after Pause."
    expect(high).to_have_value("900")
    assert value_under(page) == page.locator(".frame-curve output").inner_text()

    # The key, and everything that shows a frame of the user's choice.
    def playing():
        page.locator("body").press("p")
        expect(button).to_have_accessible_name("Pause")
        count = page.evaluate("window.framesShown.length")
        page.wait_for_function("count => window.framesShown.length > count + 1", arg=count)

    def stopped():
        expect(button).to_have_accessible_name("Play")
        rested(page)
        count = page.evaluate("window.framesShown.length")
        page.wait_for_timeout(300)
        assert page.evaluate("window.framesShown.length") == count

    playing()
    page.locator("body").press("p")
    stopped()
    playing()
    slider.fill("2")
    stopped()
    expect(shown).to_have_text("3 / 8 · 6.25 sec")
    playing()
    page.locator("body").press(",")
    stopped()
    # Contrast, zoom and a new place change nothing about it.
    playing()
    page.locator("#results-zoom-in").click()
    page.locator("#world-r").fill("3")
    page.locator("#world-go").click()
    page.locator("#manual-scan").get_by_role("button", name="Full").click()
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  3, 0, 0")
    count = page.evaluate("window.framesShown.length")
    page.wait_for_function("count => window.framesShown.length > count + 2", arg=count)
    expect(button).to_have_accessible_name("Pause")
    # A mask that is added meanwhile joins in.
    pick(page, "Add mask / segmentation…")
    displayed(page, "Mask.nii")
    expect(button).to_have_accessible_name("Pause")
    # A frame that cannot be shown ends it, and says why.
    page.route("**/api/files/*?*frame=4*", lambda route: route.fulfill(status=422, json={"message": "Unreadable frame."}))
    expect(button).to_have_accessible_name("Play")
    expect(page.locator("#manual-message")).to_have_text("Unreadable frame.")
    expect(shown).to_have_text("4 / 8 · 8.75 sec")
    page.unroute("**/api/files/*?*frame=4*")
    # Another image starts at its first frame, and stands still.
    playing()
    pick(page, "Open background image…")
    ready(page, "Scaled.nii")
    page.wait_for_timeout(400)
    expect(button).to_have_accessible_name("Play")
    expect(shown).to_have_text("1 / 8")
    pick(page, "Open background image…")
    ready(page, "Single.nii")
    expect(button).to_be_disabled()
    page.locator("body").press("p")
    expect(button).to_have_accessible_name("Play")
    pick(page, "Open background image…")
    ready(page, "Still.nii")
    expect(page.locator("#frame-controls")).to_be_hidden()
    # The speed stays.
    page.reload()
    expect(page.locator("#frame-speed")).to_have_value("10")
    print("Play: every frame in turn, at most as fast as asked for, until a frame is chosen or cannot be shown.")


def curve(page, files):
    """The curve has the value that stands under the image, for every frame and in every place."""
    pick(page, "Open background image…")
    ready(page, "Dynamic.nii.gz")
    plot, slider = page.locator(".frame-curve svg"), page.locator(SLIDER)
    reading = page.locator(".frame-curve output")
    data = np.asanyarray(nib.load(files["dynamic"], mmap=False).dataobj)

    def check(voxel, values):
        world = AFFINE[:3, :3] @ voxel + AFFINE[:3, 3]
        for axis, value in zip("ras", world):
            page.locator("#world-" + axis).fill(str(value))
        page.locator("#world-go").click()
        settled(page)
        for frame in (0, 5, 7):
            slider.fill(str(frame))
            expect(page.locator(SHOWN)).to_contain_text(f"{frame + 1} / 8")
            expect(reading).to_have_text(f"{values[frame]:g}")
            assert value_under(page) == f"{values[frame]:g}"
        low, high = (page.locator(".frame-curve text").nth(i).text_content() for i in (1, 0))
        assert float(low) == float(f"{min(values):.4g}") and float(high) == float(f"{max(values):.4g}")

    for voxel in ((3, 4, 5), (0, 0, 0), (19, 17, 11)):
        check(voxel, data[voxel].tolist())
    snapshot(page, "play-and-curve")

    # The line has one point for each frame, higher for a higher value.
    points = page.evaluate("""() => document.querySelector(".curve-line").getAttribute("d").match(/[-\\d.]+ [-\\d.]+/g)
      .map(pair => pair.split(" ").map(Number))""")
    values = data[19, 17, 11].tolist()
    assert len(points) == FRAMES and np.allclose(np.diff([x for x, _ in points]), points[1][0] - points[0][0], atol=0.02)
    order = np.interp(values, (min(values), max(values)), (max(y for _, y in points), min(y for _, y in points)))
    assert np.allclose([y for _, y in points], order, atol=0.02), points

    # Under the pointer: that frame's time and value. A click goes there.
    box = plot.bounding_box()
    page.mouse.move(box["x"] + points[2][0] + 1, box["y"] + 20)
    expect(reading).to_have_text(f"6.25 sec: {values[2]}")
    expect(page.locator(SHOWN)).to_contain_text("8 / 8")
    page.mouse.down()
    page.mouse.up()
    expect(page.locator(SHOWN)).to_have_text("3 / 8 · 6.25 sec")
    page.mouse.move(box["x"] - 30, box["y"] - 30)
    expect(reading).to_have_text(str(values[2]))
    marker = page.locator(".curve-now")
    assert abs(float(marker.get_attribute("x1")) - points[2][0]) < 0.02
    # In a wider sidebar the curve has more room.
    divider = page.get_by_role("separator", name="Resize sidebar")
    divider.focus()
    for _ in range(4):
        divider.press("ArrowRight")
    page.wait_for_function("width => document.querySelector('.frame-curve svg').clientWidth > width + 10", arg=box["width"])
    page.wait_for_function("""() => {
      const svg = document.querySelector(".frame-curve svg");
      return Math.abs(Number(svg.querySelector(".curve-axis").getAttribute("x2")) + 6 - svg.clientWidth) < 1;
    }""")

    # A closed panel reads nothing, and opens on the place where the crosshair is by then.
    asked = []
    page.on("request", lambda request: asked.append(request.url) if "/curve" in request.url else None)
    page.locator(CURVE + " summary").click()
    page.locator("#world-r").fill("0")
    page.locator("#world-go").click()
    page.wait_for_timeout(400)
    assert not asked
    page.locator(CURVE + " summary").click()
    settled(page)
    expect(reading).to_have_text(value_under(page))
    assert len(asked) == 1
    # Another frame of the same place needs no new curve.
    slider.fill("6")
    expect(page.locator(SHOWN)).to_contain_text("7 / 8")
    page.wait_for_timeout(300)
    assert len(asked) == 1

    # An intercept without a slope means nothing.
    pick(page, "Open background image…")
    ready(page, "Unscaled.nii")
    check((8, 9, 6), data[8, 9, 6].tolist())

    # A recorded scaling applies, and a map in the same order gets a curve of its own.
    pick(page, "Open background image…")
    ready(page, "Scaled.nii")
    check((8, 9, 6), (data[8, 9, 6] * 0.25 - 10).tolist())
    pick(page, "Add file…")
    layer_panel(page, "Map.nii").get_by_role("button", name="Confirm same-order frames").click()
    displayed(page, "Map.nii")
    curves = page.locator(".frame-curve")
    expect(curves).to_have_count(2)
    settled(page)
    mapped = np.asanyarray(nib.load(files["map"], mmap=False).dataobj)[3, 4, 3]
    second = curves.nth(1)
    expect(second.locator("span")).to_have_text("Map.nii")
    slider.fill("1")
    expect(second.locator("output")).to_have_text(f"{mapped[1]:.7g}")
    expect(page.locator("#readout")).to_contain_text(f"Map.nii  |  Voxel value: {mapped[1]:.7g}")
    # The fourth frame has no number there, which leaves a gap.
    slider.fill("3")
    expect(second.locator("output")).to_have_text("No value")
    assert second.locator(".curve-line").get_attribute("d").count("M") == 2
    snapshot(page, "play-and-curve-two")
    # Outside the smaller map there is nothing to draw.
    page.locator("#world-s").fill("-16")
    page.locator("#world-go").click()
    expect(second.locator("p")).to_have_text("The crosshair is outside this image.")
    expect(second.locator("svg")).to_be_hidden()
    settled(page)
    expect(curves.first.locator("output")).to_have_text(value_under(page))
    page.get_by_role("button", name="Remove map").click()
    expect(curves).to_have_count(1)

    # A drive that fails once is asked again after a while, not with every frame.
    refused = []
    page.route("**/curve?*", lambda route: (refused.append(1),
                                            route.fulfill(status=422, json={"message": "Unreadable file."})))
    page.locator("#world-s").fill("2")
    page.locator("#world-go").click()
    expect(page.locator(".frame-curve p")).to_have_text("Unreadable file.")
    for frame in range(4):
        slider.fill(str(frame))
        expect(page.locator(SHOWN)).to_contain_text(f"{frame + 1} / 8")
    assert len(refused) == 1
    page.unroute("**/curve?*")
    page.wait_for_timeout(5000)
    slider.fill("6")
    expect(reading).not_to_be_empty()
    assert value_under(page) == reading.inner_text()
    # A finger leaves the curve before the click arrives.
    box = plot.bounding_box()
    plot.dispatch_event("pointerleave")
    plot.dispatch_event("click", {"clientX": box["x"] + box["width"] - 6, "clientY": box["y"] + 20})
    expect(page.locator(SHOWN)).to_contain_text("8 / 8")

    # A header can declare more frames than any file has.
    pick(page, "Open background image…")
    ready(page, "Endless.nii")
    expect(page.locator(".frame-curve p")).to_have_text(f"Only the first 2 of {2**40} frames could be read.")
    expect(page.locator(SHOWN)).to_have_text(f"1 / {2**40}")

    # A sequence that ends too early is drawn as far as it goes.
    whole = files["scaled"].read_bytes()
    files["damaged"].write_bytes(whole[:352 + 5 * int(np.prod(SHAPE)) * 2])
    pick(page, "Open background image…")
    ready(page, "Damaged.nii")
    expect(page.locator(".frame-curve p")).to_have_text("Only the first 5 of 8 frames could be read.")
    # The panel stays closed for as long as the tab is open.
    page.locator(CURVE + " summary").click()
    # The browser tells the page about it a moment after the click, but not once the page is being left.
    page.wait_for_function("() => sessionStorage.getItem('rvz-frame-curves') === 'closed'")
    page.reload()
    ready(page, "Damaged.nii")
    assert page.locator(CURVE).get_attribute("open") is None
    print("Curve: the stored values, scaled as recorded, of the voxel at the crosshair, in every frame.")


def results_view(page, files):
    """An overlay with an order of its own is drawn in the order of the image's frames."""
    expect(page.locator("#world-go")).to_be_enabled()
    page.locator("#results-overlay").select_option(label="Mapped values")
    curves = page.locator(".frame-curve")
    expect(curves).to_have_count(2)
    settled(page)
    voxel = (8, 9, 6)
    for axis, value in zip("ras", AFFINE[:3, :3] @ voxel + AFFINE[:3, 3]):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    settled(page)
    data = np.asanyarray(nib.load(files["dynamic"], mmap=False).dataobj)[voxel]
    mapped = np.asanyarray(nib.load(files["map"], mmap=False).dataobj)[3, 4, 3]
    for frame, own in ((0, 6), (1, None), (2, 0), (7, 3)):
        page.locator(SLIDER).fill(str(frame))
        expect(page.locator(SHOWN)).to_contain_text(f"{frame + 1} / 8")
        expect(curves.first.locator("output")).to_have_text(str(data[frame]))
        value = None if own is None or np.isnan(mapped[own]) else f"{mapped[own]:.7g}"
        expect(curves.nth(1).locator("output")).to_have_text(value or "No value")
        if value:
            expect(page.locator("#readout")).to_contain_text("Voxel value: " + value)
    page.locator("#frame-speed").select_option("10")
    watch_frames(page)
    page.locator(PLAY).click()
    page.wait_for_function("() => window.framesShown.length >= 9")
    # A check of the files ends it.
    page.locator("#results-rescan").click()
    expect(page.locator(PLAY)).to_have_accessible_name("Play")
    expect(page.locator("#results-rescan")).to_be_enabled()
    settled(page)
    expect(curves).to_have_count(2)

    # The curve of the image before never replaces the one of the image on display, at the same place.
    image = page.locator("#results-image")
    page.locator(SLIDER).fill("2")
    expect(page.locator(SHOWN)).to_contain_text("3 / 8")
    path = page.evaluate("""async () => {
      const response = await fetch("/api/results"), {regions: [region]} = await response.json();
      return "/api/results/" + region.id + "/layer/" + region.layers.find(layer => layer.modality === "T1").id + "/curve";
    }""")
    page.locator("#results-overlay").select_option(label="None")
    expect(curves).to_have_count(1)
    with hold_response(page, path):
        page.locator("#world-r").fill("4")
        page.locator("#world-go").click()
        wait_held(page)
        image.select_option(label="T2")
        expect(curves.first.locator("span")).to_have_text("T2")
        settled(page)
        expect(curves.first.locator("output")).to_have_text(value_under(page))
    released(page)
    expect(curves.first.locator("output")).to_have_text(value_under(page))
    expect(curves.first.locator("p")).to_be_empty()
    print("Results workspace: play, and a curve for the image and the mapped overlay.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-play-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        mask = write(work / "files" / "Mask.nii", np.ones(SHAPE, np.uint8))

        def layer(aid, path, role, **fields):
            return {"id": aid, "path": path, "role": role, "frames": FRAMES, "space": "native", **fields}

        index = write_index(work / "files" / "results.json", [
            layer("t1", "Dynamic.nii.gz", "image", modality="T1"),
            layer("t2", "Scaled.nii", "image", modality="T2"),
            layer("map", "Map.nii", "map", name="Mapped values", sources=["t1"], method="synthetic",
                  frame_map={"source": "t1", "overlay_frame_by_source_frame": [6, None, 0, 1, 2, 4, 5, 3]}),
        ])
        plans = {play: {"image": ["dynamic", "scaled", "single", "still"], "segmentation": ["mask"]},
                 curve: {"image": ["dynamic", "unscaled", "scaled", "endless", "damaged"], "map": ["map"]}}
        # Whole while it is being added.
        files["damaged"].write_bytes(files["scaled"].read_bytes())
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, results_view):
                if selected and check.__name__ not in selected:
                    continue
                try:
                    if check in plans:
                        choices = {role: [[{**files, "mask": mask}[name]] for name in names]
                                   for role, names in plans[check].items()}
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
                    found = [line for line in trace if "Error: " in line or line.startswith(("Actual", "Expected"))]
                    print("FAILED", check.__name__, *here, *(found or trace[-6:]), sep="\n", flush=True)
                    failures.append(check.__name__)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
