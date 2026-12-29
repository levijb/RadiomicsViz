"""Overlapping requests and position in the manual and results workspaces, on the installed wheel."""

import json
import sys
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from manual_workspace import SHAPE, displayed, masks, pick, ready, volume
from open_viewer import PICKER_DRIVER, layer_panel
from results_integrity import hold_response, refresh, released, wait_held
from zone_fixtures import fingerprint

CENTER_MOVED = "The crosshair is now at the center of this image."


def volumes(page, count):
    page.wait_for_function("count => window.nativeAcceptanceViewer.volumes.length === count", arg=count)


# ---------------------------------------------------------------- results workspace
def results_index(root):
    root.mkdir()

    def save(name, origin, data=None):
        affine = np.eye(4)
        affine[:3, 3] = origin
        image = nib.Nifti1Image(np.full((40, 40, 40), 50, np.int16) if data is None else data, affine)
        image.header.set_xyzt_units("mm")
        image.to_filename(root / name)
        return root / name

    save("t1.nii", (-20, -20, -20))
    save("flair.nii", (-10, -20, -20))
    save("far.nii", (12, -20, -20))
    save("atlas.nii", (-20, -20, -20))
    external = save("external.nii", (-20, -20, -20))
    roi = np.zeros((40, 40, 40), np.uint8)
    roi[15:25, 15:25, 15:25] = 1
    save("roi.nii", (-20, -20, -20), roi)

    def layer(aid, role, path=None, space="native", **fields):
        return {"id": aid, "role": role, "space": space, "frames": 1, **({"path": path} if path else {}), **fields}

    artifacts = [
        layer("t1", "image", "t1.nii", modality="T1"),
        layer("flair", "image", "flair.nii", modality="FLAIR"),
        layer("far", "image", "far.nii", modality="PD"),
        layer("atlas", "image", "atlas.nii", space="template", modality="Atlas"),
        layer("external", "image", modality="DWI", external={"root": "study", "path": external.name},
              producer_fingerprint=fingerprint(external)),
        layer("roi", "mask", "roi.nii", name="ROI", sources=["t1", "flair", "external"]),
    ]
    regions = [("sub-001", "ses-1", "roi-1"), ("sub-001", "ses-1", "roi-2"), ("sub-002", "ses-1", "roi-1")]
    document = {
        "format": "radiomics-results", "version": 1,
        "run": {"id": "synthetic-requests", "producer": "fixture", "producer_version": "1",
                "protocol": {"id": "synthetic", "version": "1"}},
        "regions": [{"subject": subject, "session": session, "roi": region, "artifacts": artifacts}
                    for subject, session, region in regions],
    }
    index = root / "results.json"
    index.write_text(json.dumps(document), encoding="utf-8")
    return index, external


def results_start(page):
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)


def background(page, name):
    page.locator("#results-image").select_option(label=name)
    expect(page.locator("#image-name")).to_have_text(name.lower() + ".nii")
    expect(page.locator("#world-go")).to_be_enabled()


def go(page, *world):
    for axis, value in zip("ras", world):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    position(page, *world)


def position(page, *world):
    # Above the RAS boxes in a workspace, and the first line of the readout on the plain page.
    expect(page.locator("#position, #readout").last).to_contain_text(
        "Position (RAS mm)  " + ", ".join(map(str, world)))


def crosshair_position(page, _):
    results_start(page)
    message = page.locator("#results-message")
    go(page, 5, 3, 2)
    background(page, "FLAIR")
    position(page, 5, 3, 2)
    expect(message).to_be_empty()
    page.locator("#results-region").select_option(index=1)
    expect(page.locator("#image-name")).to_have_text("flair.nii")
    position(page, 5, 3, 2)

    # PD starts at R 11.5, so the point is outside it.
    page.locator("#results-image").select_option(label="PD")
    expect(message).to_have_text("R 5, A 3, S 2 is outside PD. " + CENTER_MOVED)
    assert message.get_attribute("data-severity") == "warning"
    position(page, 31.5, -0.5, -0.5)

    background_name = page.locator("#image-name")
    page.locator("#results-image").select_option(label="T1")
    expect(background_name).to_have_text("t1.nii")
    go(page, 5, 3, 2)
    page.locator("#results-image").select_option(label="Atlas")
    expect(message).to_have_text("Atlas declares a different coordinate space, so R 5, A 3, S 2 does not apply. " + CENTER_MOVED)
    position(page, -0.5, -0.5, -0.5)


