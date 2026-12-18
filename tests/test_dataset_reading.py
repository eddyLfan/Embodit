"""Regression cases for bounded reads, shared shards and preview publication."""

from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import settings
from datasets import hdf5_robomimic, media
from datasets.detect import detect_format
from datasets.frames import ImageDirFrameSource
from datasets.lerobot_v21 import LeRobotV21Adapter, LeRobotV21Writer
from datasets.lerobot_v3 import LeRobotV3Adapter, LeRobotV3Writer
from datasets.lerobot_v3_lib import format_data_path
from datasets.mcap_adapter import McapAdapter, McapWriter
from datasets.path_safety import staged_dataset_file, validate_camera_key
from labels.store import load_labels, upsert_label


def _v3(root: Path, *, indexed: bool = True) -> Path:
    meta = root / "meta/episodes/chunk-000/file-000.parquet"
    data = root / "data/chunk-000/file-000.parquet"
    meta.parent.mkdir(parents=True)
    data.parent.mkdir(parents=True)
    info = {
        "codebase_version": "v3.0", "fps": 10,
        "data_path": "data/chunk-{chunk_index:03d}/file-{file_index:03d}.parquet",
    }
    (root / "meta/info.json").write_text(json.dumps(info), encoding="utf-8")
    columns = {
        "episode_index": [2, 7], "length": [2, 2], "tasks": [["a"], ["b"]],
        "stats/observation.state.is_intervene/max": [[0], [1]],
        "stats/action/mean": [[0.0] * 256, [1.0] * 256],
    }
    if indexed:
        columns.update({"data/chunk_index": [0, 0], "data/file_index": [0, 0]})
    pq.write_table(pa.table(columns), meta)
    pq.write_table(
        pa.table({
            "episode_index": [2, 2, 7, 7], "action": [[2.0], [3.0], [7.0], [8.0]],
            "observation.state.joints": [[2], [3], [7], [8]],
        }),
        data, row_group_size=2,
    )
    return data


def test_v3_shared_shard_reads_only_summary_once(tmp_path, monkeypatch):
    _v3(tmp_path)
    read_table = pq.read_table
    reads = []

    def track_read(*args, **kwargs):
        reads.append(kwargs.get("columns"))
        return read_table(*args, **kwargs)

    monkeypatch.setattr(pq, "read_table", track_read)
    adapter = LeRobotV3Adapter(tmp_path)
    episodes = adapter.inspect().episodes
    assert [ep.has_intervention for ep in episodes] == [False, True]
    assert episodes[1].tasks == ["b"]

    def read(index):
        series = adapter.get_timeseries(index, ["observation.state"])
        assert list(series) == ["observation.state.joints"]
        return series["observation.state.joints"].ravel().tolist()

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(read, [2, 7] * 8)) == [[2, 3], [7, 8]] * 8
    assert len(reads) == 1
    assert "stats/action/mean" not in reads[0]


def test_v3_legacy_indices_and_replaced_shard(tmp_path):
    data = _v3(tmp_path, indexed=False)
    adapter = LeRobotV3Adapter(tmp_path)
    assert adapter.get_timeseries(2)["action"].ravel().tolist() == [2, 3]
    extra = data.with_name("file-001.parquet")
    pq.write_table(pa.table({"episode_index": [7, 2], "action": [[70.0], [20.0]]}), extra)
    adapter = LeRobotV3Adapter(tmp_path)
    assert adapter.get_timeseries(2)["action"].ravel().tolist() == [2, 3, 20]
    pq.write_table(pa.table({"episode_index": [2], "action": [[21.0]]}), extra)
    assert adapter.get_timeseries(2)["action"].ravel().tolist() == [2, 3, 21]
    assert adapter.get_timeseries(99) == {}


