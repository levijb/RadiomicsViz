"""Render inputs with the surviving viewer and a run with the upgraded viewer."""

import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser import check_november, page_at, read_direct, server, viewer_process
from fixtures import direct_files, partial_november, snapshot_tree


def check_produced_run(page):
    page.get_by_role("link", name="sub-synthetic / ses-01 / lesion_001", exact=True).click()
    page.get_by_role("button", name="Jump to region centroid").click()
    expect(page.locator("#readout")).to_contain_text("region mask: 1")
    page.get_by_role("button", name="Whole-region features").click()
    expect(page.locator("#t-whole")).to_contain_text("original_firstorder_Mean")


def check_survivor(browser, viewer, work):
    ordinary, november = work / "ordinary files", work / "partial November"
    direct_files(ordinary)
    manifest, _, _ = partial_november(november)
    before = snapshot_tree(ordinary, november)
    with (
        server(viewer, ["--image", ordinary / "image.nii.gz", "--mask", ordinary / "left.nii.gz"], work) as url,
        page_at(browser, url) as page,
    ):
        page.get_by_role("combobox", name="Overlay", exact=True).select_option(label="mask · left.nii.gz")
        page.locator("#confirm-space").click()
        expect(page.locator("#relationship")).to_have_text("Showing left.nii.gz")
        read_direct(page, 4, 87, "left.nii.gz  1")
    with server(viewer, ["--manifest", manifest, "--verify-integrity"], work) as url, page_at(browser, url) as page:
        check_november(page, report_present=True)
    assert snapshot_tree(ordinary, november) == before
    print(f"Chromium {browser.version} opened ordinary files and a partial November run after removing compute.",
          flush=True)


def check_upgrade(browser, viewer, python, manifest, work):
    before = snapshot_tree(manifest.parent.parent)
    with server(viewer, ["--manifest", manifest], work) as url, page_at(browser, url) as page:
        check_produced_run(page)
    print(f"Chromium {browser.version} opened the produced November manifest through the upgraded CLI.", flush=True)
    command = [python, "-I", Path(__file__).with_name("coexist_probe.py"), "serve", manifest]
    with viewer_process(command, work) as url, page_at(browser, url) as page:
        check_produced_run(page)
    print("Public serve accepted manifest_path and open_browser keywords and rendered the same run.", flush=True)
    assert snapshot_tree(manifest.parent.parent) == before


if __name__ == "__main__":
    mode, *paths = sys.argv[1:]
    # Following a POSIX venv interpreter symlink would leave the venv.
    arguments = [Path(value).absolute() for value in paths]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            if mode == "survivor":
                check_survivor(browser, *arguments, work=Path.cwd())
            elif mode == "upgrade":
                check_upgrade(browser, *arguments, work=Path.cwd())
            else:
                raise SystemExit(f"Unknown browser check: {mode}")
        finally:
            browser.close()
