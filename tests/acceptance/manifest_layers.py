"""What the --manifest viewer shows for a region: its layers, their messages and controls, and the tables beside them."""

import csv
import math
import re
import sys
import tempfile
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server
from fixtures import (KEYS, ROI_FEATURES, SHAPE, block_mask, build_tree, read_json, region_path, texture, write_csv,
                      write_handmade_manifest, write_json, write_volume)
from manifest_requests import (MEAN, feature_layer, layer_path, layers, region_id, row, settled, shown, start, title,
                               volume_count)
from manual_workspace import sample
from results_integrity import hold_response, wait_held

CONTRAST = "original_glcm_Contrast"
BANDS = (-2, 3, 8, np.nan)
TILT = math.radians(30)
OBLIQUE = (math.cos(TILT), -math.sin(TILT), 0, math.sin(TILT), math.cos(TILT), 0, 0, 0, 1)


def tilted_point(voxel):
    """LPS position of the voxel (n, n, n) on the tilted grid."""
    return tuple(voxel * sum(OBLIQUE[axis:axis + 3]) for axis in (0, 3, 6))


CORNER = tilted_point(4)
OBLIQUE_CENTROID = tuple(sign * value for sign, value in zip((-1, -1, 1), tilted_point(5.5)))


def edit_table(path, change):
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    write_csv(path, change(rows))


def tree(root):
    """The standard tree with a second map, zones without a table, a shared mask file and an oblique image."""
    manifest, output = build_tree(root)
    data = root / "data"
    for key in KEYS:
        for modality in ("FLAIR", "T1"):
            unit = region_path(manifest, key) / "radiomics/voxelwise/b32" / modality
            grid = dict(origin=CORNER, direction=OBLIQUE) if key == KEYS[2] else dict(origin=(4, 4, 4))
            for name, values in ((MEAN, texture(3)), (CONTRAST, texture(9) * 100)):
                write_volume(unit / (name + ".nrrd"), values[4:8, 4:8, 4:8], **grid)
            record = read_json(unit / "completion.json")
            write_json(unit / "completion.json", {**record, "map_names": [MEAN, CONTRAST]})
    # One value for each x, so that a quarter of the map has the lowest value and a quarter has none.
    write_volume(region_path(manifest, KEYS[1]) / "radiomics/voxelwise/b32/FLAIR" / (CONTRAST + ".nrrd"),
                 np.tile(np.array(BANDS, np.float32), (4, 4, 1)), origin=(4, 4, 4))
    zones = np.arange(64, dtype=np.uint8).reshape(4, 4, 4) % 5 + 1
    write_volume(region_path(manifest, KEYS[0]) / "habitats/fixed_k2/b32/mask.nii.gz", zones, origin=(4, 4, 4))
    # Labels 1 and 4 only, each in a corner of the grid.
    corners = np.zeros((4, 4, 4), np.uint8)
    corners[0, 0, 0], corners[3, 3, 3] = 4, 1
    write_volume(region_path(manifest, KEYS[0]) / "habitats/adaptive_k1to3/b32/mask.nii.gz", corners, origin=(4, 4, 4))
    # The second region has no T1 elongation.
    edit_table(output / "tables/whole/b32/whole_region.csv", lambda rows: [
        {**item, ROI_FEATURES[0]: "nan"} if (item["region_id"], item["modality"]) == (KEYS[1][2], "T1") else item
        for item in rows])
    # The second region is label 2 of a file that also holds another region, and T1 has a mask of its own.
    both = write_volume(data / "two-regions.nii.gz", block_mask((4, 4, 4), 64) + 2 * block_mask((0, 0, 0), 64))
    own = write_volume(data / "t1-mask.nii.gz", block_mask((8, 8, 8), 64))
    # The third is on a tilted grid, and its T1 image on a coarser one.
    tilted = write_volume(data / "tilted.nii.gz", texture(5), direction=OBLIQUE)
    mask = write_volume(data / "tilted-mask.nii.gz", block_mask((4, 4, 4), 64), direction=OBLIQUE)
    coarse = write_volume(data / "coarse.nii.gz", texture(6), spacing=(2, 2, 2), origin=(-9, -4, -5))

    def change(rows):
        for item in rows:
            key, flair = (item["subject_id"], item["session_id"], item["region_id"]), item["modality"] == "FLAIR"
            if key == KEYS[1]:
                item.update(mask_path=str(both if flair else own), label=2 if flair else 1)
            elif key == KEYS[2]:
                item.update(image_path=str(tilted if flair else coarse), mask_path=str(mask))
        return rows

    edit_table(manifest, change)
    write_csv(output / "qc/habitats_b32_qc.csv", [
        dict(check_id=f"synthetic_{number:03}", status="WARN", unit_key="", message="") for number in range(620)])
    return manifest, output


