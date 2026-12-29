"""Temporary copies of files that a user drops on the page.

A browser gives a page what is in a dropped file, and not where the file is. So the viewer keeps a copy in a folder of
its own for as long as the workspace needs it. This is the only place where the viewer writes to disk.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import tempfile
import threading
import weakref
from pathlib import Path

from .published import _reserved

PREFIX = "radiomicviz-dropped-"
LOCK_NAME = "viewer.lock"
CHUNK_BYTES = 1 << 20
SPARE_BYTES = 256 << 20  # What stays free on the disk.
SUFFIXES = (".nii.gz", ".nii", ".nrrd")
# Windows ends a program right after these: its window was closed, or the user logs off or shuts down.
_CLOSING_EVENTS = {2, 5, 6}
_close_handlers = []  # Windows calls these until the program ends, so they stay.


class DropError(Exception):
    """A dropped file cannot be copied; the message holds no names."""


def _file_name(name):
    """The file's own name, without anything that would lead elsewhere or that a system does not allow."""
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', "_", re.split(r"[/\\]", name)[-1]).strip()
    suffix = next((suffix for suffix in SUFFIXES if name.casefold().endswith(suffix)), None)
    if suffix is None:
        raise DropError("Drop .nii, .nii.gz or .nrrd files.")
    stem, suffix = name[:-len(suffix)], name[-len(suffix):]
    stem = stem.encode("utf-8", "replace")[:150].decode("utf-8", "ignore") or "image"
    return ("_" if _reserved(stem) else "") + stem + suffix


def _lock(stream):
    """Hold this file until the program ends, however it ends. False if another viewer holds it."""
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _delete_folder(root, stream):
    """Delete the copies first. As long as one is left, the lock file stays, and the next viewer tries again."""
    for entry in root.glob("*/"):
        shutil.rmtree(entry, ignore_errors=True)
    stream.close()
    if not any(root.glob("*/")):
        shutil.rmtree(root, ignore_errors=True)


def delete_abandoned():
    """Delete the copies of viewers that ended without a chance to do so, as when the computer lost power."""
    for root in Path(tempfile.gettempdir()).glob(PREFIX + "*"):
        try:
            if root.is_symlink() or (hasattr(os, "getuid") and root.stat().st_uid != os.getuid()):
                continue
            stream = (root / LOCK_NAME).open("r+b")
        except OSError:
            continue
        if _lock(stream):
            _delete_folder(root, stream)
        else:
            stream.close()


def _delete_on_console_close(delete):
    if os.name != "nt":
        return
    from ctypes import WINFUNCTYPE, WinDLL, wintypes

    @WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def closing(event):
        if event in _CLOSING_EVENTS:
            delete()
        return False

    _close_handlers.append(closing)
    WinDLL("kernel32").SetConsoleCtrlHandler(closing, True)


class DroppedFiles:
    def __init__(self):
        self._lock = threading.Lock()
        self._root = None
        self._waiting = {}  # The copies that are not open yet, by the word that the page has for them.
        self._open = set()
        self._digests = {}
        self._arriving = set()
        self._close = None

    def _folder(self):
        while self._root is None:
            root = Path(tempfile.mkdtemp(prefix=PREFIX)).resolve()
            stream = (root / LOCK_NAME).open("xb")
            # A viewer that starts at this moment may take the folder for an abandoned one.
            if not _lock(stream) or not (root / LOCK_NAME).exists():
                stream.close()
                continue
            self._root = root
            # Also when the program ends.
            self._close = weakref.finalize(self, _delete_folder, root, stream)
            _delete_on_console_close(self._close)
        return self._root

    def _tidy(self, retries=0):
        """Delete every copy that nothing needs. Windows does not delete a file that is being read at the moment."""
        if self._root is None:
            return
        needed = {path.parent for path in (*self._waiting.values(), *self._open)} | self._arriving
        unneeded = [entry for entry in self._root.glob("*/") if entry not in needed]
        for entry in unneeded:
            shutil.rmtree(entry, ignore_errors=True)
        self._digests = {path: digest for path, digest in self._digests.items() if path.parent in needed}
        if retries and any(entry.exists() for entry in unneeded):
            timer = threading.Timer(1, self._tidy_later, [retries - 1])
            timer.daemon = True
            timer.start()

    def _tidy_later(self, retries):
        with self._lock:
            self._tidy(retries)

    def receive(self, stream, size, name):
        """Copy one file of ``size`` bytes. Returns a word for the copy, which waits until it is opened or forgotten."""
        name = _file_name(name)
        with self._lock:
            folder = self._folder() / secrets.token_hex(8)
            self._tidy()
            if size + SPARE_BYTES > shutil.disk_usage(self._root).free:
                raise DropError("The disk has no room for a temporary copy. Open the file from the File menu instead.")
            folder.mkdir()
            self._arriving.add(folder)
        path = folder / name
        try:
            digest = hashlib.sha256()
            with path.open("xb") as copy:
                while size:
                    part = stream.read(min(size, CHUNK_BYTES))
                    if not part:
                        raise DropError("The file did not arrive in full. Drop it again.")
                    copy.write(part)
                    digest.update(part)
                    size -= len(part)
            word = secrets.token_hex(16)
            with self._lock:
                # The same file again is the copy that is here already, as picking a file twice gives one layer.
                same = (name, digest.digest())
                path = next((path for path, known in self._digests.items() if known == same), path)
                self._digests[path] = same
                self._waiting[word] = path
            return word
        finally:
            with self._lock:
                self._arriving.discard(folder)
                self._tidy()

    def paths(self, words):
        """The copies with these words, or None if one of them is gone."""
        with self._lock:
            found = [self._waiting.get(word) for word in words]
        return None if None in found else found

    def keep(self, words):
        """The workspace shows these. They stay until clear()."""
        with self._lock:
            self._open.update(self._waiting[word] for word in words if word in self._waiting)

    def forget(self, words):
        """The page is done with these words. Copies that were not kept are deleted."""
        with self._lock:
            for word in words:
                self._waiting.pop(word, None)
            self._tidy(retries=5)

    def clear(self):
        with self._lock:
            self._waiting.clear()
            self._open.clear()
            self._tidy(retries=5)
