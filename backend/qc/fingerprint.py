"""Cheap source fingerprints used for report staleness and cache reuse."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def dataset_id(path: Path) -> str:
    resolved = str(path.expanduser().resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]


def _stat_payload(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
        # Copies may preserve size and mtime. Also catch replacement at the
        # same path and in-place edits with a restored timestamp on Linux.
        return {
            "path": str(path),
            "size": stat.st_size,
            "mtimeNs": stat.st_mtime_ns,
            "ctimeNs": stat.st_ctime_ns,
            "device": stat.st_dev,
            "inode": stat.st_ino,
        }
    except OSError:
        return {"path": str(path), "missing": True}


def _record_file(files: dict[str, dict[str, Any]], path: Path) -> None:
    """Add one file stat without re-statting shared episode resources."""

    key = str(path)
    if key not in files:
        files[key] = _stat_payload(path)


def dataset_fingerprint(dataset: Path, view: Any) -> str:
    dataset = dataset.expanduser().resolve()
    files: dict[str, dict[str, Any]] = {}
    if dataset.is_file():
        _record_file(files, dataset)
        root = dataset.parent
    else:
        root = dataset
        for relative in ("meta/info.json", "meta/episodes.jsonl", "meta/tasks.jsonl", "meta/tasks.parquet"):
            candidate = root / relative
            if candidate.exists():
                _record_file(files, candidate)
        parquet_patterns = {
            "lerobot_v21": ("data/chunk-*/*.parquet",),
            "lerobot_v3": (
                "meta/episodes/chunk-*/*.parquet",
                "data/chunk-*/*.parquet",
            ),
        }
        for pattern in parquet_patterns.get(view.format_id, ()):
            for candidate in root.glob(pattern):
                _record_file(files, candidate)
    episodes = []
    for ep in view.episodes:
        cameras = {}
        for key, cam in ep.cameras.items():
            item: dict[str, Any] = {
                "kind": cam.kind,
                "path": cam.path,
                "topic": cam.topic,
                "from": cam.from_timestamp,
                "to": cam.to_timestamp,
            }
            if cam.path:
                target = root / cam.path
                _record_file(files, target)
            cameras[key] = item
        extras = {}
        for key in ("hdf5File", "mcapFile", "demoKey"):
            value = ep.extras.get(key)
            if value is not None:
                extras[key] = str(value)
                if key.endswith("File"):
                    target = Path(value)
                    _record_file(files, target)
        episodes.append(
            {
                "index": ep.episode_index,
                "length": ep.length,
                "duration": ep.duration,
                "tasks": getattr(ep, "tasks", []),
                "cameras": cameras,
                "extras": extras,
            }
        )
    payload = {
        "dataset": str(dataset),
        "format": view.format_id,
        "fps": view.fps,
        "features": view.features,
        "episodes": episodes,
        "files": sorted(files.values(), key=lambda row: row["path"]),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
