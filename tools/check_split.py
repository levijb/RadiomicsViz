"""Build and exercise the private viewer wheel. Run with a Python 3.11 to 3.15 test controller."""

import argparse
import csv
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Oldest and newest supported Python; keep in step with requires-python in pyproject.toml.
PYTHONS = ((3, 11), (3, 15))
TESTS = ROOT / "tests"
OWNED = {
    "__init__.py", "__main__.py", "cli.py", "viewer/__init__.py", "viewer/server.py",
    "viewer/app.py", "viewer/catalog.py", "viewer/inputs.py", "viewer/_privacy.py", "viewer/_tables.py",
    "viewer/_volumes.py", "viewer/THIRD_PARTY_NOTICES", "viewer/templates/index.html",
    "viewer/templates/direct.html", "viewer/static/viewer.js", "viewer/static/viewer.css",
    "viewer/static/direct.js", "viewer/static/vendor/niivue/LICENSE",
    "viewer/static/vendor/niivue/VENDOR.json", "viewer/static/vendor/niivue/niivue.umd.js",
    "viewer/results-v1.schema.json", "viewer/results_index.py", "viewer/zones.py", "viewer/static/results.js", "viewer/static/results.css",
    "viewer/static/zone_selection.js", "viewer/templates/results.html", "viewer/templates/zone_selection.html",
    "viewer/_frames.py", "viewer/static/frames.js", "viewer/static/series.js", "viewer/templates/frame_controls.html",
    "viewer/published.py", "viewer/launcher.py", "viewer/desktop_picker.py",
    "viewer/templates/direct_controls.html", "viewer/static/open.js", "viewer/static/drop.js", "viewer/_dropped.py",
    "viewer/static/workspace.js",
    "viewer/static/study.js", "viewer/static/manual.js", "viewer/static/colors.js", "viewer/static/panes.js",
    "viewer/manual.py", "viewer/templates/manual_controls.html", "viewer/templates/ras_controls.html",
    "viewer/static/display.js", "viewer/static/compare.js", "viewer/static/outlines.js",
    "viewer/static/picture.js", "viewer/static/cut.js", "viewer/static/sheet.js", "viewer/static/shortcuts.js",
}


def command(args):
    strings = list(map(str, args))
    return subprocess.list2cmdline(strings) if os.name == "nt" else shlex.join(strings)


def run(args, *, cwd, env):
    print("+", command(args), flush=True)
    subprocess.run(args, cwd=cwd, env=env, check=True)


def run_all(commands, *, cwd, env):
    """Run every script, so that a failure does not hide the next one."""
    failed = []
    for args in commands:
        try:
            run(args, cwd=cwd, env=env)
        except subprocess.CalledProcessError as error:
            print(error, flush=True)
            failed.append(args[1].name)
    if failed:
        raise SystemExit("Failed: " + ", ".join(failed))


