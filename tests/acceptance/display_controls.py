"""Contrast, threshold and color bar of the manual and results workspaces, on pixels of known values."""

import json
import sys
import tempfile
import traceback
from pathlib import Path

import nibabel as nib
import numpy as np
from playwright.sync_api import expect, sync_playwright

from browser import installed, observe_renderer, page_at, server, viewer_process
from manual_workspace import SHAPE, T1_AFFINE, displayed, pick, ready, sample, snapshot, volume
from open_viewer import PICKER_DRIVER, layer_panel
from stray_input import drag, image_point

X = np.arange(SHAPE[0])
SCAN_VALUES = 40 + 10 * X          # 40 to 280 from left to right
MAP_VALUES = (X - 12) * 5          # -60 to 60, and 0 in the middle column
# The scan's grid, turned by 30 degrees around its middle voxel.
TURN = np.array([[np.sqrt(0.75), -0.5, 0], [0.5, np.sqrt(0.75), 0], [0, 0, 1]])
TILTED = nib.affines.from_matvec(TURN, -TURN @ [12, 12, 12])
FIELDS = "() => window.nativeAcceptanceViewer.volumes.map(volume => [volume.cal_min, volume.cal_max])"


def at(column):
    """RAS position of a column of the central axial slice."""
    return (T1_AFFINE @ [column, 12, 12, 1])[:3].tolist()


def columns(values):
    return np.broadcast_to(np.asarray(values)[:, None, None], SHAPE)


def make_files(root):
    scan = volume(root, "Scan.nii", columns(SCAN_VALUES).astype(np.int16))
    signed = volume(root, "Signed.nii", columns(MAP_VALUES).astype(np.float32))
    other = volume(root, "Other.nii", columns(X * 40).astype(np.float32))
    flat = volume(root, "Flat.nii", np.full(SHAPE, 7, np.float32))
    image = nib.Nifti1Image(columns(X * 4).astype(np.float32), T1_AFFINE)
    image.header.set_xyzt_units("mm")
    image.header["cal_min"], image.header["cal_max"] = 20, 60
    image.to_filename(root / "Saved.nii")
    cine = volume(root, "Cine.nii", np.stack([columns(SCAN_VALUES + 20 * frame) for frame in range(3)], axis=-1)
                  .astype(np.int16))
    # Values of their own on every side, and the same scan stored in another order: from left, foot and front.
    values = slanted_values(*np.indices(SHAPE)).astype(np.int16)
    slanted = volume(root, "Slanted.nii", values)
    turned = nib.load(slanted).as_reoriented([[1, 1], [2, -1], [0, -1]])
    turned.to_filename(root / "Turned.nii")
    tilted = nib.Nifti1Image(values, TILTED)
    tilted.header.set_xyzt_units("mm")
    tilted.to_filename(root / "Tilted.nii")
    # Zero around a narrow band of high values, as a map of a region has.
    narrow = volume(root, "Narrow.nii", columns(np.where(X < 8, 0, 1000 + (X - 8) * 10 / 15)).astype(np.float32))
    below = volume(root, "Below zero.nii", columns(-5 + X / 6).astype(np.float32))
    wide = columns(X / 24).astype(np.float32).copy()
    wide[20, 20, 20] = 5000
    outlier = volume(root, "Outlier.nii", wide)
    endless = columns(SCAN_VALUES).astype(np.float32).copy()
    endless[3, 12, 12] = np.inf
    infinite = volume(root, "Endless.nii", endless)
    # Each frame lies 40 lower than the one before.
    sinking = volume(root, "Sinking.nii", np.stack([columns(MAP_VALUES - 40 * frame) for frame in range(3)], axis=-1)
                     .astype(np.float32))
    # Values so large that single precision cannot tell one from the next whole number.
    large = volume(root, "Large.nii", columns(X * 2e7).astype(np.float32))
    # A map that is zero everywhere in its second frame.
    pulse = volume(root, "Pulse.nii", np.stack([columns(MAP_VALUES), np.zeros(SHAPE), columns(MAP_VALUES)], axis=-1)
                   .astype(np.float32))

    def scaled(name, raw, slope, intercept):
        # nibabel writes the array as it is once the header has a scaling: a voxel means slope * raw + intercept.
        image = nib.Nifti1Image(raw, T1_AFFINE)
        image.header.set_xyzt_units("mm")
        image.header.set_slope_inter(slope, intercept)
        image.to_filename(root / name)
        return root / name

    # 1000 at the left edge down to 520 at the right one, and a map from 0 down to -12.
    falling = scaled("Falling.nii", columns(X * 10).astype(np.int16), -2, 1000)
    falling_map = scaled("Falling map.nii", columns(X).astype(np.float32), -0.5, 0)
    return {"slanted": slanted, "turned": root / "Turned.nii", "tilted": root / "Tilted.nii",
            "scan": scan, "signed": signed, "other": other, "flat": flat, "saved": root / "Saved.nii", "cine": cine,
            "narrow": narrow, "below": below, "outlier": outlier, "infinite": infinite, "sinking": sinking,
            "pulse": pulse, "falling": falling, "falling_map": falling_map, "large": large}


def tone(panel, name):
    """The contrast and threshold controls of one layer panel."""
    spin = lambda label: panel.get_by_role("spinbutton", name=f"{name} {label}", exact=True)
    return {"low": spin("contrast low"), "high": spin("contrast high"), "cut": spin("threshold value"),
            "low handle": panel.get_by_role("slider", name=f"{name} contrast low", exact=True),
            "high handle": panel.get_by_role("slider", name=f"{name} contrast high", exact=True),
            "cut handle": panel.get_by_role("slider", name=f"{name} threshold", exact=True)}


