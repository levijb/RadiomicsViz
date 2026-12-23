"""Check same-stat indexed edits and a delayed frame on the installed viewer wheel."""

import csv
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, installed, page_at, server, viewer_process
from frames_4d import POINT, WORLD_TEXT, fixtures, frame, go_to_landmark
from results_integrity import refresh, released
from results_workspace import phantom
from zone_click import assert_selected, setup
from zone_fixtures import FEATURE

DELAY_FRAME = """
import os
import sys
import time
from pathlib import Path
from radiomicviz.cli import main
from radiomicviz.viewer._frames import FrameStore
work = Path(os.environ["RVZ_TEST_FRAME_DELAY"])
original = FrameStore._decode
def decode(path, header, offset, size, compressed, client=None):
    packet = original(path, header, offset, size, compressed, client)
    if path.name == "unfingerprinted.nii" and (work / "delay").exists():
        (work / "delay").unlink()
        (work / "decoded").touch()
        deadline = time.monotonic() + 12
        while not (work / "release").exists():
            if time.monotonic() > deadline:
                raise RuntimeError("test frame was not released")
            time.sleep(0.02)
    return packet
FrameStore._decode = staticmethod(decode)
main(args=sys.argv[1:])
"""


def replace_same_stat(path, data):
    original = path.stat()
    assert len(data) == original.st_size
    path.write_bytes(data)
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    current = path.stat()
    assert (current.st_size, current.st_mtime_ns) == (original.st_size, original.st_mtime_ns)


def replace_voxels(path, edits):
    image = nib.load(path)
    proxy = image.dataobj
    payload = bytearray(path.read_bytes())
    for indices, (before, after) in edits.items():
        offset = proxy.offset + np.ravel_multi_index(indices, image.shape, order="F") * proxy.dtype.itemsize
        assert np.frombuffer(payload, dtype=proxy.dtype, count=1, offset=offset).item() == before
        payload[offset:offset + proxy.dtype.itemsize] = np.asarray(after, dtype=proxy.dtype).tobytes()
    replace_same_stat(path, payload)
    for indices, (_, after) in edits.items():
        assert nib.load(path).dataobj[indices] == after


def drop_fingerprints(artifact):
    for field in ("producer_fingerprint", "export_fingerprint"):
        artifact.pop(field, None)


def check_3d(browser, work, exe, artifact):
    root = work / artifact
    fixture, point, means = phantom(root)
    spec = json.loads(fixture.source.read_text(encoding="utf-8"))
    region, = spec["regions"]
    if artifact == "table":
        table = next(item for item in spec["artifacts"] if item["role"] == "table")
        drop_fingerprints(table)
    else:
        zones = next(item for item in region["artifacts"] if item["id"] == "zones")
        label_file = root / "unfingerprinted.nii"
        nib.save(nib.load(root / zones["path"]), label_file)
        zones["path"] = label_file.name
        drop_fingerprints(zones)
    fixture.source.write_text(json.dumps(spec), encoding="utf-8")

    with server(exe, [*fixture.args, "--verify-integrity"], work) as url, page_at(browser, url) as page:
        setup(page, fixture)
        original = dict(label=2, zone="1", name="central_habitat", modality="T1",
                        status="Complete", reason="", value=means["T1"])
        click_world(page, point)
        assert_selected(page, **original)
        if artifact == "table":
            prior = means["T1"].encode()
            replacement = b"255" + prior[3:]
            data = fixture.table.read_bytes()
            assert data.count(prior) == 1
            replace_same_stat(fixture.table, data.replace(prior, replacement))
            expected = {**original, "value": replacement.decode()}
        else:
            geometry = nib.load(label_file).affine
            voxel = tuple(np.rint(nib.affines.apply_affine(np.linalg.inv(geometry), point)).astype(int))
            table_bytes = fixture.table.read_bytes()
            replace_voxels(label_file, {voxel: (2, 1)})
            expected = {**original, "label": 1, "zone": "0", "name": "peripheral_habitat"}

        # Ordinary metadata reads should leave the warm caches alone.
        assert page.request.get(urljoin(url, "/api/results")).ok
        click_world(page, point)
        assert_selected(page, **original)

        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/api/results")) as refreshed:
            refresh(page)
        assert refreshed.value.ok
        expect(page.locator("#zone-result")).to_be_empty()
        click_world(page, point)
        result = page.locator("#readout")
        expect(result).to_contain_text(f"Fixed k2  |  Label: {expected['label']}")
        if artifact == "labels":
            assert fixture.table.read_bytes() == table_bytes
            # The untouched peripheral row has its own Mean.
            with fixture.table.open(encoding="utf-8", newline="") as handle:
                peripheral, = [row for row in csv.DictReader(handle)
                               if row["zone_id"] == "0" and row["modality"] == "T1"]
            expected["value"] = peripheral[FEATURE]
        assert_selected(page, **expected)
        print(f"Same-stat {artifact}: explicit refresh selected label {expected['label']}, zone {expected['zone']}, T1 Mean {expected['value']}.")


