"""Installed Chromium checks for physical-layer bounds and exact scaled labels."""

import gzip
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import nibabel as nib
import numpy as np
from nibabel.eulerangles import euler2mat
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, observe_renderer, page_at, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, pick, ready, sample, volume
from open_viewer import PICKER_DRIVER
from results_workspace import phantom
from zone_click import assert_selected, setup
from zone_fixtures import fingerprint


def go(page, world, *, direct=False):
    if direct:
        # Direct 3D uses an axial canvas. Move the real crosshair to a subvoxel RAS
        # point without the normal pointer snapping to the background voxel center.
        page.evaluate("""world => {
          const viewer = window.nativeAcceptanceViewer;
          viewer.scene.crosshairPos = viewer.mm2frac(world, 0, true);
          viewer.drawScene();
          viewer.createOnLocationChange();
        }""", world)
    else:
        for axis, value in zip("ras", world):
            page.locator(f"#world-{axis}").fill(str(value))
        page.locator("#world-go").click()
        expect(page.locator("#world-status")).to_be_empty()
    expect(page.locator("#readout")).to_contain_text("Position (RAS mm)  " + ", ".join(f"{v:g}" for v in world))


def cropped_files(root):
    base = volume(root, "Background.nii", np.indices(SHAPE).sum(axis=0).astype(np.int16))
    values = np.full((5, 5, 5), 7, dtype=np.uint8)
    values[3, :, :] = 0  # RAS x = -1 on the flipped grid.
    affine = np.diag([-1, 1, 1, 1]).astype(float)
    affine[:3, 3] = (2, -2, -2)
    segmentation = root / "Flipped crop.nii"
    image = nib.Nifti1Image(values, affine)
    image.header.set_xyzt_units("mm")
    nib.save(image, segmentation)
    scalar = volume(root, "Cropped map.nii", np.full((5, 5, 5), 41.25, np.float32), (10, 10, 10))
    return base, segmentation, scalar


def check_crops(page, segmentation, scalar, select, *, direct=False):
    readout = page.locator("#readout")
    background = readout if direct else page.locator("#background-readout")
    choose = page.locator("#overlay")
    if direct:
        observe_renderer(page)
        expect(choose).to_be_enabled()
        choose.select_option(value="")
        page.wait_for_function("() => Boolean(window.nativeAcceptanceViewer)")
        page.evaluate("() => { window.nativeAcceptanceViewer.opts.crosshairWidth = 0; }")

    center, outside = (0, 0, 0), (6, 0, 0)
    go(page, outside, direct=direct)
    baseline = sample(page, [outside, center])
    select(segmentation)
    for x, label in ((0, 7), (-1, 0), (-2.49, 7), (2.49, 7), (-2.51, None), (2.51, None), (-6, None), (6, None)):
        go(page, (x, 0, 0), direct=direct)
        if label is None:
            expect(readout).not_to_contain_text(segmentation.name)
        else:
            text = f"{segmentation.name}  {label}" if direct else f"{segmentation.name}  |  Label: {label}"
            expect(readout).to_contain_text(text)
        expect(background).to_contain_text("Background.nii")
    rendered = sample(page, [outside, center])
    assert rendered[0] == baseline[0] and rendered[1] != baseline[1], (baseline, rendered)

    select(scalar)
    for x, inside in ((0, True), (-2.49, True), (2.49, True), (-2.51, False), (2.51, False), (6, False)):
        go(page, (x, 0, 0), direct=direct)
        if inside:
            text = f"{scalar.name}  41.25" if direct else f"{scalar.name}  |  Voxel value: 41.25"
            expect(readout).to_contain_text(text)
        else:
            expect(readout).not_to_contain_text(scalar.name)
    print(f"{'Direct' if direct else 'Manual'}: flipped 5³ label crop and map agreed with rendered bounds, including both half-voxel edges and a real zero.")


