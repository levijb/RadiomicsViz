"""Prove that indexed refresh drops unverified pixels and cached measurements."""

import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urljoin

import numpy as np
import SimpleITK as sitk
from playwright.sync_api import expect, sync_playwright

from browser import click_world, page_at, server
from results_workspace import lit_pixel_fraction, phantom
from zone_click import assert_selected, setup


@contextmanager
def changed_file(path, fill=None):
    original = path.read_bytes()
    if fill is None:
        path.unlink()
    else:
        image = sitk.ReadImage(str(path))
        replacement = sitk.GetImageFromArray(np.full_like(sitk.GetArrayFromImage(image), fill))
        replacement.CopyInformation(image)
        sitk.WriteImage(replacement, str(path))
    try:
        yield
    finally:
        path.write_bytes(original)


@contextmanager
def hold_response(page, path, *, parameters=None):
    page.evaluate("""({path, parameters}) => {
      const fetch = window.fetch;
      const held = {restore: () => { window.fetch = fetch; }};
      window.heldIntegrityResponse = held;
      window.fetch = async (input, ...options) => {
        const response = await fetch(input, ...options);
        const url = new URL(input, location.href);
        if (url.pathname === path && !held.received
            && Object.entries(parameters).every(([key, value]) => url.searchParams.get(key) === value)) {
          held.received = true;
          held.status = response.status;
          await response.clone().arrayBuffer();
          await new Promise(resolve => { held.release = resolve; });
        }
        return response;
      };
    }""", {"path": path, "parameters": parameters or {}})
    try:
        yield
    finally:
        page.evaluate("""() => {
          const held = window.heldIntegrityResponse;
          held.release?.();
          held.restore();
        }""")


def wait_held(page, status=200):
    page.wait_for_function("() => Boolean(window.heldIntegrityResponse.release)")
    assert page.evaluate("window.heldIntegrityResponse.status") == status


def released(page):
    # Give the fulfilled fetch and its body reader a chance to update the canvas and controls.
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def refresh(page, issue=""):
    button = page.locator("#results-rescan")
    button.click()
    expect(button).to_be_enabled()
    expect(page.locator("#results-message")).to_have_text(issue)


def volume_count(page, count):
    page.wait_for_function("count => window.nativeAcceptanceViewer.volumes.length === count", arg=count)


def no_measurement(page):
    expect(page.locator("#zone-selection")).to_be_hidden()
    expect(page.locator("#zone-result")).to_be_empty()
    expect(page.locator("#zone-chooser")).to_have_value("")


def assert_empty_view(page, *, check_pixels=True):
    volume_count(page, 0)
    canvas = page.locator("#gl")
    go = page.locator("#world-go")
    expect(go).to_be_disabled()
    canvas.click()
    go.evaluate("(button) => button.click()")
    volume_count(page, 0)
    for selector in ("#image-name", "#background-readout", "#readout", "#results-legend"):
        expect(page.locator(selector)).to_be_empty()
    no_measurement(page)
    if check_pixels:
        expect(page.locator("#canvas-status")).to_be_hidden()
        # The sidebar collapse button overlaps the left edge of the canvas.
        bounds = canvas.bounding_box()
        inset = bounds["width"] * 0.1
        pixels = page.screenshot(clip={**bounds, "x": bounds["x"] + inset, "width": bounds["width"] - 2 * inset})
        assert lit_pixel_fraction(page, pixels) == 0


def assert_t1(page, world, mean, *, label=True):
    expect(page.locator("#image-name")).to_have_text("T1.nii.gz")
    volume_count(page, 3 if label else 2)
    expect(page.locator("#world-go")).to_be_enabled()
    for axis, value in zip("ras", world):
        page.locator(f"#world-{axis}").fill(str(value))
    page.locator("#world-go").click()
    readout = page.locator("#readout")
    expect(page.locator("#position")).to_have_text("Position (RAS mm)  33.2, 69, 59.2")
    expect(page.locator("#background-readout")).to_have_text("T1.nii.gz  |  Voxel intensity: 156")
    expect(readout).to_contain_text("ROI  |  Label: 1")
    click_world(page, world)
    if label:
        expect(readout).to_contain_text("Fixed k2  |  Label: 2")
        assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                        status="Complete", reason="", value=mean)
    else:
        expect(readout).not_to_contain_text("Fixed k2")
        expect(page.locator("#results-legend")).to_be_empty()
        no_measurement(page)