def world(page, *expected):
    """The crosshair's position in the readout."""
    page.wait_for_function("""expected => {
      const text = document.querySelector("#readout > div")?.textContent.split(": ")[1];
      return text && text.split(", ").every((value, axis) => Math.abs(Number(value) - expected[axis]) < 0.01);
    }""", arg=expected)


def go(page, *point):
    page.evaluate("""point => {
      const viewer = window.nativeAcceptanceViewer;
      viewer.scene.crosshairPos = viewer.mm2frac(point, 0, true);
      viewer.drawScene();
      viewer.createOnLocationChange();
    }""", point)
    world(page, *point)


def order(page):
    return page.evaluate("""() => {
      const lines = [...document.querySelectorAll("#readout > div")].slice(1);
      return lines.map(line => line.textContent.split(": ")[0]);
    }""")


def refuse(page, path):
    pattern = re.compile(re.escape(path) + "$")
    page.route(pattern, lambda route: route.fulfill(status=422, json={"message": "Synthetic damage"}))
    return lambda: page.unroute(pattern)


def layer_errors(page, _manifest):
    """A layer that cannot be shown says so until it is replaced, and never holds up the others."""
    start(page)
    warnings, rid = page.locator("#layer-warnings"), region_id(page, 0)
    ids, background, feature = layers(page, rid), page.locator("#c-background"), page.locator("#c-map-feature")
    refuse(page, layer_path(rid, ids["T1"]))
    background.select_option(label="T1")
    expect(warnings).to_have_text("image T1 cannot be shown: Synthetic damage")
    shown(page, "region mask", MEAN)
    background.select_option(label="FLAIR")
    shown(page, "image FLAIR", "region mask", MEAN)
    expect(warnings).to_be_empty()

    detail = page.request.get(page.url.split("?")[0] + "api/region/" + rid).json()
    contrast, = (item["id"] for item in detail["feature_maps"]["FLAIR"]["glcm"])
    restore = refuse(page, layer_path(rid, contrast) + "/display")
    feature.select_option(label=CONTRAST)
    expect(warnings).to_have_text(CONTRAST + " cannot be shown: Synthetic damage")
    shown(page, "image FLAIR", "region mask")
    feature.select_option(label=MEAN)
    shown(page, "image FLAIR", "region mask", MEAN)
    expect(warnings).to_be_empty()
    restore()

    rid = region_id(page, 2)
    refuse(page, layer_path(rid, layers(page, rid)["region_mask"]))
    row(page, 2).click()
    title(page, 2)
    expect(warnings).to_contain_text("region mask cannot be shown: Synthetic damage")
    volume_count(page, 2)


def region_masks(page, _manifest):
    """A region opens at its centroid, with only its own label and the mask recorded for the shown image."""
    start(page)
    world(page, -5.5, -5.5, 5.5)
    row(page, 1).click()
    title(page, 1)
    world(page, -1.5, -1.5, 1.5)
    expect(page.locator("#readout")).to_contain_text("region mask: 2")
    settled(page)
    go(page, -5.5, -5.5, 5.5)
    page.locator("#c-map").uncheck()
    shown(page, "image FLAIR", "region mask")
    expect(page.locator("#readout")).to_contain_text("region mask: 0")
    page.evaluate("() => { window.nativeAcceptanceViewer.opts.crosshairWidth = 0; }")
    page.locator("#gl").scroll_into_view_if_needed()
    go(page, -6, -6, 5.5)
    (red, green, blue), = sample(page, [[-5, -5, 5.5]])
    assert red == green == blue, f"The other region of the mask file is drawn: {red, green, blue}"
    go(page, -2, -2, 1.5)
    (red, green, blue), = sample(page, [[-1, -1, 1.5]])
    assert red > green, f"The region is not drawn: {red, green, blue}"

    page.locator("#c-background").select_option(label="T1")
    shown(page, "image T1", "region mask")
    expect(page.locator("#readout")).to_contain_text("region mask: 0")
    page.get_by_role("button", name="Jump to region centroid").click()
    world(page, -9.5, -9.5, 9.5)
    expect(page.locator("#readout")).to_contain_text("region mask: 1")


