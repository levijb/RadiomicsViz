"""Check historic November file layouts without installing a scientific producer."""

from __future__ import annotations

from pathlib import Path

from acceptance import fixtures as support
from radiomicviz.viewer import catalog as layout
from radiomicviz.viewer.catalog import Catalog


def _known_paths(catalog: Catalog) -> set[Path]:
    """Every output file the catalog can reach, derived the way the viewer derives it."""
    snapshot = catalog.snapshot
    root, variant = snapshot.output_root, snapshot.variant
    known = {
        snapshot.manifest_path,
        snapshot.manifest_path.with_name("input_checks.csv"),
        snapshot.manifest_path.with_name("errors.csv"),
        snapshot.manifest_path.with_name("run_metadata.json"),
        root / "qc" / "logs" / "manifest.log",
    }
    for stage in layout.STAGES:
        known.update(layout.stage_report_paths(root, stage, variant).values())
        known.update(layout.stage_table_paths(root, stage, variant).values())
    for rid in snapshot.order:
        region = snapshot.regions[rid]
        session_dir = layout.materialized_session_dir(root, region.subject, region.session, region.region_type)
        known.update(session_dir / ".materialization" / name for name in ("complete.json", "inventory.csv", "provenance.json"))
        known.update({session_dir / region.region / "mask.nii.gz", session_dir / region.region / "metadata.json"})
        for unit in region.units["whole"]:
            known.update({unit.output_dir / "completion.json", unit.output_dir / "whole_features.csv"})
        for unit in region.units["voxelwise"]:
            known.add(unit.output_dir / "completion.json")
            known.update(unit.output_dir / f"{name}.nrrd" for name in (unit.completion or {}).get("map_names", []))
        known.add(layout.habitat_completion_path(root, region.key, variant))
        for method in layout.HABITAT_METHODS:
            for source_grid in (False, True):
                known.add(layout.habitat_mask_path(root, region.key, method, variant, source_grid=source_grid))
        for unit in region.units["habitat_features"]:
            known.update({unit.output_dir / "completion.json", unit.output_dir / "features.csv"})
    return known


def test_layout_drift_every_stage_artifact_is_discovered(tmp_path):
    manifest, output_root = support.build_tree(tmp_path)
    counts = []
    for subject, session, roi in support.KEYS:
        counts.append(dict(subject_id=subject, session_id=session, region_id=roi,
                           check_id="region_voxel_count", measured_value=64))
        base = support.region_path(manifest, (subject, session, roi))
        for modality in ("T1", "FLAIR"):
            support.write_csv(base / "radiomics/whole/b32" / modality / "whole_features.csv",
                              [{"original_firstorder_Mean": 12.5}])
            for method in ("fixed_k2", "adaptive_k1to3", "geometric_1mm"):
                unit = base / "habitat_features" / method / "b32" / modality
                support.write_json(unit / "completion.json", {"status": "complete"})
                support.write_csv(unit / "features.csv", [{"zone_id": "0", "original_firstorder_Mean": 14}])
    support.write_csv(manifest.with_name("input_checks.csv"), counts)
    catalog = Catalog(manifest)
    on_disk = {p for p in output_root.rglob("*") if p.is_file()}
    assert not on_disk - _known_paths(catalog)
    assert {r.key for r in catalog.snapshot.regions.values()} == set(support.KEYS)
    for region in catalog.snapshot.regions.values():
        assert region.voxels == 64
        for stage in layout.STAGES:
            assert region.stage_status(stage)[0] == layout.COMPLETE, (region.key, stage)
        for unit in region.units["voxelwise"]:
            assert unit.completion["map_names"] == ["original_firstorder_Mean"]
            assert (unit.output_dir / "original_firstorder_Mean.nrrd").is_file()


def test_layout_drift_materialized_masks_and_provenance(tmp_path):
    manifest, root = support.build_combined_tree(tmp_path)
    session = root / "materialized_regions/sub-001/ses-01/lesion"
    for roi, count in (("lesion_001", 64), ("lesion_002", 20)):
        support.write_volume(session / roi / "mask.nii.gz", support.block_mask((4, 4, 4), count))
        support.write_json(session / roi / "metadata.json", {"n_voxels": count})
    catalog = Catalog(manifest)
    assert layout.materialized_session_dir(root, "sub-001", "ses-01", "lesion") == session
    assert not {p for p in root.rglob("*") if p.is_file()} - _known_paths(catalog)
    for region in catalog.snapshot.regions.values():
        assert region.stage_status("whole")[0] == layout.COMPLETE


def test_catalog_paths_match_historical_layout(tmp_path):
    key = ("subject", "visit", "roi")
    base = tmp_path / "subjects/subject/sessions/visit/regions/roi"
    assert layout.HABITAT_METHODS == ("fixed_k2", "adaptive_k1to3", "geometric_1mm")
    assert layout.habitat_completion_path(tmp_path, key, "b32") == base / "habitats/reference/b32/completion.json"
    for modality in ("T1", "FLAIR"):
        assert layout.whole_unit_dir(tmp_path, key, modality, "b32") == base / "radiomics/whole/b32" / modality
        assert layout.voxelwise_unit_dir(tmp_path, key, modality, "b32") == base / "radiomics/voxelwise/b32" / modality
        for method, folder in (("fixed_k2", "fixed_k2/b32"), ("adaptive_k1to3", "adaptive_k1to3/b32"),
                               ("geometric_1mm", "geometric_1mm")):
            expected = base / "habitat_features" / method / "b32" / modality
            assert layout.habitat_feature_unit_dir(tmp_path, key, method, modality, "b32") == expected
            for full, filename in ((True, "mask_source_grid.nii.gz"), (False, "mask.nii.gz")):
                mask = layout.habitat_mask_path(tmp_path, key, method, "b32", source_grid=full)
                assert mask == base / "habitats" / folder / filename
