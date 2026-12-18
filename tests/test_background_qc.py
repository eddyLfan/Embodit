"""Streaming QC, independent report snapshots and failure atomicity."""

from __future__ import annotations

import os
import sqlite3
from types import SimpleNamespace

import pytest

from qc import pipeline, store
from qc.detectors.base import ScanCancelled


def fake_dataset(monkeypatch, count=1):
    episodes = [
        SimpleNamespace(
            episode_index=i, length=10, duration=1.0, cameras={}, extras={}, tasks=["demo"],
        )
        for i in range(count)
    ]
    view = SimpleNamespace(format_id="fake", fps=10.0, features={}, episodes=episodes)
    reads = []

    class Adapter:
        def inspect(self):
            return view

        def get_timeseries(self, index):
            reads.append(index)
            return {}  # Missing action yields a reproducible finding.

    monkeypatch.setattr(pipeline, "open_dataset", lambda path: Adapter())
    monkeypatch.setattr(pipeline.os, "cpu_count", lambda: 8)
    return view, reads


def test_cached_results_are_independent_from_source_reviews(tmp_path, monkeypatch):
    _, reads = fake_dataset(monkeypatch)
    original = tmp_path / "old #1.qc.sqlite3"
    copied = tmp_path / "new.qc.sqlite3"
    pipeline.run_scan(tmp_path, original, scan_id="old")
    finding = store.episode_detail(original, 0)["findings"][0]["findingId"]
    store.review_episode(original, 0, "pass", "original note", "tester")
    store.review_finding(original, finding, {"reviewStatus": "rejected"}, "tester")
    (tmp_path / "damaged.qc.sqlite3").write_bytes(b"bad sqlite")

    result = pipeline.run_scan(tmp_path, copied, scan_id="new")
    assert result["cached"] is True
    assert result["scanId"] == "new" and result["sourceScanId"] == "old"
    assert result["reportPath"] == str(copied)
    assert reads == [0]
    detail = store.episode_detail(copied, 0)
    assert detail["episode"]["manualDecision"] is None
    assert detail["episode"]["note"] == ""
    assert detail["findings"][0]["findingId"] == finding
    assert detail["findings"][0]["reviewStatus"] is None
    assert store.scan_info(copied)["scan_id"] == "new"
    with store.report_connection(copied, writable=False) as db:
        assert db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
    store.review_episode(copied, 0, "quarantine", "new note", "tester")
    store.review_finding(copied, finding, {"reviewStatus": "confirmed"}, "tester")
    prior = store.episode_detail(original, 0)
    assert prior["episode"]["manualDecision"] == "pass"
    assert prior["episode"]["note"] == "original note"
    assert prior["findings"][0]["reviewStatus"] == "rejected"


@pytest.mark.parametrize(
    "change", ["tasks", "config", "version", "failed", "incomplete", "missing-finding", "disabled"]
)
def test_cache_does_not_reuse_incompatible_results(tmp_path, monkeypatch, change):
    view, reads = fake_dataset(monkeypatch)
    original = tmp_path / "source.qc.sqlite3"
    pipeline.run_scan(tmp_path, original, scan_id="original")
    config = None
    if change == "tasks":
        view.episodes[0].tasks[0] = "updated"
    elif change == "config":
        config = {"profile": "fast"}
    elif change == "version":
        monkeypatch.setattr(pipeline.BUILTIN_DETECTORS[0], "version", "other")
    elif change == "failed":
        with store.report_connection(original) as db:
            db.execute("UPDATE detector_runs SET failed_count=1")
    elif change == "missing-finding":
        with store.report_connection(original) as db:
            db.execute("DELETE FROM findings")
    elif change == "incomplete":
        with store.report_connection(original) as db:
            db.execute("DELETE FROM episodes")
    result = pipeline.run_scan(
        tmp_path, tmp_path / "next.qc.sqlite3", scan_id="next",
        use_cache=change != "disabled", config=config,
    )
    assert not result["cached"]
    assert reads == [0, 0]


def test_same_path_replacement_invalidates_cache_even_with_identical_size_and_mtime(
    tmp_path, monkeypatch,
):
    view, reads = fake_dataset(monkeypatch)
    view.format_id = "lerobot_v3"
    data = tmp_path / "data" / "chunk-000" / "file-000.parquet"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"AAA")
    timestamp = data.stat().st_mtime_ns
    pipeline.run_scan(tmp_path, tmp_path / "first.qc.sqlite3", scan_id="first")

    replacement = data.with_suffix(".new")
    replacement.write_bytes(b"BBB")
    os.utime(replacement, ns=(timestamp, timestamp))
    replacement.replace(data)
    assert data.stat().st_mtime_ns == timestamp
    result = pipeline.run_scan(tmp_path, tmp_path / "second.qc.sqlite3", scan_id="second")
    assert not result["cached"]
    assert reads == [0, 0]


