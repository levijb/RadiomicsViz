"""Exercise the installed results viewer with a generated two-contrast volume."""

import base64
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import numpy as np
import SimpleITK as sitk
from playwright.sync_api import expect, sync_playwright

from browser import click_world, page_at, server
from fixtures import snapshot_tree, write_csv, write_json, write_volume
from manual_workspace import footer
from zone_click import assert_selected, setup
from zone_fixtures import FEATURE, RAS_DIRECTION, fingerprint, indexed


def phantom(root):
    fixture = indexed(root)
    geometry = {"spacing": (1.1, 1.4, 1.6), "origin": (24.0, -13.0, -8.0), "direction": RAS_DIRECTION}
    z, y, x = np.ogrid[-1:1:72j, -1:1:96j, -1:1:80j]
    radius = np.sqrt((x / 0.78) ** 2 + (y / 0.9) ** 2 + (z / 0.82) ** 2)
    folds = 0.025 * np.cos(29 * x + 6 * np.sin(11 * y)) * np.sin(20 * z + 5 * y)
    cortex = (radius < 0.91 + folds) & (radius > 0.76 + folds)
    white = radius <= 0.76 + folds
    ventricles = ((abs(x) - 0.13) / 0.09) ** 2 + ((y - 0.06) / 0.32) ** 2 + (z / 0.24) ** 2 < 1
    lesion = ((x - 0.31) / 0.17) ** 2 + ((y + 0.16) / 0.21) ** 2 + ((z - 0.18) / 0.18) ** 2
    zones = np.where(lesion <= 0.44, 2, np.where(lesion <= 1, 1, 0)).astype(np.uint8)
    roi = (zones > 0).astype(np.uint8)
    texture = 4 * np.sin(24 * x + 8 * y) * np.cos(21 * z - 7 * y)
    t1 = np.select([ventricles, white, cortex, radius < 0.95, radius < 0.98, radius < 1.02],
                   [32, 156 + texture, 114 + texture, 61, 19, 90]).astype(np.int16)
    flair = np.select([zones > 0, ventricles, white, cortex, radius < 0.98, radius < 1.02],
                      [210 + texture, 20, 91 + texture, 124 + texture, 26, 53]).astype(np.int16)

    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    region = spec["regions"][1]
    volumes = {"t1": t1, "flair": flair, "zones": zones}
    for layer in region["artifacts"]:
        if layer["id"] in volumes:
            path = write_volume(root / layer["path"], volumes[layer["id"]], **geometry)
            layer["producer_fingerprint"] = fingerprint(path)
    path = write_volume(root / "maps/roi.nii.gz", roi, **geometry)
    region["artifacts"].append({
        "id": "roi", "name": "ROI", "role": "mask", "space": "native", "frames": 1,
        "sources": ["t1", "flair"], "path": path.relative_to(root).as_posix(),
        "producer_fingerprint": fingerprint(path),
    })
    spec["regions"] = [region]
    write_json(fixture.source, spec)

    main, other, peripheral, _ = fixture.rows()
    measurements = {modality: str(np.mean(image[zones == 2])) for modality, image in (("T1", t1), ("FLAIR", flair))}
    write_csv(fixture.table, [
        {**main, FEATURE: measurements["T1"]},
        {**other, "zone_status": "complete", "error": "", FEATURE: measurements["FLAIR"]},
        {**peripheral, FEATURE: str(np.mean(t1[zones == 1]))},
    ])
    interior = np.argwhere(zones == 2)
    ijk = tuple(int(v) for v in interior[np.argmin(np.linalg.norm(interior - interior.mean(axis=0), axis=1))][::-1])
    lps = sitk.ReadImage(str(path)).TransformIndexToPhysicalPoint(ijk)
    return fixture, (-lps[0], -lps[1], lps[2]), measurements


def lit_pixel_fraction(page, png):
    return page.evaluate("""async data => {
      const image = new Image();
      image.src = 'data:image/png;base64,' + data;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext('2d');
      context.drawImage(image, 0, 0);
      const pixels = context.getImageData(0, 0, image.width, image.height).data;
      let lit = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        if (pixels[i] > 20 || pixels[i+1] > 20 || pixels[i+2] > 20) ++lit;
      }
      return lit / (pixels.length / 4);
    }""", base64.b64encode(png).decode("ascii"))


