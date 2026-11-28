# Installation details

Choose the read-only `radiomicsviz` viewer to open ordinary volumes, exported
bundles, or November manifests. Choose `radiomics-compute` to extract features,
compute habitats, and export bundles. The viewer runs on Windows and Linux
with Python 3.10. Reference computation targets Linux x86-64, including Ubuntu
under WSL 2. Both packages are available as private wheels or from a local
split checkout.

## Install the viewer

Create a Python 3.10 environment. On Linux, activate it and choose one install
command. Use the actual path for a private wheel. Run the checkout command from
the split repository root.

```bash
python3.10 -m venv ~/radiomics-viewer
source ~/radiomics-viewer/bin/activate

# Private wheel
python -m pip install "/path/to/radiomicsviz-0.4.0.dev5-py3-none-any.whl"
# Or local split checkout
python -m pip install .

python -m pip check
python -m radiomicviz --version
```

On Windows PowerShell, you can use the environment's interpreter directly.
Choose one install command as above.

```powershell
py -3.10 -m venv "$env:LOCALAPPDATA\radiomics-viewer"
$viewerPython = Join-Path $env:LOCALAPPDATA 'radiomics-viewer\Scripts\python.exe'

# Private wheel
& $viewerPython -m pip install 'C:\path\to\radiomicsviz-0.4.0.dev5-py3-none-any.whl'
# Or local split checkout
& $viewerPython -m pip install .

& $viewerPython -m pip check
& $viewerPython -m radiomicviz --version
```

Use `radiomicviz view` in an activated environment. In PowerShell, you can
also run `& $viewerPython -m radiomicviz view` with the same options.

```bash
radiomicviz view --image "images/T1 scan.nii.gz" --mask "images/region.nii.gz"
radiomicviz view --manifest "previous run/manifest/regions_manifest.csv"
radiomicviz view --results "exported bundle"
```

## Install compute

For the Linux x86-64 reference environment, use conda with access to conda-forge
and a C/C++ compiler for PyRadiomics. Use `environment.yml` from the split
checkout or obtain a matching copy with the private wheel.

```bash
conda env create --file "/path/to/environment.yml"
conda activate radiomics-compute
python -m pip install "pyradiomics==3.0.1" --no-build-isolation --no-deps
```

Then choose one install command. Run the checkout command from the repository
root. Both install the compute package into the active conda environment.

```bash
# Private wheel
python -m pip install --no-deps "/path/to/radiomics_compute-0.4.0.dev0-py3-none-any.whl"
# Or local split checkout
python -m pip install --no-build-isolation --no-deps ./compute

python -m pip check
python -m radiomics_compute --version
```

If `radiomics-compute` is already the name of a conda environment, choose a different name:

```bash
conda env create --file environment.yml --name radiomicviz-validation
conda activate radiomicviz-validation
```

The order is intentional:

1. `environment.yml` installs Python 3.10.10, SimpleITK 2.5.5, the build tools, and all
   other reference pins.
2. `--no-build-isolation` lets the PyRadiomics build use the pinned NumPy and build tools.
3. `--no-deps` prevents pip from replacing the reference environment's versions.
4. Installing `./compute` builds the local wheel with the Hatchling version
   from `environment.yml`. The wheel contains the frozen presets.

To use both applications in the same Linux environment, install the viewer
wheel there as well. Either wheel can be installed first when the compute
dependencies are available. Run `python -m pip check` after installation.

## Verify the compute installation

```bash
python -c "import platform, numpy, radiomics, SimpleITK, radiomics_compute; print('Python:', platform.python_version()); print('RadiomicsViz:', radiomics_compute.__version__); print('PyRadiomics:', radiomics.__version__); print('SimpleITK:', SimpleITK.Version_VersionString()); print('NumPy:', numpy.__version__)"
python -m pip check
command -v radiomics-compute
radiomics-compute --version
python -m radiomics_compute --version
```

