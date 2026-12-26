"""Every NIfTI file is drawn where ITK places it, or it is refused."""

from itertools import product

import nibabel as nib
import numpy as np
import pytest
import SimpleITK as sitk
from nibabel.affines import from_matvec
from nibabel.eulerangles import euler2mat

from radiomicviz.viewer._frames import FrameStore
from radiomicviz.viewer._volumes import VolumeError, VolumeStore
from radiomicviz.viewer.inputs import compare_grids, spatial_grid

VOLUME, SERIES = (4, 5, 6), (4, 5, 6, 2)
ORIGIN = [-30, -40, 15]
AFFINE = from_matvec(np.diag([2, 2, 3]), ORIGIN)
MOVED = from_matvec(np.diag([2, 2, 3]), [-10, -40, 15])
SHEARED = from_matvec([[2, 0, 0], [0, 2, 0], [0, 0.2, 3]], ORIGIN)


def write(path, shape, codes, sform, qform, image_type=nib.Nifti1Image, dtype=np.int16):
    image = image_type(np.arange(np.prod(shape)).astype(dtype).reshape(shape), None)
    image.header.set_xyzt_units("mm")
    image.header.set_qform(qform, codes[1])
    image.header.set_sform(sform, codes[0])
    image.to_filename(path)
    return path


def tilted(axis, degrees, size=(2, 2, 3), order=(-1, -1, 1)):
    turn = np.zeros(3)
    turn[axis] = np.radians(degrees)
    return from_matvec(euler2mat(*turn) @ np.diag(size) * order, ORIGIN)


def itk_affine(path):
    reader = sitk.ImageFileReader()
    reader.SetFileName(str(path))
    reader.ReadImageInformation()
    dimensions = reader.GetDimension()
    direction = np.reshape(reader.GetDirection(), (dimensions, dimensions))[:3, :3]
    return np.diag([-1, -1, 1, 1]) @ from_matvec(direction * reader.GetSpacing()[:3], reader.GetOrigin()[:3])


def drawn_affine(path, **options):
    """Where NiiVue draws the volume, or the first frame, that the viewer sends for a file."""
    values = np.asanyarray(nib.load(path).dataobj)
    grid = spatial_grid(path)
    if grid.series:
        with FrameStore(16).response(path, "layer", grid.series, 0, kind="image", validate=lambda: None) as response:
            image = nib.Nifti1Image.from_bytes(response.get_data())
        values = values[..., 0]
    else:
        kind, data, _ = VolumeStore(16).layer(path, **options)
        image = nib.load(data) if kind == "file" else nib.Nifti1Image.from_bytes(data)
    assert np.array_equal(np.asanyarray(image.dataobj), values)
    header = image.header
    if header["qform_code"] <= header["sform_code"]:
        return header.get_sform()
    b, c, d = (float(header["quatern_" + axis]) for axis in "bcd")
    if b * b + c * c + d * d > 1:  # NiiVue takes the root of the rest. Without one, it draws from the origin.
        return np.diag([*header.get_zooms(), 1])
    return header.get_qform()


def assert_refused(path):
    readers = [spatial_grid]
    if nib.load(path).ndim == 3:
        readers += [VolumeStore(16).layer, lambda path: VolumeStore(16).layer(path, mask=True)]
    for read in readers:
        with pytest.raises(VolumeError):
            read(path)


@pytest.mark.parametrize("shape", [VOLUME, SERIES])
@pytest.mark.parametrize("sform, qform", [
    (AFFINE, MOVED),
    (AFFINE, AFFINE * [-1, 1, 1, 1]),
    (AFFINE, AFFINE * [1, 1, -1, 1]),
    (SHEARED, AFFINE),
], ids=["moved", "x flipped", "z flipped", "sheared"])
def test_a_file_that_the_browser_would_misplace_is_refused(tmp_path, shape, sform, qform):
    for codes in product((0, 1, 2, 4), repeat=2):
        path = write(tmp_path / f"image{codes}.nii", shape, codes, sform, qform)
        try:
            itk = itk_affine(path)
        except RuntimeError:
            itk = None
        if any(codes) and itk is not None and np.allclose(itk, qform if codes[1] > codes[0] else sform):
            assert np.allclose(drawn_affine(path), itk), codes
        else:
            assert_refused(path)


