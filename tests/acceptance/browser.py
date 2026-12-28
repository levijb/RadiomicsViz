"""Drive real Chromium from the controller. The installed viewer runs in a separate process."""

import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from fixtures import (PARTIAL_REASON, REPORT, direct_files, geometry_edit_files, partial_november,
                      patch_origin, snapshot_tree, write_boundary_labels)

# Every browser script imports this module. The checks test correctness, not speed: hosted CI
# runners draw WebGL in software, where a correct render can take most of Playwright's 5 s default.
expect.set_options(timeout=15_000)


def installed(arg):
    """Absolute path to an existing file in the viewer environment, keeping symlinks.

    A POSIX venv's python is a symlink to the base interpreter, so resolving it would leave the venv.
    """
    path = Path(os.path.abspath(arg))
    if not path.exists():
        raise FileNotFoundError(path)
    return path


@contextmanager
def server(exe, args, work, *, env=None):
    command = [str(exe), "view", *map(str, args), "--no-browser"]
    with viewer_process(command, work, env=env) as address:
        yield address


@contextmanager
def viewer_process(command, work, *, env=None):
    command = list(map(str, command))
    with tempfile.TemporaryFile(mode="w+b", dir=work) as log:
        # A named stdout log lets us poll for readiness without blocking on a pipe.
        output = work / "server.stdout"
        print("+", subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command), flush=True)
        with output.open("wb") as stdout:
            process = subprocess.Popen(command, cwd=work, env=env,
                                       stdin=subprocess.DEVNULL, stdout=stdout, stderr=log)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and process.poll() is None:
                match = re.search(r"http://127\.0\.0\.1:\d+/\?token=[\w-]+", output.read_text())
                if match:
                    yield match[0]
                    return
                time.sleep(0.05)
            raise RuntimeError("Viewer failed to start")
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    # pip's console-script launcher starts a child interpreter on Windows.
                    stopped = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                             capture_output=True, text=True)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        stopped.check_returncode()
                        raise
                else:
                    process.terminate()
                    process.wait(timeout=10)
            if sys.exception():
                log.seek(0)
                print("The viewer reported:", log.read().decode(errors="replace")[-4000:] or "nothing", flush=True)


@contextmanager
def page_at(browser, url, *, device_scale_factor=1):
    origin = urlsplit(url).netloc
    outside, errors, failed = [], [], []
    context = browser.new_context(viewport={"width": 1200, "height": 900}, service_workers="block",
                                  device_scale_factor=device_scale_factor)

    def local_only(route):
        target = urlsplit(route.request.url)
        if target.scheme in {"data", "blob"} or (target.scheme == "http" and target.netloc == origin):
            return route.continue_()
        outside.append(target.netloc)
        route.abort()

    context.route("**/*", local_only)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("requestfailed", lambda request: failed.append((urlsplit(request.url).path, request.failure)))
    page.on("response", lambda response: failed.append((urlsplit(response.url).path, response.status))
            if response.status >= 400 else None)
    try:
        page.goto(url)
        yield page
        assert not outside and not errors, (outside, errors)
    except BaseException:
        # A check can fail far from the cause, such as a script that did not arrive.
        print("Script errors:", errors, "Failed requests:", failed, flush=True)
        raise
    finally:
        context.close()


def observe_renderer(page):
    page.evaluate("""() => {
      const prototype = window.niivue.Niivue.prototype;
      const original = prototype.createOnLocationChange;
      prototype.createOnLocationChange = function (...args) {
        window.nativeAcceptanceViewer = this;
        return original.apply(this, args);
      };
    }""")