def enter(field, value):
    field.fill(str(value))
    field.press("Enter")


def pressed(panel, name, state=True):
    expect(panel.get_by_role("button", name=name, exact=True)).to_have_attribute("aria-pressed", str(state).lower())


def settled(page):
    """Wait until the last change is on screen: a redraw is scheduled for the next frame."""
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def colors(page, *cols):
    settled(page)
    return sample(page, [at(column) for column in cols])


def gradient(page, name, *positions):
    """Colors of a NiiVue gradient at shares of its length. The first two entries are for unpainted values."""
    return page.evaluate("""([name, positions]) => {
      const colors = window.nativeAcceptanceViewer.colormap(name);
      return positions.map(share => Array.from(colors.slice(Math.max(2, Math.round(255 * share)) * 4).slice(0, 3)));
    }""", [name, positions])


def far(first, second):
    return max(abs(a - b) for a, b in zip(first, second))


def alike(first, second):
    """The same colors, but for the rounding of a gradient that the viewer resampled."""
    return all(far(a, b) <= 3 for a, b in zip(first, second))


def ranges(page, *expected):
    actual = page.evaluate(FIELDS)
    assert len(actual) == len(expected) and all(
        abs(a - b) < 1e-4 for found, wanted in zip(actual, expected) for a, b in zip(found, wanted)), (actual, expected)


def shows(field, value, span):
    """The field shows the value, rounded to a thousandth of the layer's full range or finer."""
    assert abs(float(field.input_value()) - value) <= span / 1000, (field.input_value(), value)


def shown(page, name):
    """Wait for the background, and for the viewer that the checks read."""
    ready(page, name)
    page.locator("#world-go").click()
    page.wait_for_function("() => window.nativeAcceptanceViewer?.volumes.length > 0")