def inspect_wheel(wheel):
    from email import message_from_bytes
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        meta, = (name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = message_from_bytes(archive.read(meta))
        assert metadata["Name"] == "radiomicsviz"
        assert "Private :: Do Not Upload" in metadata.get_all("Classifier")
        info = meta.split("/")[0] + "/"
        expected = {"radiomicviz/" + path for path in OWNED}
        actual = {name for name in names if not name.startswith(info)}
        assert actual == expected, actual ^ expected
        schema = ROOT / "contract/results-v1.schema.json"
        assert archive.read("radiomicviz/viewer/" + schema.name) == schema.read_bytes()
        records = csv.reader(archive.read(info + "RECORD").decode().splitlines())
        assert {row[0] for row in records} == set(names)
        print(f"Wheel contains {len(actual)} viewer files and {len(names) - len(actual)} metadata files.")
        print("Requires-Dist:", metadata.get_all("Requires-Dist"))


def check_migrations(exe, work, env):
    from acceptance.fixtures import partial_november, snapshot_tree
    tree = work / "migration"
    manifest, _, _ = partial_november(tree / "existing results")
    project = tree / "project with spaces.yaml"
    project.write_text("synthetic: true\n", encoding="utf-8")
    absent = tree / "new destination"
    for verb, args in (
        (["project", "init"], ["-o", "{destination}", "--force"]),
        (["lesions", "materialize"], ["--project", str(project), "--output-root", "{destination}", "--force"]),
        (["segment", "samseg"], ["--project", str(project), "--output-root", "{destination}"]),
        (["export"], ["--manifest", str(manifest), "--output", "{destination}"]),
        (["manifest"], ["--project", str(project), "--output-root", "{destination}", "--write"]),
        *(([stage], ["--manifest", str(manifest), "--summarize", "--summary-dir", "{destination}"])
          for stage in ("whole", "voxelwise", "habitats", "habitat-features")),
    ):
        existing = project if verb[0] == "project" else manifest.parent.parent
        for destination in (existing, absent):
            argv = [*verb, *(str(destination) if arg == "{destination}" else arg for arg in args)]
            before = snapshot_tree(tree)
            print("+", command([exe, *argv]), flush=True)
            result = subprocess.run([exe, *argv], cwd=work, env=env, capture_output=True, text=True)
            assert result.returncode == 2 and result.stdout == "", (verb, result)
            assert "moved to BrainMRIanalysis" in result.stderr, result.stderr
            assert "reference only" in result.stderr, result.stderr
            assert "radiomics-compute " not in result.stderr, result.stderr
            assert not absent.exists() and snapshot_tree(tree) == before, verb
            print(f"Exit {result.returncode}, empty stdout, migration notice, unchanged tree")


def check_installed_wheel(check):
    if not PYTHONS[0] <= sys.version_info[:2] <= PYTHONS[1]:
        raise SystemExit("Run the controller with Python {}.{} to {}.{}.".format(*PYTHONS[0], *PYTHONS[1]))
    sys.path.insert(0, str(TESTS))  # Fixture helpers for the controller only.
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONOPTIMIZE", None)
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
               PYTHONUTF8="1")
    controller = Path(sys.executable)
    with tempfile.TemporaryDirectory(prefix="radiomicsviz-" + check + "-") as temp:
        work = Path(temp).resolve()
        assert not work.is_relative_to(ROOT), "Use a temporary directory outside the checkout."
        build = work / "dist"
        run([controller, "-m", "build", "--wheel", "--outdir", build, ROOT], cwd=work, env=env)
        wheel, = build.glob("*.whl")
        inspect_wheel(wheel)
        envdir = work / "viewer"
        run([controller, "-m", "venv", envdir], cwd=work, env=env)
        scripts = envdir / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        exe = scripts / ("radiomicviz.exe" if os.name == "nt" else "radiomicviz")
        pip = [controller, "-m", "pip", "--python", python, "install"]
        run([*pip, wheel], cwd=work, env=env)
        run([python, "-m", "pip", "check"], cwd=work, env=env)
        run([python, "-m", "pip", "list", "--format=freeze"], cwd=work, env=env)
        run([python, "-I", TESTS / "acceptance/probe.py"], cwd=work, env=env)
        run([exe, "--help"], cwd=work, env=env)
        run([python, "-m", "radiomicviz", "view", "--help"], cwd=work, env=env)
        if check == "coexist":
            from acceptance.coexist import check_viewer

            check_viewer(wheel, python, exe, controller, work, env, run)
            run([exe, "--version"], cwd=work, env=env)
            run([python, "-m", "radiomicviz", "--version"], cwd=work, env=env)
        if check == "zone-click":
            run([controller, TESTS / "acceptance/zone_click.py", exe], cwd=work, env=env)
        elif check == "frames-4d":
            run([controller, TESTS / "acceptance/frames_4d.py", exe], cwd=work, env=env)
            run([python, "-I", TESTS / "acceptance/frame_limits.py"], cwd=work, env=env)
        else:
            check_migrations(exe, work, env)
            run([controller, TESTS / "acceptance/browser.py", exe], cwd=work, env=env)
            run([controller, TESTS / "acceptance/manifest_requests.py", exe], cwd=work, env=env)
            if check == "viewer-wheel":
                run([python, "-I", TESTS / "acceptance/desktop_picker.py"], cwd=work, env=env)
                run_all([[controller, TESTS / f"acceptance/{script}.py", *args] for script, *args in (
                    ("open_viewer", python), ("manual_workspace", python), ("map_folder", python),
                    ("sidebar_resize", python), ("display_polish", python), ("categorical_colors", python),
                    ("study_tabs", python), ("published_browser", exe), ("manifest_layers", exe),
                    ("results_workspace", exe, work / "synthetic-results.png"), ("results_integrity", exe),
                    ("workspace_requests", exe, python), ("workspace_controls", exe, python),
                    ("viewer_accuracy", exe, python), ("display_ranges", exe, python),
                    ("results_refresh", exe, python), ("viewer_interactions", exe, python),
                    ("pane_navigation", exe, python), ("stray_input", exe, python),
                    ("missing_script", exe), ("display_controls", exe, python), ("compare_view", exe, python),
                    ("mask_outlines", exe, python), ("save_picture", exe, python), ("command_line", exe, python),
                    ("shortcuts", exe, python), ("large_view", exe, python),
                    ("radiological_view", exe, python),
                    ("play_and_curve", exe, python),
                    ("cut_view", exe, python),
                    ("slice_sheet", exe, python),
                    ("drop_files", exe, python),
                )], cwd=work, env=env)
            # The viewer and browser proof above runs before installing any test-only dependencies.
            run([*pip, "pytest>=7.4"], cwd=work, env=env)
            run([python, "-m", "pytest", "-q", "-ra", TESTS], cwd=work, env=env)
        destination = ROOT / "dist" / wheel.name
        destination.parent.mkdir(exist_ok=True)
        shutil.copyfile(wheel, destination)
        print("Verified", destination, "sha256", hashlib.sha256(wheel.read_bytes()).hexdigest())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=["viewer-wheel", "zone-click", "frames-4d", "coexist"])
    parser.add_argument("--viewer-only", action="store_true", help="Check standalone viewer ownership and imports.")
    args = parser.parse_args()
    if args.viewer_only != (args.check == "coexist"):
        parser.error("Use --viewer-only with coexist, and only with coexist.")
    check_installed_wheel(args.check)
