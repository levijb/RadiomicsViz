"""Which values the display ranges cover, in one volume and across the frames of a sequence."""

import json
import re
import sys
import tempfile
from pathlib import Path

import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, pick, ready, sample, volume
from open_viewer import PICKER_DRIVER
from stray_input import WINDOW, drag, image_point

BACKGROUND = "Uniform.nii"
# Voxels of the central axial slice: in the map's low rim, its middle, its missing rim, and two infinite ones.
VOXELS = (1, 12), (12, 12), (23, 12), (12, 17), (12, 5)
LOW, MIDDLE, MISSING, INFINITE, NEGATIVE = ((T1_AFFINE @ [x, y, 12, 1])[:3].tolist() for x, y in VOXELS)


def make_files(root):
    background = volume(root, BACKGROUND, np.full(SHAPE, 100, np.int16))
    values = np.full(SHAPE, 10, np.float32)
    values[10:15, 10:15] = 20
    values[:4] = 1  # The lowest values lie at the edge of the grid, outside its central half.
    values[-4:] = np.nan
    rim = volume(root, "Low rim.nii", values)
    values[12, 17, 12], values[12, 5, 12] = np.inf, -np.inf
    infinite = volume(root, "Infinite.nii", values)
    labels = np.ones(SHAPE, np.uint8)
    labels[:4] = 3
    labels[-4:] = 0
    segmentation = volume(root, "Rim labels.nii", labels)
    rising = np.random.default_rng(0).random((*SHAPE, 6)) * [1.75, 9, 30, 84, 60, 46]
    sequence = volume(root, "Rising.nii", rising.astype(np.float32))
    repeated = volume(root, "Low rim twice.nii", np.stack([values, values], axis=-1))
    return background, rim, infinite, segmentation, repeated, sequence


def visible(page, points, background):
    """Whether the layer is drawn at each position, on a background of one color."""
    return [max(abs(a - b) for a, b in zip(color, background)) > 12 for color in sample(page, points)]


def map_extremes(browser, python, work, files):
    """Finite values are drawn wherever they lie. Only missing ones are transparent."""
    background, rim, infinite, *_ = files
    choices = work / "choices.json"
    choices.write_text(json.dumps({"image": [[background]], "map": [[rim], [infinite]]}, default=str), encoding="utf-8")
    with viewer_process([python, "-I", "-c", PICKER_DRIVER, choices, work / "calls"], work) as url:
        with page_at(browser, url) as page:
            pick(page, "Open background image…")
            ready(page, BACKGROUND)
            page.locator("#world-go").click()
            page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 1")
            page.evaluate("() => { window.nativeAcceptanceViewer.opts.crosshairWidth = 0; }")
            plain = sample(page, [MISSING])[0]
            for path, infinities in ((rim, None), (infinite, [True, False])):
                pick(page, "Add file…")
                panel = displayed(page, path.name)
                for color in (None, "Plasma", "Viridis"):
                    if color:
                        panel.locator(".color-trigger").click()
                        panel.get_by_role("button", name=color, exact=True).click()
                    assert visible(page, [LOW, MIDDLE, MISSING], plain) == [True, True, False], (path.name, color)
                    if infinities:
                        assert visible(page, [INFINITE, NEGATIVE], plain) == infinities, (path.name, color)
                low, middle = sample(page, [LOW, MIDDLE])
                assert sum(middle) - sum(low) > 100, (path.name, low, middle)
    print("Quantitative maps show their lowest values at the edge of the grid, with infinite and missing ones about.")


def label_extremes(browser, exe, work, files):
    background, rim, _, segmentation, repeated, _ = files
    with server(exe, ["--simple", "--image", background, "--map", rim, "--map", repeated, "--labels", segmentation], work) as url:
        with page_at(browser, url) as page:
            observe_renderer(page)
            chooser = page.locator("#overlay")
            expect(chooser).to_be_enabled()
            chooser.select_option(value="")
            page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 1")
            page.evaluate("""() => {
              const viewer = window.nativeAcceptanceViewer;
              viewer.opts.crosshairWidth = 0;
              viewer.drawScene();
            }""")
            plain = sample(page, [MISSING])[0]
            for path, kind in ((rim, "map"), (segmentation, "labels")):
                chooser.select_option(label=f"{kind} · {path.name}")
                expect(page.locator("#readout")).to_contain_text(path.name)
                assert visible(page, [LOW, MIDDLE, MISSING], plain) == [True, True, False], path.name
                low, middle = sample(page, [LOW, MIDDLE])
                assert max(abs(a - b) for a, b in zip(low, middle)) > 30, (path.name, low, middle)
            # A map on its own is empty where it has no value.
            chooser.select_option(label="map · " + repeated.name)
            page.locator("#independent-overlay").check()
            page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
            expect(page.locator("#readout")).to_contain_text(repeated.name)
            points = [LOW, MIDDLE, MISSING, INFINITE, NEGATIVE]
            assert visible(page, points, (0, 0, 0)) == [True, True, False, True, False], sample(page, points)
    print("Direct volumes show a map's lowest values, also without a background, and tell a rim label from the others.")