def early_layout(page, _manifest):
    """A layout chosen while the first layers are still loading is kept."""
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    observe_renderer(page)
    rid = region_id(page, 0)
    with hold_response(page, layer_path(rid, layers(page, rid)["FLAIR"]) + "/display"):
        page.get_by_role("tab", name="Regions").click()
        wait_held(page)
        page.locator("#c-slice").select_option("sagittal")
        page.locator("#c-radiological").check()
    shown(page, "image FLAIR", "region mask", MEAN)
    layout = page.evaluate("""() => {
      const {opts, sliceTypeSagittal} = window.nativeAcceptanceViewer;
      return [opts.sliceType === sliceTypeSagittal, opts.isRadiologicalConvention];
    }""")
    assert layout == [True, True], layout


def oblique(page, _manifest):
    start(page)
    row(page, 2).click()
    title(page, 2)
    shown(page, "image FLAIR", "region mask", MEAN)
    world(page, *OBLIQUE_CENTROID)
    page.locator("#c-reset").click()
    page.get_by_role("button", name="Jump to region centroid").click()
    world(page, *OBLIQUE_CENTROID)
    expect(page.locator("#readout")).to_contain_text("region mask: 1")
    warnings, background = page.locator("#layer-warnings"), page.locator("#c-background")
    expect(warnings).to_contain_text("image FLAIR: oblique orientation")
    # Coming back before another image has loaded keeps what is said about the shown one.
    rid = region_id(page, 2)
    with hold_response(page, layer_path(rid, layers(page, rid)["T1"])):
        background.select_option(label="T1")
        wait_held(page)
        background.select_option(label="FLAIR")
        shown(page, "image FLAIR", "region mask", MEAN)
        expect(warnings).to_contain_text("image FLAIR: oblique orientation")
    # The next image has another grid. The position in the world stays.
    background.select_option(label="T1")
    shown(page, "image T1", "region mask", MEAN)
    world(page, *OBLIQUE_CENTROID)
    expect(warnings).not_to_contain_text("image FLAIR")
    expect(warnings).to_contain_text(MEAN + ": oblique orientation")


