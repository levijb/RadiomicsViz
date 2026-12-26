"""Viewer catalog: layout contract (T1) and status model (T3). No Flask needed."""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path

import pytest

from acceptance import fixtures as support
from radiomicviz.viewer import catalog as layout
from radiomicviz.viewer.catalog import Catalog


def _region(catalog: Catalog, subject: str, region: str):
    return next(r for r in catalog.snapshot.regions.values() if (r.subject, r.region) == (subject, region))


def test_status_model_partial_trees(tmp_path):
    manifest = support.write_handmade_manifest(tmp_path, support.KEYS)
    empty = Catalog(manifest)
    assert {r.stage_status("whole")[0] for r in empty.snapshot.regions.values()} == {layout.UNRECORDED}
    support.write_stages(manifest, ("whole",))
    whole_only = Catalog(manifest)
    region = _region(whole_only, "sub-001", "lesion_001")
    assert region.stage_status("whole") == (layout.COMPLETE, "")
    assert region.stage_status("voxelwise")[0] == layout.UNRECORDED
    support.write_stages(manifest, ("voxelwise", "habitats"))
    voxel_dir = layout.voxelwise_unit_dir(manifest.parent.parent, region.key, "T1", "b32")
    shutil.rmtree(voxel_dir)
    habitat_completion = layout.habitat_completion_path(manifest.parent.parent, _region(whole_only, "sub-002", "lesion_001").key, "b32")
    habitat_completion.unlink()
    partial = Catalog(manifest)
    assert _region(partial, "sub-001", "lesion_001").stage_status("voxelwise")[0] == layout.UNRECORDED
    blocked = _region(partial, "sub-002", "lesion_001").stage_status("habitats")
    assert blocked == (layout.UNRECORDED, "")
    assert _region(partial, "sub-002", "lesion_001").units["habitats"][0].observation == "outputs exist without a completion record"
    assert _region(partial, "sub-001", "lesion_002").stage_status("habitats")[0] == layout.COMPLETE


def test_skipped_failed_blocked_and_in_progress_units(tmp_path):
    manifest = support.write_handmade_manifest(tmp_path, support.KEYS)
    support.write_stages(manifest, ("whole",))
    for key in support.KEYS:
        for mod in ("FLAIR", "T1"):
            path = support.region_path(manifest, key) / "radiomics/whole/b32" / mod / "completion.json"
            if key[0] == "sub-002":
                support.write_json(path, {"status": "failed", "reason": "deliberate extraction failure"})
            elif key[-1] == "lesion_002":
                support.write_json(path, {"status": "skipped", "reason": "small ROI"})
    output_root = manifest.parent.parent
    catalog = Catalog(manifest)
    skipped = _region(catalog, "sub-001", "lesion_002").stage_status("whole")
    assert skipped[0] == layout.SKIPPED and skipped[1]
    failed = _region(catalog, "sub-002", "lesion_001").stage_status("whole")
    assert failed[0] == layout.FAILED and "deliberate extraction failure" in failed[1]
    key = ("sub-001", "ses-01", "lesion_001")
    layout.voxelwise_unit_dir(output_root, key, "T1", "b32").mkdir(parents=True)
    staging = output_root / ".tmp" / "voxelwise" / (
        "u-" + hashlib.sha256("sub-001__ses-01__lesion_001__FLAIR".encode()).hexdigest()[:12] + "-0123abcd"
    )
    staging.mkdir(parents=True)
    catalog.rescan()
    units = {unit.modality: unit for unit in _region(catalog, "sub-001", "lesion_001").units["voxelwise"]}
    assert units["T1"].status == layout.UNRECORDED
    assert units["T1"].observation == "outputs exist without a completion record"
    assert units["FLAIR"].status == layout.UNRECORDED
    assert units["FLAIR"].observation == "staging folder present"
    assert catalog.snapshot.staging_active["voxelwise"] is True


def test_non_reference_organs_and_arbitrary_modalities(tmp_path):
    manifest = support.write_handmade_manifest(tmp_path, support.KEYS, modalities=("T2", "PD"))
    support.write_stages(manifest, ("whole",), reference="non-reference")
    catalog = Catalog(manifest)
    region = _region(catalog, "sub-001", "lesion_001")
    assert region.modalities == ("PD", "T2")
    assert region.reference_statuses() == {"non-reference"}
    assert region.stage_status("habitats")[0] == layout.UNRECORDED
    assert "not applicable" in region.units["habitats"][0].observation
    assert region.stage_status("whole")[0] == layout.COMPLETE


def test_identifiers_are_opaque_and_unsafe_ones_are_never_used_as_paths(tmp_path):
    keys = [
        ("sub__a", "ses 01", "région_ü"),
        ("sub-<b>x", "ses-01", "lesion_001"),
        ("<b>x</b>", "ses-01", "lesion_001"),
        ("sub-001", "ses-01", "liver"),
        ("sub-001", "ses-02", "liver"),
    ]
    manifest = support.write_handmade_manifest(tmp_path, keys)
    catalog = Catalog(manifest)
    regions = catalog.snapshot.regions
    assert len(regions) == 5
    assert all(len(rid) == 12 and all(c in "0123456789abcdef" for c in rid) for rid in regions)
    unsafe = [region for region in regions.values() if region.unsafe]
    assert [region.subject for region in unsafe] == ["<b>x</b>"]
    assert unsafe[0].stage_status("whole")[0] == layout.UNRECORDED
    assert "unsafe identifier" in unsafe[0].units["whole"][0].observation
    sessions = {region.session for region in regions.values() if region.region == "liver"}
    assert sessions == {"ses-01", "ses-02"}
    for region in regions.values():
        if not region.unsafe:
            assert region.stage_status("whole")[0] == layout.UNRECORDED


def test_empty_manifest_and_unreadable_manifest(tmp_path):
    manifest = support.write_handmade_manifest(tmp_path, [("sub-001", "ses-01", "lesion_001")])
    with manifest.open(encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))
    manifest.write_text(",".join(header) + "\n", encoding="utf-8")
    assert Catalog(manifest).snapshot.order == []
    other = tmp_path / "other.csv"
    other.write_text("a,b\n", encoding="utf-8")
    with pytest.raises(layout.CatalogError) as error:
        Catalog(other)
    assert str(tmp_path) not in str(error.value)


def test_records_that_are_incomplete_or_edited_elsewhere_are_read(tmp_path):
    manifest = support.write_handmade_manifest(tmp_path, support.KEYS[:1])
    # Spreadsheet programs add a byte order mark. A stage that was stopped can leave half a row.
    manifest.write_bytes(b"\xef\xbb\xbf" + manifest.read_bytes())
    unit = "__".join((*support.KEYS[0], "T1"))
    errors = layout.stage_report_paths(manifest.parent.parent, "whole", "b32")["errors"]
    errors.parent.mkdir()
    errors.write_text(f"unit_key,error_code,message\n{unit}\n{unit},input_blocked,first,second\n", encoding="utf-8")
    for metadata in ([1], "text", 3, None):
        support.write_json(manifest.with_name("run_metadata.json"), metadata)
        region, = Catalog(manifest).snapshot.regions.values()
        assert region.stage_status("whole") == (layout.BLOCKED, ": ; input_blocked: first")