def scan_contrast(page, files):
    """A scan's low and high values, by number, handle, mouse and preset."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    panel = page.locator("#manual-scan fieldset")
    expect(panel.locator("legend")).to_have_text("Scan.nii")
    controls = tone(panel, "Scan.nii")
    pressed(panel, "Auto")
    expect(panel.get_by_role("checkbox", name="Threshold")).to_have_count(0)
    expect(panel.get_by_role("button", name="Lock")).to_have_count(0)
    opened = page.evaluate(FIELDS)[0]
    shows(controls["low"], opened[0], 240)
    shows(controls["high"], opened[1], 240)
    # The track shows the gradient at its own width, also right after the page has loaded.
    track = panel.locator(".tone-track canvas")
    assert track.evaluate("canvas => canvas.width") > 100
    ends = track.evaluate("""canvas => {
      const context = canvas.getContext("2d");
      return [0, canvas.width - 1].map(x => [...context.getImageData(x, 0, 1, 1).data]);
    }""")
    assert ends == [[0, 0, 0, 255], [255, 255, 255, 255]], ends

    enter(controls["low"], 100)
    enter(controls["high"], 200)
    assert page.evaluate(FIELDS) == [[100, 200]]
    pressed(panel, "Auto", False)
    # 100 and below are black, 200 and above are white, and 150 lies halfway.
    black, low, middle, high, white = colors(page, 2, 6, 11, 16, 20)
    assert black == low == [0, 0, 0] and high == white == [255, 255, 255], (black, low, high, white)
    assert all(abs(channel - 128) <= 3 for channel in middle), middle

    # A value that makes no range is refused, and the field shows the range in use again.
    for field, value in ((controls["low"], 200), (controls["low"], 250), (controls["high"], 100), (controls["high"], "")):
        enter(field, value)
        assert page.evaluate(FIELDS) == [[100, 200]], value
        expect(controls["low"]).to_have_value("100")
        expect(controls["high"]).to_have_value("200")

    panel.get_by_role("button", name="Full", exact=True).click()
    assert page.evaluate(FIELDS) == [[40, 280]]
    pressed(panel, "Full")
    expect(controls["low handle"]).to_have_value("0")
    expect(controls["high handle"]).to_have_value("1000")
    # Both handles answer to the keyboard, one thousandth of the full range at a time.
    controls["low handle"].press("ArrowRight")
    controls["high handle"].press("ArrowLeft")
    ranges(page, [40.24, 279.76])
    # With the mouse, the lower handle stops just below the upper one.
    box = panel.locator(".tone-track").bounding_box()
    middle_y = box["y"] + box["height"] / 2
    controls["high handle"].fill("500")
    page.mouse.move(box["x"] + 6, middle_y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 2, middle_y, steps=6)
    page.mouse.up()
    ranges(page, [159.76, 160])

    panel.get_by_role("button", name="Reset", exact=True).click()
    assert page.evaluate(FIELDS) == [opened]
    pressed(panel, "Auto")

    # The right mouse button and a double-click change the same range.
    drag(page, (0.02, 0.02), (0.3, 0.9), "right")
    page.wait_for_function("opened => JSON.stringify((" + FIELDS + ")()[0]) !== JSON.stringify(opened)", arg=opened)
    chosen = page.evaluate(FIELDS)[0]
    pressed(panel, "Auto", False)
    shows(controls["low"], chosen[0], 240)
    shows(controls["high"], chosen[1], 240)
    page.reload()
    shown(page, "Scan.nii")
    assert page.evaluate(FIELDS) == [chosen]
    shows(controls["low"], chosen[0], 240)
    page.mouse.dblclick(*image_point(page, 0.5, 0.5))
    page.wait_for_function("opened => JSON.stringify((" + FIELDS + ")()[0]) === JSON.stringify(opened)", arg=opened)
    pressed(panel, "Auto")
    shows(controls["low"], opened[0], 240)
    print("Scan contrast: numbers, refused values, Full, keyboard and mouse handles, Reset, right-drag and double-click.")


def start_map(page, name="Signed.nii"):
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    scan = page.locator("#manual-scan fieldset")
    scan.get_by_role("button", name="Full", exact=True).click()
    plain = dict(zip(range(SHAPE[0]), colors(page, *range(SHAPE[0]))))
    pick(page, "Add file…")
    panel = displayed(page, name)
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    # Opaque, so that a painted pixel shows the map's color alone.
    panel.get_by_role("slider", name=name + " opacity", exact=True).fill("1")
    return panel, plain


def painted(page, plain, *cols):
    return [far(color, plain[column]) > 6 for column, color in zip(cols, colors(page, *cols))]


def map_threshold(page, files):
    """A map's contrast never hides a value. Its threshold does, exactly at the number chosen."""
    panel, plain = start_map(page)
    controls = tone(panel, "Signed.nii")
    expect(controls["low"]).to_have_value("-60")
    pressed(panel, "Auto")
    # The outermost columns lie under the pane's direction letters.
    every = (1, 2, 11, 12, 13, 14, 16, 18, 22, 23)
    assert all(painted(page, plain, *every))
    before = colors(page, 2, 11, 16, 22)

    # Raising the low end repaints the values below it in the first color.
    enter(controls["low"], 0)
    assert all(painted(page, plain, *every))
    clamped = colors(page, 2, 11, 12, 16, 22)
    assert alike(clamped[:3], gradient(page, "viridis", 0, 0, 0)), clamped
    assert far(clamped[3], clamped[2]) > 20 and far(clamped[4], clamped[3]) > 20, clamped
    assert not alike(clamped[:2], before[:2])
    enter(controls["high"], 20)
    top = colors(page, 16, 18, 22)
    assert top[0] == top[1] == top[2], top
    panel.get_by_role("button", name="Reset", exact=True).click()
    assert colors(page, 2, 11, 16, 22) == before

    switch = panel.get_by_role("checkbox", name="Threshold", exact=True)
    expect(controls["cut"]).to_be_disabled()
    switch.check()
    pressed(panel, "Fade")
    # At 0, zero and the values below it are not painted, and the others keep their colors.
    assert painted(page, plain, 2, 11, 12, 13, 22) == [False, False, False, True, True]
    assert alike(colors(page, 16, 22), before[2:])

    enter(controls["cut"], 20)
    expect(controls["cut handle"]).to_have_value("20")
    panel.scroll_into_view_if_needed()
    snapshot(page, "contrast-threshold-color-bar")
    # Fade: 10 and 15 are fainter the further they lie below 20. From 20 on the color is whole.
    faint = [far(color, plain[column]) for column, color in zip((14, 15, 16), colors(page, 14, 15, 16))]
    assert 0 < faint[0] < faint[1] < faint[2], faint
    assert alike(colors(page, 16, 22), before[2:])

    panel.get_by_role("button", name="Hide", exact=True).click()
    pressed(panel, "Hide")
    # Hide: 20 itself is not painted, 25 is.
    assert painted(page, plain, 2, 12, 14, 15, 16, 17, 22) == [False, False, False, False, False, True, True]
    assert alike(colors(page, 22), before[3:])
    controls["cut handle"].fill("30")
    expect(controls["cut"]).to_have_value("30")
    assert painted(page, plain, 17, 18, 19) == [False, False, True]

    # A threshold below the range leaves the range its whole gradient: 5 and 10 get the first color.
    enter(controls["low"], 20)
    enter(controls["high"], 50)
    enter(controls["cut"], 0)
    assert painted(page, plain, 11, 12, 13, 14, 16, 22) == [False, False, True, True, True, True]
    assert alike(colors(page, 13, 14, 16, 19, 22), gradient(page, "viridis", 0, 0, 0, 0.5, 1))
    panel.get_by_role("button", name="Reset", exact=True).click()
    enter(controls["cut"], 30)

    # A faded map keeps its opacity above the threshold. So do the values below zero.
    opacity = panel.get_by_role("slider", name="Signed.nii opacity", exact=True)
    opacity.fill("0.5")
    whole = colors(page, 19, 22)
    panel.get_by_role("button", name="Fade", exact=True).click()
    assert alike(colors(page, 19, 22), whole), (colors(page, 19, 22), whole)
    half = [far(color, plain[column]) for column, color in zip((15, 22), colors(page, 15, 22))]
    assert 0 < half[0] < half[1], half
    panel.get_by_role("button", name="Hide", exact=True).click()
    opacity.fill("1")

    negatives = panel.get_by_role("checkbox", name="Own colors for negatives", exact=True)
    negatives.check()
    # Values below -30 come back in another gradient. -30 to 30 stay empty.
    assert painted(page, plain, 2, 5, 6, 12, 18, 19, 22) == [True, True, False, False, False, True, True]
    cold, warm = colors(page, 2, 22)
    assert far(cold, warm) > 60 and cold[2] > cold[0] and alike([warm], before[3:]), (cold, warm)
    panel.get_by_role("button", name="Fade", exact=True).click()
    faint = [far(color, plain[column]) for column, color in zip((9, 7, 5), colors(page, 9, 7, 5))]
    assert 0 < faint[0] < faint[1] < faint[2], faint
    opacity.fill("0.5")
    assert alike(colors(page, 2), [[round((a + b) / 2) for a, b in zip(cold, plain[2])]]), (colors(page, 2), cold)
    opacity.fill("1")

    # The stored value is read where nothing is painted.
    panel.get_by_role("button", name="Hide", exact=True).click()
    page.locator("#results-crosshairs").check()
    for axis, value in zip("ras", at(14)):
        page.locator("#world-" + axis).fill(str(value))
    page.locator("#world-go").click()
    expect(page.locator("#readout")).to_contain_text("Signed.nii  |  Voxel value: 10")
    page.locator("#results-crosshairs").uncheck()

    # Everything is kept for the next visit of the page.
    kept = colors(page, *every)
    page.reload()
    shown(page, "Scan.nii")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    expect(switch).to_be_checked()
    expect(negatives).to_be_checked()
    pressed(panel, "Hide")
    expect(controls["cut"]).to_have_value("30")
    assert colors(page, *every) == kept
    switch.uncheck()
    assert all(painted(page, plain, *every))
    print("Map contrast paints every value. Fade and Hide at 0, 20 and 30, own colors for negatives, kept on reload.")


