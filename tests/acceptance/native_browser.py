"""Check the separately installed viewer against preserved native producer files."""

import gzip
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urljoin

import nibabel as nib
import numpy as np
import SimpleITK as sitk
from playwright.sync_api import expect, sync_playwright

from browser import page_at, server
from native import sha, snapshot
from native_compare import HABITAT, MEAN, MODALITIES, read_csv, read_json, region_path


def physical_affine(image):
    result = np.eye(4)
    result[:3, :3] = np.asarray(image.GetDirection()).reshape(3, 3) @ np.diag(image.GetSpacing())
    result[:3, 3] = image.GetOrigin()
    return np.diag([-1, -1, 1, 1]) @ result


def click_world(page, world):
    """Project the known native landmark onto the canvas and click its screen position."""
    page.locator("#gl").scroll_into_view_if_needed()
    coordinate = page.evaluate("""world => {
      const viewer = window.nativeAcceptanceViewer;
      const canvas = document.getElementById('gl');
      const fraction = viewer.mm2frac(world, 0, true);
      viewer.scene.crosshairPos = fraction;
      viewer.drawScene();
      viewer.createOnLocationChange();
      let best = {distance: Infinity};
      for (let y = 3; y < canvas.height; y += 3) {
        for (let x = 3; x < canvas.width; x += 3) {
          const at = viewer.canvasPos2frac([x, y]);
          if (!Array.from(at).every(value => value >= 0 && value <= 1)) continue;
          const distance = Math.hypot(...Array.from(at).slice(0, 3).map((value, i) => value - fraction[i]));
          if (distance < best.distance) best = {x, y, distance};
        }
      }
      if (best.distance > 0.02) throw new Error('Unable to locate the physical landmark on canvas');
      const bounds = canvas.getBoundingClientRect();
      return [bounds.left + best.x / viewer.uiData.dpr, bounds.top + best.y / viewer.uiData.dpr];
    }""", world)
    page.mouse.click(*coordinate)


def assert_readout(page, world, name, value):
    report = page.locator("#readout")
    expected_world = ", ".join(f"{axis:g}" for axis in world)
    expect(report).to_contain_text(f"World (RAS mm) {expected_world}")
    expect(report).to_contain_text(name + ": ")
    matches = re.search(re.escape(name) + r": ([^ ·]+)", report.inner_text())
    assert matches and np.isclose(float(matches[1]), value, atol=1e-8, rtol=1e-6), (report.inner_text(), value)


def observe_renderer(page):
    page.evaluate("""() => {
      const prototype = window.niivue.Niivue.prototype;
      const original = prototype.createOnLocationChange;
      prototype.createOnLocationChange = function (...args) {
        window.nativeAcceptanceViewer = this;
        return original.apply(this, args);
      };
    }""")


