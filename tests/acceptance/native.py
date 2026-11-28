"""Run the original and split wheels in separate pinned Linux environments."""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

NOVEMBER = "49c0aa6d7213b6a02d82ac51495d4e613c558fd9"
MANIFEST = Path("manifest/regions_manifest.csv")
HERE = Path(__file__).resolve().parent
THREADS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS",
           "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS")
SCIENTIFIC_TESTS = ("cli", "config", "manifest", "protocol", "lesions", "whole", "voxelwise",
                    "habitats", "habitat_features", "pyradiomics_logging", "package")
VERSION_PROBE = """import importlib.metadata as m, json, platform, re, sys, sysconfig
versions = {re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower(): d.version for d in m.distributions()}
print(json.dumps({"python": platform.python_version(), "prefix": sys.prefix,
                  "site": sysconfig.get_path("purelib"), "versions": versions}, sort_keys=True))
"""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root):
    return {str(path.relative_to(root)): sha(path) for path in sorted(root.rglob("*")) if path.is_file()}


def verify_list(root, listing):
    for line in listing.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        path = (root / relative).resolve()
        assert path.is_relative_to(root) and sha(path) == digest, path


def write_explicit(path, listing):
    urls = [line for line in listing.splitlines() if line.startswith("https://")]
    assert urls, "Conda did not list any explicit package URLs."
    path.write_text("@EXPLICIT\n" + "\n".join(urls) + "\n", encoding="utf-8")


def package_members(wheel, namespace):
    from email import message_from_bytes
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        meta, = [name for name in members if name.endswith(".dist-info/METADATA")]
        desc = message_from_bytes(archive.read(meta))
        assert desc["Name"] == "radiomics-compute"
        assert all(name.startswith((namespace + "/", meta.split("/")[0] + "/")) for name in members)
        assert not any("viewer" in name for name in members)
        assert not any("flask" in req.lower() or "werkzeug" in req.lower() for req in desc.get_all("Requires-Dist"))
    print("Compute wheel package boundary verified.", flush=True)


class NativeRun:
    def __init__(self, root, work, mamba, run, inspect_viewer):
        self.root = root
        self.work = work
        self.wheels = work / "wheels"
        self.wheels.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k not in
                    ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE", "VIRTUAL_ENV", "CONDA_PREFIX")}
        self.env.update({key: "1" for key in THREADS})
        self.env.update(PYTHONHASHSEED="0", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                        PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONUTF8="1",
                        MAMBA_ROOT_PREFIX=str(work / "mamba"))
        self.run = run
        self.inspect_viewer = inspect_viewer
        self.mamba = mamba or shutil.which("micromamba")
        if not self.mamba:
            tools = work / "tools"
            tools.mkdir()
            archive = tools / "micromamba.tar.bz2"
            url = "https://micro.mamba.pm/api/micromamba/linux-64/latest"
            print(f"+ download {url}", flush=True)
            urllib.request.urlretrieve(url, archive)
            with tarfile.open(archive) as compressed:
                self.mamba = tools / "micromamba"
                with compressed.extractfile("bin/micromamba") as source, self.mamba.open("wb") as target:
                    shutil.copyfileobj(source, target)
            self.mamba.chmod(0o700)

    def command(self, *args, cwd=None):
        self.run(args, cwd=cwd or self.work, env=self.env)

    def output(self, *args):
        return subprocess.check_output(args, cwd=self.work, env=self.env, text=True)

    def git(self, *args):
        return ("git", "--no-optional-locks", "-c", f"safe.directory={self.root}", "-C", self.root, *args)

    def install_env(self, prefix, pins, explicit=None):
        args = ["--file", explicit] if explicit else [
            "--override-channels", "--strict-channel-priority", "-c", "conda-forge",
            "python=3.10.10", "simpleitk=2.5.5", "pip",
        ]
        self.command(self.mamba, "create", "--yes", "-p", prefix, *args)
        python = prefix / "bin/python"
        self.command(python, "-m", "pip", "install", "-r", pins)
        return python

    def wheel(self, python, source):
        before = set(self.wheels.glob("*.whl"))
        self.command(python, "-m", "hatchling", "build", "-t", "wheel", "-d", self.wheels, cwd=source)
        wheel, = set(self.wheels.glob("*.whl")) - before
        print(f"Built {wheel} SHA-256 {sha(wheel)}", flush=True)
        return wheel

    def installed(self, python, wheel):
        self.command(python, "-m", "pip", "install", "--no-deps", wheel)
        self.command(python, "-m", "pip", "check")

    def verified(self, python, producer):
        inventory = json.loads(self.output(python, "-B", "-I", "-c", VERSION_PROBE))
        assert inventory["python"] == "3.10.10" and Path(inventory["prefix"]) == python.parent.parent
        dependencies = inventory["versions"]
        scientific = {"pyradiomics": "3.0.1", "simpleitk": "2.5.5", "numpy": "1.26.4",
                      "pywavelets": "1.8.0", "scipy": "1.11.4", "scikit-learn": "1.1.3"}
        assert all(dependencies.get(name) == version for name, version in scientific.items()), dependencies
        assert not {"flask", "werkzeug"} & dependencies.keys()
        assert dependencies.get("radiomicsviz" if producer == "radiomicviz" else "radiomics-compute")
        absent = "radiomicsviz" if producer == "radiomics_compute" else "radiomics-compute"
        assert absent not in dependencies
        if producer == "radiomics_compute":
            self.command(python, "-B", "-I", "-c",
                         "import importlib.util as u; assert u.find_spec('radiomicviz') is None; "
                         "import radiomics, radiomics_compute; assert radiomics._cmatrices")
            self.command(python, "-m", "radiomics_compute", "--version")
        (self.work / f"{producer}-environment.json").write_text(json.dumps(inventory, indent=2) + "\n")
        return inventory

    def produce(self, executable, work, inputs, config=None):
        project = work / "project.yaml"
        out = work / "results"
        out.mkdir()
        if config is None:
            self.command(executable, "project", "init", "-o", project, cwd=work)
            config = project.read_text(encoding="utf-8")
        for field, path in (("data_root", inputs), ("output_root", out)):
            config, count = re.subn(rf"^{field}:.*$", lambda _: f"{field}: {json.dumps(str(path))}", config, flags=re.M)
            assert count == 1, field
        project.write_text(config, encoding="utf-8")
        self.command(executable, "manifest", "--project", project, "--write", cwd=work)
        for stage in ("whole", "voxelwise", "habitats", "habitat-features"):
            self.command(executable, stage, "--manifest", out / MANIFEST, "--variant", "b32", "--jobs", "1", cwd=work)
        self.command(executable, "habitat-features", "--manifest", out / MANIFEST, "--variant", "b32", "--summarize",
                     cwd=work)
        return config


