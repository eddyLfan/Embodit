"""Persistent convert job store and detached worker launcher.

Storage / liveness / cancel mechanics live in ``jobs_common``; this module
only adds the convert-specific job payload and worker launch.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from jobs_common import (  # noqa: F401  (re-exported for callers)
    cancel_job,
    claim_job_launch,
    delete_job,
    enqueue_job,
    ensure_jobs_dir,
    job_path,
    launch_worker,
    list_jobs,
    now_iso,
    read_job,
    refresh_job_liveness,
    refresh_stored_job,
    update_job,
    update_job_if_status,
    write_job,
)


def default_jobs_dir() -> Path:
    from settings import CONVERT_JOBS_DIR

    return CONVERT_JOBS_DIR


def create_job(
    *,
    dataset: Path,
    output: Path,
    target_format: str,
    mapping: dict[str, Any] | None = None,
    episodes: list[int] | None = None,
    jobs_dir: Path | None = None,
    kind: str = "convert",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return enqueue_job(
        jobs_dir or default_jobs_dir(),
        job_id=uuid.uuid4().hex,
        message="等待后台 worker 启动",
        kind=kind,
        dataset=str(dataset.expanduser().resolve()),
        output=str(output.expanduser().resolve()),
        targetFormat=target_format,
        mapping=mapping or {},
        episodes=episodes,
        **(extra or {}),
    )


def launch_detached_worker(job_id: str, jobs_dir: Path | None = None) -> dict[str, Any]:
    return launch_worker(jobs_dir or default_jobs_dir(), job_id, family="convert")