def choices_stay(page, _manifest):
    """The next region shows the same image, zones and map, and a filter never hides the map that is shown."""
    start(page)
    background, habitat = page.locator("#c-background"), page.locator("#c-habitat")
    modality, feature, find = (page.locator("#c-map-" + name) for name in ("modality", "feature", "search"))
    background.select_option(label="T1")
    habitat.select_option("fixed_k2")
    legend = page.locator("#habitat-legend > span")
    expect(legend).to_have_text([f"label {value}" for value in range(1, 6)])
    swatches = "swatches => swatches.map(swatch => swatch.style.background)"
    colors = legend.locator("i").evaluate_all(swatches)
    assert len(set(colors[:4])) == 4 and "rgb(0, 0, 0)" not in colors, colors
    # The legend lists only the labels that the file has.
    habitat.select_option("adaptive_k1to3")
    expect(legend).to_have_text(["label 1", "label 4"])
    assert legend.locator("i").evaluate_all(swatches) == [colors[0], colors[3]]
    habitat.select_option("fixed_k2")
    expect(legend).to_have_count(5)
    modality.select_option("T1")
    feature.select_option(label=CONTRAST)
    shown(page, "image T1", "region mask", "habitat fixed_k2", CONTRAST)
    page.get_by_role("button", name="Whole-region features").click()
    page.locator("#t-whole-modality").select_option("T1")

    find.fill("firstorder")
    expect(feature.locator("option")).to_have_text([MEAN, CONTRAST])
    expect(feature.locator("option:checked")).to_have_text(CONTRAST)
    with page.expect_download() as download:
        page.get_by_role("button", name="Save PNG").click()
    assert download.value.suggested_filename.endswith("_" + CONTRAST + ".png"), download.value.suggested_filename
    find.fill("")
    page.wait_for_timeout(300)

    row(page, 2).click()
    title(page, 2)
    shown(page, "image T1", "region mask", "habitat fixed_k2", CONTRAST)
    expect(background.locator("option:checked")).to_have_text("T1")
    expect(habitat).to_have_value("fixed_k2")
    expect(page.locator("#t-whole-modality")).to_have_value("T1")
    expect(page.locator("#t-whole")).to_contain_text("17.5")

    # Opened feature groups stay open, and a filter opens the groups it finds.
    group = page.locator("#t-whole details", has_text="firstorder")
    expect(group).not_to_have_attribute("open", "")
    page.locator("#t-whole-search").fill("mean")
    expect(group).to_have_attribute("open", "")
    page.locator("#t-whole-search").fill("")
    expect(group).not_to_have_attribute("open", "")
    group.locator("summary").click()
    row(page, 0).click()
    expect(page.locator("#t-whole")).to_contain_text("13.5")
    expect(group).to_have_attribute("open", "")


def map_range(page, _manifest):
    start(page)
    low, high, lock = page.locator("#c-map-min"), page.locator("#c-map-max"), page.locator("#c-map-lock")
    modality, feature, warnings = page.locator("#c-map-modality"), page.locator("#c-map-feature"), page.locator("#layer-warnings")
    automatic = low.input_value(), high.input_value()
    window = "() => { const map = window.nativeAcceptanceViewer.volumes.at(-1); return [map.cal_min, map.cal_max]; }"
    # An impossible range is refused, says why, and changes nothing.
    before = page.evaluate(window)
    low.fill("1e6")
    low.press("Tab")
    expect(warnings).to_contain_text("Min must be below Max")
    assert page.evaluate(window) == before
    low.fill("20")
    low.press("Tab")
    expect(warnings).to_be_empty()
    chosen = page.evaluate(window)
    assert chosen[0] == 20
    page.locator("#c-map-cmap").select_option("plasma")
    assert page.evaluate("() => window.nativeAcceptanceViewer.volumes.at(-1).colormap") == "plasma"
    assert page.evaluate(window) == chosen

    # Without a map there is no range to keep, so the next map brings it.
    modality.select_option("")
    shown(page, "image FLAIR", "region mask")
    lock.check()
    modality.select_option("FLAIR")
    shown(page, "image FLAIR", "region mask", MEAN)
    assert (low.input_value(), high.input_value()) == automatic
    feature.select_option(label=CONTRAST)
    shown(page, "image FLAIR", "region mask", CONTRAST)
    assert (low.input_value(), high.input_value()) == automatic
    lock.uncheck()
    feature.select_option(label=MEAN)
    shown(page, "image FLAIR", "region mask", MEAN)
    feature.select_option(label=CONTRAST)
    shown(page, "image FLAIR", "region mask", CONTRAST)
    assert (low.input_value(), high.input_value()) != automatic


