"""Small OS boundary for file publication, advisory locks and child consoles."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import stat
import subprocess
import time
from contextlib import contextmanager
from typing import BinaryIO, IO, Iterator

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateFileW
    _create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _create.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL

    def _open_lock_descriptor(path: Path) -> int:
        # OPEN_ALWAYS without truncation. Open the reparse point itself so a
        # link cannot redirect an advisory lock to a different file.
        handle = _create(str(path), 0xC0000000, 3, None, 4, 0x00200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            _kernel.CloseHandle(handle)
            raise
else:
    import fcntl

    def _open_lock_descriptor(path: Path) -> int:
        return os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)


def open_lock_file(path: Path) -> BinaryIO:
    """Open a lock sidecar, leaving its contents untouched on both platforms."""
    descriptor = _open_lock_descriptor(path)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError(errno.EINVAL, "Expected a regular lock file", str(path))
        return os.fdopen(descriptor, "r+b", buffering=0)
    except BaseException:
        os.close(descriptor)
        raise


@contextmanager
def exclusive_file_lock(handle: IO, *, blocking: bool = True) -> Iterator[None]:
    """Serialize processes using the first byte of a dedicated lock sidecar."""
    fd = handle.fileno()
    if os.name != "nt":
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
        return
    # LK_LOCK gives up after ten attempts. Use non-blocking acquisition with
    # explicit retries to preserve flock's blocking behavior for long jobs.
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            break
        except OSError as error:
            if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            if not blocking:
                raise BlockingIOError(errno.EAGAIN, "Lock held") from error
            time.sleep(0.025)
    try:
        yield
    finally:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def replace_file(src: Path, dst: Path) -> None:
    """Atomically publish a closed file, tolerating brief Windows read handles."""
    for delay in (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, None):
        try:
            os.replace(src, dst)
            return
        except PermissionError as error:
            if delay is None or getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)


def subprocess_options() -> dict[str, int]:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
