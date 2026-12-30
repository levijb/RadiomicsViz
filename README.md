# RadiomicsViz

[![CI](https://github.com/levijb/RadiomicsViz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/levijb/RadiomicsViz/actions/workflows/ci.yml)
[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue)](pyproject.toml)
[![Windows and Linux](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-lightgrey)](INSTALLATION_DETAILS.md)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**See MRI scans, tumor masks, feature maps and radiomics results together in your browser.**

RadiomicsViz is a read-only viewer for NIfTI and NRRD images. It runs on your own computer: nothing is
uploaded, and your files are never changed. Research software, not for clinical use.

[Quick start](#quick-start) · [Open your data](#open-your-data) · [In the viewer](#in-the-viewer) ·
[4D feature maps](#4d-feature-maps) · [Viewer reference](REFERENCE.md) · [Installation](INSTALLATION_DETAILS.md)

<p align="center">
  <img src="docs/images/tumor-regions.png" width="100%" alt="The viewer showing a brain MRI from three sides and in 3D. A tumor in the right hemisphere is colored by region: necrotic core in red, enhancing tumor in yellow and edema in cyan. The sidebar lists the measurements recorded for the enhancing tumor, and a gray color bar marks the scan's value at the crosshair.">
  <br><sub>Tumor regions on a brain MRI, with the measurements recorded for the selected region.
  Scan and regions: <a href="https://doi.org/10.18112/openneuro.ds007045.v3.0.0">OpenNeuro ds007045</a>, CC0
  (<a href="#credits">credits</a>).</sub>
</p>

## What you can see

<table>
<tr>
<td width="25%" align="center" valign="top">
<img src="docs/images/tile-regions.png" alt="Brain slice with three tumor regions in color"><br>
<b>Masks</b><br>
<sub>Regions in color on any scan</sub>
</td>
<td width="25%" align="center" valign="top">
<img src="docs/images/tile-feature-map.png" alt="Brain slice with an entropy map over the tumor"><br>
<b>Feature maps</b><br>
<sub>A value for every voxel</sub>
</td>
<td width="25%" align="center" valign="top">
<img src="docs/images/tile-4d.png" alt="Brain slice covered by one frame of a 4D feature map"><br>
<b>4D series</b><br>
<sub>Scan and map, frame by frame</sub>
</td>
<td width="25%" align="center" valign="top">
<img src="docs/images/tile-3d.png" alt="3D view of the brain, cut open to show the tumor regions inside"><br>
<b>3D view</b><br>
<sub>Cut it open to see inside</sub>
</td>
</tr>
</table>

## How it works

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" width="100%" alt="How it works. 1, your files: scans, masks and maps, a radiomics results folder, or an MRI dataset. 2, a local RadiomicsViz server reads them without changing them. 3, your browser shows them through a private link. Everything runs on your computer.">
</picture>
</p>

- **It shows recorded values and computes none.** Features come from your own pipeline, saved in the
  [results format](docs/output-formats.md).
- **It checks the geometry.** Each layer's grid is compared with the scan's. Mismatches show a warning, and
  layers that don't overlap the scan are blocked.
- **It stays private.** By default, the page is served only to your own computer, through a link with a secret
  token. Read [privacy and remote access](REFERENCE.md#privacy-and-remote-access) before you share a session.

## Quick start

You need Python 3.11 to 3.15 on Windows or Linux. In a fresh Python environment, run:

```bash
git clone https://github.com/levijb/RadiomicsViz.git
cd RadiomicsViz
python -m pip install .
radiomicviz view
```

Your browser opens an empty workspace. Choose **File** to open a scan, then add masks and maps with the **+**
buttons. Note that the command is `radiomicviz`, without the "s".

The [installation guide](INSTALLATION_DETAILS.md) has the full steps for Windows and Linux.

## Open your data

You can also name your files on the command line.

| You have | Run |
| --- | --- |
| A scan with masks or maps | `radiomicviz view --image T1.nii.gz --mask tumor.nii.gz --map mean.nrrd` |
| A 4D series with a feature map | `radiomicviz view --image series.nii.gz --map feature_map.nii.gz` |
| A radiomics results folder | `radiomicviz view --results my_results` |
| A dataset from [mriDICOMpipeline](https://github.com/levijb/mriDICOMpipeline) | `radiomicviz view --dataset Selected` |
| An older run's regions manifest | `radiomicviz view --manifest regions_manifest.csv` |

`--image` opens the same Multi viewer as the **File** menu, with the masks and the first map already on display.
The [viewer reference](REFERENCE.md) explains every option.

## In the viewer

- **Contrast and threshold.** Set the range of a scan or a map with two handles. Hide or fade a map below a
  threshold, and read its values off the [color bar](REFERENCE.md#contrast-threshold-and-color-bar).
- **Two scans side by side.** [Compare](REFERENCE.md#two-scans-side-by-side) a second scan at the same place
  and zoom. Places are matched by the files' own coordinates.
- **One large view.** Press the button in a pane's corner, or **F**, to let that pane
  [fill the viewer](REFERENCE.md#moving-around).
- **Radiological view.** Show the patient's left on the right, as radiologists
  [read scans](REFERENCE.md#moving-around).
- **Drag and drop.** [Drop files](REFERENCE.md#drop-files) on the window to open them
  as the background, masks, maps or a second scan.
- **Slice sheet.** See up to 60 slices of a scan on
  [one page](REFERENCE.md#slice-sheet), each with its place in mm.
- **3D cut.** Take a part of the 3D view away along any axis, to
  [see inside](REFERENCE.md#cut-the-3d-view). The cut can follow the crosshair.
- **Mask outlines.** Draw a mask as a [line](REFERENCE.md#masks-and-labels), so that the scan shows through.
- **Pictures.** [Save](REFERENCE.md#save-a-picture) the views as a PNG at up to four times their size.
- **Keys.** The arrows step through slices, **H** hides the overlays while you hold it, and **?** lists
  [the rest](REFERENCE.md#keyboard-shortcuts).

## 4D feature maps

Open a 4D scan, add its 4D feature map, and step through both with one slider, or play them. A curve shows the
stored values at the crosshair in every frame. The crosshair stays at the same
place in the brain, so you can follow one spot over time.

<p align="center">
  <img src="docs/images/4d-feature-map.png" width="100%" alt="The viewer showing frame 5 of 12 of a 4D feature map in the Viridis palette, from purple through teal to yellow. The rim of the tumor is brightest, also in the 3D view, which is cut open. The sidebar has the frame slider with a play button, and curves of the scan and the map at the crosshair, which rise as the contrast arrives. A color bar shows the map's scale.">
  <br><sub>Frame 5 of 12: a first-order mean map in Viridis, one of 12 color palettes. Simulated contrast on the scan above.
  <br>The curves on the left follow the spot under the crosshair, in the tumor's rim.</sub>
</p>

<p align="center">
  <img src="docs/images/4d-frames.png" width="100%" alt="One brain slice at 0, 9, 12, 15, 21 and 33 seconds. The upper row shows the scan and the lower row its feature map, on one color scale from 0 to 120 percent relative enhancement.">
  <br><sub>The same slice over time. The tumor's rim lights up as the contrast arrives and stays bright after the
  rest of the brain fades. Simulated data.</sub>
</p>

See [4D frames](REFERENCE.md#4d-frames) for pairing layers, frame times, color ranges and size limits.

## Documentation

- [Installation and upgrades](INSTALLATION_DETAILS.md): setup on Windows and Linux, and how to run the tests.
- [Viewer reference](REFERENCE.md): layers, colors, contrast, pictures, keys, alignment checks, 4D frames and
  remote access.
- [Output formats](docs/output-formats.md): how to save results so that the viewer can open them.
- [Results schema](contract/results-v1.schema.json): the exact definition of `results.json`, version 1.
- [Changelog](CHANGELOG.md): what changed in each version.

**Looking for the earlier extraction commands?** They moved to BrainMRIanalysis, under
`AddtionalClusterScripts/legacy/radiomics_compute/`, as a design reference. Running one here prints that
location and exits with status 2 without writing anything.

## Credits

The brain scan and the tumor regions are from the public glioblastoma dataset
[OpenNeuro ds007045](https://doi.org/10.18112/openneuro.ds007045.v3.0.0) (CC0), described in Filimonova, Leone,
Carbone et al., [*Scientific Data* 13, 1213 (2026)](https://doi.org/10.1038/s41597-026-07953-2). Its authors
removed the skull from the scans, and neuroradiologists corrected the regions.

Made for these pictures: the subject name, the region measurements and entropy map (computed from that scan),
and the 4D contrast series with its feature map (simulated on that scan).

The slices and the 3D view are drawn by [NiiVue](https://github.com/niivue/niivue), which is included in the package.

## License

RadiomicsViz is licensed under the [Apache License 2.0](LICENSE) ([copyright notice](NOTICE)). NiiVue and the
libraries inside it keep their own licenses: see the
[third-party notices](src/radiomicviz/viewer/THIRD_PARTY_NOTICES).
