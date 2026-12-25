"""Overlapping requests in the --manifest viewer: a late response must never replace a newer one."""

import csv
import re
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server
from fixtures import KEYS, REPORT, build_tree, write_csv, write_handmade_manifest
from results_integrity import hold_response, released, wait_held

MEAN = "original_firstorder_Mean"


def names(keys):
    return [" / ".join(key) for key in keys]


def row(page, index):
    return page.locator("#region-items li").nth(index)


def region_id(page, index):
    return row(page, index).get_attribute("data-rid")


def layers(page, rid):
    detail = page.request.get(page.url.split("?")[0] + "api/region/" + rid).json()
    return {layer["modality"] if layer["kind"] == "image" else layer["kind"]: layer["id"] for layer in detail["layers"]}


def feature_layer(page, rid, modality):
    detail = page.request.get(page.url.split("?")[0] + "api/region/" + rid).json()
    item, = [item for group in detail["feature_maps"][modality].values() for item in group]
    return item["id"]


def layer_path(rid, layer):
    return f"/api/region/{rid}/layer/{layer}"


def volume_count(page, count):
    page.wait_for_function("count => window.nativeAcceptanceViewer.volumes.length === count", arg=count)


def shown(page, *expected):
    """The readout names every volume on the canvas, so a leftover layer adds a line."""
    readout = page.locator("#readout > div")
    expect(readout).to_have_text([re.compile("^world"), *(re.compile("^" + re.escape(name) + ": ") for name in expected)])
    volume_count(page, len(expected))


def settled(page):
    """Leave time to decode and draw a released volume. Checking sooner would miss one that is wrongly added."""
    released(page)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1000)


def start(page):
    """Open the Regions tab with the first region completely loaded."""
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    observe_renderer(page)
    page.get_by_role("tab", name="Regions").click()
    title(page, 0)
    shown(page, "image FLAIR", "region mask", MEAN)
    settled(page)


def title(page, index):
    expect(page.locator("#region-title")).to_have_text(names(KEYS)[index] + " (lesion)")


def late_region_image(page):
    start(page)
    rid = region_id(page, 1)
    with hold_response(page, layer_path(rid, layers(page, rid)["FLAIR"])):
        row(page, 1).click()
        wait_held(page)
        row(page, 2).click()
        title(page, 2)
        shown(page, "image FLAIR", "region mask", MEAN)
    settled(page)
    title(page, 2)
    shown(page, "image FLAIR", "region mask", MEAN)
    expect(page.locator("#layer-warnings")).to_be_empty()


def late_region_statistics(page):
    start(page)
    rid = region_id(page, 1)
    with hold_response(page, layer_path(rid, layers(page, rid)["FLAIR"]) + "/display"):
        row(page, 1).click()
        wait_held(page)
        row(page, 2).click()
        title(page, 2)
        shown(page, "image FLAIR", "region mask", MEAN)
    settled(page)
    shown(page, "image FLAIR", "region mask", MEAN)
    expect(page.locator("#layer-warnings")).to_be_empty()


def late_background(page):
    start(page)
    rid = region_id(page, 0)
    ids = layers(page, rid)
    choose = page.locator("#c-background")
    with hold_response(page, layer_path(rid, ids["T1"])):
        choose.select_option(label="T1")
        wait_held(page)
        choose.select_option(label="FLAIR")
        shown(page, "image FLAIR", "region mask", MEAN)
    settled(page)
    shown(page, "image FLAIR", "region mask", MEAN)


def late_map(page):
    start(page)
    rid = region_id(page, 0)
    choose = page.locator("#c-map-modality")
    with hold_response(page, layer_path(rid, feature_layer(page, rid, "T1"))):
        choose.select_option("T1")
        wait_held(page)
        choose.select_option("FLAIR")
        shown(page, "image FLAIR", "region mask", MEAN)
    settled(page)
    shown(page, "image FLAIR", "region mask", MEAN)


def late_mask(page):
    start(page)
    rid = region_id(page, 0)
    mask = page.locator("#c-mask")
    mask.uncheck()
    with hold_response(page, layer_path(rid, layers(page, rid)["region_mask"])):
        mask.check()
        wait_held(page)
        mask.uncheck()
    settled(page)
    page.get_by_role("button", name="Jump to region centroid").click()
    shown(page, "image FLAIR", MEAN)


