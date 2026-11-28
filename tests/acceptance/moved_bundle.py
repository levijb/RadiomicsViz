"""Produce and verify the private synthetic fixture exchanged between Linux and Windows."""

import csv
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from acceptance.native import MANIFEST, THREADS, package_members, sha

T1 = Path("sub-synthetic/anat/sub-synthetic_T1w_preprocessed.nii")
FLAIR = Path("sub-synthetic/anat/sub-synthetic_FLAIR_preprocessed.nii.gz")
ROI = Path("sub-synthetic/lesions/lesion_001.nii.gz")
REGION = Path("subjects/sub-synthetic/sessions/ses-01/regions/lesion_001")
REASON = "Synthetic historical QC held this zone."
WORLD = (-19.25, 15.5, 30.75)
MEAN = "original_firstorder_Mean"
WHOLE_TABLE = Path("tables/whole/b32/whole_region.csv")
FEATURE_TABLE = Path("tables/habitat_features/b32/habitat_features.csv")
FEATURE_UNIT = REGION / "habitat_features/fixed_k2/b32/T1"
HABITAT_COMPLETION = REGION / "habitats/reference/b32/completion.json"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def inventory(root):
    return {path.relative_to(root).as_posix(): sha(path) for path in sorted(root.rglob("*")) if path.is_file()}


def revision(root):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-c", f"safe.directory={root}", "-C", root, "rev-parse", "HEAD"],
        text=True,
    ).strip()


def fixture_source(root):
    # Normalize working checkout line endings for the cross-platform manifest.
    return {name: hashlib.sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in ("compute/src/radiomics_compute/export.py", "compute/src/radiomics_compute/whole/plan.py",
                         "tests/acceptance/moved_bundle.py", "contract/results-v1.schema.json")}


def verify_fixture(root, fixture, digest):
    path = fixture / "fixture.json"
    assert sha(path) == digest, "Linux fixture manifest SHA-256 differs."
    record = read_json(path)
    assert record["git_head"] == revision(root), "Fixture and viewer checkout revisions differ."
    assert record["fixture_source"] == fixture_source(root), "Fixture producer and checkout source differ."
    actual = inventory(fixture)
    actual.pop("fixture.json")
    assert actual == record["files"], "The transferred fixture contents differ."
    assert record["original_roots_removed"] is True
    print(f"Verified Linux fixture SHA-256 {digest} from {record['git_head']}", flush=True)


def update_csv(path, change):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        fields, rows = reader.fieldnames, list(reader)
    change(rows)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def edited_t1(path):
    data = bytearray(path.read_bytes())
    assert struct.unpack_from("<4h", data, 40) == (3, 23, 25, 27)
    assert struct.unpack_from("<h", data, 70) == (16,)  # float32
    start = int(struct.unpack_from("<f", data, 108)[0])
    x, y, z = 9, 12, 13
    offset = start + 4 * (x + 23 * (y + 25 * z))
    value, = struct.unpack_from("<f", data, offset)
    struct.pack_into("<f", data, offset, value + 1)
    return data


def assets(folder):
    return {item["id"]: item for item in read_json(folder / "results.json")["regions"][0]["artifacts"]}


def project_file(path, config, inputs, results):
    for field, directory in (("data_root", inputs), ("output_root", results)):
        config, count = re.subn(rf"^{field}:.*$", lambda _: f"{field}: {json.dumps(str(directory))}", config, flags=re.M)
        assert count == 1
    path.write_text(config, encoding="utf-8")
    return path


def whole_measurement(path, modality):
    with path.open(encoding="utf-8", newline="") as stream:
        row, = [row for row in csv.DictReader(stream) if row["modality"] == modality]
    assert row["error"] == ""
    return float(row[MEAN])


def export_failure(argv, work, env, diagnostic):
    print("+", " ".join(map(str, argv)), flush=True)
    result = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True)
    assert result.returncode != 0 and diagnostic in result.stderr, result.stderr