def test_lerobot_exports_to_new_unicode_parent_with_portable_shard_paths(tmp_path):
    source = tmp_path / "原始"
    _v3(source)
    subset = tmp_path / "数据导出" / "v3"
    LeRobotV3Adapter(source).export_subset(subset, [7])
    assert LeRobotV3Adapter(subset).get_timeseries(0)["action"].ravel().tolist() == [7, 8]

    pytest.importorskip("imageio_ffmpeg")
    legacy = tmp_path / "格式转换" / "v21"
    episode = {"length": 1, "images": {"前相机": [np.zeros((16, 16, 3), dtype=np.uint8)]}}
    LeRobotV21Writer().write_from_episodes(legacy, [episode], {"fps": 10})
    camera = LeRobotV21Adapter(legacy).inspect().episodes[0].cameras["前相机"]
    assert camera.path == "videos/chunk-000/前相机/episode_000000.mp4"


def test_hdf5_limits_batches_by_bytes_and_preserves_frames(tmp_path, monkeypatch):
    h5py = pytest.importorskip("h5py")
    path = tmp_path / "camera.h5"
    frames = np.arange(7 * 8 * 8 * 3, dtype=np.uint8).reshape(7, 8, 8, 3)
    with h5py.File(path, "w") as handle:
        handle.create_dataset("obs/front", data=frames)
    adapter = hdf5_robomimic.Hdf5Adapter(path)
    monkeypatch.setattr(hdf5_robomimic, "_FRAME_BATCH_BYTES", 2 * frames[0].nbytes)
    reads = []
    getitem = h5py.Dataset.__getitem__

    def track_read(dataset, index):
        block = getitem(dataset, index)
        reads.append(len(block))
        return block

    monkeypatch.setattr(h5py.Dataset, "__getitem__", track_read)
    np.testing.assert_array_equal(list(adapter.get_frames(0, "front")), frames)
    assert reads == [2, 2, 2, 1]


def test_mcap_indexed_window_includes_last_sample_and_isolated_zero(tmp_path, monkeypatch):
    reader = pytest.importorskip("mcap.reader")
    source = tmp_path / "split.mcap"
    monkeypatch.setattr(settings, "MCAP_GAP_S", 2)
    episodes = [
        {"length": len(values), "action": [[v] for v in values],
         "images": {"front": [np.full((16, 16, 3), v, np.uint8) for v in values]}}
        for values in ([1], [30, 40, 50])
    ]
    McapWriter().write_from_episodes(source, episodes, {"fps": 10})
    adapter = McapAdapter(source)
    first, second = adapter.inspect().episodes
    topic = next(iter(first.cameras.values())).topic
    queries = []
    original = reader.SeekingReader.iter_messages

    def record(self, *args, **kwargs):
        queries.append((kwargs.get("start_time"), kwargs.get("end_time")))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(reader.SeekingReader, "iter_messages", record)
    assert adapter.get_timeseries(0)["action"].ravel().tolist() == [1]
    assert adapter.get_timeseries(1)["action"].ravel().tolist() == [30, 40, 50]
    assert len(list(adapter.iter_topic_frames(second, topic))) == 3
    subset = tmp_path / "first.mcap"
    adapter.export_subset(subset, [0])
    window = (second.extras["startNs"], second.extras["endNs"] + 1)
    assert queries == [(0, 1), window, window, (0, 1)]
    assert McapAdapter(subset).get_timeseries(0)["action"].ravel().tolist() == [1]
    monkeypatch.setattr(settings, "MCAP_VIDEO_CACHE_DIR", tmp_path / "cache")
    video = adapter.materialize_topic_video(1, topic)
    assert len(list(media.decode_mp4_frames(video))) == 3


def test_preview_cache_isolates_sources_and_coalesces_concurrent_reads(tmp_path):
    cache = tmp_path / "cache"
    source, other = tmp_path / "a.h5", tmp_path / "b.h5"
    source.write_bytes(b"a")
    other.write_bytes(b"b")
    stamp = source.stat().st_mtime_ns
    os.utime(other, ns=(stamp, stamp))
    renders = []
    barrier = Barrier(4, timeout=10)

    def render(output):
        renders.append(output)
        output.write_bytes(b"done")

    def read(_):
        barrier.wait()
        return media.cached_video(cache, source, (0, "front"), render)

    with ThreadPoolExecutor(4) as pool:
        paths = list(pool.map(read, range(4)))
    assert len(set(paths)) == len(renders) == 1
    assert media.cached_video(cache, other, (0, "front"), render) != paths[0]
    assert media.cached_video(cache, source, (0, "back"), render) != paths[0]
    assert paths[0].read_bytes() == b"done"