def crosshair_other_subject(page, _):
    """A different subject has no shared position, and no message about losing one."""
    results_start(page)
    go(page, 5, 3, 2)
    page.locator("#results-region").select_option(index=2)
    expect(page.locator("#results-region")).to_be_enabled()
    expect(page.locator("#world-go")).to_be_enabled()
    expect(page.locator("#results-message")).to_be_empty()


def crosshair_after_failure(page, _):
    """The position survives an image that could not be shown."""
    results_start(page)
    go(page, 5, 3, 2)
    page.locator("#results-image").select_option(label="DWI (external root unbound)")
    expect(page.locator("#results-message")).to_contain_text("external root unbound")
    background(page, "FLAIR")
    position(page, 5, 3, 2)


def roi_stays_off(page, external):
    results_start(page)
    roi = page.locator("#results-roi")
    expect(roi.locator("option:checked")).to_have_text("ROI")
    roi.select_option("")
    volumes(page, 1)
    refresh(page)
    expect(roi).to_have_value("")
    volumes(page, 1)
    page.locator("#reconnect-path").fill(str(external))
    page.locator("#reconnect-submit").click()
    expect(page.locator("#reconnect-status")).to_have_text("Source verified and reconnected.")
    expect(roi).to_have_value("")
    volumes(page, 1)
    page.locator("#results-region").select_option(index=1)
    expect(roi.locator("option:checked")).to_have_text("ROI")
    volumes(page, 2)


def reconnect_path(page):
    region = page.locator("#results-region").input_value()
    layer = page.locator("#reconnect-image").input_value()
    return f"/api/results/{region}/layer/{layer}/reconnect"


def reconnect_elsewhere(page, external):
    results_start(page)
    regions, images = page.locator("#results-region"), page.locator("#results-image")
    page.locator("#reconnect-path").fill(str(external))
    with hold_response(page, reconnect_path(page)):
        page.locator("#reconnect-submit").click()
        wait_held(page)
        regions.select_option(index=1)
        expect(regions).to_be_enabled()
    expect(page.locator("#reconnect-submit")).to_be_enabled()
    expect(images.locator("option", has_text="DWI")).to_have_text("DWI (external root unbound)")
    regions.select_option(index=0)
    expect(images.locator("option", has_text="DWI")).to_have_text("DWI")
    background(page, "T1")
    images.select_option(label="DWI")
    expect(page.locator("#image-name")).to_have_text("external.nii")


def hold_lists(page):
    """Hold the refresh's file list, and any file list requested after it, until the test releases them."""
    page.evaluate("""() => {
      const fetch = window.fetch;
      window.fetch = async (input, options) => {
        const response = await fetch(input, options);
        if (String(input) === "/api/results") {
          await response.clone().arrayBuffer();
          const name = options?.method === "POST" ? "releaseRefresh" : "releaseList";
          await new Promise(resolve => { window[name] = resolve; });
        }
        return response;
      };
    }""")


def release(page, name):
    page.wait_for_function("name => Boolean(window[name])", arg=name)
    page.evaluate("name => window[name]()", name)


def reconnect_after_refresh_request(page, external):
    page.locator("#reconnect-path").fill(str(external))
    hold_lists(page)
    page.locator("#results-rescan").click()
    page.wait_for_function("() => Boolean(window.releaseRefresh)")
    with page.expect_response(lambda response: response.url.endswith("/reconnect")):
        page.locator("#reconnect-submit").click()
    page.wait_for_timeout(500)


def reconnect_during_refresh(page, external):
    """A refresh that started before the reconnect must not bring back the older file list."""
    results_start(page)
    images = page.locator("#results-image")
    reconnect_after_refresh_request(page, external)
    # Release the newer list first when the page has already asked for it.
    if page.evaluate("() => Boolean(window.releaseList)"):
        release(page, "releaseList")
        page.wait_for_timeout(500)
        release(page, "releaseRefresh")
    else:
        release(page, "releaseRefresh")
        release(page, "releaseList")
    expect(page.locator("#results-rescan")).to_be_enabled()
    expect(page.locator("#reconnect-status")).to_have_text("Source verified and reconnected.")
    expect(images.locator("option", has_text="DWI")).to_have_text("DWI")
    expect(page.locator("#image-name")).to_have_text("t1.nii")
    volumes(page, 2)


