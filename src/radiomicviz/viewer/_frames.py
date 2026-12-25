"""Read one scalar NIfTI frame with bounded gzip expansion and decoded storage."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import os
from pathlib import Path
import socket
import threading
import time
import zlib

import nibabel as nib
import numpy as np
from flask import Response

from ._volumes import Geometry, MAX_INPUT_VOXELS, VolumeError, signature


MIB = 1024**2
BLOCK = 4096
# A zlib window plus space for compressed input, output slices and header buffers.
SCRATCH = 64 * 1024
RENDER_DTYPES = {"u1", "i2", "u2", "i4", "f4", "f8"}
LABEL_DTYPES = {"u1", "i2", "u2"}
# Expanded blocks between checks that the browser still wants the frame.
CLIENT_CHECK_BLOCKS = 64
# For the display range of a sequence: frames that are measured, bytes that are read of an uncompressed image (it can
# be far larger than one frame, and lie on a slow drive), and ranges that are remembered.
MEASURED_FRAMES = 4096
SAMPLED_BYTES = 16 * MIB
REMEMBERED_RANGES = 64
# NiiVue takes the lowest and highest of fewer values than this.
FEWEST_VALUES = 25
# How long a range is used before it is measured again, when a part of the sequence could not be read, or nothing.
RETRY_SECONDS = 30
RETRY_SOON_SECONDS = 2
# Some programs record this for data of any type, so NiiVue uses it only for 8-bit data.
IGNORED_RANGE = (0, 255)
MAX_BROWSER_FRAME_COUNT = 2**53 - 1


class _Inflate:
    def __init__(self, stream, expanded_bound):
        self.stream = stream
        self.decoder = zlib.decompressobj(wbits=31)
        self.pending = b""
        self.expanded = 0
        self.encoded_left = expanded_bound + max(SCRATCH, expanded_bound // 16)

    def read(self, count):
        result = bytearray()
        while len(result) < count:
            if self.decoder.eof:
                # Some compressors, such as bgzip, write several gzip members one after another.
                self.pending = self.decoder.unused_data
                self.decoder = zlib.decompressobj(wbits=31)
            if not self.pending:
                if self.encoded_left == 0:
                    raise VolumeError("too_large", "compressed input exceeds the frame read limit")
                self.pending = self.stream.read(min(BLOCK, self.encoded_left))
                if not self.pending:
                    break
                self.encoded_left -= len(self.pending)
            data = self.decoder.decompress(self.pending, count - len(result))
            self.pending = self.decoder.unconsumed_tail
            self.expanded += len(data)
            result.extend(data)
        return result


def _require_client(client):
    """Stop work for a browser that has closed its connection. ``client`` is the request's socket."""
    if client is None:
        return
    timeout = client.gettimeout()
    try:
        client.setblocking(False)
        closed = not client.recv(1, socket.MSG_PEEK)
        client.settimeout(timeout)
    except BlockingIOError:
        client.settimeout(timeout)
        return
    except OSError:
        closed = True
    if closed:
        raise VolumeError("cancelled", "the browser cancelled this frame")


def _read_exact(reader, size):
    data = reader.read(size)
    if len(data) != size:
        raise VolumeError("unreadable", "the NIfTI data are truncated")
    return data


def _skip(reader, count, client):
    for pos in range(0, count, BLOCK):
        if pos % (BLOCK * CLIENT_CHECK_BLOCKS) == 0:
            _require_client(client)
        _read_exact(reader, min(BLOCK, count - pos))


def _read_into(target, reader, client):
    """Fill a memoryview, and stop when the browser no longer wants the frame."""
    for pos in range(0, len(target), BLOCK):
        if pos % (BLOCK * CLIENT_CHECK_BLOCKS) == 0:
            _require_client(client)
        length = min(BLOCK, len(target) - pos)
        target[pos:pos + length] = _read_exact(reader, length)


