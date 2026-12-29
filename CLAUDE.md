# RadiomicsViz

Read-only local browser viewer (Flask + vendored NiiVue) for NIfTI/NRRD images, masks, label maps, feature maps and recorded radiomics results. Viewer only: all computation lives in BrainMRIanalysis.

## Environment
- Distribution `radiomicsviz`; import package and command `radiomicviz` (no "s"). Both spellings are intentional.
- Python 3.11 to 3.15 (`>=3.11,<3.16`, `numpy>=2.0,<3`). The range is also in `tools/check_split.py` (`PYTHONS`), `tests/acceptance/probe.py`, the CI matrix and the docs. `py` on this machine defaults to 3.15 and also has 3.11 to 3.14 (from `py install`). Test controllers: `%LOCALAPPDATA%\radiomicsviz-dev\controller311` and `controller315` (oldest and newest supported, each with the acceptance requirements and Playwright Chromium).
- WSL Ubuntu exists here but has no passwordless sudo, so it can't install Chromium's system packages. Linux browser checks run only in CI.

## Install and launch
- `python -m pip install .` (or `-e .`; the reader falls back to `contract/` for the schema).
- `radiomicviz view` starts an empty workspace (File menu). Direct inputs, one mode at a time:
  `--image T1.nii.gz [--mask] [--labels] [--map]`, `--results BUNDLE [--source-root study=PATH]`,
  `--manifest .../regions_manifest.csv`, `--dataset PUBLICATION_ROOT`.
- `--image` opens the same workspace on the named files (`ManualFiles.open()`), and `--image ... --simple` the
  plain page (`direct.html`), which `--dataset` also uses. Most browser scripts for the plain page pass `--simple`.
- Headless or agent runs: add `--no-browser`. The printed URL holds a launch token. Binds 127.0.0.1; any other host needs `--allow-remote`.

## Tests
- Unit: `python -m pytest -q -ra tests` with the viewer and pytest installed. Fast. Only `tests/test_*.py` are collected. 1 skip on Windows (symlink privilege) is expected.
- Acceptance (Playwright) needs a controller env on a supported Python: `pip install -r tests/acceptance/requirements.txt` and `python -m playwright install chromium`, then
  `python tools/check_split.py viewer-wheel | zone-click | frames-4d | coexist --viewer-only`.
  Each builds a wheel, installs it in a fresh venv under the system temp dir (must be outside the checkout) and copies the wheel to `dist/`. Never run with `python -O`.
