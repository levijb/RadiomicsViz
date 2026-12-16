"""Assertions run by the isolated interpreter, using its installed packages."""

import importlib
import importlib.metadata as metadata
import importlib.util
import os
import shutil
import sys
import sysconfig
from pathlib import Path

def ownership():
    prefix = Path(sys.prefix).resolve()
    scripts = Path(sysconfig.get_path("scripts")).resolve()
    assert sys.prefix != sys.base_prefix and scripts.is_relative_to(prefix)
    dist = metadata.distribution("radiomicsviz")
    assert dist.read_text("RECORD")
    owned = {Path(dist.locate_file(item)).resolve() for item in dist.files}
    assert all(path.is_relative_to(prefix) for path in owned)
    entries = {(entry.name, entry.value) for entry in dist.entry_points if entry.group == "console_scripts"}
    assert entries == {("radiomicviz", "radiomicviz.cli:main")}
    launcher = Path(shutil.which("radiomicviz", path=str(scripts))).resolve()
    assert launcher.parent == scripts and launcher in owned
    assert shutil.which("radiomics-compute", path=str(scripts)) is None
    for name in ("radiomicviz", "radiomicviz.__main__", "radiomicviz.cli"):
        assert Path(importlib.util.find_spec(name).origin).resolve() in owned
    print(f"radiomicsviz {dist.version}: RECORD owns the viewer modules and {launcher}")


def app(manifest):
    from radiomicviz.viewer import create_app

    token = "coexist-app-token"
    app = create_app(manifest_path=manifest, variant="b32", cache_mb=16, verify_integrity=True,
                     blind=False, access_token=token, allowed_hosts=("localhost",))
    with app.test_client() as client:
        assert client.get("/?token=" + token, follow_redirects=True).status_code == 200
        response = client.get("/api/regions")
        assert response.status_code == 200 and "sub-001" in response.get_data(as_text=True)
    print("create_app accepted the November keyword interface and returned the fixture region.")


def serve_manifest(manifest):
    from radiomicviz.viewer import serve

    serve(manifest_path=manifest, open_browser=False, host="127.0.0.1", port=0,
          variant="b32", cache_mb=16, verify_integrity=True, blind=False, allow_remote=False)


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "ownership":
        ownership()
    elif action == "app":
        app(Path(arguments[0]))
    elif action == "serve":
        serve_manifest(Path(arguments[0]))
    else:
        raise SystemExit(f"Unknown installation probe: {action}")