def nifti_header(path):
    """Probe only the fixed header, including in a gzip file."""
    try:
        with path.open("rb") as stream:
            reader = _Inflate(stream, 540) if path.name.lower().endswith(".gz") else stream
            prefix = _read_exact(reader, 4)
            sizes = {348: nib.Nifti1Header, 540: nib.Nifti2Header}
            size = next((int.from_bytes(prefix, order) for order in ("little", "big")
                         if int.from_bytes(prefix, order) in sizes), None)
            if size is None:
                raise VolumeError("unreadable", "the NIfTI header cannot be read")
            raw = bytes(prefix + _read_exact(reader, size - 4))
        header = sizes[size](raw, check=False)
        if header["magic"].item() != header.single_magic:
            raise VolumeError("unsupported", "choose a single-file NIfTI volume")
        return header
    except FileNotFoundError:
        raise VolumeError("missing", "the volume file is missing") from None
    except (OSError, ValueError, zlib.error, nib.spatialimages.HeaderDataError):
        raise VolumeError("unreadable", "the NIfTI header cannot be read") from None


def nifti_transform(header):
    try:
        sform, scode = header.get_sform(coded=True)
        qform, qcode = header.get_qform(coded=True)
        transform = qform if qcode > scode else sform
        units = header.get_xyzt_units()[0]
    except (ValueError, KeyError, nib.spatialimages.HeaderDataError):
        raise VolumeError("geometry", "invalid NIfTI transform") from None
    if units not in {"unknown", "mm"}:
        raise VolumeError("units", "the viewer requires millimetre coordinates")
    if transform is None or not np.isfinite(transform).all():
        raise VolumeError("geometry", "missing or invalid NIfTI transform")
    return transform, units


def _recorded_transforms(header):
    """The sform and the qform, if the file has them, with the recorded voxel size."""
    for transform, code in (header.get_sform(coded=True), header.get_qform(coded=True)):
        if code:
            with np.errstate(divide="ignore", invalid="ignore"):  # An empty transform agrees with nothing.
                transform[:3, :3] *= header.get_zooms()[:3] / np.linalg.norm(transform[:3, :3], axis=0)
            yield transform


def nifti_affine(header, itk=None):
    """Where ITK places a volume, if the browser would place it there too.

    If ITK cannot read the file, ``itk`` is None, and all that the file records about its position has to agree.
    """
    affine, units = nifti_transform(header)
    size = np.linalg.norm(affine[:3, :3], axis=0)
    # Together, the steps along an axis may differ by a tenth of a voxel.
    limit = size.min() / 10
    step = limit / np.maximum(np.array(header.get_data_shape()[:3]) - 1, 1)
    turn = 0
    if header["qform_code"] and sum(float(header["quatern_" + axis]) ** 2 for axis in "bcd") > 1 - 1e-5:
        # A qform holds three of a quaternion's four parts. These leave almost nothing for the fourth, so their rounding
        # can turn the volume by up to 0.08 degrees.
        turn = 1.4e-3 * size
    for other in _recorded_transforms(header) if itk is None else [itk]:
        difference = np.abs(other - affine)
        if not ((np.abs(np.linalg.norm(other[:3, :3], axis=0) - size) <= step).all()
                and (difference[:3, :3] <= step + turn).all() and (difference[:3, 3] <= limit).all()):
            raise VolumeError("geometry", "ITK and the browser would place this file differently, "
                              "because its sform, qform or voxel size (pixdim) disagree")
    return affine if itk is None else itk, units


def browser_header(header, affine):
    """The header to send: a copy with this transform as its sform, unless the browser reads the same one anyway.

    A qform is always replaced. NiiVue takes the root of what its quaternion leaves of 1, and if rounding makes that
    negative, it draws the volume straight and at the origin.
    """
    if header["qform_code"] <= header["sform_code"] and np.allclose(header.get_sform(), affine, rtol=0, atol=1e-5):
        return header
    header = header.copy()
    header["sform_code"] = max(header["sform_code"], header["qform_code"])
    header["srow_x"], header["srow_y"], header["srow_z"] = affine[:3]
    return header