def map_ranges(page, files):
    """Auto, Full and Reset of a map that saves a range, a locked range, and a map with one value."""
    panel, _ = start_map(page, "Saved.nii")
    controls = tone(panel, "Saved.nii")
    # The file says 20 to 60, and the lowest value is 0.
    expect(controls["low"]).to_have_value("0")
    expect(controls["high"]).to_have_value("60")
    pressed(panel, "Auto", False)
    automatic = panel.get_by_role("button", name="Auto", exact=True)
    assert "viewer-derived" in automatic.get_attribute("title")
    automatic.click()
    pressed(panel, "Auto")
    expect(controls["low"]).to_have_value("0")
    assert 88 <= float(controls["high"].input_value()) <= 96, controls["high"].input_value()
    panel.get_by_role("button", name="Full", exact=True).click()
    expect(controls["high"]).to_have_value("96")
    panel.get_by_role("button", name="Reset", exact=True).click()
    expect(controls["high"]).to_have_value("60")

    enter(controls["low"], 8)
    enter(controls["high"], 40)
    panel.get_by_role("button", name="Lock", exact=True).click()
    pressed(panel, "Locked")
    pick(page, "Add file…")
    other = displayed(page, "Other.nii")
    theirs = tone(other, "Other.nii")
    expect(theirs["low"]).to_have_value("8")
    expect(theirs["high"]).to_have_value("40")
    pressed(other, "Locked")
    # A change while locked goes on to the next map too.
    enter(theirs["high"], 50)
    page.locator("#manual-map").select_option(label="Saved.nii")
    displayed(page, "Saved.nii")
    expect(controls["high"]).to_have_value("50")
    panel.get_by_role("button", name="Locked", exact=True).click()
    pressed(panel, "Lock", False)
    panel.get_by_role("button", name="Reset", exact=True).click()
    page.locator("#manual-map").select_option(label="Other.nii")
    displayed(page, "Other.nii")
    expect(theirs["high"]).to_have_value("50")
    page.locator("#manual-map").select_option(label="Saved.nii")
    displayed(page, "Saved.nii")
    expect(controls["high"]).to_have_value("60")

    # One value leaves nothing to set.
    pick(page, "Add file…")
    flat = displayed(page, "Flat.nii")
    expect(flat.locator(".tone")).to_be_hidden()
    expect(flat.get_by_role("slider")).to_have_count(1)
    print("A saved range: Auto measures, Reset returns to it. A locked range follows to the next map. A flat map has none.")


def narrow_range(page, files):
    """A narrow range far above the lowest value still gets the whole gradient, with and without a threshold."""
    panel, plain = start_map(page, "Narrow.nii")
    controls = tone(panel, "Narrow.nii")
    enter(controls["low"], 1000)
    enter(controls["high"], 1010)
    first, middle, last = gradient(page, "viridis", 0, 8 / 15, 1)
    assert alike(colors(page, 2, 8, 16, 23), [first, first, middle, last]), colors(page, 2, 8, 16, 23)
    panel.get_by_role("checkbox", name="Threshold", exact=True).check()
    panel.get_by_role("button", name="Hide", exact=True).click()
    assert painted(page, plain, 2, 7, 8, 16, 23) == [False, False, True, True, True]
    assert alike(colors(page, 8, 16, 23), [first, middle, last]), colors(page, 8, 16, 23)

    # The numbers shown are the numbers in use, however far the outliers lie.
    pick(page, "Add file…")
    outlier = displayed(page, "Outlier.nii")
    theirs = tone(outlier, "Outlier.nii")
    expect(theirs["high"]).to_have_value("5000")
    enter(theirs["low"], 0.25)
    enter(theirs["high"], 0.75)
    page.reload()
    shown(page, "Scan.nii")
    expect(theirs["low"]).to_have_value("0.25")
    expect(theirs["high"]).to_have_value("0.75")
    assert page.evaluate(FIELDS)[1][1] == 0.75
    print("A range of 1000 to 1010 over zeros uses every color. 0.25 to 0.75 beside an outlier of 5000 shows as typed.")


def below_zero(page, files):
    """A map with only negative values can have their own colors, and its color bar stays upright."""
    panel, plain = start_map(page, "Below zero.nii")
    controls = tone(panel, "Below zero.nii")
    expect(controls["low"]).to_have_value("-5")
    expect(controls["high"]).to_have_value("-1")
    every = (1, 6, 12, 18, 23)
    panel.get_by_role("checkbox", name="Threshold", exact=True).check()
    assert not any(painted(page, plain, *every))
    panel.get_by_role("checkbox", name="Own colors for negatives", exact=True).check()
    assert all(painted(page, plain, *every))
    found = colors(page, *every)
    assert all(far(a, b) > 15 for a, b in zip(found, found[1:])), found
    ticks = page.locator("#color-bar-ticks span")
    marks = [float(text) for text in ticks.all_inner_texts()]
    assert len(marks) >= 4 and marks == sorted(marks) and marks[0] < 0 < marks[-1], marks
    tops = ticks.evaluate_all("ticks => ticks.map(tick => parseFloat(tick.style.top))")
    assert tops == sorted(tops, reverse=True), tops
    print("Values of -5 to -1: own colors tell them apart, and the color bar runs from -5 at the bottom to 5.")


