"""Streaming automatic QC scan pipeline."""

from __future__ import annotations

import os
import sqlite3
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from itertools import islice
from pathlib import Path
from threading import Event, local
from typing import Any, Callable

from datasets.registry import open_dataset
from qc.config import config_hash, merge_config
from qc.detectors import BUILTIN_DETECTORS
from qc.detectors.base import EpisodeContext, ScanCancelled
from qc.fingerprint import dataset_fingerprint, dataset_id
from qc.schema import DetectorOutcome, Finding
from qc.scoring import score_episode
from qc.store import (
    complete_scan,
    initialize_report,
    now_iso,
    report_connection,
    reuse_scan_results,
    update_scan,
    upsert_detector_run,
    write_episode,
)

ProgressCallback = Callable[[dict[str, Any]], None]
ControlCallback = Callable[[], bool]


def _reuse_cached_report(report_path: Path) -> str | None:
    """Prefer the latest compatible report. Corrupt or expired reports are cache misses."""
    candidates = []
    for path in report_path.parent.glob("*.qc.sqlite3"):
        if path == report_path:
            continue
        try:
            candidates.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    versions = {detector.detector_id: detector.version for detector in BUILTIN_DETECTORS}
    for _, candidate in sorted(candidates, reverse=True):
        try:
            source_id = reuse_scan_results(report_path, candidate, versions)
        except (OSError, sqlite3.Error):
            continue
        if source_id is not None:
            return source_id
    return None


def _analyze_episode(
    adapter: Any,
    view: Any,
    episode: Any,
    merged: dict[str, Any],
    enabled_detectors: list[Any],
    cancelled: ControlCallback | None,
    paused: ControlCallback | None,
) -> dict[str, Any]:
    """Analyze one episode without touching SQLite (safe for worker threads)."""
    _cooperative_wait(cancelled, paused)
    signals: dict[str, Any] = {}
    initial_findings: list[Finding] = []
    try:
        signals = adapter.get_timeseries(episode.episode_index)
    except Exception as error:  # noqa: BLE001
        signal_read_error = f"{type(error).__name__}: {error}"
        initial_findings.append(
            Finding(
                episode_index=episode.episode_index,
                issue_code="integrity/signal_read_error",
                category="integrity",
                severity="fatal",
                detector_id="signal_integrity",
                explanation=f"无法读取 action/state：{signal_read_error}",
                metrics={"error": signal_read_error},
                suggested_decision="quarantine",
                hard_invalid=True,
            )
        )
    context = EpisodeContext(
        adapter=adapter,
        view=view,
        episode=episode,
        signals=signals,
        config=merged,
        cancelled=cancelled,
    )
    outcomes: list[DetectorOutcome] = []
    for detector in enabled_detectors:
        _cooperative_wait(cancelled, paused)
        try:
            outcome = detector.run(context)
        except ScanCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            outcome = DetectorOutcome(
                detector_id=detector.detector_id,
                version=detector.version,
                status="failed",
                skip_reason=f"{type(error).__name__}: {error}",
                coverage_weight=detector.coverage_weight,
            )
        outcomes.append(outcome)

    finding_rows = [item.to_dict() for item in initial_findings]
    detector_rows = []
    for outcome in outcomes:
        finding_rows.extend(item.to_dict() for item in outcome.findings)
        detector_rows.append(
            {
                "detectorId": outcome.detector_id,
                "version": outcome.version,
                "status": outcome.status,
                "skipReason": outcome.skip_reason,
                "coverageWeight": outcome.coverage_weight,
                "applicable": True,
            }
        )
    return {
        "episode": episode,
        "findings": finding_rows,
        "detectors": detector_rows,
        "score": score_episode(episode.duration, finding_rows, detector_rows, merged),
        "taskText": " · ".join(str(item) for item in episode.tasks if item),
    }


