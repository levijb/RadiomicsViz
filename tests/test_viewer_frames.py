"""The single frame slot is freed when a client goes away, in the server the viewer really runs."""

import gzip
import http.client
import json
import os
import socket
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import urlsplit

import nibabel as nib
import numpy as np
import pytest

from radiomicviz.viewer import _frames, server as viewer_server
from radiomicviz.viewer._frames import FrameStore
from radiomicviz.viewer._volumes import VolumeError, VolumeStore
from radiomicviz.viewer.app import build_app
from radiomicviz.viewer.inputs import spatial_grid
from radiomicviz.viewer.manual import ManualFiles

TOKEN = "synthetic-frame-disconnect"


@pytest.fixture
def viewer(tmp_path, request):
    # An uncompressed frame is large enough that an unread response cannot fit in the socket buffers.
    path = tmp_path / request.param
    shape = (96, 96, 96, 4) if path.suffix == ".gz" else (256, 256, 128, 2)
    image = nib.Nifti1Image(np.random.default_rng(1).integers(0, 4000, shape).astype(np.int16), np.eye(4))
    image.header.set_xyzt_units("mm")
    image.to_filename(path)
    app = build_app(None, image=path, access_token=TOKEN)
    client = app.test_client()
    client.get("/?token=" + TOKEN)
    layer, = client.get("/api/files").json
    server = viewer_server.create_server("127.0.0.1", 0, app)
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


@pytest.mark.parametrize("viewer", ["frames.nii"], indirect=True)
def test_the_browser_closes_a_connection_first(viewer, monkeypatch):
    """Antivirus software can lose the end of a large answer when the server closes first."""
    host, cookie, url = viewer

    def answered():
        client = ask(host, cookie, url(1))
        response = http.client.HTTPResponse(client)
        response.begin()
        assert response.status == 200 and len(response.read()) > 4_000_000
        return client

    with answered() as client:
        client.settimeout(0.5)
        with pytest.raises(TimeoutError):
            client.recv(1)
        assert status(host, cookie, url(0)) == 200, "the open connection kept the frame slot"
        client.settimeout(5)
        client.shutdown(socket.SHUT_WR)
        assert client.recv(1) == b""
    monkeypatch.setattr(viewer_server, "CLOSE_WAIT_SECONDS", 0.1)
    with answered() as client:
        client.settimeout(5)
        assert client.recv(1) == b"", "the server waited too long for a client that never closes"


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
    other = tmp_path / "other.nii"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4, 3), dtype=np.int16), np.eye(4)), other)
    with manual.frames.response(layer.path, layer.id, grid.series, 1, kind="image", validate=lambda: None):
        assert manual.add("image", [other])[0].path == other


