# Standalone SAMSEG for one visit

`radiomics-compute segment samseg` generates named binary masks for one visit.
It uses the optional FreeSurfer SAMSEG 0.4a0 wheel and writes a separate Compute
project that measures exactly the images and masks retained by that run.

## Install the backend

In x86-64 Ubuntu or Ubuntu on WSL, use Python 3.10 and glibc 2.28 or later.
Install Compute using the [existing Compute instructions](../INSTALLATION_DETAILS.md#install-compute).
Create a second Python environment for the [published SAMSEG wheel](https://pypi.org/project/samseg/0.4a0/#files).
`surfa` is distributed as a source package. Let pip build it when resolving
dependencies. Keep the two environments separate.

```bash
python3.10 -m venv "$HOME/.venvs/samseg-0.4a0"
samseg_env="$HOME/.venvs/samseg-0.4a0"
wheel_dir="$(mktemp -d)"
"$samseg_env/bin/python" -m pip download --no-deps --only-binary=:all: \
  --dest "$wheel_dir" 'samseg==0.4a0'
wheel="$wheel_dir/samseg-0.4a0-cp310-cp310-manylinux_2_28_x86_64.whl"
sha256sum "$wheel"
"$samseg_env/bin/python" -m pip install 'numpy==1.26.4' "$wheel"
"$samseg_env/bin/python" -m pip check
```

The Linux CPython 3.10 wheel SHA-256 is
`0f81f29548a9f44313a36b2b8a6f748d6e87b4bbddc5aaa7dbf517a66e5aa263`.
Installing from the wheel file also lets pip record its archive hash.
For lesion mode, add TensorFlow CPU to this environment.

```bash
"$samseg_env/bin/python" -m pip install 'tensorflow-cpu==2.15.1'
"$samseg_env/bin/python" -m pip check
```

From Compute's environment, pass the backend's pip-installed executable with
`--backend "$samseg_env/bin/run_samseg"`. The default looks for `run_samseg`
on `PATH`. The command preflights the selected executable's interpreter,
wheel, native GEMS extension and packaged atlas. Lesion mode also reads the
packaged priors, TensorFlow v1 graph, and VAE checkpoint.

## Select the visit and run SAMSEG

Start with a [Compute study project](compute-input-paths.md) that discovers your
subject and visit. The input project needs a valid `regions` section, and its
masks can be absent. The command uses the captured subject and session IDs.
Configured patterns must identify a unique image for each included role.
For a separate selection, pass `--t1` or `--flair` with the exact file path.
You can pass a trusted MRI DICOM Pipeline `selection.json` or `.selection.json`
with `--publication-record` to resolve a configured ambiguity. The record
must be in the configured visit folder and identify the same subject and visit.
It must select one candidate for the role and match the candidate's published
location and SHA-256. The command lists the candidates if ambiguity remains.

```bash
radiomics-compute segment samseg --project /private/study/project.yaml \
  --subject S001 --visit V01 --mode t1 \
  --backend "$samseg_env/bin/run_samseg" \
  --roi left-thalamus=Left-Thalamus --roi right-thalamus=49
```

For paired anatomy, use the following command after confirming anatomical
alignment. A shared header establishes a common grid. Confirm co-registration
using the actual images and retain any registration record. If you have it,
pass that JSON file with `--registration-record`. Use
`--mode t1 --measure-flair --aligned` when segmenting only T1 and measuring
the resulting mask on both aligned images. Set `allow_nonreference_spacing: true`
in the input project if the approved analysis grid differs from Compute's 1 mm
reference spacing.

A Compute registration record can be the `registration` object from
`samseg.json` or the complete receipt containing it. The command checks
`sha256.fixed_t1` and `sha256.registered_flair` against the selected files
before backend preflight or reuse. A copy at a new path qualifies if its
bytes match. The `sha256.moving_flair` field identifies the original FLAIR
acquisition. All three image digests are required. Compute identifies its
records by their explicit type or by legacy fields such as the rigid
method, fixed-grid coverage, or a registration image hash key. An unrelated
`sha256` field, such as a QC-document checksum, is valid in a free-form
JSON operator note. New receipts report `hash_verified` or `operator_statement`
in `registration_record_verification`. Reuse keeps existing receipts intact.

```bash
radiomics-compute segment samseg --project /private/study/project.yaml \
  --subject S001 --visit V01 --mode t1-flair --aligned \
  --backend "$samseg_env/bin/run_samseg" \
  --roi left-thalamus=10
```

For paired lesions, append `--lesion --roi lesions=99`. The paired modes pass
T1 first and FLAIR second, separate the pallidum class, and leave backend
inter-image co-registration disabled. Lesion mode uses mask pattern `0 1`
and seed `12345` unless you set `--seed`.

## Opt-in rigid FLAIR-to-T1 registration

For an unaligned same-visit pair, use `--coregister` with `--mode t1-flair`.
Use `--aligned` for a previously reviewed aligned pair. The two flags are
mutually exclusive. Both modes also accept `--lesion`.

```bash
radiomics-compute segment samseg --project /private/study/project.yaml \
  --subject S001 --visit V01 --mode t1-flair --coregister \
  --backend "$samseg_env/bin/run_samseg" --roi left-thalamus=10
```

SimpleITK estimates a six-parameter rigid transform using multiresolution
Mattes mutual information, starting from physical identity. It resamples
FLAIR onto the exact unchanged T1 grid once with linear interpolation and
float32 output. `registration/t1-to-flair.tfm` maps fixed T1 physical points
to the original moving FLAIR in LPS millimeters, the direction required
for resampling. Use its inverse to map FLAIR landmarks to T1. [SimpleITK registration overview](https://simpleitk.readthedocs.io/en/main/registrationOverview.html)

The run keeps the original FLAIR separately under
`registration/original-flair/`. Both SAMSEG and the extraction project use
the registered FLAIR under `images/`. The acquisition stem remains intact.
The run identity includes the registration configuration and software
versions. The receipt also records the transform, settings, original
and registered image hashes, and coverage. Registration requires at least
60% T1 field-of-view coverage before and after fitting, and all voxels in
each extractable ROI must be covered by the original FLAIR acquisition.
Review anatomical alignment on the source and registered images before
interpreting the results.

## Use the generated one-visit project

Keep the source images, output root, and logs outside Git. By default the
parent of the SAMSEG runs is `output_root/samseg` from the input project.
Use `--output-root` to set a different SAMSEG parent. The parent and run
directory must be outside both the resolved image and mask roots.
A run lives at `<parent>/<subject>/<visit>/<digest>/<readable-name>`.
The run keeps the original image basenames on verified copies, `seg.mgz`,
each uint8 binary NIfTI, the execution log, and the fingerprinted
`samseg.json` receipt. The receipt records the selected paths, staged paths,
arguments, geometry in LPS coordinates, backend and atlas identities,
label mappings, voxel counts, and output fingerprints.

SAMSEG writes the native label array on the first input's voxel lattice.
The MGZ writer can introduce small affine differences when encoding that
grid. Mask export requires matching shapes, a maximum physical corner
drift of 0.01 mm, and a maximum displacement of 0.01 voxel along any
axis. Rejection reports the shapes or the measured drift and displacement.
Passing grids use the exact T1 affine without interpolation. The native
integer labels remain in `seg.mgz`. The same grid limits apply before reuse,
and Compute still checks each generated mask with its usual tolerances.

Use the extraction project printed by the command. The roots in this
[generated project example](samseg-project.example.yaml) are relative to that
specific run directory. The exact filenames and one-visit discovery keep each
project tied to its run. An identical invocation verifies the existing
result's fingerprints before reuse. Changed images, backend identities, or
label mappings get their own run directory.

Every requested atlas label keeps its mask, SHA-256, label ID, and voxel
count in the run. The extraction project includes ROIs with at least 10
voxels, so an empty lesion mask does not block measurements of other ROIs.
When no ROI meets the threshold, SAMSEG retains the segmentation and masks
and reports **No ROIs to extract**. A new run in this case has no extraction
project. When reusing an older mixed run, SAMSEG verifies the original files
and prints a filtered `project.extractable.yaml` alongside them. Use that path
for the next manifest. Compute applies its usual validation to each project.

```bash
# Set run and extraction_project to the paths printed by SAMSEG.
radiomics-compute manifest --project "$extraction_project" --write
radiomics-compute whole --manifest "$run/extraction/manifest/regions_manifest.csv"
```

For an explicitly approved non-reference run, pass `--allow-nonreference`
to `whole`.

## Acceptance commands

Run the synthetic suite from a shell with the installed candidate Compute
wheel and pytest in the same Python 3.10 environment. Build the wheel from
the checkout with `python -m hatchling build -t wheel` inside `compute/` and
install it from `compute/dist/` using the usual Compute environment.

```bash
export RADIOMICS_COMPUTE_ACCEPTANCE="$(command -v radiomics-compute)"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=1
python -I -m pytest -q -ra -p no:cacheprovider tests/test_samseg.py
```

The synthetic backend supplies an integer MGZ with a known oblique affine.
The suite checks selection and provenance, all three output names, shifted
origins, empty and unknown labels, interrupted and concurrent publication,
and extraction fingerprints. It runs the installed `manifest` and `whole`
commands on T1 and FLAIR and independently calculates the means from the
known ROI voxels. The mixed fixture retains thalamus label 10 (80 voxels)
and lesion label 99 (zero voxels). New and reused older projects produced
only thalamus rows, with matching expected and measured Means of 4429 for
T1 and 4529 for FLAIR. The suite also verifies all-empty runs and confirms
that an output path equal to or nested under either input root leaves both
input trees unchanged. An external output path succeeds.

The rigid fixture uses two contrast models and known translation and rotation.
Its maximum landmark error fell from 5.219 mm to 1.064 mm with matching
headers, and to 1.059 mm with different grids. Both meet the 1.25 mm test
tolerance. The T1 hash stayed unchanged. The registered FLAIR hash passed
to the backend matched the extraction manifest and the independent ROI Mean
matched `whole` at 31.9875713878. Disjoint input fields of view, an extractable
ROI extending beyond the FLAIR field of view, and a changed saved transform
all prevented an accepted result.
The mask conversion checks accept 0.001 mm of MGZ encoding drift and
reject a 0.25 mm origin shift, a shape mismatch, and a displacement that
exceeds 0.01 voxel despite passing the physical limit. A rotated-grid
fixture passes Compute's per-component check and exceeds the exporter
limit with about 0.0225 mm of corner drift. The exporter rejects it on
both fresh publication and reuse of a prior result.

The installed CLI reproduction used real registration with a synthetic
backend that supplies known labels. After changing one voxel in the
registered FLAIR with its grid unchanged, the earlier wheel accepted
`--aligned --registration-record` and published the mismatch. The corrected
wheel rejected that same invocation before backend execution, leaving the
existing result and its files unchanged. The matching result was reused.
The regressions cover an edit to either image, byte-identical relocation,
and incomplete machine records and operator notes.

For the installed-CLI reproduction, `old_compute` and `compute` are the
earlier and corrected launchers, `python` is the Compute environment's
interpreter, and `fixture_backend` emits synthetic labels on the T1 grid.
Run from the synthetic `case01` workspace that contains `project.yaml`.

```bash
base=(segment samseg --project project.yaml --subject case01 --visit visit01
      --mode t1-flair --backend "$fixture_backend" --roi thalamus=10)
"$old_compute" "${base[@]}" --coregister --output-root registered
"$python" - <<'PY'
import json
from pathlib import Path
from shutil import copyfile

receipt, = Path("registered").rglob("samseg.json")
registration = json.loads(receipt.read_text())["registration"]
Path("registration.json").write_text(json.dumps(registration))
copyfile(receipt.parent / registration["files"]["registered_flair"], "selected-flair.nii.gz")
PY
aligned=(--aligned --flair "$PWD/selected-flair.nii.gz"
         --registration-record registration.json --output-root aligned)
"$old_compute" "${base[@]}" "${aligned[@]}"
"$python" - <<'PY'
import nibabel as nib
import numpy as np

path = "selected-flair.nii.gz"
source = nib.load(path)
voxels = np.asarray(source.dataobj).copy()
voxels[26, 28, 24] += 5
nib.save(nib.Nifti1Image(voxels, source.affine, source.header.copy()), path)
PY
"$old_compute" "${base[@]}" "${aligned[@]}"  # Reproduces the stale publication.
"$compute" "${base[@]}" "${aligned[@]}"      # Exits 1 with a FLAIR SHA-256 mismatch.
```

The installed-wheel regression and focused default-publication acceptance
commands, run from the checkout with the same environment, were

```bash
python -I -m pytest -sq -ra -p no:cacheprovider \
  tests/test_{samseg,cli,config,habitat_features,habitats,lesions,manifest,package,protocol,pyradiomics_logging,voxelwise,whole}.py
fixture_root="$(mktemp -d)"
python -I tests/acceptance/compute_paths.py \
  "$RADIOMICS_COMPUTE_ACCEPTANCE" "$fixture_root/focused" --default-publication-only
```

The regression run passed 186 tests with three SimpleITK SWIG deprecation
warnings. The focused acceptance verified the image and mask fingerprints
on four manifest rows and confirmed that two selected T1 files block
manifest creation.

## Initial Ubuntu/WSL pilot

The private pilot project used alias `pilot-01` and visit `visit-01`. From
that project directory, the commands were

```bash
export ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=4 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=4
"$compute" segment samseg --project project.yaml --subject pilot-01 --visit visit-01 \
  --mode t1 --backend "$backend" --roi left-thalamus=Left-Thalamus --threads 4
export OMP_NUM_THREADS=1 ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=1
"$compute" manifest --project "$run/project.yaml" --write
"$compute" whole --manifest "$run/extraction/manifest/regions_manifest.csv"
```

`$compute` and `$backend` are the launchers in the private Compute and SAMSEG
environments. `$run` is the run directory emitted by `segment samseg`.

| Mode | Real pilot outcome |
| --- | --- |
| T1-only anatomy | Completed in 194.5 s with four threads. Repeating the command with the final wheel verified and reused the result. |
| Paired anatomy | Unverified. No pre-aligned pair was established in the source tree. Two unique pairs on other visits had matching headers and showed estimated residual translations of 1.12 mm and 1.39 mm in an alignment check. |
| Paired lesions | Unverified on MRI for the same alignment reason. TensorFlow CPU 2.15.1, lesion priors and the VAE graph and checkpoint passed preflight. |

The T1 source and private copy had identical SHA-256 hashes. Compute verified
the T1 and mask on a 256 × 210 × 256 grid at 1 mm isotropic spacing, with
matching origins and directions. The three-plane T1 overlay showed the left
thalamus beside the lateral and third ventricles. The ROI contained 6,779
voxels. Compute and independent voxel indexing each gave a Mean of
`1429.0995722082903`. The manifest image and mask fingerprints matched the
verified inputs. Dependency versions and the hashes of `seg.mgz`, the mask,
the manifest, and the result table are in the private pilot records.

## Rigid-registration Ubuntu/WSL pilot

For `pilot-02`, the T1 and FLAIR source headers matched on a
296 × 512 × 512 grid at approximately 0.50 × 0.49 × 0.49 mm spacing.
The private copies matched their source hashes. Rigid registration took
34.5 s with SimpleITK 2.5.5. The transform moved the T1 center by 0.31 mm
and the registered FLAIR covered 99.48% of the T1 field of view.

The saved before/after overlays were reviewed in three planes. The frontal
horns and third ventricle in the coronal and axial views, the ventricular
body in the sagittal view, and the visible cortical margins and sulci
showed adequate alignment for the pilot. The scans, overlays, and
registration files are in the private WSL work directory.

WSL killed the paired anatomy process when it exhausted memory on this
submillimeter grid. The lesion attempt was stopped when the paired checks
moved to a smaller visit.

For `pilot-03`, the fixed T1 was 256 × 256 × 192 at 1 mm isotropic spacing.
The native FLAIR volume was 256 × 256 × 60 at 1 × 1 × 3 mm. Both private
copies matched the source SHA-256s. Registration took 4.4 s and the
registered FLAIR covered 93.17% of the T1 field of view. The saved overlays
showed adequate alignment of the ventricular body and horns and cortical
contours in sagittal, coronal, and axial views.

The registration function was run on the private copies before SAMSEG so
the overlays could be reviewed first. Both `pilot-03` commands used
`--aligned` and `--registration-record` with the same reviewed registered
FLAIR. This kept the input bytes and transform fixed across the comparison.

Paired anatomy completed in 571.1 s with eight backend threads. The registered
FLAIR covered all 6,226 left-thalamus voxels. The manifest image fingerprint
matched the registered file used by SAMSEG. Compute `whole` and independent
voxel indexing both measured a FLAIR Mean of `417.1562769099749`.

Paired lesion SAMSEG completed and wrote its native segmentation. The
original wrapper stopped at mask-grid validation because MGZ encoding
introduced 0.0010 mm of corner drift. The native segmentation was retained
from the fingerprinted lesion staging directory, then processed with the
corrected mask export and installed `manifest` and `whole` commands. The
registered FLAIR covered all 6,243 left-thalamus voxels and all 11,181 lesion
voxels. The left-thalamus FLAIR Mean was `417.4423628731758` by both Compute
and independent voxel indexing. Both modes and both extraction manifests
used the same T1 and registered FLAIR SHA-256s.

### Final installed coregistration and lesion command

This follow-up uses the original private copies for `pilot-03` in a fresh
output directory alongside the earlier artifacts. The tested Compute wheel
`radiomics_compute-0.4.0.dev0-py3-none-any.whl` has SHA-256
`60c858a17160be13a77848b26e7e20f51c83448e904f740fbed9925ed4ba58d7`.

Set `repo` to the checkout, `ref` to the validated Compute base environment's
Python 3.10, `pilot` to the private visit workspace, and `backend` to the
separate SAMSEG launcher's path. The build and install commands were

```bash
umask 077
work="$(mktemp -d "$pilot/e2e-final.XXXXXX")"
"$ref" -m venv --system-site-packages "$work/env"
python="$work/env/bin/python"
compute="$work/env/bin/radiomics-compute"
(cd "$repo/compute" && "$python" -m hatchling build -t wheel -d "$work/wheels")
wheel="$work/wheels/radiomics_compute-0.4.0.dev0-py3-none-any.whl"
sha256sum "$wheel"
"$python" -m pip --disable-pip-version-check install --no-deps --ignore-installed "$wheel"
"$python" -m pip check
```

Set `t1` and `flair` to the original verified private copies from the pilot
copy record. The same invocation was used for publication and reuse.

```bash
cd "$work"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=8 ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=4
export TF_NUM_INTEROP_THREADS=2 TF_NUM_INTRAOP_THREADS=4 PYTHONDONTWRITEBYTECODE=1
cmd=("$compute" segment samseg --project "$pilot/project.yaml" --subject pilot-03 --visit visit-01
     --mode t1-flair --coregister --lesion --t1 "$t1" --flair "$flair" --backend "$backend"
     --roi left-thalamus=Left-Thalamus --roi lesions=99 --threads 8 --output-root "$work/runs")
"${cmd[@]}" > segment.log 2>&1
project="$(sed -n 's/^Extraction project: //p' segment.log)"
run="$(dirname "$project")"
export OMP_NUM_THREADS=1 ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=2
"$compute" manifest --project "$project" --write > manifest.log 2>&1
"$compute" whole --manifest "$run/extraction/manifest/regions_manifest.csv" > whole.log 2>&1
export OMP_NUM_THREADS=8 ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=4
"${cmd[@]}" > reuse.log 2>&1
```

The installed command registered FLAIR, ran paired lesion SAMSEG, and
published its own result. The SAMSEG backend took 1,759.0 s. The registered
FLAIR covered 93.17% of the T1 field of view. The largest native MGZ corner
drift was 0.001006 mm and the largest displacement on any axis was 0.000817
voxel. The exporter wrote the masks on the exact T1 grid and retained the
native integer `seg.mgz`.

| FLAIR ROI | Covered voxels | Compute Mean | Independent voxel Mean |
| --- | ---: | ---: | ---: |
| Left thalamus (label 10) | 6,254 of 6,254 | 417.37095567430595 | 417.37095567430595 |
| Lesions (label 99) | 11,055 of 11,055 | 553.4250963311991 | 553.4250963311991 |

SHA-256 from the FLAIR file passed to the live SAMSEG process matched the
registration receipt, the retained registered volume, and both FLAIR
manifest rows. The original private T1 and FLAIR bytes matched their copy
records. The second SAMSEG invocation reported reuse of the same completed
result. Its receipt and extraction manifest stayed byte-identical, and the
fresh output root held a single run.

### Milestone closure wheel

The closure build of `radiomics_compute-0.4.0.dev0-py3-none-any.whl` has
SHA-256 `749f3e8494cb63a03d4cd09b2b033e40414b9fd4e612eda8b4cce5070685b816`.
The completed `pilot-03` MRI run and its published results use the pilot
wheel recorded in the preceding section.

The installed closure wheel passed 189 Compute tests with three SimpleITK
SWIG deprecation warnings, and the focused default-publication acceptance
passed. The QC-document checksum cases retain `operator_statement`
provenance for both a plain checksum and a mapping keyed by document name.
The suite also checks that incomplete Compute records and same-grid edits
to either registered input still fail.
