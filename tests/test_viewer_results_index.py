"""The indexed reader rejects invalid metadata and keeps exact CSV keys."""

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import Mock

import nibabel as nib
import numpy as np
import pytest

from radiomicviz.viewer import results_index
from radiomicviz.viewer._tables import ColumnTable, RowLookupError
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.results_index import ResultsIndex, ResultsIndexError


def example():
    path = Path(__file__).resolve().parents[1] / "contract/examples/paired-results.json"
    return json.loads(path.read_text(encoding="utf-8"))


def index_file(tmp_path, document):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_example_loads_with_missing_files(tmp_path):
    index = ResultsIndex(index_file(tmp_path, example()))
    region, = index.regions.values()
    assert index.availability(region.artifacts["t1"]) == "missing"
    assert region.artifacts["zones"].bindings[0].zone_id == "017"
    assert region.selectors[0].key["zone_id"] == "017"


def test_a_file_that_cannot_be_read_is_not_called_changed(tmp_path, monkeypatch):
    document = example()
    recorded = {"sha256": hashlib.sha256(b"recorded").hexdigest(), "size_bytes": 8}
    image, second_image, labels = document["regions"][0]["artifacts"]
    image["producer_fingerprint"] = second_image["export_fingerprint"] = labels["producer_fingerprint"] = recorded
    paths = [tmp_path / artifact["path"] for artifact in (image, second_image, labels)]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"recorded")
    index = ResultsIndex(index_file(tmp_path, document))
    region, = index.regions.values()

    def availability():
        return [index.availability(artifact) for artifact in region.artifacts.values()]

    assert availability() == ["present"] * 3
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", Mock(side_effect=PermissionError))  # Another program holds the files.
        assert availability() == ["unreadable"] * 3
        assert index.reconnect(region.artifacts["t1"], str(paths[0])) == "source unreadable"
    for path in paths:
        path.write_bytes(b"replaced")
    assert availability() == ["source integrity mismatch", "export snapshot integrity mismatch",
                              "producer integrity mismatch"]


@pytest.mark.parametrize("case", ["version", "cross-region key", "dangling", "cycle", "duplicate region", "frame map"])
def test_invalid_index_structure(tmp_path, case):
    document = example()
    region = document["regions"][0]
    image, _, labels = region["artifacts"]
    if case == "version":
        document["version"] = True
    elif case == "cross-region key":
        region["table_rows"][0]["key"][0] = "different-subject"
    elif case == "dangling":
        labels["sources"] = ["unknown"]
    elif case == "cycle":
        image["source"] = "zones"
    elif case == "duplicate region":
        document["regions"].append(region)
    else:
        labels["frame_map"] = {"source": "t1", "overlay_frame_by_source_frame": [1]}
    with pytest.raises(ResultsIndexError, match="Results index:"):
        ResultsIndex(index_file(tmp_path, document))


def test_a_folder_without_an_index_is_named_as_such(tmp_path):
    with pytest.raises(ResultsIndexError, match="the folder has no results.json"):
        ResultsIndex(tmp_path)
    (tmp_path / "results.json").write_text("{", encoding="utf-8")
    with pytest.raises(ResultsIndexError, match="cannot read results.json as JSON"):
        ResultsIndex(tmp_path)


@pytest.mark.parametrize("path", ["../image.nii", "/image.nii", "C:image.nii", "https://invalid/image.nii", "img\\one.nii"])
def test_index_rejects_unsafe_relative_paths(tmp_path, path):
    document = example()
    document["regions"][0]["artifacts"][0]["path"] = path
    with pytest.raises(ResultsIndexError, match="contained relative paths"):
        ResultsIndex(index_file(tmp_path, document))


def test_csv_key_is_literal_and_unique(tmp_path):
    path = tmp_path / "rows.csv"
    path.write_text("value,zone_id,modality\n12,17,T1\n12.5,017,T1\n13,017,FLAIR\n", encoding="utf-8")
    table = ColumnTable(path)
    assert table.exact_row(("modality", "zone_id"), ("T1", "017"))["value"] == "12.5"
    with pytest.raises(RowLookupError, match="No recorded row"):
        table.exact_row(("modality", "zone_id"), ("t1", "017"))
    with pytest.raises(RowLookupError, match="Duplicate rows"):
        table.exact_row(("zone_id",), ("017",))
    path.write_text("zone_id,modality,zone_id\n017,T1,017\n", encoding="utf-8")
    with pytest.raises(RowLookupError, match="repeated key column"):
        ColumnTable(path).exact_row(("modality", "zone_id"), ("T1", "017"))


def test_layers_need_a_common_extent_but_not_declared_units(tmp_path):
    def layer(name, role, units, offset=0):
        affine = np.eye(4)
        affine[0, 3] = offset
        image = nib.Nifti1Image(np.ones((4, 5, 6), np.uint8), affine)
        image.header.set_xyzt_units(units)
        nib.save(image, tmp_path / f"{name}.nii")
        return {"id": name, "role": role, "path": f"{name}.nii", "space": "native", "frames": 1}

    document = example()
    document["regions"] = [{"subject": "sub-1", "session": "ses-1", "roi": "roi-1", "artifacts": [
        {**layer("image", "image", "unknown"), "modality": "T1"}, layer("mask", "mask", "mm"),
        layer("distant", "mask", "mm", 50)]}]
    client = build_app(None, results=index_file(tmp_path, document), access_token="test-token").test_client()
    client.get("/?token=test-token")
    region, = client.get("/api/results").get_json()["regions"]
    image, mask, distant = (f"/api/results/{region['id']}/layer/{item['id']}?background={region['layers'][0]['id']}"
                            for item in region["layers"])
    assert client.get(mask).status_code == 200
    refused = client.get(distant)
    assert (refused.status_code, refused.get_json()["error"]) == (422, "space")


def test_a_curve_checks_the_integrity_of_a_file_once(tmp_path, monkeypatch):
    """The crosshair asks for a curve wherever it rests, and the check reads the whole file."""
    path = tmp_path / "series.nii"
    data = np.arange(4 * 5 * 6 * 3, dtype=np.int16).reshape(4, 5, 6, 3)
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_xyzt_units("mm")
    nib.save(image, path)
    recorded = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "size_bytes": path.stat().st_size}
    document = example()
    document["regions"] = [{"subject": "sub-1", "session": "ses-1", "roi": "roi-1", "artifacts": [
        {"id": "image", "role": "image", "path": path.name, "space": "native", "frames": 3, "modality": "T1",
         "producer_fingerprint": recorded}]}]
    client = build_app(None, results=index_file(tmp_path, document), access_token="test-token").test_client()
    client.get("/?token=test-token")
    region, = client.get("/api/results").get_json()["regions"]
    layer, = region["layers"]
    checks = []
    monkeypatch.setattr(results_index, "_matches_source", lambda *args, check=results_index._matches_source:
                        checks.append(args) or check(*args))

    def curve(x):
        return client.get(f"/api/results/{region['id']}/layer/{layer['id']}/curve?revision={layer['revision']}&at={x},1,2")

    for x in range(3):
        assert curve(x).get_json() == {"values": data[x, 1, 2].tolist()}
    assert len(checks) == 1
    client.post("/api/results")
    checks.clear()
    assert curve(0).status_code == 200 and len(checks) == 1
    # A file that has changed is not used.
    path.write_bytes(path.read_bytes()[:-2] + b"??")
    os.utime(path, ns=(1, 1))
    assert curve(0).status_code == 404 and "integrity" in curve(0).get_json()["message"]
    assert client.get(f"/api/results/{region['id']}/layer/unknown/curve").status_code == 404