def refresh_during_reconnect(page, external):
    """The refresh shows the files it found, even while the reconnect's newer list is on its way."""
    results_start(page)
    changed = external.parent / "t1.nii"
    original = changed.read_bytes()
    affine = np.eye(4)
    affine[:3, 3] = (-20, -20, -20)
    image = nib.Nifti1Image(np.full((44, 40, 40), 70, np.int16), affine)
    image.header.set_xyzt_units("mm")
    try:
        image.to_filename(changed)
        reconnect_after_refresh_request(page, external)
        release(page, "releaseRefresh")
        expect(page.locator("#world-go")).to_be_enabled()
        expect(page.locator("#background-readout")).to_contain_text("70")
        release(page, "releaseList")
        expect(page.locator("#reconnect-status")).to_have_text("Source verified and reconnected.")
        expect(page.locator("#results-image option", has_text="DWI")).to_have_text("DWI")
        volumes(page, 2)
    finally:
        changed.write_bytes(original)


def reconnect_during_drawing(page, external):
    """The new file list arrives after the refresh has listed its files, while an image is loading."""
    results_start(page)
    images = page.locator("#results-image")
    page.locator("#reconnect-path").fill(str(external))
    region = page.locator("#results-region").input_value()
    with hold_response(page, f"/api/results/{region}/layer/{images.input_value()}"):
        page.locator("#results-rescan").click()
        wait_held(page)
        page.locator("#reconnect-submit").click()
        expect(page.locator("#reconnect-submit")).to_be_enabled()
        expect(page.locator("#reconnect-status")).to_have_text("Source verified and reconnected.")
        expect(images.locator("option", has_text="DWI")).to_have_text("DWI")
    expect(page.locator("#results-rescan")).to_be_enabled()
    volumes(page, 2)
    images.select_option(label="DWI")
    expect(page.locator("#image-name")).to_have_text("external.nii")


def roi_returns(page, external):
    """The ROI was never switched off, so it comes back with its image."""
    results_start(page)
    roi, image = page.locator("#results-roi"), external.parent / "t1.nii"
    go(page, 5, 3, 2)
    away = image.with_suffix(".away")
    image.rename(away)
    try:
        refresh(page, "T1 — missing")
        volumes(page, 0)
    finally:
        away.rename(image)
    refresh(page)
    expect(roi.locator("option:checked")).to_have_text("ROI")
    volumes(page, 2)
    # A choice of None outlives the same interruption, and a failed image.
    roi.select_option("")
    volumes(page, 1)
    page.locator("#results-image").select_option(label="DWI (external root unbound)")
    expect(page.locator("#results-message")).to_contain_text("external root unbound")
    expect(page.locator("#world-go")).to_be_enabled()
    image.rename(away)
    try:
        refresh(page, "T1 — missing")
    finally:
        away.rename(image)
    refresh(page)
    expect(roi).to_have_value("")
    volumes(page, 1)


# ---------------------------------------------------------------- direct viewer
def failed_pair(page):
    """Leaving an independent overlay loses the position even when the overlay then fails."""
    chooser, message = page.locator("#overlay"), page.locator("#relationship")
    chooser.select_option(label="map · Overlay.nii")
    overlay = chooser.input_value()
    page.locator("#confirm-order").click()
    expect(message).to_have_text("Image and quantitative map grids differ. Check alignment visually.")
    page.locator("#independent-overlay").check()
    expect(message).to_contain_text("Inspecting Overlay.nii independently")
    go(page, 30, 0, 0)
    page.route(lambda url: "/api/files/" + overlay in url and "independent=1" not in url,
               lambda route: route.fulfill(status=422, json={"error": "unreadable", "message": "Unreadable overlay."}))
    page.locator("#independent-overlay").uncheck()
    expect(message).to_have_text(
        "Unreadable overlay. R 30, A 0, S 0 is outside Base.nii. " + CENTER_MOVED)


# ---------------------------------------------------------------- manual workspace
def manual_files(root):
    values = np.random.default_rng(0).integers(1, 90, SHAPE).astype(np.int16)
    t1 = volume(root, "T1.nii", values)
    near = volume(root, "Near.nii", values, (3, 0, 0))
    distant = volume(root, "Distant.nii", values, (19, 0, 0))
    one = volume(root, "One.nii", np.ones(SHAPE, np.uint8))
    two = volume(root, "Two.nii", np.full(SHAPE, 1, np.uint8))
    maps = root / "maps"
    volume(maps, "First.nii", np.full(SHAPE, 41.25, np.float32))
    volume(maps, "Second.nii", np.full(SHAPE, 12.5, np.float32))
    volume(maps, "Series.nii", np.random.default_rng(3).random((*SHAPE, 5)).astype(np.float32))
    broken = volume(maps, "Truncated.nii", np.full(SHAPE, 3, np.float32))
    broken.write_bytes(broken.read_bytes()[:5000])
    # One decode of a late frame takes a noticeable time, and a frame overflows the socket buffers.
    cine = volume(root, "Cine.nii.gz", np.random.default_rng(1).integers(0, 4000, (192, 192, 60, 28)).astype(np.int16))
    return {"image": [[t1], [near], [t1], [distant], [cine]], "segmentation": [[one, two]], "map": [], "map-folder": [[maps]]}


