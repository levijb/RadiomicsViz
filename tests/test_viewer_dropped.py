"""Files dropped on the page: the temporary copies, what opens them, and when they are deleted."""

import errno
import io
import itertools
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import nibabel as nib
import numpy as np
import pytest

from radiomicviz.viewer import _dropped
from radiomicviz.viewer._dropped import PREFIX, DropError, DroppedFiles, _file_name, delete_abandoned
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.server import stop_on_signals

TOKEN = "synthetic-drop"
NEW_WORDS = map("word-{}".format, itertools.count())


@pytest.fixture(autouse=True)
def temporary(tmp_path, monkeypatch):
    """The copies go to a folder of this test."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def content(shape=(6, 6, 6), value=1, origin=0.0):
    affine = np.eye(4)
    affine[0, 3] = origin
    image = nib.Nifti1Image(np.full(shape, value, np.int16), affine)
    image.header.set_xyzt_units("mm")
    return image.to_bytes()


def folders(folder):
    # Antivirus software can add a folder of its own.
    return list(folder.glob(PREFIX + "*"))


def copies(folder):
    return sorted(path.name for path in folder.glob(PREFIX + "*/*/*"))


class Page:
    """What the page sends: each file on its own, then what to open them as."""

    def __init__(self, **options):
        self.client = build_app(None, access_token=TOKEN, **options).test_client()
        self.client.get("/?token=" + TOKEN)
        self.reload()

    def reload(self):
        page = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-RadiomicsViz-Study": page.partition('data-study="')[2].partition('"')[0]}

    def drop(self, name, data, word="word", **headers):
        return self.client.post("/api/open/drop", data=data, content_type="application/octet-stream",
                                headers={**self.headers, "X-RadiomicsViz-File-Name": name, "X-RadiomicsViz-Copy": word,
                                         **headers})

    def open(self, role, *words):
        return self.client.post("/api/open/" + role, json={"copies": list(words)}, headers=self.headers)

    def add(self, role, *files):
        words = [next(NEW_WORDS) for _ in files]
        for word, (name, data) in zip(words, files):
            assert self.drop(name, data, word).json == {"copied": True}
        answer = self.open(role, *words)
        if (answer.json or {}).get("opened"):
            self.reload()
        return answer

    def files(self):
        return {entry["title"]: entry for entry in self.client.get("/api/files", headers=self.headers).json["files"]}


def test_dropped_files_open_like_picked_ones_and_are_deleted_with_the_workspace(temporary):
    page = Page()
    assert page.add("image", ("T1%20%C3%A9.nii", content())).json == {"opened": True}
    assert page.add("segmentation", ("a.nii", content()), ("b.nii", content(value=2))).json["kind"] == "labels"
    assert page.add("map", ("m.nii", content(value=3))).json["collection"] == "loose"
    assert page.add("compare", ("second.nii", content(value=4))).json["kind"] == "compare"
    assert set(page.files()) == {"T1 é.nii", "a.nii", "b.nii", "m.nii", "second.nii"}
    assert copies(temporary) == ["T1 é.nii", "a.nii", "b.nii", "m.nii", "second.nii"]
    # A second background keeps the files that are in its list.
    assert page.add("image", ("T2.nii", content(value=5))).json == {"opened": True}
    assert len(copies(temporary)) == 6
    assert page.client.post("/api/open/clear", headers=page.headers).json == {"opened": True}
    assert copies(temporary) == []


def test_a_large_file_arrives_unchanged(temporary):
    # Larger than what the app takes in any other request, and than one part of a copy.
    data = content((160, 160, 60))
    page = Page()
    assert len(data) > 2 << 20 and page.add("image", ("large.nii", data)).json == {"opened": True}
    entry = page.files()["large.nii"]
    shown = page.client.get(f"/api/files/{entry['id']}?revision={entry['revision']}&frame=0", headers=page.headers)
    assert shown.data == data
    # The limit for the others is as it was.
    assert page.client.post("/api/open/clear", data=b"x" * (65 << 10), headers=page.headers,
                            content_type="application/json").status_code == 413


def test_the_same_file_again_is_the_same_layer(temporary):
    page = Page()
    first = content()
    page.add("image", ("T1.nii", first))
    one = page.add("segmentation", ("mask.nii", content(value=2))).json["added"]
    assert page.add("segmentation", ("mask.nii", content(value=2))).json["added"] == one
    assert page.add("segmentation", ("mask.nii", content(value=3))).json["added"] != one
    refused = page.add("compare", ("T1.nii", first))
    assert refused.status_code == 422 and "the background itself" in refused.json["message"]
    # The refusal leaves the background's copy alone.
    assert copies(temporary) == ["T1.nii", "mask.nii", "mask.nii"]


@pytest.mark.parametrize("role, files, reason", [
    ("segmentation", [("good.nii", content()), ("far.nii", content(origin=60))], "None of the 2 files was added"),
    ("segmentation", [("broken.nii.gz", b"not an image")], "broken.nii.gz: "),
    ("image", [("one.nii", content()), ("two.nii", content(value=2))], "one file at a time"),
])
def test_what_cannot_be_shown_leaves_no_copy(temporary, role, files, reason):
    page = Page()
    page.add("image", ("T1.nii", content()))
    refused = page.add(role, *files)
    assert refused.status_code == 422 and reason in refused.json["message"], refused.json
    assert copies(temporary) == ["T1.nii"]


def test_requests_that_get_no_copy(temporary, monkeypatch):
    page = Page()
    assert "Drop .nii" in page.drop("results.json", b"{}").json["message"]
    assert page.drop("T1.nii", content(), Origin="http://elsewhere.test").status_code == 403
    monkeypatch.setattr(_dropped, "SPARE_BYTES", 1 << 62)
    assert "no room" in page.drop("T1.nii", content()).json["message"]
    monkeypatch.undo()
    # Words that the viewer does not know, and things that no copy can be opened as.
    assert page.open("image", "0" * 32).status_code == 422
    for role, words in (("results", ["a"]), ("clear", ["a"]), ("image", []), ("image", [1]), ("image", "a")):
        answer = page.client.post("/api/open/" + role, json={"copies": words}, headers=page.headers)
        assert answer.status_code == 404, (role, words, answer.json)
    assert Page(image=None, blind=True).add("image", ("NAME.nii", content())).json == {"opened": True}


def test_a_tab_that_is_behind_leaves_no_copy(temporary):
    page = Page()
    old = dict(page.headers)
    page.drop("T1.nii", content(), "first")
    page.add("image", ("T2.nii", content(value=2)))
    page.headers, new = old, page.headers
    forgotten = page.client.post("/api/open/forget", json={"copies": ["other"]}, headers=page.headers)
    for answer in (page.drop("T1.nii", content(), "second"), page.open("image", "first"), forgotten):
        assert answer.status_code == 409 and answer.json["error"] == "stale_study"
    assert copies(temporary) == ["T2.nii"]
    # The user stopped before the last of several files.
    page.headers = new
    page.drop("T3.nii", content(value=3), "third")
    assert copies(temporary) == ["T2.nii", "T3.nii"]
    page.client.post("/api/open/forget", json={"copies": ["third", "not sent"]}, headers=page.headers)
    assert copies(temporary) == ["T2.nii"]


def test_a_viewer_for_other_computers_takes_no_files(temporary, tmp_path):
    path = tmp_path / "T1.nii"
    path.write_bytes(content())
    page = Page(image=path, full=True, dialogs=False)
    assert page.drop("T2.nii", content()).status_code == 503
    assert "drop.js" not in page.client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("name, expected", [
    ("T1.nii.gz", "T1.nii.gz"), ("Scan.NII.GZ", "Scan.NII.GZ"), ("a b é.nrrd", "a b é.nrrd"),
    ("../../up.nii", "up.nii"), (r"C:\folder\up.nii", "up.nii"), ('a:b"c?.nii', "a_b_c_.nii"),
    ("CON.nii", "_CON.nii"), (".nii", "image.nii"), ("x" * 300 + ".nii.gz", "x" * 150 + ".nii.gz"),
    ("é" * 200 + ".nii", "é" * 75 + ".nii"),
])
def test_file_names(name, expected):
    assert _file_name(name) == expected


@pytest.mark.parametrize("name", ["", "nii", "T1.nii.zip", "T1.nii/", "results.json"])
def test_other_files_are_refused(name):
    with pytest.raises(DropError, match="nrrd"):
        _file_name(name)


def test_a_file_that_ends_early_leaves_no_copy(temporary):
    dropped = DroppedFiles()
    with pytest.raises(DropError, match="in full"):
        dropped.receive(io.BytesIO(b"short"), 10, "T1.nii", "word")
    assert copies(temporary) == [] and dropped.paths(["word"]) is None


class Slow:
    """A file that arrives until the test ends it."""

    def __init__(self):
        self.started = threading.Event()

    def read(self, size):
        self.started.set()
        time.sleep(0.01)
        return b"x" * min(size, 1000)


@pytest.mark.parametrize("end", ["forget", "close"])
def test_a_copy_can_be_stopped_while_it_arrives(temporary, end):
    dropped, slow, reasons = DroppedFiles(), Slow(), []

    def receive():
        try:
            dropped.receive(slow, 1 << 30, "T1.nii", "word")
        except DropError as error:
            reasons.append(error)

    thread = threading.Thread(target=receive)
    thread.start()
    assert slow.started.wait(10) and copies(temporary) == ["T1.nii"]
    getattr(dropped, end)(*([["word"]] if end == "forget" else []))
    thread.join(10)
    assert reasons and not thread.is_alive() and copies(temporary) == []
    if end == "close":
        assert not folders(temporary)
        with pytest.raises(DropError):
            dropped.receive(io.BytesIO(b"data"), 4, "T1.nii", "later")


def test_the_temporary_folder_can_disappear(temporary):
    dropped = DroppedFiles()
    take = lambda word: dropped.receive(io.BytesIO(b"data"), 4, "T1.nii", word)  # noqa: E731
    take("one")
    dropped.keep(["one"])
    path, = dropped.paths(["one"])
    path.unlink()
    take("two")
    assert dropped.paths(["two"])[0].is_file()
    dropped._root = temporary / "gone"
    take("three")
    assert dropped.paths(["three"])[0].is_file()


def test_no_place_for_copies(temporary, monkeypatch):
    # Python falls back to the current folder, which may be a study.
    monkeypatch.chdir(temporary)
    page = Page()
    refused = page.drop("T1.nii", content())
    assert refused.status_code == 422 and "File menu" in refused.json["message"]
    (temporary / (PREFIX + "x")).mkdir()
    delete_abandoned()
    assert [path.name for path in folders(temporary)] == [PREFIX + "x"]

    def none():
        raise FileNotFoundError("No usable temporary directory found")

    monkeypatch.setattr(tempfile, "gettempdir", none)
    delete_abandoned()


@pytest.mark.parametrize("reason", [errno.ENOSYS, errno.EACCES])
def test_a_folder_that_cannot_be_locked_is_not_used(temporary, monkeypatch, reason):
    def refuse(*_):
        raise OSError(reason, "refused")

    if os.name == "nt":
        import msvcrt as module
        monkeypatch.setattr(module, "locking", refuse)
    else:
        import fcntl as module
        monkeypatch.setattr(module, "flock", refuse)
    assert Page().drop("T1.nii", content()).status_code == 422 and not folders(temporary)


def test_signals_stop_the_viewer_and_are_as_before_afterwards():
    names = [name for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)]
    before = [signal.getsignal(getattr(signal, name)) for name in names]
    with pytest.raises(KeyboardInterrupt), stop_on_signals():
        signal.raise_signal(getattr(signal, names[-1]))
    assert [signal.getsignal(getattr(signal, name)) for name in names] == before


def test_a_copy_that_is_being_read_is_deleted_afterwards(temporary):
    dropped = DroppedFiles()
    dropped.receive(io.BytesIO(b"data"), 4, "T1.nii", "word")
    path, = dropped.paths(["word"])
    dropped.keep(["word"])
    with path.open("rb"):
        dropped.clear()
        assert path.exists() == (os.name == "nt")
    deadline = time.monotonic() + 10
    while path.parent.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not path.parent.exists()


# A viewer that takes one file and ends when it is told to: in order, or at once.
VIEWER = """
import io, os, sys
from radiomicviz.viewer._dropped import DroppedFiles
dropped = DroppedFiles()
dropped.receive(io.BytesIO(b"data"), 4, "T1.nii", "word")
dropped.keep(["word"])
print("ready", flush=True)
if sys.stdin.readline() == "at once\\n":
    os._exit(1)