The reference versions are Python 3.10.10, PyRadiomics 3.0.1, SimpleITK 2.5.5,
NumPy 1.26.4, and PyWavelets 1.8.0. Habitat clustering additionally checks SciPy 1.11.4
and scikit-learn 1.1.3. `command -v radiomics-compute` should resolve inside
`$CONDA_PREFIX/bin`.

Extraction stops when checked versions or upstream reference state differ. Use
`--allow-nonreference` only when that difference is intentional. The command records the
deviation and stamps the result `non-reference`. The older flag name
`--allow-version-mismatch` is an equivalent alias.

## Upgrade a November monolith

Activate the Python 3.10 environment where `radiomicviz --version` reports
`0.3.0.dev0`. Obtain both split wheels and run these commands in this order.
The viewer upgrade replaces the November distribution under the same name.
The compute wheel adds its own distribution, module, and launcher.

```bash
python -m pip install --upgrade "/path/to/radiomicsviz-0.4.0.dev5-py3-none-any.whl"
python -m pip install "/path/to/radiomics_compute-0.4.0.dev0-py3-none-any.whl"
python -m pip check
radiomicviz --version
python -m radiomicviz --version
radiomics-compute --version
python -m radiomics_compute --version
```

Existing November runs still open with `radiomicviz view --manifest` and the
path to their `regions_manifest.csv`. Python callers can keep using
`radiomicviz.viewer.create_app(manifest_path=...)` and
`radiomicviz.viewer.serve(manifest_path=..., open_browser=False)`.
An in-place upgrade can retain previously installed third-party dependencies.
Use a fresh environment for a viewer-only dependency set.

Use `radiomics_compute` for scientific Python imports. Keep the module and
function names after the namespace. For example:

```python
from radiomics_compute.config import load_project_config
from radiomics_compute.whole import run_whole
```

| November invocation | Split invocation |
| --- | --- |
| `radiomicviz project init` | `radiomics-compute project init` |
| `radiomicviz lesions materialize` | `radiomics-compute lesions materialize` |
| `radiomicviz manifest` | `radiomics-compute manifest` |
| `radiomicviz whole` | `radiomics-compute whole` |
| `radiomicviz voxelwise` | `radiomics-compute voxelwise` |
| `radiomicviz habitats` | `radiomics-compute habitats` |
| `radiomicviz habitat-features` | `radiomics-compute habitat-features` |

Keep the existing options and arguments, including quotes around paths with
spaces. The viewer reports the replacement command on stderr and exits with
status 2 when it receives one of these legacy invocations.

To remove compute while keeping the viewer, run
`python -m pip uninstall radiomics-compute`. To remove the viewer while keeping
compute, run `python -m pip uninstall radiomicsviz`.

## Pip-only compute installation for development

This route is not the reference environment. Use Python 3.10 and a platform compiler
(MSVC on Windows, GCC or Clang on Linux):

```bash
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip "setuptools==82.0.1" "wheel==0.46.3"
python -m pip install "numpy==1.26.4"
python -m pip install "pyradiomics==3.0.1" --no-build-isolation --no-deps
# Choose one of the following installation commands.
python -m pip install "/path/to/radiomics_compute-0.4.0.dev0-py3-none-any.whl"
# Or local split checkout with test dependencies
python -m pip install --editable "./compute[test]"
python -m pip check
```

Pip may select patch versions that differ from the reference pins. Use this environment
for development, or explicitly use `--allow-nonreference` for a scientific run.

## Run the tests

From the repository root with both packages installed for development:

```bash
python -m pytest -q
```

The suite uses synthetic images and fake extractors; it does not need study data or
network access. On Windows, use a short temporary path to avoid the legacy 260-character
path limit:

```powershell
python -m pytest -q --basetemp C:\rvt
```

## Troubleshooting

### Environment creation was interrupted

Do not repair a partially removed environment. Confirm its name, remove it, then recreate
it:

```bash
conda deactivate
conda env remove --name radiomics-compute --yes
conda env create --file "/path/to/environment.yml"
```

Then activate the new environment, install PyRadiomics, and install compute
using one of the paths above.

