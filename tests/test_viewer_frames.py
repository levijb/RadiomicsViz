"""The single frame slot is freed when a client goes away, in the server the viewer really runs."""

import http.client
import socket
import threading
import time
from urllib.parse import urlsplit

import nibabel as nib
import numpy as np
import pytest
from werkzeug.serving import make_server

from radiomicviz.viewer import _frames
from radiomicviz.viewer.app import build_app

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
