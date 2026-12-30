# Changelog

All notable changes to RadiomicsViz are recorded here. Versions follow PEP 440.

## 0.4.0.dev6 (unreleased) — viewer-only repository

- Added contrast controls to the Multi viewer. The background and each
  quantitative map have Low and High values as handles and numbers, with Auto,
  Full and Reset. A map's Lock keeps its range for the maps chosen next. The
  right mouse button and a double-click change the same range.
- Added a threshold for quantitative maps. Values at or below it can be hidden,
  or fade towards zero, and negative values can have a gradient of their own.
  Contrast alone never hides a value.
- Added a color bar beside the image, for the map on display or the background,
  with a marker at the crosshair's value.
- `radiomicviz view --image` now opens the Multi viewer on the named files,
  with every mask and label map and the first map on display. A file that
  cannot be shown stops the command, which names it. `--simple` opens the plain
  page of earlier versions.
- Contrast controls: a map sequence keeps its settings in a frame that has one
  value, and a file that scales its values by a negative number has its lowest
  value at the low end.
- Added keyboard shortcuts to the Multi viewer: arrows for slices and voxels,
  comma and full stop for frames, 1 to 3 for the view mode, H to hide the
  overlays while held, C for crosshairs, + and − for zoom, R to reset it, and ?
  for the list.
- In the Multi viewer, the wheel with Ctrl, or a pinch on a touchpad, zooms the
  slice under the pointer, and the slice stays zoomed while you move through it.
  The wheel with Shift, which zoomed before, moves five slices at a time.
- In the Multi viewer, the background's name and value now stand at the bottom
  left with the other layers' values, and the crosshair's RAS position above
  the R, A and S boxes. The lists of quantitative maps appear once there is a
  map to choose, a mask's Filled and Outline buttons share a line with Show
  layer, and the note about unspecified units has one line. Every image has
  "Spatial geometry information" in its panel, also the background and a second
  scan.
- Added "Save picture" to the Multi viewer: a PNG of the views at one, two or
  four times their size, with or without direction letters, crosshairs and the
  color bar.
- Added outlines for masks and segmentations. The slices show lines along the
  edges of the voxels and nothing inside, and the 3D view stays filled.
- Added one large view. A button in the corner of each pane, or F with the
  pointer on it, makes that pane fill the viewer. The same button, F or Escape
  brings all of them back.
- Added a play button for 4D images, with a choice of 2, 5 or 10 frames per second,
  and a curve of the stored values at the crosshair in all frames. A click in the
  curve goes to that frame.
- Added a radiological view to the Multi viewer: a switch that shows the
  patient's left on the right of the axial and coronal slices. The direction
  letters move with it.
- Added drag and drop: drop an image, masks, maps or a second scan on the window
  to open them. The viewer opens temporary copies, and deletes them when you
  clear the workspace or close it.
- Added a slice sheet to the Multi viewer: up to 60 slices on one page, each with
  its place in mm. The direction, the number of slices and the range are yours to
  choose. A click goes to a slice, and a double-click or F opens it.
- Added a cut through the 3D view of the Multi viewer, from left to right, back to
  front or bottom to top. A slider moves it, or it follows the crosshair. Either
  side can stay, and the overlays stay whole unless they are cut too.
- Added two scans side by side. "Compare with" shows a second scan in a viewer
  of its own, linked to the first by position, zoom and view mode, with its own
  contrast. Places are matched by RAS coordinates, without registration. A
  switch between the two gives each scan a crosshair of its own.
- Licensed RadiomicsViz under Apache 2.0. The package carries the license texts,
  including those of the bundled NiiVue code, and its metadata names them all.
- Moved the scientific producer, environments and extraction tests to the
  BrainMRIanalysis legacy archive. Only the viewer ships here.
- Kept the CLI migration notices. Old computation commands identify the
  archive and exit 2 without starting a job.
- Preserved direct volumes, published datasets, November manifests, results
  bundles, feature tables and recorded QC. The wheel now includes the
  [v1 results schema](contract/results-v1.schema.json). See [output formats](docs/output-formats.md).
- Decoupled installed viewer checks from scientific package builds.
- Supported Python 3.11 to 3.15 with NumPy 2 on Linux and Windows, in place of
  Python 3.10 with NumPy 1.26. Raised the Click floor to 8.1.3, the oldest
  that Flask 3.1 accepts.