### The shell finds another compute launcher

If `python -m radiomics_compute --version` works but `radiomics-compute --version` fails or reports a
different version:

```bash
type -a radiomics-compute
command -v radiomics-compute
```

A stale user launcher is commonly under `~/.local/bin`. Move or uninstall that old
launcher, run `hash -r`, and verify that the command now resolves under
`$CONDA_PREFIX/bin`.

### PyRadiomics cannot import NumPy or its build tools

```bash
python -m pip install "setuptools==82.0.1" "wheel==0.46.3" "numpy==1.26.4"
python -m pip install "pyradiomics==3.0.1" --no-build-isolation --no-deps
```

### Editable installation cannot import editables

```bash
python -m pip install "editables==0.6"
python -m pip install --editable ./compute --no-build-isolation --no-deps
hash -r
```

### SimpleITK changed after installation

Do not add a separate `pip install SimpleITK` to the conda procedure. It can replace the
pinned conda build and will make the run non-reference. Recreate the environment if the
reference SimpleITK version has been replaced.

## Native split acceptance on Linux x86-64

Use a Git checkout containing the tracked November commit, a C/C++ compiler, and
the system libraries required by Playwright Chromium. The driver can download
Micromamba or use an existing executable passed with `--micromamba`. It creates
separate pinned producer environments and a viewer environment outside the checkout.

```bash
python tools/check_split.py native-3d --work-dir ~/radiomics-native-proof
```

Pass `--reference /path/to/saved-november-run` to reuse a verified read-only run
with its `env/`, `inputs/`, `wheel/`, `results/` and `records/` directories.
Without that option, the driver builds November from the pinned Git commit and
generates the synthetic fixture. The work directory keeps the wheels, dependency
inventories, outputs, comparison report, and exported bundle. If Chromium's system
libraries are provisioned in a private directory, set
`RADIOMICS_CHROMIUM_LIBRARIES` to that directory for the browser checks.

```bash
radiomics-compute export --manifest out/manifest/regions_manifest.csv --output bundle --include-source T1
radiomicviz view --results bundle --source-root study=/path/to/study
```

External images can also be reconnected in the results viewer. Select the image
under **Reconnect an external image** and enter its absolute path on the viewer
host. The viewer checks the bytes against the agreed producer SHA-256 and keeps
the binding for the current server session. The Files table shows the source
evidence and any export-time observation. Recorded rows remain available when
an external image is unavailable, and exported table snapshots show their own
SHA-256 and unverified producer identity.

## Moved-bundle acceptance

On Linux, generate the disposable fixture from a successful `native-3d` run
for the current revision. Without `--native-run`, the driver generates that
run first.

```bash
python tools/check_split.py moved-bundle --native-run ~/radiomics-native-proof --fixture-dir /path/to/new-moved-fixture
```

Copy the complete fixture directory to Windows. With the Python 3.10 viewer
test controller and Playwright Chromium installed, pass the Linux-printed
fixture SHA-256 to verify the revision and contents before launching the viewer.

```powershell
python tools/check_split.py moved-bundle --fixture-dir 'C:\path\to\moved-fixture' --fixture-sha256 <linux-printed-sha256>
```

## Coexistence and November upgrade acceptance

Install the [acceptance requirements](tests/acceptance/requirements.txt) in a
Python 3.10 controller environment and install Chromium with
`python -m playwright install chromium`. Run the full installation matrix on
Linux x86-64 with a C/C++ compiler. The check builds the monolith from the
tracked November revision and installs all three project wheels in disposable
environments outside the repository.

```bash
python tools/check_split.py coexist
```

Pass `--dependency-wheels /path/to/wheelhouse` to use a complete platform-matched
dependency wheelhouse, including PyRadiomics 3.0.1 and pytest. The synthetic
acceptance run permits recorded non-reference dependency versions. Run the
standalone Windows viewer subset when a compatible compute wheelhouse is
unavailable.

```powershell
python tools/check_split.py coexist --viewer-only
```
