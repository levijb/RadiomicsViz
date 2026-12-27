"""Without one of its scripts a page looks right but does not react. Every kind of page then asks for a reload."""

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import installed, server
from fixtures import build_tree, direct_files
from workspace_requests import results_index


def check_page(browser, url):
    """Keep back one script at a time. The first one shows the message, so it cannot report itself."""
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(url)
        message = page.get_by_role("alert")
        scripts = page.evaluate("() => Array.from(document.scripts, script => script.src)")
        assert len(scripts) > 2, scripts
        for script in scripts[1:]:
            page.route(script, lambda route: route.abort())
            page.reload()
            expect(message, script).to_have_text("Part of the viewer did not load. Reload the page.")
            page.unroute(script)
        page.reload()
        # Antivirus software and browser extensions add scripts that the page refuses. That is no reason to reload.
        page.evaluate("""() => new Promise(resolve => {
          const added = document.createElement("script");
          added.src = "https://example.invalid/added.js";
          added.addEventListener("error", () => resolve());
          document.body.append(added);
        })""")
        expect(message).to_have_count(0)
    finally:
        context.close()
    return len(scripts) - 1


def main(exe):
    with tempfile.TemporaryDirectory(prefix="viewer-missing-script-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        direct_files(work / "direct")
        pages = {"File menu": [], "direct volumes": ["--simple", "--image", work / "direct/image.nii.gz"],
                 "results": ["--results", results_index(work / "results")[0]],
                 "manifest": ["--manifest", build_tree(work / "tree")[0]]}
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for name, args in pages.items():
                with server(exe, args, work) as url:
                    print(f"{name}: reported each of {check_page(browser, url)} missing scripts.", flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main(installed(sys.argv[1]))
