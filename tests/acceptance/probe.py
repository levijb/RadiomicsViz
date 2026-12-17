"""Run in the fresh viewer environment, with isolated interpreter startup."""

import importlib
import importlib.metadata as metadata
import importlib.util
import site
import sys
from pathlib import Path

assert (3, 11) <= sys.version_info[:2] <= (3, 15) and not site.ENABLE_USER_SITE  # PYTHONS in check_split.py
assert sys.prefix != sys.base_prefix
for name in ("radiomicviz", "radiomicviz.cli", "radiomicviz.viewer.app", "flask", "werkzeug",
             "click", "numpy", "nibabel", "SimpleITK"):
    location = Path(importlib.import_module(name).__file__).resolve()
    assert location.is_relative_to(Path(sys.prefix)), (name, location)
for distribution, module in (("radiomics-compute", "radiomics_compute"), ("mri-dicom-pipeline", "mri_dicom_pipeline"),
                             ("pyradiomics", "radiomics"), ("samseg", "samseg"), ("tensorflow", "tensorflow"),
                             ("scikit-learn", "sklearn"), ("scipy", "scipy"), ("PyWavelets", "pywt"),
                             ("pykwalify", "pykwalify"), ("trimesh", "trimesh"), ("playwright", "playwright")):
    try:
        metadata.distribution(distribution)
    except metadata.PackageNotFoundError:
        pass
    else:
        raise AssertionError("Unexpected distribution: " + distribution)
    assert importlib.util.find_spec(module) is None, module
for module in ("config", "export", "segmentation", "protocols", "policy", "manifest", "lesions", "whole", "voxelwise",
               "habitats", "habitat_features", "presets", "templates", "_integrity", "_platform",
               "_pyradiomics_logging", "_roi", "_summary"):
    assert importlib.util.find_spec("radiomicviz." + module) is None, module
print("Verified interpreter, viewer imports, and absent scientific distributions and modules:", sys.executable)
