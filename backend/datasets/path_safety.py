"""Path validation shared by dataset adapters and writers."""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def staging_directory(output: Path) -> Path:
    """Stage beside the output using a short prefix on Windows (MAX_PATH)."""
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = ".build-" if os.name == "nt" else f".{output.name}.building-"
    return Path(tempfile.mkdtemp(prefix=prefix, dir=output.parent))


@contextmanager
def staged_dataset_file(output: Path) -> Iterator[Path]:
    """Publish a completed dataset file without replacing concurrent output."""
    if output.exists():
        raise FileExistsError(f"目标已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{output.name}.building-", suffix=output.suffix, dir=output.parent
    )
    staging = Path(name)
    try:
        os.close(descriptor)
        yield staging
        try:
            if os.name == "nt":
                # Windows rename refuses an existing target, including on
                # FAT/exFAT volumes that have no hard-link support.
                os.rename(staging, output)
            else:
                os.link(staging, output)
        except FileExistsError as error:
            raise FileExistsError(f"目标已存在：{output}") from error
    finally:
        staging.unlink(missing_ok=True)


def invalid_windows_component(name: str) -> bool:
    """Reject device names, alternate data streams and Win32 path aliases."""
    if os.name != "nt":
        return False
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(name)
    return name.endswith((" ", ".")) or any(c in name for c in '<>:"|?*') or Path(name).is_reserved()


def validate_camera_key(value: Any) -> str:
    """Return a camera key that is safe to use as one filesystem component."""
    if not isinstance(value, str) or not value or value in {".", ".."}:
        raise ValueError(f"非法相机键：{value!r}")
    if "/" in value or "\\" in value or any(ord(char) < 32 for char in value):
        raise ValueError(f"相机键不能包含路径分隔符或控制字符：{value!r}")
    if invalid_windows_component(value):
        raise ValueError(f"相机键不能用作 Windows 文件名：{value!r}")
    return value


def resolve_inside(root: Path, candidate: Path, *, what: str) -> Path:
    """Resolve symlinks and require ``candidate`` to remain inside ``root``."""
    resolved_root = root.expanduser().resolve()
    resolved_candidate = candidate.expanduser().resolve()
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError as error:
        raise ValueError(f"{what} 超出数据集目录：{candidate}") from error
    return resolved_candidate
