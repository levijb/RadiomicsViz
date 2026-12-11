# Study-wide image and ROI mask paths

Set the paths once in `project.yaml`. Compute discovers subjects and visits under
`data_root` and resolves the configured T1, FLAIR, and named ROI patterns for each
visit. Point the image patterns to the final analysis-ready volumes. A publication
directory can serve as `data_root` when it contains volumes already prepared for
radiomics, on the same physical grid as their masks. The default and BIDS
examples assume these volumes retain the publisher's filenames. Publication
selects and copies scans. Complete your study's preprocessing before running
Compute. For a separate preprocessing tree, set `data_root` to that tree and set
the discovery and image patterns to its directory and filename conventions.

Without `mask_root`, mask patterns are relative to `data_root`. Set `mask_root` for a
segmentation tree with its own folder and file names. Relative roots are based on
the location of `project.yaml`. Keep `output_root` and exported bundles outside both
input roots.

The examples use the synthetic study from [the installed-wheel acceptance test](../tests/acceptance/compute_paths.py).
In each case, `project.yaml` is in a folder beside `images/` and the optional
`segmentations/` folder. The generated results go to `output/` beside those folders.

## A. Default publication with masks beside scans

Use B below without `mask_root` and set the `tumor` pattern to
`'Subjects/{subject}/{session}/tumor.nii.gz'`.

## B. Default publication with a separate segmentation root

MRI DICOM Pipeline publishes selected T1 and FLAIR with filenames of the form
`<subject>_<visit>_<role>_<token>.nii.gz`. Use the directory containing
`Subjects/` as `data_root`. The `*` after the role matches the acquisition token,
which is a 16-character lowercase hexadecimal identifier and varies by scan.
The patterns search the selected `T1/` and `FLAIR/` directories, so scans in
`OTHER/` are outside the match. Each pattern must find exactly one image per visit.

```yaml
schema_version: 2
data_root: ../images
mask_root: ../segmentations
output_root: ../output
subjects:
  discovery_pattern: 'Subjects/*'
  id_regex: '^(?P<subject>S[0-9]+)$'
sessions:
  mode: discovered
  default_session_id: null
  discovery_pattern: '20*'
  id_regex: '^(?P<session>[0-9]{8})$'
modalities:
  T1:
    image_pattern: 'Subjects/{subject}/{session}/T1/{subject}_{session}_T1_*.nii.gz'
  FLAIR:
    image_pattern: 'Subjects/{subject}/{session}/FLAIR/{subject}_{session}_FLAIR_*.nii.gz'
regions:
  analysis_type: region
  region_masks:
    tumor: '{subject_id}/{session_id}/tumor.nii.gz'
space_id: native
allow_nonreference_spacing: false
```

For `S001/20261201`, these patterns match filenames such as
`Subjects/S001/20261201/T1/S001_20261201_T1_3caaa9ae5d52b263.nii.gz` and
`Subjects/S001/20261201/FLAIR/S001_20261201_FLAIR_f92dc49ea062ac33.nii.gz` under
`data_root`. The mask is `S001/20261201/tumor.nii.gz` under `mask_root`.

## C. BIDS publication with masks beside scans

Use D below, remove `mask_root`, and set the `tumor` pattern to
`'{subject}/{session}/anat/tumor.nii.gz'`.

## D. BIDS publication with a separate segmentation root

```yaml
schema_version: 2
data_root: ../images
mask_root: ../segmentations
output_root: ../output
subjects:
  discovery_pattern: 'sub-*'
  id_regex: '^sub-(?P<subject>S[0-9]+)$'
sessions:
  mode: discovered
  default_session_id: null
  discovery_pattern: 'ses-*'
  id_regex: '^ses-(?P<session>[0-9]{8})$'
modalities:
  T1:
    image_pattern: '{subject}/{session}/anat/{subject}_{session}_T1w.nii.gz'
  FLAIR:
    image_pattern: '{subject}/{session}/anat/{subject}_{session}_FLAIR.nii.gz'
regions:
  analysis_type: region
  region_masks:
    tumor: '{subject_id}/{session_id}/tumor.nii.gz'
space_id: native
allow_nonreference_spacing: false
```

For visit `S001/20261201`, the discovered folder names are `sub-S001` and
`ses-20261201`. `{subject}` and `{session}` retain those prefixes, so the T1 pattern
finds `sub-S001/ses-20261201/anat/sub-S001_ses-20261201_T1w.nii.gz` under `data_root`.
The regex groups capture `S001` and `20261201`, so `{subject_id}` and `{session_id}`
find `S001/20261201/tumor.nii.gz` under `mask_root`.
These BIDS patterns match the publisher's standard single-acquisition names.
If the selected publication uses an additional entity such as `run-01`, adapt
the image pattern to the intended file.

## Analysis-ready preprocessing tree

For scans stored under `cohort/patient-S001/timepoint-20261201/aligned/`, the
preprocessing fixture uses these replacements in D and keeps its mask pattern.

```yaml
subjects:
  discovery_pattern: 'cohort/patient-*'
  id_regex: '^patient-(?P<subject>S[0-9]+)$'
sessions:
  mode: discovered
  default_session_id: null
  discovery_pattern: 'timepoint-*'
  id_regex: '^timepoint-(?P<session>[0-9]{8})$'
modalities:
  T1:
    image_pattern: 'cohort/{subject}/{session}/aligned/N4_T1.nii.gz'
  FLAIR:
    image_pattern: 'cohort/{subject}/{session}/aligned/N4_FLAIR.nii.gz'
```

## Validate and run

Run `radiomics-compute manifest --project path/to/project.yaml` to preview which
cases pass. Each image and named mask pattern must match exactly one file per
discovered visit. The manifest identifies the affected case when a file is missing,
when several files match, or when the mask and image occupy different physical grids.
After a successful preview, repeat with `--write` and pass the manifest to `whole`,
`voxelwise`, and `export`. Export includes the original ROI mask bytes and verifies
them against the recorded fingerprint.