@dataclass(frozen=True)
class FrameSeries:
    header: object
    geometry: Geometry
    count: int
    offset: int
    frame_bytes: int

    @classmethod
    def from_header(cls, header, affine):
        shape = header.get_data_shape()
        if len(shape) != 4 or min(shape) < 1 or shape[3] > MAX_BROWSER_FRAME_COUNT:
            raise VolumeError("unsupported", "choose a scalar 3D or 4D NIfTI volume")
        if math.prod(shape[:3]) > MAX_INPUT_VOXELS:
            raise VolumeError("too_large", "the volume header exceeds the package safety limit")
        try:
            dtype = header.get_data_dtype()
            offset = header["vox_offset"].item()
            whole_offset = int(offset)
            header.get_slope_inter()
        except (KeyError, ValueError, OverflowError, nib.spatialimages.HeaderDataError):
            raise VolumeError("unsupported", "invalid NIfTI type, scaling, or data offset") from None
        if dtype.str[1:] not in RENDER_DTYPES or int(header["bitpix"]) != dtype.itemsize * 8:
            raise VolumeError("unsupported", "unsupported scalar NIfTI frame data type")
        if offset != whole_offset or not len(header.binaryblock) + 4 <= whole_offset < 2**63:
            raise VolumeError("unreadable", "invalid NIfTI frame data offset")
        basis = np.diag([-1, -1, 1]) @ affine[:3, :3]
        spacing = np.linalg.norm(basis, axis=0)
        if np.any(spacing <= 0) or not np.isfinite(spacing).all():
            raise VolumeError("geometry", "invalid spatial transform")
        direction = basis / spacing
        # Plain floats, as read_geometry gives: the layer revision hashes repr(geometry).
        geometry = Geometry(tuple(shape[:3]), tuple(spacing.tolist()), tuple((affine[:3, 3] * [-1, -1, 1]).tolist()),
                            tuple(direction.ravel().tolist()), str(dtype),
                            not np.allclose(np.abs(direction), np.round(np.abs(direction)), atol=1e-6),
                            not np.allclose(direction.T @ direction, np.eye(3), atol=1e-4))
        return cls(header, geometry, shape[3], whole_offset, math.prod(shape[:3]) * dtype.itemsize)

    def saved_range(self):
        """The display range recorded in the header, if there is one."""
        low, high = float(self.header["cal_min"]), float(self.header["cal_max"])
        if (low, high) == IGNORED_RANGE and self.header.get_data_dtype() != np.uint8:
            return None
        return (low, high) if math.isfinite(low) and math.isfinite(high) and high > low else None

    def time(self):
        _, unit = self.header.get_xyzt_units()
        step = float(self.header.get_zooms()[3])
        origin = float(self.header["toffset"])
        if unit in {"sec", "msec", "usec"} and step > 0 and math.isfinite(step) and math.isfinite(origin):
            return {"step": step, "origin": origin, "unit": unit}
        return None


@dataclass(frozen=True)
class FrameLimits:
    frame: int
    expanded: int
    live: int
    cache: int

    @classmethod
    def configured(cls, cache_mb):
        defaults = cls(32 * MIB, 256 * MIB, 160 * MIB, min(cache_mb, 96) * MIB)
        values = {}
        for key, default in vars(defaults).items():
            limit = int(os.environ.get("RADIOMICVIZ_FRAME_" + key.upper() + "_BYTES", default))
            if not 0 <= limit <= default:
                raise ValueError(f"The frame {key} byte limit must be between 0 and {default}.")
            values[key] = limit
        return cls(**values)


def frame_number(value, count):
    if value is None:
        return 0
    if not value.isascii() or not value.isdecimal() or len(value) > 16 or int(value) >= count:
        raise VolumeError("frame", "frame index is out of range")
    return int(value)