def check_frame(browser, work, python):
    root = work / "4d"
    index, _ = fixtures(root)
    spec = json.loads(index.read_text(encoding="utf-8"))
    region, = spec["regions"]
    item = next(layer for layer in region["artifacts"] if layer["id"] == "t1")
    path = root / "unfingerprinted.nii"
    nib.save(nib.load(root / item["path"]), path)
    item["path"] = path.name
    index.write_text(json.dumps(spec), encoding="utf-8")
    live, retained = 75000, 6500
    env = dict(os.environ, RVZ_TEST_FRAME_DELAY=str(work), RADIOMICVIZ_FRAME_FRAME_BYTES="3000",
               RADIOMICVIZ_FRAME_EXPANDED_BYTES="4000", RADIOMICVIZ_FRAME_LIVE_BYTES=str(live),
               RADIOMICVIZ_FRAME_CACHE_BYTES=str(retained))
    command = [python, "-I", "-c", DELAY_FRAME, "view", "--results", index, "--no-browser"]
    with viewer_process(command, work, env=env) as url, page_at(browser, url) as page:
        response = page.request.get(urljoin(url, "/api/results"))
        region, = response.json()["regions"]
        t1 = next(layer for layer in region["layers"] if layer["name"] == "T1")
        route = f"/api/results/{region['id']}/layer/{t1['id']}"
        endpoint = urljoin(url, route + f"?revision={t1['revision']}&frame=1")
        def read(value):
            expect(page.locator("#background-readout")).to_have_text(f"{path.name}  |  Voxel intensity: {value}")
            expect(page.locator("#readout")).to_have_text(f"Position (RAS mm)  {WORLD_TEXT}\nStatic ROI  |  Label: 1")

        go_to_landmark(page)
        frame(page, 1)
        read(20)
        warm = page.request.get(endpoint)
        assert warm.ok and warm.headers["x-frame-cache-hit"] == "1"

        (work / "delay").touch()
        # The page cancels its own superseded reads. This one belongs to a reader that stays connected.
        page.evaluate("""url => {
          window.earlierRead = viewerFetch(url).then(async response => {
            await response.arrayBuffer();
            return response.status;
          });
        }""", route + f"?revision={t1['revision']}&frame=2")
        # Wait until the server holds previously decoded bytes in its only frame slot.
        deadline = time.monotonic() + 8
        while not (work / "decoded").exists():
            assert time.monotonic() < deadline, "pre-refresh frame was not decoded"
            page.wait_for_timeout(25)
        busy = page.request.get(endpoint)
        assert busy.status == 422 and busy.json()["error"] == "frame_busy"
        replace_voxels(path, {(*POINT, 1): (20, 120), (*POINT, 2): (30, 130)})
        # Wait for explicit invalidation before releasing the old server read.
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/api/results")) as rescan:
            page.locator("#results-rescan").click()
        assert rescan.value.ok
        (work / "release").touch()
        print("Earlier read finished with status", page.evaluate("() => window.earlierRead"), flush=True)
        expect(page.locator("#results-rescan")).to_be_enabled()
        read(120)
        released(page)
        read(120)
        with page.expect_response(lambda response: response.url.endswith("&frame=2")) as reread:
            frame(page, 2)
        packet = reread.value
        assert packet.ok and packet.headers["x-frame-cache-hit"] == "0"
        assert int(packet.headers["x-frame-live-bound"]) <= live
        assert int(packet.headers["x-frame-cache-bytes"]) <= retained
        read(130)
    print("Explicit refresh replaced a warmed 4D frame, excluded a delayed pre-refresh decode from the new cache, and kept the configured frame limits.")


def main(exe, python):
    with tempfile.TemporaryDirectory(prefix="rvz-review-refresh-") as tmp, sync_playwright() as pw:
        work = Path(tmp)
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        check_3d(browser, work, exe, "table")
        check_3d(browser, work, exe, "labels")
        check_frame(browser, work, python)
        browser.close()


if __name__ == "__main__":
    main(*map(installed, sys.argv[1:]))