- Kept the image area fixed when status notices appear. The workspace header
  reserves one notice line. Long warnings and errors show in full below it
  until folded. Information notices stay on one line, with the full text in
  the tooltip.
- Stopped late responses from replacing newer ones in the manifest viewer.
  Switching region, layer, filter or report quickly no longer mixes two
  regions' images, tables, integrity results or list rows. A region that
  cannot be loaded no longer disables the others, the image keeps its size
  after a tab change, and Ctrl, Cmd and Alt shortcuts stay with the browser.
- Fixed quick frame changes in large 4D sequences ending in "another frame is
  being sent". The page cancels frames it no longer needs, and the server
  stops decoding when the browser disconnects.
- Raised the limits for 4D sequences. A frame may hold 256 MiB instead of
  32 MiB, and a compressed file may expand to 8 GiB instead of 256 MiB. The
  viewer reads a compressed sequence once when it opens, which takes a few
  seconds per GiB. It then shows any frame without expanding all those before it.
- Kept the crosshair's RAS position when the background changes within one
  subject and session, if both images declare the same coordinate space.
  Otherwise the crosshair moves to the image center and a message says why.
- Kept a map that is still loading when a mask or frame changes, redrew the
  selected masks after a map fails to load, kept an ROI mask switched off
  after a refresh, and listed a reconnected image after a region change or
  during a refresh.
- Kept layer panels in place while frames and layers change, so opened details,
  keyboard focus and opacity drags survive. Keyboard focus also returns to the
  results controls after a region change or refresh.
- Disabled the controls that open a file dialog while one is already open, and
  removed None from the background list once a background is loaded.
- Fixed the displayed orientation of images whose spacing has more than four
  decimals (0.9999 instead of 1). Geometry now shows six decimals.
- An access token or cookie with non-ASCII characters gives 404 instead of 500.
- Gave all frames of a 4D sequence one display range, so a color means the same
  value in every frame. Without a saved range it is measured over the whole
  sequence, and the frame slider's tooltip labels it viewer-derived. A contrast
  set with the mouse now stays from frame to frame.
- Measured a map over its whole grid. Its lowest values were drawn as missing
  when they lay near the edge. A map without a background is empty where it has
  no value.
- Kept the frame when an overlay is inspected independently, and again when the
  inspection ends.
- Stopped files dropped on the page and NiiVue's hidden keys from changing the
  picture. The right mouse button still sets the contrast, a double-click
  restores it, and Reset zoom or Reset view undoes a pan.
- Read all members of a gzip file, and refused one whose data are damaged.
- Stopped layers from failing to load now and then with "Failed to fetch" on
  computers whose antivirus software inspects web traffic. The server now lets
  the browser close each connection, so the end of a large file is not lost.
- Asked for a reload when one of the page's scripts did not load. The page used
  to look right but did not react, for example to the File menu's buttons.
- Opened 3D files on Windows whose path has letters such as "ü". A path that is
  not valid Unicode is refused with a message instead of ending the viewer.
- Drew every NIfTI file, 3D or 4D, exactly where ITK places it. If its sform,
  qform and voxel size would put it elsewhere in the browser, it is refused with
  a message. Differences below a tenth of a voxel, and those that the rounding
  of the qform explains, are accepted.
- Fixed tilted volumes that hold only a qform, as older ITK versions saved them.
  Many were drawn without the tilt and in another place, often with left and
  right swapped, while their masks were in the right place.
- Listed a recorded file that cannot be read, for example because another
  program holds it, as unreadable instead of as an integrity mismatch.
- Fixed the manifest viewer's layers. A region opens at its centroid and shows
  only its own mask label. The chosen images, maps and ranges stay from region
  to region, layers keep their order, and a layer that cannot be shown says why
  without holding up the others.
- Drew the values at and below Min in the lowest color in the manifest viewer.
  They were invisible. "Hide values below min" now only hides values. The
  habitat legend lists only labels that exist.
- Completed the manifest viewer's lists. The QC list can show every row, a
  status filter alone finds its regions, the integrity check covers every file,
  and the cohort chart follows the selected region.
- Replaced only whole identifiers in blind mode, also inside file names, so
  ordinary words and measured numbers stay. Blind mode also no longer sends
  file names with the volumes, checks the diagnostics of a region, and never
  uses a recorded name as an alias. Both viewers hide more kinds of path.
