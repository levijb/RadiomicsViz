"""Exercise clean installs, independent removal, and a tracked November upgrade."""

import configparser
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .moved_bundle import project_file
from .native import HERE, MANIFEST, NOVEMBER, SCIENTIFIC_TESTS, THREADS, package_members, sha

VIEWER = "radiomicsviz"
COMPUTE = "radiomics-compute"


def wheel_contents(wheel, command, owner):
    with zipfile.ZipFile(wheel) as archive:
        entry, = [name for name in archive.namelist() if name.endswith(".dist-info/entry_points.txt")]
        config = configparser.ConfigParser()
        config.read_string(archive.read(entry).decode("utf-8"))
        assert dict(config["console_scripts"]) == {command: owner}
        return set(archive.namelist())


def migrated_modules(original, viewer):
    modules = []
    for filename in sorted(original - viewer):
        if not filename.startswith("radiomicviz/") or not filename.endswith(".py"):
            continue
        stem = filename.removeprefix("radiomicviz/").removesuffix(".py").removesuffix("/__init__")
        if not stem.startswith("viewer/"):
            modules.append(stem.replace("/", "."))
    assert {"config", "lesions", "manifest", "protocols", "whole", "voxelwise",
            "habitats", "habitat_features", "policy"} <= set(modules)
    return modules


class Installed:
    def __init__(self, directory, controller, environment, run):
        self.work = directory
        self.work.mkdir()
        self.run = run
        self.env = environment.copy()
        prefix = self.work / "env"
        self.scripts = prefix / ("Scripts" if os.name == "nt" else "bin")
        self.env["PATH"] = str(self.scripts) + os.pathsep + self.env.get("PATH", "")
        self.env["VIRTUAL_ENV"] = str(prefix)
        self.command(controller, "-m", "venv", prefix)
        self.python = self.bin("python")
        self.viewer = self.bin("radiomicviz")
        self.compute = self.bin("radiomics-compute")

    def bin(self, command):
        return self.scripts / (command + ".exe" if os.name == "nt" else command)

    def command(self, *args):
        self.run(args, cwd=self.work, env=self.env)

    def pip(self, *args):
        self.command(self.python, "-m", "pip", *args)

    def probe(self, *args):
        self.command(self.python, "-I", HERE / "coexist_probe.py", *args)

    def output(self, *args):
        print("+", subprocess.list2cmdline(list(map(str, args))) if os.name == "nt" else
              shlex.join(map(str, args)), flush=True)
        return subprocess.check_output(args, cwd=self.work, env=self.env, text=True)

    def verify(self, *expected):
        self.pip("check")
        self.probe("ownership", *expected)
        for name, launcher, module in ((VIEWER, self.viewer, "radiomicviz"),
                                       (COMPUTE, self.compute, "radiomics_compute")):
            if name not in expected:
                continue
            version = self.output(self.python, "-I", "-c", "import importlib.metadata as m, sys; "
                                  "print(m.version(sys.argv[1]))", name).strip()
            line = (f"radiomicviz {version}" if name == VIEWER else f"radiomics-compute {version}")
            assert self.output(launcher, "--version").strip() == line
            assert self.output(self.python, "-m", module, "--version").strip() == line

    def produce(self, executable, *, whole_only=False):
        inputs = self.work / "study inputs"
        inputs.mkdir()
        self.command(self.python, "-I", HERE / "native_fixture.py", inputs)
        project = self.work / "project with spaces.yaml"
        self.command(executable, "project", "init", "-o", project)
        results = self.work / "study output"
        results.mkdir()
        project_file(project, project.read_text(encoding="utf-8"), inputs, results)
        manifest = results / MANIFEST
        output = self.output(executable, "manifest", "--project", project, "--write")
        hint, = [line for line in output.splitlines() if line.startswith("Next: ")]
        assert hint == f'Next: {executable.stem} whole --manifest "{manifest}" --dry-run', hint
        print(hint, flush=True)
        # The coexistence wheelhouse may differ from the conda reference pins.
        self.command(executable, "whole", "--manifest", manifest, "--dry-run", "--allow-nonreference")
        stages = ("whole",) if whole_only else ("whole", "voxelwise", "habitats", "habitat-features")
        for stage in stages:
            self.command(executable, stage, "--manifest", manifest, "--variant", "b32", "--jobs", "1",
                         "--allow-nonreference")
        return inputs, results

    def export(self, results):
        bundle = self.work / "published bundle"
        self.command(self.compute, "export", "--manifest", results / MANIFEST, "--output", bundle,
                     "--include-source", "T1")
        document = json.loads((bundle / "results.json").read_text(encoding="utf-8"))
        region, = document["regions"]
        assets = {item["id"]: item for item in region["artifacts"]}
        assert region["table_rows"] and assets["T1"]["path"] and assets["FLAIR"]["external"]
        return bundle