def independent_stage(stage, work, cases, config, inputs_source, edited, python, cli, env):
    """Exercise source evidence before any habitat completion exists."""
    inputs = work / "original inputs"
    results = work / "original outputs"
    shutil.copytree(inputs_source, inputs)
    project = project_file(work / "project.yaml", config, inputs, results)
    manifest = results / MANIFEST
    t1 = inputs / T1
    historical_sha, edited_sha = sha(t1), sha(edited)
    unit = results / REGION / f"radiomics/{stage}/b32/T1"
    completion = unit / "completion.json"
    result = results / WHOLE_TABLE if stage == "whole" else unit / f"{MEAN}.nrrd"
    stage_args = (stage, "--manifest", manifest, "--variant", "b32", "--jobs", "1")

    def export(case, include=False):
        path = cases / f"{stage}-{case}"
        before = inventory(results), inventory(inputs)
        arguments = ("--include-source", "T1") if include else ()
        cli("export", "--manifest", manifest, "--output", path, *arguments)
        assert before == (inventory(results), inventory(inputs))
        return path

    def measure(bundle):
        if stage == "whole":
            return whole_measurement(bundle / "native" / WHOLE_TABLE, "T1")
        layer = assets(bundle)["T1." + MEAN]
        assert sha(bundle / layer["path"]) == layer["producer_fingerprint"]["sha256"]
        probe = ("import sys, SimpleITK as sitk; img = sitk.ReadImage(sys.argv[1]); "
                 "print(img.GetPixel(img.TransformPhysicalPointToIndex((19.25, -15.5, 30.75))))")
        return float(subprocess.check_output([python, "-I", "-c", probe, bundle / layer["path"]], cwd=work, env=env))

    cli("manifest", "--project", project, "--write")
    cli(*stage_args)
    original_manifest = sha(manifest)
    original_completion, original_output = sha(completion), sha(result)
    assert read_json(completion)["input_image"]["sha256"] == historical_sha
    assert not (results / REGION / "habitats").exists()
    old_unit = work / "original T1 unit"
    if stage == "whole":
        shutil.copytree(unit, old_unit)

    # A real rewrite changes the CSV digest while leaving the image bytes intact.
    stats = t1.stat()
    os.utime(t1, ns=(stats.st_atime_ns, stats.st_mtime_ns + 2_000_000_000))
    cli("manifest", "--project", project, "--write")
    assert sha(manifest) != original_manifest and sha(t1) == historical_sha
    assert (sha(completion), sha(result)) == (original_completion, original_output)
    rebuilt = export("rebuild", include=True)
    direct = completion.relative_to(results).as_posix()
    layer = assets(rebuilt)["T1"]
    assert {(item["record"], item["sha256"]) for item in layer["producer_claims"]} == {
        ("manifest", historical_sha), (direct, historical_sha)}
    assert sha(rebuilt / layer["path"]) == historical_sha
    old_value = measure(rebuilt)

    stats = t1.stat()
    shutil.copyfile(edited, t1)
    os.utime(t1, ns=(stats.st_atime_ns, stats.st_mtime_ns))
    assert t1.stat().st_mtime_ns == stats.st_mtime_ns and t1.stat().st_size == stats.st_size
    cli("manifest", "--project", project, "--write")
    assert (sha(completion), sha(result)) == (original_completion, original_output)
    destination = cases / f"refused-{stage}-stale"
    before = inventory(rebuilt), inventory(results), inventory(inputs)
    for path, diagnostic in ((destination, "T1: producer fingerprint conflict"),
                             (rebuilt, "Bundle destination already exists")):
        argv = [python, "-m", "radiomics_compute", "export", "--manifest", manifest, "--output", path,
                "--include-source", "T1"]
        export_failure(argv, work, env, diagnostic)
        assert not destination.exists() and not list(cases.glob(f".{path.name}-*"))
        assert (inventory(rebuilt), inventory(results), inventory(inputs)) == before
    stale = export("stale")
    layer = assets(stale)["T1"]
    assert layer["fingerprint_state"] == "conflict" and "producer_fingerprint" not in layer
    assert {(item["record"], item["sha256"]) for item in layer["producer_claims"]} == {
        ("manifest", edited_sha), (direct, historical_sha)}
    assert assets(stale)["FLAIR"]["producer_fingerprint"]["sha256"] == sha(inputs / FLAIR)
    assert measure(stale) == old_value

    cli(*stage_args, "--force")
    regenerated = export("regenerated", include=True)
    layer = assets(regenerated)["T1"]
    assert {(item["record"], item["sha256"]) for item in layer["producer_claims"]} == {
        ("manifest", edited_sha), (direct, edited_sha)}
    assert sha(regenerated / layer["path"]) == edited_sha
    assert read_json(completion)["input_image"]["sha256"] == edited_sha
    new_value = measure(regenerated)
    count = 1139 if stage == "whole" else 27
    assert math.isclose(new_value - old_value, 1 / count, rel_tol=0, abs_tol=1e-10), (old_value, new_value)
    print(f"Linux {stage}: unchanged-byte rebuild verified, stale inclusion refused without changes, "
          f"regenerated Mean {old_value:.15g} -> {new_value:.15g} with the edited T1.", flush=True)

    if stage == "whole":
        # A valid old completion and its per-unit CSV do not authenticate a different cohort row.
        new_unit = work / "regenerated T1 unit"
        unit.rename(new_unit)
        old_unit.rename(unit)
        try:
            unrelated = export("unrelated", include=True)
            assert assets(unrelated)["T1"]["producer_claims"] == [
                {"record": "manifest", "sha256": edited_sha, "size_bytes": t1.stat().st_size}]
            assert measure(unrelated) == new_value
        finally:
            unit.rename(old_unit)
            new_unit.rename(unit)
        print("Linux whole: unrelated completion with a valid per-unit CSV was excluded from source evidence.",
              flush=True)

    return {"origin": direct, "old_mean": old_value, "new_mean": new_value}, (inputs, results)


