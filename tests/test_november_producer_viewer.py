"""Integration checks against the pinned November producer and its native dependencies."""

from __future__ import annotations

from pathlib import Path

import _viewer_support as support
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
    manifest, output_root, results = support.build_tree(tmp_path)
    assert all(result.valid for result in results.values())
    catalog = Catalog(manifest)
    known = _known_paths(catalog)
    on_disk = {
        path for path in output_root.rglob("*")
        if path.is_file() and ".bak-" not in str(path) and ".tmp" not in path.parts
    }
    assert on_disk - known == set(), "files written by a stage that the viewer cannot reach"
    regions = catalog.snapshot.regions.values()
    for region in regions:
        for stage in layout.STAGES:
            assert region.stage_status(stage)[0] == layout.COMPLETE, (region.key, stage)
        for unit in region.units["voxelwise"]:
            for name in unit.completion["map_names"]:
                assert (unit.output_dir / f"{name}.nrrd").is_file()
    assert len(catalog.snapshot.order) == 3
    assert {region.voxels for region in regions} == {64, 20}


def test_layout_drift_materialized_masks_and_provenance(tmp_path):
    manifest, output_root = support.build_combined_tree(tmp_path)
    catalog = Catalog(manifest)
    on_disk = {
        path for path in output_root.rglob("*")
        if path.is_file() and not path.name.endswith(".lock") and ".bak-" not in str(path)
    }
    assert on_disk - _known_paths(catalog) == set()
    from radiomics_compute.lesions.materialize import materialized_session_root

    regions = catalog.snapshot.regions.values()
    assert sorted(region.region for region in regions) == ["lesion_001", "lesion_001", "lesion_002", "lesion_002"]
    for region in regions:
        expected = materialized_session_root(output_root, region.subject, region.session, region.region_type)
        assert layout.materialized_session_dir(output_root, region.subject, region.session, region.region_type).resolve() == expected
        assert region.stage_status("whole")[0] == layout.COMPLETE


def test_catalog_paths_equal_the_stages_own_helpers(tmp_path):
    manifest, output_root, _ = support.build_tree(tmp_path)
    from radiomics_compute.habitat_features import load_habitat_feature_plan
    from radiomics_compute.habitats import load_habitat_plan
    from radiomics_compute.habitats import pipeline as habitat_pipeline
    from radiomics_compute.habitats.reference import METHODS
    from radiomics_compute.voxelwise import pipeline as voxel_pipeline
    from radiomics_compute.whole import load_whole_plan

    assert layout.HABITAT_METHODS == METHODS
    for unit in load_whole_plan(manifest).units:
        key = (unit.subject_id, unit.session_id, unit.region_id)
        assert layout.whole_unit_dir(output_root, key, unit.modality, "b32") == unit.output_dir(output_root, "b32")
        assert layout.voxelwise_unit_dir(output_root, key, unit.modality, "b32") == voxel_pipeline._output_dir(unit, output_root, "b32")
    for unit in load_habitat_plan(manifest).units:
        key = (unit.subject_id, unit.session_id, unit.region_id)
        cropped = habitat_pipeline._mask_paths(unit, output_root, "b32")
        source = habitat_pipeline._source_grid_mask_paths(unit, output_root, "b32")
        for method in METHODS:
            assert layout.habitat_mask_path(output_root, key, method, "b32", source_grid=False) == cropped[method]
            assert layout.habitat_mask_path(output_root, key, method, "b32", source_grid=True) == source[method]
        assert layout.habitat_completion_path(output_root, key, "b32") == habitat_pipeline._completion_path(unit, output_root, "b32")
    for unit in load_habitat_feature_plan(manifest).units:
        key = (unit.subject_id, unit.session_id, unit.region_id)
        assert layout.habitat_feature_unit_dir(output_root, key, unit.method, unit.modality, "b32") == unit.output_dir(output_root, "b32")
