# RadiomicsViz

RadiomicsViz is a read-only viewer for MRI images, segmentations, quantitative
maps and recorded radiomics results. It runs locally in a browser on Windows
or Linux with Python 3.11 to 3.15. Research software only.

## Quick start

In a fresh Python environment at the repository root, run

```bash
python -m pip install .
radiomicviz view
```

Choose **File** to open a background or an exported results folder. You can
also start on a specific input.

```bash
radiomicviz view --image T1.nii.gz --mask roi.nii.gz --labels zones.nii.gz --map mean.nrrd
radiomicviz view --results bundle --verify-integrity
radiomicviz view --manifest out/manifest/regions_manifest.csv
radiomicviz view --dataset published
```

[Installation and upgrades](INSTALLATION_DETAILS.md) · [Viewer reference](REFERENCE.md) ·
[Output formats](docs/output-formats.md) · [Canonical v1 results schema](contract/results-v1.schema.json)

The viewer reads measurements saved by a producer. Computation moved to
BrainMRIanalysis under `AddtionalClusterScripts/legacy/radiomics_compute/`
as a design reference.
This repository ships no scientific commands or extraction dependencies.
Historical computation invocations print the migration location and exit
with status 2 without writing outputs.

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
See [remote access and blind mode](REFERENCE.md#viewer) before sharing a session.
Blind mode does not de-identify image anatomy or embedded file metadata.

For a portable results bundle with an external FLAIR image, bind the name
recorded in `results.json` to the relocated study root.

```bash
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

Changing the background also keeps the RAS location. In a results bundle this
applies within one subject and session, and only between images that declare the
same `space`. If the location is outside the new image, or the declared space
differs, the crosshair moves to the image center and a message says so.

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
