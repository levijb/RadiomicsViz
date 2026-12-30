"""Probe screen-space crosshairs, toolbar feedback, and displayed voxel values on the installed wheel."""

import base64
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, viewer_process
from fixtures import snapshot_tree
from manual_workspace import SHAPE, displayed, footer, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER


def set_world(page, point):
    for axis, value in zip("ras", point):
        page.locator(f"#world-{axis}").fill(str(value))
    page.locator("#world-go").click()
    expect(page.locator("#position")).to_contain_text(", ".join(map(str, point)))


def profiles(page, *, legacy=False):
    image = base64.b64encode(page.locator("#gl").screenshot()).decode("ascii")
    return page.evaluate("""async ([png, legacy]) => {
      const nv = window.nativeAcceptanceViewer;
      const picture = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
      const copy = document.createElement("canvas");
      copy.width = picture.width;
      copy.height = picture.height;
      const ctx = copy.getContext("2d");
      ctx.drawImage(picture, 0, 0);
      // Playwright encloses the fractional element bounds in whole CSS pixels.
      // Those extra screenshot rows and columns are padding, not canvas scaling.
      const rect = nv.canvas.getBoundingClientRect();
      const scaleX = rect.width * devicePixelRatio / nv.canvas.width;
      const scaleY = rect.height * devicePixelRatio / nv.canvas.height;
      const leftPad = (rect.left + scrollX - Math.floor(rect.left + scrollX)) * devicePixelRatio;
      const topPad = (rect.top + scrollY - Math.floor(rect.top + scrollY)) * devicePixelRatio;
      const pixel = (x, y) => [...ctx.getImageData(x, y, 1, 1).data].slice(0, 3);
      const red = ([r, g, b]) => legacy ? r > g + 12 && r > b + 12 : r === 191 && g === 0 && b === 0;
      const thickness = Math.max(1, Math.round(nv.canvas.width / nv.canvas.clientWidth));
      return [nv.sliceTypeAxial, nv.sliceTypeCoronal, nv.sliceTypeSagittal].map(plane => {
        const {pos, tileIndex} = nv.frac2canvasPosWithTile(nv.scene.crosshairPos, plane);
        const tile = nv.screenSlices[tileIndex];
        const [l, t, w, h] = tile.leftTopWidthHeight;
        const left = leftPad + Math.min(l, l + w) * scaleX, top = topPad + t * scaleY;
        const [x, y] = [Math.floor(leftPad + pos[0] * scaleX), Math.floor(topPad + pos[1] * scaleY)];
        const radius = Math.max(5, thickness * 3);
        function trace(vertical) {
          const at = vertical ? y : x;
          const start = vertical ? top : left;
          const length = vertical ? h * scaleY : Math.abs(w) * scaleX;
          const points = legacy ? [.15, .35, .65, .85].map(ratio => Math.floor(start + ratio * length))
            : Array.from({length: Math.floor(length * .8)}, (_, i) => Math.ceil(start + length * .1) + i);
          return points.filter(along => Math.abs(along - at) > radius * 2).map(along => {
            const pixels = Array.from({length: radius * 2 + 1}, (_, i) => vertical
              ? pixel(x + i - radius, along) : pixel(along, y + i - radius));
            const hits = pixels.flatMap((color, i) => red(color) ? [i - radius] : []);
            return [hits.length, hits[0] ?? 0];
          });
        }
        return {plane, thickness, vertical: trace(true), horizontal: trace(false), center: pixel(x, y)};
      });
    }""", [image, legacy])


def assert_crosshairs(page, visible):
    for tile in profiles(page):
        width = tile["thickness"] if visible else 0
        for axis in ("vertical", "horizontal"):
            samples = tile[axis]
            assert len(samples) > 80
            assert {count for count, _ in samples} == {width}, (tile["plane"], axis, width, samples[::30])
            assert len({offset for _, offset in samples}) == 1
            if visible:
                assert abs(samples[0][1] + (width - 1) / 2) <= 1, samples[0]
        assert (tile["center"] == [191, 0, 0]) == visible, tile["center"]