def large_values(page, files):
    """Values in the hundreds of millions keep the first color below the range, like any others."""
    panel, plain = start_map(page, "Large.nii")
    controls = tone(panel, "Large.nii")
    every = (1, 2, 3, 4, 6, 12, 20, 23)
    assert all(painted(page, plain, *every))
    enter(controls["low"], 100000000)
    assert page.evaluate(FIELDS)[1][0] < 1e8 < page.evaluate(FIELDS)[1][1]
    assert all(painted(page, plain, *every)), painted(page, plain, *every)
    # 2e7 to 8e7 lie below the range, and 1.2e8 in it.
    found = colors(page, 1, 2, 3, 4, 6)
    assert alike(found[:4], gradient(page, "viridis", 0, 0, 0, 0)), found
    assert far(found[4], found[3]) > 3, found
    print("Values up to 4.8e8: below the range they keep the first color.")


def slanted_values(column, row, slice):
    """Every voxel has a value of its own, higher towards the right, the front and the top."""
    return 100 + column + 30 * row + 900 * slice


def tilted_box():
    """Two corners of a box on the central slice of the tilted scan, and the lowest and highest value under it."""
    ends = np.array([[-4.4, -6.4], [6.5, 5.7]])
    turn = TILTED[:2, :2]

    def values(margin):
        x, y = (np.arange(low - margin, high + margin, 0.02) for low, high in ends.T)
        points = np.stack([axis.ravel() for axis in np.meshgrid(x, y)])
        column, row = np.rint(np.linalg.solve(turn, points - TILTED[:2, 3:])).astype(int)
        found = slanted_values(column, row, 12)
        return found.min(), found.max()

    # No corner of a voxel is so close to the box that a fraction of a pixel would matter.
    assert values(-0.2) == values(0.2)
    corners = [(np.linalg.solve(turn, end - TILTED[:2, 3]) + 0.5) / 25 for end in ends]
    return corners, values(0)


def turned_scan(page, files):
    """The mouse's box measures the voxels that it is drawn over, in whatever order and direction the file has them."""
    # From the middle of voxel 4, 6 to that of voxel 15, 20.
    straight = [((4.5 / 25, 6.5 / 25), (15.5 / 25, 20.5 / 25)), (slanted_values(4, 6, 12), slanted_values(15, 20, 12))]
    for name, (corners, expected) in (("Slanted.nii", straight), ("Turned.nii", straight), ("Tilted.nii", tilted_box())):
        pick(page, "Open background image…")
        shown(page, name)
        for radiological in (False, True):
            page.locator("#results-radiological").set_checked(radiological)
            settled(page)
            for start, end in (corners, corners[::-1]):
                page.mouse.dblclick(*image_point(page, 0.5, 0.5))
                page.locator("#world-go").click()
                drag(page, tuple(map(float, start)), tuple(map(float, end)), "right")
                settled(page)
                assert page.evaluate(FIELDS) == [list(map(int, expected))], (
                    name, radiological, page.evaluate(FIELDS), expected)
    print("The mouse's box: the range of the voxels under it, in a scan stored in another order and in a tilted one too.")


def endless_scan(page, files):
    """A box drawn over an infinite value leaves the contrast as it was."""
    pick(page, "Open background image…")
    shown(page, "Endless.nii")
    panel = page.locator("#manual-scan fieldset")
    controls = tone(panel, "Endless.nii")
    enter(controls["low"], 100)
    enter(controls["high"], 200)
    drag(page, (0.02, 0.02), (0.3, 0.9), "right")
    settled(page)
    assert page.evaluate(FIELDS) == [[100, 200]]
    page.reload()
    shown(page, "Endless.nii")
    assert page.evaluate(FIELDS) == [[100, 200]]
    expect(controls["high"]).to_have_value("200")
    print("An infinite value under the mouse's box changes nothing, now or after a reload.")


def map_frames(page, files):
    """A map sequence shown on its own keeps its range and its colors while its lowest value changes."""
    pick(page, "Open background image…")
    shown(page, "Cine.nii")
    pick(page, "Add file…")
    panel = layer_panel(page, "Sinking.nii")
    panel.get_by_role("button", name="Inspect independently", exact=True).click()
    expect(panel.locator(".color-trigger")).to_be_visible()
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
    controls = tone(panel, "Sinking.nii")
    panel.get_by_role("slider", name="Sinking.nii opacity", exact=True).fill("1")
    enter(controls["low"], -30)
    enter(controls["high"], 10)
    first, middle, last = gradient(page, "viridis", 0, 0.5, 1)
    for frame in (0, 1, 2, 1):
        page.locator("#frame-index").fill(str(frame))
        expect(page.locator("#frame-position")).to_have_text(f"{frame + 1} / 3")
        expect(controls["low"]).to_have_value("-30")
        # -50, -30, -10 and 10 lie eight columns further right in each frame.
        shift = 8 * frame
        found = colors(page, 2 + shift, 6 + shift, 10 + shift, 14 + shift) if frame < 2 else colors(page, 18, 22)
        wanted = [first, first, middle, last] if frame < 2 else [first, first]
        assert alike(found, wanted), (frame, found, wanted)
    print("Three frames of a map on its own: one range, and values below it in the first color in every frame.")


