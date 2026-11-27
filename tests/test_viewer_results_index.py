"""The indexed reader rejects invalid metadata and keeps exact CSV keys."""

import json
from pathlib import Path

import pytest

from radiomicviz.viewer._tables import ColumnTable, RowLookupError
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
