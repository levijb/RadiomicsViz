# Output formats for RadiomicsViz

The [v1 results schema](../contract/results-v1.schema.json) is the **single
source of truth** for `results.json`. Validate producer output against it
using JSON Schema Draft 2020-12. The viewer wheel includes the same file.
Change that schema first, update the [paired example](../contract/examples/paired-results.json)
and reader tests, and version incompatible changes. The legacy copy in
BrainMRIanalysis records a historic revision only.

This guide describes the files referenced by the index, relationships that
require checking more than one record, and the older manifest layout. The
viewer checks the format signature and reader-specific invariants. Opening
a file is not a substitute for full schema validation by the producer.

## Published results

Open a folder containing `results.json` or the file itself with
`radiomicviz view --results bundle`. Use UTF-8 JSON. Keep the producer,
version and protocol in `run`. Include a protocol SHA-256 when available.
Keep subject, session and ROI as distinct, nonempty strings, unique as a
tuple. Preserve leading zeros. Put shared cohort tables in top-level
`artifacts` and region layers in the corresponding region's `artifacts`.
Use unique artifact IDs in each scope. Source references stay within their
scope and must be acyclic.

### Files and coordinates

| Role | Data carried by the file |
|---|---|
| `image` | Scalar NIfTI (`.nii` or `.nii.gz`) with modality, spatial reference and optional time dimension. T1 and FLAIR have separate identities. |
| `mask` | Binary NIfTI ROI with zero outside and one inside. Keep the per-region materialized mask when a combined segmentation supplied the ROI. |
| `labels` | Integer label image with zero as background. Preserve the mapping between voxel values, named labels and zone identifiers on both grids. |
| `map` | Scalar feature volume, commonly one cropped 3D `.nrrd` per feature and modality. Use the matching source image ID. Preserve finite zero values and distinguish missing or nonfinite data. |
| `table` | UTF-8 CSV with a header, named key columns and recorded measurement or index rows. |
| `recorded_qc`, `summary`, `provenance` | Saved reports, such as a habitat QC JSON, Markdown summary or provenance JSON. Retain the original protocol and status evidence. |

Use the same `space` identifier only for layers in the same physical space.
Store each grid's actual origin, spacing, dimensions and directions. Use a
valid NIfTI affine or NRRD space directions and space origin. The viewer
reports RAS millimetres. Convert LPS coordinates by negating the first two
components. A cropped map can share physical space with a full image while
its voxel indices and array shape differ. The index cannot correct an
incorrect header or prove anatomical alignment.

Preserve both the cropped label grid and full source-grid segmentation.
Historical habitat measurements used the source-grid mask. Preserve
`source_zone_voxels` and `habitat_grid_voxels` separately. Avoid fractional
interpolation of categorical labels. For a 4D overlay, use the schema's
explicit frame correspondence. For example, `[0, null, 1]` maps source
frames 0 and 2 to overlay frames 0 and 1 and clears the overlay on source
frame 1. Equal lengths alone do not establish correspondence.

### Measurements and clicks

A region's `table_rows` binds a local layer to a top-level table. Supply
one string per `row_key` column, in that declared order. The actual CSV
column and row order may differ. The historical tidy tables use these keys.

| Table | Key columns |
|---|---|
| `whole_region.csv` | `subject_id, session_id, region_id, variant, modality` |
| `habitat_index.csv` | `subject_id, session_id, region_id, method, variant, zone_id` |
| `habitat_features.csv` | `subject_id, session_id, region_id, method, variant, zone_id, modality` |

When a measurement is frame-specific, add `source_frame` to the key. Use
the zero-based decimal **source** frame index. A frame-independent table
omits that column. Keep an explicit `zone_bindings` entry on each clickable
label layer. The paired example binds label `2` to zone `"017"`. A producer
may instead record `"1"`. Never derive a zone by converting or subtracting
from the voxel value. Match any recorded `mask_label_value` to the clicked
label. Background, an unbound label, a missing key or duplicate matches
cannot select a measurement.

