# RadiomicsViz viewer reference

## Viewer

The `radiomicsviz` wheel provides `radiomicviz view` and
`python -m radiomicviz view`. Run without arguments to start with an empty
workspace. Use one input mode at a time. See the [installation guide](INSTALLATION_DETAILS.md)
and [output formats](docs/output-formats.md) for compatible inputs.

`radiomicviz view --manifest <output_root>/manifest/regions_manifest.csv` serves a
read-only dashboard on `127.0.0.1`. Keep the printed address private. The browser exchanges its launch token for a session cookie. A non-loopback `--host` requires `--allow-remote`.

| Shown | Read from |
| --- | --- |
| Images and region masks | Manifest `image_path` and `mask_path` (served unchanged) |
| Voxelwise maps | `<unit>/radiomics/voxelwise/b32/<modality>/*.nrrd`, converted in memory to NIfTI |
| Habitat masks | `<unit>/habitats/<method>/[b32/]mask.nii.gz` and `mask_source_grid.nii.gz` |
| Status and provenance | Completion records, `qc/*_qc.csv`, `qc/*_errors.csv`, run metadata |
| Feature tables | `whole_region.csv` and `habitat_features.csv` (tidy tables only) |
| Summaries | Reports already saved by each compute stage's `--summarize` |

Voxelwise maps and cropped habitat masks share a crop of the input-image grid. Source-grid masks, images, and region masks use the full
input grid. Display windows (2nd to 98th percentile of finite voxels), cohort percentiles,
and zone differences are computed by the viewer and labelled as such. `--blind` replaces
identifiers with pseudonyms and disables downloads; `--verify-integrity` checks the
SHA-256 fingerprints of a region's files when it is opened.

Open ordinary inputs with `radiomicviz view --image` and optional `--mask`,
`--labels`, or `--map` overlays. Open a portable bundle with
`radiomicviz view --results` and use `--source-root NAME=PATH` or the in-session
reconnect control for external images. The index describes verified file
identity and the relationship between a measurement row and its habitat.

Open an MRI DICOM Pipeline publication with `radiomicviz view --dataset PATH`.
The default layout uses `Subjects/<subject>/<visit>/selection.json`. The BIDS
layout uses `sub-<subject>/ses-<visit>/.selection.json`. The viewer follows the
manifest's visit-relative `files[].path` entries inside the dataset and keeps
the publisher's subject and visit grouping. It shows recorded roles and
available acquisitions or runs, and reports missing selected files, empty
visits, and report-only visits. Each selected NIfTI opens as a standalone image.

For Python callers opening an existing November run,
`create_app(manifest_path=...)` from `radiomicviz.viewer` returns a Flask
application. `serve(manifest_path=..., open_browser=False)` starts the loopback
server and prints its address.

Blind mode is a display aid, not de-identification: it does not alter image anatomy or
arbitrary metadata embedded in source files. Use de-identified inputs and review screenshots
before sharing them.

The viewer displays layers using recorded physical coordinates. It does not fit registration transforms or extract features. It is research software, not for clinical use.