def test_failed_render_and_concurrent_export_leave_no_partial_files(tmp_path):
    source = tmp_path / "video.h5"
    source.write_bytes(b"input")
    cache = tmp_path / "cache"

    def interrupted(output):
        output.write_bytes(b"partial")
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        media.cached_video(cache, source, (0,), interrupted)
    assert list(cache.iterdir()) == []

    target = tmp_path / "subset.h5"
    with pytest.raises(FileExistsError):
        with staged_dataset_file(target) as staging:
            staging.write_bytes(b"ours")
            target.write_bytes(b"concurrent")
    assert target.read_bytes() == b"concurrent"
    assert not staging.exists()


@pytest.mark.skipif(os.name != "nt", reason="Win32 path handling")
def test_windows_dataset_paths_and_reserved_names(tmp_path):
    (tmp_path / "采集 01.HDF5").touch()
    assert detect_format(tmp_path) == "hdf5"
    for key in ("CON", "nul.txt", "COM1", "cam:stream", "camera.", "camera "):
        with pytest.raises(ValueError, match="相机"):
            validate_camera_key(key)
    for template in ("/file.parquet", "D:relative.parquet", "data/NUL.parquet", "data/file:stream"):
        with pytest.raises(ValueError, match="data_path"):
            format_data_path(template, 0, 0)


@pytest.mark.skipif(os.name != "nt", reason="Win32 sharing violations")
def test_windows_v3_writer_retries_a_busy_directory(tmp_path, monkeypatch):
    target = tmp_path / "subset"
    replace = os.replace
    attempts = []

    def fail_once(src, dst):
        if Path(dst) == target:
            attempts.append(src)
            if len(attempts) == 1:
                error = PermissionError("transient sharing violation")
                error.winerror = 5
                raise error
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_once)
    episode = {"episode_index": 2, "length": 1, "action": [[2.0]]}
    LeRobotV3Writer().write_from_episodes(target, [episode], {"fps": 10})
    assert len(attempts) == 2
    assert LeRobotV3Adapter(target).get_timeseries(0)["action"].tolist() == [[2.0]]


def test_video_unicode_paths_and_early_reader_close(tmp_path, monkeypatch):
    pytest.importorskip("av")
    pytest.importorskip("imageio_ffmpeg")
    video = tmp_path / "双臂 01.mp4"
    frames = [np.full((16, 24, 3), value, np.uint8) for value in (10, 40, 70)]
    popen = subprocess.Popen
    calls = []

    def record(cmd, *args, **kwargs):
        if "pipe:0" in cmd:
            calls.append(kwargs)
        return popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    assert media.encode_frames_to_mp4(frames, video, fps=10) == 3
    assert len(calls) == 1
    if os.name == "nt":
        assert calls[0]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert media.probe_mp4_meta(video)["size"] == (24, 16)
    with closing(media.decode_mp4_frames(video)) as reader:
        assert next(reader).shape == frames[0].shape
    video.rename(tmp_path / "运动.mp4")


def test_image_directory_decodes_rgb_and_releases_files(tmp_path):
    from PIL import Image

    path = tmp_path / "手腕 01.png"
    Image.new("L", (8, 10), color=42).save(path)
    with closing(ImageDirFrameSource(tmp_path).iter_rgb()) as frames:
        np.testing.assert_array_equal(next(frames), np.full((10, 8, 3), 42, np.uint8))
        path.rename(tmp_path / "手腕 02.png")


def test_parallel_label_edits_keep_every_episode(tmp_path):
    path = tmp_path / "采集 01" / "labels.jsonl"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: upsert_label(path, {"episode_index": i}), range(16)))
    assert sorted(row["episode_index"] for row in load_labels(path)) == list(range(16))
