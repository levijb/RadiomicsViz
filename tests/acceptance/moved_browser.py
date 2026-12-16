"""Open the hash-verified Linux fixture in the independently installed Windows viewer."""

import csv
import math
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import expect, sync_playwright

from browser import click_world, observe_renderer, page_at, server
from fixtures import file_sha256, read_json

T1 = Path("sub-synthetic/anat/sub-synthetic_T1w_preprocessed.nii")
FLAIR = Path("sub-synthetic/anat/sub-synthetic_FLAIR_preprocessed.nii.gz")
REASON = "Synthetic historical QC held this zone."
WORLD = (-19.25, 15.5, 30.75)
MEAN = "original_firstorder_Mean"
WHOLE_TABLE = Path("tables/whole/b32/whole_region.csv")
FEATURE_TABLE = Path("tables/habitat_features/b32/habitat_features.csv")
FLAIR_MAP = "FLAIR · " + MEAN
LABEL = "fixed_k2 (source grid)"


def inventory(root):
    return {p.relative_to(root).as_posix(): file_sha256(p) for p in root.rglob("*") if p.is_file()}


def whole_measurement(path, modality):
    with path.open(encoding="utf-8", newline="") as stream:
        row, = [row for row in csv.DictReader(stream) if row["modality"] == modality]
    assert row["error"] == ""
    return float(row[MEAN])


def zone_row(path, modality="T1"):
    with path.open(encoding="utf-8", newline="") as stream:
        row, = [row for row in csv.DictReader(stream)
                if (row["method"], row["zone_id"], row["modality"]) == ("fixed_k2", "1", modality)]
    return row


def api(page, relative="/api/results"):
    return page.request.get(urljoin(page.url, relative))


def cell(page, name):
    return page.locator("#results-files tr").filter(has=page.get_by_role("cell", name=name, exact=True))


def available(page, name, expected):
    expect(cell(page, name).get_by_role("cell").last).to_have_text(expected, timeout=20000)


def selected(page, digest, modality="T1"):
    fields = {"label": "2", "zone_id": "1", "modality": modality, "variant": "b32", "method": "fixed_k2",
              "status": "Blocked", "reason": REASON, MEAN: "",
              "table_producer_identity": "Unverified (exported snapshot)", "table_export_sha256": digest}
    for field, expected in fields.items():
        expect(page.locator(f'#zone-result [data-field="{field}"]')).to_have_text(expected)


def sample(page, name, expected):
    locator = page.locator("#readout")
    expect(locator).to_contain_text("Position (RAS mm)  -19.25, 15.5, 30.75")
    if name in {"T1", "FLAIR"}:
        expect(page.locator("#results-image option:checked")).to_have_text(name)
        locator = page.locator("#background-readout")
        pattern = r"\|\s+Voxel intensity: (\S+)"
    else:
        pattern = re.escape(name) + r"\s+\|\s+(?:Label|Voxel value): (\S+)"
    match = re.search(pattern, locator.inner_text())
    assert match and math.isclose(float(match[1]), expected, rel_tol=1e-6), locator.inner_text()


def select(page, selector, name):
    menu = page.locator(selector)
    option = menu.get_by_role("option", name=name, exact=True)
    menu.select_option(value=option.get_attribute("value"))


def click_row(page, digest):
    select(page, "#results-overlay", LABEL)
    expect(page.locator("#zone-selection")).to_be_visible()
    page.locator("#zone-modality").select_option("T1")
    click_world(page, WORLD)
    sample(page, LABEL, 2)
    selected(page, digest)


def reconnect(page, layer, path, message):
    page.locator("#reconnect-image").select_option(layer["id"])
    page.locator("#reconnect-path").fill(str(path))
    page.get_by_role("button", name="Reconnect", exact=True).click()
    expect(page.locator("#reconnect-status")).to_have_text(message, timeout=20000)


def public_index(page):
    document = api(page).json()
    region, = document["regions"]
    layers = {layer["name"]: layer for layer in region["layers"]}
    table, = [record for record in document["artifacts"] if record["name"] == "Habitat features"]
    assert table["fingerprint_state"] == "unavailable" and "producer_fingerprint" not in table
    return region["id"], layers, table["export_fingerprint"]["sha256"]


