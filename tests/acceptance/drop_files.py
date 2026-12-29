"""Files dropped on the page: what they can be opened as, the copies that the viewer keeps, and when those go."""

import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, server, viewer_process
from manual_workspace import SHAPE, displayed, pick, ready, snapshot, volume
from open_viewer import PICKER_DRIVER
from workspace_requests import results_index


def make_files(root):
    x, y, z = np.meshgrid(*map(np.arange, SHAPE), indexing="ij")
    scan = (40 + 2 * x + 3 * y + 4 * z).astype(np.int16)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 10:15] = 1
    other = np.zeros(SHAPE, np.uint8)
    other[4:8, 4:8, 4:8] = 1
    (root / "maps").mkdir(parents=True)
    (root / "results.json").write_text("{}")
    noise = np.random.default_rng(1).integers(0, 999, (128, 128, 64), np.int16)
    return {"scan": volume(root, "Scan.nii", scan), "mask": volume(root, "Mask.nii", mask),
            "other": volume(root, "Other.nii.gz", other), "map": volume(root, "Mean.nii", scan.astype(np.float32) / 7),
            "second": volume(root, "Second.nii", scan[:, :, ::-1].copy()), "large": volume(root, "Large.nii", noise),
            "folder": root / "maps", "results": root / "results.json"}


class Drag:
    """Files that the user drags from another window."""

    def __init__(self, page, *files):
        self.page, self.session = page, page.context.new_cdp_session(page)
        self.data = {"items": [], "files": [str(path) for path in files], "dragOperationsMask": 1}
        self.point = {"x": 5, "y": 5}
        self.send("dragEnter")
        self.send("dragOver")

    def send(self, kind):
        self.session.send("Input.dispatchDragEvent", {"type": kind, **self.point, "data": self.data})

    def over(self, role):
        box = self.page.locator(f"[data-drop={role}]").bounding_box()
        # On the words, which are part of the frame.
        self.point = {"x": box["x"] + box["width"] / 2, "y": box["y"] + 34}
        self.send("dragOver")
        return self

    def drop(self):
        self.send("drop")
        self.session.detach()


def offered(page):
    return page.locator("[data-drop]:visible").evaluate_all("nodes => nodes.map(node => node.dataset.drop)")


def copies(folder):
    return sorted(path.name for path in folder.glob("radiomicviz-dropped-*/*/*"))


def drops(page, files, kept):
    """Everything that the File menu opens from a file can be dropped, and nothing else happens to the page."""
    zones, notice = page.locator("#drop-zones"), page.locator("#file-status")
    expect(page.locator("#canvas-status")).to_have_text("Drop a file here, or click File to begin.")
    # Without a background there is only one thing to open, wherever the file is dropped.
    drag = Drag(page, files["scan"])
    expect(zones).to_be_visible()
    assert offered(page) == ["image"]
    expect(page.locator("[data-drop=image]")).to_have_class("is-target")
    snapshot(page, "drop-first-file")
    drag.send("dragCancel")
    expect(zones).to_be_hidden()
    Drag(page, files["results"]).drop()
    expect(notice).to_have_text("Drop .nii, .nii.gz or .nrrd files. Compute results open from the File menu.")
    Drag(page, files["scan"], files["second"]).drop()
    expect(notice).to_have_text("Drop one file at a time to open it as the background.")
    assert copies(kept) == []
    Drag(page, files["scan"]).drop()
    ready(page, "Scan.nii")
    assert copies(kept) == ["Scan.nii"]

    # Now there is a choice. An open list makes room for it.
    page.locator("#shortcut-button").click()
    drag = Drag(page, files["mask"], files["other"])
    expect(page.locator("#shortcut-list")).to_be_hidden()
    assert offered(page) == ["image", "segmentation", "map", "compare"]
    expect(page.locator("[data-drop].is-target")).to_have_count(0)
    drag.over("segmentation")
    expect(page.locator("[data-drop].is-target")).to_have_text(re.compile("Mask"))
    snapshot(page, "drop-choice")
    drag.drop()
    expect(zones).to_be_hidden()
    for name in ("Mask.nii", "Other.nii.gz"):
        displayed(page, name)
    Drag(page, files["map"]).over("map").drop()
    displayed(page, "Mean.nii")
    Drag(page, files["second"]).over("compare").drop()
    expect(page.locator("#compare-name")).to_have_text("Second.nii")
    assert copies(kept) == ["Mask.nii", "Mean.nii", "Other.nii.gz", "Scan.nii", "Second.nii"]
    # The background again is not another scan. What was there stays.
    Drag(page, files["scan"]).over("compare").drop()
    expect(notice).to_have_text("That is the background itself. Choose another scan.")
    Drag(page, files["folder"]).over("map").drop()
    expect(notice).to_have_text(re.compile("^Drop files, not a folder"))
    # Between the frames, nothing is opened.
    drag = Drag(page, files["second"]).over("image")
    drag.point = {"x": 5, "y": 5}
    drag.send("dragOver")
    drag.drop()
    expect(zones).to_be_hidden()
    ready(page, "Scan.nii")
    assert len(copies(kept)) == 5
    # Something else than a file is none of this.
    page.evaluate("""() => {
      const data = new DataTransfer();
      data.setData("text/plain", "words");
      document.body.dispatchEvent(new DragEvent("dragover", {bubbles: true, dataTransfer: data}));
    }""")
    expect(zones).to_be_hidden()

    # Another background keeps the list of files. Clearing the workspace deletes every copy.
    Drag(page, files["second"]).over("image").drop()
    ready(page, "Second.nii")
    page.reload()
    ready(page, "Second.nii")
    page.locator("#viewer-file > summary").click()
    page.get_by_role("button", name="Clear workspace").click()
    expect(page.locator("#canvas-status")).to_have_text("Drop a file here, or click File to begin.")
    assert copies(kept) == []
    print("Drops: a background, masks, a map, a second scan, and what is refused.")


