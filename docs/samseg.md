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

The installed-wheel regression and focused default-publication acceptance
commands, run from the checkout with the same environment, were

```bash
python -I -m pytest -q -ra -p no:cacheprovider \
  tests/test_{samseg,cli,config,habitat_features,habitats,lesions,manifest,package,protocol,pyradiomics_logging,voxelwise,whole}.py
fixture_root="$(mktemp -d)"
python -I tests/acceptance/compute_paths.py \
  "$RADIOMICS_COMPUTE_ACCEPTANCE" "$fixture_root/focused" --default-publication-only
```

The regression run passed 173 tests with three SimpleITK SWIG deprecation
warnings. The focused acceptance verified the image and mask fingerprints
on four manifest rows and confirmed that two selected T1 files block
manifest creation.

## Real Ubuntu/WSL pilot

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
