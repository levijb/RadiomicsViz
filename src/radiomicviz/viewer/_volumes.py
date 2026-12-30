"""Volume access for the viewer: header checks, conversion, display windows and caching.

Nothing here writes to disk. NIfTI sources are usually served byte for byte. NRRD
volumes and direct label maps are converted to float32 NIfTI in memory. The affine
uses the SimpleITK geometry and an explicit LPS-to-RAS flip, so every cropped map
keeps its own origin. Display windows are computed from finite voxels and are viewer-derived.
"""

from __future__ import annotations

import gzip
import locale
import math
import os
import threading
import zlib
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
from flask import Response, send_file

LOWER_PERCENTILE = 2.0
UPPER_PERCENTILE = 98.0
_NIFTI_SUFFIXES = (".nii", ".nii.gz")
_MAX_EXACT_LABEL = 2**24  # Last integer in the contiguous exact range of float32.

if os.name == "nt":
    # ITK passes a path on as UTF-8, and only in such a locale does Windows' C library find a file with, say, an "ü" in
    # its path. Text files and the console keep their encoding. Windows before 2018 has no such locale.
    with suppress(locale.Error):
        locale.setlocale(locale.LC_CTYPE, ".UTF8")


class VolumeError(Exception):
    """A volume cannot be served; ``code`` is stable and the message holds no paths."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Geometry:
    size: tuple[int, int, int]
    spacing: tuple[float, float, float]
    origin: tuple[float, float, float]
    direction: tuple[float, ...]
    pixel_type: str
    oblique: bool
    sheared: bool

    @property
    def voxels(self) -> int:
        return int(np.prod(self.size, dtype=np.int64))

    def to_dict(self) -> dict[str, Any]:
        return {
            "size": list(self.size),
            "spacing": [float(value) for value in self.spacing],
            "origin": [float(value) for value in self.origin],
            "direction": [float(value) for value in self.direction],
            "pixel_type": self.pixel_type,
            "oblique": self.oblique,
            "sheared": self.sheared,
        }


def is_nifti(path: Path) -> bool:
    return path.name.casefold().endswith(_NIFTI_SUFFIXES)


# November's limit is checked before allocating or decompressing voxel data.
MAX_INPUT_VOXELS = 256_000_000


def read_geometry(path: Path, *, series: bool = False) -> Geometry:
    """Read only the header; refuse non-scalar, non-3-D or oversized volumes. ``series`` allows a fourth dimension."""
    import SimpleITK as sitk

    name = str(path)
    try:
        name.encode()
    except UnicodeEncodeError:  # SimpleITK would crash.
        raise VolumeError("unreadable", "ITK cannot read the file's path, because it is not valid Unicode") from None
    reader = sitk.ImageFileReader()
    reader.SetFileName(name)
    try:
        reader.ReadImageInformation()
    except RuntimeError:
        raise VolumeError("unreadable", "the volume header cannot be read") from None
    dimension = reader.GetDimension()
    if dimension != 3 and not (series and dimension == 4):
        raise VolumeError("unsupported", "only three-dimensional volumes can be displayed")
    if reader.GetNumberOfComponents() != 1:
        raise VolumeError("unsupported", "only scalar volumes can be displayed")
    size = tuple(int(value) for value in reader.GetSize()[:3])
    if math.prod(size) > MAX_INPUT_VOXELS:
        raise VolumeError("too_large", "the volume header exceeds the package safety limit")
    matrix = np.reshape(reader.GetDirection(), (dimension, dimension))[:3, :3]
    sheared = not np.allclose(matrix @ matrix.T, np.eye(3), atol=1e-4)
    oblique = not sheared and not np.allclose(np.abs(matrix), np.round(np.abs(matrix)), atol=1e-6)
    return Geometry(
        size=size,  # type: ignore[arg-type]
        spacing=tuple(float(value) for value in reader.GetSpacing()[:3]),  # type: ignore[arg-type]
        origin=tuple(float(value) for value in reader.GetOrigin()[:3]),  # type: ignore[arg-type]
        direction=tuple(matrix.ravel().tolist()),
        pixel_type=sitk.GetPixelIDValueAsString(reader.GetPixelID()),
        oblique=bool(oblique),
        sheared=bool(sheared),
    )


def ras_affine(geometry: Geometry) -> np.ndarray:
    """NIfTI (RAS) voxel-to-world affine from ITK (LPS) spacing, origin and direction."""
    direction = np.asarray(geometry.direction, dtype=np.float64).reshape(3, 3)
    lps = np.eye(4)
    lps[:3, :3] = direction @ np.diag(geometry.spacing)
    lps[:3, 3] = geometry.origin
    return np.diag([-1.0, -1.0, 1.0, 1.0]) @ lps


def read_array(path: Path) -> tuple[np.ndarray, Geometry]:
    """Return the decoded array in (x, y, z) order plus the geometry."""
    import nibabel as nib
    import SimpleITK as sitk

    from ._frames import has_stray_intercept, nifti_header

    geometry = read_geometry(path)
    try:
        image = sitk.ReadImage(str(path))
    except RuntimeError:
        raise VolumeError("unreadable", "the volume data cannot be read") from None
    array = sitk.GetArrayFromImage(image)
    if array.shape[::-1] != geometry.size:
        raise VolumeError("unreadable", "the volume data do not match the header")
    if is_nifti(path) and has_stray_intercept(nifti_header(path)):
        try:
            stored = np.asanyarray(nib.load(path, mmap=False).dataobj)
        except (OSError, EOFError, ValueError, zlib.error, nib.filebasedimages.ImageFileError,
                nib.spatialimages.HeaderDataError):
            raise VolumeError("unreadable", "the volume data cannot be read") from None
        return np.ascontiguousarray(stored.reshape(geometry.size, order="F")), geometry
    return np.ascontiguousarray(np.transpose(array, (2, 1, 0))), geometry


def nifti_bytes_from_array(array_xyz: np.ndarray, geometry: Geometry, dtype=np.float32) -> bytes:
    """Encode an (x, y, z) array as a single-file NIfTI-1 in memory."""
    import nibabel as nib

    affine = ras_affine(geometry)
    data = np.asarray(array_xyz, dtype=dtype)
    image = nib.Nifti1Image(data, affine)
    image.header.set_qform(affine, code=1)
    image.header.set_sform(affine, code=1)
    image.header.set_xyzt_units(xyz="mm")
    return image.to_bytes()


def _expanded_size(path: Path) -> tuple[int, bool]:
    """Decompressed size of a gzip file, and whether anything follows its first member."""
    size, more = 0, False
    decoder, pending = zlib.decompressobj(wbits=31), b""
    with path.open("rb") as stream:
        # Every member's end copies what follows it in the piece, so read small pieces.
        while pending := pending or stream.read(128 * 1024):
            if decoder.eof:
                more = True
                pending = pending.lstrip(b"\0")  # Padding.
                if not pending:
                    continue
                decoder = zlib.decompressobj(wbits=31)
            size += len(decoder.decompress(pending, 8 * 1024 * 1024))
            pending = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
    if not decoder.eof:
        raise EOFError
    return size, more


@dataclass(frozen=True)
class _Payload:
    geometry: Geometry
    header: Any
    start: int
    dtype: np.dtype
    rewritten: bool  # The browser would not read the file correctly as it is.


def _open_volume(path: Path):
    return (gzip.open if path.name.casefold().endswith(".gz") else open)(path, "rb")


def _nifti_payload(path: Path) -> _Payload:
    """Require the declared voxel payload before passing it to the decoder."""
    from ._frames import browser_header, nifti_affine, nifti_header

    geometry = read_geometry(path)
    header = nifti_header(path)
    offset = header["vox_offset"].item()
    try:
        start = int(offset)
        dtype = header.get_data_dtype()
    except (KeyError, ValueError, OverflowError):
        raise VolumeError("unreadable", "the volume data offset or type is invalid") from None
    if start != offset or start < len(header.binaryblock) + 4:
        raise VolumeError("unreadable", "the volume data offset is invalid")
    shape = header.get_data_shape()
    while len(shape) > 3 and shape[-1] == 1:
        shape = shape[:-1]
    if shape != geometry.size or int(header["bitpix"]) != dtype.itemsize * 8:
        raise VolumeError("unreadable", "the volume data do not match the header")
    affine, _ = nifti_affine(header, ras_affine(geometry))
    sent = browser_header(header, affine)
    more_members = False
    if path.name.casefold().endswith(".gz"):
        try:
            length, more_members = _expanded_size(path)
        except (OSError, EOFError, zlib.error):
            raise VolumeError("unreadable", "the compressed volume is truncated or corrupt") from None
    else:
        length = signature(path)[2]
    if length < start + geometry.voxels * dtype.itemsize:
        raise VolumeError("unreadable", "the volume voxel data are truncated")
    # Browsers decompress only one gzip member and refuse a file that goes on after it.
    return _Payload(geometry, sent, start, dtype, more_members or sent is not header)


def _unsupported_labels() -> VolumeError:
    return VolumeError(
        "unsupported_labels",
        f"Unsupported labels: the renderer requires integer values from "
        f"{-_MAX_EXACT_LABEL:,} through {_MAX_EXACT_LABEL:,}. "
        "Open probability or continuous data as a Quantitative map.",
    )


def _scaled_labels(raw: np.ndarray, slope: Fraction, intercept: Fraction) -> np.ndarray:
    # NIfTI scaling coefficients are binary rationals. Validate each distinct raw
    # value exactly, including fractions or large integers that a float can round.
    if raw.dtype.kind == "f" and not np.isfinite(raw).all():
        raise _unsupported_labels()
    distinct, positions = np.unique(raw, return_inverse=True)
    labels = np.empty(len(distinct), dtype=np.float32)
    for i, value in enumerate(distinct.tolist()):
        scaled = Fraction(value) * slope + intercept
        if scaled.denominator != 1 or abs(scaled.numerator) > _MAX_EXACT_LABEL:
            raise _unsupported_labels()
        labels[i] = scaled.numerator
    return labels[positions]


def _read_nifti_labels(path: Path, payload: _Payload, *, preserve_unscaled: bool = False) -> np.ndarray | None:
    from nibabel.spatialimages import HeaderDataError

    geometry, header, dtype = payload.geometry, payload.header, payload.dtype
    if dtype.kind not in "iuf" or dtype.itemsize > 8:
        raise _unsupported_labels()
    try:
        slope, intercept = header.get_slope_inter()
    except HeaderDataError:
        raise _unsupported_labels() from None
    scaled = slope is not None and (slope, intercept) != (1.0, 0.0)
    if scaled:
        slope, intercept = Fraction(slope), Fraction(intercept)
    labels = np.empty(geometry.voxels, dtype=np.float32) if scaled or not preserve_unscaled else None
    block = 64 * 1024
    try:
        with _open_volume(path) as stream:
            stream.seek(payload.start)
            for offset in range(0, geometry.voxels, block):
                count = min(block, geometry.voxels - offset) * dtype.itemsize
                data = stream.read(count)
                if len(data) != count:
                    raise VolumeError("unreadable", "the volume voxel data are truncated")
                raw = np.frombuffer(data, dtype=dtype)
                if scaled:
                    raw = _scaled_labels(raw, slope, intercept)
                else:
                    _check_label_values(raw)
                if labels is not None:
                    labels[offset:offset + raw.size] = raw
    except (OSError, EOFError, zlib.error):
        raise VolumeError("unreadable", "the volume data cannot be read") from None
    return labels.reshape(geometry.size, order="F") if labels is not None else None


def _check_label_values(array: np.ndarray) -> None:
    # Validate the decoded values before either NIfTI conversion or WebGL sampling
    # can round them. Compare extrema in the original dtype.
    if (
        array.dtype.kind not in "iuf"
        or not (-_MAX_EXACT_LABEL <= array.min() and array.max() <= _MAX_EXACT_LABEL)
        or (array.dtype.kind == "f" and not np.equal(array, np.trunc(array)).all())
    ):
        raise _unsupported_labels()


def display_window(array: np.ndarray, *, kind: str) -> dict[str, Any]:
    """Robust, viewer-derived display window from finite voxels.

    Images use finite non-zero voxels (background is often exactly 0); feature maps use
    every finite voxel (they are NaN outside the region). Constant, all-non-finite and
    infinite values are handled explicitly.
    """
    values = np.asarray(array, dtype=np.float64)
    finite = np.isfinite(values)
    n_finite = int(finite.sum())
    result: dict[str, Any] = {
        "n_voxels": int(values.size),
        "n_finite": n_finite,
        "n_nonfinite": int(values.size - n_finite),
        "n_positive_infinite": int(np.isposinf(values).sum()),
        "n_negative_infinite": int(np.isneginf(values).sum()),
        "percentiles": [LOWER_PERCENTILE, UPPER_PERCENTILE],
        "basis": "finite non-zero voxels" if kind == "image" else "finite voxels",
        "viewer_derived": True,
    }
    selected = values[finite]
    if kind == "image":
        nonzero = selected[selected != 0]
        if nonzero.size:
            selected = nonzero
    if selected.size == 0:
        result.update(
            min=None, max=None, p_lo=None, p_hi=None, constant=False, all_nonfinite=True,
            cal_min=0.0, cal_max=1.0,
        )
        return result
    vmin, vmax = float(selected.min()), float(selected.max())
    p_lo, p_hi = (float(value) for value in np.percentile(selected, [LOWER_PERCENTILE, UPPER_PERCENTILE]))
    constant = vmax <= vmin
    cal_min, cal_max = p_lo, p_hi
    if constant:
        half = max(abs(vmin) * 0.05, 0.5)
        cal_min, cal_max = vmin - half, vmin + half
    elif cal_max <= cal_min:
        cal_min, cal_max = vmin, vmax
    result.update(
        min=vmin, max=vmax, p_lo=p_lo, p_hi=p_hi, constant=constant, all_nonfinite=False,
        cal_min=cal_min, cal_max=cal_max,
    )
    return result


def label_counts(array: np.ndarray) -> dict[str, int]:
    values = np.asarray(array)
    finite = values[np.isfinite(values)] if values.dtype.kind == "f" else values.reshape(-1)
    labels, counts = np.unique(finite, return_counts=True)
    return {str(int(label)) if float(label).is_integer() else str(float(label)): int(count)
            for label, count in zip(labels, counts)}


class ByteLRU:
    """Thread-safe least-recently-used cache capped by total bytes."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = int(max_bytes)
        self._items: OrderedDict[Any, tuple[Any, int]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            self._items.move_to_end(key)
            return item[0]

    def put(self, key: Any, value: Any, size: int) -> None:
        if size > self.max_bytes:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= old[1]
            self._items[key] = (value, size)
            self._bytes += size
            while self._bytes > self.max_bytes and self._items:
                _, (_, evicted) = self._items.popitem(last=False)
                self._bytes -= evicted

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    @property
    def size_bytes(self) -> int:
        with self._lock:
            return self._bytes


def signature(path: Path) -> tuple[str, int, int]:
    """Filesystem metadata used for volume cache keys."""
    try:
        stat = path.stat()
    except OSError:
        raise VolumeError("missing", "the file does not exist") from None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _require_geometry(actual: Geometry, expected: Geometry | None) -> None:
    if expected is not None and actual != expected:
        raise VolumeError("changed", "File geometry changed. Select the layer again to review its geometry.")


def volume_response(kind: str, payload: bytes | Path) -> Response:
    """Send what ``VolumeStore.layer`` returned, without the file's name: blind mode hides it."""
    if kind == "file":
        return send_file(payload, mimetype="application/octet-stream", download_name="volume",
                         conditional=False, etag=False, max_age=0)
    return Response(payload, mimetype="application/octet-stream")


class VolumeStore:
    """Serve layer bytes and display statistics with a byte-capped memory cache."""

    def __init__(self, cache_mb: int = 512) -> None:
        self._cache = ByteLRU(max(16, int(cache_mb)) * 1024 * 1024)
        self._validated: dict[tuple, Geometry] = {}
        self._lock = threading.Lock()
        self._generation = 0

    def invalidate(self, generation: int) -> None:
        with self._lock:
            self._generation = generation
            self._validated.clear()
            self._cache.clear()

    def layer(
        self, path: Path, *, expected_geometry: Geometry | None = None, label_map: bool = False,
        mask: bool = False, generation: int | None = None,
    ) -> tuple[str, bytes | Path, Geometry]:
        """Return ``("file", path, geometry)`` for NIfTI or ``("bytes", data, geometry)``."""
        source_is_nifti = is_nifti(path)
        cache_key = ("nifti", signature(path), expected_geometry, label_map, mask)
        with self._lock:
            generation = self._generation if generation is None else generation
            current = generation == self._generation
            geometry = self._validated.get(cache_key) if current else None
            cached = self._cache.get(cache_key) if current else None
        if geometry is not None:
            return "file", path, geometry
        if cached is not None:
            return "bytes", cached[0], cached[1]
        if source_is_nifti:
            payload = _nifti_payload(path)
            geometry = payload.geometry
            array = None
            if label_map or mask:
                array = _read_nifti_labels(path, payload, preserve_unscaled=mask and not label_map)
            else:
                read_array(path)
        else:
            array, geometry = read_array(path)
            if label_map:
                _check_label_values(array)
        _require_geometry(geometry, expected_geometry)
        if array is not None:
            data = nifti_bytes_from_array(array, geometry)
        elif payload.rewritten:
            data = payload.header.binaryblock
            # gzip.decompress() would copy the rest of the file for each of the many members that bgzip writes.
            with _open_volume(path) as stream:
                stream.seek(len(data))
                data += stream.read(payload.start + geometry.voxels * payload.dtype.itemsize - len(data))
        else:
            with self._lock:
                if generation == self._generation:
                    self._validated[cache_key] = geometry
            return "file", path, geometry
        with self._lock:
            if generation == self._generation:
                self._cache.put(cache_key, (data, geometry), len(data))
        return "bytes", data, geometry

    def centroid(self, path: Path, label: int | None) -> list[float] | None:
        """World (RAS, mm) centroid of the labelled voxels; viewer-derived."""
        key = ("centroid", label, signature(path))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        array, geometry = read_array(path)
        selected = array == label if label is not None else array > 0
        if not selected.any():
            return None
        index = np.argwhere(selected).mean(axis=0)
        world = ras_affine(geometry) @ np.append(index, 1.0)
        result = [float(value) for value in world[:3]]
        self._cache.put(key, result, 256)
        return result

    def stats(self, path: Path, kind: str) -> dict[str, Any]:
        key = ("stats", kind, signature(path))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        array, geometry = read_array(path)
        if kind in {"region_mask", "habitat_mask_cropped", "habitat_mask_source_grid"}:
            result: dict[str, Any] = {"labels": label_counts(array), "viewer_derived": True}
        else:
            result = display_window(array, kind="image" if kind == "image" else "map")
        result["geometry"] = geometry.to_dict()
        self._cache.put(key, result, 4096)
        return result