def file_paths(page):
    return page.evaluate("""async () => {
      const response = await fetch("/api/files", {headers: {"X-RadiomicsViz-Study": document.body.dataset.study}});
      return Object.fromEntries((await response.json()).files.map(file => [file.title, "/api/files/" + file.id]));
    }""")


def manual_start(page):
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    pick(page, "Add mask / segmentation…")
    displayed(page, "Two.nii")
    pick(page, "Add folder…")
    expect(page.locator("#manual-map option")).to_have_count(5)
    masks(page, "One.nii", False)
    masks(page, "Two.nii", False)
    expect(page.locator("#manual-layers fieldset")).to_have_count(0)


def pending_map(page):
    manual_start(page)
    paths, chooser = file_paths(page), page.locator("#manual-map")
    with hold_response(page, paths["First.nii"]):
        chooser.select_option(label="First.nii")
        wait_held(page)
        masks(page, "One.nii", True)
        displayed(page, "First.nii")
        displayed(page, "One.nii")
    expect(chooser.locator("option:checked")).to_have_text("First.nii")
    # A newer map choice, and Remove map, both replace a pending one.
    with hold_response(page, paths["Second.nii"]):
        chooser.select_option(label="Second.nii")
        wait_held(page)
        page.locator("#manual-map-clear").click()
        expect(layer_panel(page, "First.nii")).to_have_count(0)
    released(page)
    masks(page, "One.nii", False)
    expect(page.locator("#manual-layers fieldset")).to_have_count(0)
    expect(chooser).to_have_value("")


def mask_after_failed_map(page):
    manual_start(page)
    paths = file_paths(page)
    with hold_response(page, paths["Two.nii"]):
        masks(page, "Two.nii", True)
        wait_held(page)
        page.locator("#manual-map").select_option(label="Truncated.nii")
        expect(page.locator("#manual-message")).to_contain_text("Truncated.nii — ")
    expect(page.locator("#manual-mask-count")).to_have_text("1 selected")
    displayed(page, "Two.nii")
    volumes(page, 2)
    expect(page.locator("#readout")).to_contain_text("Two.nii  |  Label: 1")
    expect(page.locator("#manual-message")).to_contain_text("Truncated.nii — ")
    # The failed choice is forgotten: the next change does not retry it.
    masks(page, "One.nii", True)
    displayed(page, "One.nii")
    expect(layer_panel(page, "Truncated.nii")).to_have_count(0)


def manual_position(page):
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    go(page, 5, 3, 2)
    pick(page, "Open background image…")
    ready(page, "Near.nii")
    position(page, 5, 3, 2)
    expect(page.locator("#manual-message")).to_be_empty()
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    pick(page, "Open background image…")
    ready(page, "Distant.nii")
    message = page.locator("#manual-message")
    expect(message).to_have_text("R 5, A 3, S 2 is outside Distant.nii. " + CENTER_MOVED)
    # The warning describes the last change, so the next one removes it.
    pick(page, "Add mask / segmentation…")
    displayed(page, "Two.nii")
    expect(message).to_be_empty()


def independent_map_kept(page):
    """A map that cannot be read leaves an independently inspected sequence on its frame."""
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    pick(page, "Add folder…")
    chooser = page.locator("#manual-map")
    expect(chooser.locator("option")).to_have_count(5)
    status = page.locator("#canvas-status")
    with hold_response(page, file_paths(page)["Series.nii"]):
        chooser.select_option(label="Series.nii")
        wait_held(page)
        # A large sequence takes a while.
        expect(status).to_be_visible()
        expect(status).to_have_text("Loading…")
    expect(status).to_be_hidden()
    layer_panel(page, "Series.nii").get_by_role("button", name="Inspect independently").click()
    slider, shown = page.locator("#frame-index"), page.locator("#frame-position")
    expect(shown).to_have_text("1 / 5")
    slider.fill("3")
    expect(shown).to_have_text("4 / 5")
    chooser.select_option(label="Truncated.nii")
    expect(page.locator("#manual-message")).to_contain_text("Truncated.nii — ")
    expect(shown).to_have_text("4 / 5")
    expect(slider).to_have_value("3")
    expect(layer_panel(page, "Series.nii").get_by_role("button", name="Return to background")).to_be_visible()