def check_viewer(exe, screenshot):
    with tempfile.TemporaryDirectory(prefix="rvz-results-view-") as temp, sync_playwright() as runtime:
        work = Path(temp)
        fixture, world, measurements = phantom(work / "phantom")
        before = snapshot_tree(fixture.source.parent)
        browser = runtime.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url) as page:
                setup(page, fixture)
                canvas = page.locator("#gl")
                expect(page.locator("#results-multi")).to_have_attribute("aria-pressed", "true")
                assert page.evaluate("""() => {
                  const nv = window.nativeAcceptanceViewer;
                  return [nv.sliceTypeAxial, nv.sliceTypeCoronal, nv.sliceTypeSagittal].every(
                    plane => nv.screenSlices.some(tile => tile.axCorSag === plane));
                }""")
                bounds = canvas.bounding_box()
                assert bounds["height"] > 0.85 * page.viewport_size["height"], bounds
                sidebar = page.locator("#results-sidebar-toggle")
                sidebar.click()
                expect(sidebar).to_have_attribute("aria-expanded", "false")
                assert canvas.bounding_box()["width"] > bounds["width"]
                sidebar.click()
                expect(sidebar).to_have_attribute("aria-expanded", "true")
                footer(page)
                for axis, value in zip("ras", world):
                    page.locator(f"#world-{axis}").fill(str(value))
                page.locator("#world-go").click()
                expect(page.locator("#world-status")).to_be_empty()
                expect(page.locator("#readout")).to_contain_text("Fixed k2  |  Label: 2")

                run = page.request.get(urljoin(page.url, "/api/results")).json()
                region, = run["regions"]
                artifacts = {layer["name"]: layer for layer in region["layers"]}
                missing_flair = f"**/api/results/{region['id']}/layer/{artifacts['FLAIR']['id']}?*"
                background = page.locator("#background-readout")
                image_name = page.locator("#image-name")
                images = page.locator("#results-image")
                original = background.text_content()
                page.route(missing_flair, lambda route: route.fulfill(
                    status=422, json={"message": "Synthetic replacement image could not be read."}))
                images.select_option(label="FLAIR")
                expect(page.locator("#results-message")).to_have_text("Synthetic replacement image could not be read.")
                expect(images.locator("option:checked")).to_have_text("T1")
                expect(image_name).to_have_text(artifacts["T1"]["filename"])
                expect(background).to_have_text(original)
                page.unroute(missing_flair)
                images.select_option(label="FLAIR")
                expect(image_name).to_have_text(artifacts["FLAIR"]["filename"])
                click_world(page, world)
                flair = sitk.ReadImage(str(next(fixture.source.parent.rglob(artifacts["FLAIR"]["filename"]))))
                expected = flair.GetPixel(flair.TransformPhysicalPointToIndex((-world[0], -world[1], world[2])))
                expect(background).to_have_text(f"{artifacts['FLAIR']['filename']}  |  Voxel intensity: {expected}")
                images.select_option(label="T1")
                expect(image_name).to_have_text(artifacts["T1"]["filename"])

                for modality, measurement in measurements.items():
                    page.locator("#zone-modality").select_option(modality)
                    for plane in ("Axial", "Coronal", "Sagittal"):
                        with page.expect_response(lambda response: "/zone?" in response.url) as clicked:
                            click_world(page, world, plane)
                        assert clicked.value.ok
                        expect(page.locator("#readout")).to_contain_text("Fixed k2  |  Label: 2")
                        expect(page.locator("#position")).to_contain_text(", ".join(f"{v:.3f}".rstrip("0").rstrip(".") for v in world))
                        assert_selected(page, zone="1", name="central_habitat", label=2, modality=modality,
                                        status="Complete", reason="", value=measurement)
                    print(f"Synthetic axial, coronal, sagittal: label 2, zone 1, {modality} Mean {measurement}.")

                page.locator("#results-crosshairs").uncheck()
                assert page.evaluate("() => !window.nativeAcceptanceViewer.opts.show3Dcrosshair")
                page.locator("#results-crosshairs").check()

                overlay = page.locator('[data-results-layer="overlay"]')
                original = canvas.screenshot()
                overlay.locator(".color-trigger").click()
                overlay.get_by_role("button", name="Solid color · Cyan", exact=True).click()
                assert canvas.screenshot() != original
                click_world(page, world)
                assert_selected(page, zone="1", name="central_habitat", label=2, modality=modality,
                                status="Complete", reason="", value=measurement)
                overlay.locator(".color-trigger").click()
                overlay.get_by_role("button", name="By label · Atlas", exact=True).click()
                overlay.locator("[data-visible]").uncheck()
                assert canvas.screenshot() != original
                overlay.locator("[data-visible]").check()

                opacity = page.get_by_role("slider", name="ROI mask opacity")
                opacity.fill("0")
                transparent = canvas.screenshot()
                opacity.fill("1")
                assert canvas.screenshot() != transparent, "Changing ROI mask opacity did not change the canvas pixels."
                opacity.fill("0.3")

                page.locator("#results-3d").click()
                expect(page.locator("#results-3d")).to_have_attribute("aria-pressed", "true")
                assert page.evaluate("""() => {
                  const nv = window.nativeAcceptanceViewer;
                  return nv.screenSlices.some(tile => tile.axCorSag === nv.sliceTypeRender);
                }""")
                rendered = canvas.screenshot()
                assert lit_pixel_fraction(page, rendered) > 0.01, "The 3D canvas contained no rendered volume."
                page.get_by_role("button", name="Zoom in").click()
                expect(page.locator("#results-zoom-value")).to_have_text("1.10×")
                assert canvas.screenshot() != rendered
                page.get_by_role("button", name="Zoom out").click()
                page.locator("#results-multi").click()

                expect(page.get_by_text("Files and recorded QC")).to_be_visible()
                page.locator("#results-sidebar").evaluate("sidebar => { sidebar.scrollTop = 0; }")
                page.mouse.move(page.viewport_size["width"] - 4, 5)
                page.screenshot(path=screenshot)
                print("Viewport, sidebar, crosshairs, color, visibility, ROI opacity, 3D rendering, and zoom verified.")
        finally:
            browser.close()
        assert snapshot_tree(fixture.source.parent) == before


if __name__ == "__main__":
    check_viewer(*(Path(arg).resolve() for arg in sys.argv[1:]))
