"""Read one scalar NIfTI frame with bounded gzip expansion and decoded storage."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import os
from pathlib import Path
import socket
import threading
import zlib

import nibabel as nib
import numpy as np
from flask import Response

from ._volumes import Geometry, MAX_INPUT_VOXELS, VolumeError, ras_affine, signature


MIB = 1024**2
BLOCK = 4096
# A zlib window plus space for compressed input, output slices and header buffers.
SCRATCH = 64 * 1024
RENDER_DTYPES = {"u1", "i2", "u2", "i4", "f4", "f8"}
LABEL_DTYPES = {"u1", "i2", "u2"}
# Expanded blocks between checks that the browser still wants the frame.
CLIENT_CHECK_BLOCKS = 64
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


def nifti_affine(header, geometry):
    """The transform that the browser reads from a 3D file, which must be the one that ITK read."""
    affine, units = nifti_transform(header)
    if not np.allclose(ras_affine(geometry), affine, atol=1e-4, rtol=1e-6):
        raise VolumeError("geometry", "missing or inconsistent spatial transform")
    return affine, units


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
            "time": series.time() if series else None}


class FrameStore:
    """One in-flight packet, with its slot held while the WSGI body owns it."""

    def __init__(self, cache_mb):
        self.limits = FrameLimits.configured(cache_mb)
        self._slot = threading.Lock()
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

    def response(self, path: Path, layer, series: FrameSeries, frame, *, discrete, validate, generation=None,
                 client=None):
        header = series.header.copy()
        if discrete and (header.get_data_dtype().str[1:] not in LABEL_DTYPES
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
            raise VolumeError("too_large", f"frame exceeds the {self.limits.frame}-byte frame limit")
        if expanded > self.limits.expanded:
            raise VolumeError("too_large", f"frame requires {expanded} expanded bytes; limit is {self.limits.expanded}")
        if reserve > self.limits.live:
            raise VolumeError("too_large", f"frame requires {reserve} live bytes; limit is {self.limits.live}")
        if not self._slot.acquire(blocking=False):
            raise VolumeError("frame_busy", "another frame is being sent; retry this frame")
        try:
            key = (signature(path), layer, series.header.binaryblock, frame)
            with self._cache_lock:
                generation = self._generation if generation is None else generation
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
                    for pos in range(0, offset, BLOCK):
                        if pos % (BLOCK * CLIENT_CHECK_BLOCKS) == 0:
                            _require_client(client)
                        _read_exact(reader, min(BLOCK, offset - pos))
                else:
                    if os.fstat(stream.fileno()).st_size < offset + size - start:
                        raise VolumeError("unreadable", "the NIfTI data are truncated")
                    stream.seek(offset)
                for pos in range(start, size, BLOCK):
                    if (pos - start) % (BLOCK * CLIENT_CHECK_BLOCKS) == 0:
                        _require_client(client)
                    length = min(BLOCK, size - pos)
                    packet[pos:pos + length] = _read_exact(reader, length)
                expanded = reader.expanded if compressed else size - start
        except (OSError, zlib.error):
            raise VolumeError("unreadable", "the NIfTI frame cannot be read") from None
        return bytes(packet), expanded
