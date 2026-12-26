"""What the manual workspace serves: its background, and one more image to show beside it."""

import nibabel as nib
import numpy as np
import pytest

from radiomicviz.viewer._volumes import VolumeError
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.manual import ManualFiles

TOKEN, STUDY = "synthetic-manual", "synthetic-study"


def save(path, shape=(6, 6, 6), origin=0.0):
    affine = np.eye(4)
    affine[0, 3] = origin
    image = nib.Nifti1Image(np.ones(shape, np.int16), affine)
    image.header.set_xyzt_units("mm")
    image.to_filename(path)
    return path


@pytest.fixture
def workspace(tmp_path):
    manual = ManualFiles(64, False)
    background, = manual.add("image", [save(tmp_path / "first.nii")])
    manual.activate(STUDY)
    app = build_app(None, manual=manual, background=background, desktop_study=STUDY, access_token=TOKEN)
    client = app.test_client()
    client.get("/?token=" + TOKEN)

    def get(url):
        return client.get(url, headers={"X-RadiomicsViz-Study": STUDY})

    return manual, background, get, tmp_path


def test_another_image_is_served_only_to_be_shown_beside_the_background(workspace):
    manual, background, get, folder = workspace
    other, = manual.add("image", [save(folder / "second.nii", origin=2)], background=background, beside=True)
    listed = {entry["id"]: entry for entry in get("/api/files").json["files"]}
    assert "revision" in listed[background.id] and "revision" not in listed[other.id]
    entry = next(entry for entry in get(f"/api/files?layer={other.id}").json["files"] if entry["id"] == other.id)
    assert "error" not in entry and entry["revision"] == entry["standalone_revision"]
    url = f"/api/files/{other.id}?revision={entry['revision']}&frame=0"
    assert get(url).status_code == 404
    shown = get(url + "&beside=1")
    assert shown.status_code == 200 and shown.data == (folder / "second.nii").read_bytes()
    # The background itself needs no such word, and an overlay does not become an image by it.
    assert get(f"/api/files/{background.id}?revision={listed[background.id]['revision']}&frame=0").status_code == 200
    assert get(url.replace(entry["revision"], "0" * 64) + "&beside=1").status_code == 409


@pytest.mark.parametrize("name, shape, origin, reason", [
    ("far.nii", (6, 6, 6), 60, "disjoint physical extents"),
    ("series.nii", (6, 6, 6, 3), 0, "a 4D sequence cannot be shown side by side. Choose a 3D image"),
])
def test_an_image_that_cannot_lie_beside_the_background_is_refused(workspace, name, shape, origin, reason):
    manual, background, get, folder = workspace
    path = save(folder / name, shape, origin)
    with pytest.raises(VolumeError, match=f"^{name}: {reason}$"):
        manual.add("image", [path], background=background, beside=True)
    assert len(manual.layers) == 1
    # Picked as a background before, it is listed, and says why it cannot be shown beside this one.
    other, = manual.add("image", [path])
    entry = next(entry for entry in get(f"/api/files?layer={other.id}").json["files"] if entry["id"] == other.id)
    assert entry["error"] == reason
    refused = get(f"/api/files/{other.id}?revision={entry['standalone_revision']}&frame=0&beside=1")
    assert refused.status_code == 422 and refused.json["message"] == reason
