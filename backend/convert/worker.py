#!/usr/bin/env python3
"""Detached convert worker: reads a job file, runs conversion, writes progress."""

from __future__ import annotations

import _thread
import argparse
import os
import signal
import sys
import traceback
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event, Thread

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from convert.jobs import read_job, update_job_if_status  # noqa: E402
from convert.pipeline import convert_dataset  # noqa: E402
from jobs_common import JobControl, start_worker  # noqa: E402


class ConversionCancelled(BaseException):
    """Asynchronous worker cancellation that normal data fallbacks cannot swallow."""

    pass


@contextmanager
def _interrupt_on_cancel(control: JobControl):
    """Interrupt long exports between progress callbacks without killing by PID."""
    if os.name != "nt":
        yield
        return
    stopped = Event()

    def watch():
        while not stopped.wait(0.1):
            if control.status() in {None, "cancelled"}:
                if not stopped.is_set():
                    # Deliver to this worker's main thread only. The same
                    # exception as on POSIX unwinds staging and encoder cleanup.
                    _thread.interrupt_main(signal.SIGTERM)
                return

    thread = Thread(target=watch, daemon=True, name="convert-cancel")
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def _run_job(job: dict, job_kind: str, on_progress) -> dict:
    if job_kind == "export":
        from datasets.export import export_dataset

        labels_path = Path(job["labelsPath"]) if job.get("labelsPath") else None
        return export_dataset(
            Path(job["dataset"]),
            Path(job["output"]),
            job.get("episodes") or [],
            target_format=job.get("targetFormat") or None,
            media_mode=str(job.get("mediaMode") or "hardlink"),
            mapping=job.get("mapping") or {},
            labels_path=labels_path if labels_path and labels_path.is_file() else None,
            progress_callback=on_progress,
        )
    if job_kind == "merge":
        from merge.pipeline import merge_datasets

        return merge_datasets(
            [Path(path) for path in (job.get("sources") or [])],
            Path(job["output"]),
            media_mode=str(job.get("mediaMode") or "hardlink"),
            copy_labels=bool(job.get("copyLabels", True)),
            progress_callback=on_progress,
        )
    return convert_dataset(
        Path(job["dataset"]),
        Path(job["output"]),
        target_format=str(job["targetFormat"]),
        episode_indices=job.get("episodes"),
        mapping=job.get("mapping") or {},
        progress_callback=on_progress,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Embodit convert worker")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--jobs-dir", required=True)
    args = parser.parse_args()

    jobs_dir = Path(args.jobs_dir).expanduser().resolve()
    job_id = args.job_id
    job = read_job(jobs_dir, job_id)
    if job is None:
        print(f"job not found: {job_id}", file=sys.stderr)
        return 2

    job_kind = str(job.get("kind") or "convert")

    claimed = start_worker(
        jobs_dir,
        job_id,
        message="合并中…" if job_kind == "merge" else "转换中…",
    )
    if claimed is None:
        return 0

    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def cancel_conversion(_signum, _frame):
        raise ConversionCancelled("任务已取消")

    signal.signal(signal.SIGTERM, cancel_conversion)

    control = JobControl(jobs_dir, job_id)

    def on_progress(payload: dict) -> None:
        if not control.progress_due(payload):
            # Coalescing JSON writes must not skip cancellation boundaries.
            if control.status() != "running":
                raise ConversionCancelled("任务已取消")
            return
        updated = update_job_if_status(
            jobs_dir,
            job_id,
            {"running"},
            status="running",
            message=str(payload.get("message") or "转换中…"),
            progress=float(payload.get("progress") or 0.0),
            current=int(payload.get("current") or 0),
            total=int(payload.get("total") or 0),
            pid=os.getpid(),
        )
        if updated.get("status") == "cancelled":
            raise ConversionCancelled("任务已取消")

    try:
        with _interrupt_on_cancel(control):
            result = _run_job(job, job_kind, on_progress)
        finished_count = int(
            result.get("episodes") or result.get("totalEpisodes") or job.get("total") or 0
        )
        updated = update_job_if_status(
            jobs_dir,
            job_id,
            {"running"},
            status="completed",
            message="合并导出完成" if job_kind == "merge" else "转换完成",
            progress=1.0,
            current=finished_count,
            total=finished_count,
            result=result,
            pid=os.getpid(),
        )
        if updated.get("status") == "cancelled":
            print("cancelled", job_id)
            return 0
        print("completed", job_id)
        return 0
    except ConversionCancelled:
        with suppress(FileNotFoundError):
            update_job_if_status(
                jobs_dir, job_id, {"running"}, status="cancelled", message="任务已取消"
            )
        print("cancelled", job_id)
        return 0
    except Exception as error:  # noqa: BLE001
        traceback.print_exc()
        update_job_if_status(
            jobs_dir,
            job_id,
            {"queued", "running"},
            status="failed",
            message=f"{type(error).__name__}: {error}",
            pid=os.getpid(),
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    raise SystemExit(main())
