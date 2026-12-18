#!/usr/bin/env python3
"""Detached automatic QC worker."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
import traceback
from contextlib import suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jobs_common import JobControl, start_worker  # noqa: E402
from qc.detectors.base import ScanCancelled  # noqa: E402
from qc.jobs import read_job, update_job_if_status  # noqa: E402
from qc.pipeline import run_scan  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Embodit QC worker")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--jobs-dir", required=True)
    args = parser.parse_args()
    jobs_dir = Path(args.jobs_dir).expanduser().resolve()
    job_id = args.job_id
    job = read_job(jobs_dir, job_id)
    if job is None:
        return 2
    job = start_worker(jobs_dir, job_id, message="自动质检中…", allow_paused=True)
    if job is None:
        return 0

    control = JobControl(jobs_dir, job_id)
    interrupted = False

    def on_signal(_signum, _frame) -> None:
        nonlocal interrupted
        interrupted = True

    def cancelled() -> bool:
        return interrupted or control.status() not in {"running", "paused"}

    def paused() -> bool:
        return control.status() == "paused"

    def wait_until_running() -> None:
        while paused():
            if cancelled():
                raise ScanCancelled("扫描已取消")
            time.sleep(0.25)
        if cancelled():
            raise ScanCancelled("扫描已取消")

    def progress(payload: dict) -> None:
        wait_until_running()
        if not control.progress_due(payload):
            return
        updated = update_job_if_status(
            jobs_dir,
            job_id,
            {"running"},
            status="running",
            message=str(payload.get("message") or "自动质检中…"),
            progress=float(payload.get("progress") or 0.0),
            current=int(payload.get("current") or 0),
            total=int(payload.get("total") or 0),
            elapsedSeconds=payload.get("elapsedSeconds"),
            etaSeconds=payload.get("etaSeconds"),
            episodeWorkers=payload.get("episodeWorkers"),
            cameraWorkers=payload.get("cameraWorkers"),
            reportPath=payload.get("reportPath") or job.get("reportPath"),
            pid=os.getpid(),
        )
        if updated.get("status") == "cancelled":
            raise ScanCancelled("扫描已取消")

    previous_term = signal.signal(signal.SIGTERM, on_signal)
    previous_int = signal.signal(signal.SIGINT, on_signal)
    try:
        # A pause/cancel may race with startup before a costly dataset open.
        wait_until_running()
        result = run_scan(
            Path(job["dataset"]),
            Path(job["reportPath"]),
            scan_id=job_id,
            config=job.get("config") or {},
            use_cache=bool(job.get("useCache", True)),
            progress=progress,
            cancelled=cancelled,
            paused=paused,
        )
        # Finalization must participate in the pause state machine. A pause can
        # land after the check but before the conditional completion write; in
        # that case keep this worker alive, wait for resume/cancel, and retry.
        while True:
            wait_until_running()
            completed = update_job_if_status(
                jobs_dir,
                job_id,
                {"running"},
                status="completed",
                message="自动质检完成" + ("（复用缓存）" if result.get("cached") else ""),
                progress=1.0,
                current=int(result.get("totalEpisodes") or 0),
                total=int(result.get("totalEpisodes") or 0),
                reportPath=result["reportPath"],
                result=result,
                pid=os.getpid(),
            )
            if completed.get("status") == "paused":
                continue
            return 0
    except ScanCancelled:
        with suppress(FileNotFoundError):
            update_job_if_status(
                jobs_dir, job_id, {"running", "paused"},
                status="cancelled", message="扫描已取消", pid=None,
            )
        return 0
    except Exception as error:  # noqa: BLE001
        traceback.print_exc()
        update_job_if_status(
            jobs_dir,
            job_id,
            {"queued", "running", "paused"},
            status="failed",
            message=f"{type(error).__name__}: {error}",
            pid=os.getpid(),
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


if __name__ == "__main__":
    raise SystemExit(main())