def run_scan(
    dataset: Path,
    report_path: Path,
    *,
    scan_id: str,
    config: dict[str, Any] | None = None,
    use_cache: bool = True,
    progress: ProgressCallback | None = None,
    cancelled: ControlCallback | None = None,
    paused: ControlCallback | None = None,
) -> dict[str, Any]:
    dataset = dataset.expanduser().resolve()
    merged = merge_config(config)
    configuration_hash = config_hash(merged)
    adapter = open_dataset(dataset)
    view = adapter.inspect()
    fingerprint = dataset_fingerprint(dataset, view)
    _cooperative_wait(cancelled, paused)
    can_reuse = use_cache and not report_path.exists()
    initialize_report(
        report_path,
        {
            "scanId": scan_id,
            "datasetPath": str(dataset),
            "datasetFormat": view.format_id,
            "datasetId": dataset_id(dataset),
            "datasetFingerprint": fingerprint,
            "config": merged,
            "configHash": configuration_hash,
            "status": "running",
            "phase": "episodes",
            "startedAt": now_iso(),
            "totalEpisodes": len(view.episodes),
            "message": "正在扫描 episode",
        },
    )
    if can_reuse:
        source_scan_id = _reuse_cached_report(report_path)
        if source_scan_id is not None:
            return {
                "scanId": scan_id,
                "sourceScanId": source_scan_id,
                "reportPath": str(report_path),
                "cached": True,
                "totalEpisodes": len(view.episodes),
            }
    enabled_detectors = []
    for detector in BUILTIN_DETECTORS:
        detector_config = merged["detectors"].get(detector.config_key, {})
        enabled = bool(detector_config.get("enabled", True))
        upsert_detector_run(
            report_path,
            {
                "detectorId": detector.detector_id,
                "version": detector.version,
                "enabled": enabled,
                "applicable": True,
                "status": "running" if enabled else "disabled",
                "coverageWeight": detector.coverage_weight,
                "config": detector_config,
            },
        )
        if enabled:
            enabled_detectors.append(detector)

    runtime = merged.get("runtime", {})
    requested_episode_workers = int(runtime.get("episodeWorkers", 1))
    requested_camera_workers = int(runtime.get("cameraWorkers", 1))
    cpu_budget = max(1, int(os.cpu_count() or 1))
    maximum_cameras = max((len(episode.cameras) for episode in view.episodes), default=1)
    camera_workers = min(maximum_cameras, max(1, requested_camera_workers), cpu_budget)
    episode_workers = min(
        max(1, len(view.episodes)),
        max(1, requested_episode_workers),
        max(1, cpu_budget // max(1, camera_workers)),
    )
    # Preserve the requested config/hash while ensuring nested episode × camera
    # concurrency never exceeds the detected CPU budget.
    runtime["activeCameraWorkers"] = camera_workers
    worker_state = local()

    def adapter_for_thread() -> Any:
        if episode_workers == 1:
            return adapter
        if not hasattr(worker_state, "adapter"):
            worker_state.adapter = open_dataset(dataset)
        return worker_state.adapter

    stopped = Event()

    def analysis_cancelled() -> bool:
        return stopped.is_set() or bool(cancelled and cancelled())

    def analyze(episode: Any) -> dict[str, Any]:
        return _analyze_episode(
            adapter_for_thread(), view, episode, merged, enabled_detectors, analysis_cancelled, paused
        )

    def analyzed_results():
        if episode_workers == 1:
            for episode in view.episodes:
                yield analyze(episode)
            return
        # A Future retains its result. Keep only two waves of work queued so
        # large scans release completed episode payloads as SQLite consumes them.
        episodes = iter(view.episodes)
        with ThreadPoolExecutor(max_workers=episode_workers, thread_name_prefix="qc-episode") as executor:
            pending = {executor.submit(analyze, ep) for ep in islice(episodes, 2 * episode_workers)}
            try:
                while pending:
                    ready, pending = wait(pending, return_when=FIRST_COMPLETED)
                    while ready:
                        yield ready.pop().result()
                        episode = next(episodes, None)
                        if episode is not None:
                            pending.add(executor.submit(analyze, episode))
            finally:
                # Unblock paused analyzers if the writer or another thread failed.
                stopped.set()
                for future in pending:
                    future.cancel()

    total_episodes = len(view.episodes)
    started_monotonic = time.monotonic()
    try:
        if progress:
            progress(
                {
                    "current": 0,
                    "total": total_episodes,
                    "progress": 0.0,
                    "message": f"并行扫描：{episode_workers} episode × {camera_workers} camera workers",
                    "reportPath": str(report_path),
                    "episodeWorkers": episode_workers,
                    "cameraWorkers": camera_workers,
                }
            )
        delay = max(0.0, float(runtime.get("sleepBetweenEpisodes", 0.0)))
        with report_connection(report_path) as db, closing(analyzed_results()) as results:
            for ordinal, result in enumerate(results, start=1):
                _cooperative_wait(cancelled, paused)
                episode = result["episode"]
                write_episode(
                    db,
                    {
                        "episodeIndex": episode.episode_index,
                        "taskText": result["taskText"],
                        "duration": episode.duration,
                        "frameCount": episode.length,
                        **result["score"],
                    },
                    result["findings"],
                    result["detectors"],
                    processed_episodes=ordinal,
                )
                if progress:
                    elapsed = time.monotonic() - started_monotonic
                    eta = elapsed / ordinal * (total_episodes - ordinal)
                    progress(
                        {
                            "current": ordinal,
                            "total": total_episodes,
                            "progress": ordinal / total_episodes,
                            "message": f"Episode {episode.episode_index} 扫描完成 · ETA {int(eta)}s",
                            "reportPath": str(report_path),
                            "elapsedSeconds": round(elapsed, 3),
                            "etaSeconds": round(eta, 3),
                            "episodeWorkers": episode_workers,
                            "cameraWorkers": camera_workers,
                        }
                    )
                if delay:
                    deadline = time.monotonic() + delay
                    while (remaining := deadline - time.monotonic()) > 0:
                        _cooperative_wait(cancelled, paused)
                        time.sleep(min(0.25, remaining))
            _cooperative_wait(cancelled, paused)
            complete_scan(db)
    except ScanCancelled:
        update_scan(
            report_path,
            status="cancelled",
            completedAt=now_iso(),
            message="扫描已取消，已保留部分报告",
        )
        raise
    except Exception as error:
        update_scan(
            report_path,
            status="failed",
            completedAt=now_iso(),
            message=f"{type(error).__name__}: {error}",
            error=f"{type(error).__name__}: {error}",
        )
        raise

    return {
        "scanId": scan_id,
        "reportPath": str(report_path),
        "cached": False,
        "totalEpisodes": len(view.episodes),
        "datasetFingerprint": fingerprint,
        "configHash": configuration_hash,
        "episodeWorkers": episode_workers,
        "cameraWorkers": camera_workers,
    }


def _cooperative_wait(cancelled: ControlCallback | None, paused: ControlCallback | None) -> None:
    while paused and paused():
        if cancelled and cancelled():
            raise ScanCancelled("QC 扫描已取消")
        time.sleep(0.25)
    if cancelled and cancelled():
        raise ScanCancelled("QC 扫描已取消")
