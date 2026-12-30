"""Temporary copies of files that a user drops on the page.

A browser gives a page what is in a dropped file, and not where the file is. So the viewer keeps a copy in a folder of
its own for as long as the workspace needs it. This is the only place where the viewer writes to disk.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import weakref
from pathlib import Path

from .published import _reserved

PREFIX = "radiomicviz-dropped-"
LOCK_NAME = "viewer.lock"
CHUNK_BYTES = 1 << 20
SPARE_BYTES = 256 << 20  # What stays free on the disk.
SUFFIXES = (".nii.gz", ".nii", ".nrrd")
# How long the end of the program waits for a file that is in use. Windows gives a closed window five seconds.
LAST_SECONDS = 3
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


def _temporary_folder():
    """The system's folder for temporary files.

    Python takes the current folder if it finds no other. That may be a study, in which the viewer never writes.
    """
    folder = Path(tempfile.gettempdir())
    named = [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
    usual = {Path(name).resolve() for name in (*named, "/tmp", "/var/tmp", "/usr/tmp") if name}
    if folder.resolve() == Path.cwd() and folder.resolve() not in usual:
        raise FileNotFoundError("no folder for temporary files")
    return folder


def _lock(stream):
    """Hold this file until the program ends, however it ends. False if another viewer holds it.

    Raises OSError where files cannot be locked, as on some network drives.
    """
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            return False
        raise
    return True


def _delete_folder(root, stream, stopping=None, seconds=0):
    """Delete the copies first. As long as one is left, the lock file stays, and the next viewer tries again.

    Windows does not delete a file that is in use, so this tells copies that are under way to stop, and waits a little.
    """
    if stopping:
        stopping.set()
    deadline = time.monotonic() + seconds
    while True:
        for entry in root.glob("*/"):
            shutil.rmtree(entry, ignore_errors=True)
        left = any(root.glob("*/"))
        if not left or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    stream.close()
    if not left:
        shutil.rmtree(root, ignore_errors=True)


def delete_abandoned():
    """Delete the copies of viewers that ended without a chance to do so, as when the computer lost power."""
    try:
        roots = list(_temporary_folder().glob(PREFIX + "*"))
    except OSError:
        return
    for root in roots:
        try:
            if root.is_symlink() or (hasattr(os, "getuid") and root.stat().st_uid != os.getuid()):
                continue
            stream = (root / LOCK_NAME).open("r+b")
        except OSError:
            continue
        try:
            abandoned = _lock(stream)
        except OSError:
            abandoned = False
        if abandoned:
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
    """The page gives each copy a word of its own choice, so that it can also take back one that is still arriving."""

    def __init__(self):
        self._lock = threading.Lock()
        self._root = None
        self._waiting = {}  # The copies that are not open yet, by their words.
        self._open = set()
        self._digests = {}
        self._arriving = {}
        self._stopping = threading.Event()
        self._close = None
        self._timer = None

    def _folder(self):
        # Something else may clean up among the temporary files of a viewer that runs for days.
        if self._root is not None and self._root.is_dir():
            return self._root
        for _ in range(5):
            root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=_temporary_folder())).resolve()
            stream = (root / LOCK_NAME).open("xb")
            try:
                # A viewer that starts at this moment may take the folder for an abandoned one.
                locked = _lock(stream) and (root / LOCK_NAME).exists()
            except OSError:
                _delete_folder(root, stream)
                raise
            if locked:
                break
            _delete_folder(root, stream)
        else:
            raise OSError("no folder of its own")
        self._root = root
        # Also when the program ends.
        self._close = weakref.finalize(self, _delete_folder, root, stream, self._stopping, LAST_SECONDS)
        _delete_on_console_close(self._close)
        return root

    def _tidy(self, delay=1):
        """Delete every copy that nothing needs, and try again later if one is in use at the moment."""
        if self._root is None:
            return
        needed = {path.parent for path in (*self._waiting.values(), *self._open)} | set(self._arriving.values())
        self._digests = {path: digest for path, digest in self._digests.items() if path.parent in needed}
        unneeded = [entry for entry in self._root.glob("*/") if entry not in needed]
        for entry in unneeded:
            shutil.rmtree(entry, ignore_errors=True)
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if any(entry.exists() for entry in unneeded) and not self._stopping.is_set():
            self._timer = threading.Timer(delay, self._tidy_later, [min(2 * delay, 60)])
            self._timer.daemon = True
            self._timer.start()

    def _tidy_later(self, delay):
        with self._lock:
            self._tidy(delay)

    def receive(self, stream, size, name, word):
        """Copy one file of ``size`` bytes, which then waits under this word until it is opened or forgotten."""
        name = _file_name(name)
        with self._lock:
            if self._stopping.is_set() or not word or word in self._waiting or word in self._arriving:
                raise DropError("The file could not be copied. Drop it again.")
            folder = self._folder() / secrets.token_hex(8)
            self._tidy()
            if size + SPARE_BYTES > shutil.disk_usage(self._root).free:
                raise DropError("The disk has no room for a temporary copy. Open the file from the File menu instead.")
            folder.mkdir()
            self._arriving[word] = folder
        path = folder / name
        try:
            digest = hashlib.sha256()
            with path.open("xb") as copy:
                while size:
                    wanted = word in self._arriving and not self._stopping.is_set()
                    part = stream.read(min(size, CHUNK_BYTES)) if wanted else b""
                    if not part:
                        raise DropError("The file did not arrive in full. Drop it again.")
                    copy.write(part)
                    digest.update(part)
                    size -= len(part)
            with self._lock:
                # The page may have changed its mind in the meantime.
                if word in self._arriving:
                    # The same file again is the copy that is here already, as picking a file twice gives one layer.
                    same = (name, digest.digest())
                    path = next((path for path, known in self._digests.items() if known == same and path.is_file()),
                                path)
                    self._digests[path] = same
                    self._waiting[word] = path
        finally:
            with self._lock:
                self._arriving.pop(word, None)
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
                self._arriving.pop(word, None)
            self._tidy()

    def clear(self):
        with self._lock:
            self._waiting.clear()
            self._open.clear()
            self._tidy()

    def close(self):
        """Delete everything. No more files arrive after this."""
        self._stopping.set()
        with self._lock:
            close = self._close
        if close:
            close()