def moving(browser, exe, bundles, name, work, root=None):
    args = ["--results", bundles / name]
    if root:
        args.extend(("--source-root", f"study={root}"))
    return server(exe, args, work)


def check_independent(browser, exe, bundles, work, historical, edited, record):
    historical_sha, edited_sha = (record[name + "_sha256"] for name in ("historical", "edited"))
    conflict = "producer fingerprint conflict"
    t1_map = "T1 · " + MEAN
    for stage, evidence in record["independent_results"].items():
        stale = f"{stage}-stale"
        for root in (historical, edited):
            with moving(browser, exe, bundles, stale, work, root) as url, page_at(browser, url) as page:
                observe_renderer(page)
                available(page, "T1", conflict)
                document = api(page).json()
                region, = document["regions"]
                layer, = [entry for entry in region["layers"] if entry["name"] == "T1"]
                layer_url = f"/api/results/{region['id']}/layer/{layer['id']}"
                assert {(claim["record"], claim["sha256"]) for claim in layer["producer_claims"]} == {
                    ("manifest", edited_sha), (evidence["origin"], historical_sha)}
                assert "producer_fingerprint" not in layer
                cell(page, "T1").locator("summary").click()
                expect(cell(page, "T1")).to_contain_text(historical_sha)
                expect(cell(page, "T1")).to_contain_text("manifest · " + edited_sha)
                expect(cell(page, "T1")).to_contain_text(evidence["origin"])
                assert api(page, layer_url).status == 404
                for source in (historical, edited):
                    reconnect(page, layer, source / T1, conflict)
                    available(page, "T1", conflict)
                    assert api(page, layer_url).status == 404
                available(page, "FLAIR", "present")
                overlay = "ROI" if stage == "whole" else FLAIR_MAP
                select(page, "#results-overlay", overlay)
                expect(page.locator("#readout")).to_contain_text(overlay + "  |  ")
                click_world(page, WORLD)
                sample(page, "FLAIR", 142.5)
                sample(page, overlay, 1 if stage == "whole" else 127.94444444444444)
                if stage == "whole":
                    available(page, "Whole ROI", "present")
                    assert whole_measurement(bundles / stale / "native" / WHOLE_TABLE, "T1") == evidence["old_mean"]
                else:
                    select(page, "#results-image", "None")
                    select(page, "#results-overlay", t1_map)
                    expect(page.locator("#readout")).to_contain_text(t1_map + "  |  Voxel value: ")
                    click_world(page, WORLD)
                    sample(page, t1_map, evidence["old_mean"])
        for case, root, expected, source_value in (
            ("rebuild", historical, evidence["old_mean"], 80.25),
            ("regenerated", edited, evidence["new_mean"], 81.25),
        ):
            name = f"{stage}-{case}"
            with moving(browser, exe, bundles, name, work, root) as url, page_at(browser, url) as page:
                observe_renderer(page)
                available(page, "T1", "present")
                overlay = "ROI" if stage == "whole" else t1_map
                select(page, "#results-overlay", overlay)
                expect(page.locator("#readout")).to_contain_text(overlay + "  |  ")
                click_world(page, WORLD)
                sample(page, "T1", source_value)
                if stage == "whole":
                    available(page, "Whole ROI", "present")
                    assert whole_measurement(bundles / name / "native" / WHOLE_TABLE, "T1") == expected
                else:
                    sample(page, overlay, expected)
        print(f"Windows {stage}: root binding and manual reconnect refused both stale T1 versions; "
              f"FLAIR remained readable at 142.5. Verified T1 80.25 after unchanged-byte manifest rebuild "
              f"and 81.25 after regeneration (Mean {evidence['old_mean']:.15g} -> {evidence['new_mean']:.15g}).",
              flush=True)


