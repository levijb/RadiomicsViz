"""Exercise the installed Windows picker through the PowerShell launch boundary."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from radiomicviz.viewer.desktop_picker import PickerUnavailable, choose_paths


def check():
    if os.name != "nt":
        print("Skipped Windows picker regression on a non-Windows host.")
        return
    root = os.environ["SYSTEMROOT"]
    folder = Path(root).anchor + "Synthetic study"
    image = str(Path(folder) / "tést image.nii.gz")
    for role, paths in (("results", [folder]), ("image", [image]), ("image", []),
                        ("map", [image]), ("map-folder", [folder]), ("map-folder", [])):
        payload = json.dumps(paths, ensure_ascii=False).encode("utf-8")
        with patch.dict(os.environ, {"SYSTEMROOT": root}, clear=True), patch(
            "radiomicviz.viewer.desktop_picker.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=payload),
        ) as run:
            assert choose_paths(role) == list(map(Path, paths))
            command, = run.call_args.args
            assert Path(command[0]).is_absolute() and Path(command[0]).is_file()
            assert Path(command[0]).name.lower() == "powershell.exe"
            assert "-STA" in command and run.call_args.kwargs["env"]["RVZ_PICK_ROLE"] == role
            assert "PickFolders = 0x20" in command[-1] and "ForceFileSystem = 0x40" in command[-1]
            assert "FolderBrowserDialog" not in command[-1] and "OpenFileDialog" in command[-1]
            assert run.call_args.kwargs["env"]["SYSTEMROOT"] == root
    with patch("radiomicviz.viewer.desktop_picker.subprocess.run", side_effect=OSError):
        try:
            choose_paths("results")
        except PickerUnavailable as error:
            assert "Windows PowerShell" in str(error) and "--results PATH" in str(error)
        else:
            raise AssertionError("Expected guidance after the dialog failed to launch")
    print("Installed Windows picker with simulated PowerShell responses: uppercase SYSTEMROOT, file and folder "
          "routing, cancellation, and startup error.")


if __name__ == "__main__":
    check()