Use named feature columns such as `original_firstorder_Mean`. Historical
diagnostics begin with `diagnostics_`. Preserve `zone_status` and `error`
for complete, skipped, failed and blocked outcomes. Keep unavailable
measurements empty. A historical Complete status can coexist with a
`row_diagnostics` warning if the current mask and row no longer agree.
A row mean, a sampled voxel intensity and a percentile calculated for
display are different values.

### Relocation and integrity

- Store bundle-relative paths using forward slashes. Avoid absolute paths,
  parent traversal, drive prefixes and URL locators. The historical exporter
  used `sources/`, `native/` and `reports/`. The index determines the location.
- For external images, give the logical root name and relative path. Rebind
  with `--source-root study=/relocated/images` when the recorded name is
  `study`. Do not require the original computer or absolute paths.
- Record file-byte SHA-256 and size when known. Distinguish producer
  fingerprints from observations made during export. Preserve conflicts,
  unavailable evidence, claims and issues. A matching grid does not
  identify a file. Do not silently accept changed bytes or relabel an
  export-time digest as producer verification.
- Keep missing artifacts and recorded QC distinguishable from corruption.
  A missing external source need not invalidate an intact mask, table or
  report. Use the schema's explicit unavailable states and row diagnostics.

## Historical manifest layout

Open `radiomicviz view --manifest out/manifest/regions_manifest.csv`.
This mode reads a native run in place. Keep the original accessible image
and mask paths. Prefer a bundle for relocation. The minimum header includes
`subject_id, session_id, region_id, modality, image_path, mask_path`.
Keep one row per region and modality with `region_type`, `label`, `space_id`,
`image_size_bytes`, `image_sha256`, `mask_size_bytes` and `mask_sha256`
when recorded. Preserve `input_checks.csv`, `errors.csv` and
`run_metadata.json` beside the manifest.

Paths below are relative to the output root. `<unit>` means
`subjects/<subject>/sessions/<session>/regions/<region>`. The default
variant is `b32`. Use `--variant` for another recorded variant.

| Content | Paths |
|---|---|
| Per-region masks | `materialized_regions/<subject>/<session>/<region_type>/<region>/mask.nii.gz` and `metadata.json`, with sibling `.materialization/{complete.json,inventory.csv,provenance.json}` at the region-type level |
| Whole ROI | `<unit>/radiomics/whole/<variant>/<modality>/whole_features.csv` and `tables/whole/<variant>/whole_region.csv` |
| Voxelwise maps | `<unit>/radiomics/voxelwise/<variant>/<modality>/<feature>.nrrd`. `completion.json` lists `map_names`. |
| Habitats | `<unit>/habitats/reference/<variant>/completion.json`, `tables/habitats/<variant>/habitat_index.csv` and `lesion_qc.csv` |
| Label grids | `<unit>/habitats/<method>/<variant>/mask.nii.gz` and `mask_source_grid.nii.gz` for `fixed_k2` and `adaptive_k1to3`. Omit the variant directory for `geometric_1mm`. |
| Habitat features | `<unit>/habitat_features/<method>/<variant>/<modality>/features.csv` and `tables/habitat_features/<variant>/habitat_features.csv` |
| Stage QC | `qc/<stage>_<variant>_qc.csv`, `qc/<stage>_<variant>_errors.csv`, `qc/<stage>_<variant>_run_metadata.json` and `qc/logs/<stage>_<variant>.log` |
| Saved summaries | `tables/<stage>/<variant>/summary/` for standard report locations |

Preserve each extraction unit's `completion.json` beside its results.
Stage directory tokens are `whole`, `voxelwise`, `habitats` and
`habitat_features`. Keep cohort tables distinct from per-unit CSVs and
legacy reference-format exports. The interactive reader uses tidy tables.
A missing completion, explicit failure, recorded warning and unavailable
file describe different conditions. The viewer never reruns an analysis
to fill a gap.
