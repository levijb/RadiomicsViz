"""Display explicitly supplied images and overlays, or one published scan at a time."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from pathlib import Path

import numpy as np
from flask import Response, abort, jsonify, request, session

from ._frames import (FrameSeries, FrameStore, browser_header, frame_metadata, frame_number, nifti_affine,
                      nifti_header, voxel_at)
from ._volumes import Geometry, VolumeError, is_nifti, ras_affine, read_geometry, signature, volume_response


@dataclass(frozen=True)
class SpatialGrid:
    geometry: Geometry
    affine: np.ndarray
    units: str
    series: FrameSeries | None = None

    @property
    def frames(self):
        return self.series.count if self.series else 1


@lru_cache(maxsize=64)
def _series_geometry(path, _header):
    """ITK's reading of a sequence with this header. Every frame needs it, and ITK takes some milliseconds."""
    return read_geometry(path, series=True)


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
            try:
                itk = ras_affine(_series_geometry(path, header.binaryblock))
            except VolumeError:
                itk = None  # NIfTI-2, or a path that is not valid Unicode.
            affine, units = nifti_affine(header, itk)
            series = FrameSeries.from_header(browser_header(header, affine), affine)
            geometry = series.geometry
        else:
            geometry = read_geometry(path)
            affine, units = nifti_affine(header, ras_affine(geometry))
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


def check_beside(base, other):
    """A second image is shown beside the background, at the same physical position."""
    if other.series:
        raise VolumeError("frame", "a 4D sequence cannot be shown side by side. Choose a 3D image")
    check_space(base, other)


def compare_grids(base, overlay):
    """Classify overlapping grids using RAS voxel centers and header tolerances."""
    def directions(grid):
        basis = grid.affine[:3, :3]
        return basis / np.linalg.norm(basis, axis=0)

    size = np.array(overlay.geometry.size)
    indices = np.array(list(product(*[(0, length - 1) for length in size])))
    origin = overlay.affine[:3, 3] - base.affine[:3, 3]
    offset = np.rint(np.linalg.solve(base.affine[:3, :3], origin))
    axes_match = np.allclose(directions(base), directions(overlay), rtol=0, atol=1e-4)
    spacing_match = np.allclose(base.geometry.spacing, overlay.geometry.spacing, rtol=0, atol=0.001)
    dimensions_match = base.geometry.size == overlay.geometry.size
    corners = indices @ (overlay.affine[:3, :3] - base.affine[:3, :3]).T + origin
    crop_delta = np.linalg.norm(corners - base.affine[:3, :3] @ offset, axis=1).max()
    crop = (not dimensions_match and axes_match and spacing_match and crop_delta <= 0.005
            and np.all(offset >= 0) and np.all(offset + size <= base.geometry.size))
    delta = float(crop_delta if crop else np.linalg.norm(corners, axis=1).max())
    differences = []
    if not crop:
        if not dimensions_match:
            differences.append("dimensions")
        if not np.allclose(origin, 0, rtol=0, atol=0.005):
            differences.append("origin")
        if not axes_match:
            differences.append("orientation")
        if not spacing_match:
            differences.append("spacing")
        if delta > 0.005:
            differences.append("physical corners")
    if "unknown" in (base.units, overlay.units):
        differences.append("unspecified spatial units")
    return dict(differences=differences, corner_delta_mm=round(delta, 5),
                crop_offset=[int(value) for value in offset] if crop else None)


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
        yield FileLayer(lid, kind, path, title)


