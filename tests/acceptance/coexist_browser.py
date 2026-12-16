"""Check the same partial November tree through the CLI and public Python server."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from browser import check_november, page_at, viewer_process


def check(exe, python, manifest):
    commands = (
        [exe, "view", "--manifest", manifest, "--verify-integrity", "--no-browser"],
        [python, "-I", Path(__file__).with_name("coexist_probe.py"), "serve", manifest],
    )
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for command in commands:
                with viewer_process(command, Path.cwd()) as url, page_at(browser, url) as page:
                    check_november(page, report_present=True)
        finally:
            browser.close()
    print("The installed CLI and public serve() both opened the partial November run.")


if __name__ == "__main__":
    check(*(Path(arg).absolute() for arg in sys.argv[1:]))
