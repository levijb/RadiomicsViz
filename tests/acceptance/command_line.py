"""`radiomicviz view --image` with overlays opens the Multi viewer on those files. `--simple` keeps the plain page."""

import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, page_at, server, viewer_process
from manual_workspace import SHAPE, displayed, masks, pick, read, ready, snapshot, volume
from open_viewer import PICKER_DRIVER, layer_panel

# The File menu's dialogs answer from a list, as in the other checks, and the command line names files as well.
DRIVER = PICKER_DRIVER.replace('main(args=["view"])', 'main(args=["view", "--no-browser", *sys.argv[3:]])')
assert DRIVER != PICKER_DRIVER
# The viewer as it runs for users at other computers. None of this computer's own addresses counts as such,
# so the check needs no address that others could reach.
SHARED = """
import sys
from unittest.mock import patch
from radiomicviz.cli import main
with patch("radiomicviz.viewer.server.LOOPBACK", set()), patch("webbrowser.open"):
    main(args=["view", "--no-browser", "--allow-remote", *sys.argv[1:]])
"""
INSIDE, ZONE = (0, 0, 0), (-8, -8, 0)


def make_files(root):
    scan = np.broadcast_to((40 + 10 * np.arange(25))[:, None, None], SHAPE).astype(np.int16)
    mask = np.zeros(SHAPE, np.uint8)
    mask[8:17, 8:17, 8:17] = 1
    zones = np.zeros(SHAPE, np.uint8)
    zones[2:7, 2:7, 10:15] = 5
    extra = np.zeros(SHAPE, np.uint8)
    extra[18:23, 18:23, 10:15] = 1
    values = np.broadcast_to(np.arange(25, dtype=np.float32)[None, :, None], SHAPE)
    return {
        "scan": volume(root, "Scan.nii", scan), "other": volume(root, "Other.nii", scan + 5),
        "mask": volume(root, "Mask.nii", mask), "zones": volume(root, "Zones.nii", zones),
        "extra": volume(root, "Extra.nii", extra),
        "first": volume(root, "First map.nii", values + 0.5), "second": volume(root, "Second map.nii", values * 2),
        "far": volume(root, "Far.nii", mask, (70, 0, 0)),
        "cine": volume(root, "Cine.nii", np.repeat(scan[..., None], 3, axis=3)),
        "rising": volume(root, "Rising.nii", np.stack([values + 10 * frame for frame in range(3)], axis=-1)),
    }


def shown(page, name, layers):
    ready(page, name)
    page.locator("#world-go").click()
    page.wait_for_function("count => window.nativeAcceptanceViewer?.volumes.length === count", arg=layers)


def opened(page, files):
    """The files of the command line are on display, and the choice is the user's from then on."""
    count = page.locator("#manual-mask-count")
    chosen = page.locator("#manual-map option:checked")
    shown(page, "Scan.nii", 4)
    expect(page.locator("#viewer-file")).to_be_visible()
    # A mask and a label map are both segmentations. The first map is shown, and the second one is listed.
    expect(count).to_have_text("2 selected")
    for name in ("Mask.nii", "Zones.nii", "First map.nii"):
        displayed(page, name)
    expect(page.locator("#manual-map-collection option:checked")).to_have_text("Individual maps")
    expect(page.locator("#manual-map option")).to_have_text(["Select a map", "First map.nii", "Second map.nii"])
    expect(chosen).to_have_text("First map.nii")
    read(page, "Mask.nii", 1, INSIDE)
    read(page, "First map.nii", 12.5, INSIDE, quantity="Voxel value")
    read(page, "Zones.nii", 5, ZONE)
    snapshot(page, "command-line-files")

    # A reload brings back what the user left, not what the command line named.
    masks(page, "Zones.nii", False)
    expect(count).to_have_text("1 selected")
    page.locator("#manual-map").select_option(label="Second map.nii")
    displayed(page, "Second map.nii")
    page.reload()
    shown(page, "Scan.nii", 3)
    expect(count).to_have_text("1 selected")
    expect(chosen).to_have_text("Second map.nii")
    displayed(page, "Mask.nii")
    expect(layer_panel(page, "Zones.nii")).to_have_count(0)
    read(page, "Second map.nii", 24, INSIDE, quantity="Voxel value")

    # The File menu adds to these files as to picked ones.
    pick(page, "Add mask / segmentation…")
    displayed(page, "Extra.nii")
    expect(count).to_have_text("2 selected")
    # Another background starts without overlays, and the first one keeps its own.
    pick(page, "Open background image…")
    shown(page, "Other.nii", 1)
    expect(count).to_have_text("None")
    expect(chosen).to_have_text("Select a map")
    page.locator("#manual-background").select_option(label="Scan.nii")
    shown(page, "Scan.nii", 4)
    expect(count).to_have_text("2 selected")
    expect(chosen).to_have_text("Second map.nii")
    # A cleared workspace is empty: the command line's files do not come back.
    pick(page, "Clear workspace")
    expect(page.locator("#canvas-status")).to_be_visible()
    expect(page.locator("#image-name")).to_be_empty()
    expect(page.locator("#manual-background option")).to_have_text(["None"])
    page.reload()
    expect(page.locator("#canvas-status")).to_be_visible()
    expect(page.locator("#manual-background option")).to_have_text(["None"])
    print("Command line: its image, masks and first map on display in the Multi viewer, the user's later choices "
          "kept, and the File menu as usual.")