- Named the file in an error about a file that cannot be added, and the way out
  when a frame lies too far into a compressed file.
- Accepted positions on an image's edge in Go to RAS.
- Rounded readouts of single-precision data to seven digits.
- Reset the controls together with the picture after Back or a reload.
- Gave the workspace's readout more room in windows up to 900 px wide.
- Fixed the contrast box of the right mouse button for files whose voxels do not
  run from left to right, back to front and bottom to top. It measured another
  part of the image, often the mirrored one, and in tilted scans also voxels
  beside the box. The range is now that of all voxels that the box touches.
- Showed the stored values of a NIfTI file whose header has an intercept but no
  slope, as the NIfTI standard says. The intercept was added to the value under
  the image, while the curve at the crosshair left it out. In the manifest viewer
  it was also added to a mask's labels, so the region had no center.

## 0.4.0 development

- Split installation into the `radiomicsviz` viewer and `radiomics-compute`
  distributions. The viewer keeps the `radiomicviz` command and November
  manifest API. Scientific commands and imports use `radiomics-compute` and
  `radiomics_compute`.
- The viewer opens ordinary volumes, browses 4D frames, and reads portable
  results bundles. Bundles verify source bytes, track recorded measurements,
  and preserve partial results with availability diagnostics.
- Added installed-wheel checks for installation order, independent removal,
  and upgrading a November monolith.

## 0.3.0.dev0 (unreleased)

This version starts a ground-up rewrite. It is not compatible with the 0.1 series.

### Added

- Project schema version 2 separates lesion analysis from named-region analysis.
  `regions.analysis_type: lesion` retains separated, labeled-map and connected-component
  lesion inputs; `regions.analysis_type: region` accepts a name-to-binary-mask dictionary
  for multiple anatomical or other ROIs. Schema version 1 remains readable.
- `radiomicviz view`, a read-only browser dashboard (optional `viewer` extra: Flask) with
  a vendored NiiVue 0.69.0 bundle. It shows images, masks, voxelwise maps, habitat masks,
  feature tables, cohort context, QC and provenance for any partial or complete output
  tree, binds to localhost with a secret launch token, and never writes to the data or output
  folders.
- `radiomicviz habitat-features`, reproducing the reference final analysis step with the
  unchanged whole-ROI preset on every non-empty fixed, adaptive and geometric habitat
  label for T1 and FLAIR. The stage uses authenticated full-source-grid masks, retains
  expected small-zone skips, resumes by region/method/modality, and writes a normalized
  cohort table plus six reference-schema method-by-modality tables.
- `radiomicviz habitat-features --summarize` for report-only cohort, status, voxel-count,
  feature-completeness and subject/session summaries.
- Expected final-stage handling for habitat zones below the ROI minimum or spanning fewer
  than two dimensions. These zones are still attempted; a PyRadiomics rejection retains
  the row and warning without failing the complete run.
- Independent NIfTI integrity and finite-value validation with SHA-256 input/output
  fingerprints. Truncated images, NaN/Inf intensities and vector inputs now stop at the
  manifest with concise diagnostics instead of reaching extraction.
- Resumable QC skips for one-dimensional regions and constant/non-finite ROI intensity
  ranges, plus full-source-grid companion masks for every habitat labeling.
- Small process-pool tasks and dead-worker recovery for whole and voxelwise extraction;
  completed units are preserved and invocation reports are still written after a worker
  exits unexpectedly.

- `radiomicviz whole --summarize` and `radiomicviz voxelwise --summarize` for derived,
  report-only exploratory analysis. Whole-region reports include per-modality descriptive
  statistics and missingness for every scalar feature; voxelwise reports include finite-map
  coverage from authenticated completion records. Both produce Markdown, JSON and CSV
  outputs without rerunning extraction or modifying radiomics results.
- `radiomicviz habitats --summarize` for report-only exploratory analysis of completed
  habitat runs. It writes Markdown, JSON and CSV summaries of cohort coverage, method
  status, adaptive k choices, habitat/cluster-size distributions, subject/session
  coverage and selected-feature frequencies without rerunning clustering or modifying
  habitat masks.
