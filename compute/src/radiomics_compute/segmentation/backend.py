"""Select and preflight the exact standalone SAMSEG executable."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path


def preflight(executable: str, lesion: bool) -> dict:
    located = shutil.which(executable)
    if located is None:
        raise ValueError(f"SAMSEG executable {executable!r} is unavailable. Pass --backend /path/to/bin/run_samseg.")
    path = Path(located).resolve()
    wrapper = path.read_bytes()
    interpreter = _console_interpreter(wrapper)
    if interpreter is None:
        raise ValueError(f"Use the pip-installed run_samseg console script from the Linux Python 3.10 environment: {path}")
    probe = Path(__file__).with_name("_samseg_probe.py")
    try:
        result = subprocess.run(
            [str(interpreter), "-I", str(probe), "lesion" if lesion else "anatomy"],
            env=backend_environment(), capture_output=True, text=True, timeout=180, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"SAMSEG preflight timed out for {path}. Check its native and TensorFlow dependencies.") from exc
    if result.returncode:
        details = result.stderr.strip().splitlines() or result.stdout.strip().splitlines()
        raise ValueError(f"SAMSEG backend {path} failed preflight. {(details[-1] if details else 'No diagnostics.')}")
    try:
        identity = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise ValueError(f"SAMSEG backend {path} did not return a preflight record.") from exc
    return {
        **identity, "executable": str(path), "executable_sha256": sha256(wrapper).hexdigest(),
        "interpreter": str(interpreter),
    }


def _console_interpreter(wrapper: bytes) -> Path | None:
    lines = wrapper.decode("utf-8", errors="replace").splitlines()
    if not lines or not lines[0].startswith("#!") or b"from samseg.cli.run_samseg import main" not in wrapper:
        return None
    interpreter = Path(lines[0].removeprefix("#!"))
    # pip uses a POSIX shell trampoline if the interpreter path contains spaces.
    if interpreter == Path("/bin/sh") and len(lines) > 1 and lines[1].startswith("'''exec' "):
        words = shlex.split(lines[1].removeprefix("'''exec' "))
        if len(words) != 3 or words[1:] != ["$0", "$@"]:
            return None
        interpreter = Path(words[0])
    return interpreter if interpreter.is_absolute() and interpreter.is_file() else None


def backend_environment() -> dict[str, str]:
    # Keep the wrapper and its isolated preflight on the same import path.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    env["PYTHONNOUSERSITE"] = "1"
    env["CUDA_VISIBLE_DEVICES"] = "-1"
    return env