def indexed_crops(browser, work, exe):
    root = work / "indexed"
    fixture, world, means = phantom(root)
    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    region, = spec["regions"]
    zones = next(layer for layer in region["artifacts"] if layer["id"] == "zones")
    phantom_image = nib.load(root / zones["path"])
    affine = phantom_image.affine.copy()
    center = np.rint(nib.affines.apply_affine(np.linalg.inv(affine), world))
    affine[:3, 3] = nib.affines.apply_affine(affine, center - 2)

    def write(name, data):
        path = root / name
        image = nib.Nifti1Image(data, affine)
        image.header.set_xyzt_units("mm")
        nib.save(image, path)
        return {"path": name, "producer_fingerprint": fingerprint(path)}

    zones.update(write("Cropped-zones.nii", np.full((5, 5, 5), 2, np.uint8)))
    region["artifacts"].append({
        "id": "centered-map", "name": "Centered map", "role": "map", "space": "native", "frames": 1,
        "sources": ["t1"], **write("Centered-map.nii", np.full((5, 5, 5), 41.25, np.float32)),
    })
    fixture.source.write_text(json.dumps(spec), encoding="utf-8")
    with server(exe, fixture.args, work) as url, page_at(browser, url) as page:
        setup(page, fixture)
        readout = page.locator("#readout")
        row = dict(zone="1", name="central_habitat", label=2, modality="T1",
                   status="Complete", reason="", value=means["T1"])
        center, outside = (33.2, 69, 59.2), (39.8, 69, 59.2)
        click_world(page, center)
        expect(readout).to_contain_text("Fixed k2  |  Label: 2")
        assert_selected(page, **row)
        go(page, outside)
        expect(readout).not_to_contain_text("Fixed k2")
        click_world(page, outside)
        expect(readout).to_contain_text("ROI  |  Label: 1")
        expect(page.locator("#zone-result")).to_be_empty()
        expect(page.locator("#zone-message")).to_contain_text("No label voxel")
        click_world(page, center)
        assert_selected(page, **row)
        page.locator("#results-overlay").select_option(label="Centered map")
        expect(readout).to_contain_text("Centered map  |  Voxel value: 41.25")
        go(page, outside)
        expect(readout).not_to_contain_text("Centered map")
        expect(readout).to_contain_text("ROI  |  Label: 1")
        go(page, center)
        expect(readout).to_contain_text("Centered map  |  Voxel value: 41.25")
    print("Indexed: anisotropic crop label 2 and map 41.25 disappeared outside; ROI 1 remained, the stale row cleared, and the inside row recovered.")


