"""Shared fixtures for filesystem integration tests."""

import os
from pathlib import Path

import pytest


@pytest.fixture
def make_symlink():
    """Use real links unless Windows explicitly denies the symlink privilege."""
    def create(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                pytest.skip("Windows account lacks symlink privilege (WinError 1314)")
            raise

    return create
