"""What the manual workspace serves: its background, one more image to show beside it, and a command line's files."""

import nibabel as nib
import numpy as np
import pytest
from click.testing import CliRunner

from radiomicviz.cli import main
from radiomicviz.viewer._volumes import VolumeError
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.launcher import NO_DIALOG_MESSAGE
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


def opened(tmp_path, **options):
    """The viewer as `radiomicviz view --image first.nii --mask roi.nii --labels zones.nii --map ...` builds it."""
    files = {name: save(tmp_path / (name + ".nii")) for name in ("first", "roi", "zones", "mean", "entropy")}
    app = build_app(None, image=files["first"], masks=(files["roi"],), labels=(files["zones"], files["roi"]),
                    maps=(files["mean"], files["entropy"]), access_token=TOKEN, full=True, **options)
    client = app.test_client()
    page = client.get("/?token=" + TOKEN, follow_redirects=True).get_data(as_text=True)
    study = page.split('data-study="')[1].split('"')[0]
    return client, {"X-RadiomicsViz-Study": study}, page


def test_a_command_line_opens_its_files_in_the_workspace(tmp_path):
    client, headers, page = opened(tmp_path)
    assert 'class="viewer-workspace manual-viewer"' in page and 'id="viewer-file"' in page
    listing = client.get("/api/files", headers=headers).json
    titles = {entry["id"]: (entry["kind"], entry["title"]) for entry in listing["files"]}
    start = listing["opened"]
    assert start["background"] == listing["background"] and titles[start["background"]] == ("image", "first.nii")
    # A mask and a label map are both segmentations, and a file that is named twice is one layer.
    assert [titles[layer] for layer in start["masks"]] == [("labels", "roi.nii"), ("labels", "zones.nii")]
    # The first map is on display. The others are listed with it.
    loose, = listing["map_collections"]
    assert loose["id"] == "loose" and loose["maps"][0] == start["map"]
    assert [titles[layer] for layer in loose["maps"]] == [("map", "mean.nii"), ("map", "entropy.nii")]
    # The overlays are served over the background like picked ones.
    asked = "&".join("layer=" + layer for layer in (*start["masks"], start["map"]))
    entries = {entry["id"]: entry for entry in client.get("/api/files?" + asked, headers=headers).json["files"]}
    for layer in (*start["masks"], start["map"]):
        entry = entries[layer]
        assert "error" not in entry and entry["comparison"]["differences"] == []
        assert client.get(f"/api/files/{layer}?revision={entry['revision']}&frame=0", headers=headers).status_code == 200
    # Clearing the workspace forgets what the command line named.
    assert client.post("/api/open/clear", headers=headers).json == {"opened": True}
    page = client.get("/").get_data(as_text=True)
    cleared = client.get("/api/files", headers={"X-RadiomicsViz-Study": page.split('data-study="')[1].split('"')[0]}).json
    assert cleared["files"] == [] and cleared["opened"] is None and cleared["background"] is None


def test_blind_mode_names_no_file_of_the_command_line(tmp_path):
    client, headers, page = opened(tmp_path, blind=True)
    listing = client.get("/api/files", headers=headers).json
    assert sorted(entry["title"] for entry in listing["files"]) == ["image 1", "labels 1", "labels 2", "map 1", "map 2"]
    assert ".nii" not in page and all(".nii" not in str(value) for entry in listing["files"]
                                      for key, value in entry.items() if key != "name")


def test_no_file_dialog_opens_for_a_viewer_that_other_computers_reach(tmp_path, monkeypatch):
    monkeypatch.setattr("radiomicviz.viewer.desktop_picker.choose_paths",
                        lambda role: pytest.fail("a file dialog was opened"))
    client, headers, page = opened(tmp_path, dialogs=False)
    assert 'data-dialogs="off"' in page and '<details id="viewer-file" hidden>' in page
    listing = client.get("/api/files", headers=headers).json
    # Nor can one user empty or change what the others see.
    for role in ("image", "compare", "segmentation", "map", "map-folder", "results", "clear", "background"):
        refused = client.post("/api/open/" + role, headers=headers, json={"id": listing["background"]})
        assert refused.status_code == 503 and refused.json["message"] == NO_DIALOG_MESSAGE, role
    assert client.get("/api/files", headers=headers).json == listing
    _, _, page = opened(tmp_path)
    assert "data-dialogs" not in page and '<details id="viewer-file">' in page


