"""Drive the installed manual workspace and sample its displayed pixels in Chromium."""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, observe_renderer, page_at, viewer_process
from fixtures import patch_origin, snapshot_tree
from open_viewer import PICKER_DRIVER, layer_panel


SHAPE = (25, 25, 25)
T1_AFFINE = np.eye(4)
T1_AFFINE[:3, 3] = -12


def volume(root, name, values, offset=(0, 0, 0)):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    affine = T1_AFFINE.copy()
    affine[:3, 3] += offset
    image = nib.Nifti1Image(values, affine)
    image.header.set_xyzt_units("mm")
    image.to_filename(path)
    return path


def make_files(root):
    image = np.full(SHAPE, 60, np.int16)
    image[:2] = 0
    image[-2:] = 120
    t1 = volume(root, "T1.nii", image)
    flair = volume(root, "FLAIR.nii", image + 10, (1, 0, 0))
    distant = volume(root, "Outside origin.nii", image, (60, 60, 60))
    cine = volume(root, "Cine.nii", np.repeat(image[..., None], 3, axis=3))
    masks = np.zeros(SHAPE, np.uint8)
    masks[4:14, 15:20, 10:15] = 1
    one = volume(root, "thalami/ROI.nii", masks)
    masks.fill(0)
    masks[11:22, 15:20, 10:15] = 1
    two = volume(root, "lesions/ROI.nii", masks)
    labels = np.zeros(SHAPE, np.int32)
    points = ((-6, -5, 0), (0, -5, 0), (6, -5, 0))
    for (x, y, z), value in zip(points, (2, 17, 1001)):
        ix, iy, iz = x + 12, y + 12, z + 12
        labels[ix - 2:ix + 3, iy - 2:iy + 3, iz - 2:iz + 3] = value
    sparse = volume(root, "Sparse segmentation.nii", labels)
    wide = volume(root, "Exact labels.nii", np.where(labels == 2, 2**24, labels))
    single = volume(root, "Single region 255.nii", (masks * 255).astype(np.uint8))
    empty = volume(root, "Empty mask.nii", np.zeros_like(masks))
    roundoff = volume(root, "Header roundoff.nii", masks, (0.002, 0, 0))
    disjoint = volume(root, "Disjoint.nii", masks, (70, 0, 0))
    fractional = volume(root, "Probability.nii", masks.astype(np.float64) * 0.25)
    invalid = volume(root, "Out of range labels.nii", np.where(labels == 2, 2**24 + 1, labels))
    sequence = np.repeat(labels.astype(np.uint16)[..., None], 3, axis=3)
    sequence[..., 0][sequence[..., 0] != 2] = 0
    sequence[..., 1][sequence[..., 1] == 2] = 17
    sequence[..., 2][sequence[..., 2] == 17] = 0
    temporal = volume(root, "Cine labels.nii", sequence)
    crop = np.broadcast_to(np.linspace(-7.5, 41.25, 9, dtype=np.float32)[:, None, None], (9, 9, 3)).copy()
    scalar = volume(root, "Cropped map.nii", crop, (8, 8, 11))
    integer = volume(root, "Integer map.nii", (crop * 2).astype(np.int16), (8, 8, 11))
    choices = {
        "image": [[t1], [flair], [distant], [cine], [cine]],
        "segmentation": [[one, two, sparse], [], [one], [single, empty, roundoff, wide], [fractional],
                         [disjoint], [invalid], [temporal]],
        "map": [[scalar], [integer]],
    }
    return choices, roundoff, points


def sample(page, points):
    payload = base64.b64encode(page.locator("#gl").screenshot()).decode("ascii")
    return page.evaluate("""async ([png, points]) => {
      const nv = window.nativeAcceptanceViewer;
      const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
      const actual = document.createElement("canvas");
      actual.width = image.width;
      actual.height = image.height;
      const ctx = actual.getContext("2d");
      ctx.drawImage(image, 0, 0);
      image.close();
      return points.map(world => {
        const fraction = nv.mm2frac(world, 0, true);
        const {pos, tileIndex} = nv.frac2canvasPosWithTile(fraction, nv.sliceTypeAxial);
        if (nv.screenSlices[tileIndex]?.axCorSag !== nv.sliceTypeAxial) throw new Error("No axial panel");
        return [...ctx.getImageData(Math.round(pos[0] * actual.width / nv.canvas.width),
          Math.round(pos[1] * actual.height / nv.canvas.height), 1, 1).data].slice(0, 3);
      });
    }""", [payload, points])


