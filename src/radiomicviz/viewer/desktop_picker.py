"""Open one modal file chooser on the viewer host. Return only the user's selections."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


_TITLES = {"results": "Open Compute results", "image": "Open background image",
           "segmentation": "Add mask / segmentation", "map": "Add quantitative map file",
           "map-folder": "Add quantitative map folder", "compare": "Choose a scan to show side by side"}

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
    $paths = @()
    if ($folder) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class ExplorerFolderPicker {
    private const uint PickFolders = 0x20, ForceFileSystem = 0x40, PathMustExist = 0x800,
        NoChangeDirectory = 0x8, DoNotAddToRecent = 0x02000000;
    private const int Canceled = unchecked((int)0x800704C7);
    private const uint FileSystemPath = 0x80058000;
    private static readonly Guid FileOpenDialog = new Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7");

    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes(uint count, IntPtr filters);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IntPtr item);
        void SetFolder(IntPtr item);
        void GetFolder(out IntPtr item);
        void GetCurrentSelection(out IntPtr item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void GetResult(out IShellItem item);
    }

    [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid interfaceId, out IntPtr result);
        void GetParent(out IntPtr item);
        void GetDisplayName(uint format, out IntPtr name);
    }

    public static string Select(IntPtr owner, string title) {
        var dialog = (IFileDialog)Activator.CreateInstance(Type.GetTypeFromCLSID(FileOpenDialog, true));
        try {
            uint options;
            dialog.GetOptions(out options);
            dialog.SetOptions(options | PickFolders | ForceFileSystem | PathMustExist | NoChangeDirectory | DoNotAddToRecent);
            dialog.SetTitle(title);
            int result = dialog.Show(owner);
            if (result == Canceled) return null;
            Marshal.ThrowExceptionForHR(result);
            IShellItem item;
            dialog.GetResult(out item);
            try {
                IntPtr name;
                item.GetDisplayName(FileSystemPath, out name);
                try { return Marshal.PtrToStringUni(name); }
                finally { Marshal.FreeCoTaskMem(name); }
            } finally { Marshal.ReleaseComObject(item); }
        } finally { Marshal.ReleaseComObject(dialog); }
    }
}
'@
        $selected = [ExplorerFolderPicker]::Select($owner.Handle, $env:RVZ_PICK_TITLE)
        if ($selected) { $paths = @($selected) }
    } else {
        $dialog = New-Object Windows.Forms.OpenFileDialog
        $dialog.Title = $env:RVZ_PICK_TITLE
        $dialog.Filter = 'MRI volumes (*.nii;*.nii.gz;*.nrrd)|*.nii;*.nii.gz;*.nrrd'
        $dialog.Multiselect = $env:RVZ_PICK_ROLE -eq 'segmentation'
        $dialog.CheckFileExists = $true
        if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) {
            $paths = @($dialog.FileNames)
        }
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
