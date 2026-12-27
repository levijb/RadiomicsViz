"""Keep the desktop file menu available while the active viewer changes."""

from __future__ import annotations

import secrets
import threading

from flask import abort, jsonify, request

from . import desktop_picker
from ._volumes import VolumeError
from .catalog import CatalogError
from .manual import ManualFiles


STUDY_HEADER = "X-RadiomicsViz-Study"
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

    @app.post("/api/open/<role>")
    def open_selection(role):
        if role not in {*overlays, "map-folder", "compare", "results", "image", "background", "clear"}:
            abort(404)
        if not dialogs:
            return jsonify(message=NO_DIALOG_MESSAGE), 503
        try:
            with lock:
                study, _, background = active
                if stale := _require_study(study):
                    return stale
                if role == "clear":
                    return activate(workspace=ManualFiles(manual.cache_mb, manual.blind))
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
            if not picker_lock.acquire(blocking=False):
                return jsonify(message="Finish the open file dialog first."), 409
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
                    added = manual.add(overlays[role], paths, background=background)
                    return jsonify(added=[layer.id for layer in added], kind=overlays[role],
                                   collection="loose" if role == "map" else None)
                if role == "compare":
                    if paths[0].resolve(strict=True) == background.path:
                        return jsonify(message="That is the background itself. Choose another scan."), 422
                    added = manual.add("image", paths[:1], background=background, beside=True)
                    return jsonify(added=[layer.id for layer in added], kind=role)
                if role == "results":
                    return activate(results=paths[0])
                return activate(background=manual.add("image", paths[:1])[0])
        except desktop_picker.PickerUnavailable as error:
            return jsonify(message=str(error)), 503
        except (CatalogError, VolumeError) as error:
            return jsonify(message=str(error)), 422
        except (OSError, RuntimeError):
            return jsonify(message="The selection is no longer available. Choose it again."), 422