def frame_metadata(series):
    return {"frames": series.count if series else 1, "sequence": series is not None,
            "time": series.time() if series else None,
            "saved_range": bool(series and series.saved_range())}


def _measured_range(path, series, kind, limit, client):
    """One display range for every frame, or None when the measured values are all the same, and whether it is final.

    A color then means the same value in all frames. As the browser does for a 3D volume, this takes the 2nd and
    98th percentile, of the central half of an image, or of all of it if its center is uniform, and of a whole map.
    """
    final = True
    for central in (True, False) if kind == "image" else (False,):
        samples, lowest, highest, complete = _sample(path, series, kind, central, limit, client)
        final = final and complete
        if not (samples.size or complete):
            return None, False
        finite = samples[np.isfinite(samples)]
        empty = np.count_nonzero(finite == 0) > 0.6 * samples.size
        values = finite[finite != 0] if empty else finite
        enough = values.size >= FEWEST_VALUES
        low, high = np.percentile(values, (2, 98)) if enough else (lowest, highest)
        if _differ(low, high) and (enough or not central):
            break
    else:
        # Nearly all values are the same. Take in most of the others, but not a few extreme ones.
        others = finite[_differ(finite, low)]
        few, most = np.percentile(others, (2, 98)) if others.size else (lowest, highest)
        low, high = min(low, few), max(high, most)
    if not _differ(low, high):
        return None, final
    slope, intercept = series.header.get_slope_inter()
    slope, intercept = (1.0 if slope is None else slope), (0.0 if intercept is None else intercept)
    low, high = sorted((low * slope + intercept, high * slope + intercept))
    if empty:
        low = min(low, 0.0)
    if kind == "map":
        # The browser draws values at or below the start of a map's range as missing.
        low = min(low, lowest * slope + intercept, highest * slope + intercept)
    return (float(low), float(high)), final


def _differ(values, other):
    """Whether the difference is more than a rounding error in single precision."""
    return np.abs(values - other) > 4 * float(np.finfo(np.float32).eps) * np.maximum(np.abs(values), np.abs(other))


