"""Display explicitly supplied images and overlays, or one published scan at a time."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from itertools import product
from pathlib import Path

import numpy as np
from flask import Response, abort, jsonify, request, send_file, session

from ._frames import FrameSeries, FrameStore, frame_metadata, frame_number, nifti_header, nifti_transform
from ._volumes import Geometry, VolumeError, is_nifti, ras_affine, read_geometry, signature


@dataclass(frozen=True)
class SpatialGrid:
    geometry: Geometry
    affine: np.ndarray
    units: str
    series: FrameSeries | None = None

    @property
    def frames(self):
        return self.series.count if self.series else 1


def spatial_grid(path):
    """Check the transform that the browser will actually receive."""
    if not (is_nifti(path) or path.suffix.lower() == ".nrrd"):
        raise VolumeError("unsupported", "choose a scalar NIfTI or NRRD volume")
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        raise VolumeError("changed", "the selected file could not be resolved") from None
    if resolved != path:
        raise VolumeError("changed", "the selected file was replaced by a link")
    series = None
    if is_nifti(path):
        header = nifti_header(path)
        if int(header["dim"][0]) == 4:
            affine, units = nifti_transform(header)
            series = FrameSeries.from_header(header, affine)
            geometry = series.geometry
        else:
            geometry = read_geometry(path)
            affine, units = nifti_transform(header)
            if not np.allclose(ras_affine(geometry), affine, atol=1e-4, rtol=1e-6):
                raise VolumeError("geometry", "missing or inconsistent spatial transform")
    else:
        geometry = read_geometry(path)
        affine = ras_affine(geometry)
        units = "mm"
    if (not np.isfinite(affine).all() or geometry.sheared or min(geometry.spacing) <= 0
            or np.linalg.matrix_rank(affine[:3, :3]) < 3):
        raise VolumeError("geometry", "invalid spatial transform")
    return SpatialGrid(geometry, affine, units, series)


def _inspect_source(path):
    grid = spatial_grid(path)
    revision = hashlib.sha256(repr((signature(path), grid.geometry, grid.units)).encode("utf-8"))
    revision.update(grid.affine.tobytes())
    if grid.series:
        revision.update(grid.series.header.binaryblock)
    return grid, revision.hexdigest()


def overlaps(first, second):
    """Separating-axis test of two oriented voxel boxes, including half-voxel extents."""
    def box(grid):
        basis = grid.affine[:3, :3]
        size = np.array(grid.geometry.size)
        return (grid.affine[:3, 3] + basis @ ((size - 1) / 2),
                basis.T * size[:, None] / 2, basis.T / np.array(grid.geometry.spacing)[:, None])

    c1, edges1, axes1 = box(first)
    c2, edges2, axes2 = box(second)
    for axis in [*axes1, *axes2, *(np.cross(a, b) for a in axes1 for b in axes2)]:
        if np.linalg.norm(axis) < 1e-10:
            continue
        radius = np.abs(edges1 @ axis).sum() + np.abs(edges2 @ axis).sum()
        if abs((c1 - c2) @ axis) >= radius:
            return False
    return True


def check_space(base, overlay):
    if base.units != overlay.units and "unknown" not in (base.units, overlay.units):
        raise VolumeError("units", "incompatible spatial units")
    if not overlaps(base, overlay):
        raise VolumeError("disjoint", "disjoint physical extents")


def compare_grids(base, overlay):
    """Compare voxel-center corners and allow small header roundoff in RAS mm."""
    def corners(grid):
        indices = np.array(list(product(*[(0, size - 1) for size in grid.geometry.size])))
        return indices @ grid.affine[:3, :3].T + grid.affine[:3, 3]

    def directions(grid):
        basis = grid.affine[:3, :3]
        return basis / np.linalg.norm(basis, axis=0)

    delta = float(np.linalg.norm(corners(base) - corners(overlay), axis=1).max())
    differences = []
    if base.geometry.size != overlay.geometry.size:
        differences.append("dimensions")
    if not np.allclose(base.affine[:3, 3], overlay.affine[:3, 3], rtol=0, atol=0.005):
        differences.append("origin")
    if not np.allclose(directions(base), directions(overlay), rtol=0, atol=1e-4):
        differences.append("orientation")
    if not np.allclose(base.geometry.spacing, overlay.geometry.spacing, rtol=0, atol=0.001):
        differences.append("spacing")
    if delta > 0.005:
        differences.append("physical corners")
    if "unknown" in (base.units, overlay.units):
        differences.append("unspecified units")
    return dict(differences=differences, corner_delta_mm=round(delta, 5))


@dataclass(frozen=True)
class FileLayer:
    id: str
    kind: str
    path: Path
    title: str

    @property
    def name(self):
        suffix = ".nii.gz" if self.kind != "labels" and self.path.name.lower().endswith(".nii.gz") else ".nii"
        return self.id + suffix


def _file_layers(kind, paths, *, blind, start=1):
    for number, path in enumerate(paths, start=start):
        lid = secrets.token_hex(8)
        title = f"{kind} {number}" if blind else path.name
        yield FileLayer(lid, kind, path.resolve(), title)


def register_direct_files(app, volumes, image, masks, labels, maps, *, blind, cache_mb):
    layers = {
        layer.id: layer
        for kind, paths in (("image", (image,)), ("mask", masks), ("labels", labels), ("map", maps))
        for layer in _file_layers(kind, paths, blind=blind)
    }
    _register_file_routes(app, volumes, layers, cache_mb=cache_mb, base=next(iter(layers.values())))


def register_published_files(app, volumes, images, *, blind, cache_mb):
    layers = {
        lid: FileLayer(lid, "image", image.path, f"image {number}" if blind else image.title)
        for number, (lid, image) in enumerate(images.items(), start=1)
    }
    _register_file_routes(app, volumes, layers, cache_mb=cache_mb)


def register_manual_files(app, manual, base):
    _register_file_routes(app, manual.volumes, {}, cache_mb=manual.cache_mb, base=base, manual=manual)


def _register_file_routes(app, volumes, layers, *, cache_mb, base=None, manual=None):
    app.secret_key = secrets.token_bytes(32)
    frames = manual.frames if manual else FrameStore(cache_mb)

    def inspect(layer, *, independent=False):
        grid, revision = _inspect_source(layer.path)
        if layer.kind == "image" or independent:
            return grid, revision, None
        base_grid, base_revision = _inspect_source(base.path)
        check_space(base_grid, grid)
        pair_revision = hashlib.sha256((base_revision + revision).encode("ascii")).hexdigest()
        return grid, pair_revision, base_grid

    def approved(layer, revision, order=False):
        if manual:
            return manual.approved(base.id, layer.id, revision, order)
        return session.get(layer.id + ("_order" if order else "")) == revision

    @app.get("/api/files")
    def files():
        if manual:
            visible = manual.layers.values()
        elif base is None:
            selected = layers.get(request.args.get("image"))
            if selected is None:
                abort(404)
            visible = (selected,)
        else:
            visible = layers.values()
        entries = []
        for layer in visible:
            info = dict(id=layer.id, name=layer.name, kind=layer.kind, title=layer.title)
            if manual:
                info["title"] = manual.title(layer)
                info["categorical"] = layer.kind == "labels"
            try:
                grid, standalone_revision = _inspect_source(layer.path)
                info.update(size=grid.geometry.size, affine=grid.affine[:3].tolist(), units=grid.units,
                            **frame_metadata(grid.series), standalone_revision=standalone_revision)
                revision, driver = standalone_revision, None
                if layer.kind != "image" and base is not None:
                    _, revision, driver = inspect(layer)
                info.update(revision=revision, confirmed=bool(driver and approved(layer, revision)),
                            same_order=bool(driver and approved(layer, revision, True)),
                            can_pair=bool(driver and grid.series and driver.series and driver.frames == grid.frames))
                if manual and driver:
                    info["comparison"] = compare_grids(driver, grid)
            except VolumeError as error:
                info.update(error=error.message)
            entries.append(info)
        if manual:
            return jsonify(files=entries, background=base.id if base else None, workspace=manual.id)
        return jsonify(entries)

    @app.route("/api/files/<lid>", methods=["GET", "POST"])
    def file_layer(lid):
        layer = (manual.layers if manual else layers).get(lid)
        if layer is None:
            abort(404)
        if manual and (base is None or (layer.kind == "image" and layer.id != base.id)):
            abort(404)
        independent = request.args.get("independent") == "1" and layer.kind != "image"
        grid, revision, driver = inspect(layer, independent=independent)
        if request.args.get("revision") != revision:
            return jsonify(message="File geometry changed. Select the layer again to review its geometry."), 409
        if request.method == "POST":
            order = request.args.get("same_order") == "1"
            if order:
                if (driver is None or grid.series is None or driver.series is None or grid.frames != driver.frames
                        or not approved(layer, revision)):
                    raise VolumeError("frame", "Confirm common space and use sequences with the same frame count.")
            if not independent and layer.kind != "image":
                if manual:
                    from .launcher import STUDY_HEADER, stale_study
                    if not manual.approve(request.headers.get(STUDY_HEADER), base.id, lid, revision, order):
                        return stale_study()
                else:
                    session[lid + ("_order" if order else "")] = revision
            return Response(status=204)
        if driver is not None:
            if not approved(layer, revision):
                return jsonify(message="Confirm common physical space for this overlay."), 409
            if grid.series and not approved(layer, revision, True):
                raise VolumeError("frame", "Confirm same-order frame correspondence or inspect independently.")
        frame = frame_number(request.args.get("frame"), grid.frames)

        def validate():
            if inspect(layer, independent=independent)[1] != revision:
                raise VolumeError("changed", "File geometry changed. Select the layer again to review its geometry.")

        if grid.series:
            return frames.response(layer.path, lid, grid.series, frame,
                                   discrete=layer.kind in {"mask", "labels"}, validate=validate)
        kind, payload, _ = volumes.layer(layer.path, expected_geometry=grid.geometry, label_map=layer.kind == "labels")
        validate()
        if kind == "file":
            return send_file(payload, mimetype="application/octet-stream", conditional=False, max_age=0)
        return Response(payload, mimetype="application/octet-stream")
