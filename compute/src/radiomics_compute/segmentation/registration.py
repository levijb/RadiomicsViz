"""Same-visit rigid registration in SimpleITK physical coordinates."""

from __future__ import annotations

from math import prod
from pathlib import Path

import numpy as np
import SimpleITK as sitk

from radiomics_compute._integrity import sha256_file


REGISTRATION_RECORD_TYPE = "radiomics-compute-rigid-registration"


def registration_identity() -> dict:
    return {
        "method": "SimpleITK Euler3D rigid",
        "revision": 1,
        "software": {"SimpleITK": sitk.Version_VersionString(), "ITK": sitk.Version_ITKVersionString()},
        "coordinates": "LPS millimeters",
        "transform_direction": "fixed T1 physical point to original moving FLAIR physical point",
        "initialization": "physical identity, centered on the T1 volume",
        "metric": {"name": "Mattes mutual information", "bins": 40, "seed": 417, "samples_per_level": 150000},
        "pyramid": {"shrink_factors": [4, 2, 1], "smoothing_mm": [2.0, 1.0, 0.0]},
        "optimizer": {
            "name": "regular step gradient descent", "learning_rate": 1.5, "minimum_step": 0.01,
            "iterations_per_level": 150, "gradient_magnitude_tolerance": 1e-7, "scales": "physical shift",
            "work_units": 4,
        },
        "resample": {"reference": "T1", "interpolator": "linear", "outside_value": 0.0, "pixel_type": "float32"},
        "minimum_fixed_fov_coverage": 0.60,
    }


def register_flair(
    fixed_path: Path, moving_path: Path, registered_path: Path, transform_path: Path, coverage_path: Path,
) -> dict:
    """Write a registered image, its fixed-to-moving transform and a coverage mask."""
    settings = registration_identity()
    for path in (registered_path, transform_path, coverage_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fixed = sitk.ReadImage(str(fixed_path), sitk.sitkFloat32)
        moving = sitk.ReadImage(str(moving_path), sitk.sitkFloat32)
        for role, image in (("T1", fixed), ("FLAIR", moving)):
            if image.GetDimension() != 3 or min(image.GetSize()) < 8:
                raise ValueError(f"Rigid registration requires a 3D {role} volume with at least 8 voxels per axis.")
            stats = sitk.StatisticsImageFilter()
            stats.Execute(image)
            if not np.isfinite(stats.GetSigma()) or stats.GetSigma() <= 0:
                raise ValueError(f"Rigid registration requires intensity variation in {role}.")

        transform = sitk.Euler3DTransform()
        center = [(size - 1) / 2 for size in fixed.GetSize()]
        transform.SetCenter(fixed.TransformContinuousIndexToPhysicalPoint(center))
        support = sitk.Image(moving.GetSize(), sitk.sitkUInt8)
        support.CopyInformation(moving)
        support += 1
        # Estimate initial coverage on a regular sample of the exact fixed grid.
        stride = tuple(max(1, size // 64) for size in fixed.GetSize())
        sample = fixed[::stride[0], ::stride[1], ::stride[2]]
        before = _fraction_covered(_resample_support(support, sample, transform))
        _require_coverage(before, settings, "Initial")

        method, sampling = _registration_method(fixed, settings)
        method.SetInitialTransform(transform, inPlace=True)
        method.Execute(fixed, moving)
        metric = method.GetMetricValue()
        points = method.GetMetricNumberOfValidPoints()
        if not np.isfinite([metric, *transform.GetParameters()]).all() or points < 32:
            raise ValueError("Rigid registration did not converge to a finite transform with usable metric samples.")

        coverage = _resample_support(support, fixed, transform)
        after = _fraction_covered(coverage)
        _require_coverage(after, settings, "Registered")
        params = settings["resample"]
        registered = sitk.Resample(
            moving, fixed, transform, sitk.sitkLinear, params["outside_value"], sitk.sitkFloat32,
        )
        sitk.WriteImage(registered, str(registered_path), True)
        sitk.WriteTransform(transform, str(transform_path))
        sitk.WriteImage(coverage, str(coverage_path), True)
    except RuntimeError as exc:
        raise ValueError(f"FLAIR-to-T1 rigid registration failed: {exc}") from exc

    return {
        "record_type": REGISTRATION_RECORD_TYPE,
        "settings": settings,
        "sampling_fractions": sampling,
        "optimizer_stop": method.GetOptimizerStopConditionDescription(),
        "final_metric": metric,
        "final_valid_metric_points": points,
        "initial_fixed_fov_coverage_sampled": before,
        "registered_fixed_fov_coverage": after,
        "sha256": {
            "fixed_t1": sha256_file(fixed_path), "moving_flair": sha256_file(moving_path),
            "registered_flair": sha256_file(registered_path), "transform": sha256_file(transform_path),
            "coverage_mask": sha256_file(coverage_path),
        },
    }


def _registration_method(fixed: sitk.Image, settings: dict) -> tuple[sitk.ImageRegistrationMethod, list[float]]:
    metric = settings["metric"]
    optimizer = settings["optimizer"]
    pyramid = settings["pyramid"]
    factors = pyramid["shrink_factors"]
    sampling = [
        min(1.0, metric["samples_per_level"] / prod(max(1, size // factor) for size in fixed.GetSize()))
        for factor in factors
    ]
    method = sitk.ImageRegistrationMethod()
    method.SetNumberOfWorkUnits(optimizer["work_units"])
    method.SetMetricAsMattesMutualInformation(metric["bins"])
    if min(sampling) < 1.0:
        method.SetMetricSamplingStrategy(method.RANDOM)
        method.SetMetricSamplingPercentagePerLevel(sampling, seed=metric["seed"])
    method.SetInterpolator(sitk.sitkLinear)
    method.SetShrinkFactorsPerLevel(factors)
    method.SetSmoothingSigmasPerLevel(pyramid["smoothing_mm"])
    method.SmoothingSigmasAreSpecifiedInPhysicalUnitsOn()
    method.SetOptimizerAsRegularStepGradientDescent(
        learningRate=optimizer["learning_rate"], minStep=optimizer["minimum_step"],
        numberOfIterations=optimizer["iterations_per_level"],
        gradientMagnitudeTolerance=optimizer["gradient_magnitude_tolerance"],
    )
    method.SetOptimizerScalesFromPhysicalShift()
    return method, sampling


def _resample_support(moving_support: sitk.Image, fixed: sitk.Image, transform: sitk.Transform) -> sitk.Image:
    return sitk.Resample(moving_support, fixed, transform, sitk.sitkNearestNeighbor, 0, sitk.sitkUInt8)


def _fraction_covered(coverage: sitk.Image) -> float:
    voxels = sitk.GetArrayViewFromImage(coverage)
    return float(np.count_nonzero(voxels) / voxels.size)


def _require_coverage(fraction: float, settings: dict, phase: str) -> None:
    minimum = settings["minimum_fixed_fov_coverage"]
    if fraction < minimum:
        raise ValueError(
            f"{phase} FLAIR coverage of the T1 field of view is {fraction:.1%}; "
            f"rigid registration requires at least {minimum:.0%} overlap."
        )
