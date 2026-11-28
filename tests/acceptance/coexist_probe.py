"""Assertions run by the isolated interpreter, using its installed packages."""

import importlib
import importlib.metadata as metadata
import importlib.util
import json
import os
import shutil
import sys
import sysconfig
from pathlib import Path

PACKAGES = {
    "radiomicsviz": ("radiomicviz", "radiomicviz"),
    "radiomics-compute": ("radiomics_compute", "radiomics-compute"),
}


def ownership(expected):
    prefix = Path(sys.prefix).resolve()
    scripts = Path(sysconfig.get_path("scripts")).resolve()
    assert sys.prefix != sys.base_prefix and scripts.is_relative_to(prefix)
    records, launchers = {}, {}
    for name, (module, command) in PACKAGES.items():
        executable = shutil.which(command, path=str(scripts))
        if name not in expected:
            try:
                metadata.distribution(name)
            except metadata.PackageNotFoundError:
                pass
            else:
                raise AssertionError(f"Uninstalled distribution remains visible: {name}")
            assert importlib.util.find_spec(module) is None, module
            assert executable is None, executable
            continue
        dist = metadata.distribution(name)
        assert dist.read_text("RECORD"), name
        owned = {Path(dist.locate_file(item)).resolve() for item in dist.files}
        assert all(path.is_relative_to(prefix) for path in owned), name
        entries = {(entry.name, entry.value) for entry in dist.entry_points if entry.group == "console_scripts"}
        assert entries == {(command, f"{module}.cli:main")}, entries
        assert executable, command
        launcher = Path(executable).resolve()
        assert launcher.parent == scripts and launcher in owned
        location = Path(importlib.import_module(module).__file__).resolve()
        assert location in owned
        assert (location.parent / "__main__.py") in owned
        records[name], launchers[command] = owned, launcher
        print(f"{name} {dist.version}: RECORD owns {location} and {launcher}")
    if len(records) == 2:
        assert records["radiomicsviz"].isdisjoint(records["radiomics-compute"])
    assert len(set(launchers.values())) == len(launchers)


def migrated(path):
    for suffix in json.loads(path.read_text(encoding="utf-8")):
        old = "radiomicviz." + suffix
        try:
            importlib.import_module(old)
        except ModuleNotFoundError as error:
            assert error.name == old or old.startswith(error.name + "."), error
        else:
            raise AssertionError(f"November scientific import survived upgrade: {old}")
        replacement = importlib.import_module("radiomics_compute." + suffix)
        assert Path(replacement.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    from radiomics_compute.config import load_project_config
    from radiomics_compute.whole import run_whole

    assert callable(load_project_config) and callable(run_whole)
    print("Old scientific imports failed and their installed replacements imported.")


def app(manifest):
    from radiomicviz.viewer import create_app

    token = "coexist-app-token"
    app = create_app(manifest_path=manifest, variant="b32", cache_mb=16, verify_integrity=True,
                     blind=False, access_token=token, allowed_hosts=("localhost",))
    with app.test_client() as client:
        assert client.get("/?token=" + token, follow_redirects=True).status_code == 200
        response = client.get("/api/regions")
        assert response.status_code == 200 and "sub-synthetic" in response.get_data(as_text=True)
    print("create_app accepted the November keyword interface and returned the produced region.")


def serve_manifest(manifest):
    from radiomicviz.viewer import serve

    serve(manifest_path=manifest, open_browser=False, host="127.0.0.1", port=0,
          variant="b32", cache_mb=16, verify_integrity=True, blind=False, allow_remote=False)


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "ownership":
        ownership(set(arguments))
    elif action == "migrated":
        migrated(Path(arguments[0]))
    elif action == "app":
        app(Path(arguments[0]))
    elif action == "serve":
        serve_manifest(Path(arguments[0]))
    else:
        raise SystemExit(f"Unknown installation probe: {action}")