def resize(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    # Niivue resizes its canvas and redraws the panes in a later animation frame.
    # Until then pane geometry still describes the old layout.
    page.wait_for_function("""([width, height]) => {
        const canvas = window.nativeAcceptanceViewer.canvas;
        return innerWidth === width && innerHeight === height &&
          canvas.width === Math.trunc(canvas.offsetWidth * devicePixelRatio) &&
          canvas.height === Math.trunc(canvas.offsetHeight * devicePixelRatio);
    }""", arg=[width, height])


def position(page):
    """Where a page says which RAS position the crosshair has: above the RAS boxes in a workspace, and as the
    first line of the readout on the other pages."""
    return page.locator("#position, #readout").last


def click_world(page, world, plane="Axial"):
    """Project the known native landmark onto the canvas and click its screen position."""
    page.locator("#gl").scroll_into_view_if_needed()
    coordinate = page.evaluate("""([world, plane]) => {
      const viewer = window.nativeAcceptanceViewer;
      const canvas = document.getElementById('gl');
      const sliceType = viewer["sliceType" + plane];
      const fraction = viewer.mm2frac(world, 0, true);
      viewer.scene.crosshairPos = fraction;
      viewer.drawScene();
      viewer.createOnLocationChange();
      const {pos, tileIndex} = viewer.frac2canvasPosWithTile(fraction, sliceType);
      if (viewer.screenSlices[tileIndex]?.axCorSag !== sliceType) {
        throw new Error("Unable to locate the landmark in the " + plane + " pane");
      }
      const bounds = canvas.getBoundingClientRect();
      return [bounds.left + pos[0] * bounds.width / canvas.width,
              bounds.top + pos[1] * bounds.height / canvas.height];
    }""", [world, plane])
    page.mouse.click(*coordinate)


def click_voxel(page, x):
    # Frontal width of the square axial fixture is nine voxels. Its central slice
    # is z=4 and y=4 is halfway down the canvas. No viewer coordinate API is used.
    canvas = page.locator("#gl")
    bounds = canvas.bounding_box()
    scale = min(bounds["width"], bounds["height"]) / 9
    canvas.click(position={"x": bounds["width"] / 2 + (x - 4) * scale, "y": bounds["height"] / 2})


def read_direct(page, x, image_value, overlay=None, *, origin_x=10, image_name="image.nii.gz", pixel_patch=False):
    click_voxel(page, x)
    text = f"Position (RAS mm)  {origin_x + x * 2}, -12, 38\n{image_name}  {image_value}"
    if overlay:
        text += "\n" + overlay
    expect(page.locator("#readout")).to_have_text(text, use_inner_text=True)
    if pixel_patch:
        bounds = page.locator("#gl").bounding_box()
        scale = min(bounds["width"], bounds["height"]) / 9
        # Sample inside the clicked voxel, offset from the crosshair intersection.
        return page.screenshot(clip={
            "x": round(bounds["x"] + bounds["width"] / 2 + (x - 4) * scale + 8),
            "y": round(bounds["y"] + bounds["height"] / 2 + 8),
            "width": 8, "height": 8,
        })
    return page.locator("#gl").screenshot()


def check_direct(page):
    chooser = page.get_by_role("combobox", name="Overlay", exact=True)
    message = page.locator("#relationship")
    expect(chooser).to_be_enabled(timeout=20000)
    for role, name, x, value in (("mask", "left.nii.gz", 4, 1), ("mask", "right.nii.gz", 6, 1),
                                 ("labels", "zones.nii.gz", 4, 7), ("map", "cropped.nrrd", 4, 41.25)):
        chooser.select_option("")
        image_value = 123 if x == 6 else 87
        base_pixels = read_direct(page, x, image_value)
        chooser.select_option(label=f"{role} · {name}")
        pixels = read_direct(page, x, image_value, f"{name}  {value}")
        assert pixels != base_pixels, "Selecting " + name + " did not change the canvas"
        expect(message).to_be_empty()
        if role == "map":
            expect(page.locator("#geometry")).to_contain_text("Aligned crop at image voxel offset 3, 3, 3",
                                                            use_inner_text=False)
        print(f"{name}: displayed automatically at RAS ({10 + x*2}, -12, 38), image {image_value}, overlay {value}")
        if role == "mask":
            other = 6 if x == 4 else 4
            read_direct(page, other, 123 if other == 6 else 87, f"{name}  0")
    for name, reason in (("singular.nii", "Overlay unavailable"), ("distant.nii.gz", "disjoint"),
                         ("oversized.nii.gz", "safety limit")):
        chooser.select_option(label=f"map · {name}")
        expect(message).to_contain_text(reason)
        read_direct(page, 4, 87)
        print(name, message.inner_text(), "— base voxel still 87")
    assert page.locator("#confirm-space").count() == 0


def check_geometry_changes(page, base, crop):
    chooser = page.locator("#overlay")
    message = page.locator("#relationship")

    def select():
        chooser.select_option(label="map · cropped.nrrd")

    def sample(x, image_value, overlay=None, *, origin_x=10):
        return read_direct(page, x, image_value, overlay, origin_x=origin_x, image_name=base.name, pixel_patch=True)

    select()
    sample(4, 87, "cropped.nrrd  41.25")
    expect(message).to_be_empty()
    patch_origin(crop, before=-16, after=-20)
    chooser.select_option(value="")
    before = sample(6, 123)
    select()
    assert sample(6, 123, "cropped.nrrd  41.25") != before
    expect(message).to_be_empty()
    expect(page.locator("#geometry")).to_contain_text("2  0  0  20", use_inner_text=False)
    print("Same-stat overlay edit moved 41.25 to RAS (22, -12, 38).")

    patch_origin(base, before=10, after=11)
    chooser.select_option(value="")
    select()
    expect(message).to_contain_text("Image and quantitative map grids differ")
    expect(page.locator("#geometry")).to_contain_text("Grid differences: dimensions, origin, physical corners",
                                                    use_inner_text=False)
    patch_origin(base, before=11, after=12)
    page.reload()
    expect(chooser).to_be_enabled()
    before = sample(5, 13, origin_x=12)
    select()
    assert sample(5, 13, "cropped.nrrd  41.25", origin_x=12) != before
    expect(message).to_be_empty()
    print("Same-stat base edits displayed a misaligned grid with a warning and cleared it after realignment.")


def check_large_labels(page):
    page.locator("#overlay").select_option(label="labels · wide-labels.nrrd")
    message = page.locator("#relationship")
    expect(message).to_contain_text("Unsupported labels")
    read_direct(page, 4, 87)
    read_direct(page, 5, 13)
    print("NRRD labels 16777216 and 16777217: explicit unsupported-label diagnostic; base image remained usable.")
    page.locator("#overlay").select_option(label="labels · exact-labels.nrrd")
    expect(page.locator("#readout")).to_contain_text("exact-labels.nrrd")
    read_direct(page, 4, 87, "exact-labels.nrrd  16777215")
    read_direct(page, 5, 13, "exact-labels.nrrd  16777216")
    expect(message).to_be_empty()
    print("Supported uint32 NRRD labels 16777215 and 16777216 retained their distinct readouts.")


def check_november(page, *, report_present):
    page.get_by_role("link", name="sub-001 / ses-01 / lesion_001", exact=True).click()
    page.get_by_role("button", name="Stages and QC").click()
    table = page.locator("#t-units")

    def unit(stage, modality, method, status, reason, observation):
        row = table.get_by_role("row").filter(has=page.get_by_role("cell", name=stage, exact=True))
        if modality:
            row = row.filter(has=page.get_by_role("cell", name=modality, exact=True))
        if method:
            row = row.filter(has=page.get_by_role("cell", name=method, exact=True))
        for column, value in ((3, status), (4, reason), (5, observation)):
            expect(row.get_by_role("cell").nth(column)).to_have_text(value)

    unit("whole", "T1", "", "complete", "", "completion record present")
    unit("habitat-features", "T1", "fixed_k2", "complete_with_failures", PARTIAL_REASON, "completion record present")
    unit("voxelwise", "T1", "", "not recorded", "", "outputs exist without a completion record")
    unit("habitats", "", "", "not recorded", "", "output missing")
    page.get_by_role("button", name="Jump to region centroid").click()
    expect(page.locator("#readout")).to_contain_text("region mask: 1")
    expect(page.locator("#readout")).to_contain_text("world (mm, RAS): -5.5, -5.5, 5.5")
    page.locator("#verify").click()
    expect(page.locator("#verify-result")).to_contain_text("4 files checked, 0 did not match")
    page.get_by_role("button", name="Whole-region features").click()
    expect(page.locator("#t-whole")).to_contain_text("original_shape_Elongation")
    page.get_by_role("tab", name="QC and provenance").click()
    page.locator("#q-summary-buttons").get_by_role("button", name="whole", exact=True).click()
    expect(page.locator("#q-summary")).to_have_text("Recorded report\n\n" + REPORT if report_present else "No summary: not recorded")
    print("November ROI: mask 1 at (-5.5, -5.5, 5.5); complete, recorded partial failure, unmarked and missing outputs distinguished")
    print("November summary:", page.locator("#q-summary").inner_text())


def main(exe):
    with tempfile.TemporaryDirectory(prefix="viewer-browser-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        root = work / "direct"
        direct_files(root)
        manifest, table, report = partial_november(work / "november")
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        print("Browser:", browser.version, flush=True)
        try:
            args = ["--simple", "--image", root / "image.nii.gz", "--mask", root / "left.nii.gz", "--mask", root / "right.nii.gz",
                    "--labels", root / "zones.nii.gz", "--map", root / "cropped.nrrd", "--map", root / "singular.nii",
                    "--map", root / "distant.nii.gz", "--map", root / "oversized.nii.gz"]
            before = snapshot_tree(root)
            with server(exe, args, work) as url:
                with page_at(browser, url) as page:
                    check_direct(page)
                with page_at(browser, url) as page:
                    page.get_by_role("combobox", name="Overlay", exact=True).select_option(label="mask · left.nii.gz")
                    read_direct(page, 4, 87, "left.nii.gz  1")
                    expect(page.locator("#relationship")).to_be_empty()
            assert snapshot_tree(root) == before
            base, crop = geometry_edit_files(work / "geometry")
            with server(exe, ["--simple", "--image", base, "--map", crop], work) as url, page_at(browser, url) as page:
                check_geometry_changes(page, base, crop)
            wide = write_boundary_labels(root / "wide-labels.nrrd", 16777216)
            exact = write_boundary_labels(root / "exact-labels.nrrd", 16777215)
            before = snapshot_tree(root)
            label_args = ["--simple", "--image", root / "image.nii.gz", "--labels", wide, "--labels", exact]
            with server(exe, label_args, work) as url, page_at(browser, url) as page:
                check_large_labels(page)
            assert snapshot_tree(root) == before
            november = work / "november"
            for present in (True, False):
                if not present:
                    report.unlink()
                before = snapshot_tree(november)
                with server(exe, ["--manifest", manifest, "--verify-integrity"], work) as url, page_at(browser, url) as page:
                    check_november(page, report_present=present)
                assert snapshot_tree(november) == before and table.is_file()
            print("All fixture entries, file hashes and mtimes unchanged during each session.")
        finally:
            browser.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
