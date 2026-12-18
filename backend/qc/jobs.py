"""Persistent QC jobs and detached worker launcher."""

from __future__ import annotations

import subprocess  # noqa: F401  (re-exported for launcher instrumentation)
import uuid
from pathlib import Path
from typing import Any

from jobs_common import (  # noqa: F401  (re-exported for callers)
    cancel_job as _cancel_job,
    claim_job_launch,
    delete_job,
    enqueue_job,
    ensure_jobs_dir,
    launch_worker,
    list_jobs,
    now_iso,
    read_job,
    refresh_job_liveness,
    refresh_stored_job,
    resume_paused_job,
    update_job_if_status,
    worker_alive,
    write_job,
)
from qc.config import config_hash, merge_config
from qc.paths import jobs_dir as default_jobs_dir
from qc.paths import report_path


def create_job(
    *,
    dataset: Path,
    config: dict[str, Any] | None = None,
    use_cache: bool = True,
    jobs_dir: Path | None = None,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    merged = merge_config(config)
    digest = config_hash(merged)
    return enqueue_job(
        jobs_dir or default_jobs_dir(),
        job_id=job_id,
        kind="qc",
        dataset=str(dataset.expanduser().resolve()),
        config=merged,
        configHash=digest,
        useCache=bool(use_cache),
        reportPath=str(report_path(dataset, job_id, digest)),
        message="等待 QC worker 启动",
    )


def launch_detached_worker(job_id: str, jobs_dir: Path | None = None) -> dict[str, Any]:
    return launch_worker(jobs_dir or default_jobs_dir(), job_id, family="qc")


def pause_job(root: Path, job_id: str) -> dict[str, Any]:
    return update_job_if_status(
        root,
        job_id,
        {"queued", "running"},
        status="paused",
        message="扫描已暂停",
    )


def resume_job(root: Path, job_id: str) -> dict[str, Any]:
    job = resume_paused_job(root, job_id)
    if job.get("status") == "queued" and not job.get("launching"):
        return launch_detached_worker(job_id, root)
    return job


def cancel_job(root: Path, job_id: str) -> dict[str, Any]:
    return _cancel_job(root, job_id, qc=True)
