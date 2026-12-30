"""Probe installed manual map composition and physically anchored pane navigation."""

import base64
import json
import math
import re
import sys
import tempfile
from pathlib import Path

import numpy as np
import SimpleITK as sitk
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, observe_renderer, page_at, resize, server, viewer_process
from fixtures import write_volume
from frames_4d import WORLD, fixtures, frame, go_to_landmark
from manual_workspace import SHAPE, displayed, footer, pick, ready, sample, snapshot, volume
from open_viewer import PICKER_DRIVER
from results_workspace import lit_pixel_fraction, phantom
from zone_click import assert_selected, setup
from zone_fixtures import RAS_DIRECTION, fingerprint


def opacity_slider(panel):
    """A map's panel has sliders for its contrast and threshold too."""
    return panel.get_by_role("slider", name=re.compile(" opacity$"))


def settle(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def goto(page, world):
    for axis, value in zip("ras", world):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    expect(page.locator("#world-status")).to_be_empty()


def profile(page, range_, label):
    result = range_.evaluate("""async range => {
        const viewer = window.nativeAcceptanceViewer;
        const original = viewer.updateGLVolume;
        let calls = 0;
        viewer.updateGLVolume = function(...args) { calls++; return original.apply(this, args); };
        const start = performance.now();
        try {
          for (let n = 1; n <= 20; n++) {
            range.value = n / 20;
            range.dispatchEvent(new Event("input", {bubbles: true}));
          }
          range.dispatchEvent(new Event("change", {bubbles: true}));
          const eventTime = performance.now() - start;
          await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
          return {calls, eventTime, paintTime: performance.now() - start};
        } finally {
          viewer.updateGLVolume = original;
        }
    }""")
    assert result["calls"] == 1, result
    expect(range_).to_have_value("1")
    print(f"{label} 20-input opacity burst {result}")


def drag_opacity(page, control, *, render_3d):
    control.fill("0.05")
    settle(page)
    before = page.locator("#gl").screenshot()
    control.evaluate("""range => {
      const viewer = window.nativeAcceptanceViewer;
      const update = viewer.updateGLVolume, draw3D = viewer.draw3D;
      const trace = window.opacityTrace = {values: [], renders: 0};
      viewer.updateGLVolume = function(...args) {
        trace.values.push(viewer.volumes.at(-1).opacity);
        return update.apply(this, args);
      };
      viewer.draw3D = function(...args) {
        trace.renders++;
        return draw3D.apply(this, args);
      };
      trace.restore = () => { viewer.updateGLVolume = update; viewer.draw3D = draw3D; };
    }""")
    try:
        bounds = control.bounding_box()
        x, y, width = bounds["x"], bounds["y"] + bounds["height"] / 2, bounds["width"]
        page.mouse.move(x + width * 0.08, y)
        page.mouse.down()
        page.mouse.move(x + width * 0.93, y, steps=20)
        page.mouse.up()
        settle(page)
        value = float(control.input_value())
        trace = page.evaluate("() => ({values: opacityTrace.values, renders: opacityTrace.renders})")
        assert 0.8 < value <= 1 and trace["values"][-1] == value, trace
        assert (trace["renders"] > 0) == render_3d, trace
        assert page.locator("#gl").screenshot() != before
        control.press("Home")
        settle(page)
        assert page.evaluate("opacityTrace.values.at(-1)") == 0
        control.press("End")
        settle(page)
        assert page.evaluate("opacityTrace.values.at(-1)") == 1
        print(f"{len(trace['values'])} GL updates, {trace['renders']} volume renders, final drag opacity {value:g}")
    finally:
        page.evaluate("opacityTrace.restore()")


def map_over_mask(page, roles, points, values):
    roi, labels, quantitative = roles
    for panel in roles:
        opacity_slider(panel).fill("1")
    readout = page.locator("#readout")
    for point, value in zip(points, values):
        goto(page, point)
        expect(readout).to_contain_text("Label: 1")
        expect(readout).to_contain_text("Label: 7")
        if value == "outside":
            expect(readout).not_to_contain_text("Voxel value")
        else:
            expect(readout).to_contain_text(f"Voxel value: {value}")
    settle(page)
    combined = sample(page, points)
    quantitative.get_by_role("checkbox", name="Show layer").uncheck()
    settle(page)
    mask_pixels = sample(page, points)
    quantitative.get_by_role("checkbox", name="Show layer").check()
    for layer in (roi, labels):
        layer.get_by_role("checkbox", name="Show layer").uncheck()
    settle(page)
    map_pixels = sample(page, points)
    for index, value in enumerate(values):
        if value in {"outside", "NaN"}:
            assert combined[index] == mask_pixels[index] != map_pixels[index], (value, combined, mask_pixels, map_pixels)
        else:
            assert combined[index] == map_pixels[index] != mask_pixels[index], (value, combined, mask_pixels, map_pixels)
    for layer in (roi, labels):
        layer.get_by_role("checkbox", name="Show layer").check()
    settle(page)
    return combined


def manual(browser, work, python):
    folder = work / "loose"
    base = volume(folder, "T1.nii", np.indices(SHAPE).sum(axis=0).astype(np.int16))
    other = volume(folder, "T1 alternate with a long descriptive synthetic filename.nii", np.ones(SHAPE, np.int16))
    roi = volume(folder, "ROI.nii", np.ones(SHAPE, np.uint8))
    labels = volume(folder, "Segmentation.nii", np.full(SHAPE, 7, np.uint8))
    xyz = np.full((5, 11, 11), 41.25, np.float32)
    xyz[:, 4, 4] = 0
    xyz[:, 3, 3] = -15
    xyz[:, 5, 5] = np.nan
    # The crop covers RAS x,y from -1 through 9 on a 1-mm grid.
    scalar = write_volume(folder / "Offset map.nrrd", xyz, origin=(1, 1, -2), direction=RAS_DIRECTION)
    roles = [roi.name, labels.name, scalar.name]
    points = [(5, 5, 0), (3, 3, 0), (2, 2, 0), (4, 4, 0), (-5, -5, 0)]
    values = [41.25, 0, -15, "NaN", "outside"]
    choices = work / "manual-choices.json"
    choices.write_text(json.dumps({
        "image": [[base], [], [other]], "segmentation": [[roi, labels], [roi, labels]],
        "map": [[scalar], [scalar]],
    }, default=str), encoding="utf-8")
    with viewer_process([python, "-I", "-c", PICKER_DRIVER, choices, work / "manual-calls"], work) as url:
        with page_at(browser, url) as page:
            pick(page, "Open background image…")
            ready(page, base.name)
            pick(page, "Add mask / segmentation…")
            displayed(page, labels.name)
            pick(page, "Add file…")
            panels = [displayed(page, name) for name in roles]
            goto(page, (5, 5, 0))
            profile(page, opacity_slider(panels[-1]), "Manual")
            original = map_over_mask(page, panels, points, values)
            goto(page, (5, 5, 0))
            snapshot(page, "opaque-map-with-two-masks")

            shared_zoom = page.locator("#results-zoom")
            shared_zoom.fill("1.2")
            wheel(page, screen(tile_state(page), (5, 5, 0), 2), key="Control")
            kept = tile_state(page)
            with page.expect_response("**/api/open/image") as canceled:
                pick(page, "Open background image…")
            assert canceled.value.json()["cancelled"]
            assert tile_state(page) == kept

            pick(page, "Open background image…")
            ready(page, other.name)
            expect(shared_zoom).to_have_value("1.2")
            goto(page, (0, 0, 0))
            assert math.isclose(tile_state(page)["camera"][3], 1.2)
            page.get_by_role("button", name="Reset zoom").click()
            pick(page, "Add file…")
            displayed(page, scalar.name)
            pick(page, "Add mask / segmentation…")
            assert map_over_mask(page, [displayed(page, name) for name in roles], points, values)[0] == original[0]

            page.locator("#manual-background").select_option(label=base.name)
            ready(page, base.name)
            panels = [displayed(page, name) for name in roles]
            assert map_over_mask(page, panels, points, values) == original
            panels[-1].locator(".color-trigger").click()
            panels[-1].get_by_role("button", name="Inferno", exact=True).click()
            recolored = map_over_mask(page, panels, points, values)
            assert recolored[0] != original[0]
            opacity_slider(panels[-1]).fill("0.5")
            expect(panels[-1].locator(".manual-style > label output")).to_have_text("0.50")
            settle(page)
            blended, = sample(page, points[:1])
            panels[-1].get_by_role("checkbox", name="Show layer").uncheck()
            settle(page)
            mask_only, = sample(page, points[:1])
            assert blended not in (mask_only, recolored[0])
            panels[-1].get_by_role("checkbox", name="Show layer").check()
            settle(page)
            assert sample(page, points[:1]) == [blended]
            goto(page, (5, 5, 0))
            expect(page.locator("#readout")).to_contain_text("Voxel value: 41.25")
            expect(page.locator("#readout")).to_contain_text("Label: 7")
            footer(page)
            page.locator("#results-sidebar").evaluate("element => { element.scrollTop = 0; }")
            snapshot(page, "wide-toolbar-and-footer")
            page.set_viewport_size({"width": 540, "height": 860})
            footer(page, narrow=True)
            snapshot(page, "narrow-toolbar-and-footer")
            for width, height in ((1800, 820), (1200, 900)):
                page.set_viewport_size({"width": width, "height": height})
                settle(page)
                drag_opacity(page, opacity_slider(panels[-1]), render_3d=width == 1200)


def tile_state(page):
    return page.evaluate("""() => {
        const nv = window.nativeAcceptanceViewer;
        const box = nv.canvas.getBoundingClientRect();
        return {
          bounds: [box.left, box.top, box.width / nv.canvas.width, box.height / nv.canvas.height],
          tiles: nv.screenSlices.map(t => ({
            type: t.axCorSag, rect: [...t.leftTopWidthHeight], fov: [...t.fovMM], origin: [...t.leftTopMM]
          })),
          slots: nv.customLayout?.map(tile => [...tile.position]),
          camera: [...nv.scene.pan2Dxyzmm]
        };
    }""")


def screen(state, point, plane):
    # Project independently using the fixture's RAS axes and the rendered pane's
    # measured pixels per mm. The click target never goes through frac2canvas.
    axes = ((0, 1), (0, 2), (1, 2))
    tile = next(tile for tile in state["tiles"] if tile["type"] == plane)
    left, top, w, h = tile["rect"]
    u, v = (point[axis] for axis in axes[plane])
    x = left + w * (u - tile["origin"][0]) / tile["fov"][0]
    y = top + h * (1 - (v - tile["origin"][1]) / tile["fov"][1])
    bx, by, sx, sy = state["bounds"]
    return bx + x * sx, by + y * sy


def wheel(page, point, *, key=None, horizontal=False):
    """Turn the wheel over a point, with Shift or Control held if asked. Some browsers report the wheel with
    Shift as a sideways one."""
    page.mouse.move(*point)
    if key:
        page.keyboard.down(key)
    try:
        page.mouse.wheel(-95 if horizontal else 0, 0 if horizontal else -95)
    finally:
        if key:
            page.keyboard.up(key)
    settle(page)


def assert_sagittal_directions(page):
    assert page.evaluate("""() => {
      const nv = window.nativeAcceptanceViewer;
      const canvas = document.getElementById("slice-crosshairs");
      const ctx = canvas.getContext("2d");
      const fill = ctx.fillText;
      const evidence = [];
      ctx.fillText = function(letter, x, y) {
        evidence.push({letter, x, y});
        fill.call(this, letter, x, y);
      };
      try { nv.drawScene(); } finally { ctx.fillText = fill; }
      const [x,y,w,h] = nv.screenSlices.find(tile => tile.axCorSag === nv.sliceTypeSagittal).leftTopWidthHeight;
      const directions = evidence.filter(item => Math.abs(item.x - x - w / 2) < 1 &&
        item.y >= y && item.y <= y + h && ["I","S"].includes(item.letter));
      return directions.length === 2 && directions.some(item => item.letter === "I" && item.y > y + h * .8) &&
        directions.some(item => item.letter === "S" && item.y < y + h * .2);
    }""")


def guides(page, *, image_name="rotated-3d-guides"):
    page.locator("#results-3d").click()
    crosshairs = page.locator("#results-crosshairs")
    crosshairs.uncheck()
    baseline = base64.b64encode(page.locator("#gl").screenshot()).decode("ascii")
    crosshairs.check()
    widths = page.evaluate("""() => {
      const viewer = window.nativeAcceptanceViewer;
      const context = document.getElementById("slice-crosshairs").getContext("2d");
      const stroke = context.stroke;
      const widths = [];
      context.stroke = function(...args) {
        widths.push(this.lineWidth);
        return stroke.apply(this, args);
      };
      try { viewer.drawScene(); } finally { context.stroke = stroke; }
      return {widths, scale: viewer.canvas.width / viewer.canvas.clientWidth};
    }""")
    assert len(widths["widths"]) == 1 and math.isclose(widths["widths"][0], widths["scale"], rel_tol=1e-4), widths
    evidence = page.evaluate("""async png => {
        const layer = document.getElementById("slice-crosshairs");
        const paint = layer.getContext("2d").getImageData(0,0,layer.width,layer.height).data;
        const img = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
        const reference = document.createElement('canvas');
        reference.width=layer.width; reference.height=layer.height;
        const ctx=reference.getContext("2d");
        ctx.drawImage(img,0,0,layer.width,layer.height);
        const tissue=ctx.getImageData(0,0,layer.width,layer.height).data;
        let inside=0,outside=0;
        for (let i=0;i<paint.length;i+=4) {
          if (paint[i]<188 || paint[i]>194 || paint[i+1] || paint[i+2] || paint[i+3]<150) continue;
          if (tissue[i]+tissue[i+1]+tissue[i+2]>50) inside++;
          if (tissue[i]+tissue[i+1]+tissue[i+2]<6) outside++;
        }
        return {inside,outside};
    }""", baseline)
    assert min(evidence.values()) > 4, evidence
    overlay = page.locator("#slice-crosshairs")
    original = overlay.evaluate("canvas => canvas.toDataURL()")
    page.evaluate("""() => {
        const nv = window.nativeAcceptanceViewer;
        nv.setRenderAzimuthElevation(nv.scene.renderAzimuth + 29, nv.scene.renderElevation + 17);
    }""")
    assert overlay.evaluate("canvas => canvas.toDataURL()") != original
    crosshairs.uncheck()
    assert overlay.evaluate("""canvas => !canvas.getContext("2d")
        .getImageData(0,0,canvas.width,canvas.height).data.some(x=>x)""")
    crosshairs.check()
    page.locator("#results-zoom").fill("1.65")
    snapshot(page, image_name)
    page.locator("#results-multi").click()


def indexed(browser, work, exe):
    root = work / "indexed"
    fixture, _, means = phantom(root)
    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    region, = spec["regions"]
    roi = next(layer for layer in region["artifacts"] if layer["id"] == "roi")
    mask = sitk.ReadImage(str(root / roi["path"]))
    crop = sitk.RegionOfInterest(mask, [5, 5, 5], [50, 38, 40])
    values = sitk.GetImageFromArray(np.full((5, 5, 5), 41.25, np.float32))
    values.CopyInformation(crop)
    path = root / "cropped-feature.nrrd"
    sitk.WriteImage(values, str(path))
    region["artifacts"].append({"id": "feature", "name": "Cropped feature", "role": "map", "space": "native",
                                "path": path.name, "sources": ["t1"], "producer_fingerprint": fingerprint(path)})
    fixture.source.write_text(json.dumps(spec), encoding="utf-8")
    with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url, device_scale_factor=2) as page:
        setup(page, fixture)
        page.set_viewport_size({"width": 1200, "height": 900})
        # Independent voxel [52,40,42] under the phantom's recorded RAS affine.
        target = (33.2, 69, 59.2)
        goto(page, target)
        page.locator("#results-zoom").fill("1.35")
        state = tile_state(page)
        scale = [abs(tile["rect"][2] / tile["fov"][0]) for tile in state["tiles"] if tile["type"] <= 2]
        assert max(scale) - min(scale) < 0.01, scale
        assert len({round(slot[2], 8) for slot in state["slots"]}) == 1
        assert_sagittal_directions(page)
        snapshot(page, "balanced-panes-sagittal-I")
        refs = [(31.0, 66.2, 59.2), (31.0, 69, 57.6), (33.2, 66.2, 57.6)]
        for plane, reference in enumerate(refs):
            goto(page, reference)
            base = tile_state(page)
            anchor = screen(base, reference, plane)
            wheel(page, anchor, key="Control")
            zoomed = tile_state(page)
            expect(page.locator("#results-zoom")).to_have_value("1.35")
            expect(page.locator("#position")).to_contain_text(", ".join(f"{v:g}" for v in reference))
            for old,new in zip(base["tiles"], zoomed["tiles"]):
                if old["type"] == plane:
                    assert new["fov"][0] < old["fov"][0]
                else:
                    assert new == old
            assert math.dist(screen(zoomed, reference, plane), anchor) < 1.5
            page.mouse.click(*screen(zoomed, target, plane))
            expect(page.locator("#position")).to_have_text("Position (RAS mm)  33.2, 69, 59.2")
            expect(page.locator("#readout")).to_contain_text("Fixed k2  |  Label: 2")
            expect(page.locator("#background-readout")).to_contain_text("Voxel intensity: 156")
            assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                            status="Complete", reason="", value=means["T1"])
            if plane == 2:
                snapshot(page, "sagittal-only-zoom")
                resize(page, 1450, 850)
                page.mouse.click(*screen(tile_state(page), target, plane))
                assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value=means["T1"])
            # The wheel alone moves one slice, and the pane keeps its zoom.
            position = lambda: [float(v) for v in
                                page.locator("#position").inner_text().split(")")[1].split(",")]
            fields = lambda state: [tile["fov"][0] for tile in state["tiles"] if tile["type"] <= 2]
            before = tile_state(page)
            wheel(page, screen(before, target, plane))
            after = tile_state(page)
            assert all(math.isclose(a, b, abs_tol=1e-4) for a, b in zip(fields(after), fields(before))), (before, after)
            assert fields(after)[[tile["type"] for tile in after["tiles"]].index(plane)] < min(
                tile["fov"][0] for tile in base["tiles"] if tile["type"] == plane) - 1e-3
            coords, axis = position(), 2 - plane
            one = coords[axis] - target[axis]
            assert math.isclose(abs(one), (1.6, 1.4, 1.1)[plane], abs_tol=.002)
            # With Shift it moves five slices the same way, also where the browser reports a sideways wheel.
            wheel(page, screen(after, target, plane), key="Shift", horizontal=plane == 2)
            assert math.isclose(position()[axis] - coords[axis], 5 * one, abs_tol=.01), (coords, position())
            assert all(math.isclose(a, b, abs_tol=1e-4) for a, b in zip(fields(tile_state(page)), fields(before)))
            # A change of the shared zoom returns every pane to it.
            for shared in ("1.3", "1.35"):
                page.locator("#results-zoom").fill(shared)
            settle(page)
            assert all(math.isclose(a, b, abs_tol=1e-4) for a, b in zip(fields(tile_state(page)), fields(base)))
        for width, height in ((1800, 820), (1200, 900)):
            page.set_viewport_size({"width": width, "height": height})
            goto(page, target)
            state = tile_state(page)
            assert {tile["type"] for tile in state["tiles"]} == ({0, 1, 2} if width == 1800 else {0, 1, 2, 4})
            assert_sagittal_directions(page)
            for plane in range(3):
                page.mouse.click(*screen(state, target, plane))
                expect(page.locator("#position")).to_have_text("Position (RAS mm)  33.2, 69, 59.2")
                assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value=means["T1"])
            page.get_by_role("button", name="qc", exact=True).click()
            expect(page.locator("#results-report")).to_contain_text("Synthetic indexed QC record")
            snapshot(page, f"results-multi-{width}")
            drag_opacity(page, opacity_slider(page.locator("[data-results-layer=overlay]")),
                         render_3d=width == 1200)

        goto(page, target)
        page.get_by_role("button", name="qc", exact=True).click()
        expect(page.locator("#results-report")).to_contain_text("Synthetic indexed QC record")
        guides(page)
        click_world(page, target)
        assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                        status="Complete", reason="", value=means["T1"])
        page.locator("#results-crosshairs").uncheck()
        page.locator("#results-overlay").select_option(label="Cropped feature")
        expect(page.locator("#readout")).to_contain_text("Cropped feature  |  Voxel value: 41.25")
        overlay = page.locator("[data-results-layer=overlay]")
        roi = page.locator("[data-results-layer=roi]")
        profile(page, opacity_slider(overlay), "Indexed results")
        roi.get_by_role("slider").fill("1")
        goto(page, target)
        both = sample(page, [target])[0]
        roi.locator("[data-visible]").uncheck()
        settle(page)
        expect(page.locator("#readout")).not_to_contain_text("ROI  |  Label")
        assert sample(page, [target])[0] == both
        roi.locator("[data-visible]").check()
        overlay.locator("[data-visible]").uncheck()
        settle(page)
        expect(page.locator("#readout")).not_to_contain_text("Cropped feature")
        assert sample(page, [target])[0] != both
        print("Independent pane projection, three exact zone clicks, QC, wheel restoration, resize and rotated 3D guides verified.")

    with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url) as page:
        setup(page, fixture)
        goto(page, (33.2, 69, 59.2))
        guides(page, image_name="rotated-3d-guides-1x")
        print("Projected guide color, one-CSS-pixel stroke and visibility verified at 1× and 2× display scaling.")


