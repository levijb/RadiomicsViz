"""Measure decoder limits in the Python process importing the installed viewer."""

import gzip
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import nibabel as nib
import numpy as np

from radiomicviz.viewer._frames import FrameStore
from radiomicviz.viewer.app import build_app


def check(root):
    source = root / "limits.nii.gz"
    data = np.stack([np.full((8, 8, 8), frame, np.int16) for frame in range(12)], axis=-1)
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_xyzt_units("mm")
    image.to_filename(source)
    raw = root / "limits.nii"
    image.to_filename(raw)
    # A valid header alone must not trigger a large allocation.
    huge = root / "huge.nii.gz"
    header = image.header.copy()
    header.set_data_shape((800, 800, 800, 3))
    with gzip.open(huge, "wb") as stream:
        stream.write(header.binaryblock)

    def client(path, **limits):
        env = {"RADIOMICVIZ_FRAME_" + key.upper() + "_BYTES": str(value) for key, value in limits.items()}
        with patch.dict(os.environ, env):
            app = build_app(None, image=path, access_token="synthetic-frame-budget")
        viewer = app.test_client()
        assert viewer.get("/?token=synthetic-frame-budget").status_code == 303
        layer, = viewer.get("/api/files").json
        return viewer, layer

    def url(layer, frame):
        return f"/api/files/{layer['id']}?revision={layer['revision']}&frame={frame}"

    for path, limits, reason in (
        (source, {"frame": 1023},
         "A frame of this sequence is too large to show (1,024 bytes of voxel data, the limit is 1,023)."),
        (source, {"live": 68000}, "frame requires 68288 live bytes; limit is 68000"),
        (source, {"expanded": 4096}, "Frame 12 lies too far into this compressed file (12,640 bytes expanded, "
         "the limit is 4,096). An uncompressed copy (.nii) shows all frames."),
    ):
        viewer, layer = client(path, **limits)
        with patch.object(FrameStore, "_decode", side_effect=AssertionError("a refused request entered the decoder")):
            result = viewer.get(url(layer, 11))
        assert result.status_code == 422 and result.json["message"] == reason, result.json
        print("Refused before allocating or decoding:", reason)
    viewer, layer = client(huge)
    assert "exceeds the package safety limit" in layer["error"]
    print("Oversized compressed 4D header refused without requiring a voxel payload.")

    viewer, layer = client(raw, live=70000, cache=2752, expanded=4096)
    in_flight = viewer.get(url(layer, 11), buffered=False)
    try:
        assert in_flight.status_code == 200
        assert int(in_flight.headers["X-Frame-Expanded"]) == 1024
        assert int(in_flight.headers["X-Frame-Live-Bound"]) == 68288
        second = viewer.get(url(layer, 0))
        assert second.status_code == 422 and second.json["error"] == "frame_busy", second.json
    finally:
        in_flight.close()
    with viewer.get(url(layer, 0), buffered=True) as result:
        assert result.status_code == 200
        assert int(result.headers["X-Frame-Live-Bound"]) == 69664
        assert int(result.headers["X-Frame-Cache-Bytes"]) == 2752
        assert result.headers["X-Frame-Cache-Hit"] == "0"
    print("Held one response open: second decode refused until close; peak live bound 69664/70000 bytes, "
          "retained 2752/2752. Uncompressed frame 11 read 1024 bytes via seek.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="rvz-frame-limits-") as temp:
        check(Path(temp))