def make_wheels(root, work, controller, env, run, inspect_viewer):
    output = work / "packages"
    output.mkdir()
    old_source = work / "tracked November"
    old_source.mkdir()
    archive = work / "november.zip"
    run(["git", "-c", f"safe.directory={root}", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
         "-C", root, "archive", "--format=zip",
         "--output", archive, NOVEMBER], cwd=work, env=env)
    with zipfile.ZipFile(archive) as snapshot:
        snapshot.extractall(old_source)
    wheels = []
    for source in (root, root / "compute", old_source):
        existing = set(output.glob("*.whl"))
        run([controller, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", output, source], cwd=work, env=env)
        wheel, = set(output.glob("*.whl")) - existing
        wheels.append(wheel)
    viewer, compute, november = wheels
    inspect_viewer(viewer)
    package_members(compute, "radiomics_compute")
    v_files = wheel_contents(viewer, "radiomicviz", "radiomicviz.cli:main")
    c_files = wheel_contents(compute, "radiomics-compute", "radiomics_compute.cli:main")
    old_files = wheel_contents(november, "radiomicviz", "radiomicviz.cli:main")
    assert v_files.isdisjoint(c_files), v_files & c_files
    with zipfile.ZipFile(november) as original, zipfile.ZipFile(compute) as current:
        for name in sorted(old_files):
            if name.startswith(("radiomicviz/presets/", "radiomicviz/protocols/", "radiomicviz/templates/")) and (
                    name.endswith((".yaml", ".metadata.json"))):
                replacement = name.replace("radiomicviz/", "radiomics_compute/", 1)
                assert original.read(name) == current.read(replacement), f"Frozen November resource differs: {name}"
    mapping = work / "scientific-modules.json"
    mapping.write_text(json.dumps(migrated_modules(old_files, v_files)), encoding="utf-8")
    print(f"Rebuilt November from tracked revision {NOVEMBER}.", flush=True)
    for wheel in (viewer, compute, november):
        print(f"{wheel.name} SHA-256 {sha(wheel)}", flush=True)
    return viewer, compute, november, mapping


def dependency_wheelhouse(supplied, work, controller, env, run, viewer, compute):
    if supplied:
        supplied = supplied.resolve(strict=True)
        assert supplied.is_dir() and any(supplied.glob("pyradiomics-3.0.1-*.whl")), supplied
        return supplied
    print("Building a local dependency wheelhouse for the full coexistence matrix.", flush=True)
    wheels = work / "dependency wheels"
    wheels.mkdir()
    builder = Installed(work / "native wheel builder", controller, env, run)
    builder.pip("install", "numpy==1.26.4", "setuptools==82.0.1", "wheel==0.46.3")
    builder.pip("wheel", "--wheel-dir", wheels, "--no-build-isolation", "--no-deps", "pyradiomics==3.0.1")
    builder.pip("wheel", "--wheel-dir", wheels, "--find-links", wheels.as_uri(), viewer, compute, "pytest>=7.4")
    return wheels


def check_coexist(root, supplied, run, inspect_viewer, check_migrations):
    if sys.version_info[:2] != (3, 10):
        raise SystemExit("Run the controller with Python 3.10.")
    controller = Path(sys.executable)
    env = {key: value for key, value in os.environ.items() if key not in
           ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE", "VIRTUAL_ENV", "CONDA_PREFIX")}
    env.update(dict.fromkeys(THREADS, "1"), PYTHONHASHSEED="0", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    browser_env = env.copy()
    if libraries := browser_env.get("RADIOMICS_CHROMIUM_LIBRARIES"):
        browser_env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (libraries, env.get("LD_LIBRARY_PATH"))))

    with tempfile.TemporaryDirectory(prefix="radiomics-coexist-") as temporary:
        work = Path(temporary).resolve()
        assert not work.is_relative_to(root)
        viewer, compute, november, mapping = make_wheels(root, work, controller, env, run, inspect_viewer)
        deps = dependency_wheelhouse(supplied, work, controller, env, run, viewer, compute)
        env.update(PIP_NO_INDEX="1", PIP_FIND_LINKS=deps.as_uri())

        def environment(name):
            print(f"\n=== {name} ===", flush=True)
            return Installed(work / name, controller, env, run)

        def migrations(case, name):
            destination = case.work / name
            destination.mkdir()
            check_migrations(case.viewer, destination, case.env)

        def native_browser(case, bundle, results, inputs):
            run([controller, HERE / "native_browser.py", case.viewer, bundle, results, inputs, case.work],
                cwd=case.work, env=browser_env)

        joint = environment("viewer then compute")
        joint.pip("install", viewer)
        joint.verify(VIEWER)
        joint.command(joint.python, "-I", HERE / "probe.py")
        migrations(joint, "legacy viewer only")
        joint.pip("install", "pytest>=7.4")
        joint.command(joint.python, "-I", "-m", "pytest", "-q", "-ra",
                      *sorted((root / "tests").glob("test_viewer_*.py")))
        joint.pip("install", compute)
        joint.verify(VIEWER, COMPUTE)
        migrations(joint, "legacy both installed")
        inputs, results = joint.produce(joint.compute)
        native_browser(joint, joint.export(results), results, inputs)

        reverse = environment("compute then viewer")
        reverse.pip("install", compute)
        reverse.verify(COMPUTE)
        reverse.pip("install", "pytest>=7.4")
        reverse.command(reverse.python, "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        *(root / "tests" / f"test_{name}.py" for name in SCIENTIFIC_TESTS))
        reverse.pip("install", viewer)
        reverse.verify(VIEWER, COMPUTE)
        reverse_inputs, reverse_results = reverse.produce(reverse.compute)
        native_browser(reverse, reverse.export(reverse_results), reverse_results, reverse_inputs)

        remaining_viewer = environment("uninstall compute")
        remaining_viewer.pip("install", viewer, compute)
        remaining_viewer.pip("uninstall", "-y", COMPUTE)
        remaining_viewer.verify(VIEWER)
        run([controller, HERE / "coexist_browser.py", "survivor", remaining_viewer.viewer],
            cwd=remaining_viewer.work, env=browser_env)

        remaining_compute = environment("uninstall viewer")
        remaining_compute.pip("install", compute, viewer)
        remaining_compute.pip("uninstall", "-y", VIEWER)
        remaining_compute.verify(COMPUTE)
        remaining_compute.export(results)

        upgrade = environment("upgrade from November")
        upgrade.pip("install", f"{november}[viewer]")
        upgrade.verify(VIEWER)
        assert upgrade.output(upgrade.viewer, "--version").strip() == "radiomicviz 0.3.0.dev0"
        upgrade.command(upgrade.python, "-I", "-c", "import radiomicviz.whole, radiomicviz.habitat_features")
        _, legacy_results = upgrade.produce(upgrade.viewer, whole_only=True)
        manifest = legacy_results / MANIFEST
        # Follow the two installation commands in INSTALLATION_DETAILS.md.
        upgrade.pip("install", "--upgrade", viewer)
        upgrade.pip("install", compute)
        upgrade.verify(VIEWER, COMPUTE)
        upgrade.probe("migrated", mapping)
        upgrade.probe("app", manifest)
        plan = upgrade.output(upgrade.compute, "whole", "--manifest", manifest, "--dry-run", "--variant", "b32",
                              "--jobs", "1", "--allow-nonreference")
        assert "plan totals: would-resume=2" in plan, plan
        print("The split compute dry run recognized both November completions and preserved the stage options.")
        run([controller, HERE / "coexist_browser.py", "upgrade", upgrade.viewer, upgrade.python, manifest],
            cwd=upgrade.work, env=browser_env)
        print(f"All five installed coexistence scenarios passed on {sys.platform}.", flush=True)