def check(page, assets, world, mean):
    images = page.locator("#results-image")
    overlays = page.locator("#results-overlay")
    canvas = page.locator("#gl")
    page.locator("#results-image").select_option(label="T1")
    assert_t1(page, world, mean)
    before = canvas.screenshot()
    assert lit_pixel_fraction(page, before) > 0.2
    data = page.request.get(urljoin(page.url, "/api/results")).json()
    region, = data["regions"]
    paths = {layer["name"]: f"/api/results/{region['id']}/layer/{layer['id']}" for layer in region["layers"]}

    flair_route = f"**{paths['FLAIR']}?*"
    failure = "Synthetic replacement cannot be read."
    page.route(flair_route, lambda route: route.fulfill(status=422, json={"message": failure}))
    images.select_option(label="FLAIR")
    expect(page.locator("#results-message")).to_have_text(failure)
    expect(images.locator("option:checked")).to_have_text("T1")
    assert_t1(page, world, mean)
    assert canvas.screenshot() == before
    page.unroute(flair_route)
    print("Failed FLAIR replacement retained verified T1, ROI, segmentation, pixels and recorded Mean.")

    with hold_response(page, paths["Fixed k2"] + "/zone"):
        click_world(page, world)
        wait_held(page)
        with changed_file(assets["zones"], 0):
            refresh(page, "Fixed k2 — producer integrity mismatch")
            assert_t1(page, world, mean, label=False)
            without_label = canvas.screenshot()
            assert lit_pixel_fraction(page, without_label) > 0.2
            assert without_label != before
    released(page)
    no_measurement(page)
    assert canvas.screenshot() == without_label
    refresh(page)
    assert_t1(page, world, mean)
    with changed_file(assets["zones"]):
        refresh(page, "Fixed k2 — missing")
        assert_t1(page, world, mean, label=False)
    refresh(page)
    assert_t1(page, world, mean)
    print("Mismatched and missing segmentation each cleared pixels, label readouts and measurements. A delayed zone response stayed cleared.")

    with changed_file(assets["roi"]):
        refresh(page, "ROI — missing")
        volume_count(page, 2)
        click_world(page, world)
        expect(page.locator("#background-readout")).to_contain_text("Voxel intensity: 156")
        expect(page.locator("#readout")).not_to_contain_text("ROI  |  Label:")
        expect(page.locator("#readout")).to_contain_text("Fixed k2  |  Label: 2")
        assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                        status="Complete", reason="", value=mean)
    refresh(page)
    assert_t1(page, world, mean)
    print("Missing ROI cleared that layer while T1 and the Fixed k2 measurement stayed usable.")

    # The server authorized the T1 bytes, then the file changed before the paired requests.
    with hold_response(page, paths["T1"]):
        page.locator("#results-rescan").click()
        wait_held(page)
        assert_empty_view(page, check_pixels=False)
        with changed_file(assets["t1"], 777):
            page.evaluate("window.heldIntegrityResponse.release()")
            expect(page.locator("#results-rescan")).to_be_enabled()
            expect(page.locator("#results-message")).to_have_text("T1 — source integrity mismatch")
            assert_empty_view(page)
            refresh(page, "T1 — source integrity mismatch")
            assert_empty_view(page)
            images.select_option(label="None")
            volume_count(page, 1)
            click_world(page, world)
            expect(page.locator("#background-readout")).to_be_empty()
            expect(page.locator("#readout")).to_contain_text("Fixed k2  |  Label: 2")
            images.select_option(label="FLAIR")
            expect(page.locator("#image-name")).to_have_text("FLAIR.nii.gz")
            expect(page.locator("#background-readout")).to_contain_text("Voxel intensity:")
            expect(overlays.locator("option:checked")).to_have_text("Fixed k2")
    refresh(page)
    images.select_option(label="T1")
    assert_t1(page, world, mean)
    print("Paired validation discarded delayed T1 pixels after detecting the mismatch. FLAIR and a standalone segmentation remained available.")

    with hold_response(page, "/api/results"):
        page.locator("#results-rescan").click()
        wait_held(page)
        assert_empty_view(page, check_pixels=False)
        with changed_file(assets["t1"]), changed_file(assets["zones"], 0):
            page.evaluate("window.heldIntegrityResponse.release()")
            expect(page.locator("#results-rescan")).to_be_enabled()
            expect(page.locator("#results-message")).to_contain_text("missing")
            assert_empty_view(page)
            refresh(page, "T1 — missing")
            expect(overlays.locator("option:checked")).to_have_text("Fixed k2 (producer integrity mismatch)")
            assert_empty_view(page)
    refresh(page)
    assert_t1(page, world, mean)
    assert canvas.screenshot() == before
    print("Missing T1 and simultaneously altered Fixed k2 never rendered with delayed metadata. Original pixels and recorded values recovered.")

    # A different failing candidate cannot restore an old background that has also become invalid.
    page.route(flair_route, lambda route: route.fulfill(status=422, json={"message": failure}))
    with changed_file(assets["t1"], 777):
        images.select_option(label="FLAIR")
        expect(page.locator("#results-message")).to_have_text(failure + " source integrity mismatch")
        assert_empty_view(page)
    page.unroute(flair_route)
    refresh(page)
    assert_t1(page, world, mean)


def main(exe):
    with tempfile.TemporaryDirectory(prefix="rvz-results-integrity-") as temp, sync_playwright() as runtime:
        work = Path(temp)
        root = work / "phantom"
        fixture, world, measurements = phantom(root)
        spec = json.loads(fixture.source.read_text(encoding="utf-8"))
        assets = {layer["id"]: root / layer["path"] for layer in spec["regions"][0]["artifacts"]}
        assert np.allclose(world, (33.2, 69, 59.2))
        assert measurements["T1"] == "155.24478178368122"
        browser = runtime.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url) as page:
            setup(page, fixture)
            check(page, assets, world, measurements["T1"])
        browser.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
