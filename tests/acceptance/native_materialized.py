"""Verify export and rendering of ROIs emitted by the installed materializer."""

import argparse
import csv
import hashlib
import json
import shlex
import subprocess
from pathlib import Path

import numpy as np
import SimpleITK as sitk

from native import sha, snapshot
from native_compare import geometry, read_csv, read_json
from native_fixture import write_fixture

LANDMARKS = {4: (-19.25, 16.5, 30.75), 9: (-19.25, 12.5, 30.75)}


def command(executable, work, *args, **kwargs):
    argv = [str(part) for part in (executable, *args)]
    print("+", shlex.join(argv), flush=True)
    return subprocess.run(argv, cwd=work, **kwargs)


def check_rejections(executable, work, manifest, mask):
    def refuse(name, diagnostic):
        destination = work / name
        result = command(executable, work, "export", "--manifest", manifest, "--output", destination,
                         "--include-source", "T1", capture_output=True, text=True)
        assert result.returncode != 0 and diagnostic in result.stderr, result
        assert not destination.exists() and not list(work.glob(f".{name}-*"))
        print(result.stderr.strip())

    recorded = mask.read_bytes()
    try:
        mask.write_bytes(recorded[:-1] + bytes([recorded[-1] ^ 1]))
        refuse("tampered-mask", "disagrees with its producer fingerprint")
    finally:
        mask.write_bytes(recorded)

    # Authenticate a manifest naming a byte-identical mask elsewhere in output_root.
    # The fingerprint agrees, so only the path boundary should reject it.
    outside = work / "results" / "outside-materialized.nii.gz"
    outside.write_bytes(recorded)
    metadata = manifest.with_name("run_metadata.json")
    previous_manifest, previous_metadata = manifest.read_bytes(), metadata.read_bytes()
    fields, rows = read_csv(manifest)
    try:
        for row in rows:
            if Path(row["mask_path"]) == mask:
                row["mask_path"] = str(outside)
        with manifest.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fields)
            writer.writeheader()
            writer.writerows(rows)
        record = json.loads(previous_metadata)
        record["manifest_sha256"] = sha(manifest)
        metadata.write_text(json.dumps(record), encoding="utf-8")
        refuse("outside-mask", "ROI must resolve under data_root or output_root/materialized_regions")
    finally:
        manifest.write_bytes(previous_manifest)
        metadata.write_bytes(previous_metadata)
        outside.unlink()


def produce(executable, work):
    import yaml

    work.mkdir()
    inputs = work / "inputs"
    inputs.mkdir()
    write_fixture(inputs)
    binary, = inputs.rglob("lesion_001.nii.gz")
    source = binary.with_name("combined.nii.gz")
    image = sitk.ReadImage(str(binary))
    voxels = sitk.GetArrayFromImage(image)
    labels = np.where(voxels != 0, np.where(np.arange(image.GetWidth()) < 10, 4, 9), 0).astype(np.uint8)
    combined = sitk.GetImageFromArray(labels)
    combined.CopyInformation(image)
    sitk.WriteImage(combined, str(source), useCompression=True)
    project = work / "project.yaml"
    results = work / "results"
    command(executable, work, "project", "init", "-o", project, check=True)
    config = yaml.safe_load(project.read_text(encoding="utf-8"))
    config.update(data_root=str(inputs), output_root=str(results))
    config["regions"]["lesion"].update(mode="labeled_map", mask_pattern="{subject}/lesions/combined.nii.gz",
                                      id_regex=None, label=None)
    project.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    command(executable, work, "lesions", "materialize", "--project", project, check=True)
    command(executable, work, "manifest", "--project", project, "--write", check=True)
    manifest = results / "manifest/regions_manifest.csv"
    _, rows = read_csv(manifest)
    t1 = {row["region_id"]: row for row in rows if row["modality"] == "T1"}
    assert set(t1) == {"lesion_004", "lesion_009"} and len(rows) == 4
    assert all(Path(row["mask_path"]).is_relative_to(results / "materialized_regions") for row in rows)
    command(executable, work, "whole", "--manifest", manifest, "--variant", "b32", "--jobs", "1", check=True)
    before = snapshot(results)
    bundle = work / "bundle"
    command(executable, work, "export", "--manifest", manifest, "--output", bundle, "--include-source", "T1",
            check=True)
    index = read_json(bundle / "results.json")
    assert {region["roi"] for region in index["regions"]} == set(t1)
    for region in index["regions"]:
        key = region["roi"]
        row = t1[key]
        original = Path(row["mask_path"])
        asset, = [item for item in region["artifacts"] if item["role"] == "mask"]
        relative = (Path("native") / original.relative_to(results)).as_posix()
        assert asset["path"] == relative and "external" not in asset
        expected = {"sha256": row["mask_sha256"], "size_bytes": int(row["mask_size_bytes"])}
        assert asset["producer_fingerprint"] == expected
        copied = bundle / relative
        assert sha(copied) == sha(original) == expected["sha256"] and copied.stat().st_size == expected["size_bytes"]
        saved = sitk.ReadImage(str(copied))
        geometry(combined, saved, key)
        label = int(key[-3:])
        assert np.array_equal(sitk.GetArrayFromImage(saved), labels == label)
        print(f"{key} bundled as {relative} with manifest SHA-256 {expected['sha256']}")
    check_rejections(executable, work, manifest, Path(t1["lesion_004"]["mask_path"]))
    assert snapshot(results) == before


def view(executable, work):
    from urllib.parse import urlencode, urljoin

    from playwright.sync_api import expect, sync_playwright

    from browser import page_at, server
    from native_browser import assert_readout, click_world, observe_renderer

    bundle = work / "bundle"
    published = {region["roi"]: region for region in read_json(bundle / "results.json")["regions"]}
    before = snapshot(bundle)
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        with server(executable, ["--results", bundle], work) as url, page_at(browser, url) as page:
            observe_renderer(page)
            regions = page.request.get(urljoin(page.url, "/api/results")).json()["regions"]
            for region in regions:
                key = region["key"][-1]
                assets = {asset["name"]: asset for asset in region["layers"]}
                expected, = [item["producer_fingerprint"] for item in published[key]["artifacts"] if item["role"] == "mask"]
                query = urlencode({"background": assets["T1"]["id"]})
                path = f"/api/results/{region['id']}/layer/{assets['ROI']['id']}?{query}"
                response = page.request.get(urljoin(page.url, path))
                assert response.ok, response.text()
                body = response.body()
                assert len(body) == expected["size_bytes"] and hashlib.sha256(body).hexdigest() == expected["sha256"]
                page.locator("#results-region").select_option(region["id"])
                page.locator("#results-image").select_option(label="T1")
                page.locator("#results-overlay").select_option(label="ROI")
                expect(page.locator("#readout")).to_contain_text("ROI  |  Label: ")
                for label, world in LANDMARKS.items():
                    click_world(page, list(world))
                    assert_readout(page, world, "ROI", int(label == int(key[-3:])))
                print(f"Chromium opened {key} at RAS {LANDMARKS[int(key[-3:])]} with ROI=1 and the other landmark at ROI=0.")
        browser.close()
    assert snapshot(bundle) == before


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("produce", "view"))
    parser.add_argument("executable", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    (produce if args.operation == "produce" else view)(args.executable.resolve(), args.work.resolve())
