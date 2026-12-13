"""Keep the desktop file menu available while the active viewer changes."""

from __future__ import annotations

import secrets
import threading

from flask import abort, jsonify, request

from . import desktop_picker
from ._volumes import VolumeError
from .catalog import CatalogError
from .inputs import spatial_grid


STUDY_HEADER = "X-RadiomicsViz-Study"
STALE_MESSAGE = "Another tab changed the active study. Reload this tab to continue."


def _require_study(study):
    if request.headers.get(STUDY_HEADER) != study:
        return jsonify(error="stale_study", message=STALE_MESSAGE), 409, {STUDY_HEADER: "stale"}


def register_study_guard(app, study):
    @app.before_request
    def check_study():
        if request.path.startswith("/api/"):
            return _require_study(study)


def register_launcher(app, initial_study, selected_app):
    active = (initial_study, app)
    lock = threading.Lock()
    launcher = app.wsgi_app
    overlays = {"mask", "labels", "map"}

    def dispatch(environ, start_response):
        _, viewer = active
        if viewer is app or environ["PATH_INFO"].startswith("/api/open/"):
            return launcher(environ, start_response)
        return viewer.wsgi_app(environ, start_response)

    app.wsgi_app = dispatch

    @app.post("/api/open/<role>")
    def open_selection(role):
        nonlocal active
        if role not in overlays | {"results", "image"}:
            abort(404)
        if not lock.acquire(blocking=False):
            return _require_study(active[0]) or (jsonify(message="Finish the open file dialog first."), 409)
        try:
            study, viewer = active
            if stale := _require_study(study):
                return stale
            if role in overlays:
                add = viewer.extensions.get("radiomicviz_add_layers")
                if add is None:
                    return jsonify(message="Open a background image before adding an overlay."), 409
            paths = desktop_picker.choose_paths(role)
            if not paths:
                return jsonify(cancelled=True)
            if role in overlays:
                return jsonify(added=add(role, paths))
            next_study = secrets.token_hex(16)
            if role == "results":
                candidate = selected_app(next_study, results=paths[0])
            else:
                image = paths[0].resolve(strict=True)
                spatial_grid(image)
                candidate = selected_app(next_study, image=image)
            active = (next_study, candidate)
            return jsonify(opened=True)
        except desktop_picker.PickerUnavailable as error:
            return jsonify(message=str(error)), 503
        except (CatalogError, VolumeError) as error:
            return jsonify(message=str(error)), 422
        except (OSError, RuntimeError):
            return jsonify(message="The selection is no longer available. Choose it again."), 422
        finally:
            lock.release()