def register_direct_files(app, volumes, image, masks, labels, maps, *, blind, cache_mb):
    layers = {
        layer.id: layer
        for kind, paths in (("image", (image,)), ("mask", masks), ("labels", labels), ("map", maps))
        for layer in _file_layers(kind, (path.resolve() for path in paths), blind=blind)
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

    def pair(grid, revision, source):
        base_grid, base_revision = source
        check_space(base_grid, grid)
        pair_revision = hashlib.sha256((base_revision + revision).encode("ascii")).hexdigest()
        return grid, pair_revision, base_grid

    def inspect(layer, *, independent=False):
        grid, revision = _inspect_source(layer.path)
        if layer.kind == "image" or independent:
            return grid, revision, None
        return pair(grid, revision, _inspect_source(base.path))

    # A workspace on this computer has one user, whose tabs share what they confirmed. Any other page, and a
    # workspace that other computers reach, keeps it for each browser.
    own = bool(manual) and not manual.shared

    def order_confirmed(layer, revision):
        if own:
            return manual.order_confirmed(base.id, layer.id, revision)
        return session.get(layer.id) == revision

    @app.get("/api/files")
    def files():
        if manual:
            visible = manual.layers.values()
            requested = set(request.args.getlist("layer"))
            titles = manual.titles(visible)
        elif base is None:
            selected = layers.get(request.args.get("image"))
            if selected is None:
                abort(404)
            visible = (selected,)
        else:
            visible = layers.values()

        source = None
        source_issue = None
        if base is not None:
            try:
                source = _inspect_source(base.path)
            except VolumeError as error:
                source_issue = error

        entries = []
        for layer in visible:
            info = dict(id=layer.id, name=layer.name, kind=layer.kind, title=layer.title)
            entries.append(info)
            if manual:
                info["title"] = titles[layer.id]
                if layer.kind == "map":
                    info["feature"] = layer.title
                info["categorical"] = layer.kind == "labels"
                # Of the other images, only one that is asked for is inspected: to show it beside the background.
                if layer != base and (base is None or layer.id not in requested):
                    continue
            try:
                if layer == base and source_issue:
                    raise source_issue
                grid, standalone_revision = source if layer == base else _inspect_source(layer.path)
                info.update(size=grid.geometry.size, affine=grid.affine[:3].tolist(), units=grid.units,
                            **frame_metadata(grid.series), standalone_revision=standalone_revision)
                revision, driver = standalone_revision, None
                if layer.kind != "image" and base is not None:
                    if source_issue:
                        raise source_issue
                    _, revision, driver = pair(grid, revision, source)
                elif manual and layer != base:
                    if source_issue:
                        raise source_issue
                    check_beside(source[0], grid)
                info.update(revision=revision, same_order=bool(driver and order_confirmed(layer, revision)),
                            can_pair=bool(driver and grid.series and driver.series and driver.frames == grid.frames))
                if driver:
                    info["comparison"] = compare_grids(driver, grid)
            except VolumeError as error:
                info.update(error=error.message)
        if manual:
            return jsonify(files=entries, background=base.id if base else None, workspace=manual.id,
                           map_collections=manual.map_collections(), opened=manual.opened)
        return jsonify(entries)

    @app.get("/api/files/<lid>/curve")
    def file_curve(lid):
        """The stored values of one voxel of a sequence, one for each frame."""
        layer = (manual.layers if manual else layers).get(lid)
        if layer is None or (manual and base is None):
            abort(404)
        grid, revision = _inspect_source(layer.path)

        def validate():
            if _inspect_source(layer.path)[1] != revision:
                raise VolumeError("changed", "File geometry changed. Select the layer again to review its geometry.")

        if request.args.get("revision") != revision:
            return jsonify(message="File geometry changed. Select the layer again to review its geometry."), 409
        if not grid.series:
            raise VolumeError("frame", "This volume has only one frame.")
        return jsonify(values=frames.curve(layer.path, grid.series, voxel_at(grid, request.args.get("at")),
                                           validate=validate, client=request.environ.get("werkzeug.socket")))

    @app.route("/api/files/<lid>", methods=["GET", "POST"])
    def file_layer(lid):
        layer = (manual.layers if manual else layers).get(lid)
        if layer is None:
            abort(404)
        if manual and base is None:
            abort(404)
        # Another image than the background is served only to be shown beside it.
        beside = bool(manual) and layer.kind == "image" and layer.id != base.id
        if beside and (request.args.get("beside") != "1" or request.method != "GET"):
            abort(404)
        independent = request.args.get("independent") == "1" and layer.kind != "image"
        grid, revision, driver = inspect(layer, independent=independent)
        if request.args.get("revision") != revision:
            return jsonify(message="File geometry changed. Select the layer again to review its geometry."), 409
        if beside:
            check_beside(_inspect_source(base.path)[0], grid)
        if request.method == "POST":
            if (request.args.get("same_order") != "1" or driver is None or grid.series is None
                    or driver.series is None or grid.frames != driver.frames):
                raise VolumeError("frame", "Use overlapping sequences with the same frame count.")
            if own:
                from .launcher import STUDY_HEADER, stale_study

                if not manual.confirm_order(request.headers.get(STUDY_HEADER), base.id, lid, revision):
                    return stale_study()
            else:
                session[lid] = revision
            return Response(status=204)
        if driver is not None and grid.series and not order_confirmed(layer, revision):
            raise VolumeError("frame", "Confirm same-order frame correspondence or inspect independently.")
        frame = frame_number(request.args.get("frame"), grid.frames)

        def validate():
            if inspect(layer, independent=independent)[1] != revision:
                raise VolumeError("changed", "File geometry changed. Select the layer again to review its geometry.")

        if grid.series:
            return frames.response(layer.path, lid, grid.series, frame,
                                   kind=layer.kind, validate=validate,
                                   client=request.environ.get("werkzeug.socket"))
        kind, payload, _ = volumes.layer(layer.path, expected_geometry=grid.geometry, label_map=layer.kind == "labels",
                                         mask=layer.kind == "mask")
        validate()
        return volume_response(kind, payload)