def failed_background(page):
    """A region whose background cannot be read shows its own layers, never the previous region's."""
    start(page)
    rid = region_id(page, 1)
    ids = layers(page, rid)
    page.route("**" + layer_path(rid, ids["FLAIR"]),
               lambda route: route.fulfill(status=422, json={"message": "unreadable"}))
    with hold_response(page, layer_path(rid, ids["region_mask"])):
        row(page, 1).click()
        wait_held(page)
        title(page, 1)
        volume_count(page, 0)
        expect(page.locator("#readout")).to_be_empty()
        expect(page.locator("#layer-warnings")).to_have_text("image FLAIR cannot be shown: unreadable")
    shown(page, "region mask", MEAN)


def unavailable_background(page, manifest):
    """Choosing a missing background while the region loads must not lose the region's other layers."""
    start(page)
    image = manifest.parents[2] / "data/T1.nii.gz"
    away = image.with_name("away.nii.gz")
    image.rename(away)
    try:
        rid = region_id(page, 1)
        with hold_response(page, layer_path(rid, layers(page, rid)["FLAIR"])):
            row(page, 1).click()
            wait_held(page)
            page.locator("#c-background").select_option(label="T1 (input not found)")
            shown(page, "region mask", MEAN)
        settled(page)
        shown(page, "region mask", MEAN)
    finally:
        away.rename(image)


def centroid_waits(page):
    """There is no grid to move the crosshair on until the region's first image has arrived."""
    start(page)
    centroid = page.get_by_role("button", name="Jump to region centroid")
    rid = region_id(page, 1)
    ids = layers(page, rid)
    with hold_response(page, layer_path(rid, ids["FLAIR"])):
        row(page, 1).click()
        wait_held(page)
        title(page, 1)
        expect(centroid).to_be_disabled()
    centroid.click()
    shown(page, "image FLAIR", "region mask", MEAN)
    expect(page.locator("#readout")).to_contain_text("world (mm, RAS): -5.5, -5.5, 5.5")

    # Nothing can be shown for this region. page_at() reports any script error.
    rid = region_id(page, 2)
    page.route(f"**/api/region/{rid}/layer/*", lambda route: route.fulfill(status=422, json={"message": "unreadable"}))
    page.locator("#c-mask").uncheck()
    page.route(f"**/api/region/{rid}", lambda route: route.fulfill(json={**route.fetch().json(), "feature_maps": {}}))
    row(page, 2).click()
    title(page, 2)
    expect(page.locator("#layer-warnings")).to_have_text("image FLAIR cannot be shown: unreadable")
    settled(page)
    volume_count(page, 0)
    expect(centroid).to_be_disabled()


def region_tables(page):
    """The tables under a region's title belong to it, even while its images are still loading."""
    start(page)
    page.get_by_role("button", name="Whole-region features").click()
    expect(page.locator("#t-whole")).to_contain_text("12.5")
    rid = region_id(page, 2)
    with hold_response(page, layer_path(rid, layers(page, rid)["FLAIR"])):
        row(page, 2).click()
        wait_held(page)
        title(page, 2)
        expect(page.locator("#t-whole")).to_contain_text("16.5")
    title(page, 2)


def late_verify(page):
    start(page)
    page.get_by_role("button", name="Stages and QC").click()
    result = page.locator("#verify-result")
    with hold_response(page, f"/api/region/{region_id(page, 0)}/verify"):
        page.locator("#verify").click()
        wait_held(page)
        expect(result).to_have_text("Verifying...")
        row(page, 2).click()
        title(page, 2)
        expect(result).to_be_empty()
    released(page)
    expect(result).to_be_empty()
    page.locator("#verify").click()
    expect(result).to_contain_text("files checked")


def late_region_list(page):
    start(page)
    items = page.locator("#region-items li > span:first-child")
    subject = page.locator("#f-subject")
    with hold_response(page, "/api/regions", parameters={"subject": "sub-001"}):
        subject.select_option("sub-001")
        wait_held(page)
        subject.select_option("sub-002")
        expect(items).to_have_text(names(KEYS[2:]))
    released(page)
    expect(items).to_have_text(names(KEYS[2:]))
    expect(page.locator("#region-count")).to_have_text("1 region matches")

    page.route("**/api/regions?*", lambda route: route.fulfill(status=500, json={"message": "Synthetic list failure"}))
    subject.select_option("")
    expect(page.locator("#region-count")).to_have_text("Could not load: Synthetic list failure")
    expect(items).to_have_count(0)
    page.unroute("**/api/regions?*")
    subject.select_option("sub-001")
    expect(items).to_have_text(names(KEYS[:2]))


