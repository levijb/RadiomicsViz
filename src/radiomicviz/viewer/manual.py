"""Session-local references and temporal correspondence for picked volumes."""

from __future__ import annotations

import secrets
import threading

from ._frames import FrameStore
from ._volumes import VolumeError, VolumeStore, is_nifti
from .inputs import _file_layers, _inspect_source, check_space, spatial_grid


class ManualFiles:
    def __init__(self, cache_mb, blind):
        self.id = secrets.token_hex(16)
        self.cache_mb = cache_mb
        self.blind = blind
        self.layers = {}
        self.volumes = VolumeStore(cache_mb)
        self.frames = FrameStore(cache_mb)
        self._frame_orders = {}
        self._study = None
        self._lock = threading.Lock()

    def activate(self, study):
        with self._lock:
            self._study = study

    def order_confirmed(self, background, layer, revision):
        with self._lock:
            return self._frame_orders.get((background, layer)) == revision

    def confirm_order(self, study, background, layer, revision):
        with self._lock:
            if study != self._study:
                return False
            self._frame_orders[background, layer] = revision
            return True

    def titles(self, layers):
        titles = {}
        counts = {}
        for layer in layers:
            key = (layer.kind, layer.title.casefold())
            number = counts[key] = counts.get(key, 0) + 1
            titles[layer.id] = f"{layer.title} ({number})" if number > 1 and not self.blind else layer.title
        return titles

    def validate(self, layer, background=None):
        grid, revision = _inspect_source(layer.path)
        if background is not None and not grid.series:
            check_space(spatial_grid(background.path), grid)
        labels = layer.kind == "labels"
        if grid.series:
            def validate_revision():
                if _inspect_source(layer.path)[1] != revision:
                    raise VolumeError("changed", "File geometry changed. Choose the file again.")

            self.frames.response(layer.path, layer.id, grid.series, 0,
                                 discrete=labels, validate=validate_revision).close()
        else:
            self.volumes.layer(layer.path, expected_geometry=grid.geometry, label_map=labels)

    def add(self, kind, paths, *, background=None):
        resolved = (path.resolve(strict=True) for path in paths)
        return self._add(kind, resolved, validate=lambda layer: self.validate(layer, background))

    def index_maps(self, folder):
        folder = folder.resolve(strict=True)
        if not folder.is_dir():
            raise VolumeError("folder", "Choose a folder containing NIfTI or NRRD maps.")
        paths = []
        skipped = 0
        for entry in sorted(folder.iterdir(), key=lambda path: (path.name.casefold(), path.name)):
            try:
                if entry.is_dir():
                    continue
                if is_nifti(entry) or entry.suffix.lower() == ".nrrd":
                    path = entry.resolve(strict=True)
                    if path.parent == folder and path.is_file():
                        paths.append(path)
                        continue
            except (OSError, RuntimeError):
                pass
            skipped += 1
        if not paths:
            raise VolumeError("folder", "No supported top-level maps found. Choose a folder with .nii, .nii.gz or .nrrd files.")
        before = len(self.layers)
        selected = self._add("map", paths)
        added = len(self.layers) - before
        total = len(selected)
        message = f"Added {added} of {total} map files. Select a map to display it."
        if skipped:
            message += f" Skipped {skipped} unsupported or unavailable files."
        return selected, message

    def _add(self, kind, paths, validate=None):
        by_path = {layer.path: layer for layer in self.layers.values() if layer.kind == kind}
        paths = dict.fromkeys(paths)
        new = {layer.path: layer for layer in _file_layers(
            kind, (path for path in paths if path not in by_path), blind=self.blind, start=len(by_path) + 1,
        )}
        selected = [by_path.get(path) or new[path] for path in paths]
        if validate:
            for layer in selected:
                validate(layer)
        self.layers = {**self.layers, **{layer.id: layer for layer in new.values()}}
        return selected