@pytest.mark.parametrize("name", ["series.nii", "series.nii.gz"])
def test_adding_a_sequence_reads_only_its_first_frame(tmp_path, read, name):
    """A large file takes long to read, and the page shows that it is loading only after the file was added."""
    path = tmp_path / name
    end = 352 + write_series(path, growing([1, 2, 3])).frame_bytes
    assert ManualFiles(64, False).add("image", [path])[0].path == path
    assert end <= sum(read) < 1.1 * end
    content = path.read_bytes()
    path.write_bytes(content[:len(content) // 4])
    with pytest.raises(VolumeError, match=f"^{name}: the NIfTI data are truncated$"):
        ManualFiles(64, False).add("image", [path])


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


def write_series(path, data, **header):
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
    return spatial_grid(path).series


@pytest.mark.parametrize("slope", [0, np.nan])
def test_an_intercept_without_a_slope_scales_nothing(tmp_path, slope):
    """NiiVue would add it all the same, unlike the curve, the labels and the NIfTI standard."""
    data = np.arange(2 * 3 * 4 * 2, dtype=np.int16).reshape(2, 3, 4, 2)
    path = tmp_path / "series.nii"
    series = write_series(path, data, scl_slope=slope, scl_inter=50)
    with FrameStore(64).response(path, "layer", series, 1, kind="image", validate=lambda: None) as response:
        frame = response.get_data()
    write_series(path, data[..., 0], scl_slope=slope, scl_inter=50)
    original = path.read_bytes()
    kind, volume, _ = VolumeStore(64).layer(path)
    assert kind == "bytes" and path.read_bytes() == original
    for sent, stored in ((frame, data[..., 1]), (volume, data[..., 0])):
        assert nib.Nifti1Header(sent[:348])["scl_inter"] == 0
        assert np.array_equal(np.asanyarray(nib.Nifti1Image.from_bytes(sent).dataobj), stored)
    # The manifest viewer's range and a mask's center come from what ITK reads. ITK adds the intercept too.
    ranges = VolumeStore(64).stats(path, "image")
    assert data.min() <= ranges["cal_min"] < ranges["cal_max"] <= data.max()
    assert VolumeStore(64).centroid(path, int(data[1, 2, 3, 0])) == [1, 2, 3]
    # NiiVue takes an intercept that is not a number for 0. The file can be sent as it is.
    write_series(path, data[..., 0], scl_slope=slope, scl_inter=np.nan)
    assert VolumeStore(64).layer(path)[:2] == ("file", path)


def displayed_ranges(path, data, kind="image", frames=None, limits=None, **header):
    """The display range that the viewer sends with each frame of a sequence."""
    series = write_series(path, data, **header)
    store = FrameStore(64)
    if limits:
        store.limits = replace(store.limits, **limits)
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
    # Too few voxels to be among the samples still give a range.
    rare = np.zeros((40, 40, 40, 3), np.float32)
    rare[20, 21, 22] = 5, 50, 500
    for kind in ("image", "map"):
        (low, high), = set(displayed_ranges(tmp_path / "rare.nii", rare, kind))
        assert low == pytest.approx(0, abs=1e-3) and high == 500
    # One extreme voxel does not hide an object that has the same value everywhere.
    for edge in (5, 14):
        flat = np.zeros((40, 40, 40, 3), np.float32)
        flat[edge:-edge, edge:-edge, edge:-edge] = 1
        flat[20, 21, 22, 1] = 10_000
        assert set(displayed_ranges(tmp_path / "flat.nii", flat)) == {(0, 1)}
    # An image is measured beyond its center when that has no two different values, or only a few voxels of noise.
    for center, noise in ((7, 7), (0, 1)):
        ring = growing([10, 100])
        ring[5:15, 5:15, 5:15] = center
        ring[10, 10, 10, 0] = noise
        (low, high), = set(displayed_ranges(tmp_path / "ring.nii", ring))
        assert low < 1 and 90 < high < 100
    # A rounding error is not a different value.
    for dtype, value in ((np.float64, 1.0), (np.float32, 0.1)):
        nearly = np.full((20, 20, 20, 2), value, dtype)
        nearly[::3] = np.nextafter(nearly[::3], 9)
        nearly[10, 10, 10] = 50
        for kind in ("image", "map"):
            (low, high), = set(displayed_ranges(tmp_path / "nearly.nii", nearly, kind))
            assert low == pytest.approx(value, abs=1e-3) and high == 50
    # Neither does faint noise on zeros set the range.
    faint = np.zeros((20, 20, 20, 2), np.float32)
    faint[:, 10, 6:10] = 1e-12
    faint[8:12, 10:12, 10] = 50
    for kind in ("image", "map"):
        (_, high), = set(displayed_ranges(tmp_path / "faint.nii", faint, kind))
        assert 10 < high <= 50
    # One extreme voxel does not make other differences look like rounding errors.
    for dtype, peak, extreme in ((np.float32, 1, 1e7), (np.float32, 1, 3.4e38), (np.float64, 1, 1e300), (np.int32, 1000, 2**31 - 1)):
        spike = growing([peak, peak], dtype=dtype)
        spike[10, 10, 10, 0] = extreme
        for kind in ("image", "map"):
            (_, high), = set(displayed_ranges(tmp_path / "spike.nii", spike, kind))
            assert .9 * peak < high < peak
    # NiiVue ignores a recorded range of 0 to 255 unless the data are 8-bit.
    full = np.zeros((8, 8, 8, 2), np.int16)
    full[:, ::2] = 255
    (low, high), = set(displayed_ranges(tmp_path / "bytes.nii", full))
    assert low == 0 and 255 < high < 255.001
    (low, high), = set(displayed_ranges(tmp_path / "scaled.nii", full * 10, slope=0.1))
    assert low == 0 and 255 < high < 255.001
    wide = growing([1000, 2000], dtype=np.int16)
    (_, high), = set(displayed_ranges(tmp_path / "wide.nii", wide, cal_min=0, cal_max=255))
    assert high > 1500
    # Without two different values there is no range to share.
    for value in (0, 7, np.nan):
        assert set(displayed_ranges(tmp_path / "constant.nii", np.full((4, 4, 4, 2), value, np.float32), "map")) == {(0, 0)}


@pytest.fixture
def read(monkeypatch):
    """The number of bytes in each read."""
    counts = []
    monkeypatch.setattr(_frames, "_read_exact", lambda reader, count, exact=_frames._read_exact:
                        counts.append(count) or exact(reader, count))
    return counts


def test_a_gzip_file_is_measured_as_far_as_its_frames_can_be_shown(tmp_path, read):
    data = growing([1, 2, 3, 4, 5, 6, 7, 80])
    end = 352 + 3 * data[..., 0].nbytes
    (_, high), = set(displayed_ranges(tmp_path / "series.nii.gz", data, "map", [0, 2], dict(expanded=end)))
    assert high == pytest.approx(3, rel=0.1)
    # The header, the measurement and both frames.
    assert sum(read) <= 348 + 3 * end


@pytest.mark.parametrize("kind", ["image", "map"])
def test_a_large_uncompressed_sequence_is_measured_in_part(tmp_path, monkeypatch, read, kind):
    """A slow drive would otherwise need long to show the first frame."""
    data = growing([1, 2, 3, 4, 5, 6, 7, 80])
    slice_bytes = data[:, :, 0, 0].nbytes
    for budget in (16, 8, 3):
        read.clear()
        monkeypatch.setitem(_frames.SAMPLED_BYTES, kind, budget * slice_bytes)
        (_, high), = set(displayed_ranges(tmp_path / "series.nii", data, kind, frames=[0, 7]))
        assert high > 60
        assert sum(read) <= 348 + budget * slice_bytes + 2 * data[..., 0].nbytes


def test_every_frame_of_a_large_sequence_can_be_shown(tmp_path):
    """Frames of 40 MiB, the last of which ends 320 MiB into the expanded file."""
    path, shape = tmp_path / "large.nii.gz", (256, 256, 160)
    series = write_series(path, np.zeros((1, 1, 1, 1), np.float32))
    header = series.header.copy()
    header.set_data_shape((*shape, 8))
    path.write_bytes(gzip.compress(header.binaryblock + bytes(4)) + b"".join(
        gzip.compress(np.full(shape, value, np.float32).tobytes(), 1) for value in range(1, 9)))
    with FrameStore(64).response(path, "layer", spatial_grid(path).series, 7, kind="map", validate=lambda: None) as response:
        packet = nib.Nifti1Image.from_bytes(response.get_data())
    assert packet.shape == shape and set(np.unique(packet.dataobj)) == {8}
    assert packet.header["cal_min"] < 1 and packet.header["cal_max"] > 7


class GzipSeries:
    """A sequence in several gzip members, as some programs write them. Its frames are not kept after they were sent."""

    def __init__(self, path, store=None):
        self.path = path
        self.store = store or FrameStore(64)
        self.store.limits = replace(self.store.limits, cache=0)

    def write(self, peaks):
        self.data = growing(peaks, (24, 24, 24), np.int16)
        write_series(self.path, self.data)
        raw = gzip.decompress(self.path.read_bytes())
        self.path.write_bytes(b"".join(gzip.compress(raw[at:at + 100_000], 1) for at in range(0, len(raw), 100_000)))
        self.series = spatial_grid(self.path).series
        return self

    def expanded(self, frame, kind="labels"):
        """Check a frame, and return how much of the file was expanded to find it."""
        with self.store.response(self.path, "layer", self.series, frame, kind=kind, validate=lambda: None) as response:
            packet = nib.Nifti1Image.from_bytes(response.get_data())
        assert np.array_equal(packet.dataobj.get_unscaled(), self.data[..., frame])
        return int(response.headers["X-Frame-Expanded"])


@pytest.mark.parametrize("kind", ["map", "labels"])
def test_a_late_frame_does_not_expand_the_whole_file_again(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(_frames, "STATE_STEP", 3 * _frames.BLOCK)
    file = GzipSeries(tmp_path / "series.nii.gz").write(range(100, 1300, 100))
    nearby = file.series.frame_bytes + 4 * _frames.BLOCK
    whole = 352 + file.data.nbytes
    first = file.expanded(11, kind)
    if kind == "map":
        # Its display range was measured before, and that reads the whole file.
        assert first <= nearby < whole
    else:
        assert first == whole
    assert all(file.expanded(frame, kind) <= nearby for frame in (11, 0, 6, 5, 10))


def test_the_limit_for_compressed_input_holds_for_a_late_frame(tmp_path, monkeypatch, read):
    """A file can hold any number of empty gzip members."""
    monkeypatch.setattr(_frames, "STATE_STEP", _frames.BLOCK)
    file = GzipSeries(tmp_path / "series.nii.gz").write([30_000] * 3)
    file.path.write_bytes(gzip.compress(b"") * 20_000 + file.path.read_bytes())
    for kind in ("labels", "map"):  # Without and with places that were saved while the range was measured.
        with pytest.raises(VolumeError, match="compressed input exceeds"):
            file.expanded(2, kind)


def test_refresh_forgets_the_places_in_a_file(tmp_path, monkeypatch):
    monkeypatch.setattr(_frames, "STATE_STEP", _frames.BLOCK)
    file = GzipSeries(tmp_path / "series.nii.gz").write(range(1000, 2200, 100))
    assert file.expanded(11) > file.expanded(9)
    # Another file with the same size and time takes its place.
    before = file.path.stat()
    file.write(range(100, 1300, 100))
    file.path.write_bytes(file.path.read_bytes().ljust(before.st_size, b"\0"))
    os.utime(file.path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert file.path.stat().st_size == before.st_size
    file.store.invalidate(2)
    assert file.expanded(9) > file.expanded(8)


def test_only_the_files_used_last_keep_their_places(tmp_path, monkeypatch):
    monkeypatch.setattr(_frames, "STATE_STEP", _frames.BLOCK)
    monkeypatch.setattr(_frames, "SAVED_STATES", 8)
    store = FrameStore(64)
    files = {name: GzipSeries(tmp_path / (name + ".nii.gz"), store).write([9, 9, 9]) for name in "abc"}
    # Each file has four places.
    started_over = [files[name].expanded(2) == 352 + files[name].data.nbytes for name in "abcacb"]
    assert started_over == [True, True, True, False, False, True]


def test_a_measurement_stops_when_the_browser_has_gone(tmp_path, monkeypatch):
    path = tmp_path / "series.nii.gz"
    data = growing(range(1, 41), (10, 10, 10))
    series = write_series(path, data)
    checks, read = [], []

    def gone(_client):
        checks.append(1)
        if len(checks) > 5:
            raise VolumeError("cancelled", "the browser cancelled this frame")

    monkeypatch.setattr(_frames, "_require_client", gone)
    monkeypatch.setattr(_frames, "_read_exact", lambda reader, count, exact=_frames._read_exact:
                        read.append(count) or exact(reader, count))
    with pytest.raises(VolumeError, match="cancelled"):
        FrameStore(64).response(path, "layer", series, 0, kind="map", validate=lambda: None)
    assert sum(read) < 6 * data[..., 0].nbytes


@pytest.mark.parametrize("name", ["series.nii", "series.nii.gz"])
@pytest.mark.parametrize("kind", ["image", "map"])
def test_a_cancelled_measurement_goes_on_where_it_stopped(tmp_path, monkeypatch, read, name, kind):
    """Each move of the frame slider cancels a request. A large file would never be read to its end."""
    monkeypatch.setattr(_frames, "STATE_STEP", _frames.BLOCK)
    path, data = tmp_path / name, growing(range(1, 13))
    expected = displayed_ranges(path, data, kind, [11])
    series, store, checks = spatial_grid(path).series, FrameStore(64), []

    def impatient(_client):
        checks.append(1)
        if len(checks) % 7 == 0:
            raise VolumeError("cancelled", "the browser cancelled this frame")

    monkeypatch.setattr(_frames, "_require_client", impatient)
    # The measurement of another file, which was not finished either, has no part in this one.
    other = write_series(tmp_path / ("other " + name), growing([900] * 12))
    with pytest.raises(VolumeError, match="cancelled"):
        store.response(tmp_path / ("other " + name), "layer", other, 0, kind=kind, validate=lambda: None)
    read.clear()
    for attempt in range(12):
        try:
            response = store.response(path, "layer", series, 11, kind=kind, validate=lambda: None)
            break
        except VolumeError as error:
            assert error.code == "cancelled"
    with response:
        header = nib.Nifti1Image.from_bytes(response.get_data()).header
    assert attempt > 0 and [(header["cal_min"], header["cal_max"])] == expected
    assert sum(read) < (2 if name.endswith(".gz") else 1.2) * data.nbytes


def test_a_new_attempt_reads_only_what_is_missing(tmp_path, monkeypatch, read):
    monkeypatch.setattr(_frames, "STATE_STEP", _frames.BLOCK)
    now = [0]
    monkeypatch.setattr(_frames, "time", SimpleNamespace(monotonic=lambda: now[0]))
    file = GzipSeries(tmp_path / "series.nii.gz").write(range(100, 1300, 100))
    exact = _frames._read_exact

    def damaged(reader, count):
        if reader.expanded >= file.series.offset + 10 * file.series.frame_bytes:
            raise OSError("the network path was not found")
        return exact(reader, count)

    monkeypatch.setattr(_frames, "_read_exact", damaged)
    file.expanded(0, "map")
    monkeypatch.setattr(_frames, "_read_exact", exact)
    now[0] += _frames.RETRY_SECONDS
    read.clear()
    file.expanded(11, "map")
    # Two frames for the range, the last of them again to show it, and what lies between them and the places before.
    assert sum(read) < 3 * file.series.frame_bytes + 2 * 3 * _frames.BLOCK


def test_a_display_range_is_not_remembered_when_it_may_be_wrong(tmp_path, monkeypatch):
    path = tmp_path / "series.nii"
    store = FrameStore(64)
    now, measured = [0], []  # The clock, and one item for each measurement.
    monkeypatch.setattr(_frames, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(_frames, "_measured_range", lambda *args, measure=_frames._measured_range:
                        measured.append(1) or measure(*args))

    def shown(series, frame):
        with store.response(path, "layer", series, frame, kind="map", validate=lambda: None) as response:
            return float(nib.Nifti1Image.from_bytes(response.get_data()).header["cal_max"])

    # The drive cannot read the second frame. The first, dark one is shown all the same.
    series = write_series(path, growing([10, 100]))
    exact = _frames._read_exact

    def damaged(reader, count):
        if reader.tell() >= series.offset + series.frame_bytes:
            raise OSError("the network path was not found")
        return exact(reader, count)

    def broken(reader, count):
        raise OSError("the network path was not found")

    monkeypatch.setattr(_frames, "_read_exact", damaged)
    for _ in range(3):
        assert 9 < shown(series, 0) < 10
        with pytest.raises(VolumeError, match="cannot be read"):
            shown(series, 1)
    assert len(measured) == 1
    # Later it cannot read anything for a moment. That does not discard the range.
    now[0] += _frames.RETRY_SECONDS
    monkeypatch.setattr(_frames, "_read_exact", broken)
    with pytest.raises(VolumeError, match="cannot be read"):
        shown(series, 1)
    monkeypatch.setattr(_frames, "_read_exact", exact)
    assert 9 < shown(series, 0) < 10 and len(measured) == 2
    now[0] += _frames.RETRY_SECONDS
    assert shown(series, 0) == shown(series, 1) > 90 and len(measured) == 3
    # Refresh files, after another file with the same size and time took its place.
    times = path.stat()
    series = write_series(path, growing([10, 1000]))
    os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
    assert shown(series, 0) < 100
    store.invalidate(2)
    assert shown(series, 0) > 900


@pytest.mark.parametrize("failing", [1, 2])
def test_a_short_failure_does_not_widen_the_range(tmp_path, monkeypatch, failing):
    data = np.full((20, 20, 20, 3), 1000, np.float32)
    data[5:15, 5:15, 5:15] = growing([10, 10, 10], (10, 10, 10))
    exact, failures = _frames._read_exact, [OSError("the network path was not found")] * failing

    def unsteady(reader, count):
        if failures and count > 348:  # Not in the header.
            raise failures.pop()
        return exact(reader, count)

    monkeypatch.setattr(_frames, "_read_exact", unsteady)
    monkeypatch.setattr(_frames, "RETRY_SOON_SECONDS", 0)
    first, *others = displayed_ranges(tmp_path / "series.nii", data, frames=[0, 1, 2, 0])
    assert first == ((0, 0) if failing > 1 else others[0]) and all(9 < high < 10 for _, high in others)


@pytest.mark.parametrize("bad, low, high", [([1], 45, 50), ([0, 1], -1, 1)])
def test_unreadable_frames_do_not_slow_down_the_others(tmp_path, monkeypatch, bad, low, high):
    path = tmp_path / "series.nii"
    series = write_series(path, growing([10, 100, 50, 50]))
    exact, store, failures = _frames._read_exact, FrameStore(64), []

    def damaged(reader, count):
        if (reader.tell() - series.offset) / series.frame_bytes in bad:
            failures.append(count)
            raise OSError("the network path was not found")
        return exact(reader, count)

    monkeypatch.setattr(_frames, "_read_exact", damaged)
    monkeypatch.setattr(_frames, "time", SimpleNamespace(monotonic=lambda: 0))
    hits = []
    for frame in (2, 3, 2, 3):
        with store.response(path, "layer", series, frame, kind="map", validate=lambda: None) as response:
            hits.append(response.headers["X-Frame-Cache-Hit"])
            assert low < float(nib.Nifti1Image.from_bytes(response.get_data()).header["cal_max"]) < high
    assert hits == ["0", "0", "1", "1"] and len(failures) == len(bad)


def test_an_unreadable_frame_does_not_leave_the_others_without_a_range(tmp_path, monkeypatch):
    data = np.zeros((40, 40, 40, 3), np.float32)
    data[5:-5, 5:-5, 5:-5] = 1
    exact = _frames._read_exact

    def damaged(reader, count):
        if reader.tell() >= 352 + 2 * data[..., 0].nbytes:
            raise OSError("the network path was not found")
        return exact(reader, count)

    monkeypatch.setattr(_frames, "_read_exact", damaged)
    assert set(displayed_ranges(tmp_path / "series.nii", data, frames=[0, 1])) == {(0, 1)}


def test_a_damaged_end_does_not_hide_the_frames_before_it(tmp_path):
    path = tmp_path / "series.nii.gz"
    data = growing([10, 100, 50])
    write_series(path, data)
    path.write_bytes(path.read_bytes()[:-9000])
    series = spatial_grid(path).series
    store = FrameStore(64)
    with store.response(path, "layer", series, 1, kind="image", validate=lambda: None) as response:
        header = nib.Nifti1Image.from_bytes(response.get_data()).header
    assert 80 < header["cal_max"] < 100
    with pytest.raises(VolumeError, match="truncated"):
        store.response(path, "layer", series, 2, kind="image", validate=lambda: None)


def curve(path, voxel, *, store=None, client=None):
    grid = spatial_grid(path)
    return (store or FrameStore(64)).curve(path, grid.series, voxel, validate=lambda: None, client=client)


@pytest.mark.parametrize("name", ["series.nii", "series.nii.gz"])
def test_a_curve_holds_the_stored_values_of_one_voxel(tmp_path, monkeypatch, name):
    path = tmp_path / name
    data = growing([5, 700, 30, 9, 2000, 1], (7, 5, 4), np.int16)
    write_series(path, data)
    voxels = ((0, 0, 0), (6, 4, 3), (2, 3, 1), (3, 0, 1))
    for kept in (_frames.KEPT_SLICES, 7 * 5 * 2 * 6 - 1):
        monkeypatch.setattr(_frames, "KEPT_SLICES", kept)
        store = FrameStore(64)
        assert all(curve(path, voxel, store=store) == data[voxel].tolist() for voxel in voxels)
    # The recorded scaling applies, as in the value under the image.
    write_series(path, data, slope=0.5, inter=-3)
    assert curve(path, (2, 3, 1)) == (data[2, 3, 1] * 0.5 - 3).tolist()
    # JSON has no number for these.
    values = data.astype(np.float32)
    values[2, 3, 1, 1:4] = np.nan, np.inf, -np.inf
    write_series(path, values)
    assert curve(path, (2, 3, 1)) == [values[2, 3, 1, 0], None, None, None, *values[2, 3, 1, 4:]]


def test_a_curve_reads_a_compressed_slice_once(tmp_path, monkeypatch, read):
    path, data, store = tmp_path / "series.nii.gz", growing([1, 2, 3], (6, 5, 4)), FrameStore(64)
    write_series(path, data)
    grid = spatial_grid(path)
    for voxel, passes in (((1, 1, 1), 1), ((5, 4, 1), 0), ((1, 1, 2), 1), ((1, 1, 1), 1)):
        read.clear()
        assert store.curve(path, grid.series, voxel, validate=lambda: None) == data[voxel].tolist()
        assert bool(read) == bool(passes)
    # Two files that are shown at once keep a slice each, as far as there is room.
    other = tmp_path / "map.nii.gz"
    write_series(other, data * 2)
    pair = [(file, spatial_grid(file).series, values) for file, values in ((path, data), (other, data * 2))]
    for room, again in ((_frames.KEPT_SLICES, 0), (6 * 5 * 4 * 3, 2)):
        monkeypatch.setattr(_frames, "KEPT_SLICES", room)
        store = FrameStore(64)
        for voxel in ((1, 1, 1), (2, 1, 1)):
            passes = 0
            for file, series, values in pair:
                read.clear()
                assert store.curve(file, series, voxel, validate=lambda: None) == values[voxel].tolist()
                passes += bool(read)
        assert passes == again
    # A refresh forgets them, also one that comes while a file is being read.
    store.invalidate(1)
    for generation, passes in ((0, 1), (0, 1), (1, 1), (1, 0)):
        read.clear()
        store.curve(path, grid.series, (1, 1, 1), validate=lambda: None, generation=generation)
        assert bool(read) == bool(passes)
    # Another file in its place is read again.
    write_series(path, data + 1)
    os.utime(path, ns=(1, 1))
    assert store.curve(path, spatial_grid(path).series, (1, 1, 1), validate=lambda: None) == (data[1, 1, 1] + 1).tolist()


def test_a_curve_ends_where_a_sequence_can_no_longer_be_read(tmp_path):
    data = growing([1, 2, 3, 4], (6, 5, 4))
    for name in ("series.nii", "series.nii.gz"):
        path = tmp_path / name
        write_series(path, data)
        raw = path.read_bytes() if path.suffix == ".nii" else gzip.decompress(path.read_bytes())
        for frames in (2, 0):
            cut = raw[:352 + frames * data[..., 0].nbytes + 8]
            path.write_bytes(gzip.compress(cut) if path.suffix == ".gz" else cut)
            if frames:
                assert curve(path, (1, 1, 1)) == data[1, 1, 1, :2].tolist()
            else:
                with pytest.raises(VolumeError, match="cannot be read"):
                    curve(path, (1, 1, 1))
    write_series(path, data)
    store = FrameStore(64)
    store.limits = replace(store.limits, expanded=352 + 3 * data[..., 0].nbytes)
    assert curve(path, (1, 1, 1), store=store) == data[1, 1, 1, :3].tolist()
    store.limits = replace(store.limits, expanded=0)
    assert curve(path, (1, 1, 1), store=store) == []


@pytest.mark.parametrize("viewer", ["frames.nii.gz"], indirect=True)
def test_a_curve_stops_when_the_browser_has_gone(viewer, monkeypatch):
    host, cookie, url = viewer
    query = url(0).replace("?", "/curve?") + "&at=1,2,3"
    slow = threading.Event()

    def read(reader, size, exact=_frames._read_exact):
        slow.set()
        time.sleep(0.005)
        return exact(reader, size)

    whole = json.loads(content(host, cookie, query))["values"]
    assert len(whole) == 4
    # A frame can be sent while a curve is being read, and a curve that nobody waits for makes way for the next one.
    monkeypatch.setattr(_frames, "_read_exact", read)
    client = ask(host, cookie, query.replace("at=1,2,3", "at=1,2,9"))
    assert slow.wait(5)
    monkeypatch.undo()
    assert status(host, cookie, url(0)) == 200
    client.close()
    start = time.monotonic()
    assert json.loads(content(host, cookie, query.replace("at=1,2,3", "at=1,2,10")))["values"]
    assert time.monotonic() - start < 5


def test_a_curve_needs_a_position_in_a_sequence(tmp_path):
    affine = np.diag([-2.0, 3, 4, 1])
    affine[:3, 3] = 10, -20, 30
    data = growing([1, 2, 3], (6, 5, 4), np.int16)
    for name, values in (("series.nii", data), ("one.nii", data[..., 0])):
        nib.Nifti1Image(values, affine).to_filename(tmp_path / name)
    for name in ("series.nii", "one.nii"):
        client = build_app(None, image=tmp_path / name, access_token=TOKEN).test_client()
        client.get("/?token=" + TOKEN)
        layer, = client.get("/api/files").json

        def ask_for(at, revision=layer["revision"]):
            return client.get(f"/api/files/{layer['id']}/curve", query_string={"revision": revision, "at": at})

        if name == "one.nii":
            assert ask_for("10,-20,30").status_code == 422
            continue
        for voxel in ((0, 0, 0), (5, 4, 3), (2, 1, 3)):
            world = affine[:3, :3] @ voxel + affine[:3, 3]
            # Anywhere in the voxel.
            for shift in (0, 0.9, -0.9):
                answer = ask_for(",".join(map(str, world + shift)))
                assert answer.status_code == 200 and answer.json == {"values": data[voxel].tolist()}
        for at in ("", "1,2", "1,2,x", "1,2,nan", "1,2,inf", "11.1,-20,30", "10,-20,60"):
            answer = ask_for(at)
            assert answer.status_code == 422 and str(tmp_path) not in answer.get_data(as_text=True), at
        assert ask_for("10,-20,30", "old").status_code == 409
        assert client.get("/api/files/unknown/curve").status_code == 404