@pytest.mark.parametrize(
    "code", ["integrity/signal_read_error", "integrity/video_decode_error", "integrity/video_source_unavailable"]
)
def test_cache_retries_transient_read_failures(tmp_path, monkeypatch, code):
    _, reads = fake_dataset(monkeypatch)
    report = tmp_path / "source.qc.sqlite3"
    pipeline.run_scan(tmp_path, report, scan_id="source")
    with store.report_connection(report) as db:
        db.execute("UPDATE findings SET issue_code=?", (code,))
    result = pipeline.run_scan(tmp_path, tmp_path / "retry.qc.sqlite3", scan_id="retry")
    assert not result["cached"]
    assert reads == [0, 0]


def test_scan_limits_pending_work_and_commits_one_atomic_progress_step(tmp_path, monkeypatch):
    _, reads = fake_dataset(monkeypatch, count=128)
    report = tmp_path / "stream.qc.sqlite3"
    connections = []
    original_connect = store.connect

    def connect(path, *, writable=True):
        if writable:
            connections.append(path)
        return original_connect(path, writable=writable)

    def on_progress(payload):
        if payload["current"] == 1:
            # Two workers may prefetch at most one extra wave.
            assert len(reads) <= 4
            current = store.summary(report)
            assert current["scan"]["processed_episodes"] == current["totals"]["episodes"] == 1
            assert all(row["processedCount"] == 1 for row in current["detectors"])

    monkeypatch.setattr(store, "connect", connect)
    pipeline.run_scan(
        tmp_path, report, scan_id="stream", use_cache=False, progress=on_progress,
        config={"runtime": {"episodeWorkers": 2}},
    )
    assert len(connections) <= len(pipeline.BUILTIN_DETECTORS) + 2
    assert sorted(reads) == list(range(128))
    assert store.summary(report)["totals"]["episodes"] == 128


def test_failed_counter_write_rolls_back_episode_and_preserves_prior_progress(tmp_path, monkeypatch):
    fake_dataset(monkeypatch, count=3)
    report = tmp_path / "atomic.qc.sqlite3"

    def inject_failure(payload):
        if payload["current"] == 1:
            with store.report_connection(report) as db:
                db.execute(
                    """CREATE TRIGGER fail BEFORE UPDATE ON detector_runs
                       BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"""
                )

    with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
        pipeline.run_scan(tmp_path, report, scan_id="failure", progress=inject_failure)
    current = store.summary(report)
    assert current["scan"]["status"] == "failed"
    assert current["scan"]["processed_episodes"] == current["totals"]["episodes"] == 1
    assert all(row["processedCount"] == 1 for row in current["detectors"])


@pytest.mark.parametrize("change", ["review", "source", "config"])
def test_relaunch_protects_reviews_and_incompatible_reports(tmp_path, monkeypatch, change):
    view, _ = fake_dataset(monkeypatch)
    report = tmp_path / "reviewed.qc.sqlite3"
    pipeline.run_scan(tmp_path, report, scan_id="original")
    config = None
    if change == "review":
        finding = store.episode_detail(report, 0)["findings"][0]["findingId"]
        store.review_finding(report, finding, {"reviewStatus": "confirmed"}, "tester")
    elif change == "source":
        view.episodes.clear()
    else:
        config = {"profile": "fast"}
    store.update_scan(report, status="running")
    previous = store.episode_detail(report, 0)
    info = store.scan_info(report)
    with pytest.raises(ValueError, match="已保留"):
        pipeline.run_scan(tmp_path, report, scan_id="original", use_cache=False, config=config)
    assert store.episode_detail(report, 0) == previous
    assert store.scan_info(report) == info


def test_relaunch_starts_clean_for_matching_unreviewed_attempt(tmp_path, monkeypatch):
    fake_dataset(monkeypatch)
    report = tmp_path / "restarted.qc.sqlite3"
    pipeline.run_scan(tmp_path, report, scan_id="original")
    store.update_scan(report, status="running")
    counts = []

    def progress(payload):
        counts.append(store.summary(report)["totals"]["episodes"])

    pipeline.run_scan(tmp_path, report, scan_id="original", progress=progress)
    assert counts == [0, 1]


def test_cancel_keeps_partial_report_and_abandons_queued_analysis(tmp_path, monkeypatch):
    _, reads = fake_dataset(monkeypatch, count=100)
    report = tmp_path / "cancel.qc.sqlite3"

    def cancel(payload):
        if payload["current"] == 1:
            raise ScanCancelled

    with pytest.raises(ScanCancelled):
        pipeline.run_scan(tmp_path, report, scan_id="cancel", progress=cancel)
    assert len(reads) <= 4
    current = store.summary(report)
    assert current["scan"]["status"] == "cancelled"
    assert current["totals"]["episodes"] == 1