def pick(page, name):
    page.locator("#viewer-file summary").click()
    page.get_by_role("button", name=name, exact=True).click()


def displayed(page, name):
    panel = layer_panel(page, name)
    expect(panel.locator(".color-trigger")).to_be_visible()
    return panel


def masks(page, name, enabled):
    trigger, menu = page.locator("#manual-masks"), page.locator("#manual-mask-options")
    if not menu.is_visible():
        trigger.click()
    menu.get_by_role("checkbox", name=name, exact=True).set_checked(enabled)
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()


def footer(page, *, narrow=False):
    status = page.locator(".results-status")
    ras = page.locator("#ras-controls").bounding_box()
    readout = status.locator(".footer-readouts").evaluate("element => element.getBoundingClientRect().toJSON()")
    disclaimer = status.locator(".viewer-disclaimer").bounding_box()
    width = page.viewport_size["width"]
    if narrow:
        assert ras["y"] >= readout["y"] + readout["height"]
        assert ras["x"] >= 0 and ras["x"] + ras["width"] <= width
    else:
        assert readout["x"] + readout["width"] <= ras["x"]
    if narrow and width <= 480:
        assert readout["x"] + readout["width"] <= disclaimer["x"]
        assert disclaimer["y"] + disclaimer["height"] <= ras["y"]
    elif narrow or width > 900:
        assert ras["x"] + ras["width"] <= disclaimer["x"]
    else:
        # The navigation and the disclaimer share a column, and the readout has all the room beside it.
        assert ras["y"] + ras["height"] <= disclaimer["y"]
        assert ras["x"] <= disclaimer["x"] and ras["x"] - readout["x"] - readout["width"] < 16
    # The background's line is the first of the readouts, and the crosshair's place stands above its boxes.
    assert page.locator("header #background-readout").count() == 0
    assert page.locator("footer .footer-readouts #background-readout + #readout").count() == 1
    place = page.locator("#position").bounding_box()
    if not narrow and width > 900:
        assert place["y"] + place["height"] <= ras["y"] + 1 and abs(place["x"] - ras["x"]) < 2, (place, ras)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    canvas_height = page.locator("#gl").bounding_box()["height"]
    assert canvas_height > page.viewport_size["height"] * 0.78, (
        canvas_height, page.locator(".topbar").bounding_box(), status.bounding_box()
    )


def hover_borders(page):
    """Hovering lights an enabled button's border; a disabled button's border stays put."""
    browse = page.get_by_role("button", name="Browse for background")
    resting = browse.evaluate("button => getComputedStyle(button).borderTopColor")
    browse.hover()
    expect(browse).not_to_have_css("border-top-color", resting)
    for button in (page.get_by_role("button", name="Browse for mask or segmentation"), page.locator("#manual-masks")):
        expect(button).to_be_disabled()
        button.hover()
        expect(browse).to_have_css("border-top-color", resting)
        border = button.evaluate("button => getComputedStyle(button).borderTopColor")
        assert border == resting, (border, resting)
    snapshot(page, "empty-disabled-mask-hover")


def faded(page, disabled):
    """Disabled dropdowns and coordinate boxes fade like a disabled button; enabled ones are opaque."""
    look = "1"
    if disabled:
        look = page.locator("#manual-masks").evaluate("button => getComputedStyle(button).opacity")
        assert look != "1", look
    for selector in ("#manual-background", "#manual-map-collection", "#manual-map", "#world-r", "#world-a", "#world-s"):
        field = page.locator(selector)
        if disabled:
            expect(field).to_be_disabled()
        else:
            expect(field).to_be_enabled()
        expect(field).to_have_css("opacity", look)


