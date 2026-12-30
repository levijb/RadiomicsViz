"""Verify frame placement, correspondence, and scrubbing in real Chromium."""

import gzip
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import observe_renderer, page_at, position, resize, server
from fixtures import snapshot_tree, write_csv, write_json
from zone_click import assert_clear, assert_selected, assert_voxel, click_label, field, setup
from zone_fixtures import BLOCKED, KEY, fingerprint, indexed as indexed_zones


SHAPE = (13, 11, 9)
POINT = (8, 3, 4)
COS, SIN = math.sqrt(3) / 2, 0.5
WORLD = (11 + 8 * 1.4 * COS - 3 * 2.2 * SIN, -22 + 8 * 1.4 * SIN + 3 * 2.2 * COS, 30 + 4 * 3.1)
AFFINE = [[1.4 * COS, -2.2 * SIN, 0, 11], [1.4 * SIN, 2.2 * COS, 0, -22],
          [0, 0, 3.1, 30], [0, 0, 0, 1]]
WORLD_TEXT = ", ".join(str(round(axis, 3)) for axis in WORLD)
LONG_FAILURE = ("Synthetic ROI could not be read: its synthetic header declares a grid that does not match "
                "the background image, so this layer is not displayed")


def write_volume(path, data, affine=AFFINE, *, timing=False, image_type=nib.Nifti1Image):
    image = image_type(data, affine)
    image.header.set_xyzt_units("mm", "sec" if timing else "unknown")
    if timing:
        image.header.set_zooms((*image.header.get_zooms()[:3], 2.5))
        image.header["toffset"] = 1.25
    image.to_filename(path)
    return path


