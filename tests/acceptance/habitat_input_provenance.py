"""Exercise habitat input provenance with an installed compute wheel and real maps."""

from __future__ import annotations

import argparse
import gzip
import os
import shlex
import subprocess
import sys
import sysconfig
from pathlib import Path

# Use the repository's synthetic fixtures while running the CLI outside the checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from acceptance.fixtures import snapshot_tree
from acceptance.moved_bundle import (
    HABITAT_COMPLETION,
    MEAN,
    REGION,
    T1,
    edited_t1,
    project_file,
    read_json,
)
from acceptance.native import MANIFEST, THREADS, sha
from acceptance.native_fixture import write_fixture


def check_case(work: Path, *, existing: bool) -> None:
    inputs = work / "inputs"
    inputs.mkdir(parents=True)
    outputs = work / "outputs"
    cli = Path(sysconfig.get_path("scripts")) / "radiomics-compute"
    assert cli.is_file(), f"Install the compute wheel in this interpreter's environment: {cli}"
    env = {key: value for key, value in os.environ.items()
           if key not in ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE")}
    env.update(dict.fromkeys(THREADS, "1"), PYTHONHASHSEED="0", PYTHONNOUSERSITE="1")

    def run(*args: str | Path, error: str | None = None) -> str:
        command = [str(cli), *map(str, args)]
        print(f"[{work.name}] + {shlex.join(command)}", flush=True)
        result = subprocess.run(command, cwd=work, env=env, text=True, capture_output=True)
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        if error is None:
            result.check_returncode()
        else:
            assert result.returncode != 0 and error in result.stderr, result
            assert "radiomics-compute voxelwise --force" in result.stderr, result.stderr
            print(f"[{work.name}] Rejected with exit {result.returncode}.", flush=True)
        return result.stdout

    write_fixture(inputs)
    t1 = inputs / T1
    compressed = t1.with_suffix(".nii.gz")
    t1.write_bytes(gzip.decompress(compressed.read_bytes()))
    compressed.unlink()
    project = work / "project.yaml"
    run("project", "init", "--output", project)
    config = project.read_text(encoding="utf-8").replace("T1w_preprocessed.nii.gz", "T1w_preprocessed.nii")
    project_file(project, config, inputs, outputs)
    manifest_args = ("manifest", "--project", project, "--write")
    stage_args = ("--manifest", outputs / MANIFEST, "--variant", "b32", "--jobs", "1")
    run(*manifest_args)
    assert "completed: 2" in run("voxelwise", *stage_args)
    voxelwise = outputs / REGION / "radiomics/voxelwise/b32"
    t1_completion = voxelwise / "T1/completion.json"
    t1_mean_map = voxelwise / "T1" / f"{MEAN}.nrrd"
    old_record = read_json(t1_completion)
    old_mean_sha = sha(t1_mean_map)
    assert old_record["input_image"]["sha256"] == sha(t1)
    habitat_completion = outputs / HABITAT_COMPLETION
    habitat_root = outputs / REGION / "habitats"
    if existing:
        assert "completed: 1" in run("habitats", *stage_args)
        before_resume = snapshot_tree(habitat_root)
        assert "resumed: 1" in run("habitats", *stage_args)
        assert snapshot_tree(habitat_root) == before_resume
    else:
        assert not habitat_root.exists()

    maps_before = snapshot_tree(voxelwise)
    stat = t1.stat()
    original_header = t1.read_bytes()[:352]
    t1.write_bytes(edited_t1(t1))
    os.utime(t1, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert (t1.stat().st_size, t1.stat().st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)
    assert t1.read_bytes()[:352] == original_header
    edited_sha = sha(t1)
    assert edited_sha != old_record["input_image"]["sha256"]
    run(*manifest_args)
    assert snapshot_tree(voxelwise) == maps_before

    old_outputs = snapshot_tree(outputs)
    diagnostic = "stale voxelwise inputs for sub-synthetic__ses-01__lesion_001__T1: mismatched image fingerprint"
    for extra in ((), ("--force",)):
        run("habitats", *stage_args, *extra, error=diagnostic)
        assert snapshot_tree(outputs) == old_outputs
    print(f"[{work.name}] Both stale attempts refused with the output tree unchanged.", flush=True)

    assert "completed: 2" in run("voxelwise", *stage_args, "--force")
    new_record = read_json(t1_completion)
    assert new_record["input_image"]["sha256"] == edited_sha
    assert new_record["input_mask"] == old_record["input_mask"]
    assert sha(t1_mean_map) != old_mean_sha
    extra = ("--force",) if existing else ()
    assert "completed: 1" in run("habitats", *stage_args, *extra)
    assert read_json(habitat_completion)["input_voxelwise_completions"]["T1"]["sha256"] == sha(t1_completion)
    assert "resumed: 1" in run("habitats", *stage_args)
    print(f"[{work.name}] Recovered and resumed with regenerated voxelwise maps.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="new directory for disposable fixture outputs")
    work = parser.parse_args().work.resolve()
    work.mkdir()
    check_case(work / "fresh", existing=False)
    check_case(work / "existing", existing=True)
