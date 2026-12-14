"""Open one modal file chooser on the viewer host. Return only the user's selections."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


_TITLES = {"results": "Open Compute results", "image": "Open background image",
           "segmentation": "Add mask / segmentation", "map": "Add quantitative map file",
           "map-folder": "Add quantitative map folder"}

_WINDOWS_DIALOG = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Windows.Forms
[Windows.Forms.Application]::EnableVisualStyles()
$owner = New-Object Windows.Forms.Form
$owner.Text = 'RadiomicsViz file picker'
$owner.Opacity = 0
$owner.TopMost = $true
try {
    # Give the modal dialog a taskbar owner so it can be brought forward.
    $owner.Show()
    $folder = $env:RVZ_PICK_ROLE -in 'results', 'map-folder'
    if ($folder) {
        $dialog = New-Object Windows.Forms.FolderBrowserDialog
        $dialog.Description = $env:RVZ_PICK_TITLE
        $dialog.ShowNewFolderButton = $false
    } else {
        $dialog = New-Object Windows.Forms.OpenFileDialog
        $dialog.Title = $env:RVZ_PICK_TITLE
        $dialog.Filter = 'MRI volumes (*.nii;*.nii.gz;*.nrrd)|*.nii;*.nii.gz;*.nrrd'
        $dialog.Multiselect = $env:RVZ_PICK_ROLE -eq 'segmentation'
        $dialog.CheckFileExists = $true
    }
    $paths = @()
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) {
        if ($folder) { $paths = @($dialog.SelectedPath) }
        else { $paths = @($dialog.FileNames) }
    }
    [Console]::Write((ConvertTo-Json -InputObject $paths -Compress))
} finally {
    if ($dialog) { $dialog.Dispose() }
    $owner.Dispose()
}
"""


class PickerUnavailable(Exception):
    pass


def _windows_system_directory() -> Path:
    from ctypes import WinDLL, WinError, create_unicode_buffer, get_last_error

    directory = create_unicode_buffer(32768)
    length = WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW(directory, len(directory))
    if not length:
        raise WinError(get_last_error())
    if length >= len(directory):
        raise OSError("Windows system directory exceeds the supported path length")
    return Path(directory.value)


def choose_paths(role: str) -> list[Path]:
    title = _TITLES[role]
    env = os.environ.copy()
    windows = os.name == "nt"
    try:
        if windows:
            shell = _windows_system_directory() / "WindowsPowerShell/v1.0/powershell.exe"
            command = [str(shell), "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOWS_DIALOG]
            env.update(RVZ_PICK_ROLE=role, RVZ_PICK_TITLE=title)
        else:
            # Tk needs its own main thread rather than a Flask request worker.
            command = [sys.executable, "-I", str(Path(__file__).resolve()), role]
        proc = subprocess.run(command, capture_output=True, check=True, env=env,
                              creationflags=subprocess.CREATE_NO_WINDOW if windows else 0)
        paths = json.loads(proc.stdout.decode("utf-8-sig"))
        if not isinstance(paths, list) or not all(isinstance(path, str) and path for path in paths):
            raise ValueError("The dialog did not return a list of file paths")
        return [Path(path) for path in paths]
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        desktop = "Windows desktop with Windows PowerShell" if windows else "desktop with Tk installed"
        raise PickerUnavailable(f"Could not open the file dialog. Run the viewer in a {desktop}, "
                                "or start it with radiomicviz view --results PATH or --image PATH.") from exc


def _tk_dialog(role):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        options = {"parent": root, "title": _TITLES[role]}
        if role in {"results", "map-folder"}:
            path = filedialog.askdirectory(**options, mustexist=True)
        else:
            options["filetypes"] = [("MRI volumes", ("*.nii", "*.nii.gz", "*.nrrd"))]
            if role == "segmentation":
                return list(filedialog.askopenfilenames(**options))
            path = filedialog.askopenfilename(**options)
        return [path] if path else []
    finally:
        root.destroy()


if __name__ == "__main__":
    print(json.dumps(_tk_dialog(sys.argv[1])))
