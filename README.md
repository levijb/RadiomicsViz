# RadiomicsViz

RadiomicsViz has two independently installable packages.

- **View images and existing results.** Install the read-only `radiomicsviz`
  viewer on Windows or Linux with Python 3.10. Run `radiomicviz view` to open
  ordinary volumes, an exported bundle, or a November results manifest.
  [Viewer installation](INSTALLATION_DETAILS.md#install-the-viewer)
- **Run extraction and export results.** Install `radiomics-compute` on the
  Linux x86-64 reference environment. It runs the versioned PyRadiomics
  protocol and writes whole-region features, voxelwise maps, T1/FLAIR habitats,
  and QC records. [Compute installation](INSTALLATION_DETAILS.md#install-compute)
- **Generate one visit's ROI masks.** Use the [optional standalone SAMSEG backend](docs/samseg.md)
  and its generated Compute project.

The [installation guide](INSTALLATION_DETAILS.md) covers private wheels, a
local split checkout, and upgrades from the November monolith. The packages
are private pre-releases.

## Input contract

RadiomicsViz does not perform brain extraction, bias correction, intensity normalization,
or registration. Inputs must already be analysis-ready. For every subject, and optionally
every session, provide:

- one readable 3-D image per modality;
- region masks on the same voxel grid as the images;
- one folder per subject under `data_root` (a flat folder is not supported).

Masks may be supplied as one binary file per region, one integer-labeled map, or one
combined binary mask. The latter two forms are materialized into separate binary masks
before the manifest is written.

The manifest stage checks readability, finite image values, mask labels, geometry, and
voxel spacing. The reference input spacing is `1.0 +/- 0.001 mm` per axis. Separately,
the frozen whole-region preset asks PyRadiomics to resample to 1 mm with B-spline
interpolation; that preset operation is part of the validated feature definition.

## Pipeline

| Stage | Command | Main output |
| --- | --- | --- |
| Configure | `radiomics-compute project init` | Commented `project.yaml` template |
| Separate combined masks | `radiomics-compute lesions materialize` | One binary mask per retained region |
| Validate inputs | `radiomics-compute manifest [--write]` | `manifest/regions_manifest.csv` |
| Whole-region radiomics | `radiomics-compute whole` | One feature vector per region and modality |
| Voxelwise radiomics | `radiomics-compute voxelwise` | 92 feature maps per region and modality |
| Habitat clustering | `radiomics-compute habitats` | Fixed, adaptive, and geometric habitat masks |
| Habitat-zone radiomics | `radiomics-compute habitat-features` | One feature vector per zone and modality |

Work is resumable by unit. Most units are one region-modality pair; `habitats` uses one
region, and `habitat-features` uses one region, method, and modality.

Common options are:

- `--dry-run` to show the plan without running the stage;
- `--jobs N` to process independent units concurrently;
- `--force` to archive incompatible existing units and recompute them;
- `--summarize` to create a read-only exploratory report for an existing run;
- `--variant b32`, the only protocol variant in this release.

## Shortest end-to-end example

Work in a study folder outside the repository. This example assumes the default input
form: one binary file per region.

```bash
mkdir my-study && cd my-study
radiomics-compute project init
# Edit project.yaml: set data_root and adjust the subject, image, and mask patterns.
# output_root defaults to ./out.
radiomics-compute manifest --project project.yaml
radiomics-compute manifest --project project.yaml --write

M="--manifest out/manifest/regions_manifest.csv"
radiomics-compute whole $M --dry-run
radiomics-compute whole $M --jobs 2
radiomics-compute voxelwise $M --jobs 2
radiomics-compute habitats $M --jobs 1
radiomics-compute habitat-features $M --jobs 2
radiomics-compute habitat-features $M --summarize
```

For `labeled_map` or `connected_components` input, run this before `manifest`:

```bash
radiomics-compute lesions materialize --project project.yaml --dry-run
radiomics-compute lesions materialize --project project.yaml
```

Start with one or two workers on a small cohort and measure memory before scaling up.
Habitat clustering loads paired T1 and FLAIR map sets for a region and should start with
`--jobs 1`.

## Configure project.yaml

`project.yaml` describes input discovery and the output root. Scientific settings remain
inside the built-in protocol.

| Key | Meaning |
| --- | --- |
| `data_root` | Root for subject discovery and analysis-ready image patterns |
| `mask_root` | Optional root for mask patterns. Defaults to `data_root` |
| `output_root` | Folder for generated files, outside both input roots |
| `subjects` | Folder glob and regex containing a `(?P<subject>...)` group |
| `sessions.mode` | `single` or `discovered` |
| `modalities.<name>.image_pattern` | Exactly one analysis-ready image per subject/session |
| `regions.analysis_type` | `lesion` or `region` |
| `regions.lesion` | Lesion discovery/separation settings when `analysis_type: lesion` |
| `regions.region_masks` | Named mask-path dictionary when `analysis_type: region` |
| `allow_nonreference_spacing` | Permit non-1-mm input and mark the manifest non-reference |

Relative roots are resolved from the folder containing `project.yaml`. Use forward
slashes in patterns. `{subject}` and `{session}` use the discovered folder names.
`{subject_id}` and `{session_id}` use the identifiers captured by the discovery
regexes. Image and mask patterns must contain one of the subject placeholders, plus
one of the session placeholders in `discovered` mode. In `single` mode, both session
placeholders use `default_session_id`. The manifest warns if other directories could
be sessions.

See [working project YAML examples](docs/compute-input-paths.md) for default and BIDS
publications with masks beside the scans or under a separate segmentation root.

Habitat clustering requires modality keys named `T1` and `FLAIR`, even when the source
files use names such as T1w or FLAIR3D.

### Lesion and named-region inputs

For lesion analysis, set `analysis_type: lesion`. The lesion block retains the three
input modes: `per_region_masks` reads already-separated binary masks, `labeled_map`
preserves each positive integer label, and `connected_components` splits one binary
foreground mask using 6- or 26-connectivity.

```yaml
regions:
  analysis_type: lesion
  lesion:
    mode: per_region_masks
    mask_pattern: '{subject}/lesions/*.nii.gz'
    id_regex: '^(?P<region>lesion_[0-9]+)\.nii\.gz$'
    label: 1
    connectivity: null
```

Connected components are numbered by descending voxel count, so the largest is
`lesion_001`; touching foreground voxels remain one component.

For anatomical or other named ROI analysis, set `analysis_type: region` and provide a
dictionary. Each key becomes the `region_id` in every output table. Each value must be a
binary 0/1 mask pattern matching exactly one file per subject/session:

```yaml
regions:
  analysis_type: region
  region_masks:
    thalamus: '{subject}/{session}/masks/thalamus.nii.gz'
    caudate: '{subject}/{session}/masks/caudate.nii.gz'
    putamen: '{subject}/{session}/masks/putamen.nii.gz'
```

Named regions are read directly by `manifest`; do not run `lesions materialize` for
`analysis_type: region`. Schema-version-1 project files remain readable, but
`radiomics-compute project init` writes the clearer version 2 layout above.

Materialization retains components or labels with at least 10 voxels. User-supplied masks
are checked again by each extraction stage. Whole-region extraction accepts 10 voxels;
voxelwise extraction requires more than 10.

## Non-reference runs

Setting `allow_nonreference_spacing: true` permits the manifest to contain non-1-mm
inputs and stamps it `non-reference-spacing`. Extraction still requires an explicit
acknowledgement:

```bash
radiomics-compute whole --manifest out/manifest/regions_manifest.csv --allow-nonreference
```

Use the same flag for later extraction stages. The legacy name
`--allow-version-mismatch` remains accepted. Both flags record the deviations and stamp
the outputs `non-reference`; neither changes the scientific preset.

## Results

Open these tables first:

| Path under `output_root` | Contents |
| --- | --- |
| `tables/whole/b32/whole_region.csv` | Whole-region features by region and modality |
| `tables/habitats/b32/habitat_index.csv` | Seven habitat-zone records per completed region |
| `tables/habitat_features/b32/habitat_features.csv` | Habitat-zone features by method and modality |
| `qc/<stage>_b32_qc.csv` | `PASS`, `WARN`, and `FAIL` checks |
| `qc/<stage>_b32_errors.csv` | Blocking failures only |
| `tables/<stage>/b32/summary/*.md` | Human-readable `--summarize` report |

Voxelwise maps, habitat masks, and per-unit completion files are under:

```text
subjects/<subject>/sessions/<session>/regions/<region>/
```

The tidy tables above are the primary outputs. `*_reference_format.csv` files preserve a
legacy wide layout; their columns are defined in [REFERENCE.md](REFERENCE.md).

Tiny or one-dimensional habitat zones are still attempted in the final stage. If
PyRadiomics rejects such a zone, its table row is retained with `zone_status=skipped` and
a QC warning; the run does not fail. Unexpected extraction errors remain failures and
produce a nonzero exit code.

## Viewer

Run `radiomicviz view` on your desktop and use **File** or the **+** buttons
to open local files in the Multi viewer. Under **Mask / Segmentation** you
can pick multiple files, use checkboxes to display them together, or choose
**None** to hide them. Each active layer has its own visibility, opacity,
color, and voxel readout. Single-region masks start with a solid color.
Multi-label layers start with categorical colors. Choose from three
categorical palettes and 24 solid colors with previews. **By label** supports
up to 2,031 distinct foreground IDs in a 3D volume or displayed 4D frame.
In a sequence, each original ID keeps its color when it disappears and
returns. Above the limit the viewer shows a diagnostic and uses a solid
color. Voxel readouts retain the original IDs in both modes.

Open continuous or probability data through **Quantitative map**. Add a
single file to display it immediately or add a folder to list its top-level
NIfTI and NRRD maps. Browsing another folder leaves the current map in
place. The **Displayed** line names its folder and feature. Choose a
feature to load and display it. Maps have 12 gradient choices and use
Viridis by default.

Loose overlays display automatically in their supplied physical coordinates.
Matching grids and aligned crops display without a warning. The comparison
uses dimensions, units, origin, orientation, spacing, and physical
voxel-center corners. It allows 0.005 mm for origin and corner comparisons,
0.001 mm for spacing, and 0.0001 for direction components. Unspecified
units and overlapping grid differences show a warning and geometry details.
Verify subject identity and anatomical alignment independently. Disjoint
grids, unusable transforms, and unsupported units are blocked. Sequences
have separate controls for temporal correspondence and independent
inspection.

Returning to a previously picked background restores that tab's layer
selections and appearance. The footer's R, A, and S targets start at 0 mm.
Use **Go to RAS** or Enter to move the crosshair from its initial image
center. The live cursor and layer values appear next to the target controls.
In Multi, **Shift+wheel** temporarily zooms the slice under the pointer.
Ordinary wheel scrolling restores the shared zoom before moving the slice.
Changing the shared zoom or opening a different subject or reference grid
clears the temporary zoom. **Reset zoom** also returns shared zoom to 1×.
**File → Clear workspace** forgets the picked files and frame confirmations.
Use **File → Open Compute results…** to view a bundle containing
`results.json` with recorded regions, measurements, and QC. If another tab
changes the active study, reload when prompted.

The dialogs run on the computer hosting the viewer. Windows uses system file
dialogs and other desktops use Tk. On a headless host, supply `--results`,
`--image`, `--dataset`, or `--manifest` directly.
Install the separate `radiomicsviz` viewer wheel. It never writes to
`data_root` or `output_root`.

```bash
radiomicviz view --manifest out/manifest/regions_manifest.csv --no-browser
```

Open the printed `http://127.0.0.1:<port>/?token=...` address. On a remote machine, first
run `ssh -L <port>:localhost:<port> <cluster-login>`; VS Code forwards printed ports
automatically. `--blind` hides identifiers. Details are in [REFERENCE.md](REFERENCE.md#viewer).
Blind mode does not de-identify image anatomy or embedded file metadata.

For a portable results bundle, export on the compute host and open the bundle in
the viewer. This example includes T1 and lets the viewer find FLAIR under a
relocated study root.

```bash
radiomics-compute export --manifest out/manifest/regions_manifest.csv --output bundle --include-source T1
radiomicviz view --results bundle --source-root "study=/path/to/study"
```

### Browse published MRI datasets

For the default MRI DICOM Pipeline publication layout, pass the root containing `Subjects/`.

```bash
radiomicviz view --dataset "path/to/default-publication"
```

For a BIDS publication, pass the root containing the `sub-*` directories.

```bash
radiomicviz view --dataset "path/to/bids-publication"
```

Choose a subject, visit, and published image. The viewer detects the layout from
the folder structure and reads that visit's publication manifest. The publication
can be renamed or moved independently of the original conversion tree. T1,
postcontrast T1, FLAIR, and other recorded roles appear as separate choices.
Each image opens on its own physical grid without requiring an ROI.

### Browse 4D NIfTI frames

Open a scalar NIfTI sequence with `radiomicviz view --image sequence.nii.gz --mask roi.nii`
or select a published sequence with `--dataset` or a sequence in a v1 `--results`
bundle. The Frame slider
preserves the crosshair's RAS location. Timing appears when the header supplies
temporal units. Indexed overlays follow their declared frame maps. Direct sequences
can be inspected independently or paired in the same order after session confirmation.

The frame decoder defaults to 33,554,432 bytes of voxel data per frame and
268,435,456 expanded bytes per decode. For gzip, the expanded count includes
everything through the end of the requested frame. Uncompressed reads seek to
the requested frame. Header probes expand at most 540 bytes each.

Live decoded frame storage is capped at 167,772,160 bytes. This includes retained
frame packets, working buffers, and one response in flight through the server.
The retained cache is capped at 100,663,296 bytes and respects smaller `--cache-mb`
settings. These limits apply to the 4D server path. Browser, GPU, and legacy 3D
allocations are outside their scope. Lower a limit for local testing with
`RADIOMICVIZ_FRAME_FRAME_BYTES`, `RADIOMICVIZ_FRAME_EXPANDED_BYTES`,
`RADIOMICVIZ_FRAME_LIVE_BYTES`, or `RADIOMICVIZ_FRAME_CACHE_BYTES`.

## Limitations

- Linux x86-64 with the pinned environment is the computation reference platform.
  The standalone viewer runs on Windows and Linux with Python 3.10.
- No preprocessing, registration, or watershed splitting of touching foreground is
  provided.
- Habitat clustering is defined for paired T1 and FLAIR feature maps.
- The package is not published on PyPI.

## More information

- [INSTALLATION_DETAILS.md](INSTALLATION_DETAILS.md): reference installation,
  verification, tests, and troubleshooting.
- [REFERENCE.md](REFERENCE.md): presets, thresholds, habitat methods, output schemas, and
  status values.
- [CHANGELOG.md](CHANGELOG.md): changes by version.
- `radiomicviz view --help` and `radiomics-compute <command> --help`: command options.
