"""Check both materialized ROI masks in a preserved synthetic export."""

import argparse
import hashlib
from pathlib import Path

from fixtures import read_json, snapshot_tree

LANDMARKS = {4: (-19.25, 16.5, 30.75), 9: (-19.25, 12.5, 30.75)}


def view(executable, work):
    from urllib.parse import urlencode, urljoin

    from playwright.sync_api import expect, sync_playwright

    from browser import click_world, observe_renderer, page_at, server
    from native_browser import assert_readout

    bundle = work / "bundle"
    published = {region["roi"]: region for region in read_json(bundle / "results.json")["regions"]}
    before = snapshot_tree(bundle)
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
    assert snapshot_tree(bundle) == before


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    view(args.executable.resolve(), args.work.resolve())
