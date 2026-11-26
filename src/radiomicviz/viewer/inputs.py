"""Direct, session-local image inputs. Only explicitly selected files have layer IDs."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from pathlib import Path

import nibabel as nib
import numpy as np
from flask import Response, abort, jsonify, request, send_file, session

from ._volumes import VolumeError, is_nifti, ras_affine, read_geometry, signature


def spatial_grid(path):
    """Check the transform that the browser will actually receive."""
    if not (is_nifti(path) or path.suffix.lower() == ".nrrd"):
        raise VolumeError("unsupported", "choose a scalar NIfTI or NRRD volume")
    if path.resolve() != path:
        raise VolumeError("changed", "the selected file was replaced by a link")
    geometry = read_geometry(path)
    affine = ras_affine(geometry)
    if is_nifti(path):
        try:
            header = nib.load(path).header
            sform, scode = header.get_sform(coded=True)
            qform, qcode = header.get_qform(coded=True)
            transform = qform if qcode > scode else sform
            units = header.get_xyzt_units()[0]
        except (ValueError, OSError, nib.filebasedimages.ImageFileError, nib.spatialimages.HeaderDataError):
            raise VolumeError("geometry", "invalid NIfTI transform") from None
        if units not in {"unknown", "mm"}:
            raise VolumeError("units", "the viewer requires millimetre coordinates")
        if transform is None or not np.allclose(affine, transform, atol=1e-4, rtol=1e-6):
            raise VolumeError("geometry", "missing or inconsistent spatial transform")
        affine = transform
    else:
        units = "mm"
    if (not np.isfinite(affine).all() or geometry.sheared or min(geometry.spacing) <= 0
            or np.linalg.matrix_rank(affine[:3, :3]) < 3):
        raise VolumeError("geometry", "invalid spatial transform")
    return geometry, affine, units


def _inspect_source(path):
    grid = spatial_grid(path)
    geometry, affine, units = grid
    revision = hashlib.sha256(repr((signature(path), geometry, units)).encode("utf-8"))
    revision.update(affine.tobytes())
    return grid, revision.hexdigest()


def overlaps(first, second):
    """Separating-axis test of two oriented voxel boxes, including half-voxel extents."""
    def box(grid):
        geometry, affine, _ = grid
        basis = affine[:3, :3]
        size = np.array(geometry.size)
        return (affine[:3, 3] + basis @ ((size - 1) / 2),
                basis.T * size[:, None] / 2, basis.T / np.array(geometry.spacing)[:, None])

    c1, edges1, axes1 = box(first)
    c2, edges2, axes2 = box(second)
    for axis in [*axes1, *axes2, *(np.cross(a, b) for a in axes1 for b in axes2)]:
        if np.linalg.norm(axis) < 1e-10:
            continue
        radius = np.abs(edges1 @ axis).sum() + np.abs(edges2 @ axis).sum()
        if abs((c1 - c2) @ axis) >= radius:
            return False
    return True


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


def register_direct_files(app, volumes, image, masks, labels, maps, *, blind):
    app.secret_key = secrets.token_bytes(32)
    layers = {}
    for kind, paths in (("image", (image,)), ("mask", masks), ("labels", labels), ("map", maps)):
        for number, path in enumerate(paths, start=1):
            lid = secrets.token_hex(8)
            title = f"{kind} {number}" if blind else path.name
            layers[lid] = FileLayer(lid, kind, path.resolve(), title)
    base = next(iter(layers.values()))

    def inspect(layer):
        grid, revision = _inspect_source(layer.path)
        if layer == base:
            return grid, revision
        base_grid, base_revision = _inspect_source(base.path)
        if not overlaps(base_grid, grid):
            raise VolumeError("disjoint", "disjoint physical extents")
        pair_revision = hashlib.sha256((base_revision + revision).encode("ascii")).hexdigest()
        return grid, pair_revision

    @app.get("/api/files")
    def files():
        entries = []
        for layer in layers.values():
            info = dict(id=layer.id, name=layer.name, kind=layer.kind, title=layer.title)
            try:
                (geometry, affine, units), revision = inspect(layer)
                info.update(size=geometry.size, affine=affine[:3].tolist(), units=units,
                            revision=revision, confirmed=session.get(layer.id) == revision)
            except VolumeError as error:
                info.update(error=error.message)
            entries.append(info)
        return jsonify(entries)

    @app.route("/api/files/<lid>", methods=["GET", "POST"])
    def file_layer(lid):
        layer = layers.get(lid)
        if layer is None:
            abort(404)
        (geometry, _, _), revision = inspect(layer)
        if request.args.get("revision") != revision:
            return jsonify(message="File geometry changed. Select the layer again to review its geometry."), 409
        if request.method == "POST":
            session[lid] = revision
            return Response(status=204)
        if layer != base and session.get(lid) != revision:
            return jsonify(message="Confirm common physical space for this overlay."), 409
        kind, payload, _ = volumes.layer(layer.path, expected_geometry=geometry, label_map=layer.kind == "labels")
        if inspect(layer)[1] != revision:
            return jsonify(message="File geometry changed. Select the layer again to review its geometry."), 409
        if kind == "file":
            return send_file(payload, mimetype="application/octet-stream", conditional=False, max_age=0)
        return Response(payload, mimetype="application/octet-stream")
