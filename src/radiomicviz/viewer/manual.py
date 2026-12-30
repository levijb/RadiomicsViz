"""Session-local references and temporal correspondence for picked volumes."""

from __future__ import annotations

import secrets
import threading
from contextlib import contextmanager

from ._frames import FrameStore
from ._volumes import VolumeError, VolumeStore, is_nifti
from .inputs import _file_layers, _inspect_source, check_beside, check_space, spatial_grid


@contextmanager
def _named(layer):
    """Say which file an error is about."""
    try:
        yield
    except VolumeError as error:
        raise VolumeError(error.code, f"{layer.title}: {error}") from error


class ManualFiles:
    def __init__(self, cache_mb, blind):
        self.id = secrets.token_hex(16)
        self.cache_mb = cache_mb
        self.blind = blind
        self.layers = {}
        self._map_folders = {}
        self._loose_maps = ()
        self.volumes = VolumeStore(cache_mb)
        self.frames = FrameStore(cache_mb)
        self._frame_orders = {}
        self._study = None
        self._lock = threading.Lock()
        # What a command line asked to show: a background, and the overlays that start on it.
        self.opened = None
        # Whether users at other computers see these files too. What one of them confirms is then theirs alone.
        self.shared = False

    def open(self, image, masks=(), maps=()):
        """Start with the files of a command line. Returns the background.

        Masks and label maps are both shown as segmentations. An error names the file as it was typed.
        """
        def checked(kind, path, background=None):
            try:
                layer = self.add(kind, [path], background=background)[0]
                if background is not None:
                    # A picked sequence may lie elsewhere, to be inspected on its own. One that is named as an
                    # overlay of this image is meant to be shown on it.
                    grid = spatial_grid(layer.path)
                    if grid.series:
                        check_space(spatial_grid(background.path), grid)
                return layer
            except VolumeError as error:
                reason = error.__cause__ if isinstance(error.__cause__, VolumeError) else error
                raise VolumeError(error.code, f"{path.name}: {reason}") from None
            except (OSError, RuntimeError):
                raise VolumeError("changed", f"{path.name}: the file cannot be read") from None

        background = checked("image", image)
        shown = [checked("labels", path, background) for path in masks]
        loose = [checked("map", path, background) for path in maps]
        self.opened = {"background": background.id, "masks": list(dict.fromkeys(layer.id for layer in shown)),
                       "map": loose[0].id if loose else ""}
        return background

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

    def validate(self, layer, background=None, beside=False):
        """Check a picked file, against the background if it will be shown with it.

        ``beside`` is for an image that is shown next to the background instead of over it.
        """
        if background is not None:
            with _named(background):
                base = spatial_grid(background.path)
        with _named(layer):
            grid, revision = _inspect_source(layer.path)
            if beside:
                check_beside(base, grid)
            if grid.series:
                self.frames.check(layer.path, grid.series, layer.kind)
                if _inspect_source(layer.path)[1] != revision:
                    raise VolumeError("changed", "File geometry changed. Choose the file again.")
            else:
                if background is not None:
                    check_space(base, grid)
                self.volumes.layer(layer.path, expected_geometry=grid.geometry, label_map=layer.kind == "labels")

    def add(self, kind, paths, *, background=None, beside=False):
        resolved = (path.resolve(strict=True) for path in paths)
        selected = self._add(kind, resolved, validate=lambda layer: self.validate(layer, background, beside))
        if kind == "map":
            self._loose_maps = tuple(dict.fromkeys((*self._loose_maps, *(layer.id for layer in selected))))
        return selected

    def map_collections(self):
        folders = self._map_folders
        names = {}
        for folder, (identifier, maps) in folders.items():
            title = folder.name or "Folder"
            peers = [path for path in folders if path.name.casefold() == folder.name.casefold()]
            if self.blind:
                title = "Folder " + identifier.removeprefix("folder-")
            elif len(peers) > 1:
                # Use the nearest ancestor that distinguishes this folder, without sending a path.
                for depth, parent in enumerate(folder.parents):
                    if parent.name and all(depth >= len(other.parents) or
                            other.parents[depth].name.casefold() != parent.name.casefold()
                            for other in peers if other != folder):
                        title += " · " + parent.name
                        break
                else:
                    title += " (" + identifier.removeprefix("folder-") + ")"
            # Different repeated folder names can still produce identical display titles.
            if title.casefold() in names:
                title += " (" + identifier.removeprefix("folder-") + ")"
            names[title.casefold()] = {"id": identifier, "title": title, "maps": maps}
        loose = [{"id": "loose", "title": "Individual maps", "maps": self._loose_maps}] if self._loose_maps else []
        return [*names.values(), *loose]

    def index_maps(self, folder):
        try:
            folder = folder.resolve(strict=True)
            if not folder.is_dir():
                raise VolumeError("folder", "Choose a folder containing NIfTI or NRRD maps.")
            entries = sorted(folder.iterdir(), key=lambda path: (path.name.casefold(), path.name))
        except (OSError, RuntimeError):
            raise VolumeError("folder", "The folder cannot be accessed. Choose an available folder.") from None
        if not entries:
            raise VolumeError("folder", "The folder is empty. Choose a folder containing maps.")
        paths = []
        skipped = 0
        for entry in entries:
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
        previous = self._map_folders.get(folder)
        identifier = previous[0] if previous else f"folder-{len(self._map_folders) + 1}"
        self._map_folders = {**self._map_folders, folder: (identifier, tuple(layer.id for layer in selected))}
        if previous and not added:
            message = f"Folder already loaded · {total} maps available"
        else:
            message = f"Added {added} of {total} map files."
            if added < total:
                message += f" {total - added} already indexed."
        if skipped:
            message = message.rstrip(".") + f". Skipped {skipped} unsupported or unavailable files."
        return selected, identifier, message, bool(skipped)

    def _add(self, kind, paths, validate=None):
        by_path = {layer.path: layer for layer in self.layers.values() if layer.kind == kind}
        paths = dict.fromkeys(paths)
        new = {layer.path: layer for layer in _file_layers(
            kind, (path for path in paths if path not in by_path), blind=self.blind, start=len(by_path) + 1,
        )}
        selected = [by_path.get(path) or new[path] for path in paths]
        if validate:
            try:
                for layer in selected:
                    validate(layer)
            except VolumeError as error:
                if len(selected) == 1:
                    raise
                reason = str(error).removesuffix(".")
                raise VolumeError(error.code, f"{reason}. None of the {len(selected)} files was added.") from error
        self.layers = {**self.layers, **{layer.id: layer for layer in new.values()}}
        return selected
