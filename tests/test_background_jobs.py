"""Detached worker launch, cancellation and history regressions."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import jobs_common as jobs
from convert import jobs as convert_jobs
from convert import worker as convert_worker
from qc import jobs as qc_jobs
from qc import worker as qc_worker


def test_launch_is_unique_until_worker_claims_queued_job(tmp_path, monkeypatch):
    jobs.enqueue_job(tmp_path, job_id="run", message="queued")
    launches = []

    def spawn(*args, **kwargs):
        launches.append(args[0])
        assert Path(kwargs["cwd"]).is_dir()
        assert kwargs["start_new_session"] is True
        # A resume before Popen returns used to clear the launch reservation.
        qc_jobs.pause_job(tmp_path, "run")
        resumed = qc_jobs.resume_job(tmp_path, "run")
        assert resumed["launching"] is True
        return SimpleNamespace(pid=42)

    monkeypatch.setattr(jobs.subprocess, "Popen", spawn)
    first = qc_jobs.launch_detached_worker("run", tmp_path)
    second = qc_jobs.launch_detached_worker("run", tmp_path)
    assert first == second
    assert first["pid"] == 42
    assert len(launches) == 1
    monkeypatch.setattr(jobs.os, "getpid", lambda: 43)
    assert jobs.start_worker(tmp_path, "run", message="dupe") is None
    monkeypatch.setattr(jobs.os, "getpid", lambda: 42)
    assert jobs.start_worker(tmp_path, "run", message="claimed")["status"] == "running"


def test_launcher_does_not_overwrite_fast_child_progress(tmp_path, monkeypatch):
    jobs.enqueue_job(tmp_path, job_id="fast", message="queued")

    def spawn(*args, **kwargs):
        jobs.start_worker(tmp_path, "fast", message="already processing")
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(jobs.subprocess, "Popen", spawn)
    launched = convert_jobs.launch_detached_worker("fast", tmp_path)
    assert launched["status"] == "running"
    assert launched["message"] == "already processing"


def test_cancel_paused_qc_is_durable_before_single_signal(tmp_path, monkeypatch):
    jobs.write_job(tmp_path, {"jobId": "paused", "status": "paused", "pid": 42})
    received = []

    def record_signal(pid, sig):
        received.append((pid, sig, jobs._read_job_file(tmp_path / "paused.json")["status"]))

    monkeypatch.setattr(jobs, "worker_alive", lambda job: True)
    monkeypatch.setattr(jobs.os, "killpg", record_signal, raising=False)
    monkeypatch.setattr(jobs.os, "kill", record_signal)
    cancelled = qc_jobs.cancel_job(tmp_path, "paused")
    assert cancelled["pid"] is None
    assert qc_jobs.cancel_job(tmp_path, "paused") == cancelled
    assert received == [(42, signal.SIGTERM, "cancelled")]


def test_history_filters_before_limiting_and_rechecks_only_stale_workers(tmp_path, monkeypatch):
    for index in range(10):
        jobs.write_job(tmp_path, {
            "jobId": str(index), "dataset": "A" if index < 5 else "B",
            "createdAt": f"2025-11-0{index}", "status": "completed",
        })
    jobs.update_job(tmp_path, "3", status="running", pid=-2)
    (tmp_path / "bad.json").write_bytes(b"\xff")
    original = jobs._read_job_file
    reads = []

    def track_read(path):
        reads.append(path.stem)
        return original(path)

    monkeypatch.setattr(jobs, "_read_job_file", track_read)
    results = jobs.list_jobs(tmp_path, limit=2, dataset="A", refresh=True)
    assert [(j["jobId"], j["status"]) for j in results] == [("4", "completed"), ("3", "failed")]
    assert reads.count("4") == 1
    assert reads.count("3") == 2
    assert jobs.read_job(tmp_path, "3") == results[-1]


def test_control_reuses_unchanged_status_but_observes_pause_and_cancel(tmp_path, monkeypatch):
    jobs.write_job(tmp_path, {"jobId": "run", "status": "running"})
    original = jobs._read_job_file
    reads = []
    monkeypatch.setattr(jobs, "_read_job_file", lambda path: reads.append(path) or original(path))
    control = jobs.JobControl(tmp_path, "run")
    assert all(control.status() == "running" for _ in range(100))
    assert len(reads) == 1
    qc_jobs.pause_job(tmp_path, "run")
    assert control.status() == "paused"
    qc_jobs.cancel_job(tmp_path, "run")
    assert control.status() == "cancelled"


@pytest.mark.parametrize("worker", [qc_worker, convert_worker])
def test_progress_bursts_are_bounded_and_still_cancellable(tmp_path: Path, monkeypatch, worker):
    jobs.enqueue_job(
        tmp_path, job_id="burst", message="queued", dataset="/fake",
        output="/fake-out", targetFormat="hdf5", reportPath="/fake-report",
    )
    monkeypatch.setattr(sys, "argv", ["worker", "--job-id", "burst", "--jobs-dir", str(tmp_path)])
    monkeypatch.setattr(jobs.time, "monotonic", lambda: 1.0)
    original = jobs._write_job_unlocked
    writes = []

    def track_write(path, job):
        writes.append(job["status"])
        return original(path, job)

    def run(*args, **kwargs):
        progress = kwargs.get("progress") or kwargs["progress_callback"]
        for current in range(100):
            progress({"current": current, "total": 101, "progress": current / 101})
        jobs.update_job(tmp_path, "burst", status="cancelled")
        progress({"current": 100, "total": 101, "progress": 100 / 101})
        pytest.fail("The coalesced callback did not stop the worker")

    monkeypatch.setattr(jobs, "_write_job_unlocked", track_write)
    monkeypatch.setattr(worker, "run_scan" if worker is qc_worker else "convert_dataset", run)
    prior = signal.getsignal(signal.SIGTERM)
    assert worker.main() == 0
    assert signal.getsignal(signal.SIGTERM) == prior
    assert writes == ["running", "running", "cancelled"]
