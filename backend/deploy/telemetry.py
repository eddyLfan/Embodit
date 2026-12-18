"""Project robot telemetry into detached, bounded workbench snapshots."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any


CLIENT_RUNTIME_FIELDS = (
    "status", "mode", "hardwareActive", "actionShape", "observationOnly",
    "observationLatencyMs", "inferenceLatencyMs", "safetyPassed", "safetyError",
    "safetyRejections", "stepCheckMode", "stepWarnings", "updatedMonotonicNs",
    "totalFrames", "framesApplied", "commandsSent", "framesSkipped", "fps",
    "startFrame", "timingDegraded", "effectiveCommandHz", "replayDurationS",
)
REPLAY_FIELDS = (
    "status", "totalFrames", "framesApplied", "commandsSent", "framesSkipped",
    "timingDegraded", "effectiveCommandHz", "replayDurationS", "fps", "startFrame", "error",
)


def parse_adapter_status(text: str) -> dict[str, Any] | None:
    # SSH may prepend a banner. Only the final non-empty line represents the
    # current status. str.splitlines() also splits valid Unicode in JSON prompts.
    line = text.rstrip().rpartition("\n")[2]
    if not line:
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def model_io_snapshot(
    model_io: dict[str, Any] | None, *, include_images: bool
) -> dict[str, Any] | None:
    if not include_images and isinstance(model_io, dict):
        model_input = model_io.get("input")
        if isinstance(model_input, dict) and isinstance(model_input.get("cameras"), list):
            cameras = [
                {key: value for key, value in camera.items() if key != "dataUrl"}
                if isinstance(camera, dict) else camera
                for camera in model_input["cameras"]
            ]
            model_io = {**model_io, "input": {**model_input, "cameras": cameras}}
    return deepcopy(model_io)


def _copy_point(point: Any) -> Any:
    # The client emits flat numeric vectors with scalar timestamps and step
    # identifiers. Keep the generic path for adapters with nested metadata.
    if isinstance(point, dict) and isinstance(point.get("values"), list):
        values = point["values"]
        if all(type(x) in (int, float) for x in values) and all(
            key == "values" or type(value) in (int, float) for key, value in point.items()
        ):
            return {**point, "values": values.copy()}
    return deepcopy(point)


def trajectory_snapshot(
    history: dict[str, Any] | None, max_points: int | None
) -> dict[str, Any] | None:
    """Select evenly spaced points including both ends before copying any rows."""
    if history is None:
        return None
    snapshot = {}
    for key, points in history.items():
        if key not in ("state", "planned", "executed") or not isinstance(points, list):
            snapshot[key] = deepcopy(points)
            continue
        count = max(2, max_points) if max_points is not None else len(points)
        if len(points) > count:
            last = len(points) - 1
            snapshot[key] = [
                _copy_point(points[round(index * last / (count - 1))]) for index in range(count)
            ]
        else:
            snapshot[key] = [_copy_point(point) for point in points]
    return snapshot
