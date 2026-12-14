"""Drive the installed manual workspace and sample its displayed pixels in Chromium."""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, observe_renderer, page_at, viewer_process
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


def confirm(page, name, text="Grids match."):
    panel = layer_panel(page, name)
    expect(panel.locator(".manual-relationship")).to_contain_text(text)
    panel.get_by_role("button", name="Confirm aligned space").click()
    return panel


def masks(page, name, enabled):
    menu = page.locator("#manual-masks")
    if not menu.get_attribute("open") == "":
        menu.locator("summary").click()
    label = menu.get_by_role("checkbox", name=name, exact=True)
    label.set_checked(enabled)
    menu.locator("summary").click()


def read(page, name, value, world):
    click_world(page, world)
    expect(page.locator("#readout")).to_contain_text(f"{name}  {value}")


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
                page.get_by_role("button", name="Browse for background").click()
                ready(page, "T1.nii")
                for axis in "ras":
                    expect(page.locator("#world-" + axis)).to_have_value("0")
                expect(page.locator("#readout")).to_contain_text("0, 0, 0")
                r = page.locator("#world-r")
                r.fill("3")
                page.locator("#world-go").click()
                expect(page.locator("#readout")).to_contain_text("3, 0, 0")
                r.fill("-2.5")
                r.press("Enter")
                expect(page.locator("#readout")).to_contain_text("-2.5, 0, 0")
                r.fill("")
                r.press("Enter")
                expect(page.locator("#world-status")).to_contain_text("Enter all three")
                expect(page.locator("#readout")).to_contain_text("-2.5, 0, 0")
                r.press("e")
                r.press("Enter")
                expect(page.locator("#world-status")).to_contain_text("valid numbers")
                r.fill("0")
                page.locator("#world-go").click()
                print("RAS: zero fields, R alone, signed decimal, blank and invalid input.", flush=True)

                baseline = sample(page, [*points, (-9, -5, 0)])
                page.get_by_role("button", name="Browse for mask or segmentation").click()
                for name in ("ROI.nii", "ROI.nii (2)", "Sparse segmentation.nii"):
                    panel = confirm(page, name)
                    expect(panel.locator(".manual-relationship")).to_have_text("Showing " + name)
                read(page, "ROI.nii", 1, (0, 5, 0))
                expect(page.locator("#readout")).to_contain_text("ROI.nii (2)  1")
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
                snapshot(page, "manual-two-masks")
                masks(page, "Sparse segmentation.nii", True)
                sparse = layer_panel(page, "Sparse segmentation.nii")
                expect(sparse.locator(".color-menu summary")).to_contain_text("By label · Atlas")
                for world, value in zip(points, (2, 17, 1001)):
                    read(page, "Sparse segmentation.nii", value, world)
                original = sample(page, [*points, (-9, -5, 0)])
                assert len({tuple(pixel) for pixel in original[:3]}) == 3 and original[3] == baseline[3], original
                menu = sparse.locator(".color-menu summary")
                menu.press("ArrowDown")
                expect(sparse.locator(".color-options canvas").first).to_be_visible()
                sparse.locator(".color-options").evaluate("list => list.scrollIntoView({block: 'center'})")
                snapshot(page, "manual-color-previews")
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
                masks(page, "Sparse segmentation.nii", False)
                print("Two simultaneous masks, independent opacity, categorical pixels, previews, zero transparency and exact original IDs.", flush=True)

                page.get_by_role("button", name="Browse for quantitative map").click()
                crop = confirm(page, "Cropped map.nii", "dimensions")
                expect(crop.locator(".manual-relationship")).to_contain_text("Showing")
                read(page, "Cropped map.nii", 41.25, (4, 0, 0))
                read(page, "Cropped map.nii", -7.5, (-4, 0, 0))
                expect(page.locator("#readout")).not_to_contain_text("recorded")
                page.get_by_role("button", name="Browse for quantitative map").click()
                integer = confirm(page, "Integer map.nii", "physical corners")
                expect(integer.locator(".color-menu summary")).to_contain_text("Viridis")
                read(page, "Integer map.nii", 82, (4, 0, 0))
                assert len({tuple(color) for color in sample(page, [(-3, 0, 0), (0, 0, 0), (3, 0, 0)])}) == 3
                integer.locator(".color-menu summary").click()
                expect(integer.get_by_role("button", name="Plasma", exact=True).locator("canvas")).to_be_visible()
                integer.locator(".color-options").evaluate("list => list.scrollIntoView({block: 'center'})")
                snapshot(page, "manual-quantitative-preview")
                integer.locator(".color-menu summary").press("Escape")
                page.locator("#manual-map").select_option(label="Cropped map.nii")
                expect(crop.locator(".manual-relationship")).to_contain_text("Showing")

                pick(page, "Open background image…")
                ready(page, "FLAIR.nii")
                expect(page.locator("#readout")).to_contain_text("4, 0, 0")
                masks(page, "ROI.nii", True)
                expect(layer_panel(page, "ROI.nii").locator(".manual-relationship")).to_contain_text("origin")
                confirm(page, "ROI.nii", "Overlapping grids differ")
                page.locator("#manual-background").select_option(label="T1.nii")
                ready(page, "T1.nii")
                expect(layer_panel(page, "ROI.nii").get_by_role("slider")).to_have_value("0.4")
                expect(layer_panel(page, "ROI.nii (2)").locator(".manual-relationship")).to_contain_text("Showing")
                expect(page.locator("#manual-map").locator("option:checked")).to_have_text("Cropped map.nii")
                pick(page, "Add mask / segmentation…")
                expect(page.locator("#file-status")).to_be_empty()
                with page.expect_response(lambda response: response.url.endswith("/api/open/segmentation")) as duplicate:
                    pick(page, "Add mask / segmentation…")
                assert duplicate.value.ok
                expect(page.locator("#manual-mask-options input")).to_have_count(3)

                pick(page, "Add mask / segmentation…")
                for name in ("Header roundoff.nii", "Empty mask.nii", "Single region 255.nii", "Exact labels.nii"):
                    panel = confirm(page, name)
                    expect(panel.locator(".manual-relationship")).to_contain_text("Showing")
                expect(layer_panel(page, "Empty mask.nii")).to_contain_text("Empty mask")
                expect(layer_panel(page, "Single region 255.nii").locator(".color-menu summary")).to_contain_text("Solid color")
                read(page, "Single region 255.nii", 255, (5, 5, 0))
                read(page, "Exact labels.nii", 2**24, points[0])
                try:
                    patch_origin(roundoff, before=-11.998, after=-10.0)
                    masks(page, "Header roundoff.nii", False)
                    masks(page, "Header roundoff.nii", True)
                    expect(layer_panel(page, "Header roundoff.nii").locator("[data-confirm-space]")).to_be_visible()
                    expect(layer_panel(page, "Header roundoff.nii")).to_contain_text("origin")
                finally:
                    patch_origin(roundoff, before=-10.0, after=-11.998)
                for diagnostic in ("Quantitative map", "disjoint physical extents", "Unsupported labels"):
                    pick(page, "Add mask / segmentation…")
                    expect(page.locator("#file-status")).to_contain_text(diagnostic)
                expect(page.locator("#image-name")).to_have_text("T1.nii")
                print("History, distinct approvals, same names, cancel and deduplication. Crop, shift, small corner drift, same-stat edit, disjoint and invalid labels.", flush=True)

                pick(page, "Open background image…")
                ready(page, "Outside origin.nii")
                center = page.locator("#readout").text_content()
                page.locator("#world-go").click()
                expect(page.locator("#world-status")).to_contain_text("outside")
                expect(page.locator("#readout")).to_have_text(center)
                pick(page, "Open background image…")
                ready(page, "Cine.nii")
                pick(page, "Add mask / segmentation…")
                temporal = confirm(page, "Cine labels.nii")
                temporal.get_by_role("button", name="Confirm same-order frames").click()
                expect(temporal.locator(".manual-relationship")).to_contain_text("Showing")
                temporal.locator(".color-menu summary").click()
                expect(temporal.get_by_role("button", name="By label · Atlas", exact=True)).to_be_visible()
                temporal.locator(".color-menu summary").press("Escape")
                read(page, "Cine labels.nii", 2, points[0])
                first_frame = sample(page, [points[0]])
                page.locator("#frame-index").fill("1")
                expect(page.locator("#readout")).to_contain_text("Cine labels.nii  17")
                assert sample(page, [points[0]]) != first_frame
                page.locator("#frame-index").fill("2")
                expect(page.locator("#readout")).to_contain_text("Cine labels.nii  2")
                assert sample(page, [points[0]]) == first_frame
                pick(page, "Clear workspace")
                expect(page.locator("#manual-background option")).to_have_count(1)
                expect(page.locator("#readout")).to_be_empty()
                pick(page, "Open background image…")
                ready(page, "Cine.nii")
                expect(page.locator("#manual-mask-options input")).to_have_count(0)
                expect(page.locator("#manual-map option")).to_have_count(1)
                print("Out-of-volume navigation, bounded 4D label colors, and cleared file history and approvals.", flush=True)
            with viewer_process(command, work) as url, page_at(browser, url) as fresh:
                expect(fresh.locator("#manual-background option")).to_have_count(1)
                expect(fresh.locator("#manual-mask-options input")).to_have_count(0)
                expect(fresh.locator("#manual-map option")).to_have_count(1)
        finally:
            browser.close()
        assert snapshot_tree(source) == before


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