def failed_inspection(page):
    """A sequence that cannot be read is not opened again by the next change."""
    pick(page, "Open background image…")
    ready(page, "T1.nii")
    pick(page, "Add folder…")
    page.locator("#manual-map").select_option(label="Series.nii")
    panel = layer_panel(page, "Series.nii")
    expect(panel).to_be_visible()
    path = file_paths(page)["Series.nii"]
    page.route(lambda url: path in url, lambda route: route.fulfill(status=422, json={"message": "Unreadable frame."}))
    panel.get_by_role("button", name="Inspect independently").click()
    expect(page.locator("#manual-message")).to_have_text("Unreadable frame.")
    pick(page, "Add mask / segmentation…")
    displayed(page, "Two.nii")
    expect(page.locator("#manual-message")).to_be_empty()
    expect(panel.get_by_role("button", name="Inspect independently")).to_be_visible()


def quick_frames(page):
    for name in ("T1.nii", "Near.nii", "T1.nii", "Distant.nii", "Cine.nii.gz"):
        pick(page, "Open background image…")
        ready(page, name)
    slider, shown = page.locator("#frame-index"), page.locator("#frame-position")
    message = page.locator("#manual-message")
    slider.fill("18")
    expect(shown).to_have_text("19 / 28")
    slider.focus()
    for target in (21, 24):
        for _ in range(3):
            page.keyboard.press("ArrowRight")
            page.wait_for_timeout(60)
        expect(shown).to_have_text(f"{target + 1} / 28")
        expect(slider).to_have_value(str(target))
        expect(message).to_be_empty()


def late_curve(page):
    """The curve of the voxel that the crosshair has left never replaces the one of the voxel where it is."""
    for name in ("T1.nii", "Near.nii", "T1.nii", "Distant.nii", "Cine.nii.gz"):
        pick(page, "Open background image…")
        ready(page, name)
    reading, note = page.locator(".frame-curve output"), page.locator(".frame-curve p")
    intensity = page.locator("#background-voxel-value")

    def same():
        expect(page.locator(".frame-curve.is-waiting")).to_have_count(0)
        expect(intensity).to_have_text("  |  Voxel intensity: " + reading.inner_text())

    expect(reading).not_to_be_empty()
    go(page, 5, 3, 2)
    same()
    # The first answer arrives while the second is being asked for, or after it.
    path = file_paths(page)["Cine.nii.gz"] + "/curve"
    for late in (False, True):
        with hold_response(page, path):
            go(page, 6, 3, 2)
            wait_held(page)
            go(page, 9, 4, 1 + late)
            if late:
                same()
            shown = reading.inner_text()
        released(page)
        same()
        assert not late or reading.inner_text() == shown
    expect(note).to_be_empty()


RESULTS = (crosshair_position, crosshair_other_subject, crosshair_after_failure, roi_stays_off, reconnect_elsewhere,
           reconnect_during_refresh, refresh_during_reconnect, reconnect_during_drawing, roi_returns)
MANUAL = (pending_map, mask_after_failed_map, independent_map_kept, failed_inspection, manual_position, quick_frames,
          late_curve)
DIRECT = (failed_pair,)


def main(exe, python, *selected):
    failures = []

    def attempt(check, *args):
        try:
            check(*args)
            print("passed", check.__name__, flush=True)
        except Exception as error:
            print("FAILED", check.__name__, str(error)[:1500], flush=True)
            failures.append(check.__name__)

    with tempfile.TemporaryDirectory(prefix="rvz-workspace-requests-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        index, external = results_index(work / "results")
        choices = manual_files(work / "manual")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def results(check):
            with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
                check(page, external)

        def manual(check):
            responses = work / "choices.json"
            responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
            command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "calls"]
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                check(page)

        def direct(check):
            values = np.random.default_rng(4).integers(1, 90, (*SHAPE, 3)).astype(np.int16)
            base = volume(work / "direct", "Base.nii", values)
            overlay = volume(work / "direct", "Overlay.nii", values.astype(np.float32), (20, 0, 0))
            with server(exe, ["--simple", "--image", base, "--map", overlay], work) as url, page_at(browser, url) as page:
                check(page)

        try:
            for checks, run in ((RESULTS, results), (MANUAL, manual), (DIRECT, direct)):
                for check in checks:
                    if not selected or check.__name__ in selected:
                        run.__name__ = check.__name__
                        attempt(run, check)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
