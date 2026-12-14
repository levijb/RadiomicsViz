"""Prove exact scientific row selection by clicking the rendered 3D mask."""

import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from browser import click_world, observe_renderer, page_at, server
from fixtures import snapshot_tree
from zone_fixtures import (
    ALTERNATE_TABLE, BLOCKED, FEATURE, KEY, PRIMARY_TABLE, SHORT_ID_REASON, alternate_rows, indexed,
    indexed_blind_text, indexed_short_id, november, rebind, reorder_tables, two_tables,
)


def click_label(page, x):
    if page.locator("body.results-viewer").count():
        click_world(page, (x, 3, 4))
        return
    # The axial slice is at z=4. The affine is identity and the 9x9 slice is square.
    canvas = page.locator("#gl")
    box = canvas.bounding_box()
    width, height = box["width"], box["height"]
    step = min(width, height) / 9
    canvas.click(position={"x": width / 2 + (x - 4) * step, "y": height / 2 + step})


def setup(page, fixture):
    if fixture.indexed:
        observe_renderer(page)
        page.locator("#results-region").select_option(label=" / ".join(KEY))
        page.locator("#results-overlay").select_option(label="Fixed k2")
        expect(page.locator("#results-legend")).to_contain_text("2 central_habitat")
    else:
        page.get_by_role("link", name=" / ".join(KEY), exact=True).click()
        expect(page.locator("#layer-info")).to_contain_text("habitat_mask_cropped fixed_k2")
        page.locator("#c-slice").select_option("axial")
        page.locator("#c-background").select_option(label="T1")
        expect(page.locator("#readout")).to_contain_text("image T1")
        page.locator("#c-centroid").click()
        page.locator("#c-habitat").select_option("fixed_k2")
    expect(page.locator("#zone-selection")).to_be_visible()
    expect(page.locator("#zone-modality")).to_have_value("T1")


def field(page, name):
    return page.locator(f'#zone-result [data-field="{name}"]')


def assert_selected(page, *, zone, name, label, modality, status, reason, value, key=KEY, table=None,
                    variant="b32", feature=FEATURE):
    expected = dict(zip(("subject_id", "session_id", "region_id"), key))
    expected.update(method="fixed_k2", variant=variant, zone_id=zone, name=name, label=str(label),
                    modality=modality, status=status, reason=reason)
    expected[feature] = value
    if table:
        expected["table"] = table
    for key, text in expected.items():
        cell = field(page, key)
        expect(cell).to_be_visible()
        expect(cell).to_have_text(text)
    expect(page.locator("#zone-chooser")).to_have_value(str(label))
    expect(page.locator("#zone-chooser option:checked")).to_have_text(f"{name} (zone {zone})")
    expect(page.locator("#zone-message")).to_be_empty()


def central(page, fixture, modality="T1"):
    blocked = modality == "FLAIR"
    assert_selected(page, zone=fixture.zone, name="central_habitat", label=2, modality=modality,
                    status="Blocked" if blocked else "Complete", reason=BLOCKED if blocked else "",
                    value="" if blocked else "12.5")
    expect(page.locator("#zone-table-field")).to_be_hidden()


def assert_voxel(page, label, x):
    text = f"{x}, 3, 4"
    expect(page.locator("#readout")).to_contain_text(text)
    expect(page.locator("#readout")).to_contain_text(
        re.compile(r"(?:habitat fixed_k2: |Fixed k2  \|  Label: )" + str(label) + r"(?!\d)")
    )


def assert_clear(page, diagnostic):
    expect(page.locator("#zone-message")).to_contain_text(diagnostic)
    expect(page.locator("#zone-result")).to_be_empty()
    expect(page.locator("#zone-chooser")).to_have_value("")


def happy(page, fixture, *, initial_zone=True):
    if initial_zone:
        page.locator("#zone-chooser").select_option("1")
        assert_selected(page, zone="0", name="peripheral_habitat", label=1, modality="T1",
                        status="Complete", reason="", value="5.5")
    click_label(page, 3)
    assert_voxel(page, 2, 3)
    central(page, fixture)
    page.locator("#zone-modality").select_option("FLAIR")
    click_label(page, 3)
    central(page, fixture, "FLAIR")


