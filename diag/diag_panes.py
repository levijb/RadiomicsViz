"""DIAGNOSTIC (not for merge): run pane_navigation manual() + indexed() several times with instrumentation.

Times the readout wait after "Cropped feature" is selected (pane_navigation.py line 437), logs network and
console events for every page, and on a failure there keeps polling the readout for 60 s and records state.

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
    overlay: select?.value, overlay_label: select?.selectedOptions[0]?.textContent,
    volumes: nv ? nv.volumes.map(volume => [volume.name, volume.id, Array.from(volume.dims || []).slice(1, 4)]) : null,
    readout: document.getElementById("readout")?.textContent,
    body: document.body.className, dataset: JSON.stringify(document.body.dataset),
    notices: Array.from(document.querySelectorAll("[role=status],[role=alert],[aria-live]"))
      .map(element => [element.id, element.hidden, element.textContent.trim().slice(0, 200)]),
    crosshair: nv ? Array.from(nv.scene.crosshairPos) : null,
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
        record["selected_page"] = len(record["pages"]) - 1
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
        record["clock"] = clock
        record["pages"].append({"phase": record["phase"], "opened": round(start - record["began"], 1), "events": events})
        short = lambda url: url.split("?")[0].split("/api/")[-1][-80:]  # noqa: E731
        page.on("request", lambda r: events.append([clock(), "request", r.method, short(r.url)]))
        page.on("response", lambda r: events.append([clock(), "response", r.status, short(r.url)]))
        page.on("requestfailed", lambda r: events.append([clock(), "failed", short(r.url), r.failure]))
        page.on("console", lambda m: events.append([clock(), "console", m.type, m.text[:300]]))
        page.on("pageerror", lambda e: events.append([clock(), "pageerror", str(e)[:300]]))
        try:
            yield page
        except AssertionError:
            record["state_at_failure"] = page.evaluate(STATE)
            page.screenshot(path=str(out / f"run{record['run']}-failure.png"))
            if "selected_at" in record and "expect_done_at" in record:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if "Cropped feature" in page.locator("#readout").inner_text():
                        record["readout_seen_at"] = clock()
                        break
                    time.sleep(0.25)
                record["state_after_wait"] = page.evaluate(STATE)
            raise


def server_waits(events):
    pending, durations = {}, []
    for event in events:
        if event[1] == "request":
            pending.setdefault(event[3], []).append(event[0])
        elif event[1] == "response" and pending.get(event[3]):
            durations.append([event[3], round(event[0] - pending[event[3]].pop(0), 3)])
    return durations


pn.page_at = page_at
pn.expect = lambda target, *args, **kwargs: (TimedExpect(target) if not args and not kwargs
                                             else real_expect(target, *args, **kwargs))
summary = []
with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    for run in range(runs):
        record.clear()
        record.update(run=run, pages=[], began=time.monotonic(), phase="manual")
        with tempfile.TemporaryDirectory(prefix="rvz-panes-") as temp:
            work = Path(temp)
            try:
                pn.manual(browser, work, python)
                record["manual_s"] = round(time.monotonic() - record["began"], 1)
                record["phase"] = "indexed"
                pn.indexed(browser, work, exe)
                outcome = "pass"
            except AssertionError as error:
                record["traceback"] = traceback.format_exc()
                where = [line.strip() for line in record["traceback"].splitlines() if "pane_navigation.py" in line]
                outcome = "FAIL at " + (where[-1] if where else "?") + ": " + " / ".join(str(error).splitlines()[:2])
        result = {key: value for key, value in record.items() if key not in {"clock", "began"}}
        result.update(outcome=outcome, seconds=round(time.monotonic() - record["began"], 1))
        waits = {}
        for page in result["pages"]:
            durations = server_waits(page["events"])
            entry = waits.setdefault(page["phase"], {"requests": 0, "wait_s": 0.0, "slowest": []})
            entry["requests"] += len(durations)
            entry["wait_s"] = round(entry["wait_s"] + sum(d for _, d in durations), 2)
            entry["slowest"] = sorted(entry["slowest"] + durations, key=lambda item: -item[1])[:5]
        result["server_waits"] = waits
        selected = result.get("selected_at")
        if selected is not None:
            events = result["pages"][result["selected_page"]]["events"]
            result["overlay_events"] = [event for event in events if event[0] >= selected - 1][:40]
        (out / f"run{run}.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        compact = {phase: (w["requests"], w["wait_s"], w["slowest"][:2]) for phase, w in waits.items()}
        line = (f"run {run}: {outcome} ({result['seconds']}s, manual {result.get('manual_s')}s); "
                f"selected_at={selected} expect_done_at={result.get('expect_done_at')} "
                f"readout_seen_at={result.get('readout_seen_at')} server(requests, wait, slowest)={compact}")
        print(line, flush=True)
        summary.append(line)
    browser.close()
(out / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
