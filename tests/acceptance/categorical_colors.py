"""Sample categorical colors from the installed viewer's rendered Chromium canvas."""

import argparse
import json
import tempfile
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import click_world, page_at, viewer_process
from fixtures import snapshot_tree
from manual_workspace import confirm, masks, pick, ready, sample
from open_viewer import PICKER_DRIVER, layer_panel


PALETTES = ("Atlas", "High contrast", "Pastel")
SHAPE = (49, 37, 9)
CENTER = tuple(size // 2 for size in SHAPE)
AFFINE = np.eye(4)
AFFINE[:3, 3] = -np.array(CENTER)
GRID = [(x, y, 0) for y in range(-10, 11, 4) for x in range(-20, 21, 4)]
PAIR = ((-8, -6, 0), (8, -6, 0))
ZERO = (0, 0, 0)
CAPACITY = 2031
LIMIT_POINTS = (*PAIR, (-8, 6, 0), (8, 6, 0))
LIMIT_LABELS = (1, 2, 3, CAPACITY)


def volume(path, data):
    image = nib.Nifti1Image(data, AFFINE)
    image.header.set_xyzt_units("mm")
    image.header["cal_min"] = 0
    image.header["cal_max"] = 120
    image.to_filename(path)
    return path


def put(data, world, label):
    i, j, k = [offset + coordinate for offset, coordinate in zip(CENTER, world)]
    data[i - 1:i + 2, j - 1:j + 2, k - 1:k + 2, ...] = label


def inputs(root):
    root.mkdir()
    uniform = np.full(SHAPE, 60, np.int16)
    labels = np.zeros(SHAPE, np.uint16)
    for label, world in enumerate(GRID, 1):
        put(labels, world, label)
    capacity = np.zeros(SHAPE, np.uint16)
    capacity[np.unravel_index(np.arange(CAPACITY), (*SHAPE[:2], 2))] = np.arange(1, CAPACITY + 1)
    for world, label in zip(LIMIT_POINTS, LIMIT_LABELS):
        put(capacity, world, label)
    overflow = capacity.copy()
    overflow[CENTER[0], CENTER[1], -1] = CAPACITY + 1
    series = []
    for pair in ((13, 16), (264, 1024)):
        frames = np.zeros((*SHAPE, 3), np.uint16)
        put(frames, PAIR[0], pair[0])
        put(frames, PAIR[1], pair[1])
        put(frames[..., 1], PAIR[0], 0)
        series.append(volume(root / f"Pair {pair[0]}-{pair[1]}.nii", frames))
    return {
        "image": [[volume(root / "Uniform.nii", uniform)],
                  [volume(root / "Uniform sequence.nii", np.repeat(uniform[..., None], 3, axis=3))]],
        "segmentation": [[volume(root / "Labels 1-66.nii", labels)], *[[entry] for entry in series],
                         [volume(root / "Labels at capacity.nii", capacity)],
                         [volume(root / "Labels beyond capacity.nii", overflow)]],
    }


def choose_color(panel, name):
    panel.locator(".color-menu summary").click()
    panel.get_by_role("button", name=name, exact=True).click()


def rgb_samples(page, points):
    return [tuple(pixel) for pixel in sample(page, points)]


def swatches(canvas, count):
    return canvas.evaluate("""(canvas, count) => {
      const ctx = canvas.getContext("2d");
      return Array.from({length: count}, (_, i) => [...ctx.getImageData(
        Math.floor((i + 0.5) * canvas.width / count), Math.floor(canvas.height / 2), 1, 1
      ).data].slice(0, 3));
    }""", count)


def verify_previews(page, panel, points):
    count = min(len(points), 5)
    preview = swatches(panel.locator(".color-menu summary canvas"), count)
    legend = [swatches(chip, 1)[0] for chip in panel.locator(".label-chip canvas").all()[:count]]
    assert preview == legend, (preview, legend)
    opacity = panel.get_by_role("slider")
    opacity.fill("1")
    rendered = rgb_samples(page, points[:count])
    assert all(max(abs(a - b) for a, b in zip(swatch, pixel)) <= 1
               for swatch, pixel in zip(preview, rendered)), (preview, rendered)
    opacity.fill("0.65")


def uncovered_pixel(page):
    page.locator("#world-go").click()
    return rgb_samples(page, [ZERO])[0]


def original_readouts(page, name, points, labels):
    readout = page.locator("#readout")
    for point, label in zip(points, labels):
        click_world(page, point)
        expect(readout).to_contain_text(f"{name}  {label}")
        assert f"{name}  {label}" in readout.text_content().splitlines()


def frame(page, index):
    page.locator("#frame-index").fill(str(index))
    expect(page.locator("#frame-position")).to_have_text(f"{index + 1} / 3")


def verify_colors(page, name, sample_points, labels, uncovered, baseline, *, sequence=False):
    panel = layer_panel(page, name)
    pair_points = sample_points if sequence else [sample_points[label - 1] for label in labels]
    solid = "Solid color · Coral"
    expect(panel.locator(".color-menu summary")).to_contain_text("By label · Atlas")
    for palette in PALETTES:
        if palette != "Atlas":
            choose_color(panel, "By label · " + palette)
        original_readouts(page, name, pair_points, labels)
        before = rgb_samples(page, [*sample_points, ZERO])
        pair = before[:2] if sequence else [before[label - 1] for label in labels]
        print(f"{name} {palette} {labels}: {pair}", flush=True)
        if baseline:
            if palette == "Atlas" or labels == (264, 1024):
                assert pair[0] == pair[1], pair
            continue

        assert len(set(before[:-1])) == len(sample_points), (palette, before)
        assert before[-1] == uncovered, (palette, before[-1], uncovered)
        verify_previews(page, panel, sample_points)
        choose_color(panel, solid)
        converged = rgb_samples(page, [*sample_points, ZERO])
        assert len(set(converged[:-1])) == 1 and converged[-1] == before[-1], converged
        original_readouts(page, name, pair_points, labels)
        choose_color(panel, "By label · " + palette)
        assert rgb_samples(page, [*sample_points, ZERO]) == before
        if sequence:
            frame(page, 1)
            original_readouts(page, name, pair_points, (0, labels[1]))
            assert rgb_samples(page, [*pair_points, ZERO]) == [before[-1], before[1], before[-1]]
            frame(page, 2)
            original_readouts(page, name, pair_points, labels)
            assert rgb_samples(page, [*pair_points, ZERO]) == before
            frame(page, 0)
    if not baseline:
        print(f"Verified readouts, matching preview and legend pixels, transparency and solid override for {name}.",
              flush=True)


def check(python, baseline=False):
    with tempfile.TemporaryDirectory(prefix="rvz-palette-") as temp, sync_playwright() as pw:
        work = Path(temp)
        data = work / "synthetic"
        choices = work / "choices.json"
        choices.write_text(json.dumps(inputs(data), default=str), encoding="utf-8")
        original = snapshot_tree(data)
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            command = [python, "-I", "-c", PICKER_DRIVER, choices, work / "calls.txt"]
            with viewer_process(command, work) as url, page_at(browser, url) as page:
                pick(page, "Open background image…")
                ready(page, "Uniform.nii")
                background = uncovered_pixel(page)
                if not baseline:
                    assert page.evaluate("""() => categories.every(option => {
                      const assigned = new Set();
                      for (let id = minSeriesLabel; id <= maxSeriesLabel; id++) {
                        assigned.add(sequenceColor(option.series, id).join(","));
                      }
                      return assigned.size === maxSeriesLabel - minSeriesLabel + 1
                        && new Set(option.ranks.map(rgb => rgb.join(","))).size === maxColorSlots;
                    })"""), "Each palette must be unique throughout its supported domain"
                pick(page, "Add mask / segmentation…")
                name = "Labels 1-66.nii"
                expect(confirm(page, name).locator(".manual-relationship")).to_have_text("Showing " + name)
                verify_colors(page, name, GRID, (45, 66), background, baseline)
                pick(page, "Open background image…")
                ready(page, "Uniform sequence.nii")
                background = uncovered_pixel(page)
                for labels in ((13, 16), (264, 1024)):
                    name = f"Pair {labels[0]}-{labels[1]}.nii"
                    pick(page, "Add mask / segmentation…")
                    panel = confirm(page, name)
                    panel.get_by_role("button", name="Confirm same-order frames").click()
                    expect(panel.locator(".manual-relationship")).to_have_text("Showing " + name)
                    verify_colors(page, name, PAIR, labels, background, baseline, sequence=True)
                    masks(page, name, False)
                if not baseline:
                    page.locator("#manual-background").select_option(label="Uniform.nii")
                    ready(page, "Uniform.nii")
                    masks(page, "Labels 1-66.nii", False)
                    pick(page, "Add mask / segmentation…")
                    name = "Labels at capacity.nii"
                    expect(confirm(page, name).locator(".manual-relationship")).to_have_text("Showing " + name)
                    original_readouts(page, name, LIMIT_POINTS, LIMIT_LABELS)
                    pixels = rgb_samples(page, [*LIMIT_POINTS, ZERO])
                    assert len(set(pixels[:-1])) == len(LIMIT_POINTS) and pixels[-1] == background, pixels
                    masks(page, name, False)
                    pick(page, "Add mask / segmentation…")
                    panel = confirm(page, "Labels beyond capacity.nii")
                    expect(panel.locator(".color-notice")).to_contain_text(f"{CAPACITY:,} foreground IDs")
                    expect(panel.locator(".color-menu summary")).to_contain_text("Solid color")
                    expect(page.locator("#readout")).to_contain_text("Uniform.nii")
                    world = (0, 0, SHAPE[2] - 1 - CENTER[2])
                    original_readouts(page, "Labels beyond capacity.nii", [world], [CAPACITY + 1])
                    print("Full capacity preserved distinct colors and transparency. Overflow visibly used solid color.",
                          flush=True)
        finally:
            browser.close()
        assert snapshot_tree(data) == original


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path, help="Python from the installed viewer environment.")
    parser.add_argument("--baseline", action="store_true", help="Reproduce the collisions on the earlier wheel.")
    args = parser.parse_args()
    check(args.python.resolve(strict=True), baseline=args.baseline)