def flat_frame(page, files):
    """A frame with one value keeps the map's controls, and its threshold still hides."""
    pick(page, "Open background image…")
    shown(page, "Cine.nii")
    pick(page, "Add file…")
    panel = layer_panel(page, "Pulse.nii")
    panel.get_by_role("button", name="Confirm same-order frames", exact=True).click()
    expect(panel.locator(".color-trigger")).to_be_visible()
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    panel.get_by_role("slider", name="Pulse.nii opacity", exact=True).fill("1")
    controls = tone(panel, "Pulse.nii")
    enter(controls["high"], 50)
    threshold = panel.get_by_role("checkbox", name="Threshold")
    threshold.check()
    panel.get_by_role("button", name="Hide", exact=True).click()
    gray = lambda color: color[0] == color[1] == color[2]
    for frame in (0, 1, 2, 1):
        page.locator("#frame-index").fill(str(frame))
        expect(page.locator("#frame-position")).to_have_text(f"{frame + 1} / 3")
        expect(controls["high"]).to_be_visible()
        expect(controls["high"]).to_have_value("50")
        expect(threshold).to_be_checked()
        expect(page.locator("#color-bar-name")).to_have_text("Pulse.nii")
        # -40 lies in column 4 and 40 in column 20. Zero and below are not painted, so the scan's gray shows.
        negative, positive = colors(page, 4, 20)
        assert gray(negative) and gray(positive) == (frame == 1), (frame, negative, positive)
    print("A map sequence with a frame of one value: the controls stay, and the threshold hides that frame.")


def negative_scale(page, files):
    """A file that scales its values by a negative number has its lowest value at the low end."""
    pick(page, "Open background image…")
    shown(page, "Falling.nii")
    panel = page.locator("#manual-scan fieldset")
    controls = tone(panel, "Falling.nii")
    opened = [float(controls[end].input_value()) for end in ("low", "high")]
    assert 520 <= opened[0] < opened[1] <= 1000, opened
    pressed(panel, "Auto")
    panel.get_by_role("button", name="Full", exact=True).click()
    assert page.evaluate(FIELDS) == [[520, 1000]]
    # The higher value is the brighter one: 980 in column 1, 540 in column 23.
    bright, dark = colors(page, 1, 23)
    assert bright[0] > 235 and dark[0] < 20, (bright, dark)
    enter(controls["high"], 900)
    assert page.evaluate(FIELDS) == [[520, 900]]
    # The right mouse button gives a range the same way round.
    drag(page, (0.02, 0.02), (0.3, 0.9), "right")
    page.wait_for_function("() => (" + FIELDS + ")()[0][1] !== 900")
    chosen = page.evaluate(FIELDS)[0]
    assert 520 <= chosen[0] < chosen[1] <= 1000, chosen
    shows(controls["low"], chosen[0], 480)
    shows(controls["high"], chosen[1], 480)
    page.mouse.dblclick(*image_point(page, 0.5, 0.5))
    page.wait_for_function("chosen => JSON.stringify((" + FIELDS + ")()[0]) !== JSON.stringify(chosen)", arg=chosen)
    pressed(panel, "Auto")
    shows(controls["low"], opened[0], 480)
    # A map of this kind has its controls too.
    pick(page, "Add file…")
    panel = displayed(page, "Falling map.nii")
    controls = tone(panel, "Falling map.nii")
    expect(controls["low"]).to_be_visible()
    panel.get_by_role("button", name="Full", exact=True).click()
    expect(controls["low"]).to_have_value("-12")
    expect(controls["high"]).to_have_value("0")
    print("Negative scaling: contrast from the lowest to the highest value, by number, preset and mouse.")


def color_bar(page, files):
    """The strip names the map or the scan, marks the value at the crosshair, and can be put away."""
    pick(page, "Open background image…")
    shown(page, "Scan.nii")
    bar, name = page.locator("#color-bar"), page.locator("#color-bar-name")
    toggle = page.get_by_role("checkbox", name="Color bar", exact=True)
    expect(toggle).to_be_checked()
    expect(bar).to_be_visible()
    expect(name).to_have_text("Scan.nii")
    canvas = page.locator("#gl")
    with_bar = canvas.bounding_box()
    strip = bar.bounding_box()
    assert strip["width"] == 92 and abs(with_bar["x"] + with_bar["width"] - strip["x"]) < 1, (with_bar, strip)
    header = page.locator(".topbar").bounding_box()

    pick(page, "Add file…")
    panel = displayed(page, "Signed.nii")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    expect(name).to_have_text("Signed.nii")
    # Layers come and go without moving the image.
    assert canvas.bounding_box() == with_bar and page.locator(".topbar").bounding_box() == header
    controls = tone(panel, "Signed.nii")
    enter(controls["low"], -50)
    enter(controls["high"], 50)
    ticks = page.locator("#color-bar-ticks span")
    expect(ticks).to_have_text(["-40", "-20", "0", "20", "40"])
    tops = ticks.evaluate_all("ticks => ticks.map(tick => parseFloat(tick.style.top))")
    assert all(abs(top - wanted) < 1e-6 for top, wanted in zip(tops, [90, 70, 50, 30, 10])), tops

    marker = page.locator("#color-bar-value")
    for column, value, top in ((14, "10", 40), (22, "50", 0), (24, "60", 0), (2, "-50", 100), (16, "20", 30)):
        for axis, world in zip("ras", at(column)):
            page.locator("#world-" + axis).fill(str(world))
        page.locator("#world-go").click()
        expect(marker).to_have_text(value)
        assert abs(marker.evaluate("marker => parseFloat(marker.style.top)") - top) < 1e-6, (column, top)
    # The label of the value hides the tick that it covers.
    assert ticks.evaluate_all("ticks => ticks.map(tick => tick.classList.contains('is-covered'))") == [
        False, False, False, True, False]

    # The ramp shows what is painted: with a threshold, nothing between the two gradients.
    panel.get_by_role("checkbox", name="Threshold", exact=True).check()
    panel.get_by_role("button", name="Hide", exact=True).click()
    enter(controls["cut"], 20)
    panel.get_by_role("checkbox", name="Own colors for negatives", exact=True).check()
    ramp = page.locator("#color-bar-ramp").evaluate("""ramp => {
      const context = ramp.getContext("2d"), height = ramp.height;
      return [0.05, 0.25, 0.5, 0.75, 0.95].map(share =>
        [...context.getImageData(0, Math.floor(share * height), 1, 1).data]);
    }""")
    assert [color[3] for color in ramp] == [255, 255, 0, 255, 255], ramp
    assert ramp[0][:3] != ramp[4][:3] and ramp[4][2] > ramp[4][0], ramp

    panel.get_by_role("checkbox", name="Show layer", exact=True).uncheck()
    expect(name).to_have_text("Scan.nii")
    panel.get_by_role("checkbox", name="Show layer", exact=True).check()
    expect(name).to_have_text("Signed.nii")

    toggle.uncheck()
    expect(bar).to_be_hidden()
    page.wait_for_function("width => document.getElementById('gl').getBoundingClientRect().width === width",
                           arg=with_bar["width"] + 92)
    page.reload()
    shown(page, "Scan.nii")
    expect(toggle).not_to_be_checked()
    expect(bar).to_be_hidden()
    toggle.check()
    expect(bar).to_be_visible()
    expect(name).to_have_text("Signed.nii")
    # A narrow window has no room for the strip.
    page.set_viewport_size({"width": 600, "height": 800})
    expect(bar).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    print("Color bar: scan or map, round ticks, the crosshair's value, the painted ranges, and no strip when off or narrow.")