def image_fixture(data):
    # Bright, dark, and intermediate gradients with exact integer landmarks.
    x, y, z = np.indices(SHAPE)
    units = np.rint(18 + 62 * np.exp(-((x - 12)**2 + (y - 12)**2 + (z - 12)**2) / 130)
                     + x * 1.8 - y * .6).astype(np.int16)
    units[12, 12, 12] = 87
    base = volume(data, "T1.nii.gz", units)
    flair = volume(data, "FLAIR_" + "long_synthetic_background_" * 3 + "volume.nii.gz", units + 12)
    roi = volume(data, "Left-Thalamus.nii.gz", ((x - 12)**2 + (y - 12)**2 + (z - 12)**2 < 15).astype(np.uint8))
    segmentation = np.where((x - 12)**2 + (y - 12)**2 + (z - 12)**2 < 10, 10, 0).astype(np.uint16)
    segmentation[4:8, 12:16, 9:16] = 7
    labels = volume(data, "Segmentation.nii.gz", segmentation)
    scalar = volume(data, "original_firstorder_Mean.nii.gz", np.linspace(-7.5, 90, units.size, dtype=np.float32)
                    .reshape(units.shape))
    oversized = data / "Oversized synthetic header.nii.gz"
    header = nib.Nifti1Header()
    header.set_data_shape((4000, 4000, 4000))
    header.set_data_dtype(np.uint8)
    header["vox_offset"] = 352
    with gzip.open(oversized, "wb") as stream:
        stream.write(header.binaryblock + bytes(4))
    assert oversized.stat().st_size < 256
    return base, flair, roi, labels, scalar, oversized