def map_colors(page, _manifest):
    """A map's lowest values have a color unless they are hidden on purpose, and missing ones never have one."""
    start(page)
    row(page, 1).click()
    title(page, 1)
    settled(page)
    low, hide = page.locator("#c-map-min"), page.locator("#c-map-threshold")
    page.locator("#c-mask").uncheck()
    points = [[-x, -5, 5] for x in range(4, 8)]
    go(page, *points[0])
    page.locator("#c-map-feature").select_option(label=CONTRAST)
    shown(page, "image FLAIR", CONTRAST)
    expect(low).to_have_value("-2")
    page.evaluate("() => { window.nativeAcceptanceViewer.opts.crosshairWidth = 0; }")
    page.locator("#gl").scroll_into_view_if_needed()
    readout = page.locator("#readout > div").last
    for point, value in zip(points, BANDS):
        go(page, *point)
        expect(readout).to_have_text(f"{CONTRAST}: {value}".replace("nan", "NaN"))

    def colors(empty):
        seen = sample(page, points)
        return seen, [max(abs(a - b) for a, b in zip(*pair)) > 12 for pair in zip(seen, empty)]

    page.locator("#c-map").uncheck()
    shown(page, "image FLAIR")
    image = sample(page, points)
    page.locator("#c-map").check()
    shown(page, "image FLAIR", CONTRAST)
    everywhere = [True, True, True, False]
    assert colors(image)[1] == everywhere, colors(image)
    low.fill("0")
    low.press("Tab")
    raised, drawn = colors(image)
    assert drawn == everywhere, (raised, image)
    hide.check()
    hidden, drawn = colors(image)
    assert drawn == [False, True, True, False] and hidden[1:3] == raised[1:3], (hidden, raised, image)
    go(page, *points[0])
    expect(readout).to_have_text(CONTRAST + ": -2")
    hide.uncheck()
    assert colors(image)[0] == raised

    # Without an image the map is the first layer, and stays empty where it has no value.
    rid = region_id(page, 1)
    refuse(page, layer_path(rid, layers(page, rid)["T1"]))
    page.locator("#c-background").select_option(label="T1")
    shown(page, CONTRAST)
    assert colors([(0, 0, 0)] * 4)[1] == everywhere, colors([(0, 0, 0)] * 4)


def layer_switches(page, _manifest):
    """Switching a layer off clears it from the readout and the table, and it returns to its place in the picture."""
    start(page)
    table = page.locator("#layer-info tr")
    mask, switch = page.locator("#c-mask"), page.locator("#c-map")

    def listed(name):
        return table.filter(has_text=name).locator("td").nth(2)

    expect(listed("region_mask")).to_have_text("yes")
    mask.uncheck()
    shown(page, "image FLAIR", MEAN)
    expect(listed("region_mask")).to_have_text("")
    mask.check()
    shown(page, "image FLAIR", "region mask", MEAN)
    page.locator("#c-background").select_option(label="T1")
    shown(page, "image T1", "region mask", MEAN)
    page.locator("#region-title").click()
    page.keyboard.press("o")
    shown(page, "image T1", "region mask")
    expect(switch).not_to_be_checked()
    expect(table.filter(has_text=MEAN)).to_have_count(0)
    page.keyboard.press("j")
    title(page, 1)
    volume_count(page, 2)
    page.keyboard.press("o")
    expect(switch).to_be_checked()
    volume_count(page, 3)


def region_list(page, _manifest):
    start(page)
    row(page, 1).focus()
    page.keyboard.press("Enter")
    title(page, 1)
    expect(row(page, 1)).to_have_attribute("aria-current", "true")
    row(page, 2).focus()
    page.keyboard.press("Space")
    title(page, 2)
    # Every stage's status counts when none is chosen.
    status, count = page.locator("#f-status"), page.locator("#region-count")
    status.select_option("skipped")
    expect(count).to_have_text("0 regions match")
    status.select_option("complete")
    expect(count).to_have_text("3 regions match")
    page.locator("#f-stage").select_option("habitat_features")
    expect(count).to_have_text("0 regions match")


def qc_rows(page, _manifest):
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="QC and provenance").click()
    count, table, more = page.locator("#q-count"), page.locator("#q-table tr"), page.locator("#q-more")
    expect(count).to_have_text("620 rows, the first 500 listed")
    more.focus()
    page.keyboard.press("Enter")
    expect(count).to_have_text("620 rows")
    expect(table).to_have_count(621)
    expect(table.last).to_contain_text("synthetic_619")
    expect(more).to_be_hidden()
    page.locator("#q-stage").select_option("whole")
    expect(count).to_have_text("0 rows")