def frames_keep_range(page, files):
    """A chosen range stays from frame to frame."""
    pick(page, "Open background image…")
    shown(page, "Cine.nii")
    panel = page.locator("#manual-scan fieldset")
    controls = tone(panel, "Cine.nii")
    enter(controls["low"], 90)
    enter(controls["high"], 210)
    for frame in (1, 2, 0):
        page.locator("#frame-index").fill(str(frame))
        expect(page.locator("#frame-position")).to_have_text(f"{frame + 1} / 3")
        assert page.evaluate(FIELDS) == [[90, 210]]
        expect(controls["low"]).to_have_value("90")
        expect(controls["high"]).to_have_value("210")
    assert "frame on display" in panel.get_by_role("button", name="Full", exact=True).get_attribute("title")
    print("A sequence keeps the chosen contrast in every frame.")


def results_index(root):
    root.mkdir()
    for name, values, kind in (("t1.nii", SCAN_VALUES, np.int16), ("signed.nii", MAP_VALUES, np.float32),
                               ("other.nii", X * 40, np.float32)):
        volume(root, name, columns(values).astype(kind))
    roi = np.zeros(SHAPE, np.uint8)
    roi[8:16, 8:16, 8:16] = 1
    volume(root, "roi.nii", roi)

    def layer(aid, role, path, **fields):
        return {"id": aid, "role": role, "space": "native", "frames": 1, "path": path, **fields}

    document = {
        "format": "radiomics-results", "version": 1,
        "run": {"id": "synthetic-display", "producer": "fixture", "producer_version": "1",
                "protocol": {"id": "synthetic", "version": "1"}},
        "regions": [{"subject": "sub-001", "session": "ses-1", "roi": "roi-1", "artifacts": [
            layer("t1", "image", "t1.nii", modality="T1"),
            layer("roi", "mask", "roi.nii", name="ROI", sources=["t1"]),
            layer("signed", "map", "signed.nii", name="Signed", sources=["t1"]),
            layer("other", "map", "other.nii", name="Other", sources=["t1"]),
        ]}],
    }
    index = root / "results.json"
    index.write_text(json.dumps(document), encoding="utf-8")
    return index