def check_browser(exe, bundle, native, inputs, work):
    published = read_json(bundle / "results.json")
    index, = published["regions"]
    key = tuple(index[field] for field in ("subject", "session", "roi"))
    region = region_path(key)
    assets = {layer["id"]: layer for layer in index["artifacts"]}
    t1, flair = (inputs / assets[name].get("external", {"path": assets[name].get("path", "").removeprefix("sources/")})["path"]
                 for name in MODALITIES)
    assert "path" in assets["T1"] and "external" not in assets["T1"]
    assert sha(bundle / assets["T1"]["path"]) == sha(t1) == assets["T1"]["producer_fingerprint"]["sha256"]
    assert "path" not in assets["FLAIR"] and assets["FLAIR"]["external"]["root"] == "study"
    assert sha(flair) == assets["FLAIR"]["producer_fingerprint"]["sha256"]
    t1_row, = [row for row in read_csv(native / "manifest/regions_manifest.csv")[1] if row["modality"] == "T1"]
    roi = Path(t1_row["mask_path"])
    original_roi = sitk.ReadImage(str(roi))
    assert assets["roi"]["path"] == "sources/" + roi.relative_to(inputs).as_posix()
    assert assets["roi"]["producer_fingerprint"] == {
        "sha256": t1_row["mask_sha256"], "size_bytes": int(t1_row["mask_size_bytes"])
    }
    assert sha(bundle / assets["roi"]["path"]) == t1_row["mask_sha256"] == sha(roi)
    source_mask = sitk.ReadImage(str(native / region / "habitats/fixed_k2/b32/mask_source_grid.nii.gz"))
    labels = sitk.GetArrayFromImage(source_mask)
    voxels = np.argwhere(labels == 2)
    voxel = tuple(int(axis) for axis in voxels[np.argmin(np.linalg.norm(voxels - voxels.mean(axis=0), axis=1))][::-1])
    lps = source_mask.TransformIndexToPhysicalPoint(voxel)
    ras = [-lps[0], -lps[1], lps[2]]
    table = {row["modality"]: row for row in read_csv(native / HABITAT)[1]
             if row["method"] == "fixed_k2" and row["zone_id"] == "1"}
    original = {name: sitk.ReadImage(str(path)) for name, path in zip(MODALITIES, (t1, flair))}
    maps = {name: sitk.ReadImage(str(native / region / "radiomics/voxelwise/b32" / name / (MEAN + ".nrrd")))
            for name in MODALITIES}
    cropped = sitk.ReadImage(str(native / region / "habitats/fixed_k2/b32/mask.nii.gz"))
    qc = read_json(native / region / "habitats/reference/b32/completion.json")
    assert published["run"]["protocol"] == {name: qc["protocol_" + name] for name in ("id", "version", "sha256")}
    assert read_json(bundle / assets["habitat-qc"]["path"])["qc"] == qc["qc"]

    before = snapshot(bundle)
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        print("Native viewer Chromium", browser.version)
        with server(exe, ["--results", bundle], work) as url, page_at(browser, url) as page:
            files = page.locator("#results-files tr").filter(has=page.get_by_role("cell", name="FLAIR", exact=True))
            expect(files.get_by_role("cell").last).to_have_text("external root unbound")
        with server(exe, ["--results", bundle, "--source-root", "study=" + str(inputs)], work) as url, page_at(browser, url) as page:
            results = page.request.get(urljoin(page.url, "/api/results")).json()
            visible, = results["regions"]
            layers = {layer["name"]: layer for layer in visible["layers"]}
            assert all(layers[name]["availability"] == "present" for name in MODALITIES)
            assert results["run"]["protocol"] == published["run"]["protocol"]

            def payload(name, expected, source=None):
                path = f"/api/results/{visible['id']}/layer/{layers[name]['id']}"
                if source:
                    path += "?" + urlencode({"background": layers[source]["id"]})
                response = page.request.get(urljoin(page.url, path))
                assert response.ok, response.text()
                body = response.body()
                if body.startswith(b"\x1f\x8b"):
                    body = gzip.decompress(body)
                image = nib.Nifti1Image.from_bytes(body)
                assert image.shape == expected.GetSize()
                assert np.allclose(image.affine[:3, 3], physical_affine(expected)[:3, 3], rtol=0, atol=1e-5)
                assert np.allclose(image.affine[:3, :3], physical_affine(expected)[:3, :3], rtol=0, atol=1e-6)
                observed = np.asarray(image.dataobj)
                values = sitk.GetArrayFromImage(expected).T
                assert np.allclose(observed, values, atol=1e-8, rtol=1e-6, equal_nan=True)

            observe_renderer(page)
            for modality in MODALITIES:
                name = modality + " · " + MEAN
                payload(modality, original[modality])
                payload(name, maps[modality], modality)
                page.locator("#results-image").select_option(label=modality)
                page.locator("#results-overlay").select_option(label=name)
                expect(page.locator("#readout")).to_contain_text(name + ": ")
                click_world(page, ras)
                image_value = original[modality].GetPixel(original[modality].TransformPhysicalPointToIndex(lps))
                map_value = maps[modality].GetPixel(maps[modality].TransformPhysicalPointToIndex(lps))
                assert_readout(page, ras, modality, image_value)
                assert_readout(page, ras, name, map_value)
                print(f"{modality} at RAS {ras}: source {image_value}, cropped {MEAN} {map_value}; served geometry matched.")

            page.locator("#results-image").select_option(label="T1")
            payload("ROI", original_roi, "T1")
            page.locator("#results-overlay").select_option(label="ROI")
            expect(page.locator("#readout")).to_contain_text("ROI: ")
            click_world(page, ras)
            assert original_roi.GetPixel(original_roi.TransformPhysicalPointToIndex(lps)) == 1
            assert_readout(page, ras, "ROI", 1)
            print(f"Bundled data_root ROI matched the manifest and rendered ROI=1 at RAS {ras}.")
            payload("fixed_k2 (cropped)", cropped, "T1")
            page.locator("#results-overlay").select_option(label="fixed_k2 (cropped)")
            expect(page.locator("#zone-selection")).to_be_visible()
            for modality in MODALITIES:
                page.locator("#zone-modality").select_option(modality)
                click_world(page, ras)
                assert_readout(page, ras, "fixed_k2 (cropped)", 2)
                fields = {"zone_id": "1", "label": "2", "method": "fixed_k2", "variant": "b32",
                          "modality": modality, "status": "Complete", MEAN: table[modality][MEAN]}
                for field, expected in fields.items():
                    expect(page.locator(f'#zone-result [data-field="{field}"]')).to_have_text(expected)
                print(f"Clicked label 2 → zone 1 / {modality}, {MEAN}={table[modality][MEAN]}.")
            page.get_by_role("button", name="Habitat QC").click()
            expect(page.locator("#results-report")).to_contain_text(qc["scientific_config_sha256"])
            expect(page.locator("#results-run")).to_contain_text(qc["protocol_id"] + " " + qc["protocol_version"])
        browser.close()
    assert snapshot(bundle) == before, "Viewing changed the published bundle"


if __name__ == "__main__":
    check_browser(*(Path(arg).resolve() for arg in sys.argv[1:]))
