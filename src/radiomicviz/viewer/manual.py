"""Session-local references and physical-space approvals for picked volumes."""

from __future__ import annotations

import secrets
import threading

from ._frames import FrameStore
from ._volumes import VolumeError, VolumeStore
from .inputs import _file_layers, _inspect_source, check_space, spatial_grid


class ManualFiles:
    def __init__(self, cache_mb, blind):
        self.id = secrets.token_hex(16)
        self.cache_mb = cache_mb
        self.blind = blind
        self.layers = {}
        self.volumes = VolumeStore(cache_mb)
        self.frames = FrameStore(cache_mb)
        self._approvals = {}
        self._study = None
        self._lock = threading.Lock()

    def activate(self, study):
        with self._lock:
            self._study = study

    def approved(self, background, layer, revision, order):
        with self._lock:
            return self._approvals.get((background, layer, order)) == revision

    def approve(self, study, background, layer, revision, order=False):
        with self._lock:
            if study != self._study:
                return False
            self._approvals[background, layer, order] = revision
            return True

    def title(self, layer):
        if self.blind:
            return layer.title
        matches = [item.id for item in self.layers.values()
                   if item.kind == layer.kind and item.title.casefold() == layer.title.casefold()]
        number = matches.index(layer.id) + 1
        return f"{layer.title} ({number})" if number > 1 else layer.title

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
        by_path = {layer.path: layer for layer in self.layers.values() if layer.kind == kind}
        paths = dict.fromkeys(path.resolve(strict=True) for path in paths)
        new = {layer.path: layer for layer in _file_layers(
            kind, (path for path in paths if path not in by_path), blind=self.blind, start=len(by_path) + 1,
        )}
        selected = [by_path.get(path) or new[path] for path in paths]
        for layer in selected:
            self.validate(layer, background)
        self.layers = {**self.layers, **{layer.id: layer for layer in new.values()}}
        return selected
