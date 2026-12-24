"""The single frame slot is freed when a client goes away, in the server the viewer really runs."""

import gzip
import http.client
import json
import socket
import threading
import time
from dataclasses import replace
from urllib.parse import urlsplit

import nibabel as nib
import numpy as np
import pytest
from werkzeug.serving import make_server

from radiomicviz.viewer import _frames
from radiomicviz.viewer._frames import FrameStore
from radiomicviz.viewer._volumes import VolumeError
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.inputs import spatial_grid
from radiomicviz.viewer.manual import ManualFiles

TOKEN = "synthetic-frame-disconnect"


@pytest.fixture
def viewer(tmp_path, request):
    # An uncompressed frame is large enough that an unread response cannot fit in the socket buffers.
    path = tmp_path / request.param
    shape = (96, 96, 96, 4) if path.suffix == ".gz" else (160, 160, 80, 4)
    image = nib.Nifti1Image(np.random.default_rng(1).integers(0, 4000, shape).astype(np.int16), np.eye(4))
    image.header.set_xyzt_units("mm")
    image.to_filename(path)
    app = build_app(None, image=path, access_token=TOKEN)
    client = app.test_client()
    client.get("/?token=" + TOKEN)
    layer, = client.get("/api/files").json
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"127.0.0.1:{server.server_port}"
    connection = http.client.HTTPConnection(host)
    connection.request("GET", "/?token=" + TOKEN)
    cookie = connection.getresponse().getheader("Set-Cookie").split(";")[0]
    connection.close()

    def url(frame):
        return f"/api/files/{layer['id']}?revision={layer['revision']}&frame={frame}"

    try:
        yield host, cookie, url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def ask(host, cookie, path):
    """Send a request and leave its response unread."""
    parts = urlsplit("//" + host)
    client = socket.create_connection((parts.hostname, parts.port))
    client.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nCookie: {cookie}\r\n\r\n".encode())
    return client


def status(host, cookie, path):
    connection = http.client.HTTPConnection(host, timeout=30)
    try:
        connection.request("GET", path, headers={"Cookie": cookie})
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def content(host, cookie, path):
    connection = http.client.HTTPConnection(host, timeout=30)
    try:
        connection.request("GET", path, headers={"Cookie": cookie})
        response = connection.getresponse()
        assert response.status == 200, response.read()
        return response.read()
    finally:
        connection.close()


def wait_for(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


@pytest.mark.parametrize("viewer", ["frames.nii.gz"], indirect=True)
def test_disconnect_stops_the_decode_and_frees_the_slot(viewer, monkeypatch):
    host, cookie, url = viewer
    read, reads = _frames._read_exact, []

    def slow(reader, size):
        reads.append(size)
        time.sleep(0.002)  # At this pace the whole decode takes well over 8 s.
        return read(reader, size)

    monkeypatch.setattr(_frames, "_read_exact", slow)
    client = ask(host, cookie, url(3))
    wait_for(lambda: len(reads) > 20, 10)
    assert status(host, cookie, url(0)) == 422
    client.close()
    time.sleep(1)
    stopped = len(reads)
    time.sleep(0.3)
    assert len(reads) == stopped, "the decode continued for a client that had gone"
    monkeypatch.setattr(_frames, "_read_exact", read)
    assert status(host, cookie, url(0)) == 200


@pytest.mark.parametrize("viewer", ["frames.nii"], indirect=True)
def test_disconnect_frees_the_slot_of_an_unread_response(viewer):
    host, cookie, url = viewer
    client = ask(host, cookie, url(1))
    client.recv(64)
    time.sleep(0.5)
    assert status(host, cookie, url(0)) == 422
    client.close()
    wait_for(lambda: status(host, cookie, url(0)) == 200, 3)


@pytest.mark.parametrize("viewer", ["frames.nii.gz"], indirect=True)
def test_connected_client_still_receives_the_whole_frame(viewer):
    host, cookie, url = viewer
    assert [status(host, cookie, url(frame)) for frame in (3, 0)] == [200, 200]


@pytest.mark.parametrize("viewer", ["frames.nii.gz"], indirect=True)
def test_frames_span_gzip_members(viewer, tmp_path):
    host, cookie, url = viewer
    path = tmp_path / "frames.nii.gz"
    plain = gzip.decompress(path.read_bytes())
    path.write_bytes(b"".join(gzip.compress(plain[start:start + 65280], 1) for start in range(0, len(plain), 65280)))
    layer, = json.loads(content(host, cookie, "/api/files"))
    frame = nib.Nifti1Image.from_bytes(content(host, cookie, f"/api/files/{layer['id']}?revision={layer['revision']}&frame=2"))
    expected = nib.Nifti1Image.from_bytes(plain).slicer[..., 2]
    assert np.array_equal(np.asanyarray(frame.dataobj), np.asanyarray(expected.dataobj))


@pytest.mark.parametrize("viewer", ["frames.nii"], indirect=True)
def test_a_sequence_can_be_added_while_a_frame_is_being_sent(viewer, tmp_path):
    host, cookie, url = viewer
    manual = ManualFiles(64, False)
    layer, = manual.add("image", [tmp_path / "frames.nii"])
    grid = spatial_grid(layer.path)
    sending = manual.frames.response(layer.path, layer.id, grid.series, 1, kind="image", validate=lambda: None)
    threading.Timer(0.5, sending.close).start()
    other = tmp_path / "other.nii"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4, 3), dtype=np.int16), np.eye(4)), other)
    assert manual.add("image", [other])[0].path == other