def cohort_chart(page, _manifest):
    """The chart marks the selected region, also after another one is opened, and says when it has no value."""
    start(page)
    tabs, meta, feature = page.get_by_role("tab"), page.locator("#k-meta"), page.locator("#k-feature")

    def chart(name):
        feature.fill(name)
        page.locator("#k-go").click()

    tabs.filter(has_text="Cohort").click()
    page.locator("#k-modality").select_option("T1")
    chart("")
    expect(meta).to_have_text("Could not load: enter a feature column, such as original_firstorder_Mean")
    chart(ROI_FEATURES[0])
    expect(meta).to_contain_text("n=2, non-finite 1")
    expect(meta).to_contain_text("Selected region percentile rank 50.")
    tabs.filter(has_text="Regions").click()
    row(page, 1).click()
    title(page, 1)
    # A column that was typed but not shown yet does not replace the chart.
    tabs.filter(has_text="Cohort").click()
    expect(meta).to_contain_text("The selected region has no value here.")
    chart(MEAN)
    expect(meta).to_contain_text("Selected region percentile rank 50.")
    feature.fill(ROI_FEATURES[0])
    tabs.filter(has_text="Regions").click()
    row(page, 2).click()
    title(page, 2)
    tabs.filter(has_text="Cohort").click()
    expect(meta).to_contain_text("n=3, non-finite 0")
    expect(meta).to_contain_text("Selected region percentile rank 83.3333.")


def back_button(page, _manifest):
    """The page starts afresh after Back, so no control may keep its old value."""
    values = """() => [...document.querySelectorAll("input, select")].map(control =>
      control.type === "checkbox" ? control.checked : control.value)"""
    start(page)
    before = page.evaluate(values)
    page.locator("#c-mask").uncheck()
    page.locator("#c-map-opacity").fill("0.2")
    page.locator("#c-slice").select_option("axial")
    page.locator("#f-sort").select_option("voxels")
    page.goto("about:blank")
    page.go_back()
    start(page)
    assert page.evaluate(values) == before


def rescan(page, manifest):
    """Rescan also updates the tab that is open."""
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    tabs, again = page.get_by_role("tab"), page.get_by_role("button", name="Rescan")
    checks = manifest.parents[1] / "qc/whole_b32_qc.csv"
    tabs.filter(has_text="QC").click()
    expect(page.locator("#q-count")).to_contain_text("620 rows")
    write_csv(checks, [dict(check_id="synthetic_new", status="FAIL", unit_key="", message="Written later")])
    again.click()
    expect(page.locator("#q-table")).to_contain_text("synthetic_new")
    expect(page.locator("#q-count")).to_contain_text("621 rows")

    tabs.filter(has_text="Cohort").click()
    modality, method = page.locator("#k-modality"), page.locator("#k-method")
    expect(method).to_be_disabled()
    page.locator("#k-stage").select_option("habitat_features")
    expect(method).to_be_enabled()
    page.locator("#k-stage").select_option("whole")
    modality.select_option("T1")
    page.locator("#k-feature").fill(MEAN)
    page.keyboard.press("Enter")
    meta = page.locator("#k-meta")
    expect(meta).to_contain_text("modality T1: n=3")
    table = manifest.parents[1] / "tables/whole/b32/whole_region.csv"
    with table.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    write_csv(table, rows[:-1])
    original = manifest.read_bytes()
    edit_table(manifest, lambda rows: [*rows, {**rows[0], "modality": "T2"}])
    try:
        again.click()
        expect(modality.locator("option")).to_have_text(["FLAIR", "T1", "T2"])
        expect(modality).to_have_value("T1")
        expect(meta).to_contain_text("modality T1: n=2")
    finally:
        manifest.write_bytes(original)
        write_csv(table, rows)
        checks.unlink()


def vanished_region(page, manifest):
    """A rescan can find that the selected region has gone."""
    start(page)
    tabs, meta, again = page.get_by_role("tab"), page.locator("#k-meta"), page.get_by_role("button", name="Rescan")
    tabs.filter(has_text="Cohort").click()
    page.locator("#k-feature").fill(MEAN)
    page.locator("#k-go").click()
    expect(meta).to_contain_text("Selected region percentile rank")
    original = manifest.read_bytes()
    edit_table(manifest, lambda rows: [item for item in rows if item["region_id"] != KEYS[0][2]])
    try:
        again.click()
        expect(meta).not_to_contain_text("Selected region")
        expect(meta).to_contain_text("median")
        tabs.filter(has_text="Regions").click()
        expect(page.locator("#region-empty")).to_have_text("Could not load: the region is no longer in the manifest")
        expect(page.locator("#region-view")).to_be_hidden()
        # The next region opens with its image, mask and map.
        row(page, 0).click()
        title(page, 1)
        volume_count(page, 3)
    finally:
        manifest.write_bytes(original)