def sequence(page, files):
    """A 4D image opens with its frames, and a mask on every one of them."""
    shown(page, "Cine.nii", 2)
    expect(page.locator("#frame-position")).to_have_text("1 / 3")
    displayed(page, "Mask.nii")
    # Whether a 4D map's frames are those of the image is the user's to say, as for a picked one.
    panel = layer_panel(page, "Rising.nii")
    expect(panel).to_contain_text("Confirm same-order frame correspondence before displaying.")
    panel.get_by_role("button", name="Confirm same-order frames", exact=True).click()
    displayed(page, "Rising.nii")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 3")
    page.locator("#frame-index").fill("2")
    expect(page.locator("#frame-position")).to_have_text("3 / 3")
    read(page, "Mask.nii", 1, INSIDE)
    read(page, "Rising.nii", 32, INSIDE, quantity="Voxel value")
    print("Command line: a 4D image with its frames, a mask, and a 4D map once its frame order is confirmed.")


def blinded(page, files):
    """Blind mode shows no file name of the command line."""
    shown(page, "image 1", 3)
    expect(page.locator("#manual-mask-count")).to_have_text("1 selected")
    displayed(page, "labels 1")
    displayed(page, "map 1")
    assert ".nii" not in page.locator("body").inner_text()
    print("Command line in blind mode: pseudonyms for the image, the mask and the map.")


def shared(page, files):
    """A viewer that other computers can reach shows the command line's files, and nobody changes them."""
    shown(page, "Scan.nii", 3)
    displayed(page, "Mask.nii")
    displayed(page, "First map.nii")
    expect(page.locator("#viewer-file")).to_be_hidden()
    for name in ("Browse for background", "Browse for a scan to show side by side", "Browse for mask or segmentation",
                 "Browse for quantitative map", "Add folder or file"):
        expect(page.get_by_role("button", name=name, exact=True)).to_be_disabled()
    expect(page.locator("#manual-background")).to_be_disabled()
    # What the page still offers works.
    masks(page, "Mask.nii", False)
    expect(page.locator("#manual-mask-count")).to_have_text("None")
    masks(page, "Mask.nii", True)
    displayed(page, "Mask.nii")
    for name in ("Browse for background", "Browse for mask or segmentation", "Browse for quantitative map"):
        expect(page.get_by_role("button", name=name, exact=True)).to_be_disabled()
    # A request that the page never sends is refused too, and the files stay.
    for role in ("clear", "image", "results"):
        answer = page.evaluate("""async role => {
          const response = await viewerFetch("/api/open/" + role, {method: "POST"});
          return [response.status, (await response.json()).message];
        }""", role)
        assert answer[0] == 503 and answer[1].startswith("The File menu is off"), (role, answer)
    page.reload()
    shown(page, "Scan.nii", 3)
    print("Command line for other computers: the files on display, no File menu, and nothing to pick or clear.")


def plain(page, files):
    """`--simple` opens the page that shows one overlay at a time."""
    overlay = page.get_by_role("combobox", name="Overlay", exact=True)
    expect(overlay).to_be_enabled()
    expect(overlay.locator("option")).to_have_text(["None", "mask · Mask.nii", "map · First map.nii"])
    expect(page.locator("#viewer-file")).to_have_count(0)
    assert "viewer-workspace" not in (page.locator("body").get_attribute("class") or "")
    print("Command line with --simple: the plain page.")


def refused(exe, files, work):
    """A file that cannot be shown stops the command, which names it."""
    cases = [
        (["--image", files["scan"], "--mask", files["mask"], "--map", files["far"]],
         1, "Error: Far.nii: disjoint physical extents"),
        (["--image", files["scan"], "--blind", "--labels", files["far"]], 1, "Error: Far.nii: disjoint physical extents"),
        (["--simple"], 2, "--simple requires --image."),
        (["--mask", files["mask"]], 2, "Overlay options require --image."),
    ]
    for args, code, message in cases:
        done = subprocess.run([str(exe), "view", *map(str, args), "--no-browser"], cwd=work, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=120)
        assert done.returncode == code and done.stderr.strip().endswith(message), (args, done.returncode, done.stderr)
        assert "http://" not in done.stdout, done.stdout
    print("Command line: a file that cannot be shown, and options without an image, start nothing.")


def main(exe, python, *selected):
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-command-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        with_overlays = ["--image", files["scan"], "--mask", files["mask"], "--labels", files["zones"],
                         "--map", files["first"], "--map", files["second"]]
        plans = {
            opened: with_overlays,
            sequence: ["--image", files["cine"], "--mask", files["mask"], "--map", files["rising"]],
            shared: ["--image", files["scan"], "--mask", files["mask"], "--map", files["first"]],
            blinded: ["--blind", "--image", files["scan"], "--mask", files["mask"], "--map", files["first"]],
            plain: ["--simple", "--image", files["scan"], "--mask", files["mask"], "--map", files["first"]],
        }
        choices = {"segmentation": [[files["extra"]]], "image": [[files["other"]]]}
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for check in (*plans, refused):
                if selected and check.__name__ not in selected:
                    continue
                try:
                    if check is refused:
                        refused(exe, files, work)
                    elif check is shared:
                        command = [python, "-I", "-c", SHARED, *plans[check]]
                        with viewer_process(command, work) as url, page_at(browser, url) as page:
                            check(page, files)
                    elif check is opened:
                        responses = work / "choices.json"
                        responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
                        command = [python, "-I", "-c", DRIVER, responses, work / "calls", *plans[check]]
                        with viewer_process(command, work) as url, page_at(browser, url) as page:
                            check(page, files)
                    else:
                        with server(exe, plans[check], work) as url, page_at(browser, url) as page:
                            check(page, files)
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
