"""Keep the desktop file menu available while the active viewer changes."""

from __future__ import annotations

import secrets
import threading
from urllib.parse import unquote

from flask import abort, jsonify, request
from werkzeug.exceptions import ClientDisconnected

from . import desktop_picker
from ._dropped import DropError, DroppedFiles
from ._volumes import VolumeError
from .catalog import CatalogError
from .manual import ManualFiles


STUDY_HEADER = "X-RadiomicsViz-Study"
NAME_HEADER = "X-RadiomicsViz-File-Name"
COPY_HEADER = "X-RadiomicsViz-Copy"
STALE_MESSAGE = "Another tab changed the active study. Reload this tab to continue."
NO_DIALOG_MESSAGE = ("The File menu is off while other computers can reach the viewer. "
                     "Name the files when you start it: --image with --mask, --labels and --map.")


def _require_study(study):
    if request.headers.get(STUDY_HEADER) != study:
        return stale_study()


def stale_study():
    return jsonify(error="stale_study", message=STALE_MESSAGE), 409, {STUDY_HEADER: "stale"}


def register_study_guard(app, study):
    @app.before_request
    def check_study():
        if request.path.startswith("/api/"):
            return _require_study(study)


def register_launcher(app, initial_study, selected_app, manual, *, first=None, dialogs=True):
    """Serve the File menu. ``first`` is a file of ``manual`` to start with as the background, as a command line names one.

    Without ``dialogs`` the menu does nothing: a dialog would open on this computer for a user at another one, and
    no such user may change or empty what the others see.
    """
    active = (initial_study, app, None)
    manual.activate(initial_study)
    lock = threading.Lock()
    picker_lock = threading.Lock()
    launcher = app.wsgi_app
    overlays = {"segmentation": "labels", "map": "map"}
    dropped = app.extensions["radiomicviz_dropped"] = DroppedFiles()

    def dispatch(environ, start_response):
        _, viewer, _ = active
        if viewer is app or environ["PATH_INFO"].startswith("/api/open/"):
            return launcher(environ, start_response)
        return viewer.wsgi_app(environ, start_response)

    app.wsgi_app = dispatch

    def activate(**selection):
        switch(**selection)
        return jsonify(opened=True)

    def switch(*, background=None, results=None, workspace=None):
        nonlocal active, manual
        study = secrets.token_hex(16)
        if results is not None:
            candidate = selected_app(study, results=results)
            manual.activate(None)
        else:
            workspace = workspace or manual
            candidate = selected_app(study, manual=workspace, background=background)
            manual.activate(None)
            manual = workspace
            manual.activate(study)
        active = (study, candidate, background)

    if first is not None:
        switch(background=first)

    def words(body):
        """What the page calls the copies of the files that were dropped on it, or None if none were."""
        found = body.get("copies") if isinstance(body, dict) else None
        if found is not None and not (isinstance(found, list) and found and all(isinstance(word, str) for word in found)):
            abort(404)
        return found

    @app.post("/api/open/drop")
    def receive_file():
        """Take the content of a file that was dropped on the page. The page opens it later by the word it sends."""
        if not dialogs:
            return jsonify(message=NO_DIALOG_MESSAGE), 503
        with lock:
            study = active[0]
            if stale := _require_study(study):
                return stale
        size = request.content_length
        if size is None:
            return jsonify(message="The file could not be copied. Open it from the File menu instead."), 411
        # Other requests are small, and the app allows no more than that. Here the free disk space is the limit.
        request.max_content_length = size
        word = request.headers.get(COPY_HEADER, "")
        try:
            dropped.receive(request.stream, size, unquote(request.headers.get(NAME_HEADER, ""), errors="replace"), word)
        except (DropError, ClientDisconnected) as error:
            return jsonify(message=str(error)), 422
        except OSError:
            return jsonify(message="The file could not be copied. Open it from the File menu instead."), 422
        with lock:
            if active[0] == study:
                return jsonify(copied=True)
        dropped.forget([word])
        return stale_study()

    @app.post("/api/open/forget")
    def forget_files():
        """The user stopped, or left the page, before all of the dropped files were open."""
        dropped.forget(words(request.get_json(silent=True)) or [])
        with lock:
            return _require_study(active[0]) or jsonify(cancelled=True)

    @app.post("/api/open/<role>")
    def open_selection(role):
        if role not in {*overlays, "map-folder", "compare", "results", "image", "background", "clear"}:
            abort(404)
        if not dialogs:
            return jsonify(message=NO_DIALOG_MESSAGE), 503
        copies = words(request.get_json(silent=True))
        if copies is None:
            return open_files(role)
        if role not in {*overlays, "compare", "image"}:
            abort(404)
        try:
            return open_files(role, copies)
        finally:
            dropped.forget(copies)

    def open_files(role, copies=None):
        """Open what the user picks in a dialog, or the copies of what was dropped."""
        def add(kind, paths, **options):
            added = manual.add(kind, paths, **options)
            if copies:
                dropped.keep(copies)
            return added

        try:
            with lock:
                study, _, background = active
                if stale := _require_study(study):
                    return stale
                if role == "clear":
                    cleared = activate(workspace=ManualFiles(manual.cache_mb, manual.blind))
                    dropped.clear()
                    return cleared
                if role == "background":
                    body = request.get_json(silent=True)
                    identifier = body.get("id") if isinstance(body, dict) else None
                    layer = manual.layers.get(identifier) if isinstance(identifier, str) else None
                    if layer is None or layer.kind != "image":
                        abort(404)
                    manual.validate(layer)
                    return activate(background=layer)
                if (role in overlays or role == "map-folder") and background is None:
                    return jsonify(message="Open a background image before adding an overlay."), 409
                if role == "compare" and background is None:
                    return jsonify(message="Open a background image before choosing a scan to compare it with."), 409
            if copies:
                if role in {"image", "compare"} and len(copies) > 1:
                    return jsonify(message="Drop one file at a time here."), 422
                paths = dropped.paths(copies)
                if paths is None:
                    return jsonify(message="The temporary copy is gone. Drop the file again."), 422
            elif not picker_lock.acquire(blocking=False):
                return jsonify(message="Finish the open file dialog first."), 409
            else:
                try:
                    with lock:
                        if active[0] != study:
                            return stale_study()
                    paths = desktop_picker.choose_paths(role)
                finally:
                    picker_lock.release()
            with lock:
                if active[0] != study:
                    return stale_study()
                if not paths:
                    return jsonify(cancelled=True)
                if role == "map-folder":
                    indexed, collection, message, skipped = manual.index_maps(paths[0])
                    return jsonify(added=[layer.id for layer in indexed], collection=collection,
                                   kind=role, message=message, severity="warning" if skipped else "info")
                if role in overlays:
                    added = add(overlays[role], paths, background=background)
                    return jsonify(added=[layer.id for layer in added], kind=overlays[role],
                                   collection="loose" if role == "map" else None)
                if role == "compare":
                    if paths[0].resolve(strict=True) == background.path:
                        return jsonify(message="That is the background itself. Choose another scan."), 422
                    added = add("image", paths[:1], background=background, beside=True)
                    return jsonify(added=[layer.id for layer in added], kind=role)
                if role == "results":
                    return activate(results=paths[0])
                return activate(background=add("image", paths[:1])[0])
        except desktop_picker.PickerUnavailable as error:
            return jsonify(message=str(error)), 503
        except (CatalogError, VolumeError) as error:
            return jsonify(message=str(error)), 422
        except (OSError, RuntimeError):
            return jsonify(message="The selection is no longer available. Choose it again."), 422