def failures(page, fixture):
    page.locator("#zone-modality").select_option("T1")
    for problem, diagnostic in (
        ("missing", "No recorded row matches"),
        ("duplicate", "Duplicate rows match"),
        ("mismatch", "disagrees with the mask label"),
    ):
        fixture.write_rows(adverse=True)
        click_label(page, 3)
        central(page, fixture)
        fixture.write_rows(adverse=True, problem=problem)
        click_label(page, 3)
        assert_clear(page, diagnostic)
        assert_voxel(page, 2, 3)
    fixture.write_rows(adverse=True)
    for x, label, diagnostic in (
        (4, 0, "Background"), (5, 5, "no recorded zone binding"), (6, 6, "conflicting zone bindings"),
    ):
        click_label(page, 3)
        central(page, fixture)
        click_label(page, x)
        assert_clear(page, diagnostic)
        assert_voxel(page, label, x)
    print("Missing, duplicate, mismatched, background, unbound and conflicting selections cleared chooser and value.")


def delayed(page, fixture):
    click_label(page, 3)
    central(page, fixture)
    pending = []

    def intercept(route):
        if parse_qs(urlsplit(route.request.url).query).get("label") == ["2"]:
            response = route.fetch()
            assert response.ok and response.json()["measurements"][0]["value"] == "12.5"
            pending.append((route, response))
        else:
            route.continue_()

    page.route("**/zone?*", intercept)
    try:
        click_label(page, 3)
        expect(page.locator("#zone-message")).to_contain_text("Reading recorded row")
        click_label(page, 4)
        assert_clear(page, "Background")
        assert len(pending) == 1
        route, response = pending.pop()
        with page.expect_response(lambda item: item.url == route.request.url) as late:
            route.fulfill(response=response)
        late.value.finished()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        assert_clear(page, "Background")
        assert_voxel(page, 0, 4)
    finally:
        for route, _ in pending:
            route.abort()
        page.unroute("**/zone?*", intercept)
    print("A delayed successful T1 response arrived after background and left chooser and value clear.")


def read_with_source_state(page, fixture, present):
    setup(page, fixture)
    if fixture.indexed:
        row = page.locator("#results-files tr").filter(has=page.get_by_role("cell", name="FLAIR", exact=True))
        expect(row.get_by_role("cell").last).to_have_text("present" if present else "missing")
    else:
        expect(page.locator("#c-background option").filter(has_text="FLAIR")).to_have_text(
            "FLAIR" if present else "FLAIR (input not found)"
        )
    page.locator("#zone-modality").select_option("FLAIR")
    click_label(page, 3)
    central(page, fixture, "FLAIR")


def run_fixture(browser, exe, fixture, work, root):
    fixture.write_rows(adverse=False)
    name = "Indexed" if fixture.indexed else "November"
    with server(exe, fixture.args, work) as url:
        before = snapshot_tree(root)
        with page_at(browser, url) as page:
            setup(page, fixture)
            happy(page, fixture)
            if fixture.indexed:
                page.get_by_role("button", name="qc", exact=True).click()
                expect(page.locator("#results-report")).to_contain_text("Synthetic indexed QC record")
        assert snapshot_tree(root) == before
        print(f"{name} target-first: label 2 selected zone {fixture.zone}; T1 Complete 12.5, FLAIR Blocked with empty measurement.")
        fixture.write_rows(adverse=True)
        before = snapshot_tree(root)
        with page_at(browser, url) as page:
            setup(page, fixture)
            happy(page, fixture)
        assert snapshot_tree(root) == before
        print(f"{name} reordered: every competing row in the table preceded the T1 target; full identity and value matched.")
        with page_at(browser, url) as page:
            setup(page, fixture)
            failures(page, fixture)
            delayed(page, fixture)
        parked = fixture.flair.with_suffix(".parked")
        fixture.flair.rename(parked)
        try:
            with page_at(browser, url) as page:
                read_with_source_state(page, fixture, False)
        finally:
            parked.rename(fixture.flair)
        with page_at(browser, url) as page:
            read_with_source_state(page, fixture, True)
        print(f"{name} FLAIR source missing then restored; recorded Blocked status, reason and empty measurement persisted.")