def record_row(rows):
    row, = [row for row in rows if (row["method"], row["zone_id"], row["modality"]) == ("fixed_k2", "1", "T1")]
    row.update(zone_status="blocked", error=REASON)
    for field in row:
        if field.startswith("original_"):
            row[field] = ""


def zone_row(path, modality="T1"):
    with path.open(encoding="utf-8", newline="") as stream:
        row, = [row for row in csv.DictReader(stream)
                if (row["method"], row["zone_id"], row["modality"]) == ("fixed_k2", "1", modality)]
    return row


def refresh_digest(record, path):
    record.update(sha256=sha(path), size_bytes=path.stat().st_size)


def habitat_feature_regression(work, cases, config, sources, edited, python, cli, env):
    inputs, results = work / "original inputs", work / "original outputs"
    shutil.copytree(sources, inputs)
    project = project_file(work / "project.yaml", config, inputs, results)
    manifest = results / MANIFEST
    t1 = inputs / T1
    habitat = results / HABITAT_COMPLETION
    completion = results / FEATURE_UNIT / "completion.json"
    unit_table = results / FEATURE_UNIT / "features.csv"
    table = results / FEATURE_TABLE
    options = ("--manifest", manifest, "--variant", "b32", "--jobs", "1")
    stages = ("whole", "voxelwise", "habitats", "habitat-features")
    original_sha, edited_sha = sha(t1), sha(edited)

    def export(name, *arguments):
        destination = cases / name
        before = inventory(inputs), inventory(results)
        cli("export", "--manifest", manifest, "--output", destination, *arguments)
        assert (inventory(inputs), inventory(results)) == before
        return destination, read_json(destination / "results.json")["regions"][0]

    cli("manifest", "--project", project, "--write")
    for stage in stages:
        cli(stage, *options)
    old_path, _ = export("habitat-before", "--include-source", "T1")
    history = {path: sha(path) for path in (table, unit_table, completion, habitat)}
    old_row = zone_row(table)
    assert old_row[MEAN] == zone_row(unit_table)[MEAN] and old_row["zone_status"] == "complete"
    old_record = read_json(completion)
    assert old_record["habitat_completion"]["sha256"] == history[habitat]
    assert old_record["outputs"]["features"]["sha256"] == history[unit_table]
    assert old_record["input_image"]["sha256"] == original_sha

    info = t1.stat()
    shutil.copyfile(edited, t1)
    os.utime(t1, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert t1.stat().st_size == info.st_size and t1.stat().st_mtime_ns == info.st_mtime_ns
    cli("manifest", "--project", project, "--write")
    for stage in stages[:-1]:
        cli(stage, *options, "--force")
    assert sha(habitat) != history.pop(habitat)
    assert {path: sha(path) for path in history} == history

    refused = cases / "refused-habitat-stale"
    before = inventory(old_path), inventory(inputs), inventory(results)
    for destination, reason in ((refused, "T1: producer fingerprint conflict"),
                                (old_path, "Bundle destination already exists")):
        args = [python, "-m", "radiomics_compute", "export", "--manifest", manifest, "--output", destination,
                "--include-source", "T1"]
        export_failure(args, work, env, reason)
        assert not refused.exists() and not list(cases.glob(f".{destination.name}-*"))
        assert before == (inventory(old_path), inventory(inputs), inventory(results))
    stale, region = export("habitat-stale")
    assert sha(stale / "native" / FEATURE_TABLE) == history[table]
    assert zone_row(stale / "native" / FEATURE_TABLE) == old_row
    t1_layer = assets(stale)["T1"]
    claims = {(claim["record"], claim["sha256"]) for claim in t1_layer["producer_claims"]}
    origin = (FEATURE_UNIT / "completion.json").as_posix()
    assert t1_layer["fingerprint_state"] == "conflict" and "producer_fingerprint" not in t1_layer
    assert (origin, original_sha) in claims and ("manifest", edited_sha) in claims
    assert len({digest for _, digest in claims}) == 2
    assert "path" in assets(stale)["fixed_k2"] and "path" in assets(stale)["FLAIR." + MEAN]
    assert not region["table_rows"], "Prior habitat-feature rows must have no active selector."
    issue, = [item for item in assets(stale)["fixed_k2"]["row_diagnostics"]
              if item["modality"] == "T1" and item["zone_id"] == "1"]
    assert issue["reason"] == "different_habitat" and issue["recorded_status"] == old_row["zone_status"]
    print(f"Linux stale habitat features: inclusion refused atomically, historical Mean {old_row[MEAN]} "
          "preserved without a selector.", flush=True)

    cli(stages[-1], *options, "--force")
    regenerated, region = export("habitat-regenerated", "--include-source", "T1")
    layer = assets(regenerated)["T1"]
    assert sha(regenerated / layer["path"]) == edited_sha
    assert {claim["sha256"] for claim in layer["producer_claims"]} == {edited_sha}
    row = zone_row(table)
    assert row["zone_status"] == "complete" and row == zone_row(regenerated / "native" / FEATURE_TABLE)
    assert float(row[MEAN]) != float(old_row[MEAN]) and row[MEAN] == zone_row(unit_table)[MEAN]
    assert read_json(completion)["habitat_completion"]["sha256"] == sha(habitat)
    key = ["sub-synthetic", "ses-01", "lesion_001", "fixed_k2", "b32", "1", "T1"]
    assert {"source": "fixed_k2", "table": "habitat-features", "key": key} in region["table_rows"]
    assert "row_diagnostics" not in assets(regenerated)["fixed_k2"]
    print(f"Linux regenerated habitat features: verified edited T1 and new Mean {row[MEAN]}.", flush=True)

    unit_table.write_bytes(unit_table.read_bytes() + b"\n")
    unverified, region = export("habitat-unverified", "--include-source", "T1")
    assert {"source": "fixed_k2", "table": "habitat-features", "key": key} not in region["table_rows"]
    assert {"source": "fixed_k2", "table": "habitat-features", "key": [*key[:-1], "FLAIR"]} in region["table_rows"]
    assert {issue["reason"] for issue in assets(unverified)["fixed_k2"]["row_diagnostics"]} == {
        "unverified_feature_row"}
    return {"old_mean": old_row[MEAN], "new_mean": row[MEAN], "origin": origin}, (inputs, results)


def export_fixture(root, native, fixture, run):
    assert not fixture.exists(), "Select a new disposable fixture destination."
    source_state = fixture_source(root)
    verification = read_json(native / "candidate-wheel.json")
    assert verification["git_head"] == revision(root) and sha(Path(verification["path"])) == verification["sha256"]
    parity = read_json(native / "parity.json")
    assert parity["scalar_names"] == 1834 and parity["maps_per_modality"] == 92
    assert set(parity["detected_faults"]) == {"renamed column", "out-of-tolerance value", "swapped labels", "shifted origin"}
    paths = read_json(native / "input-hashes.json")
    reference_inputs = Path(read_json(native / "candidate/results/manifest/run_metadata.json")["data_root"])
    assert inventory(reference_inputs) == paths
    fixture.mkdir(parents=True)
    cases = fixture / "bundles"
    cases.mkdir()
    evidence = fixture / "evidence"
    evidence.mkdir()
    observations = {}
    with tempfile.TemporaryDirectory(prefix="radiomics-moved-linux-") as directory:
        work = Path(directory).resolve()
        inputs, results = work / "original inputs", work / "original outputs"
        originals = [str(inputs), str(results)]
        sources = fixture / "sources"
        for name in ("historical", "edited", "flair-only"):
            (sources / name / FLAIR.parent).mkdir(parents=True)
            shutil.copy2(reference_inputs / FLAIR, sources / name / FLAIR)
        (inputs / T1.parent).mkdir(parents=True)
        (inputs / ROI.parent).mkdir(parents=True)
        for relative in (FLAIR, ROI):
            shutil.copy2(reference_inputs / relative, inputs / relative)
        t1 = inputs / T1
        with gzip.open(reference_inputs / (str(T1) + ".gz"), "rb") as source, t1.open("wb") as target:
            shutil.copyfileobj(source, target)
        original_t1 = sources / "historical" / T1
        edited = sources / "edited" / T1
        shutil.copy2(t1, original_t1)
        stat = original_t1.stat()
        edited.write_bytes(edited_t1(t1))
        os.utime(edited, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert (edited.stat().st_size, edited.stat().st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)
        historical_sha, edited_sha = sha(original_t1), sha(edited)
        assert historical_sha != edited_sha
        with original_t1.open("rb") as historical, edited.open("rb") as changed:
            assert historical.read(352) == changed.read(352)

        env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE")}
        env.update(dict.fromkeys(THREADS, "1"), PYTHONHASHSEED="0", PYTHONNOUSERSITE="1", PYTHONUTF8="1",
                   PYTHONDONTWRITEBYTECODE="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
        pinned = native / "candidate/env/bin/python"
        dist = work / "wheel"
        run([pinned, "-m", "hatchling", "build", "-t", "wheel", "-d", dist], cwd=root / "compute", env=env)
        wheel, = dist.glob("*.whl")
        package_members(wheel, "radiomics_compute")
        wheel_sha = sha(wheel)
        run([pinned, "-m", "venv", "--system-site-packages", work / "compute"], cwd=work, env=env)
        python = work / "compute/bin/python"
        run([python, "-m", "pip", "install", "--ignore-installed", "--no-deps", wheel], cwd=work, env=env)
        run([python, "-m", "pip", "check"], cwd=work, env=env)
        run([python, "-I", "-c", "import radiomics_compute as r, sys; from pathlib import Path; "
             "assert Path(r.__file__).is_relative_to(sys.prefix)"], cwd=work, env=env)

        def cli(*args):
            run([python, "-m", "radiomics_compute", *args], cwd=work, env=env)

        project = work / "project.yaml"
        config = (native / "candidate/project.yaml").read_text(encoding="utf-8")
        config = config.replace("T1w_preprocessed.nii.gz", "T1w_preprocessed.nii")
        independent = {}
        for stage in ("whole", "voxelwise"):
            independent[stage], roots = independent_stage(stage, work / stage, cases, config, inputs,
                                                          edited, python, cli, env)
            originals.extend(map(str, roots))
        feature_regression, roots = habitat_feature_regression(work / "feature-history", cases, config, inputs,
                                                               edited, python, cli, env)
        originals.extend(map(str, roots))
        project_file(project, config, inputs, results)
        cli("manifest", "--project", project, "--write")
        manifest = results / MANIFEST
        for stage in ("whole", "voxelwise", "habitats", "habitat-features"):
            cli(stage, "--manifest", manifest, "--variant", "b32", "--jobs", "1")
        cli("habitat-features", "--manifest", manifest, "--variant", "b32", "--summarize")
        table = results / FEATURE_TABLE
        update_csv(table, record_row)
        unit_table = results / FEATURE_UNIT / "features.csv"
        update_csv(unit_table, record_row)
        unit_path = unit_table.with_name("completion.json")
        unit_record = read_json(unit_path)
        refresh_digest(unit_record["outputs"]["features"], unit_table)
        fixed_zone, = [zone for zone in unit_record["zones"] if zone["zone_id"] == 1]
        fixed_zone.update(status="blocked", error=REASON)
        write_json(unit_path, unit_record)
        metadata = manifest.with_name("run_metadata.json")
        voxel = results / REGION / "radiomics/voxelwise/b32/T1/completion.json"
        habitat = results / HABITAT_COMPLETION
        for path in (manifest, metadata, voxel, habitat):
            target = evidence / path.relative_to(results)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)

        def export(name, *include):
            target = cases / name
            args = [arg for name in include for arg in ("--include-source", name)]
            before = inventory(results), inventory(inputs)
            cli("export", "--manifest", manifest, "--output", target, *args)
            assert (inventory(results), inventory(inputs)) == before
            return assets(target)

        def failed_inclusion(case, message):
            existing = cases / "included"
            before = inventory(existing), inventory(results), inventory(inputs)
            destination = cases / ("refused-" + case)
            for path, expected in ((destination, message), (existing, "Bundle destination already exists")):
                argv = [python, "-m", "radiomics_compute", "export", "--manifest", manifest,
                        "--output", path, "--include-source", "T1"]
                export_failure(argv, work, env, expected)
                assert not destination.exists() and not list(cases.glob(f".{path.name}-*"))
                assert (inventory(existing), inventory(results), inventory(inputs)) == before
            observations[case] = message
            print(f"Linux {case}: {message}; existing destination and producer tree unchanged.", flush=True)

        included = export("included", "T1")
        assert sha(cases / "included" / included["T1"]["path"]) == historical_sha
        assert included["FLAIR"]["external"]["path"] == FLAIR.as_posix()

        t1.unlink()
        missing = export("missing")
        assert missing["T1"]["export_observation"] == "source missing at export"
        assert missing["T1"]["producer_fingerprint"]["sha256"] == historical_sha
        failed_inclusion("missing", "T1: source missing")
        shutil.copy2(edited, t1)
        assert t1.stat().st_mtime_ns == stat.st_mtime_ns and t1.stat().st_size == stat.st_size
        mismatch = export("mismatch")
        assert mismatch["T1"]["export_observation"] == "source integrity mismatch at export"
        assert mismatch["T1"]["producer_fingerprint"]["sha256"] == historical_sha
        failed_inclusion("mismatch", "T1: source integrity mismatch")

        cli("manifest", "--project", project, "--write")
        conflict = export("conflict")["T1"]
        assert conflict["fingerprint_state"] == "conflict" and "producer_fingerprint" not in conflict
        assert {(claim["sha256"], claim["record"] == "manifest") for claim in conflict["producer_claims"]} == {
            (edited_sha, True), (historical_sha, False)}
        assert any(" -> " in claim["record"] for claim in conflict["producer_claims"])
        assert any("/whole/" in claim["record"] for claim in conflict["producer_claims"])
        failed_inclusion("conflict", "T1: producer fingerprint conflict")

        shutil.copy2(original_t1, t1)
        def omit_t1(rows):
            row, = [row for row in rows if row["modality"] == "T1"]
            for field in ("image_sha256", "image_size_bytes", "image_mtime_utc"):
                row[field] = ""

        update_csv(manifest, omit_t1)
        run_meta = read_json(metadata)
        run_meta["manifest_sha256"] = sha(manifest)
        write_json(metadata, run_meta)
        # Leave the whole completion in place but withhold its cohort table
        # so the authenticated habitat link is the sole source of T1 evidence.
        whole_table = results / WHOLE_TABLE
        held_whole_table = work / "held-whole.csv"
        whole_table.rename(held_whole_table)
        # Keep the measured rows while isolating source evidence to the paired chain.
        feature_records = {path: path.read_bytes() for path in
                           (results / REGION / "habitat_features").glob("*/b32/*/completion.json")}
        for path in feature_records:
            if path.parent.name == "T1":
                features = read_json(path)
                del features["input_image"]["sha256"]
                write_json(path, features)

        def updated_habitat(record):
            write_json(habitat, record)
            # These fixtures deliberately alter completion metadata only, keeping the
            # mask and measurements from the same synthetic result.
            for path in feature_records:
                features = read_json(path)
                refresh_digest(features["habitat_completion"], habitat)
                write_json(path, features)

        chain = export("chain")["T1"]
        claim, = chain["producer_claims"]
        assert " -> " in claim["record"] and claim["sha256"] == historical_sha
        record = read_json(voxel)
        record["input_image"]["sha256"] = edited_sha
        write_json(voxel, record)
        broken = export("broken")["T1"]
        assert broken["fingerprint_state"] == "unavailable" and not broken["producer_claims"]
        issue, = broken["producer_issues"]
        assert issue["reason"] == "upstream voxelwise completion integrity mismatch"
        failed_inclusion("broken", "T1: producer fingerprint unavailable")

        # An omitted paired reference cannot be treated as a standalone voxelwise result.
        shutil.copy2(evidence / voxel.relative_to(results), voxel)
        paired = read_json(habitat)
        missing_link = paired["input_voxelwise_completions"].pop("T1")
        updated_habitat(paired)
        no_link = export("broken-link")["T1"]
        assert no_link["fingerprint_state"] == "unavailable" and no_link["producer_issues"] == broken["producer_issues"]

        del record["input_image"]
        write_json(voxel, record)
        paired["input_voxelwise_completions"]["T1"] = {
            **missing_link, "sha256": sha(voxel), "size_bytes": voxel.stat().st_size}
        updated_habitat(paired)
        unavailable = export("unavailable")["T1"]
        assert unavailable["fingerprint_state"] == "unavailable" and not unavailable["producer_claims"]
        assert "producer_issues" not in unavailable
        failed_inclusion("unavailable", "T1: producer fingerprint unavailable")
        held_whole_table.rename(whole_table)
        for path, original in feature_records.items():
            path.write_bytes(original)

        for path in (manifest, metadata, voxel, habitat):
            shutil.copy2(evidence / path.relative_to(results), path)
        mask = results / REGION / "habitats/fixed_k2/b32/mask.nii.gz"
        mask.write_bytes(mask.read_bytes() + b"changed")
        damaged = export("damaged")
        assert damaged["fixed_k2"]["export_observation"] == "producer integrity mismatch"
        assert "path" not in damaged["fixed_k2"]
        assert "path" in damaged["fixed_k2.source-grid"] and "path" in damaged["FLAIR.original_firstorder_Mean"]
        update_csv(table, lambda rows: rows.append(rows[0].copy()))
        export("bad-table")
        bad_table = read_json(cases / "bad-table" / "results.json")
        artifact, = [item for item in bad_table["artifacts"] if item["id"] == "habitat-features"]
        assert artifact["export_observation"] == "recorded table invalid" and "path" not in artifact
        assert bad_table["regions"][0]["table_rows"] == []
    assert not any(Path(path).exists() for path in originals)
    assert fixture_source(root) == source_state, "Fixture source changed during the Linux acceptance run."
    record = {"git_head": revision(root), "fixture_source": source_state, "compute_wheel_sha256": wheel_sha,
              "native_wheel_sha256": verification["sha256"], "original_roots": originals, "original_roots_removed": True,
              "linux_inclusion_refusals": observations, "historical_sha256": historical_sha, "edited_sha256": edited_sha,
              "independent_results": independent,
              "habitat_feature_regression": feature_regression,
              "same_grid": {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns},
              "files": inventory(fixture)}
    write_json(fixture / "fixture.json", record)
    print(f"Linux moved-bundle exported fixture {fixture}; fixture SHA-256 {sha(fixture / 'fixture.json')}", flush=True)
