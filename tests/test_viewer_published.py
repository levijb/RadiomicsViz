"""Dataset mode follows publication manifests and refuses external paths."""

import json
import sys

import pytest
from click.testing import CliRunner

from radiomicviz.cli import main
from radiomicviz.viewer import published
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.published import DatasetCatalog


def write_visit(root, files=(), *, bids=False):
    folder = root / "sub-Alpha" / "ses-20261201" if bids else root / "Subjects" / "Alpha" / "20261201"
    folder.mkdir(parents=True)
    manifest = folder / (".selection.json" if bids else "selection.json")
    manifest.write_text(json.dumps({"files": files}), encoding="utf-8")
    return folder


def test_dataset_cli_layout_errors_and_exclusive_modes(tmp_path):
    runner = CliRunner()
    argv = ["view", "--dataset", str(tmp_path), "--no-browser"]
    result = runner.invoke(main, argv)
    assert result.exit_code == 1
    assert "Subjects/<subject>/<visit>/selection.json" in result.output
    assert "sub-<subject>/ses-<visit>/.selection.json" in result.output

    write_visit(tmp_path)
    write_visit(tmp_path, bids=True)
    result = runner.invoke(main, argv)
    assert result.exit_code == 1 and "both publication layouts" in result.output

    result = runner.invoke(main, [*argv, "--image", __file__])
    assert result.exit_code == 2 and "Choose exactly one" in result.output
    result = runner.invoke(main, [*argv, "--mask", __file__])
    assert result.exit_code == 2 and "Overlay options require --image" in result.output


def test_published_catalog_only_uses_safe_manifest_paths(tmp_path):
    root = tmp_path / "renamed"
    outside = tmp_path / "outside.nii.gz"
    outside.write_bytes(b"outside")
    paths = ["anat/good.nii.gz", "anat/missing.nii.gz", "../sibling.nii.gz", outside.as_posix(),
             r"D:\external.nii.gz", r"\\server\share\external.nii.gz", "anat/file.nii:stream.nii.gz"]
    visit = write_visit(root, [{"role": "FLAIR", "path": path, "fate": "selected"} for path in paths])
    good = visit / "anat" / "good.nii.gz"
    good.parent.mkdir()
    good.touch()
    (visit.parent / "sibling.nii.gz").touch()
    (good.parent / "unlisted.nii.gz").touch()
    staging = visit.parent / ".staging_0123456789ab"
    staging.mkdir()
    (staging / "selection.json").write_text('{"files": []}', encoding="utf-8")

    catalog = DatasetCatalog(root)
    assert [image.path for image in catalog.images.values()] == [good.resolve()]
    info, = catalog.subjects[0]["visits"]
    assert sum(option["available"] for option in info["images"]) == 1
    assert any("missing from the published folder" in message for message in info["messages"])
    assert any("unsafe path" in message for message in info["messages"])
    assert str(outside) not in str(catalog.subjects)


def test_manifest_paths_refuse_windows_device_names():
    refused = ["NUL", "anat/con.nii.gz", "aux /scan.nii", "COM1.txt", "lpt\xb9.nii", "anat/CONIN$/scan.nii"]
    accepted = ["anat/console.nii.gz", "anat/nul_mask.nii.gz", "COM10.nii", "LPT0.nii"]
    assert [published._relative_path(value) for value in refused] == [None] * len(refused)
    assert all(published._relative_path(value) is not None for value in accepted)


def test_external_manifest_cannot_make_layout_ambiguous(tmp_path):
    root = tmp_path / "publication"
    write_visit(root)
    marker = write_visit(root, bids=True) / ".selection.json"
    outside = tmp_path / "external.json"
    marker.rename(outside)
    try:
        marker.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"This host disallows file links ({exc.strerror}).")

    assert [subject["label"] for subject in DatasetCatalog(root).subjects] == ["Alpha"]


def test_published_catalog_and_requests_refuse_escaping_links(tmp_path, monkeypatch):
    def link_dir(link, target):
        if sys.platform == "win32":
            from _winapi import CreateJunction

            CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)

    root = tmp_path / "renamed"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "scan.nii").touch()
    visit = write_visit(root, [{"role": "T1", "path": "selected/scan.nii", "fate": "selected"},
                               {"role": "T1", "path": "linked/scan.nii", "fate": "selected"}])
    selected = visit / "selected" / "scan.nii"
    selected.parent.mkdir()
    selected.touch()
    try:
        link_dir(visit / "linked", outside)
    except PermissionError as exc:
        pytest.skip(f"This host disallows directory links ({exc.strerror}).")
    catalog = DatasetCatalog(root)
    assert [image.path for image in catalog.images.values()] == [selected.resolve()]
    scan, = catalog.images

    monkeypatch.setattr(published, "DatasetCatalog", lambda _root, *, blind: catalog)
    app = build_app(None, dataset=root, access_token="test-token")
    client = app.test_client()
    assert client.get("/api/files", query_string={"image": scan}).status_code == 404
    client.get("/?token=test-token")
    assert client.get("/api/files", query_string={"image": scan}).json[0]["id"] == scan

    selected.unlink()
    selected.parent.rmdir()
    link_dir(selected.parent, outside)
    response = client.get("/api/files", query_string={"image": scan})
    assert response.json[0]["error"] == "the selected file was replaced by a link"
    assert client.get(f"/api/files/{scan}").status_code == 422