def check_table_choice(browser, exe, work):
    fixture = indexed(work / "two-tables")
    fixture.write_rows(adverse=True)
    alternate = two_tables(fixture)
    alternate_rows(fixture, alternate)
    for reordered in (False, True):
        if reordered:
            reorder_tables(fixture)
        with server(exe, fixture.args, work) as url, page_at(browser, url) as page:
            setup(page, fixture)
            click_label(page, 3)
            assert_clear(page, "Choose a table")
            picker = page.locator("#zone-table")
            expect(picker).to_be_visible()
            expect(picker).to_have_value("")
            for name, value in ((PRIMARY_TABLE, "12.5"), (ALTERNATE_TABLE, "18.75")):
                picker.select_option(label=name)
                assert_selected(page, zone=fixture.zone, name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value=value, table=name)
                expect(picker.locator("option:checked")).to_have_text(name)
            print(f"Indexed table choice, declarations reordered={reordered}: primary 12.5; alternate 18.75.")
            if reordered:
                alternate_id = picker.input_value()
                alternate_rows(fixture, alternate, duplicate=True)
                click_label(page, 3)
                assert_clear(page, "Duplicate rows match")
                expect(picker.locator("option:checked")).to_have_text(ALTERNATE_TABLE)
                assert_voxel(page, 2, 3)
                picker.select_option(label=PRIMARY_TABLE)
                assert_selected(page, zone=fixture.zone, name="central_habitat", label=2, modality="T1",
                                status="Complete", reason="", value="12.5", table=PRIMARY_TABLE)
                page.locator("#zone-modality").select_option("FLAIR")
                central(page, fixture, "FLAIR")
                expect(field(page, "table")).to_have_text(PRIMARY_TABLE)
                region_id = page.locator("#results-region").input_value()
                layer_id = page.locator("#results-overlay").input_value()
                zone_url = f"/api/results/{region_id}/layer/{layer_id}/zone"
                invalid = page.evaluate("""async url => {
                    const response = await fetch(url);
                    return [response.status, await response.json()];
                }""", f"{zone_url}?label=2&modality=FLAIR&table={alternate_id}")
                assert invalid[0] == 422 and "no recorded row selector" in invalid[1]["message"], invalid
                print("Duplicate key cleared the chosen alternate row. FLAIR used its sole eligible table.")


def check_indexed_blind(browser, exe, work):
    fixture = indexed(work / "blind-text")
    indexed_blind_text(fixture)
    for blind in (False, True):
        args = [*fixture.args, "--blind"] if blind else fixture.args
        with server(exe, args, work) as url, page_at(browser, url) as page:
            observe_renderer(page)
            data = page.evaluate("async () => (await fetch('/api/results')).json()")
            region = next(item for item in data["regions"] if item["layers"])
            key = tuple(region["key"])
            if blind:
                assert all(alias != original and alias.startswith("R-") for alias, original in zip(key, KEY)), key
            else:
                assert key == KEY, key
            context = "/".join(key)
            title = "Fixed k2 for " + context
            name = "central_habitat for " + context
            reason = f"{BLOCKED} Affected region {context}."
            layer = next(item for item in region["layers"] if item["role"] == "labels")
            assert layer["name"] == title and layer["labels"]["2"] == name, layer
            page.locator("#results-region").select_option(label=" / ".join(key))
            page.locator("#results-overlay").select_option(label=title)
            expect(page.locator("#results-overlay option:checked")).to_have_text(title)
            expect(page.locator("#results-legend")).to_contain_text(name)
            page.locator("#zone-modality").select_option(label="FLAIR")
            with page.expect_response(lambda response: "/zone?" in response.url) as recorded:
                click_label(page, 3)
            assert recorded.value.ok
            selection = recorded.value.json()
            assert selection["status"] == "blocked" and selection["reason"] == reason and selection["name"] == name
            assert_selected(page, zone=fixture.zone, name=name, label=2, modality="FLAIR", status="Blocked",
                            reason=reason, value="", key=key)
            expect(page.locator("#readout")).to_contain_text(title + "  |  Label: 2")
            for output in (json.dumps(data), json.dumps(selection), page.locator("body").inner_text()):
                for identifier in KEY:
                    assert (identifier in output) == (not blind), (identifier, output)
            print(f"Indexed blind={blind}: API and browser show {title!r}, Blocked, and {reason!r}.")