def subject_switch(browser, work, exe):
    root = work / "subjects"
    fixture, _, means = phantom(root)
    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    region = spec["regions"][0]
    base = next(file for file in region["artifacts"] if file["id"] == "t1")
    path = root / "syntheticB.nii.gz"
    image = sitk.ReadImage(str(root / base["path"]))
    image.SetOrigin((130, 94, -8))
    sitk.WriteImage(image, str(path))
    shifted = {**base, "id": "t1-b", "path": path.name, "producer_fingerprint": fingerprint(path)}
    spec["regions"].append({"subject": "Other", "session": "Visit2", "roi": "region2", "artifacts": [shifted]})
    region["artifacts"].append({**shifted, "id": "t2-shifted", "modality": "T2", "name": "Shifted T2"})
    fixture.source.write_text(json.dumps(spec), encoding="utf-8")
    a, b = (33.2, 69, 59.2), (-72.8, -38, 59.2)
    with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url) as page:
        setup(page, fixture)
        slider = page.locator("#results-zoom")
        images, regions = page.locator("#results-image"), page.locator("#results-region")
        slider.fill("1.35")
        crosshairs = page.locator("#results-crosshairs")
        crosshairs.check()

        def zoom_twice(target, pane):
            for _ in range(2):
                wheel(page, screen(tile_state(page), target, pane), key="Control")

        def visible_landmark(target, pane):
            state = tile_state(page)
            tile = next(tile for tile in state["tiles"] if tile["type"] == pane)
            x, y, w, h = tile["rect"]
            bx, by, sx, sy = state["bounds"]
            clip = dict(x=bx + (x + w * .18) * sx, y=by + (y + h * .18) * sy,
                        width=w * .64 * sx, height=h * .64 * sy)
            assert lit_pixel_fraction(page, page.screenshot(clip=clip)) > 0.1
            page.mouse.click(*screen(state, target, pane))
            expect(page.locator("#position")).to_contain_text(", ".join(f"{mm:g}" for mm in target))
            expect(page.locator("#background-readout")).to_contain_text("Voxel intensity: 156")
            expect(slider).to_have_value("1.35")

        goto(page, a)
        anchor_a = [screen(tile_state(page), a, pane) for pane in range(3)]
        zoom_twice(a, 0)
        # A failed replacement revalidates the previous grid and must retain the local camera.
        saved = [(tile["fov"], tile["origin"]) for tile in tile_state(page)["tiles"]]
        flair_id = images.get_by_role("option", name="FLAIR", exact=True).get_attribute("value")
        page.route(f"**/layer/{flair_id}?*", lambda route: route.fulfill(status=422, json={
            "error": "synthetic_failure", "message": "Synthetic replacement failed"
        }), times=1)
        images.select_option(label="FLAIR")
        expect(page.locator("#results-message")).to_have_text("Synthetic replacement failed")
        expect(images.locator("option:checked")).to_have_text("T1")
        expect(page.locator("#image-name")).to_have_text("T1.nii.gz")
        assert [(tile["fov"], tile["origin"]) for tile in tile_state(page)["tiles"]] == saved

        regions.select_option(label="Other / Visit2 / region2")
        expect(page.locator("#image-name")).to_have_text(path.name)
        visible_landmark(b, 0)
        assert all(math.dist(screen(tile_state(page), b, pane), anchor) < 2
                   for pane, anchor in enumerate(anchor_a))
        snapshot(page, "subject-B-restored-axial")
        zoom_twice(b, 2)
        regions.select_option(label=" / ".join(fixture.key))
        expect(page.locator("#image-name")).to_have_text("T1.nii.gz")
        page.locator("#results-overlay").select_option(label="Fixed k2")
        expect(page.locator("#results-legend")).to_contain_text("2 central_habitat")
        visible_landmark(a, 2)
        assert_selected(page, zone="1", name="central_habitat", label=2, modality="T1",
                        status="Complete", reason="", value=means["T1"])
        snapshot(page, "subject-A-restored-sagittal")

        zoom_twice(a, 2)
        images.select_option(label="Shifted T2")
        expect(page.locator("#image-name")).to_have_text(path.name)
        # The same subject keeps its RAS position, and this grid does not contain it.
        expect(page.locator("#results-message")).to_contain_text(
            "R 33.2, A 69, S 59.2 is outside Shifted T2. The crosshair is now at the center of this image.")
        goto(page, b)
        visible_landmark(b, 2)
        print("Axial A to B, sagittal B to A and same-subject shifted grid retain shared zoom and show the correct voxels.")


def sequence(browser, work, exe):
    document, _ = fixtures(work / "sequence")
    with server(exe, ["--results", document], work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        page.locator("#results-zoom").fill("1.2")
        go_to_landmark(page)
        before = tile_state(page)
        wheel(page, screen(before, WORLD, 0), key="Control")
        frame(page, 2)
        expect(page.locator("#background-readout")).to_contain_text("Voxel intensity: 30")
        after = tile_state(page)
        assert next(t for t in after["tiles"] if t["type"] == 0)["fov"][0] < next(t for t in before["tiles"] if t["type"] == 0)["fov"][0]
        page.get_by_role("button", name="Reset zoom").click()
        expect(page.locator("#results-zoom")).to_have_value("1")
        expect(page.locator("#background-readout")).to_contain_text("Voxel intensity: 30")


def main(exe, python):
    with tempfile.TemporaryDirectory(prefix="rvz-panes-") as temp, sync_playwright() as pw:
        work = Path(temp)
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        manual(browser, work, python)
        indexed(browser, work, exe)
        subject_switch(browser, work, exe)
        sequence(browser, work, exe)
        browser.close()


if __name__ == "__main__":
    main(*map(installed, sys.argv[1:]))
