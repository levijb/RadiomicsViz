"""Build and exercise the private viewer wheel. Run with the Python 3.10 test controller."""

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
TESTS = ROOT / "tests"
OWNED = {
    "__init__.py", "__main__.py", "cli.py", "viewer/__init__.py", "viewer/server.py",
    "viewer/app.py", "viewer/catalog.py", "viewer/inputs.py", "viewer/_tables.py",
    "viewer/_volumes.py", "viewer/THIRD_PARTY_NOTICES", "viewer/templates/index.html",
    "viewer/templates/direct.html", "viewer/static/viewer.js", "viewer/static/viewer.css",
    "viewer/static/direct.js", "viewer/static/vendor/niivue/LICENSE",
    "viewer/static/vendor/niivue/VENDOR.json", "viewer/static/vendor/niivue/niivue.umd.js",
    "viewer/results_index.py", "viewer/zones.py", "viewer/static/results.js",
    "viewer/static/zone_selection.js", "viewer/templates/results.html", "viewer/templates/zone_selection.html",
    "viewer/_frames.py", "viewer/static/frames.js", "viewer/templates/frame_controls.html",
}


def command(args):
    strings = list(map(str, args))
    return subprocess.list2cmdline(strings) if os.name == "nt" else shlex.join(strings)


def run(args, *, cwd, env):
    print("+", command(args), flush=True)
    subprocess.run(args, cwd=cwd, env=env, check=True)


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
            expected = command(["radiomics-compute", *argv])
            assert result.returncode != 0 and result.stdout == "", (verb, result)
            assert result.stderr.strip() == "Computation moved. Run " + expected, result.stderr
            assert not absent.exists() and snapshot_tree(tree) == before, verb
            print(f"Exit {result.returncode}, empty stdout, correct replacement, unchanged tree")


def check_installed_wheel(check):
    if sys.version_info[:2] != (3, 10):
        raise SystemExit("Run the controller with Python 3.10.")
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
        run([python, "-I", TESTS / "acceptance/probe.py"], cwd=work, env=env)
        run([exe, "--help"], cwd=work, env=env)
        run([python, "-m", "radiomicviz", "view", "--help"], cwd=work, env=env)
        if check == "zone-click":
            run([controller, TESTS / "acceptance/zone_click.py", exe], cwd=work, env=env)
        elif check == "frames-4d":
            run([controller, TESTS / "acceptance/frames_4d.py", exe], cwd=work, env=env)
            run([python, "-I", TESTS / "acceptance/frame_limits.py"], cwd=work, env=env)
        else:
            check_migrations(exe, work, env)
            run([controller, TESTS / "acceptance/browser.py", exe], cwd=work, env=env)
            # The viewer and browser proof above runs before installing any test-only dependencies.
            run([*pip, "pytest>=7.4"], cwd=work, env=env)
            run([python, "-m", "pytest", "-q", "-ra", *sorted(TESTS.glob("test_viewer_*.py"))], cwd=work, env=env)
        destination = ROOT / "dist" / wheel.name
        destination.parent.mkdir(exist_ok=True)
        shutil.copyfile(wheel, destination)
        print("Verified", destination, "sha256", hashlib.sha256(wheel.read_bytes()).hexdigest())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=["viewer-wheel", "zone-click", "frames-4d", "native-3d"])
    parser.add_argument("--reference", type=Path, help="Reuse a verified read-only November run for native-3d.")
    parser.add_argument("--work-dir", type=Path, help="Empty outside-checkout directory for native-3d artifacts.")
    parser.add_argument("--micromamba", help="Micromamba executable for native-3d.")
    args = parser.parse_args()
    if args.check == "native-3d":
        sys.path.insert(0, str(TESTS))
        from acceptance.native import check_native

        check_native(ROOT, args.work_dir, args.reference, args.micromamba, run, inspect_wheel)
    elif args.reference or args.work_dir or args.micromamba:
        parser.error("The native environment options require native-3d.")
    else:
        check_installed_wheel(args.check)
