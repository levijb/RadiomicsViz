"""DIAGNOSTIC (scratch branch only): try to reproduce a stale 2D overlay without the viewer or NiiVue.

A WebGL canvas with a 2D canvas on top, both 920x788 like the viewer. Each "frame" clears the WebGL canvas,
clears the overlay, and optionally draws crosshair lines and a letter inside a clip, like drawAnnotations().
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests/acceptance")]

from playwright.sync_api import sync_playwright  # noqa: E402

from results_workspace import lit_pixel_fraction  # noqa: E402

PAGE = """<!doctype html><style>body{margin:0;background:#222}#wrap{position:relative;width:920px;height:788px;
background:#000}canvas{position:absolute;inset:0;width:100%;height:100%}</style>
<div id=wrap><canvas id=gl width=920 height=788></canvas><canvas id=ov ATTRS></canvas><p id=status style="position:absolute;inset:0;display:none;place-items:center;color:#e4eaf7;font-size:52px;margin:0">Loading…</p></div>
<script>
const gl = document.getElementById('gl').getContext('webgl2');
const ov = document.getElementById('ov');
const ctx = ov.getContext('2d', WRF ? {willReadFrequently: true} : undefined);
window.frame = annotate => {
  if (ov.width !== 920) ov.width = 920;
  if (ov.height !== 788) ov.height = 788;
  gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
  ctx.clearRect(0, 0, ov.width, ov.height);
  if (!annotate) return;
  for (const [x, y] of [[8, 8], [468, 8], [8, 400]]) {
    ctx.save(); ctx.beginPath(); ctx.rect(x, y, 444, 380); ctx.clip();
    ctx.fillStyle = '#bf0000'; ctx.fillRect(x + 200, y, 1, 380); ctx.fillRect(x, y + 190, 444, 1);
    ctx.font = '600 12px sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.strokeStyle = '#080b14'; ctx.lineWidth = 3; ctx.fillStyle = '#e0e6f2';
    for (const [t, tx, ty] of [['L', x + 9, y + 190], ['R', x + 435, y + 190], ['S', x + 222, y + 9], ['I', x + 222, y + 371]]) {
      ctx.strokeText(t, tx, ty); ctx.fillText(t, tx, ty);
    }
    ctx.restore();
  }
};
window.wait = n => new Promise(r => { const step = () => n-- > 0 ? requestAnimationFrame(step) : r(); step(); });
window.alpha = async () => {
  const image = new Image(); image.src = ov.toDataURL(); await image.decode();
  const c = document.createElement('canvas'); c.width = image.width; c.height = image.height;
  const x = c.getContext('2d', {willReadFrequently: true}); x.drawImage(image, 0, 0);
  const d = x.getImageData(0, 0, c.width, c.height).data; let n = 0;
  for (let i = 3; i < d.length; i += 4) if (d[i]) n++; return n;
};
</script>"""


def sequence(page, steps):
    wrap = page.locator("#wrap")
    record = []
    for step in steps:
        kind, _, arg = step.partition(":")
        if kind == "draw":
            page.evaluate("() => frame(true)")
        elif kind == "clear":
            page.evaluate("() => frame(false)")
        elif kind == "wait":
            page.evaluate("n => wait(n)", int(arg))
        elif kind == "shot":
            record.append(round(lit_pixel_fraction(page, wrap.screenshot()), 5))
        elif kind == "loading":
            page.evaluate("on => { document.getElementById('status').style.display = on ? 'grid' : 'none'; }", arg == "on")
        elif kind == "alpha":
            record.append(("alpha", page.evaluate("alpha()")))
    return record


SEQUENCES = {
    "draw, then clear-only frames with screenshots between": [
        "draw", "wait:2", "shot", "draw", "wait:2", "shot",
        "clear", "wait:2", "shot", "clear", "wait:2", "shot", "clear", "wait:2", "shot", "clear", "shot", "alpha"],
    "draw, two clears in one task, screenshot": [
        "draw", "wait:2", "shot", "clear", "clear", "shot", "clear", "wait:1", "shot", "alpha"],
    "many draws, then clear-only frames, no waits": [
        *["draw", "shot"] * 4, *["clear", "shot"] * 5, "alpha", "clear", "alpha"],
    "loading notice over the canvas during clear-only frames": [
        *["draw", "wait:1"] * 20, "shot", "loading:on", "clear", "clear", "clear", "wait:1", "shot",
        "clear", "wait:2", "loading:off", "clear", "clear", "wait:2", "shot", "clear", "shot", "alpha",
        "clear", "alpha", "clear", "wait:1", "shot", "alpha"],
}

with sync_playwright() as runtime:
    for wrf, resized in ((False, False), (False, True), (True, True)):
        browser = runtime.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for name, steps in SEQUENCES.items():
            for attempt in range(2):
                page = browser.new_page(viewport={"width": 1200, "height": 900})
                page.set_content(PAGE.replace("WRF", "true" if wrf else "false")
                                 .replace("ATTRS", "" if resized else "width=920 height=788"))
                print("MINIMAL", json.dumps({"willReadFrequently": wrf, "resized": resized, "sequence": name,
                                             "attempt": attempt, "lit": sequence(page, steps)}), flush=True)
                page.close()
        browser.close()