def _sample(path, series, kind, central, limit, client):
    """Some stored values of a sequence, the lowest and highest one of all that were read, and whether that was all.

    This reads all frames that a gzip file can show within the expansion limit, and as many evenly spaced ones of an
    uncompressed map. For an uncompressed image, a few slices of each frame have to do. A drive that fails once may
    answer again, so the next frame is tried before giving up.
    """
    compressed = path.name.lower().endswith(".gz")
    size, dtype = series.geometry.size, series.header.get_data_dtype()
    columns, rows, slices = (slice(n // 4, n - n // 4) if central else slice(0, n) for n in size)
    depth = available = slices.stop - slices.start
    slice_bytes = series.frame_bytes // size[2]
    viewable = series.count
    if compressed:
        viewable = affordable = max(1, min(series.count, (limit - series.offset) // series.frame_bytes))
    elif kind == "map":
        affordable = max(1, limit // series.frame_bytes)
    else:
        affordable = max(2, SAMPLED_BYTES // slice_bytes)
    frames = np.unique(np.linspace(0, viewable - 1, min(viewable, affordable, MEASURED_FRAMES)).astype(np.int64))
    if not compressed and kind == "image":
        depth = min(available, max(1, SAMPLED_BYTES // (slice_bytes * len(frames))))

    buffer = memoryview(bytearray(depth * slice_bytes))
    data = np.frombuffer(buffer, dtype).reshape((*size[:2], depth), order="F")[columns, rows]
    # The samples stay well below the size of the frame packet that follows. A step without a common factor visits
    # every row and column.
    step = math.ceil(data.size * len(frames) / (series.frame_bytes // 32 + BLOCK))
    while math.gcd(step, data.size) > 1:
        step += 1
    samples = np.empty(len(frames) * math.ceil(data.size / step))
    sampled, lowest, highest, final = 0, np.inf, -np.inf, True
    limits = (np.inf, -np.inf) if dtype.kind == "f" else (np.iinfo(dtype).max, np.iinfo(dtype).min)
    try:
        with path.open("rb") as stream:
            reader = _Inflate(stream, limit) if compressed else stream
            position = 0
            for number, frame in enumerate(map(int, frames)):
                if depth == available:
                    runs = [(slices.start, buffer)]
                else:
                    # Shift the slices from frame to frame, so that together they cover the volume.
                    shift = number * 0.618 % 1
                    runs = [(slices.start + int((i + shift) * available / depth),
                             buffer[i * slice_bytes:(i + 1) * slice_bytes]) for i in range(depth)]
                try:
                    for first, target in runs:
                        start = series.offset + frame * series.frame_bytes + first * slice_bytes
                        if compressed:
                            _skip(reader, start - position, client)
                        else:
                            stream.seek(start)
                        _read_into(target, reader, client)
                        position = start + len(target)
                except OSError:
                    if compressed or not final:
                        raise
                    final = False
                    continue
                part = data.ravel(order="F")[frame % step::step]
                samples[sampled:sampled + part.size] = part
                sampled += part.size
                finite = np.isfinite(data) if dtype.kind == "f" else np.True_
                lowest = min(lowest, float(data.min(initial=limits[0], where=finite)))
                highest = max(highest, float(data.max(initial=limits[1], where=finite)))
    except OSError:
        final = False
    except (zlib.error, VolumeError) as error:
        if getattr(error, "code", "") == "cancelled":
            raise
    # The frames before a damaged part can still be shown.
    return samples[:sampled], lowest, highest, final


class FrameStore:
    """One in-flight packet, with its slot held while the WSGI body owns it."""

    def __init__(self, cache_mb):
        self.limits = FrameLimits.configured(cache_mb)
        self._slot = threading.Lock()
        self._ranges = OrderedDict()
        self._cache = OrderedDict()
        self._bytes = 0
        self._cache_lock = threading.Lock()
        self._generation = 0

    def invalidate(self, generation):
        # Clearing retained packets must not release the slot of a WSGI body still using one.
        with self._cache_lock:
            self._generation = generation
            self._cache.clear()
            self._bytes = 0

    def _trim(self, target):
        while self._cache and self._bytes > target:
            self._bytes -= len(self._cache.popitem(last=False)[1])

    def _display_range(self, path, series, kind, client, generation, reserve):
        """The range to write into a frame's header, or None to keep what the file recorded."""
        saved = series.saved_range()
        if kind in {"mask", "labels"} or (kind == "image" and saved):
            return None
        key = (generation, signature(path), series.header.binaryblock, kind)
        measured, expires = self._ranges.get(key, (None, -math.inf))
        if time.monotonic() >= expires:
            with self._cache_lock:
                self._trim(self.limits.live - reserve)
            found, final = _measured_range(path, series, kind, self.limits.expanded, client)
            measured = found or measured
            expires = math.inf if final else time.monotonic() + (RETRY_SECONDS if measured else RETRY_SOON_SECONDS)
            self._ranges[key] = measured, expires
            if len(self._ranges) > REMEMBERED_RANGES:
                self._ranges.popitem(last=False)
        if measured and saved:
            measured = min(measured[0], saved[0]), saved[1]
        return measured

    def response(self, path: Path, layer, series: FrameSeries, frame, *, kind, validate, generation=None,
                 client=None, wait=0):
        """Send one frame. ``wait`` is how many seconds the frame being sent may take to finish first."""
        header = series.header.copy()
        if kind in {"mask", "labels"} and (header.get_data_dtype().str[1:] not in LABEL_DTYPES
                         or header.get_slope_inter() not in {(None, None), (1.0, 0.0)}):
            raise VolumeError("unsupported", "unsupported label type or scaling for an integer NIfTI frame. "
                              "Open probability or continuous data as a Quantitative map.")
        header.set_data_shape(series.geometry.size)
        start = len(header.binaryblock) + 4
        header.set_data_offset(start)
        size = start + series.frame_bytes
        compressed = path.name.lower().endswith(".gz")
        offset = series.offset + frame * series.frame_bytes
        expanded = offset + series.frame_bytes if compressed else series.frame_bytes
        reserve = 2 * size + SCRATCH
        if series.frame_bytes > self.limits.frame:
            raise VolumeError("too_large", f"A frame of this sequence is too large to show ({series.frame_bytes:,} bytes "
                              f"of voxel data, the limit is {self.limits.frame:,}).")
        if expanded > self.limits.expanded:
            raise VolumeError("too_large", f"Frame {frame + 1} lies too far into this compressed file ({expanded:,} bytes "
                              f"expanded, the limit is {self.limits.expanded:,}). An uncompressed copy (.nii) shows all frames.")
        if reserve > self.limits.live:
            raise VolumeError("too_large", f"frame requires {reserve} live bytes; limit is {self.limits.live}")
        if not self._slot.acquire(timeout=wait):
            raise VolumeError("frame_busy", "another frame is being sent; retry this frame")
        try:
            generation = self._generation if generation is None else generation
            shown = self._display_range(path, series, kind, client, generation, reserve)
            key = (signature(path), layer, series.header.binaryblock, frame, shown)
            with self._cache_lock:
                payload = self._cache.get(key) if generation == self._generation else None
                hit = payload is not None
                if hit:
                    self._cache.move_to_end(key)
                    live = self._bytes + BLOCK
                    expanded = 0
                else:
                    self._trim(self.limits.live - reserve)
                    live = self._bytes + reserve
            if not hit:
                if shown:
                    header["cal_min"], header["cal_max"] = shown
                    if (header["cal_min"], header["cal_max"]) == IGNORED_RANGE:
                        header["cal_max"] = np.nextafter(header["cal_max"], header["cal_max"].dtype.type(np.inf))
                    if kind == "map":
                        # Its lowest value must stay inside the range after rounding.
                        header["cal_min"] = np.nextafter(header["cal_min"], header["cal_min"].dtype.type(-np.inf))
                payload, expanded = self._decode(path, header, offset, size, compressed, client)
            validate()
            with self._cache_lock:
                if not hit and generation == self._generation and len(payload) <= self.limits.cache:
                    self._cache[key] = payload
                    self._bytes += len(payload)
                    self._trim(min(self.limits.cache, self.limits.live - BLOCK))
                retained = self._bytes

            def release():
                nonlocal payload
                if payload is not None:
                    payload = None
                    self._slot.release()

            def body():
                try:
                    for pos in range(0, len(payload), BLOCK):
                        yield payload[pos:pos + BLOCK]
                finally:
                    release()

            response = Response(body(), mimetype="application/octet-stream", headers={
                "Content-Length": str(len(payload)),
                "X-Frame-Expanded": str(expanded), "X-Frame-Live-Bound": str(live),
                "X-Frame-Cache-Bytes": str(retained), "X-Frame-Cache-Hit": str(int(hit)),
            })
            response.call_on_close(release)
            return response
        except BaseException:
            self._slot.release()
            raise

    @staticmethod
    def _decode(path, header, offset, size, compressed, client=None):
        start = header.get_data_offset()
        packet = bytearray(size)
        packet[:start - 4] = header.binaryblock
        try:
            with path.open("rb") as stream:
                reader = _Inflate(stream, offset + size - start) if compressed else stream
                if compressed:
                    _skip(reader, offset, client)
                else:
                    if os.fstat(stream.fileno()).st_size < offset + size - start:
                        raise VolumeError("unreadable", "the NIfTI data are truncated")
                    stream.seek(offset)
                _read_into(memoryview(packet)[start:], reader, client)
                expanded = reader.expanded if compressed else size - start
        except (OSError, zlib.error):
            raise VolumeError("unreadable", "the NIfTI frame cannot be read") from None
        return bytes(packet), expanded
