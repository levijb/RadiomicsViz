"""Exercise the shared sidebar divider and canvas against an installed viewer wheel."""

import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, page_at, viewer_process
from fixtures import snapshot_tree
from manual_workspace import SHAPE, displayed, footer, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from results_workspace import lit_pixel_fraction, phantom
from zone_click import assert_selected, setup


DEFAULT = 280
NARROW = 210
WIDE = 440
SIDEBAR = "#results-sidebar"


def metrics(page):
    return page.locator(SIDEBAR).evaluate("""pane => ({
      width: pane.offsetWidth, clientWidth: pane.clientWidth, scrollWidth: pane.scrollWidth,
      clientHeight: pane.clientHeight, scrollHeight: pane.scrollHeight, scrollTop: pane.scrollTop,
      canvasWidth: document.getElementById("gl").offsetWidth
    })""")


def canvas_ready(page):
    page.wait_for_function("""() => {
      const canvas = document.getElementById("gl");
      return canvas.width === Math.floor(canvas.offsetWidth * devicePixelRatio)
        && canvas.height === Math.floor(canvas.offsetHeight * devicePixelRatio);
    }""")


def assert_width(page, width):
    expect(page.get_by_role("separator", name="Resize sidebar")).to_have_attribute("aria-valuenow", str(width))
    measured = metrics(page)
    assert measured["width"] == width, measured
    canvas_ready(page)
    return measured


def drag(page, target):
    separator = page.get_by_role("separator", name="Resize sidebar")
    before = metrics(page)
    box = separator.bounding_box()
    assert 6 <= box["width"] <= 8
    x, y = box["x"] + box["width"] / 2, box["y"] + 80
    delta = target - before["width"]
    midpoint = round(before["width"] + delta / 2)
    page.mouse.move(x, y)
    expect(separator).to_have_css("cursor", "col-resize")
    page.mouse.down()
    # Move into the header, outside the handle's bounds, during the drag.
    page.mouse.move(x + midpoint - before["width"], box["y"] - 5, steps=4)
    interim = assert_width(page, midpoint)
    assert interim["canvasWidth"] - before["canvasWidth"] == before["width"] - midpoint
    page.mouse.move(x + delta, y, steps=4)
    measured = assert_width(page, target)
    assert measured["canvasWidth"] - before["canvasWidth"] == before["width"] - target
    page.mouse.up()
    return measured


def view_state(page):
    return page.evaluate("""() => {
      const viewer = window.nativeAcceptanceViewer, scene = viewer.scene;
      return {
        crosshair: [...scene.crosshairPos],
        panAndZoom: [...scene.pan2Dxyzmm],
        orientation: [scene.renderAzimuth, scene.renderElevation, viewer.opts.isRadiologicalConvention],
        mode: viewer.opts.sliceType,
        volumes: viewer.volumes.map(volume => [volume.id, volume.opacity, volume.colormap]),
        frame: document.getElementById("frame-index").value,
      };
    }""")


def aspect(page, world):
    return page.evaluate("""point => {
      const viewer = window.nativeAcceptanceViewer;
      const screen = mm => viewer.frac2canvasPosWithTile(viewer.mm2frac(mm, 0, true), viewer.sliceTypeAxial).pos;
      const [r, a, s] = point;
      const center = screen(point), right = screen([r + 2, a, s]), up = screen([r, a + 2, s]);
      return Math.abs((right[0] - center[0]) / (up[1] - center[1]));
    }""", world)