- Reference habitat clustering from paired T1 and FLAIR voxelwise maps. The package
  preserves the validated lesion-local median/IQR representation, joint Spearman
  redundancy filtering, modality block weighting, fixed k=2 primary analysis, adaptive
  k=1..3 sensitivity analysis, physical-distance label canonicalization and 1 mm
  geometric comparator. Outputs are atomic and resumable per region, with three uint8
  masks, seven method-zone index rows, detailed representation QC and authenticated
  provenance. Regions with unavailable upstream maps at or below 10 voxels are explicit
  skips; 11–49 voxel regions retain the reference fallback behavior.

- A package-wide 10-voxel minimum lesion size. Combined-mask materialization excludes
  smaller labels/components while preserving their details in provenance, and
  whole-region extraction independently records smaller externally supplied masks as
  resumable skips rather than PyRadiomics failures.
- Reference 32-bin voxelwise radiomics using the authenticated validation parameter file,
  manifest-driven region/modality units, 92 float64 NRRD feature maps, exact map-schema
  validation, concurrent local execution, per-unit resume and replacement, QC, errors and
  provenance. Because PyRadiomics requires an ROI strictly larger than its configured
  `minimumROISize`, regions with 10 or fewer voxels are retained as explicit, resumable
  voxelwise skips rather than failing the invocation or silently disappearing.
- Targeted handling of the known PyRadiomics voxelwise
  `original_glcm_JointAverage` all-nonfinite result: the map is retained with a concise QC
  warning instead of discarding the other 91 valid maps. New completion records include
  per-map finite-voxel counts. Completion records from before output fingerprints were
  introduced must be recomputed once with `--force`.
- Exact-message logging filters for the expected PyRadiomics fixed-bin-count advisory and
  symmetric-GLCM redundancy advisory. All other PyRadiomics and Python warnings remain
  visible.
- Reference 32-bin whole-region radiomics with an immutable PyRadiomics preset,
  minimal built-in protocol, concurrent local execution, per-unit resume and
  replacement, cohort exports, QC, errors and provenance.
- A pinned analysis environment, `environment.yml`.
- Distribution `radiomicsviz` with the import package and command `radiomicviz`.
- `radiomicviz --version` and `radiomicviz --help`.
- `radiomicviz project init`, which writes a commented `project.yaml` template. An
  existing file is never overwritten in place: the command refuses unless `--force` is
  given, and then renames the existing file to `<name>.bak-<timestamp>` first.
- Strict loader `radiomicviz.config.load_project_config`. It rejects unknown keys,
  missing keys, wrong
  types, duplicate keys and inconsistent settings, and reports every problem with its
  dotted key path.
- Deterministic discovery of subjects, sessions, modalities and separate binary region
  masks from `project.yaml`.
- Optional lesion materialization from either an integer-labeled map or a combined
  binary mask with explicitly configured 6- or 26-connectivity. Source masks remain
  read-only; verified binary outputs carry per-session completion and provenance records.
- Connected-component materialization numbers lesions by descending voxel count, so the
  largest component is `lesion_001`, with stable source order as the tie-breaker.
- Manifest validation of materialized-mask hashes and source hashes, preventing stale
  lesion splits from entering radiomics extraction.
- A canonical manifest whose `image_path` points directly to an analysis-ready image.
- Minimal geometry, spacing, mask and overlap checks with a preview-first
  `radiomicviz manifest` command.
- Concise manifest QC, errors, run metadata and logging artifacts. Each `--write` renames
  the previous artifacts with a `.bak-<timestamp>` suffix; there is no `--force` option.
- NumPy and SimpleITK runtime dependencies required by input validation.
- A direct-input contract: users supply final, co-registered images and masks. Image
  preparation is intentionally outside the package; only transformations configured in
  the PyRadiomics parameter preset occur during feature extraction.
- A concise README quick start from `project init` through habitat-zone radiomics and
  summaries, plus a separate methods and output-schema reference.
- Progress messages on stderr for every compute stage: one
  start line, then one line per subject/session. Stdout summaries are unchanged; the
  library entry points accept an optional `progress` callback.
- A manual, step-by-step conda installation procedure in the README and, in
  `INSTALLATION_DETAILS.md`, requirements, verification, troubleshooting and accurate
  pip-only/development guidance for the capabilities currently shipped by the package.
- Conda-managed SimpleITK 2.5.5, avoiding pip replacement failures when a cluster's conda
  configuration supplies the legacy distutils-installed SimpleITK 2.2.1 package.
- The `editables` build helper required by Hatchling when RadiomicsViz is installed in
  editable mode without build isolation.