def mask_menu(page, *, populated=False):
    trigger = page.locator("#manual-masks")
    popup = page.locator("#manual-mask-options")
    anchors = [trigger, page.get_by_role("button", name="Browse for mask or segmentation"),
               page.locator("#manual-background")]
    dimensions = [item.bounding_box() for item in anchors]
    assert dimensions[0]["height"] == dimensions[1]["height"] == dimensions[2]["height"], dimensions
    trigger.press("Home")
    expect(popup).to_be_visible()
    none = popup.get_by_role("button", name="None", exact=True)
    expect(none).to_be_visible()
    expect(none).to_be_focused()
    assert [item.bounding_box() for item in anchors] == dimensions
    menu_bounds = popup.bounding_box()
    assert abs(menu_bounds["x"] - dimensions[0]["x"]) <= 1
    assert menu_bounds["y"] >= 0 and menu_bounds["y"] + menu_bounds["height"] <= page.viewport_size["height"]
    if populated:
        none.press("ArrowDown")
        expect(popup.get_by_role("checkbox").first).to_be_focused()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        trigger.click()
        expect(popup).to_be_visible()
        page.locator("#gl").click(position={"x": 10, "y": 10})
        expect(popup).to_be_hidden()
        trigger.click()
        # The popover's async toggle handler focuses the first selected mask.
        # Wait for it before navigating to None, or Enter can toggle a mask.
        active = popup.get_by_role("checkbox", checked=True).first
        expect(active).to_be_focused()
        active.press("Home")
        expect(none).to_be_focused()
    else:
        snapshot(page, "empty-mask-menu")
    none.press("Enter")
    expect(popup).to_be_hidden()
    expect(trigger).to_have_text("None")
    assert [item.bounding_box() for item in anchors] == dimensions


def no_maps_yet(page):
    """Without a map to choose there are no lists for maps, only the words that add one."""
    for selector in ("#manual-map-collection", "#manual-map", "#manual-map-add"):
        expect(page.locator(selector)).to_be_hidden()
    add = page.get_by_role("button", name="Add folder or file", exact=True)
    expect(add).to_be_enabled()
    heading = page.locator(".manual-map-heading").bounding_box()
    following = page.locator("#results-crosshairs").bounding_box()
    assert following["y"] - heading["y"] - heading["height"] < 16, (heading, following)
    # Its two choices open under the words.
    add.click()
    popup = page.locator("#manual-map-actions")
    expect(popup.get_by_role("button", name="Add file…", exact=True)).to_be_visible()
    box = popup.bounding_box()
    assert 0 <= box["y"] - heading["y"] - heading["height"] < 12 and abs(box["x"] - heading["x"]) <= 1, (box, heading)
    page.keyboard.press("Escape")
    expect(popup).to_be_hidden()


def scan_grid(page, lines):
    """The background has its spatial information too, closed until it is asked for."""
    panel = page.locator("#manual-scan fieldset")
    details = panel.locator("details")
    expect(details).not_to_have_attribute("open", "")
    expect(panel.locator("pre")).to_be_hidden()
    panel.get_by_text("Spatial geometry information", exact=True).click()
    expect(panel.locator("pre")).to_have_text("\n".join(lines), use_inner_text=True)
    panel.get_by_text("Spatial geometry information", exact=True).click()
    expect(panel.locator("pre")).to_be_hidden()