def slow(page, files, kept):
    """A copy that takes a while says how far it is, and can be stopped."""
    session = page.context.new_cdp_session(page)
    session.send("Network.enable")
    session.send("Network.emulateNetworkConditions",
                 {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": 1_000_000})
    progress, bar = page.locator("#drop-progress"), page.locator("#drop-progress progress")
    for stop in (lambda: page.keyboard.press("Escape"), lambda: progress.get_by_role("button", name="Cancel").click()):
        Drag(page, files["large"]).drop()
        expect(progress).to_contain_text("Copying Large.nii…")
        page.wait_for_function("() => document.querySelector('#drop-progress progress').value > .1")
        assert float(bar.evaluate("bar => bar.value")) < 1
        snapshot(page, "drop-progress")
        # One thing at a time.
        expect(page.locator("[data-pick=image]").first).to_be_disabled()
        Drag(page, files["scan"])
        expect(page.locator("#drop-zones")).to_be_hidden()
        stop()
        expect(progress).to_be_hidden()
        expect(page.locator("#file-status")).to_have_text("")
        page.wait_for_timeout(300)
        assert copies(kept) == []
    session.send("Network.emulateNetworkConditions",
                 {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
    Drag(page, files["large"]).drop()
    ready(page, "Large.nii")
    assert copies(kept) == ["Large.nii"]
    # Leaving the page also takes back a file that had arrived.
    session = page.context.new_cdp_session(page)
    session.send("Network.enable")
    session.send("Network.emulateNetworkConditions",
                 {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": 1_000_000})
    Drag(page, files["mask"], files["large"]).over("segmentation").drop()
    expect(progress).to_contain_text("Copying Large.nii (2 of 2)…")
    assert "Mask.nii" in copies(kept)
    page.reload()
    ready(page, "Large.nii")
    deadline = time.monotonic() + 10
    while copies(kept) != ["Large.nii"] and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert copies(kept) == ["Large.nii"], copies(kept)
    print("A slow copy: its progress, Escape, Cancel and leaving the page.")


def from_results(page, files, kept):
    """Results from the File menu make way for a dropped scan, as they do for a picked one."""
    pick(page, "Open Compute results…")
    expect(page.locator("#results-run")).not_to_be_empty()
    expect(page.locator("#world-go")).to_be_enabled()
    drag = Drag(page, files["scan"])
    assert offered(page) == ["image"]
    drag.drop()
    ready(page, "Scan.nii")
    assert copies(kept) == ["Scan.nii"]
    print("From results: a dropped scan opens the workspace.")


def refused(page, files, _):
    """A viewer without the File menu opens nothing else."""
    expect(page.locator("#world-go")).to_be_enabled()
    address = page.url
    # Also at the moment that the pointer reaches something else on the page.
    drag = Drag(page, files["scan"])
    drag.point = {"x": 600, "y": 400}
    drag.send("dragOver")
    drag.drop()
    page.wait_for_timeout(300)
    assert page.url == address and page.locator("#drop-zones").count() == 0
    expect(page.locator("#world-go")).to_be_enabled()
    print("Without the File menu: a dropped file does nothing.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-drop-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        index, _ = results_index(work / "results")
        plans = {drops: {}, slow: {}, from_results: {"results": [[index]]}}
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, refused):
                if selected and check.__name__ not in selected:
                    continue
                kept = work / check.__name__
                kept.mkdir()
                try:
                    if check in plans:
                        responses = work / "choices.json"
                        responses.write_text(json.dumps(plans[check], default=str), encoding="utf-8")
                        command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "calls"]
                        environment = {**os.environ, **dict.fromkeys(("TMP", "TEMP", "TMPDIR"), str(kept))}
                        with viewer_process(command, work, env=environment) as url, page_at(browser, url) as page:
                            check(page, files, kept)
                    else:
                        with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
                            check(page, files, kept)
                    print("passed", check.__name__, flush=True)
                except Exception:
                    # The lines of this file, then the error itself.
                    trace = traceback.format_exc().splitlines()
                    here = [line.strip() for line in trace if Path(__file__).name in line]
                    print("FAILED", check.__name__, *here, *trace[-6:], sep="\n", flush=True)
                    failures.append(check.__name__)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
