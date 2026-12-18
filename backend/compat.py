"""Atomic file publication and advisory locks for Linux workers."""

from __future__ import annotations

import errno
import fcntl
import os
import stat
from contextlib import contextmanager
from os import replace as replace_file
from pathlib import Path
from typing import BinaryIO, IO, Iterator

__all__ = ["exclusive_file_lock", "open_lock_file", "replace_file"]


def open_lock_file(path: Path) -> BinaryIO:
    """Open a lock sidecar, leaving its contents untouched."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "Expected a regular lock file", str(path))
        return os.fdopen(descriptor, "r+b", buffering=0)
    except BaseException:
        os.close(descriptor)
        raise


@contextmanager
def exclusive_file_lock(handle: IO, *, blocking: bool = True) -> Iterator[None]:
    fd = handle.fileno()
    fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