def show_more(page):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="Regions").click()
    items, more = page.locator("#region-items li"), page.locator("#more-regions")
    expect(items).to_have_count(200)
    # Two clicks before the first response arrives.
    more.evaluate("button => { button.click(); button.click(); }")
    expect(items).to_have_count(205)
    page.wait_for_load_state("networkidle")
    expect(items).to_have_count(205)

    page.reload()
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="Regions").click()
    expect(items).to_have_count(200)
    with hold_response(page, "/api/regions", parameters={"sort": "voxels"}):
        page.locator("#f-sort").select_option("voxels")
        wait_held(page)
        more.evaluate("button => button.click()")
        released(page)
    released(page)
    page.wait_for_load_state("networkidle")
    expect(items).to_have_count(200)


def failed_region(page, manifest):
    start(page)
    with manifest.open(encoding="utf-8", newline="") as handle:
        entries = list(csv.DictReader(handle))
    original = manifest.read_bytes()
    kept = [entry for entry in entries if (entry["subject_id"], entry["region_id"]) != ("sub-001", "lesion_001")]
    with manifest.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=entries[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(kept)
    try:
        page.get_by_role("button", name="Rescan").click()
        notice = page.locator("#region-empty")
        expect(notice).to_have_text("Could not load: the region is no longer in the manifest")
        expect(notice).to_be_visible()
        expect(page.locator("#region-view")).to_be_hidden()
        expect(row(page, 0)).to_contain_text(names(KEYS)[1])  # The new list arrives after the notice.
        row(page, 1).click()
        title(page, 2)
        expect(notice).to_be_hidden()
        shown(page, "image FLAIR", "region mask", MEAN)
        page.wait_for_function("""() => {
          const canvas = document.getElementById("gl");
          return canvas.offsetHeight === 560 && canvas.height === Math.trunc(560 * devicePixelRatio);
        }""")
    finally:
        manifest.write_bytes(original)


def tab_return(page):
    start(page)
    canvas = page.locator("#gl")
    before = canvas.bounding_box()
    assert before["height"] == 560, before
    page.get_by_role("tab", name="Overview").click()
    expect(canvas).to_be_hidden()
    page.wait_for_function("() => document.getElementById('gl').height === 0")
    page.get_by_role("tab", name="Regions").click()
    page.wait_for_function("() => document.getElementById('gl').height > 0")
    assert canvas.bounding_box() == before


def late_region_failure(page):
    start(page)
    rid = region_id(page, 1)
    route = f"**/api/region/{rid}"
    page.route(route, lambda request: request.fulfill(status=404, json={"message": "Old region failure"}))
    with hold_response(page, f"/api/region/{rid}"):
        row(page, 1).click()
        wait_held(page, 404)
        row(page, 2).click()
        title(page, 2)
    released(page)
    expect(page.locator("#region-view")).to_be_visible()
    title(page, 2)
    shown(page, "image FLAIR", "region mask", MEAN)


def shortcuts(page):
    start(page)
    page.locator("#region-title").click()
    for modifier in ("Control", "Alt", "Meta"):
        # Dispatched, because the browser keeps some real combinations for itself.
        page.evaluate("""modifier => {
          for (const key of "jnor") document.body.dispatchEvent(new KeyboardEvent("keydown",
            {key, bubbles: true, ctrlKey: modifier === "Control", altKey: modifier === "Alt", metaKey: modifier === "Meta"}));
        }""", modifier)
    page.keyboard.press("Control+j")
    page.wait_for_timeout(500)
    title(page, 0)
    shown(page, "image FLAIR", "region mask", MEAN)
    page.keyboard.press("j")
    title(page, 1)
    shown(page, "image FLAIR", "region mask", MEAN)


def late_qc(page):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="QC and provenance").click()
    stage, table = page.locator("#q-stage"), page.locator("#q-table")
    downloads = page.locator("#q-downloads li")
    page.wait_for_load_state("networkidle")
    files = downloads.count()
    assert files
    expect(table).to_contain_text("synthetic_whole_check")
    for status in (200, 500):
        if status == 500:
            page.route("**/api/qc?stage=whole", lambda route: route.fulfill(status=500, json={"message": "Old QC failure"}))
        with hold_response(page, "/api/qc", parameters={"stage": "whole"}):
            stage.select_option("whole")
            wait_held(page, status)
            stage.select_option("manifest")
            expect(table).to_contain_text("synthetic_manifest_check")
            expect(table).not_to_contain_text("synthetic_whole_check")
        released(page)
        expect(table).to_contain_text("synthetic_manifest_check")
        expect(table).not_to_contain_text("synthetic_whole_check")
    with hold_response(page, "/api/downloads"):
        stage.select_option("habitats")
        wait_held(page)
        stage.select_option("")
        expect(downloads).to_have_count(files)
    released(page)
    expect(downloads).to_have_count(files)


