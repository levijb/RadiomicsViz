# RadiomicsViz

Read-only local browser viewer (Flask + vendored NiiVue) for NIfTI/NRRD images, masks, label maps, feature maps and recorded radiomics results. Viewer only: all computation lives in BrainMRIanalysis.

## Environment
- Distribution `radiomicsviz`; import package and command `radiomicviz` (no "s"). Both spellings are intentional.
- Python 3.10 only (`>=3.10,<3.11`, `numpy<2`). `py` on this machine defaults to 3.15. The test controller is `%LOCALAPPDATA%\radiomicsviz-dev\controller310` (3.10.11 from `py install 3.10`, with the acceptance requirements and Playwright Chromium).
- WSL Ubuntu is available for Linux checks.

## Install and launch
- `python -m pip install .` (or `-e .`; the reader falls back to `contract/` for the schema).
- `radiomicviz view` starts an empty workspace (File menu). Direct inputs, one mode at a time:
  `--image T1.nii.gz [--mask] [--labels] [--map]`, `--results BUNDLE [--source-root study=PATH]`,
  `--manifest .../regions_manifest.csv`, `--dataset PUBLICATION_ROOT`.
- Headless or agent runs: add `--no-browser`. The printed URL holds a launch token. Binds 127.0.0.1; any other host needs `--allow-remote`.

## Tests
- Unit: `python -m pytest -q -ra tests` with the viewer and pytest installed. Fast. Only `tests/test_*.py` are collected. 1 skip on Windows (symlink privilege) is expected.
- Acceptance (Playwright) needs a 3.10 controller env: `pip install -r tests/acceptance/requirements.txt` and `python -m playwright install chromium`, then
  `python tools/check_split.py viewer-wheel | zone-click | frames-4d | coexist --viewer-only`.
  Each builds a wheel, installs it in a fresh venv under the system temp dir (must be outside the checkout) and copies the wheel to `dist/`. Never run with `python -O`.
- `viewer-wheel` is slow (18 legacy-command redirect cases, 16 acceptance scripts, then pytest; about 6.5 min here): run it in the background. The other three checks take 1–1.5 min each.
- To iterate on one browser script, install a built wheel in a venv and run `python tests/acceptance/<script>.py <radiomicviz exe> [<viewer python>]`, with arguments as `tools/check_split.py` passes them. Set `RVZ_MANUAL_SCREENSHOTS=<dir>` to keep screenshots.
- After `page.set_viewport_size`, wait for NiiVue to relayout before reading pane geometry (see `resize()` in `pane_navigation.py`); reading too early returns the old layout. Rerun a browser failure once before debugging, and report that you did.
- On Linux CI, Chromium's accelerated 2D canvas can show an earlier frame again after clear-only frames. Hide a canvas that must look empty instead of relying on `clearRect` (see `drawAnnotations()` in `panes.js`).
- Adding or removing a file under `src/radiomicviz/` means updating `OWNED` in `tools/check_split.py`: the wheel check compares exact contents.
- CI (`.github/workflows/ci.yml`) runs the unit tests and the four checks on ubuntu-latest and windows-latest for every PR to and push to `main`, and uploads browser screenshots as an artifact. PR evidence = green runs, plus screenshots for UI changes.

## Results contract with BrainMRIanalysis
- `contract/results-v1.schema.json` (JSON Schema 2020-12) is the single source of truth for `results.json`, and this repo owns it. The wheel ships a byte-identical copy. BrainMRIanalysis keeps only a frozen historical copy.
- To change the format, edit the schema first, then `contract/examples/paired-results.json`, `viewer/results_index.py` and its tests, and `docs/output-formats.md`. An incompatible change gets a new schema version, agreed with BrainMRIanalysis.
- The viewer checks the format signature and its own invariants, not the full schema. Producers validate.
- Never derive a zone from a voxel value. Only explicit `zone_bindings` select a measurement row.
- Old compute verbs print a notice naming BrainMRIanalysis `AddtionalClusterScripts/legacy/radiomics_compute` (folder name misspelled upstream) and exit 2 (`cli.py`, README, INSTALLATION_DETAILS). Keep that path in step with BrainMRIanalysis.

## Rules
- Read-only: never write into data, results or study folders, and never compute scientific results. Label display-only values (windows, percentiles) as viewer-derived.
- Synthetic fixtures only (`tests/acceptance/fixtures.py`, `zone_fixtures.py`). No real subject data, lab paths or IDs in code, tests, docs or screenshots.
- Don't edit `static/vendor/niivue/` (vendored 0.69.0, hash-pinned in VENDOR.json).
- Viewer work goes on a feature branch from `main` with a PR to `main`. Never push to `main` or merge; the owner merges.
- Ignored local clutter: `dist/` (wheels from test runs) and `docs/design/viewer-split/` (local design review, excluded via `.git/info/exclude`).
