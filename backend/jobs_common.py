"""Shared persistent job store for detached workers (convert / QC).

Both job families keep one JSON file per job under a jobs dir and run the
actual work in a detached worker process. This module holds all common
mechanics: atomic reads/writes, listing, liveness (with PID-reuse guard),
cancellation and cleanup.
"""

from __future__ import annotations

import heapq
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from compat import exclusive_file_lock, open_lock_file, replace_file

if os.name == "nt":
    import _winapi
    import ctypes
    from ctypes import wintypes

    _get_process_times = ctypes.WinDLL("kernel32").GetProcessTimes
    _get_process_times.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    _get_process_times.restype = wintypes.BOOL
else:
    import fcntl

_JOB_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_jobs_dir(jobs_dir: Path) -> Path:
    root = jobs_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def job_path(jobs_dir: Path, job_id: str) -> Path:
    job_id = str(job_id)
    if _JOB_ID_PATTERN.fullmatch(job_id) is None:
        raise ValueError("非法 job id")
    return jobs_dir / f"{job_id}.json"


@contextmanager
def _jobs_lock(jobs_dir: Path, *, exclusive: bool):
    """Serialize job-file access across worker processes and request threads."""
    root = ensure_jobs_dir(jobs_dir)
    with open_lock_file(root / ".jobs.lock") as handle:
        if exclusive or os.name == "nt":
            with exclusive_file_lock(handle):
                yield root
        else:
            fcntl.flock(handle, fcntl.LOCK_SH)
            try:
                yield root
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _read_job_file(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(payload, dict) and payload.get("jobId") == path.stem:
        return payload
    return None


def _read_job_unlocked(jobs_dir: Path, job_id: str) -> dict[str, Any] | None:
    return _read_job_file(job_path(jobs_dir, job_id))


def _write_job_unlocked(jobs_dir: Path, job: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    stored = dict(job)
    stored["updatedAt"] = now_iso()
    path = job_path(jobs_dir, str(stored["jobId"]))
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(stored, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path, stored


def read_job(jobs_dir: Path, job_id: str) -> dict[str, Any] | None:
    with _jobs_lock(jobs_dir, exclusive=False) as root:
        return _read_job_unlocked(root, job_id)


def write_job(jobs_dir: Path, job: dict[str, Any]) -> Path:
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        path, _stored = _write_job_unlocked(root, job)
        return path


def enqueue_job(jobs_dir: Path, *, job_id: str, message: str, **payload: Any) -> dict[str, Any]:
    """Create a job with the same durable initial state for every worker."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = {
            **payload,
            "jobId": job_id,
            "status": "queued",
            "message": message,
            "progress": 0.0,
            "current": 0,
            "total": 0,
            "pid": None,
            "createdAt": now_iso(),
            "result": None,
            "logPath": str(root / f"{job_id}.log"),
            "detached": True,
        }
        _, stored = _write_job_unlocked(root, job)
        return stored


def update_job(jobs_dir: Path, job_id: str, **fields: Any) -> dict[str, Any]:
    return update_job_if_status(jobs_dir, job_id, None, **fields)


def update_job_if_status(
    jobs_dir: Path,
    job_id: str,
    expected_statuses: set[str] | frozenset[str] | None,
    **fields: Any,
) -> dict[str, Any]:
    """Atomically apply fields only while a job remains in an expected state."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        if job is None:
            raise FileNotFoundError(f"job not found: {job_id}")
        if expected_statuses is not None and job.get("status") not in expected_statuses:
            return job
        job.update(fields)
        _path, stored = _write_job_unlocked(root, job)
        return stored


def claim_job_launch(jobs_dir: Path, job_id: str) -> tuple[bool, dict[str, Any]]:
    """Atomically reserve a queued job so concurrent API calls spawn one worker."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        if job is None:
            raise FileNotFoundError(f"job not found: {job_id}")
        if job.get("status") != "queued" or job.get("launching") or job.get("pid"):
            return False, job
        job.update(launching=True, message="正在启动后台 worker")
        _path, stored = _write_job_unlocked(root, job)
        return True, stored


def launch_worker(jobs_dir: Path, job_id: str, *, family: str) -> dict[str, Any]:
    """Detach one worker. A fast child can claim the job before Popen returns."""
    if family not in {"convert", "qc"}:
        raise ValueError(f"Unknown worker family: {family}")
    root = jobs_dir.expanduser().resolve()
    claimed, job = claim_job_launch(root, job_id)
    if not claimed:
        return job

    backend = Path(__file__).resolve().parent
    worker = backend / family / "worker.py"
    name = "QC worker" if family == "qc" else "后台 worker"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(backend), env.get("PYTHONPATH"))))
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt":
        detach = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        detach = {"start_new_session": True}
    try:
        with (root / f"{job_id}.log").open("a", encoding="utf-8") as log:
            log.write(f"\n==== launch {now_iso()} ====\n")
            log.flush()
            process = subprocess.Popen(
                [sys.executable, str(worker), "--job-id", job_id, "--jobs-dir", str(root)],
                cwd=tempfile.gettempdir() if family == "qc" else str(backend),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                **detach,
            )
    except Exception as error:
        update_job_if_status(
            root, job_id, {"queued", "paused"},
            status="failed", message=f"{name} 启动失败：{error}", launching=False,
        )
        raise

    # Reap a finished child even when no subsequent job is launched. A daemon
    # waiter leaves the detached worker independent of server shutdown.
    wait = getattr(process, "wait", None)
    if wait is not None:
        Thread(target=wait, daemon=True, name=f"{family}-reaper").start()

    with _jobs_lock(root, exclusive=True):
        current = _read_job_unlocked(root, job_id)
        if current is None:
            raise FileNotFoundError(job_id)
        if not current.get("launching") or current.get("status") not in {"queued", "paused"}:
            return current
        current.update(pid=process.pid, launching=False)
        if os.name == "nt":
            current["workerStartTicks"] = windows_process_start(process.pid)
        if current["status"] == "queued":
            current["message"] = f"{name} 已启动"
        _, stored = _write_job_unlocked(root, current)
        return stored


def start_worker(
    jobs_dir: Path, job_id: str, *, message: str, allow_paused: bool = False
) -> dict[str, Any] | None:
    """Register the child before doing work, without overwriting a pause or a competing PID."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        pid = os.getpid()
        if job is None:
            return None
        if job.get("pid") not in (None, pid):
            # Windows venv launchers can forward execution to a child Python.
            if os.name != "nt" or job["pid"] != os.getppid() or not worker_alive(job):
                return None
        # Pause and resume can both happen after Popen but before registration.
        resumed = job.get("status") == "running" and job.get("pid") is not None
        if job.get("status") == "queued" or resumed:
            job.update(status="running", message=message, progress=0.01)
        elif not allow_paused or job.get("status") != "paused":
            return None
        job.update(pid=pid, launching=False)
        if os.name == "nt":
            job["workerStartTicks"] = windows_process_start(pid)
        _, stored = _write_job_unlocked(root, job)
        return stored


class JobControl:
    """Observe atomic JSON replacement without parsing the job on every frame."""

    def __init__(self, jobs_dir: Path, job_id: str):
        self.path = job_path(jobs_dir, job_id)
        self._lock = Lock()
        self._version: tuple[int, int, int] | None = None
        self._status: str | None = None
        self._next_write = 0.0
        self._stage: str | None = None

    def status(self) -> str | None:
        # The API replaces each file atomically. Reading from an existing
        # descriptor hence always yields a complete version, even during cancel.
        with self._lock:
            try:
                stat = self.path.stat()
            except FileNotFoundError:
                return None
            version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if version != self._version:
                # On Windows a normal open handle blocks os.replace. Take the
                # same short lock as the writer only when the status changed.
                if os.name == "nt":
                    job = read_job(self.path.parent, self.path.stem)
                else:
                    job = _read_job_file(self.path)
                self._status = (job or {}).get("status")
                self._version = version
            return self._status

    def progress_due(self, payload: dict[str, Any]) -> bool:
        """Only the worker's main thread emits progress. Terminal writes are separate."""
        now = time.monotonic()
        stage = payload.get("stage")
        if now < self._next_write and stage == self._stage and payload.get("progress") != 1.0:
            return False
        self._next_write = now + 0.5
        self._stage = stage
        return True


def list_jobs(
    jobs_dir: Path, limit: int = 50, *, dataset: str | None = None, refresh: bool = False
) -> list[dict[str, Any]]:
    """Keep only the newest matching jobs in memory, including on large histories."""

    def matching_jobs(root: Path) -> Iterator[dict[str, Any]]:
        for path in root.glob("*.json"):
            if _JOB_ID_PATTERN.fullmatch(path.stem) is None:
                continue
            job = _read_job_file(path)
            if job is not None and (dataset is None or job.get("dataset") == dataset):
                yield job

    with _jobs_lock(jobs_dir, exclusive=False) as root:
        rows = heapq.nlargest(
            max(1, limit), matching_jobs(root), key=lambda job: str(job.get("createdAt") or "")
        )
    if not refresh:
        return rows

    # Do not reacquire an exclusive lock and reparse every completed job. Only
    # suspected stale jobs need a second check and a conditional write.
    result = []
    for job in rows:
        if refresh_job_liveness(job) is not job:
            job = refresh_stored_job(root, job["jobId"])
        if job is not None:
            result.append(job)
    return result


def _pid_matches_job(pid: int, job_id: str) -> bool | None:
    """Check /proc cmdline to guard against PID reuse.

    Returns True/False when the check is possible, None when it is not
    (non-Linux or permission denied) — callers should fall back to a plain
    liveness signal in that case.
    """
    cmdline_path = Path(f"/proc/{int(pid)}/cmdline")
    try:
        raw = cmdline_path.read_bytes()
    except OSError:
        return None
    expected = job_id.encode()
    return any(argument == expected for argument in raw.split(b"\0") if argument)


def windows_process_start(pid: int) -> str | None:
    """Return the live process's FILETIME identity without signalling that PID."""
    if os.name != "nt" or not 1 < pid <= 0xFFFFFFFF:
        return None
    query_limited_information = 0x1000
    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | query_limited_information, False, pid)
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not _get_process_times(handle, created, exited, kernel, user):
                return None
            if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT:
                return None
            return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
        finally:
            _winapi.CloseHandle(handle)
    except OSError:
        return None


def worker_alive(job: dict[str, Any]) -> bool:
    """True when the recorded PID is alive AND still runs this job's worker."""
    try:
        pid = int(job.get("pid") or 0)
        if pid <= 1:
            return False
        if os.name == "nt":
            # os.kill(pid, 0) on Windows would terminate the target process.
            identity = windows_process_start(pid)
            return identity is not None and identity == job.get("workerStartTicks")
        os.kill(pid, 0)
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    match = _pid_matches_job(pid, str(job.get("jobId") or ""))
    if match is None:
        return True
    return match


def refresh_job_liveness(job: dict[str, Any]) -> dict[str, Any]:
    """Mark stale queued/running jobs as failed when the worker never started or died."""
    status = job.get("status")
    if status not in {"queued", "running"}:
        return job

    pid = job.get("pid")
    if not pid:
        # A resumed/reclaimed queued job may be old while its latest launch
        # attempt is fresh; judge staleness from the most recent transition.
        created = job.get("updatedAt") or job.get("createdAt") or ""
        stale = True
        try:
            created_dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - created_dt).total_seconds()
            stale = age > 20
        except Exception:  # noqa: BLE001
            stale = True
        if not stale:
            return job
        patched = dict(job)
        patched["status"] = "failed"
        patched["message"] = "后台 worker 未启动或任务已失效"
        return patched

    if worker_alive(job):
        return job
    patched = dict(job)
    patched["status"] = "failed"
    patched["message"] = f"worker 进程已退出（pid={pid}），任务未正常收尾"
    return patched


def refresh_stored_job(jobs_dir: Path, job_id: str) -> dict[str, Any] | None:
    """Refresh liveness and persist it in one transaction without clobbering completion."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        if job is None:
            return None
        refreshed = refresh_job_liveness(job)
        if refreshed.get("status") == job.get("status"):
            return job
        _path, stored = _write_job_unlocked(root, refreshed)
        return stored


def resume_paused_job(jobs_dir: Path, job_id: str) -> dict[str, Any]:
    """Resume in place or requeue a dead worker, preserving an in-flight launch."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        if job is None:
            raise FileNotFoundError(job_id)
        if job.get("status") != "paused":
            return job
        if worker_alive(job):
            job.update(status="running", message="扫描继续")
        else:
            job.update(status="queued", message="正在重启 QC worker", pid=None)
            job.pop("workerStartTicks", None)
            if refresh_job_liveness(job)["status"] == "failed":
                job["launching"] = False
        _, stored = _write_job_unlocked(root, job)
        return stored


def cancel_job(jobs_dir: Path, job_id: str, *, qc: bool = False) -> dict[str, Any]:
    """Publish cancellation before signalling the worker and its subprocesses."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        job = _read_job_unlocked(root, job_id)
        if job is None:
            raise FileNotFoundError(f"job not found: {job_id}")
        active = {"queued", "running", "paused"} if qc else {"queued", "running"}
        if job.get("status") not in active:
            return job
        cancelled = {**job, "status": "cancelled", "launching": False, "message": "任务已取消"}
        if qc:
            cancelled.update(message="扫描已取消", pid=None)
            cancelled.pop("workerStartTicks", None)
        _, stored = _write_job_unlocked(root, cancelled)
        pid = job.get("pid")
        # Windows workers observe the durable state directly. Terminating by
        # PID would bypass cleanup and can accidentally target a reused PID.
        if os.name != "nt" and pid and worker_alive(job):
            try:
                # Workers start with start_new_session=True, so pid == pgid and
                # the whole group (worker + ffmpeg children) gets the signal.
                os.killpg(int(pid), signal.SIGTERM)
            except OSError:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except OSError:
                    pass
        return stored


def delete_job(jobs_dir: Path, job_id: str, extra_paths: list[Path] | None = None) -> bool:
    """Remove the job file, its log, and any associated artifact dirs."""
    with _jobs_lock(jobs_dir, exclusive=True) as root:
        path = job_path(root, job_id)
        log_path = root / f"{job_id}.log"
        existed = path.is_file()
        if existed:
            path.unlink()
        if log_path.is_file():
            try:
                log_path.unlink()
            except OSError:
                pass
    for artifact in extra_paths or []:
        try:
            artifact = Path(artifact)
            if artifact.is_dir():
                shutil.rmtree(artifact, ignore_errors=True)
            elif artifact.is_file():
                artifact.unlink()
        except OSError:
            pass
    return existed
