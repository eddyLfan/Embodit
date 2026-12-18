"""Bootstrap an isolated local Windows workbench and run it in the foreground."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv-windows"
PYTHON = VENV / "Scripts" / "python.exe"


def sync_environment() -> None:
    tools = ROOT / ".embodit" / "windows-tools"
    uv = tools / "bin" / "uv.exe"
    if not uv.is_file():
        installed = shutil.which("uv.exe")
        if installed:
            uv = Path(installed)
        else:
            print("Installing uv for this checkout...", flush=True)
            subprocess.run([
                sys._base_executable, "-m", "pip", "install", "--disable-pip-version-check",
                "--only-binary=:all:", "--no-deps", "--target", str(tools), "uv",
            ], cwd=ROOT, check=True)
    env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(VENV), UV_LINK_MODE="copy")
    subprocess.run([
        str(uv), "sync", "--frozen", "--inexact", "--no-dev",
        "--python", sys._base_executable,
    ], cwd=ROOT, env=env, check=True)


def main() -> int:
    if os.name != "nt" or sys.version_info < (3, 10):
        raise SystemExit("Use 64-bit Python 3.10+ on Windows, or run bash embodit.sh on Linux.")
    parser = argparse.ArgumentParser(prog="embodit.cmd", description="Run Embodit on Windows.")
    parser.add_argument("directory", nargs="?", type=Path, default=Path.cwd(), help="Initial dataset directory")
    parser.add_argument("--port", type=int, default=os.getenv("EMBODY_PORT") or 0, help="Local port (default: automatic)")
    parser.add_argument("--no-browser", action="store_true", help="Print the login URL without opening a browser")
    parser.add_argument("--check", action="store_true", help="Check dependencies and exit")
    args = parser.parse_args()
    directory = args.directory.expanduser().resolve()
    if not directory.is_dir():
        parser.error(f"Not a directory: {directory}")
    if not 0 <= args.port <= 65535:
        parser.error("Invalid port")
    if Path(sys.prefix).resolve() != VENV:
        sync_environment()
        # Run the workspace interpreter once after the initial bootstrap.
        return subprocess.call([str(PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]],
                               env=dict(os.environ, EMBODIT_JUST_SYNCED="1"))
    if not os.environ.pop("EMBODIT_JUST_SYNCED", ""):
        sync_environment()

    cache = None
    if not os.environ.get("EMBODIT_CACHE_DIR", "").strip():
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        project = hashlib.sha256(str(ROOT).casefold().encode()).hexdigest()[:12]
        cache = local / "Embodit" / project
        os.environ["EMBODIT_CACHE_DIR"] = str(cache)

    from app import serve
    from private_paths import private_directory

    if args.check:
        import av, cv2, h5py, imageio_ffmpeg, mcap, numpy, pyarrow  # noqa: F401
        imageio_ffmpeg.get_ffmpeg_exe()
        print(f"Embodit Windows OK · Python {sys.version.split()[0]} · {sys.executable}")
        return 0
    if cache is not None:
        private_directory(cache)
    serve(secrets.token_urlsafe(32), directory, "127.0.0.1", args.port,
          announce=True, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Embodit: {error}") from error