def check_native(root, work, reference, mamba, run, inspect_viewer):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise SystemExit("native-3d needs Linux x86-64 (including Ubuntu under WSL 2).")
    work = work.expanduser().resolve() if work else Path(tempfile.mkdtemp(prefix="radiomics-native-3d-")).resolve()
    if work.is_relative_to(root):
        raise SystemExit("Use a native check work directory outside the checkout.")
    if reference:
        reference = reference.expanduser().resolve(strict=True)
        if work.is_relative_to(reference) or reference.is_relative_to(work):
            raise SystemExit("Keep the saved November reference separate from the native check work directory.")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise SystemExit("Use an empty native check work directory.")
    print(f"Native check files: {work}", flush=True)
    job = NativeRun(root, work, mamba, run, inspect_viewer)
    settings = {"jobs": 1, "variant": "b32", "python_hash_seed": job.env["PYTHONHASHSEED"],
                "threads": {name: job.env[name] for name in THREADS}, "november_revision": NOVEMBER}
    (work / "run-settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    candidate = work / "candidate"
    candidate.mkdir()
    pins = work / "pip-pins.txt"
    explicit = work / "conda-explicit.txt"
    if reference:
        records = reference / "records"
        assert (records / "revision.txt").read_text().splitlines()[0] == NOVEMBER
        for name in ("inputs", "wheels", "outputs"):
            verify_list(reference, records / f"{name}.sha256")
        write_explicit(explicit, (records / "conda-explicit.txt").read_text())
        pins.write_text("\n".join(line for line in (records / "pip-freeze.txt").read_text().splitlines()
                                  if "==" in line and not line.lower().startswith(("radiomicsviz==", "pyradiomics==")))
                        + "\n")
        pyradiomics, = (reference / "wheel").glob("pyradiomics-3.0.1-*.whl")
        original_wheel, = (reference / "wheel").glob("radiomicsviz-0.3.0.dev0-*.whl")
        candidate_python = job.install_env(candidate / "env", pins, explicit)
        job.installed(candidate_python, pyradiomics)
    else:
        pins.write_text("\n".join(line.strip()[2:] for line in (root / "environment.yml").read_text().splitlines()
                                  if line.strip().startswith("- ") and "==" in line) + "\n")
        candidate_python = job.install_env(candidate / "env", pins)
        write_explicit(explicit, job.output(job.mamba, "list", "--explicit", "-p", candidate / "env"))
        job.command(candidate_python, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                    "pyradiomics==3.0.1", "-w", job.wheels)
        pyradiomics, = job.wheels.glob("pyradiomics-3.0.1-*.whl")
        pip_freeze = job.output(candidate_python, "-m", "pip", "freeze", "--all")
        pins.write_text("\n".join(line for line in pip_freeze.splitlines() if "==" in line) + "\n")
        job.installed(candidate_python, pyradiomics)
        reference = work / "november"
        reference.mkdir()
        reference_python = job.install_env(reference / "env", pins, explicit)
        job.installed(reference_python, pyradiomics)
        source = reference / "source"
        source.mkdir()
        archive = reference / "tracked-november.tar"
        job.command(*job.git("archive", "--format=tar", "-o", archive, NOVEMBER))
        job.command("tar", "-xf", archive, "-C", source)
        original_wheel = job.wheel(reference_python, source)
        job.installed(reference_python, original_wheel)
        inputs = reference / "inputs"
        inputs.mkdir()
        job.command(reference_python, "-B", "-I", HERE / "native_fixture.py", inputs)
        inventory = snapshot(inputs)
        for path in inputs.rglob("*"):
            path.chmod(0o500 if path.is_dir() else 0o400)
        job.produce(reference_python.parent / "radiomicviz", reference, inputs)
        assert snapshot(inputs) == inventory

    reference_python = reference / "env/bin/python"
    known = job.verified(reference_python, "radiomicviz")
    inputs = Path(json.loads((reference / "results" / MANIFEST.with_name("run_metadata.json")).read_text())["data_root"])
    assert inputs.resolve().is_relative_to(reference), inputs
    before_inputs = snapshot(inputs)
    before_reference = snapshot(reference / "results")
    assert len(before_inputs) == 3
    source_state = {
        "git_head": job.output(*job.git("rev-parse", "HEAD")).strip(),
        "git_dirty": bool(job.output(*job.git("status", "--porcelain=v1", "--untracked-files=normal")).strip()),
    }
    wheel = job.wheel(candidate_python, root / "compute")
    candidate_record = {"path": str(wheel), "sha256": sha(wheel), **source_state}
    (work / "candidate-wheel.json").write_text(json.dumps(candidate_record, indent=2) + "\n")
    print("Candidate wheel provenance:", json.dumps(candidate_record), flush=True)
    package_members(wheel, "radiomics_compute")
    job.installed(candidate_python, wheel)
    actual = job.verified(candidate_python, "radiomics_compute")
    assert {k: v for k, v in known["versions"].items() if k != "radiomicsviz"} == {
        k: v for k, v in actual["versions"].items() if k != "radiomics-compute"
    }, (known["versions"], actual["versions"])
    (work / "wheel-hashes.json").write_text(json.dumps({str(path): sha(path) for path in
                                                       (original_wheel, pyradiomics, wheel)}, indent=2) + "\n")
    (work / "input-hashes.json").write_text(json.dumps(before_inputs, indent=2) + "\n")
    exe = candidate_python.parent / "radiomics-compute"
    job.produce(exe, candidate, inputs, (reference / "project.yaml").read_text(encoding="utf-8"))
    candidate_out = candidate / "results"
    t1, = inputs.rglob("*T1w_preprocessed.nii.gz")
    roi, = inputs.rglob("lesion_001.nii.gz")
    job.command(candidate_python, "-B", "-I", HERE / "native_compare.py", reference / "results", candidate_out,
                Path(known["site"]) / "radiomicviz", Path(actual["site"]) / "radiomics_compute", t1, roi, work / "parity.json")

    before_candidate = snapshot(candidate_out)
    bundle = work / "bundle"
    job.command(exe, "export", "--manifest", candidate_out / MANIFEST, "--output", bundle, "--include-source", "T1")
    materialized = work / "materialized-roi"
    job.command(candidate_python, HERE / "native_materialized.py", "produce", exe, materialized)
    viewer_wheel = job.wheel(candidate_python, root)
    job.inspect_viewer(viewer_wheel)
    job.command(candidate_python, "-m", "venv", work / "viewer")
    viewer = work / "viewer/bin/python"
    job.command(viewer, "-m", "pip", "install", viewer_wheel)
    job.command(viewer, "-m", "pip", "check")
    job.command(viewer, "-B", "-I", HERE / "probe.py")
    job.command(candidate_python, "-m", "venv", work / "browser")
    browser = work / "browser/bin/python"
    job.command(browser, "-m", "pip", "install", "playwright==1.65.2", "nibabel>=5.4,<5.5",
                "numpy==1.26.4", "SimpleITK>=2.5,<2.6")
    browser_env = job.env.copy()
    if libraries := browser_env.get("RADIOMICS_CHROMIUM_LIBRARIES"):
        browser_env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (libraries, browser_env.get("LD_LIBRARY_PATH"))))
    run([browser, "-m", "playwright", "install", "chromium"], cwd=work, env=browser_env)
    run([browser, HERE / "native_browser.py", viewer.parent / "radiomicviz", bundle, candidate_out, inputs, work],
        cwd=work, env=browser_env)
    run([browser, HERE / "native_materialized.py", "view", viewer.parent / "radiomicviz", materialized],
        cwd=work, env=browser_env)
    assert snapshot(candidate_out) == before_candidate
    assert snapshot(inputs) == before_inputs and snapshot(reference / "results") == before_reference
    scientific_tests = [root / "tests" / f"test_{name}.py" for name in SCIENTIFIC_TESTS]
    job.command(candidate_python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *scientific_tests)
    print(f"Verified {wheel} SHA-256 {sha(wheel)}", flush=True)