def integrity(page, _manifest):
    """--verify-integrity says when a region is opened that its files have changed."""
    start(page)
    warnings = page.locator("#layer-warnings")
    expect(warnings).to_contain_text(re.compile(r"^1 of \d+ files checked do not match"))
    page.get_by_role("button", name="Stages and QC").click()
    table = page.locator("#verify-result tr")
    expect(table.filter(has_text="NO")).to_have_text(re.compile("manifestT1image"))
    row(page, 1).click()
    title(page, 1)
    expect(warnings).to_contain_text("files checked do not match")


def long_list(page, _manifest):
    """The selected row stays in sight, and the page does not move to follow it."""
    page.wait_for_function("() => document.body.dataset.ready === 'true'")
    page.get_by_role("tab", name="Regions").click()
    heading = page.locator("#region-title")
    expect(heading).to_contain_text("lesion_000")
    heading.click()
    top = page.evaluate("scrollY")
    for _ in range(30):
        page.keyboard.press("j")
    expect(heading).to_contain_text("lesion_030")
    # Its image exists, but not in this study's folders.
    expect(page.locator("#c-background option:checked")).to_have_text("T1 (outside the study's folders)")
    expect(page.locator("#layer-warnings")).to_have_text(
        "image T1: the file is outside the study's data and output folders.")
    inside = page.evaluate("""() => {
      const list = document.getElementById("region-items"), row = list.querySelector(".selected");
      const frame = list.getBoundingClientRect(), box = row.getBoundingClientRect();
      return box.top >= frame.top - 1 && box.bottom <= frame.bottom + 1;
    }""")
    assert inside and page.evaluate("scrollY") == top
    # More rows do not move the list away from the place where they are added.
    listed = page.locator("#region-items")
    place = listed.evaluate("list => list.scrollTop = list.scrollHeight - list.clientHeight")
    page.get_by_role("button", name="Show more").click()
    expect(listed.locator("li")).to_have_count(210)
    assert abs(listed.evaluate("list => list.scrollTop") - place) < 1


CHECKS = (layer_errors, region_masks, early_layout, oblique, choices_stay, map_range, map_colors, layer_switches,
          region_list, qc_rows, cohort_chart, back_button, rescan, vanished_region)


def main(exe, *selected):
    with tempfile.TemporaryDirectory(prefix="rvz-manifest-layers-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        manifest, _ = tree(work / "tree")
        changed, _ = build_tree(work / "changed")
        write_volume(work / "changed/data/T1.nii.gz", texture(8))
        many = write_handmade_manifest(work / "many", [("sub-001", "ses-01", f"lesion_{i:03}") for i in range(210)],
                                       modalities=("T1",))
        edit_table(many, lambda rows: [{**item, "image_path": str(work / "changed/data/T1.nii.gz")}
                                       if item["region_id"] == "lesion_030" else item for item in rows])
        groups = ((manifest, [], CHECKS), (changed, ["--verify-integrity"], [integrity]), (many, [], [long_list]))
        assert set(selected) <= {check.__name__ for *_, checks in groups for check in checks}, selected
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        failures = []
        try:
            for source, options, checks in groups:
                checks = [check for check in checks if not selected or check.__name__ in selected]
                if not checks:
                    continue
                with server(exe, ["--manifest", source, *options], work) as url:
                    for check in checks:
                        try:
                            with page_at(browser, url) as page:
                                check(page, source)
                            print("passed", check.__name__, flush=True)
                        except Exception as error:
                            print("FAILED", check.__name__, str(error)[:1500], flush=True)
                            failures.append(check.__name__)
        finally:
            browser.close()
        assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), *sys.argv[2:])