def check(python):
    with tempfile.TemporaryDirectory(prefix="rvz-display-polish-") as temp, sync_playwright() as pw:
        work = Path(temp)
        data = work / "synthetic"
        base, flair, roi, labels, scalar, oversized = image_fixture(data)
        before = snapshot_tree(data)
        choices, release = work / "choices.json", work / "release-picker"
        choices.write_text(json.dumps({"image": [[base], {"release": release, "paths": [oversized]}, [oversized], [flair], [oversized]],
                                       "segmentation": [[roi, labels]], "map": [[scalar]]}, default=str), encoding="utf-8")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            with viewer_process([python, "-I", "-c", PICKER_DRIVER, choices, work / "calls"], work) as url, page_at(browser, url) as page:
                canvas_status = page.locator("#canvas-status")
                expect(canvas_status).to_have_text("Drop a file here, or click File to begin.")
                idle_size = float(canvas_status.evaluate("node => getComputedStyle(node).fontSize").removesuffix("px"))
                assert idle_size == 13
                pending = []
                page.route("**/api/files/*", lambda route: pending.append(route), times=1)
                with page.expect_request("**/api/files/*"):
                    pick(page, "Open background image…")
                expect(canvas_status).to_be_visible()
                expect(canvas_status).to_have_text("Loading…")
                expect(canvas_status).to_have_css("font-size", f"{4 * idle_size:g}px")
                expect(page.locator("#loading-status")).to_have_text("Loading…")
                snapshot(page, "display-enlarged-loading")
                pending.pop().continue_()
                ready(page, base.name)
                expect(canvas_status).to_be_hidden()
                expect(page.locator("#loading-status")).to_be_empty()
                view = page.locator("#background-readout")
                set_world(page, (0, 0, 0))
                expect(view).to_have_text("T1.nii.gz  |  Voxel intensity: 87")
                check = page.locator("#results-crosshairs")
                assert_crosshairs(page, False)
                check.check()
                assert_crosshairs(page, True)
                page.locator("#results-zoom").fill("1.55")
                set_world(page, (2, -2, 1))
                assert_crosshairs(page, True)
                separator = page.get_by_role("separator", name="Resize sidebar")
                separator.press("End")
                expect(separator).to_have_attribute("aria-valuenow", "560")
                assert_crosshairs(page, True)
                with page_at(browser, url, device_scale_factor=2) as scaled:
                    ready(scaled, base.name)
                    scaled.locator("#results-zoom").fill("1.55")
                    set_world(scaled, (2, -2, 1))
                    scaled.locator("#results-crosshairs").check()
                    scaled.wait_for_function("""() => {
                      const canvas = document.querySelector("#gl");
                      return devicePixelRatio === 2 && canvas.width === canvas.clientWidth * 2;
                    }""")
                    assert_crosshairs(scaled, True)
                    scaled.locator("#results-crosshairs").uncheck()
                    assert_crosshairs(scaled, False)
                    scaled.locator("#results-crosshairs").check()
                    assert_crosshairs(scaled, True)
                separator.dblclick(position={"x": 4, "y": 70})
                expect(separator).to_have_attribute("aria-valuenow", "280")
                page.locator("#results-zoom").fill("1")
                set_world(page, (0, 0, 0))
                assert_crosshairs(page, True)

                status = page.locator("#file-status")
                title = page.locator("header h1").bounding_box()
                pick(page, "Open background image…")
                expect(status).to_have_text("Select a file/folder in file explorer")
                assert status.evaluate("element => !element.getAnimations().length && !element.dataset.severity")
                expect(canvas_status).to_be_hidden()
                release.touch()
                expect(status).to_contain_text("volume header exceeds the package safety limit")
                assert status.bounding_box()["x"] >= title["x"] + title["width"]
                expect(status).to_have_attribute("data-severity", "error")
                expect(status).to_have_css("color", "rgb(255, 85, 94)")
                snapshot(page, "display-oversized-notification")
                page.wait_for_function("() => !document.querySelector('#file-status').getAnimations().length")
                expect(status).to_contain_text("volume header exceeds the package safety limit")
                expect(status).not_to_have_css("color", "rgb(255, 85, 94)")
                expect(page.locator("#image-name")).to_have_text(base.name)
                expect(view).to_have_text("T1.nii.gz  |  Voxel intensity: 87")

                page.emulate_media(reduced_motion="reduce")
                with page.expect_response("**/api/open/image") as failure:
                    pick(page, "Open background image…")
                assert failure.value.status == 422
                expect(status).to_have_css("color", "rgb(255, 115, 122)")
                assert status.evaluate("element => !element.getAnimations().length")
                expect(page.locator("#image-name")).to_have_text(base.name)
                expect(view).to_have_text("T1.nii.gz  |  Voxel intensity: 87")

                pick(page, "Open background image…")
                ready(page, flair.name)
                set_world(page, (0, 0, 0))
                expect(page.locator("#image-name")).to_have_attribute("title", flair.name)
                expect(view).to_have_text(f"{flair.name}  |  Voxel intensity: 99")
                pick(page, "Open background image…")
                expect(status).to_contain_text("volume header exceeds the package safety limit")
                expect(status).to_be_visible()
                expect(page.locator("#image-name")).to_have_text(flair.name)
                expect(view).to_have_text(f"{flair.name}  |  Voxel intensity: 99")
                # The notice has the header's room beside the title. The background's line is under the image.
                notice = status.bounding_box()
                title = page.locator(".topbar h1").bounding_box()
                assert title["x"] + title["width"] <= notice["x"]
                assert notice["x"] + notice["width"] <= page.viewport_size["width"]
                assert view.bounding_box()["y"] > page.locator("#gl").bounding_box()["y"] + 100
                page.locator("#manual-background").select_option(label=base.name)
                ready(page, base.name)
                set_world(page, (0, 0, 0))
                expect(view).to_have_text("T1.nii.gz  |  Voxel intensity: 87")
                pick(page, "Add mask / segmentation…")
                for name in (roi.name, labels.name):
                    displayed(page, name)
                pick(page, "Add file…")
                displayed(page, scalar.name)
                readout = page.locator("#readout")
                expect(readout).to_contain_text(f"{roi.name}  |  Label: 1")
                expect(readout).to_contain_text(f"{labels.name}  |  Label: 10")
                expect(readout).to_contain_text(f"{scalar.name}  |  Voxel value: 41.25")
                footer(page)
                check.check()
                assert_crosshairs(page, True)
                snapshot(page, "display-full-viewer")
                if directory := os.environ.get("RVZ_MANUAL_SCREENSHOTS"):
                    xy = page.evaluate("""() => {
                      const nv = window.nativeAcceptanceViewer;
                      const {pos} = nv.frac2canvasPosWithTile(nv.scene.crosshairPos, nv.sliceTypeAxial);
                      const rect = nv.canvas.getBoundingClientRect();
                      return [rect.left + pos[0] * rect.width / nv.canvas.width,
                              rect.top + pos[1] * rect.height / nv.canvas.height];
                    }""")
                    page.screenshot(path=Path(directory) / "display-crosshair-closeup.png",
                                    clip=dict(x=round(xy[0])-64, y=round(xy[1])-64, width=128, height=128))
                    # Show the background and two distinct overlay quantities together in the footer capture.
                    page.set_viewport_size({"width": 1840, "height": 900})
                    mask_visibility = displayed(page, roi.name).get_by_role("checkbox", name="Show layer")
                    mask_visibility.uncheck()
                    expect(readout).not_to_contain_text(roi.name)
                    page.locator(".results-status").screenshot(path=Path(directory) / "display-footer.png")
                    mask_visibility.check()
                    page.set_viewport_size({"width": 1200, "height": 900})
                fixed = page.locator("#gl").bounding_box()
                set_world(page, (3, -2, 0))
                assert page.locator("#gl").bounding_box() == fixed
                page.set_viewport_size({"width": 390, "height": 760})
                page.get_by_role("button", name="Hide sidebar").click()
                footer(page, narrow=True)
        finally:
            browser.close()
        assert snapshot_tree(data) == before
        print("#BF0000 one-CSS-pixel crosshairs covered all three axes at two positions, zoom levels, "
              "sidebar widths and two browser scales. Verified transient and reduced-motion notices, "
              "oversized-header rejection, background rollback and exact 87, 99, 1, 10 and 41.25 readouts.")


if __name__ == "__main__":
    check(installed(sys.argv[1]))