def manual(page, base, alternate, long_mask, map_name):
    idle = assert_width(page, DEFAULT)
    assert idle["scrollWidth"] == idle["clientWidth"] and idle["scrollHeight"] == idle["clientHeight"], idle
    assert idle["width"] - idle["clientWidth"] == 1  # Trailing border only.
    pick(page, "Open background image…")
    ready(page, base)
    pick(page, "Add mask / segmentation…")
    panel = displayed(page, long_mask)
    displayed(page, "ROI.nii")
    pick(page, "Add file…")
    displayed(page, map_name)
    panel.get_by_text("Spatial geometry information").click()
    panel.get_by_role("slider").fill("0.4")
    page.locator("#results-zoom-in").click()
    page.locator("#frame-index").fill("1")
    expect(page.locator("#frame-position")).to_contain_text("2 / 3")
    world = (-2, 1, 0)
    click_world(page, world)
    readout = page.locator("#readout")
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  -2, 1, 0")
    expect(readout).to_contain_text(f"{long_mask}  |  Label: 7")
    expect(readout).to_contain_text(f"{map_name}  |  Voxel value: 35")
    # The click's own request for the curve goes out a moment after it.
    expect(page.locator(".frame-curve")).to_have_count(1)
    expect(page.locator(".frame-curve.is-waiting")).to_have_count(0)
    before = readout.text_content()
    state = view_state(page)
    ratio = aspect(page, world)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path)
            if "/api/" in request.url else None)
    drag(page, NARROW)
    drag(page, WIDE)
    assert view_state(page) == state
    assert readout.text_content() == before
    assert abs(aspect(page, world) - ratio) < 0.01
    assert not requests, requests
    toggle = page.locator("#results-sidebar-toggle")
    toggle.click()
    expect(page.get_by_role("separator", name="Resize sidebar")).to_be_hidden()
    canvas_ready(page)
    toggle.click()
    assert_width(page, WIDE)
    assert view_state(page) == state and not requests, requests

    separator = page.get_by_role("separator", name="Resize sidebar")
    separator.press("ArrowLeft")
    assert_width(page, WIDE - 16)
    separator.press("ArrowRight")
    assert_width(page, WIDE)
    separator.press("Home")
    assert_width(page, NARROW)
    separator.press("End")
    assert_width(page, 560)
    separator.dblclick(position={"x": 4, "y": 80})
    assert_width(page, DEFAULT)
    assert not requests, requests

    # Long labels fit horizontally even when genuine vertical overflow adds its scrollbar.
    page.set_viewport_size({"width": 1200, "height": 550})
    scrolled = drag(page, NARROW)
    assert scrolled["scrollHeight"] > scrolled["clientHeight"], scrolled
    assert scrolled["scrollWidth"] == scrolled["clientWidth"], scrolled
    last = displayed(page, "ROI.nii")
    last.locator(".color-trigger").scroll_into_view_if_needed()
    assert metrics(page)["scrollTop"] > 0
    last.locator(".color-trigger").click()
    expect(last.get_by_role("button", name="Solid color · Coral", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(last.locator(".color-options")).to_be_hidden()

    # Opened details survive the frame change above. Close them to measure the panels alone.
    expect(panel.locator("details")).to_have_attribute("open", "")
    panel.get_by_text("Spatial geometry information").click()
    # A window that is tall enough for everything in the sidebar. How tall that is depends on the fonts,
    # which are larger on Linux, so the sidebar says how much it lacks.
    page.set_viewport_size({"width": 1200, "height": 2200})
    lacking = assert_width(page, NARROW)
    page.set_viewport_size({"width": 1200, "height": 2240 + lacking["scrollHeight"] - lacking["clientHeight"]})
    fits = assert_width(page, NARROW)
    assert fits["scrollWidth"] == fits["clientWidth"] and fits["scrollHeight"] == fits["clientHeight"], fits
    assert fits["width"] - fits["clientWidth"] == 1, fits
    print("Sidebar scroll dimensions with long labels:", scrolled, "at taller viewport:", fits, flush=True)
    page.set_viewport_size({"width": 1200, "height": 900})
    drag(page, WIDE)
    page.set_viewport_size({"width": 390, "height": 760})
    expect(separator).to_have_attribute("aria-valuenow", "296")
    assert metrics(page)["canvasWidth"] == 390
    assert metrics(page)["scrollWidth"] == metrics(page)["clientWidth"]
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    toggle.click()
    footer(page, narrow=True)
    toggle.click()
    page.set_viewport_size({"width": 1200, "height": 900})
    assert_width(page, WIDE)

    pick(page, "Open background image…")
    ready(page, alternate)
    assert_width(page, WIDE)
    page.locator("#manual-background").select_option(label=base)
    ready(page, base)
    assert_width(page, WIDE)
    expect(displayed(page, long_mask).get_by_role("slider")).to_have_value("0.4")
    expect(page.locator("#manual-map option:checked")).to_have_text(map_name)
    print("Manual sidebar: pointer capture, keyboard, default reset, session width, accessible overflow, "
          "long names, render aspect and preserved frame, crosshair, zoom and layers.", flush=True)


def results(page, fixture, world, measurements):
    pick(page, "Open Compute results…")
    expect(page.locator("#results-run")).to_contain_text("synthetic-indexed")
    setup(page, fixture)
    assert_width(page, WIDE)
    page.wait_for_function("() => Boolean(window.nativeAcceptanceViewer)")
    click_world(page, world)
    locator = page.locator("#readout")
    world_text = ", ".join(f"{v:.3f}".rstrip("0").rstrip(".") for v in world)
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + world_text)
    expect(locator).to_contain_text("Fixed k2  |  Label: 2")
    expected = dict(zone="1", name="central_habitat", label=2, modality="T1",
                    status="Complete", reason="", value=measurements["T1"])
    assert_selected(page, **expected)
    page.get_by_role("button", name="qc", exact=True).click()
    report = page.locator("#results-report")
    expect(report).to_contain_text("Synthetic indexed QC record")
    page.locator(SIDEBAR).evaluate("pane => { pane.scrollTop = 0; }")
    state = view_state(page)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path)
            if "/api/" in request.url else None)

    # Capture all three sizes with the same background, ROI and segmentation.
    separator = page.get_by_role("separator", name="Resize sidebar")
    separator.dblclick(position={"x": 4, "y": 80})
    assert_width(page, DEFAULT)
    page.mouse.move(1140, 20)
    snapshot(page, "sidebar-default")
    drag(page, NARROW)
    page.mouse.move(1140, 20)
    snapshot(page, "sidebar-narrow")
    drag(page, WIDE)
    page.mouse.move(1140, 20)
    snapshot(page, "sidebar-expanded")
    assert view_state(page) == state
    assert_selected(page, **expected)
    expect(report).to_contain_text("Synthetic indexed QC record")
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + world_text)
    expect(locator).to_contain_text("Fixed k2  |  Label: 2")
    assert not requests, requests
    footer(page)

    page.locator("#results-3d").click()
    render_state = view_state(page)
    drag(page, DEFAULT)
    assert view_state(page) == render_state and not requests, requests
    canvas = page.locator("#gl")
    assert lit_pixel_fraction(page, canvas.screenshot()) > 0.01
    page.locator("#results-multi").click()
    expect(page.locator("#results-multi")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("""() => {
      const nv = window.nativeAcceptanceViewer;
      return [nv.sliceTypeAxial, nv.sliceTypeCoronal, nv.sliceTypeSagittal].every(
        plane => nv.screenSlices.some(tile => tile.axCorSag === plane));
    }""")
    with page.expect_response(lambda response: "/zone?" in response.url) as selected:
        click_world(page, world)
    assert selected.value.ok
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  " + world_text)
    expect(locator).to_contain_text("Fixed k2  |  Label: 2")
    assert_selected(page, **expected)
    print(f"Results sidebar kept physical point {world_text}, label 2, zone 1, "
          f"T1 Mean {measurements['T1']} and QC. Multi and 3D redraw without API requests.", flush=True)


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-sidebar-") as temp, sync_playwright() as pw:
        work = Path(temp)
        data = work / "synthetic"
        values = np.indices(SHAPE).sum(axis=0).astype(np.int16)
        base = volume(data, "Synthetic_T1_sequence.nii", np.stack([values + i for i in range(3)], axis=-1))
        alternate = volume(data, "Alternate.nii", values)
        mask = volume(data, "LongSegmentationFilename" * 4 + ".nii", np.where(values > 33, 7, 0).astype(np.uint8))
        roi = volume(data, "ROI.nii", (values < 34).astype(np.uint8))
        scalar = volume(data, "LongQuantitativeFeatureMapFilename" * 3 + ".nii", values.astype(np.float32))
        fixture, world, measurements = phantom(data / "bundle")
        before = snapshot_tree(data)
        choices = work / "choices.json"
        choices.write_text(json.dumps({"image": [[base], [alternate]], "segmentation": [[mask, roi]],
                                       "map": [[scalar]], "results": [[fixture.source.parent]]}, default=str),
                           encoding="utf-8")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                           "--disable-features=OverlayScrollbar"],
                                     ignore_default_args=["--hide-scrollbars"])
        try:
            command = [python, "-I", "-c", PICKER_DRIVER, choices, work / "calls.txt"]
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                manual(page, base.name, alternate.name, mask.name, scalar.name)
                results(page, fixture, world, measurements)
        finally:
            browser.close()
        assert snapshot_tree(data) == before


if __name__ == "__main__":
    check(installed(sys.argv[1]))
