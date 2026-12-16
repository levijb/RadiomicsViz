"""Verify standalone wheel ownership and both public Python viewer adapters."""

import configparser
import zipfile
from pathlib import Path

from .fixtures import partial_november, snapshot_tree


HERE = Path(__file__).parent


def check_viewer(wheel, python, exe, controller, work, env, run):
    with zipfile.ZipFile(wheel) as archive:
        entry, = [name for name in archive.namelist() if name.endswith(".dist-info/entry_points.txt")]
        config = configparser.ConfigParser()
        config.read_string(archive.read(entry).decode("utf-8"))
        assert dict(config["console_scripts"]) == {"radiomicviz": "radiomicviz.cli:main"}

    manifest, _, _ = partial_november(work / "adapter fixture")
    before = snapshot_tree(manifest.parent.parent)
    run([python, "-I", HERE / "coexist_probe.py", "ownership"], cwd=work, env=env)
    run([python, "-I", HERE / "coexist_probe.py", "app", manifest], cwd=work, env=env)
    run([controller, HERE / "coexist_browser.py", exe, python, manifest], cwd=work, env=env)
    assert snapshot_tree(manifest.parent.parent) == before
