# Installation details

The reference environment targets Linux x86-64. Windows can be used for development and
smoke testing, but a Windows result is not considered reference-compatible.

## Requirements

- conda with access to conda-forge;
- Git;
- network access during installation;
- a C/C++ compiler, because PyRadiomics 3.0.1 is built from source for Python 3.10.

## Reference installation with conda

```bash
git clone https://github.com/levijb/RadiomicsViz.git
cd RadiomicsViz
conda env create --file environment.yml
conda activate radiomics-compute
python -m pip install "pyradiomics==3.0.1" --no-build-isolation --no-deps
(cd compute && python -m hatchling build -t wheel -d ../dist)
python -m pip install --no-deps dist/radiomics_compute-*.whl
python -m pip check
radiomics-compute --version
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
4. Building from `compute/` packages the `radiomics_compute` namespace and its frozen presets.

Build the viewer with `python -m hatchling build -t wheel -d dist` from the repository
root. Install its `radiomicsviz-*.whl` into a separate Python 3.10 environment.
The viewer wheel declares its browser-serving dependencies.

## Verify the active installation

```bash
python -c "import platform, numpy, radiomics, SimpleITK, radiomics_compute; print('Python:', platform.python_version()); print('RadiomicsViz:', radiomics_compute.__version__); print('PyRadiomics:', radiomics.__version__); print('SimpleITK:', SimpleITK.Version_VersionString()); print('NumPy:', numpy.__version__)"
python -m pip check
command -v radiomics-compute
radiomics-compute --version
```

The reference versions are Python 3.10.10, PyRadiomics 3.0.1, SimpleITK 2.5.5,
NumPy 1.26.4, and PyWavelets 1.8.0. Habitat clustering additionally checks SciPy 1.11.4
and scikit-learn 1.1.3. `command -v radiomics-compute` should resolve inside
`$CONDA_PREFIX/bin`.

Extraction stops when checked versions or upstream reference state differ. Use
`--allow-nonreference` only when that difference is intentional. The command records the
deviation and stamps the result `non-reference`. The older flag name
`--allow-version-mismatch` is an equivalent alias.

## Pip-only development install

This route is not the reference environment. Use Python 3.10 and a platform compiler
(MSVC on Windows, GCC or Clang on Linux):

```bash
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip "setuptools==82.0.1" "wheel==0.46.3"
python -m pip install "numpy==1.26.4"
python -m pip install "pyradiomics==3.0.1" --no-build-isolation --no-deps
python -m pip install --editable "./compute[test]"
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
git pull --ff-only
conda env create --file environment.yml
```

Then repeat the two explicit `pip install` commands from the reference procedure.

### The shell finds another radiomicviz launcher

If `python -m radiomics_compute --version` works but `radiomics-compute --version` fails or reports a
different version:

```bash
type -a radiomicviz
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