def late_cohort(page):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="Cohort").click()
    page.locator("#k-feature").fill(MEAN)
    meta = page.locator("#k-meta")
    for status in (200, 500):
        if status == 500:
            page.route("**/api/cohort/distribution?*modality=T1*",
                       lambda route: route.fulfill(status=500, json={"message": "Old cohort failure"}))
        with hold_response(page, "/api/cohort/distribution", parameters={"modality": "T1"}):
            page.locator("#k-modality").select_option("T1")
            page.locator("#k-go").click()
            wait_held(page, status)
            page.locator("#k-modality").select_option("FLAIR")
            page.locator("#k-go").click()
            expect(meta).to_contain_text("modality FLAIR")
            plot = page.locator("#k-hist").evaluate("canvas => canvas.toDataURL()")
        released(page)
        expect(meta).to_contain_text("modality FLAIR")
        assert page.locator("#k-hist").evaluate("canvas => canvas.toDataURL()") == plot


def late_cohort_sizes(page):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    tabs = page.get_by_role("tab")
    sizes = page.locator("#k-sizes-meta")
    page.route("**/api/cohort/regions", lambda route: route.fulfill(status=500, json={"message": "Old sizes failure"}))
    with hold_response(page, "/api/cohort/regions"):
        tabs.filter(has_text="Cohort").click()
        wait_held(page, 500)
        page.unroute("**/api/cohort/regions")
        tabs.filter(has_text="Overview").click()
        tabs.filter(has_text="Cohort").click()
        expect(sizes).to_contain_text("(n=0)")
    released(page)
    expect(sizes).to_contain_text("(n=0)")


def late_summary(page):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="QC and provenance").click()
    buttons, summary = page.locator("#q-summary-buttons"), page.locator("#q-summary")
    for status in (200, 500):
        if status == 500:
            page.route("**/api/summary/whole", lambda route: route.fulfill(status=500, json={"message": "Old summary failure"}))
        with hold_response(page, "/api/summary/whole"):
            buttons.get_by_role("button", name="whole", exact=True).click()
            wait_held(page, status)
            buttons.get_by_role("button", name="habitats", exact=True).click()
            expect(summary).to_have_text("No summary: not recorded")
        released(page)
        expect(summary).to_have_text("No summary: not recorded")


CHECKS = (late_region_image, late_region_statistics, late_background, late_map, late_mask, failed_background,
          unavailable_background, centroid_waits,
          region_tables, late_verify, late_region_list, late_region_failure, tab_return, shortcuts,
          late_qc, late_cohort, late_cohort_sizes, late_summary)


def main(exe, *selected):
    with tempfile.TemporaryDirectory(prefix="rvz-manifest-requests-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        manifest, output = build_tree(work / "tree")
        report = output / "tables/whole/b32/summary/whole_summary.md"
        report.parent.mkdir()
        report.write_text(REPORT, encoding="utf-8")
        write_csv(manifest.with_name("input_checks.csv"), [
            dict(check_id="synthetic_manifest_check", status="FAIL", unit_key="", message="Synthetic manifest check")])
        write_csv(output / "qc/whole_b32_qc.csv", [
            dict(check_id="synthetic_whole_check", status="WARN", unit_key="", message="Synthetic whole check")])
        many = write_handmade_manifest(work / "many", [("sub-001", "ses-01", f"lesion_{i:03}") for i in range(205)],
                                       modalities=("T1",))
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        failures = []
        try:
            # failed_region rewrites the manifest, so it runs last, on its own server.
            for source, checks in ((manifest, CHECKS), (many, [show_more]), (manifest, [failed_region])):
                checks = [check for check in checks if not selected or check.__name__ in selected]
                if not checks:
                    continue
                with server(exe, ["--manifest", source], work) as url:
                    for check in checks:
                        try:
                            with page_at(browser, url) as page:
                                check(page, *([manifest] if check in (failed_region, unavailable_background) else []))
                            print("passed", check.__name__, flush=True)
                        except Exception as error:
                            print("FAILED", check.__name__, str(error)[:1500], flush=True)
                            failures.append(check.__name__)
        finally:
            browser.close()
        assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), *sys.argv[2:])
