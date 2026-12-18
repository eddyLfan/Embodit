"""Restrict application-owned directories and files to the current user."""

from __future__ import annotations

import stat
from pathlib import Path


def is_private(path: Path) -> bool:
    """Check the user-only access policy on a state directory or file."""
    return stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)


def private_directory(path: Path) -> None:
    """Create a dedicated state directory and restrict access before use."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError(f"私有目录不能是链接：{path}")
    path.chmod(0o700)


def private_file(path: Path) -> None:
    """Restrict an existing regular file without changing a linked target."""
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError(f"私有文件不能是链接：{path}")
    path.chmod(0o600)
