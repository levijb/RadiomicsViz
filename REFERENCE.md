# RadiomicsViz viewer reference

[Start the viewer](#start-the-viewer) · [Drop files](#drop-files) · [Masks and labels](#masks-and-labels) ·
[Quantitative maps](#quantitative-maps) · [Contrast, threshold and color bar](#contrast-threshold-and-color-bar) ·
[Two scans side by side](#two-scans-side-by-side) · [Save a picture](#save-a-picture) ·
[Alignment checks](#alignment-checks) ·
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
| Images | `--image`, with optional `--mask`, `--labels` or `--map` overlays. Repeat an overlay option to add more layers. `--simple` opens the plain page instead of the Multi viewer. |
| Results bundle | `--results`, with `--source-root NAME=PATH` for external images |
| Published MRI dataset | `--dataset` |
| Regions manifest | `--manifest` |

```bash
radiomicviz view --image T1.nii.gz --mask roi.nii.gz --labels zones.nii.gz --map mean.nrrd
radiomicviz view --results bundle
radiomicviz view --dataset published
radiomicviz view --manifest out/manifest/regions_manifest.csv
```

`--image` opens the Multi viewer on the files you name, as if you had picked
them from the **File** menu. Every `--mask` and `--labels` file is on display as
a mask / segmentation, and so is the first `--map`. More maps wait under
**Individual maps**. From there on the choices are yours: the page keeps what you
change, and **File** or the **+** buttons add more files. If one of the named
files cannot be shown, for example a mask that lies outside the image, the
command stops and names it. A 4D overlay on a 4D image waits, like a picked one,
until you confirm that its frames are in the same order.

Add `--simple` for the plain page of earlier versions, which shows one overlay
at a time. It starts even if an overlay cannot be shown, and says so beside it.

The dialogs of **File** run on the computer hosting the viewer. Windows uses
system file dialogs and other desktops use Tk. On a headless host, supply
`--results`, `--image`, `--dataset`, or `--manifest` directly. With
`--allow-remote` on another interface than this computer's own, **File** and the
**+** buttons are off. Their dialogs would open where the user is not, and no
user should change or empty what the others see. The viewer keeps the files that
it was started with, and each browser confirms the frame order of a 4D overlay
for itself.

**File → Clear workspace** forgets the picked files and frame confirmations. If
another tab changes the active study, reload when prompted.

### Drop files

In a workspace with the **File** menu you can also drag files from a folder onto
the window. Frames show what they can be opened as: the background, masks, maps
or a second scan to compare with. Drop the files on the one you want. Without a
background there is only one choice, and the whole window takes the file. Masks
and maps can be several files at once. Folders and results bundles open from the
**File** menu.

A browser does not tell a page where a dropped file is, only what is in it. So
the viewer opens a temporary copy, in a folder of its own among your system's
temporary files. The copies are deleted when you clear the workspace, stop the
viewer or close its terminal window. If the viewer ends in another way, as when
the computer loses power, they are deleted the next time a viewer starts. Your
own files stay as they are, and a copy does not follow later changes to them.
Files that you pick from the **File** menu are read where they are, without a
copy, which suits very large files. A drop needs free disk space for the copy.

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

Beside **Show layer**, each mask has two buttons. **Filled** paints its voxels.
**Outline** draws lines along the edges of its voxels in the three slices and
leaves the inside clear, so that the tissue stays visible. The lines surround exactly the voxels
that Filled would paint, take the mask's color and opacity, and are 1 to 5
pixels wide. The 3D view has no such lines and shows an outlined mask filled. A
mask that is shown on its own, without a background, is always filled.

## Quantitative maps

Open continuous or probability data through **Quantitative map**. Use **Add
folder or file**: a single file is displayed immediately, and a folder lists its
top-level NIfTI and NRRD maps. The lists of folders and maps appear once there
is a map to choose. Browsing another folder leaves the current map in place. The
**Displayed** line names its folder and feature. Choose a feature to load and
display it. Maps have 12 gradient choices and use Viridis by default.

## Contrast, threshold and color bar

The Multi viewer has **Contrast** controls for the background and for each
quantitative map. **Low** and **High** are the values that get the first and the
last color. Drag the two handles or type the numbers.

| Button | Range |
| --- | --- |
| **Auto** | The range that the viewer measures: the 2nd to 98th percentile of the values, and for a map from its lowest value. For a sequence it is the range that all frames share |
| **Full** | From the lowest to the highest value |
| **Reset** | The range the layer opened with. That is the range saved in the file (`cal_min` and `cal_max`) if it has one, and the Auto range if not |

The right mouse button and a double-click set the same range for the background
(see [Moving around](#moving-around)). A map's **Lock** keeps its range for the
maps you choose next, so that one color means one value in all of them.

Contrast never hides a value. A map's values below Low get its first color. To
leave values out, switch on **Threshold** and choose a number from zero up.

| Choice | Effect |
| --- | --- |
| **Hide** | Values at or below the threshold are not painted |
| **Fade** | Values below the threshold fade towards zero: their opacity is the layer's, times (value ÷ threshold)². Zero and the values below it are not painted. A map without a background fades to black |
| **Own colors for negatives** | Values below zero are painted too, in a second gradient, by their distance from zero. Hide and Fade apply to that distance as well. The gradient covers the same range as Low and High, or its mirror image if that range lies below zero |

For a map that is zero outside the region, a threshold of 0 shows the scan
around it again. The colors of the remaining values don't change with the
threshold.

**Color bar**, under View mode, shows which color means which value: for the map
on display, or for the background if there is none. A marker shows the value at
the crosshair. Checks mark the values that are not painted. The bar has a strip
of its own beside the image, and windows up to 650 px wide leave it out.

These settings change only how values are painted. Readouts show the stored
values, and every range that the viewer measures is viewer-derived. The manual
workspace keeps the settings with the background for as long as the tab is open,
and the results workspace until the page is reloaded.

## Two scans side by side

**Compare with** shows a second scan beside the background, for example T1 with
FLAIR, or a first visit with its follow-up. In the manual workspace, choose one
of the scans you picked before, or browse for another with **+**. In a results
bundle, choose among the other images of the same visit that declare the same
`space`.

The two viewers are linked. A click, a scroll, the zoom, a drag with the middle
button and the view mode in either one go to the other, so that both show the
same place at the same size. Places are matched by the files' own RAS
coordinates. The viewer does not register images, so check that the two scans
are aligned. Where the second scan does not reach, its viewer dims and the
readout says so. The first scan's edge is as far as the crosshair goes.

**Linked**, on the line between the two viewers, is a switch. Press it, and it
reads **Unlinked**: each scan then has a crosshair of its own, which a click, a
scroll or a key moves in that viewer alone. The second scan's line under the
image gives its own RAS position, and **Go to RAS** moves the first scan. Zoom,
panning and the view mode stay the same in both. Press the switch again, and the
second scan returns to the first one's place.

Each viewer gives the axial slice the most room, with the coronal and sagittal
slices below it. Each scan has its own contrast controls, and the lines under
the image show both values at the crosshair. Masks, maps and the color bar stay with the first
viewer. The second scan must be a 3D image that overlaps the background. A 4D
sequence is refused there, and so is a scan that lies elsewhere.

## Save a picture

**Save picture…**, at the right of the header, saves what the Multi viewer shows
as a PNG: the slices and the 3D view with their layers and mask outlines, and
both viewers when two scans lie side by side. Tick whether the picture has the
direction letters, the crosshairs and the color bar. At **1×** it is as large as
on the page. **2×** and **4×** draw the views again with two or four times as
many pixels each way. A size that the window is too large for is greyed out, and
the popup says so if the browser could not make a picture. The preview follows
the views while the popup is open.

The file is named after the background, such as `radiomicviz-T1.png`, and your
browser saves it where it saves downloads. In blind mode the name is the
pseudonym, but the picture still shows the anatomy, so review it before you
share it.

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

In the Multi viewer, every image has **Spatial geometry information** in its
panel: the background, a second scan, each mask and each map. Open it to read
the image's size, where its grid starts in RAS, its voxel spacing and the
direction of its axes. A mask or map also lists the background's grid and how
the two differ. In a results bundle these facts come from the file's header as
the browser received it.

## Moving around

Returning to a previously picked background restores that tab's layer
selections and appearance. Changing the background also keeps the RAS location.
In a results bundle this applies within one subject and session, and only
between images that declare the same `space`. If the location is outside the new
image, or the declared space differs, the crosshair moves to the image center
and a message says so.

Under the image, at the left, each file has a line with its value at the
crosshair: the background first, then the layers over it. At the right, the
crosshair's RAS position stands above the R, A and S boxes. The boxes start at
0 mm. Use **Go to RAS** or Enter to move the crosshair there.

In Multi, the wheel moves through the slices of the pane under the pointer, one
at a time, and five at a time with **Shift**. **Ctrl+wheel**, or a pinch on a
touchpad, zooms that slice around the pointer. It stays zoomed while you move
through its slices. Changing the shared zoom or opening a different subject or
reference grid returns it to the shared zoom, and so does **Reset zoom**, which
also sets the shared zoom to 1×. Over the 3D view, the wheel and a pinch zoom
that view. The words **Zoom (Ctrl + scroll)** in the sidebar say the same when
you point at them.

The small button in the corner of each pane makes that pane fill the viewer, and
the same button then brings all of them back. **F** does the same for the pane
under the pointer, and **Esc** brings them back too. The 3D view on its own is the
**3D** view mode. With two scans side by side, both viewers show the same pane.

The slices open with the patient's left on the left of the screen. Tick
**Radiological view (left on right)** to see the axial and coronal slices as
radiologists read them, with the patient's left on the right. The **L** and **R**
letters always say which side is which. The sagittal slice, the 3D view and every
coordinate and value stay the same. The choice lasts for as long as the tab is
open. The `--manifest` page has **Radiological convention** instead.

Drag a box on a slice with the right mouse button to set the background's
contrast from the values inside the box. The contrast stays when you change the
frame, and a double-click restores it. Drag with the middle button to move the
slices, and use **Reset zoom** to move them back. The `--simple`, `--dataset` and
`--manifest` pages have **Reset view** instead, which restores the contrast,
crosshair, position and zoom together.

### Slice sheet

The **Sheet** view mode shows many slices of the background on one page, with all
masks and maps on display. The label of each slice is its place in RAS mm.

- **Axial**, **Coronal** and **Sagittal** choose the direction of the slices.
- **Count** sets how many there are, from 4 to 60. The sheet never shows a slice
  twice, so a short range has fewer.
- **From** and **to** set the range in mm, and each direction has its own. It starts
  with the slices that have something brighter than the dark end of the contrast in
  them. The line below says how far apart the slices are.

A yellow frame marks the slice nearest to the crosshair, and the crosshair is drawn
in that slice. Click in a slice to go to that place. Double-click a slice, or press
**F** with the pointer on it, to let it fill the viewer. **Esc**, **F** and the
button in its corner bring the sheet back.

The wheel moves the crosshair to the next slice of the image, and zooming zooms all
slices together. Saved pictures show the sheet as it is. With two scans side by
side, both sheets show the same places, and a place outside a scan stays empty.

### Cut the 3D view

**Cut 3D view** in the sidebar takes a part of the 3D view away, so that you can
see inside. Choose **L–R**, **P–A** or **I–S** for the direction in which the
slider moves the cut, and **Off** to see all of it again. A new cut starts at the
crosshair and opens the side that you are looking at.

- The slider moves the cut by one voxel of the background. The number beside it is
  the place of the last voxels that stay, in RAS mm. The 3D view draws the cut to
  within about one voxel, so read exact places from the slices.
- **Follow the crosshair** keeps the cut at the crosshair. Moving the slider turns
  it off.
- **Flip side** shows the other part instead.
- **Cut the overlays too** cuts masks and maps in the same place. Otherwise they
  stay whole, so you can see all of a mask inside the cut head.

A double-click on the cut moves the crosshair to that place. The slices and all
values stay as they are. Saved pictures show the cut, and two scans side by side
are cut in the same place.

### Keyboard shortcuts

The Multi viewer has keys for what you do most. Press **?**, or the **?** button
at the right of the header, to see them on the page.

| Key | What it does |
| --- | --- |
| ↑ ↓ | Next or previous slice of the pane under the pointer |
| ← → | One voxel left or right in that pane |
| Shift + wheel | Five slices at a time |
| Ctrl + wheel, or a pinch | Zooms the slice under the pointer |
| , . | Previous or next frame of a 4D image |
| P | Play or pause a 4D image |
| 1 2 3 | Multi view, 3D view or slice sheet |
| F | Enlarges the pane under the pointer, or shows all of them again |
| Esc | Shows all panes again |
| H | Hides the overlays for as long as you hold it |
| C | Crosshairs on or off |
| + − | Zoom in or out |
| R | Reset zoom, which also moves the slices back |
| ? | Shows or hides the list of keys |

A step is one voxel of the background. With the pointer away from the image, the
arrows stay with the pane they used last. With two scans side by side they act
on the viewer under the pointer, and the other one follows.

Keys are not shortcuts while you type in a field, use a list or a slider, hold
Ctrl or Alt, or have the File menu or a popup open. Click the image to give the
keys back to it.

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

**▶** plays the frames from the one on display, and starts over after the last
one. Choose at most 2, 5 or 10 frames per second. A large or compressed file can
be slower, because every frame is shown. Playing ends when you pause it, choose a
frame yourself or open another image, or when a frame cannot be read.

**Curve at the crosshair** draws the stored values of the voxel at the crosshair in
all frames, with the scaling that the file records, so each one is the value that
stands under the image. The yellow line marks the frame on display. Point at the
curve to read another frame, and click to go there. A 4D map that is paired with
the image has a curve of its own. A value that is not a finite number leaves a gap.
Close the panel to stop reading curves. A click in another slice of a large
compressed file takes a while, because the viewer has to read through the file: about
half a second for 126 MB of expanded data on the test computer. A curve holds up to
20,000 frames, and of a compressed file only those that can also be shown. The
`--dataset` and `--simple` pages have the slider alone.

All frames of a layer share one display range, so a color means the same value in
every frame. If the file has no saved range, the viewer measures one, using a
sample of the voxels in a large file. The Frame slider's tooltip shows that range
and labels it viewer-derived. To set the range yourself, use the
[Contrast controls](#contrast-threshold-and-color-bar), which keep it from frame
to frame, or save it in the NIfTI header (`cal_min` and `cal_max`). If a map has
values below `cal_min`, its range starts at the lowest one, so that no value is hidden.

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

The viewer never writes into your data folders. [Dropped files](#drop-files) are
the one thing it copies, to your account's temporary files on the computer that
runs the viewer, and it deletes those copies again.

## Python API

For Python callers opening an existing November run,
`create_app(manifest_path=...)` from `radiomicviz.viewer` returns a Flask
application. `serve(manifest_path=..., open_browser=False)` starts the loopback
server and prints its address.