def check_habitat_features(browser, exe, bundles, work, historical, edited, record):
    expected = record["habitat_feature_regression"]
    cropped = "fixed_k2 (cropped)"
    with moving(browser, exe, bundles, "habitat-stale", work, edited) as url, page_at(browser, url) as page:
        observe_renderer(page)
        conflict = "producer fingerprint conflict"
        available(page, "T1", conflict)
        available(page, "FLAIR", "present")
        rid, layers, _ = public_index(page)
        claims = {(claim["record"], claim["sha256"]) for claim in layers["T1"]["producer_claims"]}
        assert (expected["origin"], record["historical_sha256"]) in claims
        assert ("manifest", record["edited_sha256"]) in claims
        for root in (historical, edited):
            reconnect(page, layers["T1"], root / T1, conflict)
        historical_row = zone_row(bundles / "habitat-stale" / "native" / FEATURE_TABLE)
        assert historical_row["zone_status"] == "complete" and historical_row[MEAN] == expected["old_mean"]
        for name in (cropped, LABEL):
            select(page, "#results-overlay", name)
            expect(page.locator("#zone-selection")).to_be_visible()
            page.locator("#zone-modality").select_option("T1")
            click_world(page, WORLD)
            sample(page, name, 2)
            sample(page, "FLAIR", 142.5)
            expect(page.locator("#zone-message")).to_have_text(
                "The recorded measurements belong to a different habitat completion.")
            expect(page.locator("#zone-historical-qc")).to_have_text("Historical recorded status · Complete")
            expect(page.locator("#zone-result")).to_be_empty()
            expect(page.locator("#zone-chooser")).to_have_value("")
            response = api(page, f"/api/results/{rid}/layer/{layers[name]['id']}/zone?label=2&modality=T1")
            assert response.status == 422
            data = response.json()
            assert "measurements" not in data and data["historical_qc"] == {"status": "complete", "reason": ""}
        select(page, "#results-overlay", FLAIR_MAP)
        expect(page.locator("#readout")).to_contain_text(FLAIR_MAP + "  |  Voxel value: ")
        click_world(page, WORLD)
        sample(page, FLAIR_MAP, 127.94444444444444)
        page.get_by_role("button", name="Habitat QC").click()
        expect(page.locator("#results-report")).to_contain_text('"status": "complete"')
        print(f"Windows stale habitat: label 2 rendered on both grids. The prior Mean {expected['old_mean']} "
              "stayed in the snapshot, with a separate diagnostic and historical Complete status. "
              "FLAIR, its Mean map, and Habitat QC opened.", flush=True)

    with moving(browser, exe, bundles, "habitat-regenerated", work, edited) as url, page_at(browser, url) as page:
        observe_renderer(page)
        available(page, "T1", "present")
        _, _, digest = public_index(page)
        select(page, "#results-overlay", cropped)
        expect(page.locator("#zone-selection")).to_be_visible()
        page.locator("#zone-modality").select_option("T1")
        click_world(page, WORLD)
        sample(page, cropped, 2)
        sample(page, "T1", 81.25)
        fields = {"modality": "T1", "zone_id": "1", "label": "2", "status": "Complete",
                  MEAN: expected["new_mean"], "table_export_sha256": digest,
                  "table_producer_identity": "Unverified (exported snapshot)"}
        for field, value in fields.items():
            expect(page.locator(f'#zone-result [data-field="{field}"]')).to_have_text(value)
        expect(page.locator("#zone-message")).to_be_empty()
        expect(page.locator("#zone-historical-qc")).to_be_hidden()
        print(f"Windows regenerated habitat: label 2 selected zone 1, T1 Mean {expected['new_mean']} "
              "matched the producer CSV.", flush=True)

    with moving(browser, exe, bundles, "habitat-unverified", work, edited) as url, page_at(browser, url) as page:
        observe_renderer(page)
        select(page, "#results-overlay", cropped)
        expect(page.locator("#zone-selection")).to_be_visible()
        page.locator("#zone-modality").select_option("FLAIR")
        click_world(page, WORLD)
        row = zone_row(bundles / "habitat-unverified" / "native" / FEATURE_TABLE, "FLAIR")
        expect(page.locator(f'#zone-result [data-field="{MEAN}"]')).to_have_text(row[MEAN])
        page.locator("#zone-modality").select_option("T1")
        expect(page.locator("#zone-message")).to_contain_text(
            "The recorded row could not be verified against the displayed habitat.")
        expect(page.locator("#zone-result")).to_be_empty()
        expect(page.locator("#zone-historical-qc")).to_be_hidden()
        print("Windows damaged per-unit features: T1 selection cleared, FLAIR row remained selectable.", flush=True)


