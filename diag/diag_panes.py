"""DIAGNOSTIC (not for merge): run pane_navigation manual() + indexed() several times with instrumentation.

Times the readout wait after "Cropped feature" is selected (pane_navigation.py line 437), logs network and
console events, and on a failure keeps polling the readout for 60 s and records the viewer state.

usage: python diag/diag_panes.py <radiomicviz exe> <viewer python> <output dir> <runs>
"""
import json
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "acceptance"))
import pane_navigation as pn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

exe, python = pn.installed(sys.argv[1]), pn.installed(sys.argv[2])
out, runs = Path(sys.argv[3]), int(sys.argv[4])
out.mkdir(parents=True, exist_ok=True)
STATE = """() => {
  const nv = window.nativeAcceptanceViewer;
  const select = document.getElementById("results-overlay");
  return {
    overlay: select.value, overlay_label: select.selectedOptions[0]?.textContent,
    volumes: nv.volumes.map(volume => [volume.name, volume.id, Array.from(volume.dims || []).slice(1, 4)]),
    readout: document.getElementById("readout").textContent,
    body: document.body.className, dataset: JSON.stringify(document.body.dataset),
    notices: Array.from(document.querySelectorAll("[role=status],[role=alert],[aria-live]"))
      .map(element => [element.id, element.hidden, element.textContent.trim().slice(0, 200)]),
    crosshair: Array.from(nv.scene.crosshairPos),
  };
}"""
real_page_at, real_expect = pn.page_at, pn.expect
record = {}


class TimedExpect:
    def __init__(self, target):
        self.inner = real_expect(target)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def to_contain_text(self, text, **kwargs):
        if "Cropped feature" not in str(text):
            return self.inner.to_contain_text(text, **kwargs)
        record["selected_at"] = record["clock"]()
        record["selected_events"] = record["events"]
        try:
            return self.inner.to_contain_text(text, **kwargs)
        finally:
            record["expect_done_at"] = record["clock"]()


@contextmanager
def page_at(browser, url, **kwargs):
    with real_page_at(browser, url, **kwargs) as page:
        start = time.monotonic()
        clock = lambda: round(time.monotonic() - start, 3)  # noqa: E731
        events = []
        record.update(clock=clock, events=events)
        short = lambda url: url.split("?")[0].split("/api/")[-1][-80:]  # noqa: E731
        page.on("request", lambda r: events.append([clock(), "request", r.method, short(r.url)]))
        page.on("response", lambda r: events.append([clock(), "response", r.status, short(r.url)]))
        page.on("requestfinished", lambda r: events.append([clock(), "finished", short(r.url)]))
        page.on("requestfailed", lambda r: events.append([clock(), "failed", short(r.url), r.failure]))
        page.on("console", lambda m: events.append([clock(), "console", m.type, m.text[:300]]))
        page.on("pageerror", lambda e: events.append([clock(), "pageerror", str(e)[:300]]))
        try:
            yield page
        except AssertionError:
            if "selected_at" in record and "readout_seen_at" not in record:
                record["state_at_failure"] = page.evaluate(STATE)
                page.screenshot(path=str(out / f"run{record['run']}-failure.png"))
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if "Cropped feature" in page.locator("#readout").inner_text():
                        record["readout_seen_at"] = clock()
                        break
                    time.sleep(0.25)
                record["state_after_wait"] = page.evaluate(STATE)
                page.screenshot(path=str(out / f"run{record['run']}-after-wait.png"))
            raise


pn.page_at = page_at
pn.expect = lambda target, *args, **kwargs: (TimedExpect(target) if not args and not kwargs
                                             else real_expect(target, *args, **kwargs))
summary = []
with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    for run in range(runs):
        record.clear()
        record["run"] = run
        with tempfile.TemporaryDirectory(prefix="rvz-panes-") as temp:
            work = Path(temp)
            began = time.monotonic()
            try:
                pn.manual(browser, work, python)
                record["clock"] = None
                pn.indexed(browser, work, exe)
                outcome = "pass"
            except AssertionError as error:
                outcome = "FAIL: " + " / ".join(str(error).splitlines()[:2]) + " | " + traceback.format_exc().splitlines()[-3]
        result = {key: value for key, value in record.items() if key not in {"clock", "events"}}
        result.update(outcome=outcome, seconds=round(time.monotonic() - began, 1))
        selected = result.get("selected_at")
        overlay_events = [event for event in result.pop("selected_events", [])
                          if "layer/feature" in str(event) or (selected and event[0] >= selected - 1)]
        result["overlay_events"] = overlay_events[:60]
        (out / f"run{run}.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        line = (f"run {run}: {outcome} ({result['seconds']}s); selected_at={selected} "
                f"expect_done_at={result.get('expect_done_at')} readout_seen_at={result.get('readout_seen_at')}")
        print(line, flush=True)
        for event in overlay_events[:25]:
            print("   ", event, flush=True)
        summary.append(line)
    browser.close()
(out / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
