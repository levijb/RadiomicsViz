# Installation details

The `radiomicsviz` distribution provides the `radiomicviz` command and
the `radiomicviz.viewer` Python API. Use a dedicated environment with Python
3.11 to 3.15.
The desktop picker uses Windows file dialogs or Tk on other desktops.
The local browser loads its renderer from the installed package.

## Install the viewer

Create the environment (the commands below use Python 3.12). On Linux,
activate it and choose one install command. Use the actual path for a private
wheel. Run the checkout command from the viewer repository root.

```bash
python3.12 -m venv ~/radiomics-viewer
source ~/radiomics-viewer/bin/activate

# Private wheel
python -m pip install "/path/to/radiomicsviz-0.4.0.dev6-py3-none-any.whl"
# Or local checkout
python -m pip install .

python -m pip check
python -m radiomicviz --version
```

On Windows PowerShell, you can use the environment's interpreter directly.
Choose one install command as above.

```powershell
py -3.12 -m venv "$env:LOCALAPPDATA\radiomics-viewer"
$viewerPython = Join-Path $env:LOCALAPPDATA 'radiomics-viewer\Scripts\python.exe'

# Private wheel
& $viewerPython -m pip install 'C:\path\to\radiomicsviz-0.4.0.dev6-py3-none-any.whl'
# Or local checkout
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

## Upgrade a November monolith

Keep the old environment available if earlier scripts rely on it. Install
the current viewer in a fresh environment using the commands above. Open
the existing `regions_manifest.csv` with `--manifest` or a published v1
bundle with `--results`. Neither operation rewrites the original study.

Old `radiomicviz` stage commands print a migration message to stderr and
exit 2. The historical producer is archived in BrainMRIanalysis under
`AddtionalClusterScripts/legacy/radiomics_compute/`. No replacement executable is installed by
this viewer. The public `create_app` and `serve` adapters still accept a
manifest. See the [viewer reference](REFERENCE.md).

## Verify an installation

Run `python -m pip list` and `python -m pip check` before installing test
tools. A fresh viewer install uses NumPy, NiBabel and SimpleITK for image
I/O, plus Flask, Werkzeug and Click. It does not install PyRadiomics,
SAMSEG, scikit-learn, TensorFlow or radiomics-compute.

## Run the tests

From the repository root use a separate controller environment, also on a
supported Python, for the acceptance tools. Each command builds a wheel and
installs it in a fresh environment outside the checkout. Set the system
temporary directory outside the repository. Browser tests use synthetic
fixtures.

```bash
python -m pip install -r tests/acceptance/requirements.txt
python -m playwright install chromium
python tools/check_split.py viewer-wheel
python tools/check_split.py zone-click
python tools/check_split.py frames-4d
python tools/check_split.py coexist --viewer-only
```

`viewer-wheel` checks packaged contents, isolation, legacy redirects, the
desktop workspace and the full unit suite. `zone-click` exercises recorded
row identity, and `frames-4d` checks temporal mapping and decoding limits.
`coexist --viewer-only` checks installed file ownership, the CLI and the
public Python adapters with the producer absent. It does not build a
second distribution. Run `python -m pytest -q -ra tests` separately in an
environment with the viewer and pytest installed. GitHub Actions CI runs
these same commands on Linux and Windows for every pull request to `main`.
