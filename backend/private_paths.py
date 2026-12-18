"""Restrict application-owned directories and files to the current user."""

from __future__ import annotations

import os
import stat
from pathlib import Path


if os.name == "nt":
    import ctypes as c
    from ctypes import wintypes as w

    _adv = c.WinDLL("advapi32", use_last_error=True)
    _kernel = c.WinDLL("kernel32", use_last_error=True)
    _kernel.LocalFree.argtypes = [w.LPVOID]
    _kernel.LocalFree.restype = w.LPVOID
    _FILE_OBJECT = 1
    _DACL = 0x04
    _PROTECTED = 0x80000000
    _ACL_REVISION = 2
    _FILE_ALL_ACCESS = 0x1F01FF
    _INHERIT_FILES_AND_DIRECTORIES = 0x03

    def _check(success: int) -> None:
        if not success:
            raise c.WinError(c.get_last_error())

    def _user_acl(directory: bool):
        # GetCurrentProcessToken() is the pseudo-handle -4. TOKEN_USER starts
        # with a pointer to the account SID, independent of environment names.
        user = c.create_string_buffer(256)
        size = w.DWORD()
        _check(_adv.GetTokenInformation(w.HANDLE(-4), 1, user, len(user), c.byref(size)))
        sid = w.LPVOID.from_buffer(user)
        acl = c.create_string_buffer(256)
        _check(_adv.InitializeAcl(acl, len(acl), _ACL_REVISION))
        flags = _INHERIT_FILES_AND_DIRECTORIES if directory else 0
        _check(_adv.AddAccessAllowedAceEx(acl, _ACL_REVISION, flags, _FILE_ALL_ACCESS, sid))
        return acl

    def _matches_acl(path: Path, acl) -> bool:
        actual, descriptor = w.LPVOID(), w.LPVOID()
        error = _adv.GetNamedSecurityInfoW(
            str(path), _FILE_OBJECT, _DACL, None, None, c.byref(actual), None, c.byref(descriptor),
        )
        if error:
            raise c.WinError(error)
        try:
            control, revision = w.WORD(), w.DWORD()
            _check(_adv.GetSecurityDescriptorControl(descriptor, c.byref(control), c.byref(revision)))
            if not actual.value or not control.value & 0x1000:  # SE_DACL_PROTECTED
                return False
            # An ACL has an eight-byte header, followed by variable-length
            # ACEs. Require one matching ACE while ignoring allocation slack.
            ace_size = w.WORD.from_buffer(acl, 10).value
            return (
                w.WORD.from_address(actual.value + 4).value == 1
                and w.WORD.from_address(actual.value + 2).value >= 8 + ace_size
                and c.string_at(actual.value + 8, ace_size) == acl[8:8 + ace_size]
            )
        finally:
            _kernel.LocalFree(descriptor)

    def _restrict(path: Path, *, directory: bool) -> None:
        acl = _user_acl(directory)
        if _matches_acl(path, acl):
            return
        error = _adv.SetNamedSecurityInfoW(
            str(path), _FILE_OBJECT, w.DWORD(_DACL | _PROTECTED), None, None, acl, None,
        )
        if error:
            raise c.WinError(error)
        # Some filesystems accept security calls without persisting ACLs.
        if not _matches_acl(path, acl):
            raise PermissionError(f"文件系统无法保证当前用户独占权限：{path}")
else:
    def _restrict(path: Path, *, directory: bool) -> None:
        path.chmod(0o700 if directory else 0o600)


def is_private(path: Path) -> bool:
    """Check the user-only access policy on a state directory or file."""
    if os.name == "nt":
        return _matches_acl(path, _user_acl(path.is_dir()))
    return stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)


def private_directory(path: Path) -> None:
    """Create a dedicated state directory and restrict access before use."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError(f"私有目录不能是链接：{path}")
    _restrict(path, directory=True)


def private_file(path: Path) -> None:
    """Restrict an existing regular file without changing a linked target."""
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise PermissionError(f"私有文件不能是链接：{path}")
    _restrict(path, directory=False)
