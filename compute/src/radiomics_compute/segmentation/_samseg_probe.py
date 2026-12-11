"""Run in the standalone backend's interpreter. No Compute imports here."""

from __future__ import annotations

import gzip
import hashlib
import json
import platform
import sys
from importlib import metadata
from pathlib import Path

VERSION = "0.4a0"
ATLAS_NAME = "20Subjects_smoothing2_down2_smoothingForAffine2"
ATLAS_FILES = (
    "compressionLookupTable.txt", "sharedGMMParameters.txt", "modifiedFreeSurferColorLUT.txt",
    "template.nii.gz", "atlasForAffineRegistration.txt.gz", "atlas_level1.txt.gz", "atlas_level2.txt.gz",
)
LESION_FILES = (
    "lesion_alphas.npz", "VAE/VAEInfo.npz", "VAE/checkpoint", "VAE/model.ckpt.index",
    "VAE/model.ckpt.meta", "VAE/model.ckpt.data-00000-of-00001",
)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _resources(root: Path, names: tuple[str, ...]) -> dict[str, str]:
    files = {}
    for name in names:
        path = root / name
        with (gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")) as stream:
            if not stream.read(1):
                raise ValueError(f"Empty resource: {path}")
            if path.suffix == ".gz":
                # Read through EOF so truncated atlas data fails in preflight.
                for _ in iter(lambda: stream.read(1024 * 1024), b""):
                    pass
        files[name] = _digest(path)
    return files


def _lesion_resources(root: Path) -> dict:
    try:
        import numpy as np
        import tensorflow as tf
        from samseg.VAE import VAE

        if not callable(VAE) or not callable(tf.compat.v1.train.import_meta_graph):
            raise ValueError("TensorFlow v1 graph support is missing")
        files = _resources(root, LESION_FILES)
        with np.load(root / "lesion_alphas.npz") as priors:
            for level in (1, 2):
                prior = priors[f"lesion_alphas_level_{level}.npy"]
                if prior.ndim != 1 or not prior.size or not np.isfinite(prior).all():
                    raise ValueError(f"Unreadable lesion priors at atlas level {level}")
        with np.load(root / "VAE/VAEInfo.npz") as info:
            if not info.files or any(not info[key].size for key in info.files):
                raise ValueError("Unreadable VAE configuration")
        checkpoint = tf.compat.v1.train.latest_checkpoint(str(root / "VAE"))
        if checkpoint != str(root / "VAE/model.ckpt"):
            raise ValueError("Expected the packaged VAE model.ckpt checkpoint")
        reader = tf.train.load_checkpoint(checkpoint)
        variables = reader.get_variable_to_shape_map()
        if not variables:
            raise ValueError("Empty VAE checkpoint")
        for variable in variables:
            reader.get_tensor(variable)
        with tf.Graph().as_default():
            if tf.compat.v1.train.import_meta_graph(checkpoint + ".meta") is None:
                raise ValueError("VAE graph has no checkpoint saver")
        return {"path": str(root), "files": files, "tensorflow": tf.__version__}
    except Exception as exc:
        raise ValueError(
            "Lesion preflight failed. Install tensorflow-cpu==2.15.1 in the SAMSEG Python 3.10 "
            "environment and restore the wheel's Lesion_Components priors and VAE checkpoint. "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def probe(lesion: bool) -> dict:
    if sys.platform != "linux" or platform.machine() != "x86_64" or sys.version_info[:2] != (3, 10):
        raise ValueError("SAMSEG requires the standalone Linux/WSL x86-64 Python 3.10 wheel.")
    dist = metadata.distribution("samseg")
    if dist.version != VERSION:
        raise ValueError(f"Expected samseg=={VERSION}, found {dist.version}.")
    wheel = dist.read_text("WHEEL") or ""
    tags = [line.removeprefix("Tag: ") for line in wheel.splitlines() if line.startswith("Tag: ")]
    record = dist.read_text("RECORD")
    entry = next(ep for ep in dist.entry_points if ep.name == "run_samseg" and ep.group == "console_scripts")
    if "cp310-cp310-manylinux_2_28_x86_64" not in tags or not record or entry.value != "samseg.cli.run_samseg:main":
        raise ValueError("Install the official cp310 manylinux x86-64 SAMSEG 0.4a0 wheel.")

    try:
        import nibabel as nib
        import samseg
        from samseg.cli.run_samseg import main
        from samseg.gems import gemsbindings

        root = Path(dist.locate_file("samseg")).resolve()
        native = Path(gemsbindings.__file__).resolve()
        if (
            Path(samseg.__file__).resolve().parent != root or not native.is_relative_to(root)
            or native.suffix != ".so" or not callable(main)
        ):
            raise ValueError("Unexpected SAMSEG module or GEMS extension location")
        samseg.gems.setGlobalDefaultNumberOfThreads(1)
        atlas = root / "atlas" / ATLAS_NAME
        resources = _resources(atlas, ATLAS_FILES)
        template = nib.load(atlas / "template.nii.gz")
        if len(template.shape) != 3:
            raise ValueError("Expected a 3D atlas template")
        labels = {}
        for line in (atlas / "compressionLookupTable.txt").read_text(encoding="utf-8").splitlines():
            if line.strip():
                number, _, name, *_ = line.split()
                labels[name] = int(number)
        if not labels or len(labels) != len(set(labels.values())):
            raise ValueError("Invalid atlas compression lookup table")
    except Exception as exc:
        raise ValueError(
            "SAMSEG native/atlas preflight failed. Reinstall the official samseg==0.4a0 wheel "
            f"and its Python dependencies. {type(exc).__name__}: {exc}"
        ) from exc
    lesion_atlas = _lesion_resources(root / "atlas" / "Lesion_Components") if lesion else None
    if lesion:
        # createLesionAtlas in 0.4a0 replaces these anatomy classes with label 99.
        labels.pop("WM-hypointensities")
        labels.pop("non-WM-hypointensities")
        labels["Lesions"] = 99
    direct_url = json.loads(dist.read_text("direct_url.json") or "{}")
    return {
        "version": dist.version,
        "python": sys.version.split()[0],
        "wheel": {
            "tags": tags,
            "record_sha256": hashlib.sha256(record.encode("utf-8")).hexdigest(),
            "archive_sha256": direct_url.get("archive_info", {}).get("hashes", {}).get("sha256"),
        },
        "dependencies": {name: metadata.version(name) for name in ("surfa", "numpy", "scipy", "nibabel", "scikit-learn")},
        "native_extension": {"path": str(native), "sha256": _digest(native)},
        "package_code": {
            str(item): _digest(Path(dist.locate_file(item))) for item in (dist.files or ())
            if item.parts[0] == "samseg" and item.suffix == ".py" and "tests" not in item.parts
        },
        "atlas": {"path": str(atlas), "files": resources, "lesion_components": lesion_atlas},
        "labels": labels,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(probe(sys.argv[1] == "lesion"), sort_keys=True))
    except Exception as error:
        sys.exit(f"SAMSEG preflight: {type(error).__name__}: {error}")