@pytest.mark.parametrize("shape", [VOLUME, SERIES])
def test_a_file_that_the_browser_would_stretch_is_refused(tmp_path, shape):
    """ITK takes the voxel size from pixdim, and the browser takes it from the sform."""
    path = write(tmp_path / "image.nii", shape, (1, 0), AFFINE, AFFINE)
    data = bytearray(path.read_bytes())
    for size, opens in [(3, True), (3.0002, True), (1, False)]:
        data[88:92] = np.array(size, "<f4").tobytes()
        path.write_bytes(data)
        if opens:
            assert np.allclose(drawn_affine(path), itk_affine(path), rtol=0, atol=2e-5)
        else:
            assert_refused(path)


@pytest.mark.parametrize("shape", [VOLUME, SERIES])
@pytest.mark.parametrize("codes", [(2, 2), (2, 1), (1, 2), (0, 1)])
def test_a_tilted_volume_is_drawn_where_itk_places_it(tmp_path, shape, codes):
    """A qform's quaternion is rounded. That can turn a nearly straight volume a little, or leave NiiVue no transform."""
    for axis, degrees, order in product(range(3), (0.02, 0.05, 0.07, 5), [(-1, -1, 1), (-1, 1, 1)]):
        affine = tilted(axis, degrees, order=order)
        path = write(tmp_path / ("image.nii.gz" if axis else "image.nii"), shape, codes, affine, affine)
        drawn = drawn_affine(path)
        assert np.allclose(drawn, itk_affine(path), rtol=0, atol=2e-5)
        if shape == VOLUME:  # The masks of this file and of a copy by ITK lie on the image.
            assert np.allclose(drawn_affine(path, mask=True), drawn, rtol=0, atol=2e-5)
            copy = tmp_path / "copy.nii"
            sitk.WriteImage(sitk.ReadImage(str(path)), str(copy))
            assert not compare_grids(spatial_grid(path), spatial_grid(copy))["differences"]


@pytest.mark.parametrize("codes", [(2, 1), (1, 2)])
def test_a_small_turn_that_rounding_does_not_explain_is_refused(tmp_path, codes):
    for axis, start in product(range(3), (0, 20)):
        sform, qform = (tilted(axis, start + turn, (0.5, 0.5, 1)) for turn in (0.1, 0))
        path = write(tmp_path / "image.nii", (512, 512, 4), codes, sform, qform, dtype=np.uint8)
        with pytest.raises(VolumeError, match="would place this file differently"):
            spatial_grid(path)


def test_only_a_header_that_the_browser_would_misread_is_changed(tmp_path):
    path = write(tmp_path / "image.nii", VOLUME, (1, 1), tilted(2, 5), tilted(2, 5))
    assert VolumeStore(16).layer(path)[:2] == ("file", path)
    write(path, VOLUME, (0, 1), None, tilted(2, 5))
    kind, data, _ = VolumeStore(16).layer(path)
    assert kind == "bytes" and data[:348] != path.read_bytes()[:348] and data[348:] == path.read_bytes()[348:]


@pytest.mark.parametrize("name, image_type", [("image.nii", nib.Nifti2Image), ("M\udcfcller.nii", nib.Nifti1Image)],
                         ids=["NIfTI-2", "path"])
def test_a_sequence_that_itk_cannot_read_has_to_agree_with_itself(tmp_path, name, image_type):
    path = tmp_path / name
    for codes in [(0, 1), (1, 0), (1, 1), (2, 1), (1, 2)]:
        assert np.allclose(spatial_grid(write(path, SERIES, codes, AFFINE, AFFINE, image_type)).affine, AFFINE)
    for codes in [(1, 1), (2, 1), (1, 2), (2, 4)]:
        assert_refused(write(path, SERIES, codes, AFFINE, MOVED, image_type))


def test_an_unused_qform_may_hold_anything(tmp_path):
    image = nib.load(write(tmp_path / "image.nii", SERIES, (1, 0), AFFINE, AFFINE, nib.Nifti2Image))
    image.header["quatern_b"] = 1e200
    image.to_filename(tmp_path / "other.nii")
    assert np.allclose(spatial_grid(tmp_path / "other.nii").affine, AFFINE)
