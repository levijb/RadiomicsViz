"""DIAGNOSTIC (scratch branch only): run results_integrity.py unchanged, with read-only probes.

Usage: python diag/probe.py <radiomicviz exe>
Env: DIAG_OUT (artifact folder), DIAG_PROBE=1 (trace and probe), DIAG_REDRAW=1 (extra drawScene after a probe).
"""

import base64
import json
import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests/acceptance"), str(ROOT / "tests")]

from playwright.sync_api import BrowserContext, BrowserType, Locator, Page  # noqa: E402

import zone_click  # noqa: E402
from results_workspace import lit_pixel_fraction  # noqa: E402

OUT = Path(os.environ["DIAG_OUT"])
OUT.mkdir(parents=True, exist_ok=True)
PROBE = os.environ.get("DIAG_PROBE") == "1"
REDRAW = os.environ.get("DIAG_REDRAW") == "1"

TRACE = r"""(() => {
  const diag = window.__diag = {ops: [], depth: 0, clears: 0, maxDepthAtClear: 0, errors: []};
  const watched = canvas => canvas && canvas.id === "slice-crosshairs";
  const P = CanvasRenderingContext2D.prototype;
  const getTransform = P.getTransform;
  for (const name of ["save", "restore", "clip", "clearRect", "fillRect", "stroke", "strokeText", "fillText",
                      "setTransform", "transform", "scale", "translate", "rotate", "resetTransform", "reset",
                      "drawImage", "putImageData", "getImageData"]) {
    const original = P[name];
    if (!original) continue;
    P[name] = function (...args) {
      if (watched(this.canvas)) {
        if (name === "save") diag.depth++;
        if (name === "restore") diag.depth = Math.max(0, diag.depth - 1);
        const entry = {op: name, t: Math.round(performance.now()), depth: diag.depth,
                       identity: getTransform.call(this).isIdentity};
        if (name === "clearRect") {
          entry.args = args.map(Math.round);
          entry.size = [this.canvas.width, this.canvas.height];
          diag.clears++;
          diag.maxDepthAtClear = Math.max(diag.maxDepthAtClear, diag.depth);
        }
        diag.ops.push(entry);
        if (diag.ops.length > 600) diag.ops.splice(0, 300);
      }
      return original.apply(this, args);
    };
  }
  for (const prop of ["width", "height"]) {
    const d = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, prop);
    Object.defineProperty(HTMLCanvasElement.prototype, prop, {...d, set(value) {
      if (watched(this)) diag.ops.push({op: "set " + prop, value, t: Math.round(performance.now())});
      return d.set.call(this, value);
    }});
  }
})();"""

STATE = r"""() => {
  const diag = window.__diag, nv = window.nativeAcceptanceViewer, overlay = document.getElementById("slice-crosshairs");
  // Every overlay op after the last one that drew pixels, compressed to op names with counts.
  let start = 0;
  diag.ops.forEach((op, i) => { if (["fillRect", "stroke", "strokeText", "fillText"].includes(op.op)) start = i; });
  const tail = [];
  for (const op of diag.ops.slice(start)) {
    const key = op.op + (op.volumes !== undefined ? "(volumes=" + op.volumes + ")" : "")
      + (op.op === "clearRect" ? JSON.stringify({args: op.args, size: op.size, depth: op.depth, identity: op.identity}) : "");
    const last = tail.at(-1);
    if (last && last.key === key) last.n++; else tail.push({key, n: 1, t: op.t});
  }
  const lastClear = [...diag.ops].reverse().find(op => op.op === "clearRect");
  const lastOp = diag.ops.at(-1);
  const style = getComputedStyle(overlay);
  return {volumes: nv?.volumes.length, depth: diag.depth, clears: diag.clears, maxDepthAtClear: diag.maxDepthAtClear,
          errors: diag.errors, lastClear, lastOp: lastOp && {op: lastOp.op, depth: lastOp.depth, identity: lastOp.identity},
          sinceLastDraw: tail, overlay: [overlay.width, overlay.height], gl: [nv?.canvas.width, nv?.canvas.height],
          visibility: style.visibility, display: style.display, now: Math.round(performance.now()),
          message: document.getElementById("results-message")?.textContent};
}"""

OVERLAY_ALPHA = r"""async () => {
  const overlay = document.getElementById("slice-crosshairs");
  const url = overlay.toDataURL();
  const image = new Image();
  image.src = url;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.width;
  canvas.height = image.height;
  const context = canvas.getContext("2d", {willReadFrequently: true});
  context.drawImage(image, 0, 0);
  const data = context.getImageData(0, 0, image.width, image.height).data;
  let alpha = 0;
  for (let i = 3; i < data.length; i += 4) if (data[i]) alpha++;
  return {alpha, url};
}"""