def color_bounds(page, panel, count, points):
    trigger, menu = panel.locator(".color-trigger"), panel.locator(".color-options")
    trigger.press("Home")
    options = menu.get_by_role("button")
    expect(options).to_have_count(count)
    previews = options.locator("canvas").evaluate_all("canvases => canvases.map(canvas => canvas.toDataURL())")
    assert len(previews) == count and len(set(previews)) == count
    expect(options.first).to_be_focused()
    size = menu.evaluate("menu => [menu.clientHeight, menu.firstElementChild.offsetHeight, menu.scrollHeight]")
    assert 5 <= size[0] / size[1] <= 8 and size[2] > size[0], size
    page.keyboard.press("End")
    expect(options.last).to_be_focused()
    assert menu.evaluate("menu => menu.scrollTop > 0")
    page.keyboard.press("Enter")
    expect(menu).to_be_hidden()
    last_pixels = sample(page, points)
    trigger.click()
    expect(options.last).to_be_focused()
    assert menu.evaluate("menu => menu.scrollTop > 0")
    menu.hover()
    page.mouse.wheel(0, -5000)
    page.wait_for_function("() => document.querySelector('.color-options:popover-open').scrollTop === 0")
    page.mouse.wheel(0, 5000)
    page.wait_for_function("""() => {
      const menu = document.querySelector(".color-options:popover-open");
      return menu.scrollTop + menu.clientHeight >= menu.scrollHeight - 1;
    }""")
    options.last.click()
    assert sample(page, points) == last_pixels
    trigger.press("Home")
    options.first.click()
    assert sample(page, points) != last_pixels


def read(page, name, value, world, *, quantity="Label"):
    click_world(page, world)
    expect(page.locator("#readout")).to_contain_text(f"{name}  |  {quantity}: {value}")


def ready(page, title):
    expect(page.locator("#image-name")).to_have_text(title)
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#results-crosshairs").uncheck()