def scaled_labels(browser, work, exe, base):
    def write(name, samples, slope=1, intercept=1):
        raw = np.repeat(np.asarray(samples, dtype=np.int32), (10, 6, 9))[:, None, None]
        data = np.broadcast_to(raw, SHAPE).copy()
        image = nib.Nifti1Image(data, T1_AFFINE)
        image.header.set_xyzt_units("mm")
        image.header.set_slope_inter(slope, intercept)
        path = work / name
        nib.save(image, path)
        return path

    bad = [write("Collision" + suffix, [-1, 16777215, 16777216]) for suffix in (".nii", ".nii.gz")]
    good = [write("Exact" + suffix, [-1, 16777214, 16777215]) for suffix in (".nii", ".nii.gz")]
    low = write("Negative bound.nii", [-16777217, -1, 16777215])
    below = write("Below negative bound.nii.gz", [-16777218, -1, 16777215])
    fraction = write("Fraction.nii.gz", [0, 1, 2], slope=0.5, intercept=0)
    args = ["--simple", "--image", base, "--map", fraction]
    for path in [*bad, *good, low, below, fraction]:
        args.extend(("--labels", path))
    args.extend(("--mask", bad[0]))
    sequence = work / "Scaled series.nii"
    image = nib.Nifti1Image(np.ones((*SHAPE, 2), dtype=np.int16), T1_AFFINE)
    image.header.set_xyzt_units("mm")
    image.header.set_slope_inter(2, 0)
    nib.save(image, sequence)
    args.extend(("--labels", sequence))

    with server(exe, args, work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        overlay = page.locator("#overlay")
        expect(overlay).to_be_enabled()
        overlay.select_option(value="")
        page.wait_for_function("() => Boolean(window.nativeAcceptanceViewer)")
        go(page, (0, 0, 0), direct=True)
        readout = page.locator("#readout")
        for path in [*bad, below, fraction]:
            overlay.select_option(label=f"labels · {path.name}")
            expect(page.locator("#relationship")).to_contain_text("Unsupported labels")
            expect(readout).to_contain_text(f"{base.name}  36")
            expect(readout).not_to_contain_text(path.name)
            assert page.evaluate("window.nativeAcceptanceViewer.volumes.length") == 1

        overlay.select_option(label=f"mask · {bad[0].name}")
        expect(page.locator("#relationship")).to_contain_text("Unsupported labels")
        expect(readout).not_to_contain_text(bad[0].name)
        items = page.request.get(urljoin(url, "/api/files")).json()
        series = next(item for item in items if item["title"] == sequence.name)
        query = f"?revision={series['standalone_revision']}&frame=0&independent=1"
        response = page.request.get(urljoin(url, f"/api/files/{series['id']}" + query))
        assert response.status == 422 and "unsupported label type or scaling" in response.json()["message"]
        for path, expected in [(path, [0, 16777215, 16777216]) for path in good] + [(low, [-16777216, 0, 16777216])]:
            item = next(item for item in items if item["title"] == path.name)
            layer = page.request.get(urljoin(url, f"/api/files/{item['id']}?revision={item['revision']}&frame=0"))
            assert layer.ok, layer.text()
            body = layer.body()
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            assert np.unique(nib.Nifti1Image.from_bytes(body).get_fdata()).tolist() == expected
            overlay.select_option(label=f"labels · {path.name}")
            for x, value in zip((-4, 0, 4), expected):
                go(page, (x, 0, 0), direct=True)
                expect(readout).to_contain_text(f"{path.name}  {value}")

        overlay.select_option(label=f"map · {fraction.name}")
        go(page, (0, 0, 0), direct=True)
        expect(readout).to_contain_text(f"{fraction.name}  0.5")
    print("Scaled .nii and .nii.gz rejected 16,777,217 before serving, preserved exact IDs through both signed bounds, and retained continuous map values.")


def image_edges(browser, work, python):
    """Rounding puts a position on the image's edge just outside it. The edge still belongs to the image."""
    affine = np.diag([0.9, 0.9, 0.9, 1])
    affine[:3, 3] = -10.43
    path = work / "loose/Edges.nii"
    image = nib.Nifti1Image(np.indices(SHAPE).sum(axis=0).astype(np.int16), affine)
    image.header.set_xyzt_units("mm")
    nib.save(image, path)
    choices = work / "edge-choices.json"
    choices.write_text(json.dumps({"image": [[path]]}, default=str), encoding="utf-8")
    with viewer_process([python, "-I", "-c", PICKER_DRIVER, choices, work / "edge-calls"], work) as url:
        with page_at(browser, url) as page:
            pick(page, "Open background image…")
            ready(page, path.name)
            for world in ((-10.88, 0.37, 0.37), (0.37, 0.37, -10.88), (0.37, 11.62, 0.37)):
                go(page, world)
                page.reload()
                ready(page, path.name)
                expect(page.locator("#readout")).to_contain_text(
                    "Position (RAS mm)  " + ", ".join(f"{value:g}" for value in world))
                expect(page.locator("#manual-message")).to_be_empty()
    print("Go to RAS accepted three faces of the image, and a reload kept the crosshair on each.")


def tilted_qforms(browser, work, exe):
    """Older ITK programs save only a qform. Rounding can make its quaternion longer than 1, which NiiVue cannot read."""
    affine = nib.affines.from_matvec(euler2mat(x=np.radians(5)) @ np.diag([-2, -2, 3.5]), [30, 20, -45])
    voxel = (20, 6, 9)
    world = [round(float(value), 3) for value in nib.affines.apply_affine(affine, voxel)]
    values = np.arange(np.prod(SHAPE), dtype=np.int16).reshape(SHAPE)
    for name, data in (("Tilted.nii.gz", values), ("Tilted series.nii.gz", np.stack([values, values + 1], axis=3))):
        path = work / "loose" / name
        image = nib.Nifti1Image(data, None)
        image.header.set_xyzt_units("mm")
        image.header.set_qform(affine, 1)
        assert sum(float(image.header["quatern_" + axis])**2 for axis in "bcd") > 1
        nib.save(image, path)
        with server(exe, ["--simple", "--image", path], work) as url, page_at(browser, url) as page:
            observe_renderer(page)
            page.wait_for_function("() => Boolean(window.nativeAcceptanceViewer)")
            go(page, world, direct=True)
            expect(page.locator("#readout")).to_contain_text(f"{name}  {values[voxel]}")
    print("A tilted volume and a tilted sequence with only a rounded qform were drawn where the qform places them.")


def main(exe, python):
    with tempfile.TemporaryDirectory(prefix="rvz-review-accuracy-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        base, segmentation, scalar = cropped_files(work / "loose")
        choices = work / "choices.json"
        choices.write_text(json.dumps({"image": [[base]], "segmentation": [[segmentation]], "map": [[scalar]]},
                                      default=str), encoding="utf-8")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        with viewer_process([python, "-I", "-c", PICKER_DRIVER, choices, work / "calls"], work) as url:
            with page_at(browser, url) as page:
                pick(page, "Open background image…")
                ready(page, base.name)

                def select_manual(path):
                    pick(page, "Add mask / segmentation…" if path == segmentation else "Add file…")
                    displayed(page, path.name)

                check_crops(page, segmentation, scalar, select_manual)

        with server(exe, ["--simple", "--image", base, "--labels", segmentation, "--map", scalar], work) as url:
            with page_at(browser, url) as page:
                def select_direct(path):
                    kind = "labels" if path == segmentation else "map"
                    page.locator("#overlay").select_option(label=f"{kind} · {path.name}")
                    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")

                check_crops(page, segmentation, scalar, select_direct, direct=True)
        image_edges(browser, work, python)
        tilted_qforms(browser, work, exe)
        indexed_crops(browser, work, exe)
        scaled_labels(browser, work, exe, base)
        browser.close()


if __name__ == "__main__":
    main(*map(installed, sys.argv[1:]))