def sequence_ranges(browser, exe, work, files):
    """A color means the same value in every frame, and a contrast that the mouse set stays."""
    sequence = files[-1]
    copy = sequence.with_name("Rising map.nii")
    copy.write_bytes(sequence.read_bytes())
    ranges = "() => window.nativeAcceptanceViewer.volumes.map(volume => [volume.cal_min, volume.cal_max])"
    with server(exe, ["--simple", "--image", sequence, "--map", copy], work) as url, page_at(browser, url) as page:
        observe_renderer(page)
        slider, shown = page.locator("#frame-index"), page.locator("#frame-position")

        def show(frame, count):
            slider.fill(str(frame))
            expect(shown).to_have_text(f"{frame + 1} / 6")
            page.wait_for_function("count => window.nativeAcceptanceViewer.volumes.length === count", arg=count)
            return page.evaluate(ranges)

        page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length === 1")
        page.locator("#overlay").select_option(label="map · " + copy.name)
        page.locator("#confirm-order").click()
        page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
        seen = [show(frame, 2) for frame in (0, 3, 5, 0)]
        assert all(ranges == seen[0] for ranges in seen), seen
        (_, high), (start, map_high) = seen[0]
        assert 60 < high < 84 and 60 < map_high < 84 and -1e-5 < start < 1e-3, seen[0]
        said = "Every frame of {} uses the display range {} to {:.4g} (viewer-derived)."
        page.wait_for_function("() => document.getElementById('frame-controls').title")
        image_range, map_range = page.locator("#frame-controls").get_attribute("title").split("\n")
        low = re.search(r" range (0\.\d+) to ", image_range)
        assert low and image_range == said.format(sequence.name, low[1], high), image_range
        assert map_range == said.format(copy.name, 0, map_high), map_range

        automatic = page.evaluate(WINDOW)
        drag(page, (0.02, 0.02), (0.55, 0.55), "right")
        page.wait_for_function("before => JSON.stringify((" + WINDOW + ")()) !== JSON.stringify(before)", arg=automatic)
        chosen = page.evaluate(WINDOW)
        for frame in (2, 0):
            assert show(frame, 2)[0] == chosen, (frame, chosen)
        page.mouse.dblclick(*image_point(page, 0.5, 0.5))
        page.wait_for_function("before => JSON.stringify((" + WINDOW + ")()) === JSON.stringify(before)", arg=automatic)
        assert show(4, 2) == seen[0]
        # A map's range starts just below its lowest value. The tooltip does not show that margin.
        page.locator("#independent-overlay").check()
        page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
        expect(shown).to_have_text("5 / 6")
        expect(page.locator("#frame-controls")).to_have_attribute("title", said.format(copy.name, 0, map_high))
        # A frame that cannot be shown leaves no range behind.
        page.route("**/api/files/**", lambda route: route.fulfill(status=422, json={"message": "Synthetic damage"}))
        slider.fill("3")
        expect(shown).to_have_text("Frame 4 unavailable")
        expect(page.locator("#frame-controls")).to_have_attribute("title", "")
        page.unroute("**/api/files/**")
        show(4, 1)
        expect(page.locator("#frame-controls")).to_have_attribute("title", said.format(copy.name, 0, map_high))

        # Without a range from the server NiiVue measures each frame by itself, so none is said to be shared.
        def without_range(route):
            response = route.fetch()
            body = response.body()
            route.fulfill(response=response, body=body[:124] + bytes(8) + body[132:])

        page.route("**/api/files/**", without_range)
        slider.fill("1")
        expect(shown).to_have_text("2 / 6")
        assert page.evaluate(ranges)[0][1] < map_high
        expect(page.locator("#frame-controls")).to_have_attribute("title", "")
    print("Six frames share one viewer-derived range, and a contrast set with the mouse stays from frame to frame.")


def main(exe, python, *selected):
    cases = {"map_extremes": (map_extremes, python), "label_extremes": (label_extremes, exe),
             "sequence_ranges": (sequence_ranges, exe)}
    with tempfile.TemporaryDirectory(prefix="rvz-display-ranges-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        failures = []
        try:
            for name in selected or cases:
                check, command = cases[name]
                try:
                    check(browser, command, work, files)
                except Exception as error:
                    print("FAILED", name, str(error)[:1200], flush=True)
                    failures.append(name)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