def write_index(path, artifacts):
    document = {
        "format": "radiomics-results", "version": 1,
        "run": {"id": "synthetic-frames", "producer": "fixture", "producer_version": "1",
                "protocol": {"id": "synthetic", "version": "1"}},
        "regions": [{"subject": "sub-001", "session": "ses-1", "roi": "roi-1", "artifacts": artifacts}],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def fixtures(root):
    root.mkdir()
    t1 = np.zeros((*SHAPE, 3), np.int16)
    for frame, value in enumerate((10, 20, 30)):
        t1[(*POINT, frame)] = value
    roi = np.zeros(SHAPE, np.uint8)
    roi[6:11, 2:7, 4] = 1
    labels = np.zeros((*SHAPE, 2), np.uint16)
    labels[7:10, 2:5, 4, 0] = 2
    labels[8:12, 3:7, 4, 1] = 7
    solo = np.repeat(labels[..., :1], 3, axis=3)
    solo[(*POINT, 2)] = 9
    limited = roi * 5
    write_volume(root / "t1.nii.gz", t1, timing=True)
    write_volume(root / "flair.nii", t1[..., 0] + 41)
    write_volume(root / "roi.nii", roi)
    write_volume(root / "zones.nii.gz", labels)
    write_volume(root / "unmapped.nii", solo)
    write_volume(root / "limited.nii", limited)

    def layer(aid, path, role, count=1, **fields):
        return {"id": aid, "path": path, "role": role, "frames": count, "space": "native", **fields}

    def mapping(values):
        return {"source": "t1", "overlay_frame_by_source_frame": values}

    layers = [
        layer("t1", "t1.nii.gz", "image", 3, modality="T1"),
        layer("flair", "flair.nii", "image", modality="FLAIR"),
        layer("roi", "roi.nii", "mask", name="Static ROI", sources=["t1"]),
        layer("zones", "zones.nii.gz", "labels", 2, name="Mapped labels", sources=["t1"],
              frame_map=mapping([0, None, 1])),
        layer("unmapped", "unmapped.nii", "labels", 3, name="Unmapped labels", sources=["t1"]),
        layer("limited", "limited.nii", "mask", name="Frame-specific mask", sources=["t1"],
              frame_map=mapping([None, 0, None])),
        layer("miscount", "zones.nii.gz", "labels", 3, name="Header count mismatch", sources=["t1"]),
    ]
    index = write_index(root / "results.json", layers)
    bad = [{**layer, "frame_map": mapping([0, None, 2])} if layer["id"] == "zones" else layer for layer in layers]
    invalid = write_index(shutil.copytree(root, root.with_name("invalid")) / "results.json", bad)
    return index, invalid


def go_to_landmark(page):
    for axis, value in zip("ras", WORLD):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    expect(position(page)).to_contain_text(WORLD_TEXT)


def frame(page, index):
    page.locator("#frame-index").fill(str(index))


def read(page, value, *overlays, direct=False, image=None):
    locator = page.locator("#readout")
    if direct:
        expected = [f"Position (RAS mm)  {WORLD_TEXT}", f"{image or 't1.nii.gz'}  {value}", *overlays]
        expect(locator).to_have_text("\n".join(expected), use_inner_text=True)
    else:
        expect(page.locator("#position")).to_have_text(f"Position (RAS mm)  {WORLD_TEXT}")
        expected = []
        background = page.locator("#background-readout")
        if image == "Unmapped labels":
            expected.append(f"{image}  |  Label: {value}")
            expect(background).to_be_empty()
        else:
            expect(background).to_have_text(f"t1.nii.gz  |  Voxel intensity: {value}")
        expect(locator).to_have_text("\n".join([*expected, *overlays]))


def direct(page):
    slider, position = page.locator("#frame-index"), page.locator("#frame-position")
    expect(position).to_have_text("1 / 3 · 1.25 sec")
    chooser = page.locator("#overlay")
    chooser.select_option(label="mask · roi.nii")
    expect(page.locator("#readout")).to_contain_text("roi.nii")
    expect(page.locator("#relationship")).to_be_empty()
    go_to_landmark(page)
    for index, value in enumerate((10, 20, 30)):
        frame(page, index)
        read(page, value, "roi.nii  1", direct=True)
        expect(position).to_have_text(f"{index + 1} / 3 · {1.25 + 2.5 * index} sec")
    print(f"Direct RAS ({WORLD_TEXT}): T1 10, 20, 30 and ROI 1; NIfTI time 1.25, 3.75, 6.25 sec.")
    canvas = page.locator("#gl")
    roi_pixels = canvas.screenshot()
    chooser.select_option("")
    read(page, 30, direct=True)
    assert canvas.screenshot() != roi_pixels, "The direct ROI did not change the rendered pixels."
    chooser.select_option(label="labels · unmapped.nii")
    expect(page.locator("#relationship")).to_contain_text("No confirmed frame correspondence")
    read(page, 30, direct=True)
    page.locator("#independent-overlay").check()
    expect(position).to_have_text("1 / 3")
    expect(slider).to_have_value("0")
    go_to_landmark(page)
    frame(page, 2)
    read(page, 9, direct=True, image="unmapped.nii")
    frame(page, 1)
    page.locator("#independent-overlay").uncheck()
    expect(position).to_have_text("3 / 3 · 6.25 sec")
    page.locator("#confirm-order").click()
    expect(page.locator("#readout")).to_contain_text("unmapped.nii")
    expect(page.locator("#relationship")).to_be_empty()
    go_to_landmark(page)
    read(page, 30, "unmapped.nii  9", direct=True)
    # In the same order, the two share the frame number.
    page.locator("#independent-overlay").check()
    expect(position).to_have_text("3 / 3")
    read(page, 9, direct=True, image="unmapped.nii")
    frame(page, 1)
    page.locator("#independent-overlay").uncheck()
    expect(position).to_have_text("2 / 3 · 3.75 sec")
    read(page, 20, "unmapped.nii  2", direct=True)
    print("Direct equal lengths: independence until separate same-order confirmation, then paired 30 / 9.")
    print("Inspecting an overlay on its own and coming back keeps the background's frame.")


def indexed(page):
    position, chooser = page.locator("#frame-position"), page.locator("#results-overlay")
    message, canvas = page.locator("#results-message"), page.locator("#gl")
    expect(position).to_have_text("1 / 3 · 1.25 sec")
    go_to_landmark(page)
    only_roi = []
    for index, value in enumerate((10, 20, 30)):
        frame(page, index)
        read(page, value, "Static ROI  |  Label: 1")
        only_roi.append(canvas.screenshot())

    chooser.select_option(label="Mapped labels")
    read(page, 30, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 7")
    final_pixels = canvas.screenshot()
    assert final_pixels != only_roi[2], "Mapped frame 1 did not affect the rendered canvas."
    frame(page, 1)
    read(page, 20, "Static ROI  |  Label: 1")
    expect(message).to_have_text("No overlay for this frame.")
    assert message.evaluate("node => !node.dataset.severity && !node.getAnimations().length")
    expect(page.locator("#zone-result")).to_be_empty()
    assert canvas.screenshot() == only_roi[1], "Null correspondence left overlay pixels."
    frame(page, 0)
    read(page, 10, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 2")
    assert canvas.screenshot() != only_roi[0], "Mapped frame 0 did not affect the rendered canvas."
    print(f"Indexed RAS ({WORLD_TEXT}): T1 10, 20, 30; ROI 1, 1, 1; mapped label 2, absent, 7.")
    print("Null-frame canvas matched the identical frame with only the static ROI.")

    data = page.request.get(urljoin(page.url, "/api/results")).json()["regions"][0]
    keys = {item["name"]: item["id"] for item in data["layers"]}
    layer_url = f"/api/results/{data['id']}/layer/{keys['Mapped labels']}"
    middle = page.request.get(urljoin(page.url, layer_url + f"?background={keys['T1']}&source_frame=1"))
    assert middle.status == 422 and middle.json()["message"] == "No overlay for this frame."
    assert "Declared frame count differs" in next(x["availability"] for x in data["layers"]
                                                  if x["id"] == keys["Header count mismatch"])

    # A genuine failure on the ROI must be prominent even with an intentional
    # gap in the selected overlay's correspondence.
    roi_pattern = f"**/layer/{keys['Static ROI']}?*source_frame=1*"
    page.route(roi_pattern, lambda route: route.fulfill(status=422, json={
        "error": "synthetic_failure", "message": "Synthetic ROI could not be read"
    }), times=1)
    frame(page, 1)
    read(page, 20)
    expect(message).to_have_text("Static ROI — Synthetic ROI could not be read")
    expect(message).to_have_attribute("data-severity", "warning")
    note = page.locator("#results-info")
    expect(note).to_have_text("No overlay for this frame.")
    assert note.evaluate("node => !node.dataset.severity && !node.getAnimations().length")
    frame(page, 0)
    read(page, 10, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 2")
    expect(note).to_be_empty()

    chooser.select_option(label="Frame-specific mask")
    read(page, 10, "Static ROI  |  Label: 1")
    expect(message).to_have_text("No overlay for this frame.")
    frame(page, 1)
    read(page, 20, "Static ROI  |  Label: 1", "Frame-specific mask  |  Label: 5")
    assert canvas.screenshot() != only_roi[1]
    frame(page, 2)
    read(page, 30, "Static ROI  |  Label: 1")
    assert canvas.screenshot() == only_roi[2]
    print("Static restriction [null, 0, null]: only middle frame displayed mask value 5 and changed pixels.")

    # On its own, an overlay starts at the frame that was shown, and leaving it goes back to the background's.
    chooser.select_option(label="Mapped labels")
    read(page, 30, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 7")
    page.locator("#independent-overlay").check()
    expect(position).to_have_text("2 / 2")
    frame(page, 0)
    expect(position).to_have_text("1 / 2")
    page.locator("#independent-overlay").uncheck()
    expect(position).to_have_text("3 / 3 · 6.25 sec")
    read(page, 30, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 7")

    chooser.select_option(label="Unmapped labels")
    expect(message).to_contain_text("No declared frame correspondence.")
    read(page, 30, "Static ROI  |  Label: 1")
    assert canvas.screenshot() == only_roi[2]
    page.locator("#independent-overlay").check()
    expect(position).to_have_text("1 / 3")
    go_to_landmark(page)
    frame(page, 2)
    read(page, 9, image="Unmapped labels")
    page.locator("#results-image").select_option(label="FLAIR")
    expect(position).to_be_hidden()
    expect(page.locator("#background-readout")).to_contain_text("flair.nii  |  Voxel intensity: ")
    # Switch back to the 4D source and restore the same independently known point.
    page.locator("#results-image").select_option(label="T1")
    chooser.select_option(label="Mapped labels")
    try:
        expect(position).to_have_text("1 / 3 · 1.25 sec")
    except AssertionError as error:
        raise AssertionError(message.inner_text()) from error
    go_to_landmark(page)
    read(page, 10, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 2")
    print("Equal-length indexed overlay stayed separate and independently displayed label 9. Static FLAIR hid frame controls.")

    frame(page, 1)
    read(page, 20, "Static ROI  |  Label: 1")
    # Keep the actual network response from the viewer until the last frame has
    # rendered. Reading a clone confirms that the earlier server body finished.
    page.evaluate("""path => {
      const fetchFrame = window.fetch;
      window.delayedFrame = {restore: () => { window.fetch = fetchFrame; }};
      window.fetch = async (input, ...options) => {
        const response = await fetchFrame(input, ...options);
        const url = new URL(input, location.href);
        const state = window.delayedFrame;
        if (url.pathname === path && url.searchParams.get("source_frame") === "0" && !state.held) {
          state.held = true;
          state.status = response.status;
          state.bytes = (await response.clone().arrayBuffer()).byteLength;
          await new Promise(resolve => { state.release = resolve; });
          state.delivered = true;
        }
        return response;
      };
    }""", layer_url)
    try:
        frame(page, 0)
        page.wait_for_function("() => Boolean(window.delayedFrame.release)", polling=25, timeout=6000)
        assert page.evaluate("[window.delayedFrame.status, window.delayedFrame.bytes]") == [200, 352 + 2 * math.prod(SHAPE)]
        frame(page, 2)
        read(page, 30, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 7")
        assert canvas.screenshot() == final_pixels
        page.evaluate("() => { window.delayedFrame.release(); }")
        page.wait_for_function("() => window.delayedFrame.delivered", polling=25, timeout=6000)
        page.wait_for_timeout(150)
        read(page, 30, "Static ROI  |  Label: 1", "Mapped labels  |  Label: 7")
        assert canvas.screenshot() == final_pixels, "A delayed earlier overlay changed the final pixels."
    finally:
        page.evaluate("() => { window.delayedFrame.release?.(); window.delayedFrame.restore(); }")
    print("Delivered the delayed frame-0 overlay after frame 2 rendered; final pixels and values stayed at 30 / 1 / 7.")


def notices(page):
    """Notices never move or resize the image area, and warnings stay readable over it."""
    chooser, canvas = page.locator("#results-overlay"), page.locator("#gl")
    message, info, loading = (page.locator("#" + name) for name in ("results-message", "results-info", "loading-status"))
    tray, fold = page.locator("#viewer-notices"), page.locator("#viewer-notices-fold")
    warning = "Static ROI — " + LONG_FAILURE
    expect(page.locator("#frame-position")).to_have_text("1 / 3 · 1.25 sec")
    observe_renderer(page)
    go_to_landmark(page)
    layers = page.request.get(urljoin(page.url, "/api/results")).json()["regions"][0]["layers"]
    roi = next(layer["id"] for layer in layers if layer["name"] == "Static ROI")
    page.route(f"**/layer/{roi}?*source_frame=1*", lambda route: route.fulfill(status=422, json={
        "error": "synthetic_failure", "message": LONG_FAILURE
    }))

    def unclipped(locator):
        return locator.evaluate("""node => {
          const box = node.getBoundingClientRect();
          return node.contains(document.elementFromPoint(box.left + 8, box.bottom - 4)) &&
            node.scrollWidth <= node.clientWidth && node.scrollHeight <= node.clientHeight;
        }""")

    boxes = {}
    for width in (540, 760, 1400):
        resize(page, width, 860)
        chooser.select_option(label="None")
        frame(page, 0)
        read(page, 10, "Static ROI  |  Label: 1")
        for notice in (message, info, loading):
            expect(notice).to_be_empty()
        expect(fold).to_be_hidden()
        boxes[width, "none"] = canvas.bounding_box()

        frame(page, 1)
        read(page, 20)
        expect(message).to_have_text(warning)
        expect(message).to_have_attribute("data-severity", "warning")
        expect(info).to_be_empty()
        assert unclipped(message), f"The long warning was cut off at {width} px."
        boxes[width, "warning"] = canvas.bounding_box()
        if width == 540:
            # The fold button tucks the overhanging lines away until a different warning arrives.
            expect(fold).to_have_attribute("aria-expanded", "true")
            fold.click()
            expect(fold).to_have_attribute("aria-expanded", "false")
            assert tray.evaluate("tray => tray.offsetHeight <= tray.parentElement.clientHeight")
            assert canvas.bounding_box() == boxes[width, "none"]
            frame(page, 0)
            read(page, 10, "Static ROI  |  Label: 1")
            frame(page, 1)
            read(page, 20)
            expect(fold).to_have_attribute("aria-expanded", "false")
            fold.click()
            expect(fold).to_have_attribute("aria-expanded", "true")
            assert unclipped(message)

        chooser.select_option(label="Mapped labels")
        read(page, 20)
        expect(message).to_have_text(warning)
        expect(info).to_have_text("No overlay for this frame.")
        # A load in progress adds the third notice the results header can show.
        page.evaluate("() => setViewerLoading(true)")
        expect(loading).to_have_text("Loading…")
        assert unclipped(message)
        assert info.evaluate("node => node.offsetHeight < 30"), "An information notice took more than one line."
        boxes[width, "several"] = canvas.bounding_box()
        page.evaluate("() => setViewerLoading(false)")
        expect(loading).to_be_empty()
        assert boxes[width, "none"] == boxes[width, "warning"] == boxes[width, "several"], {
            state: box for (size, state), box in boxes.items() if size == width}
        print(f"{width} x 860: #gl {boxes[width, 'none']} with no notice, the long warning, "
              "and warning + information + loading.")


def frame_zone_fixture(root):
    fixture = indexed_zones(root)
    document = json.loads(fixture.source.read_text(encoding="utf-8"))
    region = document["regions"][1]
    t1, _, labels, _ = region["artifacts"]
    for artifact, count in ((t1, 3), (labels, 2)):
        path = root / artifact["path"]
        original = nib.load(path)
        data = np.asarray(original.dataobj).copy()
        sequence = np.stack([data + 10 * frame if artifact == t1 else data for frame in range(count)], axis=-1)
        write_volume(path, sequence, original.affine)
        artifact.update(frames=count, producer_fingerprint=fingerprint(path))
    labels["frame_map"] = {"source": "t1", "overlay_frame_by_source_frame": [0, None, 1]}
    table, = document["artifacts"]
    independent = fixture.table.with_name("frame-independent.csv")
    document["artifacts"].append({**table, "id": "frame-independent", "path": independent.relative_to(root).as_posix(),
                                  "row_key": table["row_key"].copy()})
    table["row_key"].append("source_frame")
    selector, flair_selector, _ = region["table_rows"]
    region["table_rows"] = [{**selector, "key": [*selector["key"], frame]} for frame in ("2", "0")]
    region["table_rows"].append({**flair_selector, "table": "frame-independent"})
    write_json(fixture.source, document)
    base, flair, *_ = fixture.rows()
    early = {"source_frame": "0", **base}
    late = {**early, "source_frame": "2", fixture.feature: "18.75"}
    write_csv(fixture.table, [late, early])
    write_csv(independent, [flair])
    return fixture, early, late


def frame_zones(page, fixture, early, late):
    setup(page, fixture)
    data = page.request.get(urljoin(page.url, "/api/results")).json()
    region = next(region for region in data["regions"] if tuple(region["key"]) == KEY)
    ids = {layer["name"]: layer["id"] for layer in region["layers"]}
    zone_path = f"/api/results/{region['id']}/layer/{ids['Fixed k2']}/zone"

    def recorded(index, *, source="T1", modality="T1"):
        query = urlencode({"label": 2, "modality": modality, "background": ids[source], "source_frame": index})
        return page.request.get(urljoin(page.url, zone_path + "?" + query))

    def assert_value(index, value):
        result = recorded(index)
        assert result.status == 200, result.text()
        row = result.json()
        assert row["identity"]["source_frame"] == str(index)
        assert row["measurements"] == [{"feature": fixture.feature, "value": value}]

    def assert_error(response, diagnostic):
        assert response.status == 422, response.text()
        row = response.json()
        assert diagnostic in row["message"] and "measurements" not in row, row

    def click(index, value):
        click_label(page, 3)
        assert_voxel(page, 2, 3)
        assert_selected(page, zone=fixture.zone, name="central_habitat", label=2, modality="T1",
                        status="Complete", reason="", value=value)
        expect(field(page, "source_frame")).to_have_text(str(index))

    assert_value(0, "12.5")
    assert_value(2, "18.75")
    assert_error(recorded(1), "No overlay for this frame")
    assert_error(recorded(0, source="FLAIR"), "No declared frame correspondence")
    unscoped = page.request.get(urljoin(page.url, zone_path + "?label=2&modality=T1"))
    assert_error(unscoped, "require the declared source image and frame")
    click(0, "12.5")
    frame(page, 1)
    expect(page.locator("#results-message")).to_have_text("No overlay for this frame.")
    expect(page.locator("#zone-selection")).to_be_hidden()
    expect(page.locator("#zone-result")).to_be_empty()
    frame(page, 2)
    expect(page.locator("#zone-selection")).to_be_visible()
    click(2, "18.75")
    print("API and canvas at RAS (3, 3, 4), label 2: source frame 0 gives 12.5; source frame 2 gives 18.75.")

    first = recorded(0, modality="FLAIR")
    last = recorded(2, modality="FLAIR")
    assert first.ok and last.ok and first.json() == last.json()
    assert "source_frame" not in last.json()["identity"]
    page.locator("#zone-modality").select_option("FLAIR")
    assert_selected(page, zone=fixture.zone, name="central_habitat", label=2, modality="FLAIR",
                    status="Blocked", reason=BLOCKED, value="")
    expect(field(page, "source_frame")).to_have_count(0)
    page.locator("#zone-modality").select_option("T1")
    click(2, "18.75")
    print("The frame-independent FLAIR row kept its Blocked status and reason on the 4D source.")

    missing = "No recorded row matches the selected key."
    write_csv(fixture.table, [early])
    assert_error(recorded(2), missing)
    assert_value(0, "12.5")
    click_label(page, 3)
    assert_clear(page, missing)
    assert_voxel(page, 2, 3)

    held = []

    def hold_early(route):
        query = parse_qs(urlsplit(route.request.url).query)
        if query.get("source_frame") == ["0"]:
            assert query.get("background") == [ids["T1"]], query
            result = route.fetch(timeout=6000)
            assert result.ok and result.json()["measurements"][0]["value"] == "12.5", result.text()
            held.append((route, result))
        else:
            route.continue_()

    page.route("**/zone?*", hold_early)
    try:
        frame(page, 0)
        expect(page.locator("#zone-selection")).to_be_visible()
        click_label(page, 3)
        expect(page.locator("#zone-message")).to_have_text("Reading recorded row…")
        frame(page, 2)
        expect(page.locator("#zone-selection")).to_be_visible()
        click_label(page, 3)
        assert_clear(page, missing)
        assert len(held) == 1
        route, result = held.pop()
        with page.expect_response(lambda response: response.url == route.request.url, timeout=6000) as pending:
            route.fulfill(response=result)
        pending.value.finished()
        page.wait_for_timeout(150)
        assert_clear(page, missing)
        assert_voxel(page, 2, 3)
    finally:
        for route, _ in held:
            route.abort()
        page.unroute("**/zone?*", hold_early)
    print("After deleting only the frame-2 CSV row, the API and canvas reported no matching row. Delayed 12.5 stayed cleared.")

    write_csv(fixture.table, [late, early, late])
    duplicate = "Duplicate rows match the selected key."
    assert_error(recorded(2), duplicate)
    assert_value(0, "12.5")
    click_label(page, 3)
    assert_clear(page, duplicate)
    assert_voxel(page, 2, 3)
    print("A duplicate full frame-2 key cleared the selection; the frame-0 key still returned 12.5.")


def budgets(exe, browser, work, root):
    data = np.stack([np.full((8, 8, 8), value, np.uint8) for value in range(12)], axis=3)
    compressed = write_volume(root / "long.nii.gz", data, np.eye(4), image_type=nib.Nifti2Image)
    env = dict(os.environ, RADIOMICVIZ_FRAME_FRAME_BYTES="1024", RADIOMICVIZ_FRAME_EXPANDED_BYTES="4096",
               RADIOMICVIZ_FRAME_LIVE_BYTES="70000", RADIOMICVIZ_FRAME_CACHE_BYTES="2200")
    with server(exe, ["--simple", "--image", compressed], work, env=env) as url, page_at(browser, url) as page:
        readout, position = page.locator("#readout"), page.locator("#frame-position")
        print("Gzip limits in bytes: 1024 per frame, 4096 expanded, 70000 live, 2200 retained.")
        expect(position).to_have_text("1 / 12")
        expect(readout).to_contain_text("long.nii.gz  0")
        layer = page.request.get(urljoin(page.url, "/api/files")).json()[0]
        uri = urljoin(page.url, f"/api/files/{layer['id']}?revision={layer['revision']}&frame=")

        def measured(index, *, hit):
            response = page.request.get(uri + str(index))
            assert response.ok, response.text()
            headers = response.headers
            size = len(response.body())
            assert size == 1056
            result = [int(headers["x-frame-" + name]) for name in ("expanded", "live-bound", "cache-bytes", "cache-hit")]
            expanded, live, cache, cached = result
            assert expanded == (0 if hit else 544 + (index + 1) * 512)
            assert size <= live <= 70000 and size <= cache <= 2200 and cached == hit, result
            print(f"Gzip frame {index}: packet {size}, expanded {expanded}, live bound {live}, cache {cache}, hit {cached} bytes/flag.")

        measured(0, hit=True)
        for index in (1, 2, 3):
            with page.expect_response(lambda result: f"&frame={index}" in result.url) as browser_response:
                frame(page, index)
            response = browser_response.value
            assert response.ok and int(response.headers["x-frame-expanded"]) == 544 + (index + 1) * 512
            assert int(response.headers["x-frame-live-bound"]) <= 70000
            assert int(response.headers["x-frame-cache-bytes"]) <= 2200
            expect(readout).to_contain_text(f"long.nii.gz  {index}")
            print(f"Gzip scrub frame {index}: expanded {response.headers['x-frame-expanded']} bytes, "
                  f"live bound {response.headers['x-frame-live-bound']} bytes.")
            measured(index, hit=True)
        measured(0, hit=False)
        frame(page, 11)
        expect(page.locator("#relationship")).to_have_text(
            "Frame 12 lies too far into this compressed file (6,688 bytes expanded, the limit is 4,096). "
            "An uncompressed copy (.nii) shows all frames.")
        expect(position).to_have_text("Frame 12 unavailable")
        expect(readout).to_be_empty()
        print("Valid compressed frame 11 refused before expansion (6688 required, 4096 allowed).")

    large, shape = root / "large.nii.gz", (256, 256, 60)
    header = nib.Nifti1Image(np.zeros((1, 1, 1, 1), np.float32), np.eye(4)).header
    header.set_data_shape((*shape, 20))
    header.set_xyzt_units("mm", "sec")
    header["vox_offset"] = 352
    with large.open("wb") as stream:
        stream.write(gzip.compress(header.binaryblock + bytes(4)))
        for value in range(1, 21):
            stream.write(gzip.compress(np.full(shape, value, np.float32).tobytes(), 1))
    with server(exe, ["--simple", "--image", large], work) as url, page_at(browser, url) as page:
        expect(page.locator("#frame-position")).to_contain_text("1 / 20")
        frame(page, 19)
        expect(page.locator("#frame-position")).to_contain_text("20 / 20")
        expect(page.locator("#readout")).to_contain_text("large.nii.gz  20")
        print("Without lower limits, the last frame of a compressed file is shown that expands to 300 MiB.")


def main(exe):
    with tempfile.TemporaryDirectory(prefix="rvz-frames-") as temp, sync_playwright() as runtime:
        work = Path(temp)
        root = work / "synthetic"
        index, invalid = fixtures(root)
        before = snapshot_tree(root)
        browser = runtime.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        with server(exe, ["--simple", "--image", root / "t1.nii.gz", "--mask", root / "roi.nii",
                          "--labels", root / "unmapped.nii"], work) as url, page_at(browser, url) as page:
            direct(page)
        with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
            indexed(page)
        with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
            notices(page)
        failed = subprocess.run([exe, "view", "--results", invalid, "--no-browser"], cwd=work,
                                capture_output=True, text=True, timeout=20)
        assert failed.returncode != 0 and "frame mapping length or indices" in failed.stderr, failed
        print("Out-of-range frame map rejected with a diagnostic at index opening.")
        assert snapshot_tree(root) == before
        zone_fixture, early, late = frame_zone_fixture(work / "frame-zones")
        with server(exe, zone_fixture.args, work) as url, page_at(browser, url) as page:
            frame_zones(page, zone_fixture, early, late)
        budgets(exe, browser, work, root)
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1])
