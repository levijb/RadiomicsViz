"""Build the deterministic paired fixture used to qualify the November reference."""

import sys
from pathlib import Path

import numpy as np
import SimpleITK as sitk


def write_fixture(inputs):
    assert not any(inputs.iterdir())
    z, y, x = np.indices((27, 25, 23), dtype=np.int32)
    roi = ((x - 10)**2 / 49 + (y - 12)**2 / 42.25 + (z - 13)**2 / 36) <= 1
    t1_texture = (13*x + 7*y + 17*z + 3*x*y + y*z) % 31 - 15
    flair_texture = (7*x + 19*y + 11*z + 5*x*z + 2*y*z) % 37 - 18
    t1 = 62 + 1.5*x + 0.5*y + 0.25*z + 28*(x >= 10) + 0.375*t1_texture
    flair = 87 + 0.25*x + 0.75*y + 1.25*z + 19*(y + z >= 25) + 0.5*flair_texture
    for relative, voxels in (
        ("anat/sub-synthetic_T1w_preprocessed.nii.gz", t1.astype(np.float32)),
        ("anat/sub-synthetic_FLAIR_preprocessed.nii.gz", flair.astype(np.float32)),
        ("lesions/lesion_001.nii.gz", roi.astype(np.uint8)),
    ):
        path = inputs / "sub-synthetic" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        image = sitk.GetImageFromArray(voxels)
        image.SetSpacing((1.0, 1.0, 1.0))
        image.SetOrigin((31.25, -24.5, 17.75))
        image.SetDirection((0, -1, 0, 1, 0, 0, 0, 0, 1))
        sitk.WriteImage(image, str(path), useCompression=True)


if __name__ == "__main__":
    write_fixture(Path(sys.argv[1]))