@pytest.mark.parametrize("option, shape, origin, reason", [
    ("--mask", (6, 6, 6), 60, "disjoint physical extents"),
    ("--labels", (6, 6, 6), 60, "disjoint physical extents"),
    ("--map", (6, 6, 6), 60, "disjoint physical extents"),
    # A sequence that is picked may lie elsewhere, to be inspected on its own. One that is named with an image may not.
    ("--mask", (6, 6, 6, 3), 60, "disjoint physical extents"),
    ("--map", (6, 6, 6, 3), 60, "disjoint physical extents"),
])
def test_a_command_line_with_a_file_that_cannot_be_shown_starts_nothing(tmp_path, monkeypatch, option, shape, origin, reason):
    monkeypatch.setattr("radiomicviz.viewer.server.create_server", lambda *args: pytest.fail("the viewer started"))
    first, far = save(tmp_path / "first.nii"), save(tmp_path / "far.nii", shape, origin)
    result = CliRunner().invoke(main, ["view", "--image", str(first), option, str(far), "--no-browser"])
    assert result.exit_code == 1 and result.output.strip() == f"Error: far.nii: {reason}", result.output
    # A file that is no image at all is named too, also in blind mode: the terminal is where it was typed.
    notes = tmp_path / "notes.txt"
    notes.write_text("synthetic", encoding="utf-8")
    result = CliRunner().invoke(main, ["view", "--image", str(notes), "--blind", "--no-browser"])
    assert result.exit_code == 1 and result.output.strip() == "Error: notes.txt: choose a scalar NIfTI or NRRD volume"


def test_the_plain_page_is_for_an_image(tmp_path):
    result = CliRunner().invoke(main, ["view", "--simple", "--no-browser"])
    assert result.exit_code == 2 and "--simple requires --image." in result.output
    # Without the word for the workspace, a named image gets the plain page, as the published folders do.
    app = build_app(None, image=save(tmp_path / "first.nii"), access_token=TOKEN)
    page = app.test_client().get("/?token=" + TOKEN, follow_redirects=True).get_data(as_text=True)
    assert "viewer-workspace" not in page and 'id="viewer-file"' not in page


def test_each_browser_of_a_shared_viewer_confirms_the_frame_order_for_itself(tmp_path):
    cine, rising = save(tmp_path / "cine.nii", (6, 6, 6, 3)), save(tmp_path / "rising.nii", (6, 6, 6, 3))

    def entry(client, headers):
        layer = client.get("/api/files", headers=headers).json["opened"]["map"]
        listed = client.get("/api/files?layer=" + layer, headers=headers).json["files"]
        return next(found for found in listed if found["id"] == layer)

    for dialogs in (False, True):
        app = build_app(None, image=cine, maps=(rising,), access_token=TOKEN, full=True, dialogs=dialogs)
        browsers = []
        for _ in range(2):
            client = app.test_client()
            page = client.get("/?token=" + TOKEN, follow_redirects=True).get_data(as_text=True)
            browsers.append((client, {"X-RadiomicsViz-Study": page.split('data-study="')[1].split('"')[0]}))
        first, second = browsers
        found = entry(*first)
        assert found["can_pair"] and not found["same_order"] and not entry(*second)["same_order"]
        url = f"/api/files/{found['id']}?revision={found['revision']}"
        assert first[0].post(url + "&same_order=1", headers=first[1]).status_code == 204
        assert entry(*first)["same_order"]
        assert first[0].get(url + "&frame=0", headers=first[1]).status_code == 200
        # On this computer the tabs are one user's. A user at another computer has confirmed nothing.
        assert entry(*second)["same_order"] == dialogs
        answer = second[0].get(url + "&frame=0", headers=second[1])
        assert answer.status_code == (200 if dialogs else 422), answer.status_code
        if not dialogs:
            assert answer.json["message"] == "Confirm same-order frame correspondence or inspect independently."

