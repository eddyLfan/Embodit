"""Shared fixtures for filesystem integration tests."""

from pathlib import Path

import pytest


@pytest.fixture
def make_symlink():
    return Path.symlink_to