def test_an_error_names_the_file_that_cannot_be_added(tmp_path):
    good, bad = tmp_path / "zones.nii", tmp_path / "probability.nii"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4), np.uint8), np.eye(4)), good)
    nib.save(nib.Nifti1Image(np.full((4, 4, 4), 0.5, np.float32), np.eye(4)), bad)
    manual = ManualFiles(64, False)
    with pytest.raises(VolumeError, match=r"^probability\.nii: .*Quantitative map\.$"):
        manual.add("labels", [bad])
    with pytest.raises(VolumeError, match=r"^probability\.nii: .*Quantitative map\. None of the 2 files was added\.$"):
        manual.add("labels", [good, bad])
    assert not manual.layers
    with pytest.raises(VolumeError, match="^labels 2: "):
        ManualFiles(64, True).add("labels", [good, bad])


def displayed_ranges(path, data, kind="image", frames=None, limits=None, **header):
    """The display range that the viewer sends with each frame of a sequence."""
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_xyzt_units("mm")
    image.header.set_data_offset(352)
    if "slope" in header:
        image.header.set_slope_inter(header.pop("slope"), header.pop("inter", 0))
    for name, value in header.items():
        image.header[name] = value
    # Written by hand, because nibabel would store the data with its own scaling.
    raw = image.header.binaryblock + bytes(4) + data.tobytes(order="F")
    path.write_bytes(gzip.compress(raw, 1) if path.suffix == ".gz" else raw)
    store = FrameStore(64)
    if limits:
        store.limits = replace(store.limits, **limits)
    series = spatial_grid(path).series
    result = []
    for frame in range(series.count) if frames is None else frames:
        with store.response(path, "layer", series, frame, kind=kind, validate=lambda: None) as response:
            packet = nib.Nifti1Image.from_bytes(response.get_data())
        shown = data[..., frame]
        assert np.array_equal(np.asanyarray(packet.dataobj.get_unscaled()), shown, equal_nan=shown.dtype.kind == "f")
        result.append((float(packet.header["cal_min"]), float(packet.header["cal_max"])))
    return result


def growing(peaks, shape=(20, 20, 20), dtype=np.float32):
    return (np.random.default_rng(0).random((*shape, len(peaks))) * peaks).astype(dtype)