def check(exe, fixture):
    work = Path.cwd()
    before = inventory(fixture)
    record = read_json(fixture / "fixture.json")
    assert {k: v for k, v in before.items() if k != "fixture.json"} == record["files"]
    transport = work / "transport"
    transport.mkdir()
    shutil.copytree(fixture / "bundles", transport / "bundles")
    shutil.copytree(fixture / "sources", transport / "sources")
    moved = work / "moved to a different parent"
    transport.rename(moved)
    assert not transport.exists() and record["original_roots_removed"]
    bundles, sources = moved / "bundles", moved / "sources"
    historical, edited, flair_only = (sources / name for name in ("historical", "edited", "flair-only"))
    t1, changed_t1 = historical / T1, edited / T1
    assert t1.stat().st_size == changed_t1.stat().st_size == record["same_grid"]["size_bytes"]
    assert t1.stat().st_mtime_ns == changed_t1.stat().st_mtime_ns
    historical_sha, edited_sha = (record[name + "_sha256"] for name in ("historical", "edited"))
    positive = "Source verified and reconnected."

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        print("Moved-bundle viewer Chromium", browser.version, flush=True)
        check_habitat_features(browser, exe, bundles, work, historical, edited, record)
        check_independent(browser, exe, bundles, work, historical, edited, record)
        with moving(browser, exe, bundles, "included", work) as url, page_at(browser, url) as page:
            observe_renderer(page)
            available(page, "T1", "present")
            available(page, "FLAIR", "external root unbound")
            _, layers, digest = public_index(page)
            click_row(page, digest)
            sample(page, "T1", 80.25)
            page.get_by_role("button", name="Habitat QC").click()
            qc = read_json(fixture / "evidence/subjects/sub-synthetic/sessions/ses-01/regions/lesion_001"
                           / "habitats/reference/b32/completion.json")
            expect(page.locator("#results-report")).to_contain_text(qc["scientific_config_sha256"])
            cell(page, "FLAIR").locator("summary").click()
            expect(cell(page, "FLAIR")).to_contain_text(layers["FLAIR"]["producer_fingerprint"]["sha256"])
            reconnect(page, layers["FLAIR"], historical / FLAIR, positive)
            available(page, "FLAIR", "present")
            selected(page, digest)
            select(page, "#results-image", "FLAIR")
            select(page, "#results-overlay", FLAIR_MAP)
            expect(page.locator("#readout")).to_contain_text(FLAIR_MAP + "  |  Voxel value: ")
            click_world(page, WORLD)
            sample(page, "FLAIR", 142.5)
            sample(page, FLAIR_MAP, 127.94444444444444)
            print("Moved inclusion with no root: T1 80.25, fixed_k2 label 2; reconnected FLAIR 142.5, "
                  "cropped Mean 127.944444; QC and provenance readable.", flush=True)

        nothing = "producer fingerprint unavailable"
        conflict = "producer fingerprint conflict"
        scenarios = (
            ("missing", None, "external root unbound"),
            ("missing", flair_only, "missing"),
            ("mismatch", edited, "source integrity mismatch"),
            ("chain", historical, "present"),
            ("chain", flair_only, "missing"),
            ("conflict", historical, conflict),
            ("conflict", edited, conflict),
            ("unavailable", historical, nothing),
            ("unavailable", edited, nothing),
            ("broken", historical, nothing),
            ("broken", edited, nothing),
            ("broken-link", historical, nothing),
            ("damaged", historical, "present"),
        )
        for name, root, state in scenarios:
            with moving(browser, exe, bundles, name, work, root) as url, page_at(browser, url) as page:
                observe_renderer(page)
                available(page, "T1", state)
                rid, layers, digest = public_index(page)
                t1_layer = layers["T1"]
                url_layer = f"/api/results/{rid}/layer/{t1_layer['id']}"
                response = api(page, url_layer)
                assert response.ok if state == "present" else response.status == 404
                if state != "present":
                    assert response.json()["message"] == state
                if name == "conflict":
                    assert {claim["sha256"] for claim in t1_layer["producer_claims"]} == {historical_sha, edited_sha}
                    assert "producer_fingerprint" not in t1_layer
                elif name in {"unavailable", "broken", "broken-link"}:
                    assert t1_layer["producer_claims"] == [] and "producer_fingerprint" not in t1_layer
                    assert bool(t1_layer.get("producer_issues")) == (name != "unavailable")
                else:
                    assert t1_layer["producer_fingerprint"]["sha256"] == historical_sha
                if name in {"missing", "mismatch"}:
                    observed = "source missing at export" if name == "missing" else "source integrity mismatch at export"
                    assert t1_layer["export_observation"] == observed
                if root:
                    available(page, "FLAIR", "present")
                    select(page, "#results-image", "FLAIR")
                    available(page, FLAIR_MAP, "present")
                click_row(page, digest)
                if root:
                    sample(page, "FLAIR", 142.5)
                if name in {"missing", "mismatch", "chain"}:
                    reconnect(page, t1_layer, changed_t1, "source integrity mismatch")
                    selected(page, digest)
                    reconnect(page, t1_layer, t1, positive)
                    available(page, "T1", "present")
                    selected(page, digest)
                    assert api(page, url_layer).ok
                    reconnect(page, t1_layer, changed_t1, "source integrity mismatch")
                    available(page, "T1", "present")
                    selected(page, digest)
                    select(page, "#results-image", "T1")
                    click_row(page, digest)
                    sample(page, "T1", 80.25)
                elif name in {"conflict", "unavailable", "broken", "broken-link"}:
                    for candidate in (t1, changed_t1):
                        reconnect(page, t1_layer, candidate, state)
                        available(page, "T1", state)
                        selected(page, digest)
                        assert api(page, url_layer).status == 404
                else:
                    affected = layers["fixed_k2 (cropped)"]["id"]
                    available(page, "fixed_k2 (cropped)", "producer integrity mismatch")
                    damaged = api(page, f"/api/results/{rid}/layer/{affected}")
                    assert damaged.status == 404 and damaged.json()["message"] == "producer integrity mismatch"
                    selected(page, digest)
                print(f"Windows {name} ({root.name if root else 'no root'}): {state}; "
                      f"label 2 → zone 1/T1 remained Blocked, reason {REASON!r}, empty Mean.", flush=True)

        with moving(browser, exe, bundles, "bad-table", work, historical) as url, page_at(browser, url) as page:
            observe_renderer(page)
            available(page, "Habitat features", "recorded table invalid")
            available(page, "Whole ROI", "present")
            available(page, FLAIR_MAP, "present")
            select(page, "#results-overlay", LABEL)
            expect(page.locator("#zone-selection")).to_be_visible()
            click_world(page, WORLD)
            sample(page, LABEL, 2)
            expect(page.locator("#zone-message")).to_contain_text("No recorded row selector")
            expect(page.locator("#zone-result")).to_be_empty()
            print("Invalid cohort table disabled its selectors. The whole-ROI snapshot and derived artifacts stayed usable.",
                  flush=True)

        with moving(browser, exe, bundles, "included", work, historical) as url, page_at(browser, url) as page:
            observe_renderer(page)
            _, _, digest = public_index(page)
            click_row(page, digest)
            path = bundles / "included" / "native/tables/habitat_features/b32/habitat_features.csv"
            content = path.read_bytes()
            path.write_bytes(content.replace(REASON.encode(), b"Replacement reason for this zone."))
            try:
                click_world(page, WORLD)
                expect(page.locator("#zone-message")).to_contain_text("export snapshot integrity mismatch")
                expect(page.locator("#zone-result")).to_be_empty()
                available(page, FLAIR_MAP, "present")
            finally:
                path.write_bytes(content)
            print("Damaged exported table cleared the old visible row and yielded a snapshot integrity diagnostic.", flush=True)
        browser.close()
    assert inventory(fixture) == before, "Viewing changed the Linux fixture."
    assert inventory(bundles) == inventory(fixture / "bundles"), "Viewing changed the relocated bundle."


if __name__ == "__main__":
    check(*(Path(arg).resolve() for arg in sys.argv[1:]))