def snapshot(page, name):
    directory = os.environ.get("RVZ_MANUAL_SCREENSHOTS")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=path / (name + ".png"))


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-manual-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        source = work / "synthetic"
        choices, roundoff, points = make_files(source)
        before = snapshot_tree(source)
        responses = work / "choices.json"
        responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
        calls = work / "calls"
        command = [python, "-I", "-c", PICKER_DRIVER, responses, calls]
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                expect(page.locator("#manual-background")).to_be_disabled()
                expect(page.get_by_role("button", name="Browse for mask or segmentation")).to_be_disabled()
                expect(page.locator("#world-go")).to_be_disabled()
                footer(page)
                faded(page, True)
                hover_borders(page)
                page.get_by_role("button", name="Browse for background").click()
                ready(page, "T1.nii")
                faded(page, False)
                mask_menu(page)
                no_maps_yet(page)
                scan_grid(page, ["T1.nii · 25 × 25 × 25 · mm", "Origin RAS -12, -12, -12", "Spacing 1, 1, 1",
                                 "Orientation", "1 0 0", "0 1 0", "0 0 1"])
                for axis in "ras":
                    expect(page.locator("#world-" + axis)).to_have_value("0")
                expect(page.locator("#position")).to_contain_text("0, 0, 0")
                r = page.locator("#world-r")
                r.fill("3")
                page.locator("#world-go").click()
                expect(page.locator("#position")).to_contain_text("3, 0, 0")
                r.fill("-2.5")
                r.press("Enter")
                expect(page.locator("#position")).to_contain_text("-2.5, 0, 0")
                r.fill("")
                r.press("Enter")
                expect(page.locator("#world-status")).to_contain_text("Enter all three")
                expect(page.locator("#position")).to_contain_text("-2.5, 0, 0")
                r.press("e")
                r.press("Enter")
                expect(page.locator("#world-status")).to_contain_text("valid numbers")
                r.fill("0")
                page.locator("#world-go").click()
                print("RAS: zero fields, R alone, signed decimal, blank and invalid input.", flush=True)

                baseline = sample(page, [*points, (-9, -5, 0)])
                page.get_by_role("button", name="Browse for mask or segmentation").click()
                for name in ("ROI.nii", "ROI.nii (2)", "Sparse segmentation.nii"):
                    expect(displayed(page, name).locator(".layer-warning, .manual-relationship")).to_have_count(0)
                mask_menu(page, populated=True)
                expect(page.locator("#manual-layers fieldset")).to_have_count(0)
                for name in ("ROI.nii", "ROI.nii (2)", "Sparse segmentation.nii"):
                    masks(page, name, True)
                read(page, "ROI.nii", 1, (0, 5, 0))
                expect(page.locator("#readout")).to_contain_text("ROI.nii (2)  |  Label: 1")
                mask_color = sample(page, [(-6, 5, 0), (6, 5, 0)])
                assert mask_color[0] != mask_color[1], mask_color
                first = layer_panel(page, "ROI.nii")
                first.get_by_role("slider").fill("0")
                after = sample(page, [(-6, 5, 0), (6, 5, 0)])
                assert after[0] != mask_color[0] and after[1] == mask_color[1], (after, mask_color)
                first.get_by_role("slider").fill("0.4")
                masks(page, "Sparse segmentation.nii", False)
                expect(page.locator("#manual-layers fieldset")).to_have_count(2)
                expect(page.locator("#readout")).not_to_contain_text("Sparse segmentation")
                footer(page)
                snapshot(page, "manual-two-masks-footer")
                masks(page, "Sparse segmentation.nii", True)
                sparse = layer_panel(page, "Sparse segmentation.nii")
                expect(sparse.locator(".color-trigger")).to_contain_text("By label · Atlas")
                for world, value in zip(points, (2, 17, 1001)):
                    read(page, "Sparse segmentation.nii", value, world)
                original = sample(page, [*points, (-9, -5, 0)])
                assert len({tuple(pixel) for pixel in original[:3]}) == 3 and original[3] == baseline[3], original
                menu = sparse.locator(".color-trigger")
                menu.press("ArrowDown")
                expect(sparse.locator(".color-options canvas").first).to_be_visible()
                options = sparse.locator(".color-options button")
                expect(options).to_have_count(27)
                assert options.all_text_contents()[3:11] == ["Solid color · " + name for name in
                    ("Red", "Orange", "Yellow", "Green", "Cyan", "Blue", "Purple", "Magenta")]
                snapshot(page, "manual-categorical-menu")
                sparse.get_by_role("button", name="By label · High contrast", exact=True).click()
                assert sample(page, points) != original[:3]
                menu.click()
                sparse.get_by_role("button", name="Solid color · Amber", exact=True).click()
                solid = sample(page, [*points, (-9, -5, 0)])
                assert solid[0] == solid[1] == solid[2] and solid[3] == baseline[3], solid
                for world, value in zip(points, (2, 17, 1001)):
                    read(page, "Sparse segmentation.nii", value, world)
                menu.click()
                sparse.get_by_role("button", name="By label · Atlas", exact=True).click()
                assert sample(page, points) == original[:3]
                color_bounds(page, sparse, 27, points)
                expect(menu).to_contain_text("By label · Atlas")
                assert sample(page, points) == original[:3]
                masks(page, "Sparse segmentation.nii", False)
                print("Two simultaneous masks, independent opacity, categorical pixels, previews, zero transparency and exact original IDs.", flush=True)

                page.get_by_role("button", name="Add folder or file").click()
                page.get_by_role("button", name="Add file…", exact=True).click()
                crop = displayed(page, "Cropped map.nii")
                # With a map to choose, the lists are there, and the + beside them adds more.
                for selector in ("#manual-map-collection", "#manual-map", "#manual-map-add"):
                    expect(page.locator(selector)).to_be_visible()
                expect(crop.locator(".layer-warning")).to_have_count(0)
                crop.get_by_text("Spatial geometry information").click()
                expect(crop.locator("pre")).to_contain_text("Aligned crop at image voxel offset 8, 8, 11")
                read(page, "Cropped map.nii", 41.25, (4, 0, 0), quantity="Voxel value")
                read(page, "Cropped map.nii", -7.5, (-4, 0, 0), quantity="Voxel value")
                expect(page.locator("#readout")).not_to_contain_text("recorded")
                page.get_by_role("button", name="Browse for quantitative map").click()
                page.get_by_role("button", name="Add file…", exact=True).click()
                integer = displayed(page, "Integer map.nii")
                expect(integer.locator(".color-trigger")).to_contain_text("Viridis")
                read(page, "Integer map.nii", 82, (4, 0, 0), quantity="Voxel value")
                assert len({tuple(color) for color in sample(page, [(-3, 0, 0), (0, 0, 0), (3, 0, 0)])}) == 3
                color_before = sample(page, [(-3, 0, 0), (0, 0, 0), (3, 0, 0)])
                integer.locator(".color-trigger").click()
                ramps = integer.locator(".color-options button")
                expect(ramps).to_have_count(12)
                assert ramps.all_text_contents() == ["Gray", "Green", "Warm", "Viridis", "Plasma", "Inferno",
                                                    "Red", "Magma", "Cividis", "Turbo", "Cool", "Blue"]
                data = ramps.locator("canvas").evaluate_all("ramps => ramps.map(ramp => ramp.toDataURL())")
                assert len(set(data)) == 12
                snapshot(page, "manual-quantitative-menu")
                page.keyboard.press("Escape")
                color_bounds(page, integer, 12, [(-3, 0, 0), (0, 0, 0), (3, 0, 0)])
                expect(integer.locator(".color-trigger")).to_contain_text("Gray")
                assert sample(page, [(-3, 0, 0), (0, 0, 0), (3, 0, 0)]) != color_before
                read(page, "Integer map.nii", 82, (4, 0, 0), quantity="Voxel value")
                page.locator("#manual-map").select_option(label="Cropped map.nii")
                displayed(page, "Cropped map.nii")

                pick(page, "Open background image…")
                ready(page, "FLAIR.nii")
                expect(page.locator("#position")).to_contain_text("4, 0, 0")
                masks(page, "ROI.nii", True)
                shifted = displayed(page, "ROI.nii")
                expect(shifted.locator(".layer-warning")).to_have_text("Image and mask grids differ. Check alignment visually.")
                shifted.get_by_text("Spatial geometry information").click()
                expect(shifted.locator("pre")).to_contain_text("origin, physical corners")
                read(page, "ROI.nii", 1, (-6, 5, 0))
                snapshot(page, "manual-overlay-warning")
                page.locator("#manual-background").select_option(label="T1.nii")
                ready(page, "T1.nii")
                expect(layer_panel(page, "ROI.nii").get_by_role("slider")).to_have_value("0.4")
                expect(displayed(page, "ROI.nii (2)").locator(".layer-warning")).to_have_count(0)
                expect(page.locator("#manual-map").locator("option:checked")).to_have_text("Cropped map.nii")
                pick(page, "Add mask / segmentation…")
                expect(page.locator("#file-status")).to_be_empty()
                with page.expect_response(lambda response: response.url.endswith("/api/open/segmentation")) as duplicate:
                    pick(page, "Add mask / segmentation…")
                assert duplicate.value.ok
                expect(page.locator("#manual-mask-options input")).to_have_count(3)

                pick(page, "Add mask / segmentation…")
                for name in ("Header roundoff.nii", "Empty mask.nii", "Single region 255.nii", "Exact labels.nii"):
                    expect(displayed(page, name).locator(".layer-warning")).to_have_count(0)
                expect(layer_panel(page, "Empty mask.nii")).to_contain_text("Empty mask")
                expect(displayed(page, "Single region 255.nii").locator(".color-trigger")).to_contain_text("Solid color")
                read(page, "Single region 255.nii", 255, (5, 5, 0))
                read(page, "Exact labels.nii", 2**24, points[0])
                lid = layer_panel(page, "Header roundoff.nii").get_attribute("data-layer")
                headers = {"X-RadiomicsViz-Study": page.locator("body").get_attribute("data-study")}
                geometry = page.request.get(urljoin(page.url, f"/api/files?layer={lid}"), headers=headers).json()
                revision = next(entry["revision"] for entry in geometry["files"] if entry["id"] == lid)
                try:
                    patch_origin(roundoff, before=-11.998, after=-10.0)
                    stale = page.request.get(urljoin(page.url, f"/api/files/{lid}?revision={revision}"), headers=headers)
                    assert stale.status == 409 and "geometry changed" in stale.json()["message"]
                    masks(page, "Header roundoff.nii", False)
                    masks(page, "Header roundoff.nii", True)
                    revised = displayed(page, "Header roundoff.nii")
                    expect(revised.locator(".layer-warning")).to_contain_text("grids differ")
                    read(page, "Header roundoff.nii", 1, (5, 5, 0))
                finally:
                    patch_origin(roundoff, before=-10.0, after=-11.998)
                masks(page, "Header roundoff.nii", False)
                masks(page, "Header roundoff.nii", True)
                expect(displayed(page, "Header roundoff.nii").locator(".layer-warning")).to_have_count(0)
                page.get_by_role("button", name="Hide sidebar").click()
                footer(page)
                page.set_viewport_size({"width": 760, "height": 760})
                footer(page)
                page.set_viewport_size({"width": 390, "height": 760})
                footer(page, narrow=True)
                snapshot(page, "manual-narrow-footer")
                page.set_viewport_size({"width": 1200, "height": 900})
                page.get_by_role("button", name="Show sidebar").click()
                for diagnostic in ("Quantitative map", "disjoint physical extents", "Unsupported labels"):
                    pick(page, "Add mask / segmentation…")
                    expect(page.locator("#file-status")).to_contain_text(diagnostic)
                expect(page.locator("#image-name")).to_have_text("T1.nii")
                print("Background history, duplicate names, cancellation and deduplication. Crop, shift, small header drift, stale geometry, disjoint and invalid labels.", flush=True)

                pick(page, "Open background image…")
                ready(page, "Outside origin.nii")
                center = page.locator("#position").text_content()
                assert center.startswith("Position (RAS mm)  "), center
                page.locator("#world-go").click()
                expect(page.locator("#world-status")).to_contain_text("outside")
                expect(page.locator("#position")).to_have_text(center)
                # The message has the position's line until the crosshair moves.
                expect(page.locator("#position")).to_be_hidden()
                # A key over the upper left slice moves it.
                page.locator("#gl").focus()
                image = page.locator("#gl").bounding_box()
                page.mouse.move(image["x"] + image["width"] * 0.25, image["y"] + image["height"] * 0.25)
                page.keyboard.press("ArrowUp")
                expect(page.locator("#world-status")).to_be_empty()
                expect(page.locator("#position")).to_be_visible()
                expect(page.locator("#position")).not_to_have_text(center)
                page.keyboard.press("ArrowDown")
                expect(page.locator("#position")).to_have_text(center)
                pick(page, "Open background image…")
                ready(page, "Cine.nii")
                pick(page, "Add mask / segmentation…")
                temporal = layer_panel(page, "Cine labels.nii")
                temporal.get_by_role("button", name="Confirm same-order frames").click()
                displayed(page, "Cine labels.nii")
                footer(page)
                expect(page.locator("#results-sidebar #frame-index")).to_be_visible()
                temporal.locator(".color-trigger").click()
                expect(temporal.get_by_role("button", name="By label · Atlas", exact=True)).to_be_visible()
                page.keyboard.press("Escape")
                read(page, "Cine labels.nii", 2, points[0])
                first_frame = sample(page, [points[0]])
                page.locator("#frame-index").fill("1")
                expect(page.locator("#readout")).to_contain_text("Cine labels.nii  |  Label: 17")
                assert sample(page, [points[0]]) != first_frame
                page.locator("#frame-index").fill("2")
                expect(page.locator("#readout")).to_contain_text("Cine labels.nii  |  Label: 2")
                assert sample(page, [points[0]]) == first_frame
                pick(page, "Clear workspace")
                expect(page.locator("#manual-background option")).to_have_count(1)
                expect(page.locator("#readout")).to_be_empty()
                # The new page does not react to a click before its scripts are there.
                page.wait_for_load_state()
                pick(page, "Open background image…")
                ready(page, "Cine.nii")
                expect(page.locator("#manual-mask-options input")).to_have_count(0)
                expect(page.locator("#manual-map option")).to_have_count(1)
                print("Out-of-volume navigation, bounded 4D label colors, and cleared file history and frame confirmations.", flush=True)
            with viewer_process(command, work) as url, page_at(browser, url) as fresh:
                expect(fresh.locator("#manual-background option")).to_have_count(1)
                expect(fresh.locator("#manual-mask-options input")).to_have_count(0)
                expect(fresh.locator("#manual-map option")).to_have_count(1)
        finally:
            browser.close()
        assert snapshot_tree(source) == before


if __name__ == "__main__":
    check(installed(sys.argv[1]))
