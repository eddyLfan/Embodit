"""LeRobot v3 dataset adapter."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from compat import replace_file

from . import lerobot_v3_lib as lib
from . import media
from .base import DatasetAdapter, DatasetWriter
from .path_safety import resolve_inside, staging_directory, validate_camera_key
from .view import FORMAT_LEROBOT_V3, CameraRef, DatasetView, EpisodeView


@lru_cache(maxsize=4)
def _parquet_shard(path: Path, _version: tuple[int, int, int]):
    """Reuse Arrow's footer metadata, never signal arrays, across adjacent episodes."""
    import pyarrow.dataset as ds

    return ds.dataset(path, format="parquet")


def _shard_index(table: pa.Table) -> dict[int, tuple[int, int]]:
    if not set(lib.SHARD_COLUMNS).issubset(table.column_names):
        return {}
    indices, chunks, files = (table[name].to_pylist() for name in lib.SHARD_COLUMNS)
    return {
        int(index): (int(chunk), int(file))
        for index, chunk, file in zip(indices, chunks, files)
        if chunk is not None and file is not None
    }


class LeRobotV3Adapter(DatasetAdapter):
    format_id = FORMAT_LEROBOT_V3

    def __init__(self, path: Path):
        super().__init__(path)
        self._info_cache: dict[str, Any] | None = None
        self._shard_index: dict[int, tuple[int, int]] | None = None

    @classmethod
    def detect(cls, path: Path) -> bool:
        info_path = path / "meta" / "info.json"
        if not info_path.is_file():
            return False
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return str(info.get("codebase_version", "")) in {"v3.0", "v3"}

    def inspect(self) -> DatasetView:
        # Re-check the layout and symlink boundaries on an explicit reinspection.
        info = lib.validate_dataset(self.path)
        table = lib.read_episode_summary(info)
        raw = lib.inspect_episodes(info, table)
        self._info_cache = info
        self._shard_index = _shard_index(table)
        episodes: list[EpisodeView] = []
        for item in raw["episodes"]:
            cameras = {
                key: CameraRef(
                    key=key,
                    kind="video",
                    path=video.get("path"),
                    from_timestamp=video.get("fromTimestamp"),
                    to_timestamp=video.get("toTimestamp"),
                )
                for key, video in (item.get("videos") or {}).items()
            }
            episodes.append(
                EpisodeView(
                    episode_index=int(item["episodeIndex"]),
                    length=int(item["length"]),
                    duration=float(item["duration"]),
                    tasks=list(item.get("tasks") or []),
                    has_intervention=bool(item.get("hasIntervention")),
                    cameras=cameras,
                    extras={"platformEpisodeId": item.get("platformEpisodeId") or ""},
                )
            )
        return DatasetView(
            format_id=FORMAT_LEROBOT_V3,
            path=raw["path"],
            name=raw["name"],
            fps=float(raw.get("fps") or 0),
            robot_type=raw.get("robotType"),
            features=raw.get("features") or {},
            episodes=episodes,
            total_frames=int(raw.get("totalFrames") or 0),
            total_tasks=int(raw.get("totalTasks") or 0),
            extras={"codebase_version": raw.get("codebaseVersion")},
        )

    def _validated_info(self) -> dict[str, Any]:
        if self._info_cache is None:
            self._info_cache = lib.validate_dataset(self.path)
        return self._info_cache

    def _data_files_for_episode(self, episode_index: int) -> list[Path]:
        """Locate the parquet shard(s) holding one episode via meta indices."""
        info = self._validated_info()
        data_path_tpl = str(info.get("data_path") or "")
        if not data_path_tpl:
            return info["_data_files"]
        if self._shard_index is None:
            self._shard_index = _shard_index(lib.read_episode_summary(info, index_only=True))
        shard = self._shard_index.get(episode_index)
        if shard is not None:
            root = Path(info["_root"])
            candidate = resolve_inside(
                root,
                root / lib.format_data_path(data_path_tpl, *shard),
                what="data shard",
            )
            if candidate.is_file():
                return [candidate]
        return info["_data_files"]

    @staticmethod
    def _wanted_column(column: str, keys: list[str] | None) -> bool:
        if column in {"episode_index", "index", "frame_index", "timestamp", "task_index"}:
            return False
        if keys is None:
            return column in {"action", "observation.state"} or column.startswith(
                ("action", "observation.state")
            )
        return column in keys or any(column.startswith(k) for k in keys)

    def get_timeseries(self, episode_index: int, keys: list[str] | None = None) -> dict[str, np.ndarray]:
        import pyarrow.dataset as ds

        from . import tabular

        parts: dict[str, list[np.ndarray]] = {}
        for data_file in self._data_files_for_episode(episode_index):
            stat = data_file.stat()
            parquet = _parquet_shard(data_file, (stat.st_ino, stat.st_size, stat.st_mtime_ns))
            schema_names = parquet.schema.names
            if "episode_index" not in schema_names:
                continue
            columns = [name for name in schema_names if self._wanted_column(name, keys)]
            if not columns:
                continue
            # Let Parquet skip unrelated row groups before decoding signal columns.
            table = parquet.to_table(columns=columns, filter=ds.field("episode_index") == episode_index)
            if not table.num_rows:
                continue
            for column in columns:
                try:
                    values = tabular.column_to_ndarray(table[column])
                except (TypeError, ValueError, pa.ArrowInvalid):
                    continue
                parts.setdefault(column, []).append(values)
        return {
            key: arrays[0] if len(arrays) == 1 else np.concatenate(arrays, axis=0)
            for key, arrays in parts.items()
        }

    def export_subset(
        self,
        output: Path,
        episode_indices: list[int],
        media_mode: str = "hardlink",
        mapping: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return lib.create_subset(self.path, output, episode_indices, media_mode)


class LeRobotV3Writer(DatasetWriter):
    format_id = FORMAT_LEROBOT_V3

    def write_from_episodes(
        self,
        output: Path,
        episodes: Any,
        meta: dict[str, Any],
        mapping: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write a minimal LeRobot v3 dataset from normalized episode payloads.

        ``episodes`` may be any iterable (including a generator); data is
        written incrementally so peak memory stays at one episode.
        """
        import shutil
        from datetime import datetime, timezone

        from . import stats as stats_mod
        from . import tabular

        output = output.expanduser().resolve()
        if output.exists():
            raise FileExistsError(f"目标目录已经存在：{output}")
        mapping = mapping or {}
        fps = float(meta.get("fps") or mapping.get("fps") or 30.0)
        media_mode = str(mapping.get("media_mode") or "hardlink")
        temporary = staging_directory(output)
        data_writer: pq.ParquetWriter | None = None
        try:
            episode_meta_rows: list[dict[str, Any]] = []
            global_index = 0
            video_keys: set[str] = set()
            video_shapes: dict[str, list[int]] = {}
            state_dim: int | None = None
            action_dim: int | None = None
            all_tasks: set[str] = set()
            collector = stats_mod.StatsCollector()
            data_path = temporary / "data" / "chunk-000" / "file-000.parquet"
            data_path.parent.mkdir(parents=True, exist_ok=True)
            data_schema = None
            for new_index, ep in enumerate(episodes):
                length = int(ep.get("length") or 0)
                state = ep.get("state")
                action = ep.get("action")
                if state is not None:
                    state = np.asarray(state)
                    length = length or int(state.shape[0])
                if action is not None:
                    action = np.asarray(action)
                    length = length or int(action.shape[0])
                if length <= 0:
                    continue
                current_state_dim = (
                    int(state.reshape(length, -1).shape[-1]) if state is not None else None
                )
                current_action_dim = (
                    int(action.reshape(length, -1).shape[-1]) if action is not None else None
                )
                if state_dim is not None and current_state_dim not in {None, state_dim}:
                    raise ValueError(
                        f"episode {ep.get('episode_index')}: observation.state 维度 "
                        f"{current_state_dim} 与先前维度 {state_dim} 不一致"
                    )
                if action_dim is not None and current_action_dim not in {None, action_dim}:
                    raise ValueError(
                        f"episode {ep.get('episode_index')}: action 维度 "
                        f"{current_action_dim} 与先前维度 {action_dim} 不一致"
                    )
                table = tabular.episode_frame_table(
                    episode_index=new_index,
                    length=length,
                    fps=fps,
                    base_index=global_index,
                    state=state,
                    action=action,
                )
                # A streaming writer cannot discover future optional columns
                # before it opens the ParquetWriter. Keep both canonical
                # fields in the schema from episode one and use typed nulls
                # until values appear; otherwise a later action/state column
                # is silently discarded by align_to_schema().
                optional_type = pa.list_(pa.float64())
                for column in ("observation.state", "action"):
                    if column not in table.column_names:
                        table = table.append_column(column, pa.nulls(length, optional_type))
                if data_writer is None:
                    data_schema = table.schema
                    data_writer = pq.ParquetWriter(data_path, data_schema, compression="zstd")
                else:
                    table = tabular.align_to_schema(table, data_schema)
                data_writer.write_table(table)
                if state is not None:
                    state_dim = state_dim or current_state_dim
                    collector.update("observation.state", np.asarray(state)[:length])
                if action is not None:
                    action_dim = action_dim or current_action_dim
                    collector.update("action", np.asarray(action)[:length])
                all_tasks.update(ep.get("tasks") or [])
                global_index += length
                episode_meta_rows.append(
                    {
                        "episode_index": new_index,
                        "length": length,
                        "dataset_from_index": global_index - length,
                        "dataset_to_index": global_index,
                        "tasks": list(ep.get("tasks") or []),
                        "data/chunk_index": 0,
                        "data/file_index": 0,
                    }
                )
                # Preserve camera streams: external MP4s are linked/copied per
                # episode (one shard per episode so files never collide) and
                # in-memory frames are encoded to MP4.
                ep_chunk = new_index // 1000
                ep_file = new_index % 1000
                images = ep.get("images") or {}
                for cam in sorted(set(ep.get("video_paths") or {}) | set(images)):
                    validate_camera_key(cam)
                    video_keys.add(cam)
                    rel = f"videos/{cam}/chunk-{ep_chunk:03d}/file-{ep_file:03d}.mp4"
                    dest = temporary / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = (ep.get("video_paths") or {}).get(cam)
                    if src is not None:
                        src_path = Path(src)
                        if not src_path.is_file():
                            continue
                        if media_mode == "copy":
                            shutil.copy2(src_path, dest)
                        else:
                            try:
                                os.link(src_path, dest)
                            except OSError:
                                shutil.copy2(src_path, dest)
                    else:
                        media.encode_frames_to_mp4(images[cam], dest, fps=fps)
                    if cam not in video_shapes:
                        try:
                            width, height = media.probe_mp4_meta(dest)["size"]
                            video_shapes[cam] = [int(height), int(width), 3]
                        except Exception:  # noqa: BLE001
                            pass
                    episode_meta_rows[-1][f"videos/{cam}/chunk_index"] = ep_chunk
                    episode_meta_rows[-1][f"videos/{cam}/file_index"] = ep_file
                    episode_meta_rows[-1][f"videos/{cam}/from_timestamp"] = 0.0
                    episode_meta_rows[-1][f"videos/{cam}/to_timestamp"] = length / fps

            if data_writer is None:
                raise ValueError("没有可写入的帧")
            data_writer.close()
            data_writer = None

            ep_dir = temporary / "meta" / "episodes" / "chunk-000"
            ep_dir.mkdir(parents=True, exist_ok=True)
            pq.write_table(pa.Table.from_pylist(episode_meta_rows), ep_dir / "file-000.parquet", compression="zstd")

            features: dict[str, Any] = {}
            if state_dim is not None:
                features["observation.state"] = {"dtype": "float32", "shape": [state_dim], "names": None}
            if action_dim is not None:
                features["action"] = {"dtype": "float32", "shape": [action_dim], "names": None}
            for cam in sorted(video_keys):
                features[cam] = {
                    "dtype": "video",
                    "shape": video_shapes.get(cam) or [240, 320, 3],
                    "names": ["height", "width", "channels"],
                }

            info = {
                "codebase_version": "v3.0",
                "robot_type": meta.get("robot_type") or mapping.get("robot_type"),
                "fps": fps,
                "total_episodes": len(episode_meta_rows),
                "total_frames": global_index,
                "total_tasks": len(all_tasks),
                "splits": {"train": f"0:{len(episode_meta_rows)}"},
                "data_path": "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet",
                "video_path": "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4",
                "features": features,
                "chunks_size": 1000,
            }
            meta_dir = temporary / "meta"
            meta_dir.mkdir(parents=True, exist_ok=True)
            (meta_dir / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (meta_dir / "stats.json").write_text(
                json.dumps(collector.to_stats_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            tasks = sorted(all_tasks)
            with (meta_dir / "tasks.jsonl").open("w", encoding="utf-8") as handle:
                for idx, task in enumerate(tasks):
                    handle.write(json.dumps({"task_index": idx, "task": task}, ensure_ascii=False) + "\n")

            replace_file(temporary, output)
            return {
                "output": str(output),
                "totalEpisodes": len(episode_meta_rows),
                "totalFrames": global_index,
                "format": FORMAT_LEROBOT_V3,
                "createdAt": datetime.now(timezone.utc).isoformat(),
            }
        except BaseException:
            if data_writer is not None:
                try:
                    data_writer.close()
                except Exception:  # noqa: BLE001
                    pass
            shutil.rmtree(temporary, ignore_errors=True)
            raise