def check_short_id_blind(browser, exe, work):
    fixture = indexed_short_id(work / "short-id")
    before = snapshot_tree(fixture.source.parent)
    scientific_results = []
    for blind in (False, True):
        args = [*fixture.args, "--blind"] if blind else fixture.args
        with server(exe, args, work) as url, page_at(browser, url) as page:
            observe_renderer(page)
            data = page.evaluate("async () => (await fetch('/api/results')).json()")
            region = next(item for item in data["regions"] if item["layers"])
            key = tuple(region["key"])
            if blind:
                assert all(alias.startswith("R-") for alias in key), key
            else:
                assert key == fixture.key, key
            context = "/".join(key)
            title = "Fixed k2 for " + context
            name = "central_habitat for " + context
            reason = f"{BLOCKED} Affected region {context}." + SHORT_ID_REASON.format(subject=key[0])

            image = next(item for item in region["layers"] if item["role"] == "image" and item["name"] == "T1")
            assert image["modality"] == "T1", image
            assert data["run"]["producer_version"] == "1.0" and data["run"]["protocol"]["version"] == "1"
            layer = next(item for item in region["layers"] if item["role"] == "labels")
            assert (layer["name"], layer["labels"]["2"], layer["variant"]) == (title, name, fixture.variant), layer
            binding = next(item for item in layer["bindings"] if item["label"] == 2)
            assert binding == {"label": 2, "zone_id": "017", "name": name}, binding
            assert {"id": "T1", "name": "T1"} in layer["measurement_modalities"]

            page.locator("#results-region").select_option(label=" / ".join(key))
            page.locator("#results-overlay").select_option(label=title)
            expect(page.locator("#results-overlay option:checked")).to_have_text(title)
            expect(page.locator("#results-image option:checked")).to_have_text("T1")
            expect(page.locator("#results-legend")).to_contain_text(name)
            expect(page.locator("#zone-modality")).to_have_value("T1")
            click_label(page, 3)
            assert_clear(page, "Choose a table")
            expect(page.locator("#readout")).to_contain_text(title + "  |  Label: 2")

            def verify_selection(response, *, modality, table, value, status, row_reason):
                assert response.ok
                selection = response.json()
                assert selection["identity"] == dict(zip(
                    ("subject_id", "session_id", "region_id", "method", "variant", "zone_id", "modality"),
                    (*key, "fixed_k2", "b16", "017", modality),
                )), selection
                assert selection["measurements"] == [{"feature": fixture.feature, "value": value}], selection
                assert selection["status"] == status and selection["reason"] == row_reason and selection["name"] == name
                assert_selected(page, zone="017", name=name, label=2, modality=modality, status=status.capitalize(),
                                reason=row_reason, value=value, key=key, table=table,
                                variant="b16", feature=fixture.feature)
                fields = ("method", "variant", "zone_id", "modality")
                return tuple(selection["identity"][field] for field in fields), selection["measurements"]

            mode_results = []
            for table, value in ((PRIMARY_TABLE, "12.5"), (ALTERNATE_TABLE, "18.75")):
                with page.expect_response(lambda response: "/zone?" in response.url and "table=" in response.url) as row:
                    page.locator("#zone-table").select_option(label=table)
                mode_results.append(verify_selection(row.value, modality="T1", table=table, value=value,
                                                     status="complete", row_reason=""))
            with page.expect_response(lambda response: "/zone?" in response.url and "modality=FLAIR" in response.url) as row:
                page.locator("#zone-modality").select_option("FLAIR")
            mode_results.append(verify_selection(row.value, modality="FLAIR", table=PRIMARY_TABLE, value="",
                                                 status="blocked", row_reason=reason))
            scientific_results.append(mode_results)
            print(f"Indexed subject 1, blind={blind}: T1 / b16 / zone 017 / {fixture.feature} = 12.5 and 18.75.")
            print(f"API and browser title: {title}. Recorded Blocked reason: {reason}")
    assert scientific_results[0] == scientific_results[1]
    assert snapshot_tree(fixture.source.parent) == before


def main(exe):
    with tempfile.TemporaryDirectory(prefix="viewer-zone-click-") as temp, sync_playwright() as playwright:
        work = Path(temp).resolve()
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        print("Browser:", browser.version, flush=True)
        try:
            legacy_root, indexed_root = work / "november", work / "indexed"
            run_fixture(browser, exe, november(legacy_root), work, legacy_root)
            fixture = indexed(indexed_root)
            run_fixture(browser, exe, fixture, work, indexed_root)
            rebind(fixture)
            fixture.write_rows(adverse=True)
            before = snapshot_tree(indexed_root)
            with server(exe, fixture.args, work) as url, page_at(browser, url) as page:
                setup(page, fixture)
                happy(page, fixture)
            assert snapshot_tree(indexed_root) == before
            print('Indexed label 2 selected the exact nonconsecutive ID "017", including its leading zero.')
            check_table_choice(browser, exe, work)
            check_indexed_blind(browser, exe, work)
            check_short_id_blind(browser, exe, work)
        finally:
            browser.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