def log(*args):
    print("DIAG", *args, flush=True)


EXTRA_ARGS = os.environ.get("DIAG_ARGS", "").split()
if EXTRA_ARGS:
    launch = BrowserType.launch

    def launched(self, *args, **kwargs):
        kwargs["args"] = [*kwargs.get("args", []), *EXTRA_ARGS]
        log("launch args", kwargs["args"])
        return launch(self, *args, **kwargs)

    BrowserType.launch = launched

if os.environ.get("DIAG_SHOTS") == "1":
    # Keep every canvas screenshot that check() takes, to compare the ones an equality assertion rejects.
    locator_screenshot = Locator.screenshot
    shots = [0]

    def kept(self, *args, **kwargs):
        data = locator_screenshot(self, *args, **kwargs)
        caller = sys._getframe(1)
        if caller.f_code.co_name == "check":
            shots[0] += 1
            (OUT / f"shot{shots[0]:02d}-line{caller.f_lineno}.png").write_bytes(data)
        return data

    Locator.screenshot = kept

if PROBE:
    new_page = BrowserContext.new_page

    def traced(self, *args, **kwargs):
        page = new_page(self, *args, **kwargs)
        page.add_init_script(TRACE)
        page.on("console", lambda m: log("CONSOLE", m.type, m.text) if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: log("PAGEERROR", e))
        return page

    BrowserContext.new_page = traced

    original_setup = zone_click.setup

    def setup(page, fixture):
        original_setup(page, fixture)
        page.evaluate("""() => {
          const nv = window.nativeAcceptanceViewer, inner = nv.drawScene, diag = window.__diag;
          nv.drawScene = function (...args) {
            diag.ops.push({op: "drawScene", volumes: nv.volumes.length, t: Math.round(performance.now())});
            try {
              return inner.apply(this, args);
            } catch (error) {
              diag.errors.push(String(error && error.stack || error));
              throw error;
            }
          };
        }""")

    zone_click.setup = setup

    screenshot = Page.screenshot
    count = [0]

    def probed(self, *args, **kwargs):
        data = screenshot(self, *args, **kwargs)
        if kwargs.get("clip") and sys._getframe(1).f_code.co_name == "assert_empty_view":
            count[0] += 1
            name = f"{count[0]:02d}-line{sys._getframe(2).f_lineno}"
            (OUT / f"{name}-clip.png").write_bytes(data)
            lit = lit_pixel_fraction(self, data)
            state = self.evaluate(STATE)
            overlay = self.evaluate(OVERLAY_ALPHA)
            (OUT / f"{name}-overlay.png").write_bytes(base64.b64decode(overlay["url"].split(",", 1)[1]))
            self.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            again = screenshot(self, clip=kwargs["clip"])
            screenshot(self, path=OUT / f"{name}-page.png")
            log(name, json.dumps({"screenshot_lit_fraction": lit, "overlay_alpha_pixels": overlay["alpha"],
                                  "screenshot_lit_fraction_after_2_frames": lit_pixel_fraction(self, again),
                                  "state": state}))
            if REDRAW:
                self.evaluate("() => window.nativeAcceptanceViewer.drawScene()")
                redrawn = self.evaluate(OVERLAY_ALPHA)
                (OUT / f"{name}-overlay-after-redraw.png").write_bytes(
                    base64.b64decode(redrawn["url"].split(",", 1)[1]))
                log(name, "after one more drawScene:", json.dumps({"overlay_alpha_pixels": redrawn["alpha"],
                                                                   "state": self.evaluate(STATE)}))
        return data

    Page.screenshot = probed

sys.argv = [str(ROOT / "tests/acceptance/results_integrity.py"), *sys.argv[1:]]
if os.environ.get("DIAG_SOFT") == "1":
    # Diagnostic copy only: log, instead of failing, the non-empty screenshot equalities that a software
    # 2D canvas breaks (lines 152, 167, 230), so the empty-view checks still run. Line numbers are kept.
    def soft_equal(actual, expected):
        if actual != expected:
            log(f"SOFT screenshot mismatch at line {sys._getframe(1).f_lineno}")

    source = Path(sys.argv[0]).read_text(encoding="utf-8")
    for name in ("before", "without_label"):
        source = source.replace(f"assert canvas.screenshot() == {name}", f"soft_equal(canvas.screenshot(), {name})")
    exec(compile(source, sys.argv[0], "exec"), {"__name__": "__main__", "__file__": sys.argv[0],
                                                "soft_equal": soft_equal})
else:
    runpy.run_path(sys.argv[0], run_name="__main__")
