# RadiomicsViz viewer reference

[Start the viewer](#start-the-viewer) · [Masks and labels](#masks-and-labels) ·
[Quantitative maps](#quantitative-maps) · [Alignment checks](#alignment-checks) ·
[Moving around](#moving-around) · [Results bundles](#results-bundles) ·
[Published MRI datasets](#published-mri-datasets) · [4D frames](#4d-frames) ·
[Regions manifest](#regions-manifest) · [Privacy and remote access](#privacy-and-remote-access) ·
[Python API](#python-api)

The viewer displays layers using recorded physical coordinates. It does not fit
registration transforms or extract features. It is research software, not for
clinical use.

## Start the viewer

The `radiomicsviz` wheel provides `radiomicviz view` and
`python -m radiomicviz view`. Run without arguments to start with an empty
workspace. Use one input mode at a time. See the [installation guide](INSTALLATION_DETAILS.md)
and [output formats](docs/output-formats.md) for compatible inputs.

| Input | Options |
| --- | --- |
| Images | `--image`, with optional `--mask`, `--labels` or `--map` overlays. Repeat an overlay option to add more layers. |
| Results bundle | `--results`, with `--source-root NAME=PATH` for external images |
| Published MRI dataset | `--dataset` |
| Regions manifest | `--manifest` |

```bash
radiomicviz view --image T1.nii.gz --mask roi.nii.gz --labels zones.nii.gz --map mean.nrrd
radiomicviz view --results bundle
radiomicviz view --dataset published
radiomicviz view --manifest out/manifest/regions_manifest.csv
```

`--image` opens a simpler page that shows one overlay at a time. The empty
workspace can combine several layers. There, use **File** or the **+** buttons to
open local files in the Multi viewer. The dialogs run on the computer hosting the viewer. Windows
uses system file dialogs and other desktops use Tk. On a headless host, supply
`--results`, `--image`, `--dataset`, or `--manifest` directly.

**File → Clear workspace** forgets the picked files and frame confirmations. If
another tab changes the active study, reload when prompted.

## Masks and labels

Under **Mask / Segmentation** you can pick multiple files, use checkboxes to
display them together, or choose **None** to hide them. Each active layer has
its own visibility, opacity, color, and voxel readout.

Single-region masks start with a solid color. Multi-label layers start with
categorical colors. Choose from three categorical palettes and 24 solid colors
with previews. **By label** supports up to 2,031 distinct foreground IDs in a
3D volume or displayed 4D frame. In a sequence, each original ID keeps its
color when it disappears and returns. Above the limit the viewer shows a
diagnostic and uses a solid color. Voxel readouts retain the original IDs in
both modes.

## Quantitative maps

Open continuous or probability data through **Quantitative map**. Add a single
file to display it immediately or add a folder to list its top-level NIfTI and
NRRD maps. Browsing another folder leaves the current map in place. The
**Displayed** line names its folder and feature. Choose a feature to load and
display it. Maps have 12 gradient choices and use Viridis by default.

## Alignment checks

Loose overlays display automatically in their supplied physical coordinates.
Matching grids and aligned crops display without a warning. The comparison
uses dimensions, units, origin, orientation, spacing, and physical
voxel-center corners. It allows 0.005 mm for origin and corner comparisons,
0.001 mm for spacing, and 0.0001 for direction components.

Unspecified units and overlapping grid differences show a warning and geometry
details. Verify subject identity and anatomical alignment independently.
Disjoint grids, unusable transforms, and unsupported units are blocked. So is a
NIfTI file whose sform, qform or voxel size disagree, if ITK and the browser
would place it differently.
Sequences have separate controls for temporal correspondence and independent
inspection.

## Moving around

Returning to a previously picked background restores that tab's layer
selections and appearance. Changing the background also keeps the RAS location.
In a results bundle this applies within one subject and session, and only
between images that declare the same `space`. If the location is outside the new
image, or the declared space differs, the crosshair moves to the image center
and a message says so.

The footer's R, A, and S targets start at 0 mm. Use **Go to RAS** or Enter to
move the crosshair from its initial image center. The live cursor and layer
values appear next to the target controls.

In Multi, **Shift+wheel** temporarily zooms the slice under the pointer.
Ordinary wheel scrolling restores the shared zoom before moving the slice.
Changing the shared zoom or opening a different subject or reference grid
clears the temporary zoom. **Reset zoom** also returns shared zoom to 1×.

Drag a box on a slice with the right mouse button to set the background's
contrast from the values inside the box. The contrast stays when you change the
frame, and a double-click restores it. Drag with the middle button to move the
slices, and use **Reset zoom** to move them back. The `--image`, `--dataset` and
`--manifest` pages have **Reset view** instead, which restores the contrast,
crosshair, position and zoom together.

## Results bundles

Use `--results` or **File → Open Compute results…** to view a bundle containing
`results.json` with recorded regions, measurements, and QC. The index describes
verified file identity and the relationship between a measurement row and its
habitat. Files with a recorded SHA-256 fingerprint are always checked. A file
that no longer matches is reported and not shown.

For a portable bundle with an external image, such as a FLAIR scan kept in the
study folder, bind the name recorded in `results.json` to the relocated study
root, or use the in-session reconnect control.

```bash
radiomicviz view --results bundle --source-root "study=/path/to/study"
```

## Published MRI datasets

Open a dataset published by [mriDICOMpipeline](https://github.com/levijb/mriDICOMpipeline)
(MRI DICOM Pipeline) with `--dataset`. Pass the root containing `Subjects/` for
the default layout, or the root containing the `sub-*` directories for BIDS.

```bash
radiomicviz view --dataset "path/to/default-publication"
radiomicviz view --dataset "path/to/bids-publication"
```

Choose a subject, visit, and published image. The viewer detects the layout from
the folder structure and reads that visit's publication manifest:
`Subjects/<subject>/<visit>/selection.json` in the default layout and
`sub-<subject>/ses-<visit>/.selection.json` in BIDS. It follows the manifest's
visit-relative `files[].path` entries inside the dataset and keeps the
publisher's subject and visit grouping. The publication can be renamed or moved
independently of the original conversion tree.

T1, postcontrast T1, FLAIR, and other recorded roles appear as separate
choices, with the available acquisitions or runs. Missing selected files, empty
visits, and report-only visits are reported. Each selected NIfTI opens as a
standalone image on its own physical grid, without requiring an ROI.

## 4D frames

Open a scalar NIfTI sequence with `--image`, pick a published sequence with
`--dataset`, or select a sequence in a v1 `--results` bundle.

```bash
radiomicviz view --image sequence.nii.gz --mask roi.nii
```

The Frame slider preserves the crosshair's RAS location. Timing appears when
the header supplies temporal units. Indexed overlays follow their declared
frame maps. Direct sequences can be inspected independently or paired in the
same order after session confirmation.

All frames of a layer share one display range, so a color means the same value in
every frame. If the file has no saved range, the viewer measures one, using a
sample of the voxels in a large file. The Frame slider's tooltip shows that range
and labels it viewer-derived. To set the range yourself, save it in the NIfTI
header (`cal_min` and `cal_max`). If a map has values below `cal_min`, its range
starts at the lowest one, so that no value is hidden.

### Frame limits

A frame may hold up to 268,435,456 bytes (256 MiB) of voxel data, for example
512 × 512 × 256 voxels in single precision. A compressed sequence may expand to
8,589,934,592 bytes (8 GiB). This count includes everything through the end of
the requested frame, so the last frames of a longer compressed sequence are out
of reach. An uncompressed copy (`.nii`) shows all frames, because uncompressed
reads seek to the requested frame. Header probes expand at most 540 bytes each.

At first, the viewer has to expand a compressed sequence from its start, which
takes a few seconds per GiB. On the way it saves the decompressor's state every
33,554,432 bytes, so that it can then show any frame without expanding all those
before it. It keeps up to 1,024 of these states, each smaller than 70 kB.

Live decoded frame storage is capped at 637,534,208 bytes. This includes retained
frame packets, working buffers, and one response in flight through the server.
The retained cache is capped at 100,663,296 bytes and respects smaller `--cache-mb`
settings. These limits apply to the 4D server path. The saved states, the browser,
the GPU, and legacy 3D allocations are outside their scope. Lower a limit for local
testing with `RADIOMICVIZ_FRAME_FRAME_BYTES`, `RADIOMICVIZ_FRAME_EXPANDED_BYTES`,
`RADIOMICVIZ_FRAME_LIVE_BYTES`, or `RADIOMICVIZ_FRAME_CACHE_BYTES`.

## Regions manifest

`radiomicviz view --manifest <output_root>/manifest/regions_manifest.csv` serves a
read-only dashboard of an existing run.

| Shown | Read from |
| --- | --- |
| Images and region masks | Manifest `image_path` and `mask_path`. Of a mask, only the selected region's label is shown |
| Voxelwise maps | `<unit>/radiomics/voxelwise/b32/<modality>/*.nrrd`, converted in memory to NIfTI |
| Habitat masks | `<unit>/habitats/<method>/[b32/]mask.nii.gz` and `mask_source_grid.nii.gz` |
| Status and provenance | Completion records, `qc/*_qc.csv`, `qc/*_errors.csv`, run metadata |
| Feature tables | `whole_region.csv` and `habitat_features.csv` (tidy tables only) |
| Summaries | Reports already saved by each compute stage's `--summarize` |

Voxelwise maps and cropped habitat masks share a crop of the input-image grid.
Source-grid masks, images, and region masks use the full input grid. Display
windows (2nd to 98th percentile of finite voxels), cohort percentiles, and zone
differences are computed by the viewer and labelled as such.

Add `--verify-integrity` to check the SHA-256 fingerprints of a region's files
each time you open it.

## Privacy and remote access

The viewer listens on `127.0.0.1`. Keep the printed address private. The browser
exchanges its launch token for a session cookie. A non-loopback `--host` requires
`--allow-remote`, and then anyone who can reach the port and has the address can
read the data. Use `--no-browser` for a remote session.

`--blind` replaces identifiers with pseudonyms and disables downloads. Blind mode
is a display aid, not de-identification: it does not alter image anatomy or
arbitrary metadata embedded in source files. Use de-identified inputs and review
screenshots before sharing them.

## Python API

For Python callers opening an existing November run,
`create_app(manifest_path=...)` from `radiomicviz.viewer` returns a Flask
application. `serve(manifest_path=..., open_browser=False)` starts the loopback
server and prints its address.