"""


def start(folder, *command, **options):
    environment = {**os.environ, "TMP": str(folder), "TEMP": str(folder), "TMPDIR": str(folder)}
    return subprocess.Popen([sys.executable, *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            env=environment, text=True, **options)


def test_a_viewer_that_is_told_to_stop_deletes_its_copies(temporary):
    windows = os.name == "nt"
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if windows else {}
    with start(temporary, "-u", "-m", "radiomicviz", "view", "--no-browser", **options) as process:
        try:
            url = process.stdout.readline().split()[-1]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor())
            study = opener.open(url).read().decode().partition('data-study="')[2].partition('"')[0]
            request = urllib.request.Request(url.partition("?")[0] + "api/open/drop", content(), {
                "X-RadiomicsViz-Study": study, "X-RadiomicsViz-File-Name": "T1.nii", "X-RadiomicsViz-Copy": "word"})
            assert opener.open(request).status == 200 and copies(temporary) == ["T1.nii"]
            process.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGTERM)
            assert "Viewer stopped." in process.communicate(timeout=20)[0]
        finally:
            process.kill()
    assert process.returncode == 0 and not folders(temporary)


def other_viewer(folder):
    process = start(folder, "-c", VIEWER)
    assert process.stdout.readline() == "ready\n"
    return process


def test_a_viewer_deletes_its_copies_when_it_ends(temporary):
    with other_viewer(temporary) as process:
        assert copies(temporary) == ["T1.nii"]
        process.stdin.write("\n")
    assert process.returncode == 0 and not folders(temporary)


def test_the_next_viewer_deletes_what_a_killed_one_left(temporary):
    with other_viewer(temporary) as process:
        # Not while that one runs.
        delete_abandoned()
        assert copies(temporary) == ["T1.nii"]
        process.stdin.write("at once\n")
    assert copies(temporary) == ["T1.nii"]
    other = temporary / (PREFIX + "other")
    other.mkdir()
    (other / "file.nii").write_bytes(b"not a viewer's")
    delete_abandoned()
    assert folders(temporary) == [other]


@pytest.mark.skipif(os.name != "nt", reason="Windows closes its console windows without a word to Python")
def test_a_closed_console_window_deletes_the_copies(temporary):
    dropped = DroppedFiles()
    dropped.receive(io.BytesIO(b"data"), 4, "T1.nii", "word")
    closing = _dropped._close_handlers[-1]
    assert not closing(0) and copies(temporary) == ["T1.nii"]
    assert not closing(2) and not folders(temporary)