def results_layers(page, _):
    """The results workspace has the same controls for its background and its overlay."""
    expect(page.locator("#world-go")).to_be_enabled()
    observe_renderer(page)
    page.locator("#results-crosshairs").uncheck()
    background = page.locator('[data-results-layer="image"]')
    overlay = page.locator('[data-results-layer="overlay"]')
    name = page.locator("#color-bar-name")
    expect(name).to_have_text("T1")
    scan = tone(background, "T1")
    expect(background.get_by_role("checkbox", name="Threshold")).to_have_count(0)
    # Each layer has its spatial information, read from the file that the browser received.
    for layer, title in ((background, "T1"), (page.locator('[data-results-layer="roi"]'), "ROI")):
        layer.get_by_text("Spatial geometry information", exact=True).click()
        expect(layer.locator("pre")).to_have_text(
            title + " · 25 × 25 × 25\nOrigin RAS -12, -12, -12\nSpacing 1, 1, 1\nOrientation\n1 0 0\n0 1 0\n0 0 1",
            use_inner_text=True)
        layer.get_by_text("Spatial geometry information", exact=True).click()
        expect(layer.locator("pre")).to_be_hidden()
    expect(page.locator('[data-results-layer="roi"] .tone')).to_be_hidden()
    page.locator("#results-roi").select_option(value="")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
    background.get_by_role("button", name="Full", exact=True).click()
    assert page.evaluate(FIELDS)[0] == [40, 280]
    plain = dict(zip(range(SHAPE[0]), colors(page, *range(SHAPE[0]))))

    page.locator("#results-overlay").select_option(label="Signed")
    expect(overlay.locator(".color-trigger")).to_be_visible()
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    expect(name).to_have_text("Signed")
    controls = tone(overlay, "Signed")
    expect(controls["low"]).to_have_value("-60")
    assert all(painted(page, plain, 2, 12, 22))
    overlay.get_by_role("checkbox", name="Threshold", exact=True).check()
    overlay.get_by_role("button", name="Hide", exact=True).click()
    enter(controls["cut"], 20)
    assert painted(page, plain, 2, 12, 16, 17, 22) == [False, False, False, True, True]
    kept = colors(page, 2, 12, 17, 22)

    # Without a background, a fade darkens the colors: a quarter at half the threshold, and nothing at zero.
    page.locator("#results-image").select_option(value="")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 1")
    opacity = overlay.locator("[data-opacity]")
    opacity.fill("1")
    overlay.get_by_role("button", name="Fade", exact=True).click()
    high = float(controls["high"].input_value())
    full = gradient(page, "viridis", (10 + 60) / (high + 60), (30 + 60) / (high + 60))
    assert alike(colors(page, 12, 14, 18), [[0, 0, 0], [round(channel / 4) for channel in full[0]], full[1]]), (
        colors(page, 12, 14, 18), full)
    overlay.get_by_role("button", name="Hide", exact=True).click()
    opacity.fill("0.65")
    page.locator("#results-image").select_option(label="T1")
    # The background brings its ROI mask back.
    page.locator("#results-roi").select_option(value="")
    page.wait_for_function("() => window.nativeAcceptanceViewer.volumes.length === 2")
    assert colors(page, 2, 12, 17, 22) == kept

    # A layer keeps its settings while another one is shown, and a locked range goes along.
    enter(controls["low"], 5)
    enter(controls["high"], 45)
    overlay.get_by_role("button", name="Lock", exact=True).click()
    page.locator("#results-overlay").select_option(label="Other")
    expect(name).to_have_text("Other")
    theirs = tone(overlay, "Other")
    expect(theirs["low"]).to_have_value("5")
    expect(theirs["high"]).to_have_value("45")
    expect(overlay.get_by_role("checkbox", name="Threshold", exact=True)).not_to_be_checked()
    overlay.get_by_role("button", name="Locked", exact=True).click()
    page.locator("#results-overlay").select_option(label="Signed")
    expect(name).to_have_text("Signed")
    expect(overlay.get_by_role("checkbox", name="Threshold", exact=True)).to_be_checked()
    expect(controls["cut"]).to_have_value("20")
    overlay.get_by_role("button", name="Reset", exact=True).click()
    assert colors(page, 2, 12, 17, 22) == kept

    # The background's range holds while overlays change, and a hidden overlay gives the strip back to it.
    enter(scan["low"], 100)
    page.locator("#results-overlay").select_option(label="ROI")
    expect(overlay.locator(".tone")).to_be_hidden()
    expect(name).to_have_text("T1")
    assert page.evaluate(FIELDS)[0] == [100, 280]
    expect(scan["low"]).to_have_value("100")
    print("Results workspace: background contrast, an overlay map's threshold, a locked range, and the color bar.")


def main(exe, python, *selected):
    manual = {check.__name__: check for check in (scan_contrast, map_threshold, map_ranges, narrow_range, below_zero,
                                                    large_values, turned_scan, endless_scan, map_frames, flat_frame, negative_scale,
                                                    color_bar,
                                                    frames_keep_range)}
    failures = []
    with tempfile.TemporaryDirectory(prefix="rvz-display-controls-") as tmp, sync_playwright() as pw:
        work = Path(tmp).resolve()
        files = make_files(work / "files")
        plans = {
            "scan_contrast": {"image": ["scan"]},
            "map_threshold": {"image": ["scan"], "map": ["signed"]},
            "map_ranges": {"image": ["scan"], "map": ["saved", "other", "flat"]},
            "narrow_range": {"image": ["scan"], "map": ["narrow", "outlier"]},
            "below_zero": {"image": ["scan"], "map": ["below"]},
            "large_values": {"image": ["scan"], "map": ["large"]},
            "turned_scan": {"image": ["slanted", "turned", "tilted"]},
            "endless_scan": {"image": ["infinite"]},
            "map_frames": {"image": ["cine"], "map": ["sinking"]},
            "flat_frame": {"image": ["cine"], "map": ["pulse"]},
            "negative_scale": {"image": ["falling"], "map": ["falling_map"]},
            "color_bar": {"image": ["scan"], "map": ["signed"]},
            "frames_keep_range": {"image": ["cine"]},
        }
        index = results_index(work / "results")
        browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for name in [*manual, "results_layers"]:
                if selected and name not in selected:
                    continue
                try:
                    if name in manual:
                        responses = work / "choices.json"
                        choices = {role: [[files[file]] for file in names] for role, names in plans[name].items()}
                        responses.write_text(json.dumps(choices, default=str), encoding="utf-8")
                        command = [python, "-I", "-c", PICKER_DRIVER, responses, work / "calls"]
                        with viewer_process(command, work) as url, page_at(browser, url) as page:
                            manual[name](page, files)
                    else:
                        with server(exe, ["--results", index], work) as url, page_at(browser, url) as page:
                            results_layers(page, files)
                    print("passed", name, flush=True)
                except Exception:
                    # The lines of this file, then the error itself.
                    trace = traceback.format_exc().splitlines()
                    here = [line.strip() for line in trace if Path(__file__).name in line]
                    print("FAILED", name, *here, *trace[-6:], sep="\n", flush=True)
                    failures.append(name)
        finally:
            browser.close()
    assert not failures, failures


if __name__ == "__main__":
    main(installed(sys.argv[1]), installed(sys.argv[2]), *sys.argv[3:])