- `viewer-wheel` is slow (18 legacy-command redirect cases, 32 acceptance scripts, then pytest; about 14 min here): run it in the background. The other three checks take 1–2.5 min each.
- To iterate on one browser script, install a built wheel in a venv and run `python tests/acceptance/<script>.py <radiomicviz exe> [<viewer python>]`, with arguments as `tools/check_split.py` passes them. Set `RVZ_MANUAL_SCREENSHOTS=<dir>` to keep screenshots.
- The pages forbid `eval` (CSP). Playwright's first try of `page.wait_for_function` is exempt, but its later tries are not, so a predicate that calls `eval` fails only when it has to wait. Put the expression into the predicate's text instead.
- After `page.set_viewport_size`, wait for NiiVue to relayout before reading pane geometry (see `resize()` in `browser.py`); reading too early returns the old layout. Rerun a browser failure once before debugging, and report that you did.
- Anything a late response could overwrite takes a ticket from `latestRequest()` (`frames.js`) before its request and checks it afterwards. `manifest_requests.py` releases responses out of order for each such part of the `--manifest` viewer; `workspace_requests.py` does so for the manual and results workspaces.
- The server decodes and sends one 4D frame at a time. The page must cancel or read every frame request it makes (`createFrameRenderer()` aborts superseded ones), or the slot stays busy for every tab.
- Update a sidebar panel in place and keep its elements: rebuilding one closes its details, drops keyboard focus and ends a slider drag (`showPanels()` in `manual.js`). Give focus back after disabling controls (`keepFocus()`), and enable a control that opens a file dialog only through `setControlAvailable()` (`workspace.js`).
- Status notices must never change the workspace header's height, or every pane moves. `notices()` in `frames_4d.py` checks the canvas box at 540, 760 and 1400 px.
- The example tables in `tests/test_viewer_privacy.py` settle what blind mode replaces in free text. When unsure, `_privacy.py` hides a little too much rather than too little. Change an example there before changing a rule.
- The browser suite sets Playwright's default `expect()` timeout to 15 s in `tests/acceptance/browser.py`, because CI runners draw WebGL in software. Don't lower it.
- Fonts are wider on Linux CI than on Windows. In a layout check, compare elements with each other, not with a fixed width or a share of the window (see `footer()` in `manual_workspace.py`).
- On Linux CI, Chromium's accelerated 2D canvas can show an earlier frame again after clear-only frames. Hide a canvas that must look empty instead of relying on `clearRect` (see `drawAnnotations()` in `panes.js`).
- Adding or removing a file under `src/radiomicviz/` means updating `OWNED` in `tools/check_split.py`: the wheel check compares exact contents.
- CI (`.github/workflows/ci.yml`) runs the unit tests on every supported Python and the four checks on the oldest and newest, on ubuntu-latest and windows-latest, for every PR to and push to `main`, and uploads browser screenshots as an artifact. Its final `All checks` job fails unless every other job passed, and it is the only check `main` requires: list any new job in its `needs`. PR evidence = green runs, plus screenshots for UI changes.
- For any change the owner will see, leave the tested build installed in its own venv (e.g. `%LOCALAPPDATA%\radiomicsviz-dev\candidate-<branch>`) and report its launch command, `& "<venv>\Scripts\radiomicviz.exe" view`. The owner looks at it before merging.

## Results contract with BrainMRIanalysis
- `contract/results-v1.schema.json` (JSON Schema 2020-12) is the single source of truth for `results.json`, and this repo owns it. The wheel ships a byte-identical copy. BrainMRIanalysis keeps only a frozen historical copy.
- To change the format, edit the schema first, then `contract/examples/paired-results.json`, `viewer/results_index.py` and its tests, and `docs/output-formats.md`. An incompatible change gets a new schema version, agreed with BrainMRIanalysis.
- The viewer checks the format signature and its own invariants, not the full schema. Producers validate.
- Never derive a zone from a voxel value. Only explicit `zone_bindings` select a measurement row.
- Old compute verbs print a notice naming BrainMRIanalysis `AddtionalClusterScripts/legacy/radiomics_compute` (folder name misspelled upstream) and exit 2 (`cli.py`, README, INSTALLATION_DETAILS). Keep that path in step with BrainMRIanalysis.

## Rules
- Read-only: never write into data, results or study folders, and never compute scientific results. The only thing the viewer writes is its temporary copies of dropped files (`_dropped.py`), and they must go when the workspace is cleared and however the viewer ends. Label display-only values (windows, percentiles) as viewer-derived.
- Synthetic fixtures only (`tests/acceptance/fixtures.py`, `zone_fixtures.py`). No real subject data, lab paths or IDs in code, tests, docs, screenshots, PR text or CI artifacts: the repo is public. Recreate a problem seen in real data with synthetic data.
  One exception: the README pictures in `docs/images/` show a scan from a public CC0 dataset, credited in the README. Never commit the scan itself or its subject ID.
- Don't edit `static/vendor/niivue/` (vendored 0.69.0, hash-pinned in VENDOR.json). If the bundled code ever changes, update `viewer/THIRD_PARTY_NOTICES` and the `license` expression in `pyproject.toml` with it.
- Viewer work goes on a feature branch from `main` with a PR to `main`. Never push to `main` or merge; the owner merges.
- Ignored local clutter: `dist/` (wheels from test runs) and `docs/design/viewer-split/` (local design review, excluded via `.git/info/exclude`).