@pytest.mark.parametrize("name", ["series.nii", "series.nii.gz"])
@pytest.mark.parametrize("kind", ["image", "map"])
def test_all_frames_share_one_display_range(tmp_path, name, kind):
    data = growing([1.75, 30, 84, 46])
    data[:3] = np.nan
    ranges = displayed_ranges(tmp_path / name, data, kind)
    (low, high), = set(ranges)
    measured = data[5:15, 5:15, 5:15] if kind == "image" else data[3:]
    expected = np.percentile(measured, [2, 98])
    assert high == pytest.approx(expected[1], rel=0.05)
    # The browser draws values at or below the start of a map's range as missing.
    assert low < np.nanmin(data) if kind == "map" else low == pytest.approx(expected[0], abs=0.5)


def test_a_saved_display_range_is_kept(tmp_path):
    data = growing([10, 100])
    saved = dict(cal_min=20, cal_max=60)
    assert set(displayed_ranges(tmp_path / "image.nii", data, **saved)) == {(20, 60)}
    (low, high), = set(displayed_ranges(tmp_path / "map.nii", data, "map", **saved))
    assert -1e-3 < low < data.min() and high == 60
    assert set(displayed_ranges(tmp_path / "labels.nii", (data > 5).astype(np.uint8), "labels")) == {(0, 0)}


def test_display_ranges_of_unusual_sequences(tmp_path):
    counts = growing([10, 100], dtype=np.int16)
    # Stored values can be scaled, also with a negative slope.
    (low, high), = set(displayed_ranges(tmp_path / "scaled.nii", counts, "map", slope=-2.0, inter=5.0))
    assert low == pytest.approx(5 - 2 * counts.max(), abs=0.01) and high == pytest.approx(5, abs=1)
    # Mostly empty images keep their zeros black, and the zeros do not set the upper end.
    sparse = np.zeros((20, 20, 20, 2), np.int16)
    sparse[8:12, 8:12, 8:12] = [[[[100, 200]]]]
    assert set(displayed_ranges(tmp_path / "sparse.nii", sparse)) == {(0, 200)}
    infinite = growing([10, 100])
    infinite[0, 0, 0] = np.inf, -np.inf
    (low, high), = set(displayed_ranges(tmp_path / "infinite.nii", infinite, "map"))
    assert -1e-3 < low < 0.01 and 90 < high < 100
    # Without two different values there is no range to share.
    for value in (0, 7, np.nan):
        assert set(displayed_ranges(tmp_path / "constant.nii", np.full((4, 4, 4, 2), value, np.float32), "map")) == {(0, 0)}


def test_a_display_range_reads_only_as_much_as_a_frame_may(tmp_path, monkeypatch):
    data = growing([1, 2, 3, 4, 5, 6, 7, 80])
    size = data[..., 0].nbytes
    read = []
    monkeypatch.setattr(_frames, "_read_exact", lambda reader, count, exact=_frames._read_exact:
                        read.append(count) or exact(reader, count))
    for name, frames, expected in (("series.nii", [0, 7], 80), ("series.nii.gz", [0, 2], 3)):
        read.clear()
        limits = dict(expanded=3 * size + 352)
        (_, high), = set(displayed_ranges(tmp_path / name, data, "map", frames, limits))
        assert high == pytest.approx(expected, rel=0.1)
        # Both requested frames, and the frames that were measured.
        assert sum(read) <= 348 + 2 * (3 * size + 352) + 3 * size + 352


def test_a_damaged_end_does_not_hide_the_frames_before_it(tmp_path):
    path = tmp_path / "series.nii.gz"
    data = growing([10, 100, 50])
    displayed_ranges(path, data)
    path.write_bytes(path.read_bytes()[:-9000])
    series = spatial_grid(path).series
    store = FrameStore(64)
    with store.response(path, "layer", series, 1, kind="image", validate=lambda: None) as response:
        header = nib.Nifti1Image.from_bytes(response.get_data()).header
    assert 80 < header["cal_max"] < 100
    with pytest.raises(VolumeError, match="truncated"):
        store.response(path, "layer", series, 2, kind="image", validate=lambda: None)
