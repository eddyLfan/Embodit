"""Shared streaming encoders and browser preview cache."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from typing import Callable, Iterable, Iterator
from weakref import WeakValueDictionary

import numpy as np

from compat import replace_file, subprocess_options


_video_locks: WeakValueDictionary[Path, threading.Lock] = WeakValueDictionary()
_video_locks_guard = threading.Lock()


def cached_video(
    cache_dir: Path,
    source: Path,
    variant: tuple,
    render: Callable[[Path], object],
) -> Path:
    """Publish a complete preview atomically and coalesce concurrent requests."""
    stat = source.stat()
    stamp = (str(source.resolve()), stat.st_ino, stat.st_mtime_ns, stat.st_size, variant)
    digest = hashlib.sha256(json.dumps(stamp).encode()).hexdigest()[:32]
    output = cache_dir / f"{digest}.mp4"
    with _video_locks_guard:
        # Only active renders and their waiters hold a strong reference.
        lock = _video_locks.setdefault(output, threading.Lock())
    with lock:
        if output.is_file() and output.stat().st_size:
            return output
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Stage on the same filesystem. Worker processes have independent locks,
        # so each render needs a private output path, even for the same digest.
        with tempfile.TemporaryDirectory(prefix=".preview-", dir=cache_dir) as tmp:
            staging = Path(tmp) / "preview.mp4"
            render(staging)
            if not staging.is_file() or not staging.stat().st_size:
                raise RuntimeError("视频转码未生成有效文件")
            # A worker in another process may have already published an
            # equivalent clip. Do not replace a file currently being served.
            if not output.is_file() or not output.stat().st_size:
                replace_file(staging, output)
    return output


def _require_imageio_ffmpeg():
    try:
        import imageio_ffmpeg
    except ImportError as error:  # noqa: BLE001
        raise ImportError("视频编解码需要 imageio-ffmpeg：uv/pip install imageio-ffmpeg") from error
    return imageio_ffmpeg


def normalize_frame_uint8(frame: np.ndarray) -> np.ndarray:
    """Coerce a single H,W[,C] frame to uint8 RGB (3 channels)."""
    frame = np.asarray(frame)
    if frame.dtype != np.uint8:
        if np.issubdtype(frame.dtype, np.floating):
            # Heuristic: floats in [0, 1] need upscaling to [0, 255].
            scale = 255.0 if float(np.nanmax(frame)) <= 1.5 else 1.0
            frame = np.clip(frame * scale, 0, 255).astype(np.uint8)
        else:
            frame = np.clip(frame, 0, 255).astype(np.uint8)
    if frame.ndim == 2:
        frame = np.stack([frame] * 3, axis=-1)
    elif frame.ndim == 3 and frame.shape[-1] == 1:
        frame = np.repeat(frame, 3, axis=-1)
    elif frame.ndim == 3 and frame.shape[-1] == 4:
        frame = frame[..., :3]
    if frame.ndim != 3 or frame.shape[-1] != 3:
        raise ValueError(f"不支持的帧形状：{frame.shape}")
    return np.ascontiguousarray(frame)


def stream_to_mp4(
    packets: Iterable[np.ndarray | bytes],
    output: Path,
    input_args: list[str],
    *,
    copy_video: bool = False,
) -> int:
    """Stream raw RGB or compressed packets, checking FFmpeg's exit status."""
    ffmpeg = _require_imageio_ffmpeg().get_ffmpeg_exe()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:v", "copy"] if copy_video else [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"
    ]
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", *input_args, "-i", "pipe:0",
        *codec, "-an", "-movflags", "+faststart", str(output),
    ]
    count = 0
    # A stderr PIPE can fill and deadlock the producer while it feeds stdin.
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors, **subprocess_options()
    ) as process:
        assert process.stdin is not None
        broken = False
        try:
            with process.stdin:
                for packet in packets:
                    process.stdin.write(packet)
                    count += 1
        except BrokenPipeError:
            broken = True
        except BaseException:
            process.kill()
            raise
        if process.wait() or broken or not output.is_file() or not output.stat().st_size:
            errors.seek(max(0, errors.tell() - 1024))
            detail = errors.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"视频转码失败：{detail or 'FFmpeg 未完成编码'}")
    return count


def encode_frames_to_mp4(
    frames: Iterable[np.ndarray],
    output: Path,
    fps: float,
) -> int:
    """Stream RGB frames into an H.264 MP4. Returns the frame count."""
    normalized = map(normalize_frame_uint8, frames)
    first = next(normalized, None)
    if first is None:
        raise ValueError("没有可编码的帧")
    height, width = first.shape[:2]

    def checked_frames():
        for frame in chain((first,), normalized):
            if frame.shape != first.shape:
                raise ValueError(f"视频帧尺寸不一致：{frame.shape}，期望 {first.shape}")
            yield frame

    return stream_to_mp4(
        checked_frames(),
        output,
        ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
         "-r", str(max(float(fps or 30.0), 1e-3))],
    )


@contextmanager
def open_video(path: Path):
    """Keep decoding in process and close even when stream selection or seeking fails."""
    import av

    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError(f"文件中没有视频流：{path}")
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        yield container, stream


def decode_mp4_frames(path: Path) -> Iterator[np.ndarray]:
    """Yield RGB uint8 frames from an MP4 without loading the whole clip."""
    with open_video(path) as (container, stream):
        for frame in container.decode(stream):
            yield frame.to_ndarray(format="rgb24")


def probe_mp4_meta(path: Path) -> dict:
    """Return {'size': (w, h), 'fps': float, 'nframes': int|None} for an MP4."""
    with open_video(path) as (_, stream):
        return {
            "size": (stream.width, stream.height),
            "fps": float(stream.average_rate or 0.0),
            "nframes": stream.frames or None,
        }
