"""Regression checks for the shared OS boundary."""

import os
from pathlib import Path
from unittest.mock import Mock

import pytest

import app
from compat import exclusive_file_lock, open_lock_file, replace_file


def test_nonblocking_lock_and_exception_release(tmp_path: Path):
    path = tmp_path / "共享 #1.lock"
    path.write_bytes(b"unchanged")
    with open_lock_file(path) as first, open_lock_file(path) as second:
        with pytest.raises(RuntimeError):
            with exclusive_file_lock(first):
                with pytest.raises(BlockingIOError), exclusive_file_lock(second, blocking=False):
                    pytest.fail("Concurrent acquisition succeeded")
                raise RuntimeError("abort")
        with exclusive_file_lock(second, blocking=False):
            pass
    assert path.read_bytes() == b"unchanged"


def test_replace_file_propagates_missing_source(tmp_path: Path):
    target = tmp_path / "output"
    target.write_text("preserve", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        replace_file(tmp_path / "missing", target)
    assert target.read_text(encoding="utf-8") == "preserve"


def test_service_cli_keeps_explicit_listener(monkeypatch, tmp_path: Path):
    serve = Mock()
    monkeypatch.setattr(app, "serve", serve)
    monkeypatch.setattr("sys.argv", [
        "app.py", "--host", "localhost", "--port", "8765",
        "--browse-root", str(tmp_path), "--token", "test-only",
    ])
    app.main()
    serve.assert_called_once_with("test-only", tmp_path, "localhost", 8765)


@pytest.mark.parametrize("sandbox", [False, True])
def test_workbench_describes_server_paths_and_hides_drives_in_sandbox(monkeypatch, tmp_path: Path, sandbox):
    monkeypatch.setattr(app.settings, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(app.settings, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(app.settings, "SANDBOX_PATHS", sandbox)
    monkeypatch.setattr(app, "local_drives", lambda: ["D:\\"])
    web = app.build_app("test-only", tmp_path, tmp_path)
    health = next(route.endpoint for route in web.routes if route.path == "/api/health")()
    assert health["pathStyle"] == ("windows" if os.name == "nt" else "posix")
    assert health["drives"] == ([] if sandbox else ["D:\\"])
