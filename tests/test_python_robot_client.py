import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import deploy.assets.python_robot_client as python_robot_client

from deploy.assets.python_robot_client import (
    align_async_action_chunk,
    expand_synthetic,
    hold_action_chunk,
    model_io_snapshot,
    move_to_pose,
    resolve_action_constraints,
    replay_actions,
    resolve_action_scheduler,
    resolve_runtime_action_scheduler,
    resolve_adapter,
    start_async_inference,
    StatusWriter,
    TrajectoryHistory,
    transport_safe,
    validate_action,
)


ASSET_PATH = Path(__file__).resolve().parents[1] / "backend" / "deploy" / "assets" / "python_robot_client.py"


# These tests execute the managed Linux agent itself. The Windows
# workbench controls that process remotely and never replaces its watchdog.
requires_robot_runtime = pytest.mark.skipif(
    not hasattr(signal, "setitimer"), reason="Managed robot runtime requires POSIX interval timers"
)


def action_config():
    return {
        "width": 3,
        "horizon": 2,
        "baseline_observation": "state",
        "minimum": [-2.0, -2.0, 0.0],
        "maximum": [2.0, 2.0, 100.0],
        "max_step": [0.2, 0.2, 20.0],
    }


def test_action_constraints_prefer_connected_robot_absolute_limits() -> None:
    class Adapter:
        @staticmethod
        def get_action_limits():
            return {
                "minimum": [-3.0, -1.0, 0.0],
                "maximum": [3.0, 1.0, 100.0],
            }

    effective, metadata = resolve_action_constraints(action_config(), Adapter())
    assert effective["minimum"] == [-3.0, -1.0, 0.0]
    assert effective["maximum"] == [3.0, 1.0, 100.0]
    assert effective["max_step"] == [0.2, 0.2, 20.0]
    assert metadata["source"] == "adapter"


def test_action_constraints_reject_invalid_adapter_dimensions() -> None:
    class Adapter:
        @staticmethod
        def get_action_limits():
            return {"minimum": [-1.0], "maximum": [1.0]}

    with pytest.raises(ValueError, match="3 维"):
        resolve_action_constraints(action_config(), Adapter())


def test_trajectory_history_omits_stale_async_action_prefix() -> None:
    history = TrajectoryHistory({"telemetry": {"history_seconds": 20}}, 10)
    history.record_inference(
        {
            "capturedMonotonicNs": time.monotonic_ns(),
            "input": {},
            "output": {
                "action": {
                    "names": ["joint"],
                    "units": ["rad"],
                    "chunk": [[0.0], [0.1], [0.2], [0.3]],
                    "skippedPrefixSteps": 2,
                }
            },
        }
    )
    planned = history.snapshot()["planned"]
    assert [item["values"] for item in planned] == [[0.2], [0.3]]
    assert [item["step"] for item in planned] == [2, 3]


def test_synthetic_observations_expand_without_robot_dependencies() -> None:
    image = expand_synthetic({"$synthetic": "image", "width": 4, "height": 3, "channels": 3})
    vector = expand_synthetic({"$synthetic": "vector", "length": 3, "value": 1.5})
    assert image["encoding"] == "rgb8"
    assert len(base64.b64decode(image["$binary"])) == 4 * 3 * 3
    assert vector == [1.5, 1.5, 1.5]


def test_transport_safe_promotes_binary_data_to_protocol_field() -> None:
    value = transport_safe({"encoding": "jpeg", "data": b"jpeg-bytes"})
    assert value["encoding"] == "jpeg"
    assert base64.b64decode(value["$binary"]) == b"jpeg-bytes"
    assert "data" not in value


def test_resolve_adapter_prioritizes_configured_vendor_module_paths(tmp_path) -> None:
    shadow = tmp_path / "shadow"
    vendor = tmp_path / "vendor"
    source = tmp_path / "source"
    (shadow / "core").mkdir(parents=True)
    (vendor / "core" / "astribot_api").mkdir(parents=True)
    source.mkdir()
    (shadow / "core" / "__init__.py").write_text("", encoding="utf-8")
    (vendor / "core" / "__init__.py").write_text("", encoding="utf-8")
    (vendor / "core" / "astribot_api" / "__init__.py").write_text("VALUE = 'vendor'\n", encoding="utf-8")
    (source / "path_adapter.py").write_text(
        "from core.astribot_api import VALUE\n"
        "class Adapter:\n"
        "    def __init__(self, config): self.value = VALUE\n"
        "    def observe(self): return {}\n"
        "    def apply_action(self, row): pass\n",
        encoding="utf-8",
    )
    original_path = list(sys.path)
    sys.path.insert(0, str(shadow))
    try:
        adapter = resolve_adapter(
            {
                "entrypoint": "path_adapter:Adapter",
                "source_path": str(source),
                "module_search_paths": [str(vendor)],
            }
        )
        assert adapter.value == "vendor"
    finally:
        sys.path[:] = original_path
        for name in ("path_adapter", "core.astribot_api", "core"):
            sys.modules.pop(name, None)


def test_model_io_snapshot_contains_only_model_inputs_and_outputs() -> None:
    observations = {
        "camera": expand_synthetic({"$synthetic": "image", "width": 4, "height": 3, "channels": 3}),
        "state": [0.1, -0.2, 30.0],
        "prompt": "pick object",
        "not_exposed": {"temperature": 42},
    }
    config = {
        "action": action_config(),
        "telemetry": {
            "cameras": [{"key": "camera", "label": "Main camera"}],
            "state": {"key": "state", "names": ["j1", "j2", "gripper"], "units": ["rad", "rad", "%"]},
            "action": {"names": ["j1", "j2", "gripper"], "units": ["rad", "rad", "%"]},
        },
    }
    value = model_io_snapshot(observations, [[0.1, 0.0, 10.0], [0.2, 0.1, 20.0]], 12.5, config)
    assert value["input"]["cameras"][0]["dataUrl"].startswith("data:image/bmp;base64,")
    assert value["input"]["state"]["names"] == ["j1", "j2", "gripper"]
    assert value["input"]["state"]["values"] == [0.1, -0.2, 30.0]
    assert value["input"]["prompt"] == "pick object"
    assert "not_exposed" not in json.dumps(value)
    assert value["output"]["action"]["chunk"] == [[0.1, 0.0, 10.0], [0.2, 0.1, 20.0]]
    assert value["output"]["inferenceLatencyMs"] == 12.5


def test_fault_status_keeps_the_last_model_io_for_diagnosis(tmp_path) -> None:
    path = tmp_path / "status.json"
    writer = StatusWriter(str(path))
    model_io = {"input": {"state": {"values": [0.0]}}, "output": {"action": {"chunk": [[9.0]]}}}
    writer.remember_model_io(model_io)
    writer.write("fault", error="action exceeds max_step")
    status = json.loads(path.read_text(encoding="utf-8"))
    assert status["modelIo"] == model_io


def test_generic_action_validation_enforces_shape_limits_and_steps() -> None:
    config = action_config()
    result = validate_action([[0.1, 0.0, 10], [0.2, 0.1, 20]], config, [0.0, 0.0, 0.0])
    assert result == [[0.1, 0.0, 10.0], [0.2, 0.1, 20.0]]

    with pytest.raises(ValueError, match="horizon"):
        validate_action([[0.1, 0.0, 10]], config, [0.0, 0.0, 0.0])
    with pytest.raises(ValueError, match="max_step"):
        validate_action([[0.3, 0.0, 10], [0.3, 0.0, 10]], config, [0.0, 0.0, 0.0])
    with pytest.raises(ValueError, match="绝对限位"):
        validate_action([[0.1, 0.0, 101], [0.1, 0.0, 100]], config, [0.0, 0.0, 100.0])


def test_initial_target_limit_is_distinct_from_following_action_steps() -> None:
    config = action_config()
    config["initial_max_step"] = [1.0, 1.0, 100.0]
    result = validate_action([[0.8, 0.0, 10], [0.9, 0.0, 20]], config, [0.0, 0.0, 0.0])
    assert result[0][0] == 0.8
    with pytest.raises(ValueError, match="max_step"):
        validate_action([[0.8, 0.0, 10], [1.1, 0.0, 20]], config, [0.0, 0.0, 0.0])


def test_hold_chunk_accepts_measured_state_outside_model_output_envelope() -> None:
    config = action_config()
    assert hold_action_chunk(config, [2.5, 0.0, -0.1]) == [
        [2.5, 0.0, -0.1],
        [2.5, 0.0, -0.1],
    ]


def test_action_validation_clamps_only_numerical_noise_at_a_limit() -> None:
    config = action_config()
    lower_result = validate_action(
        [[0.0, 0.0, -1e-8], [0.0, 0.0, 0.0]],
        config,
        [0.0, 0.0, 0.0],
    )
    upper_result = validate_action(
        [[0.0, 0.0, 100.00000001], [0.0, 0.0, 100.0]],
        config,
        [0.0, 0.0, 100.0],
    )
    assert lower_result == [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    assert upper_result == [[0.0, 0.0, 100.0], [0.0, 0.0, 100.0]]

    with pytest.raises(ValueError, match="绝对限位"):
        validate_action([[0.0, 0.0, -1e-4], [0.0, 0.0, 0.0]], config, [0.0, 0.0, 0.0])


def test_action_validation_supports_per_dimension_tolerance() -> None:
    config = action_config()
    config["numerical_tolerance"] = [1e-6, 1e-6, 0.5]
    lower_result = validate_action(
        [[0.0, 0.0, -0.24], [0.0, 0.0, 0.0]],
        config,
        [0.0, 0.0, 0.0],
    )
    upper_result = validate_action(
        [[0.0, 0.0, 100.2], [0.0, 0.0, 100.0]],
        config,
        [0.0, 0.0, 100.0],
    )
    assert lower_result == [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    assert upper_result == [[0.0, 0.0, 100.0], [0.0, 0.0, 100.0]]

    config["numerical_tolerance"] = [1e-6, 1e-6, 0.1]
    with pytest.raises(ValueError, match="绝对限位"):
        validate_action([[0.0, 0.0, -0.24], [0.0, 0.0, 0.0]], config, [0.0, 0.0, 0.0])


@pytest.mark.parametrize("initial_step", [None, 0.2, 0.05])
@requires_robot_runtime
def test_recorded_pose_uses_generic_adapter_and_respects_step_limits(tmp_path, initial_step, monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "pose_adapter", raising=False)
    module_path = tmp_path / "pose_adapter.py"
    module_path.write_text(
        "APPLIED = []\n"
        "class Adapter:\n"
        "    def __init__(self, config): self.config = config\n"
        "    def start(self): pass\n"
        "    def observe(self): return {'state': [0.0, 0.0, 0.0]}\n"
        "    def apply_action(self, row): APPLIED.append(list(row))\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    config = {
        "adapter": {
            "entrypoint": "pose_adapter:Adapter",
            "source_path": str(tmp_path),
        },
        "action": action_config(),
        "control": {"rate_hz": 20, "watchdog_timeout_s": 1},
    }
    config["action"]["numerical_tolerance"] = [1e-6, 1e-6, 0.5]
    if initial_step is not None:
        config["action"]["initial_max_step"] = [initial_step, initial_step, 20.0]
    result = move_to_pose(config, {"values": [0.5, -0.3, -0.2], "duration_s": 0.1})
    module = sys.modules["pose_adapter"]
    assert result["values"] == [0.5, -0.3, 0.0]
    assert abs(module.APPLIED[0][0]) <= (initial_step or 0.2) + 1e-9
    assert len(module.APPLIED) >= 3
    assert module.APPLIED[-1] == [0.5, -0.3, 0.0]
    assert all(
        abs(current[index] - previous[index]) <= config["action"]["max_step"][index] + 1e-9
        for previous, current in zip([[0.0, 0.0, 0.0], *module.APPLIED], module.APPLIED)
        for index in range(3)
    )


@pytest.mark.parametrize("initial_step", [None, 0.2, 0.05])
@requires_robot_runtime
def test_hardware_replay_uses_generic_adapter_and_recorded_fps(tmp_path, initial_step, monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "replay_adapter", raising=False)
    module_path = tmp_path / "replay_adapter.py"
    module_path.write_text(
        "APPLIED = []\n"
        "class Adapter:\n"
        "    def __init__(self, config): pass\n"
        "    def start(self): pass\n"
        "    def observe(self): return {'state': [0.0, 0.0, 0.0]}\n"
        "    def apply_action(self, row): APPLIED.append(list(row))\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    status_path = tmp_path / "replay-status.json"
    config = {
        "adapter": {
            "entrypoint": "replay_adapter:Adapter",
            "source_path": str(tmp_path),
        },
        "action": action_config(),
        "control": {"rate_hz": 20, "watchdog_timeout_s": 1},
        "status_path": str(status_path),
    }
    if initial_step is not None:
        config["action"]["initial_max_step"] = [initial_step, initial_step, 20.0]
    actions = [[0.7, -0.7, 10.0], [0.9, -0.9, 30.0]]

    result = replay_actions(
        config,
        {"actions": actions, "fps": 10, "move_to_start_duration_s": 0.01},
    )

    module = sys.modules["replay_adapter"]
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert result["status"] == "finished"
    assert result["framesApplied"] == 2
    assert module.APPLIED[-2:] == actions
    assert abs(module.APPLIED[0][0]) <= (initial_step or 0.2) + 1e-9
    assert status["status"] == "finished"
    assert status["framesApplied"] == 2


@requires_robot_runtime
def test_hardware_replay_delivers_every_frame_when_adapter_is_slower(tmp_path) -> None:
    module_path = tmp_path / "slow_replay_adapter.py"
    module_path.write_text(
        "import time\n"
        "APPLIED = []\n"
        "class Adapter:\n"
        "    def __init__(self, config): pass\n"
        "    def start(self): pass\n"
        "    def observe(self): return {'state': [0.0, 0.0, 0.0]}\n"
        "    def apply_action(self, row):\n"
        "        APPLIED.append(list(row))\n"
        "        time.sleep(0.04)\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    status_path = tmp_path / "slow-replay-status.json"
    config = {
        "adapter": {
            "entrypoint": "slow_replay_adapter:Adapter",
            "source_path": str(tmp_path),
        },
        "action": action_config(),
        "control": {"rate_hz": 50, "watchdog_timeout_s": 1},
        "status_path": str(status_path),
    }
    actions = [
        [index * 0.02, -index * 0.02, float(index)]
        for index in range(20)
    ]

    result = replay_actions(
        config,
        {"actions": actions, "fps": 50, "move_to_start_duration_s": 0.01},
    )

    module = sys.modules["slow_replay_adapter"]
    assert result["status"] == "finished"
    assert result["framesApplied"] == len(actions)
    assert result["commandsSent"] == len(actions)
    assert result["framesSkipped"] == 0
    assert result["timingDegraded"] is True
    assert result["replayDurationS"] >= 0.75
    assert module.APPLIED[-len(actions):] == actions

@requires_robot_runtime
def test_recorded_pose_holds_final_target_until_feedback_is_within_robot_tolerance(tmp_path) -> None:
    module_path = tmp_path / "feedback_pose_adapter.py"
    module_path.write_text(
        "class Adapter:\n"
        "    def __init__(self, config): self.current = [0.0, 0.0, 0.0]; self.target = None\n"
        "    def start(self): pass\n"
        "    def observe(self):\n"
        "        if self.target is not None:\n"
        "            self.current = [a + (b - a) * 0.6 for a, b in zip(self.current, self.target)]\n"
        "        return {'state': list(self.current)}\n"
        "    def apply_action(self, row): self.target = list(row)\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    config = {
        "adapter": {"entrypoint": "feedback_pose_adapter:Adapter", "source_path": str(tmp_path)},
        "action": action_config(),
        "control": {
            "rate_hz": 100,
            "watchdog_timeout_s": 1,
            "pose_return": {
                "tolerance": [0.01, 0.01, 0.5],
                "final_hold_s": 0,
                "settle_timeout_s": 1,
                "sample_interval_s": 0.001,
                "stable_samples": 2,
            },
        },
    }

    result = move_to_pose(config, {"values": [0.5, -0.3, 10.0], "duration_s": 0.01})

    assert result["verified"] is True
    assert result["maxError"] <= 0.5
    assert all(
        error <= tolerance
        for error, tolerance in zip(result["errors"], config["control"]["pose_return"]["tolerance"])
    )


@requires_robot_runtime
def test_recorded_pose_reports_failure_when_feedback_never_reaches_target(tmp_path) -> None:
    module_path = tmp_path / "stuck_pose_adapter.py"
    module_path.write_text(
        "class Adapter:\n"
        "    def __init__(self, config): pass\n"
        "    def start(self): pass\n"
        "    def observe(self): return {'state': [0.0, 0.0, 0.0]}\n"
        "    def apply_action(self, row): pass\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    config = {
        "adapter": {"entrypoint": "stuck_pose_adapter:Adapter", "source_path": str(tmp_path)},
        "action": action_config(),
        "control": {
            "rate_hz": 100,
            "watchdog_timeout_s": 1,
            "pose_return": {
                "tolerance": [0.01, 0.01, 0.5],
                "final_hold_s": 0,
                "settle_timeout_s": 0.01,
                "sample_interval_s": 0.001,
                "stable_samples": 1,
            },
        },
        "telemetry": {"action": {"names": ["joint_a", "joint_b", "gripper"]}},
    }

    with pytest.raises(RuntimeError, match="回位未达到配置精度：joint_a"):
        move_to_pose(config, {"values": [0.5, 0.0, 0.0], "duration_s": 0.01})


def test_action_scheduler_supports_sync_and_configurable_async_prefetch() -> None:
    assert resolve_action_scheduler({}, 50) == {
        "mode": "synchronous",
        "outputSteps": 50,
        "actionSteps": 50,
        "requestAfterSteps": None,
        "prefetchPolicy": None,
        "latencyMarginMs": None,
    }
    assert resolve_action_scheduler(
        {
            "inference_mode": "asynchronous",
            "action_steps": 50,
            "asynchronous": {"request_after_steps": 30},
        },
        50,
    ) == {
        "mode": "asynchronous",
        "outputSteps": 50,
        "actionSteps": 50,
        "requestAfterSteps": 30,
        "prefetchPolicy": "fixed",
        "latencyMarginMs": 30.0,
    }
    assert resolve_action_scheduler(
        {
            "inference_mode": "asynchronous",
            "action_steps": 50,
            "asynchronous": {"request_after_steps": "auto", "latency_margin_ms": 30},
        },
        50,
        inference_latency_ms=160,
        rate_hz=50,
    )["requestAfterSteps"] == 40
    with pytest.raises(ValueError, match="action_steps-1"):
        resolve_action_scheduler(
            {
                "inference_mode": "asynchronous",
                "action_steps": 50,
                "asynchronous": {"request_after_steps": 50},
            },
            50,
        )


def test_async_action_alignment_drops_rows_that_expired_during_inference() -> None:
    actions = [[float(index)] for index in range(6)]
    assert align_async_action_chunk(actions, elapsed_steps=2, maximum_steps=6) == [
        [2.0],
        [3.0],
        [4.0],
        [5.0],
    ]
    with pytest.raises(RuntimeError, match="整段动作已过期"):
        align_async_action_chunk(actions, elapsed_steps=6, maximum_steps=6)


def test_runtime_scheduler_replans_early_for_the_fresh_action_suffix() -> None:
    scheduler = resolve_runtime_action_scheduler(
        {
            "inference_mode": "asynchronous",
            "action_steps": 50,
            "asynchronous": {"request_after_steps": "auto", "latency_margin_ms": 30},
        },
        50,
        available_steps=45,
        skipped_steps=5,
        inference_latency_ms=160,
        rate_hz=30,
    )
    assert scheduler["outputSteps"] == 50
    assert scheduler["configuredActionSteps"] == 50
    assert scheduler["actionSteps"] == 45
    assert scheduler["requestAfterSteps"] == 39
    assert scheduler["skippedPrefixSteps"] == 5


class ModelHandler(BaseHTTPRequestHandler):
    actions = [[0.1, 0.0, 10.0], [0.2, 0.1, 20.0]]

    def log_message(self, *_args):
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        request = json.loads(self.rfile.read(length))
        assert "observations" in request
        payload = json.dumps({"action": {"values": self.actions}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class PrefetchModelHandler(ModelHandler):
    actions = [
        [0.02, 0.0, 1.0],
        [0.04, 0.0, 2.0],
        [0.06, 0.0, 3.0],
        [0.08, 0.0, 4.0],
        [0.10, 0.0, 5.0],
    ]
    request_times = []

    def do_POST(self):  # noqa: N802
        type(self).request_times.append(time.monotonic())
        time.sleep(0.03)
        super().do_POST()


class SafetyRejectingModelHandler(ModelHandler):
    requests = 0

    def do_POST(self):  # noqa: N802
        type(self).requests += 1
        self.actions = (
            ModelHandler.actions
            if type(self).requests == 1
            else [[0.1, 0.0, 101.0], [0.1, 0.0, 100.0]]
        )
        super().do_POST()


def runtime_config(tmp_path, endpoint):
    return {
        "status_path": str(tmp_path / "status.json"),
        "default_prompt": "test task",
        "adapter": {"entrypoint": "missing_vendor_module:Adapter"},
        "dry_run_observations": {
            "state": {"$synthetic": "vector", "length": 3},
            "camera": {"$synthetic": "image", "width": 4, "height": 3},
        },
        "action": action_config() | {"baseline_observation": "state"},
        "control": {"rate_hz": 100, "max_episode_steps": 2, "watchdog_timeout_s": 1},
        "model": {"endpoint": endpoint, "timeout_s": 5},
    }


def wait_status(path, expected, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("status") == expected:
                return value
            if value.get("status") == "fault":
                raise AssertionError(value)
        time.sleep(0.02)
    raise TimeoutError(f"status did not become {expected}")


@pytest.fixture
def model_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture
def prefetch_model_server():
    PrefetchModelHandler.request_times = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), PrefetchModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture
def safety_rejecting_model_server():
    SafetyRejectingModelHandler.requests = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), SafetyRejectingModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@requires_robot_runtime
def test_dry_run_completes_inference_without_importing_vendor_adapter(tmp_path, model_server) -> None:
    config = runtime_config(tmp_path, model_server)
    config_path = tmp_path / "client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "dry_run"}
    process = subprocess.Popen([sys.executable, str(ASSET_PATH), "--config", str(config_path)], env=environment)
    try:
        status = wait_status(tmp_path / "status.json", "ready")
        assert status["hardwareActive"] is False
        assert status["actionShape"] == [2, 3]
        assert status["modelIo"]["input"]["state"]["values"] == [0.0, 0.0, 0.0]
        assert status["modelIo"]["output"]["action"]["chunk"] == ModelHandler.actions
        assert process.poll() is None
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0


@requires_robot_runtime
def test_observe_mode_streams_preview_without_model_or_actions(tmp_path) -> None:
    events_path = tmp_path / "observe-events.jsonl"
    module_path = tmp_path / "observe_adapter.py"
    module_path.write_text(
        """
import json
class Adapter:
    def __init__(self, config): self.path = config['path']; self.samples = 0
    def record(self, value):
        with open(self.path, 'a') as handle: handle.write(json.dumps(value) + '\\n')
    def start_observation(self): self.record('start_observation')
    def observe(self):
        self.samples += 1
        self.record({'observe': self.samples})
        return {'state': [0.1, 0.2, 0.3], 'camera': [[[0, 0, 0]]]}
    def apply_action(self, row): self.record({'apply_action': row})
    def stop_observation(self): self.record('stop_observation')
    def start(self): self.record('start')
    def stop(self): self.record('stop')
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, "http://127.0.0.1:1")
    config["preview_status_path"] = str(tmp_path / "preview.json")
    config["adapter"] = {
        "entrypoint": "observe_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(events_path)},
    }
    config["telemetry"] = {
        "preview_rate_hz": 20,
        "cameras": [{"key": "camera", "label": "Main camera"}],
        "state": {"key": "state", "names": ["a", "b", "c"]},
    }
    config_path = tmp_path / "observe-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, str(ASSET_PATH), "--config", str(config_path)],
        env={**os.environ, "EMBODIT_DEPLOYMENT_MODE": "observe"},
    )
    try:
        status = wait_status(tmp_path / "status.json", "ready")
        deadline = time.monotonic() + 5
        preview = None
        while time.monotonic() < deadline:
            if (tmp_path / "preview.json").exists():
                preview = json.loads((tmp_path / "preview.json").read_text(encoding="utf-8"))
                if preview.get("state", {}).get("values") == [0.1, 0.2, 0.3]:
                    break
            time.sleep(0.02)
        assert status["mode"] == "observe"
        assert status["observationOnly"] is True
        assert status["hardwareActive"] is False
        assert preview is not None
        assert preview["state"]["values"] == [0.1, 0.2, 0.3]
        assert process.poll() is None
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0

    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert events[0] == "start_observation"
    assert not any(isinstance(event, dict) and "apply_action" in event for event in events)
    assert "start" not in events
    assert "stop" not in events
    assert events[-1] == "stop_observation"


@requires_robot_runtime
def test_adapter_dry_run_streams_real_observations_without_applying_actions(tmp_path, model_server) -> None:
    events_path = tmp_path / "events.jsonl"
    module_path = tmp_path / "observing_adapter.py"
    module_path.write_text(
        """
import json
class Adapter:
    def __init__(self, config): self.path = config['path']; self.samples = 0
    def record(self, value):
        with open(self.path, 'a') as handle: handle.write(json.dumps(value) + '\\n')
    def start_observation(self): self.record('start_observation')
    def observe(self):
        self.samples += 1
        self.record({'observe': self.samples})
        return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row): self.record({'apply_action': row})
    def stop_observation(self): self.record('stop_observation')
    def start(self): self.record('start')
    def stop(self): self.record('stop')
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, model_server)
    config["dry_run_observation_source"] = "adapter"
    config.pop("dry_run_observations")
    config["adapter"] = {
        "entrypoint": "observing_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(events_path)},
    }
    config["control"]["dry_run_rate_hz"] = 100
    config_path = tmp_path / "client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "dry_run"}
    process = subprocess.Popen([sys.executable, str(ASSET_PATH), "--config", str(config_path)], env=environment)
    try:
        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            if (tmp_path / "status.json").exists():
                status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
                if status.get("samples", 0) >= 2:
                    break
            time.sleep(0.02)
        assert status is not None and status.get("samples", 0) >= 2
        assert status["hardwareActive"] is False
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0

    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert events[0] == "start_observation"
    assert sum(isinstance(event, dict) and "observe" in event for event in events) >= 2
    assert not any(isinstance(event, dict) and "apply_action" in event for event in events)
    assert "start" not in events
    assert "stop" not in events
    assert events[-1] == "stop_observation"


@requires_robot_runtime
def test_adapter_dry_run_keeps_streaming_after_action_safety_rejection(
    tmp_path, safety_rejecting_model_server
) -> None:
    module_path = tmp_path / "safety_observer.py"
    module_path.write_text(
        """
class Adapter:
    def __init__(self, config): pass
    def start_observation(self): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row): raise AssertionError('Dry Run applied an action')
    def stop_observation(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, safety_rejecting_model_server)
    config["dry_run_observation_source"] = "adapter"
    config.pop("dry_run_observations")
    config["adapter"] = {
        "entrypoint": "safety_observer:Adapter",
        "source_path": str(tmp_path),
    }
    config["control"]["dry_run_rate_hz"] = 100
    config_path = tmp_path / "safety-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "dry_run"}
    process = subprocess.Popen([sys.executable, str(ASSET_PATH), "--config", str(config_path)], env=environment)
    try:
        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            if (tmp_path / "status.json").exists():
                status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
                if status.get("samples", 0) >= 2 and status.get("safetyPassed") is False:
                    break
            time.sleep(0.02)
        assert status is not None
        assert status["status"] == "ready"
        assert status["safetyPassed"] is False
        assert status["safetyRejections"] >= 1
        assert "101" in status["safetyError"]
        assert process.poll() is None
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0


@requires_robot_runtime
def test_live_runtime_uses_only_the_generic_adapter_contract(tmp_path, model_server) -> None:
    applied_path = tmp_path / "applied.jsonl"
    module_path = tmp_path / "fake_adapter.py"
    module_path.write_text(
        """
import json
class Adapter:
    def __init__(self, config): self.path = config['path']
    def start(self): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row):
        with open(self.path, 'a') as handle: handle.write(json.dumps(row) + '\\n')
    def stop(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, model_server)
    config["adapter"] = {
        "entrypoint": "fake_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(applied_path)},
    }
    config_path = tmp_path / "client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "live"}
    completed = subprocess.run(
        [sys.executable, str(ASSET_PATH), "--config", str(config_path)],
        env=environment,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0
    status = wait_status(tmp_path / "status.json", "finished")
    assert status["steps"] == 2
    rows = [json.loads(line) for line in applied_path.read_text(encoding="utf-8").splitlines()]
    assert rows == ModelHandler.actions


@requires_robot_runtime
def test_live_runtime_holds_and_continues_after_unsafe_model_chunk(
    tmp_path, safety_rejecting_model_server
) -> None:
    applied_path = tmp_path / "safe-applied.jsonl"
    module_path = tmp_path / "safe_adapter.py"
    module_path.write_text(
        "import json\n"
        "class Adapter:\n"
        "    def __init__(self, config): self.path = config['path']\n"
        "    def start(self): pass\n"
        "    def observe(self): return {'state': [0.0, 0.0, 0.0]}\n"
        "    def apply_action(self, row):\n"
        "        with open(self.path, 'a') as handle: handle.write(json.dumps(row) + '\\n')\n"
        "    def stop(self): pass\n",
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, safety_rejecting_model_server)
    config["control"]["max_episode_steps"] = 4
    config["adapter"] = {
        "entrypoint": "safe_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(applied_path)},
    }
    config_path = tmp_path / "safe-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(ASSET_PATH), "--config", str(config_path)],
        env={**os.environ, "EMBODIT_DEPLOYMENT_MODE": "live"},
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0
    status = wait_status(tmp_path / "status.json", "finished")
    assert status["steps"] == 4
    assert status["safetyRejections"] >= 1
    assert "101" in status["safetyError"]
    rows = [json.loads(line) for line in applied_path.read_text(encoding="utf-8").splitlines()]
    assert rows[:2] == ModelHandler.actions
    assert rows[2:] == [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]


@requires_robot_runtime
def test_live_runtime_without_maximum_steps_runs_until_explicitly_stopped(tmp_path, model_server) -> None:
    applied_path = tmp_path / "unbounded-applied.jsonl"
    module_path = tmp_path / "unbounded_adapter.py"
    module_path.write_text(
        """
import json
class Adapter:
    def __init__(self, config): self.path = config['path']
    def start(self): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row):
        with open(self.path, 'a') as handle: handle.write(json.dumps(row) + '\\n')
    def stop(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, model_server)
    config["control"].pop("max_episode_steps")
    config["adapter"] = {
        "entrypoint": "unbounded_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(applied_path)},
    }
    config_path = tmp_path / "unbounded-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "live"}
    process = subprocess.Popen([sys.executable, str(ASSET_PATH), "--config", str(config_path)], env=environment)
    try:
        wait_status(tmp_path / "status.json", "ready")
        deadline = time.monotonic() + 5
        rows = []
        while time.monotonic() < deadline:
            if applied_path.exists():
                rows = applied_path.read_text(encoding="utf-8").splitlines()
                if len(rows) >= 6:
                    break
            time.sleep(0.02)
        assert len(rows) >= 6
        assert process.poll() is None
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0


@requires_robot_runtime
def test_live_async_runtime_prefetches_before_current_chunk_finishes(
    tmp_path, prefetch_model_server
) -> None:
    applied_path = tmp_path / "async-applied.jsonl"
    module_path = tmp_path / "async_adapter.py"
    module_path.write_text(
        """
import json
import time
class Adapter:
    def __init__(self, config): self.path = config['path']
    def start(self): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row):
        with open(self.path, 'a') as handle:
            handle.write(json.dumps({'time': time.monotonic(), 'row': row}) + '\\n')
    def stop(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, prefetch_model_server)
    config["action"]["horizon"] = 5
    config["control"].update(
        {
            "rate_hz": 50,
            "max_episode_steps": 10,
            "inference_mode": "asynchronous",
            "action_steps": 5,
            "asynchronous": {"request_after_steps": 3},
        }
    )
    config["adapter"] = {
        "entrypoint": "async_adapter:Adapter",
        "source_path": str(tmp_path),
        "config": {"path": str(applied_path)},
    }
    config_path = tmp_path / "async-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "live"}
    completed = subprocess.run(
        [sys.executable, str(ASSET_PATH), "--config", str(config_path)],
        env=environment,
        timeout=10,
        check=False,
    )

    assert completed.returncode == 0
    applied = [json.loads(line) for line in applied_path.read_text(encoding="utf-8").splitlines()]
    assert len(applied) == 10
    assert len(PrefetchModelHandler.request_times) >= 2
    # The second request starts after action 3 and before action 4, while actions
    # from the current chunk continue until the response is ready.
    assert applied[2]["time"] <= PrefetchModelHandler.request_times[1] < applied[3]["time"]
    # The new chunk is aligned to the observation time, so its already elapsed
    # first row is never sent after the response arrives.
    assert applied[4]["row"] != PrefetchModelHandler.actions[0]
    status = wait_status(tmp_path / "status.json", "finished")
    assert status["steps"] == 10


def test_async_inference_keeps_the_observation_used_for_its_action_chunk() -> None:
    class Model:
        last_metrics = {}

        def infer(self, observations):
            return [[0.1, 0.0, 1.0], [0.2, 0.0, 2.0]], 5.0

    observations = {"state": [0.1, 0.2, 0.3]}
    done, result = start_async_inference(
        Model(), observations, {"action": action_config(), "telemetry": {}}, 2.5
    )
    assert done.wait(2)
    assert result["observations"] is observations
    assert result["observationLatencyMs"] == 2.5


@requires_robot_runtime
def test_live_async_runtime_validates_next_chunk_against_last_applied_action(
    tmp_path,
    monkeypatch,
) -> None:
    class Adapter:
        def __init__(self):
            self.state = 0.0
            self.applied = []

        def start(self):
            pass

        def observe(self):
            return {"state": [self.state]}

        def apply_action(self, row):
            self.state = float(row[0])
            self.applied.append(list(row))

        def stop(self):
            pass

    class Model:
        def __init__(self):
            self.calls = 0
            self.last_metrics = {}

        def infer(self, _observations):
            self.calls += 1
            values = [[0.1], [0.2]] if self.calls == 1 else [[-0.1], [-0.1]]
            return values, 1.0

    adapter = Adapter()
    model = Model()
    monkeypatch.setenv("EMBODIT_DEPLOYMENT_MODE", "live")
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _config: adapter)
    monkeypatch.setattr(python_robot_client, "ModelClient", lambda _config: model)
    config = {
        "status_path": str(tmp_path / "status.json"),
        "adapter": {"entrypoint": "unused:Adapter"},
        "action": {
            "width": 1,
            "horizon": 2,
            "baseline_observation": "state",
            "minimum": [-1.0],
            "maximum": [1.0],
            "max_step": [0.1],
            "initial_max_step": [1.0],
        },
        "control": {
            "rate_hz": 100,
            "max_episode_steps": 4,
            "watchdog_timeout_s": 1,
            "inference_mode": "asynchronous",
            "action_steps": 2,
            "asynchronous": {"request_after_steps": 1},
        },
        "model": {"endpoint": "http://unused"},
    }

    previous_sigterm = signal.getsignal(signal.SIGTERM)
    previous_sigint = signal.getsignal(signal.SIGINT)
    try:
        python_robot_client.run(config)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)

    assert adapter.applied == [[0.1], [0.1], [0.1], [0.1]]
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["safetyRejections"] >= 1
    assert "max_step" in status["safetyError"]


@requires_robot_runtime
def test_live_synchronous_validates_only_actions_selected_for_execution(
    tmp_path,
    monkeypatch,
) -> None:
    class Adapter:
        def __init__(self):
            self.applied = []

        def start(self):
            pass

        def observe(self):
            return {"state": [0.0]}

        def apply_action(self, row):
            self.applied.append(list(row))

        def stop(self):
            pass

    class Model:
        last_metrics = {}

        @staticmethod
        def infer(_observations):
            return [[0.1], [0.2], [9.0]], 1.0

    adapter = Adapter()
    monkeypatch.setenv("EMBODIT_DEPLOYMENT_MODE", "live")
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _config: adapter)
    monkeypatch.setattr(python_robot_client, "ModelClient", lambda _config: Model())
    config = {
        "status_path": str(tmp_path / "status.json"),
        "adapter": {"entrypoint": "unused:Adapter"},
        "action": {
            "width": 1,
            "horizon": 3,
            "baseline_observation": "state",
            "minimum": [-1.0],
            "maximum": [1.0],
            "max_step": [1.0],
        },
        "control": {
            "rate_hz": 100,
            "max_episode_steps": 2,
            "watchdog_timeout_s": 1,
            "inference_mode": "synchronous",
            "action_steps": 2,
        },
        "model": {"endpoint": "http://unused"},
    }

    previous_sigterm = signal.getsignal(signal.SIGTERM)
    previous_sigint = signal.getsignal(signal.SIGINT)
    try:
        python_robot_client.run(config)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)

    assert adapter.applied == [[0.1], [0.2]]
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["safetyRejections"] == 0


@requires_robot_runtime
def test_live_runtime_faults_when_adapter_call_exceeds_watchdog(tmp_path, model_server) -> None:
    module_path = tmp_path / "slow_adapter.py"
    module_path.write_text(
        """
import time
class Adapter:
    def __init__(self, config): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row): time.sleep(2)
    def stop(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, model_server)
    config["adapter"] = {"entrypoint": "slow_adapter:Adapter", "source_path": str(tmp_path)}
    config["control"]["watchdog_timeout_s"] = 0.1
    config_path = tmp_path / "client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "live"}
    completed = subprocess.run(
        [sys.executable, str(ASSET_PATH), "--config", str(config_path)],
        env=environment,
        timeout=5,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "fault"
    assert "watchdog_timeout_s" in status["error"]


@requires_robot_runtime
def test_adapter_dry_run_clears_rejections_after_safe_chunk(
    tmp_path, model_server, monkeypatch
) -> None:
    monkeypatch.setattr(ModelHandler, "actions", [[0, 0, 101], [0, 0, 101]])
    module_path = tmp_path / "safety_observer.py"
    module_path.write_text(
        """
class Adapter:
    def __init__(self, config): pass
    def start_observation(self): pass
    def observe(self): return {'state': [0.0, 0.0, 0.0]}
    def apply_action(self, row): raise AssertionError('Dry Run applied an action')
    def stop_observation(self): pass
""".strip(),
        encoding="utf-8",
    )
    config = runtime_config(tmp_path, model_server)
    config["dry_run_observation_source"] = "adapter"
    config.pop("dry_run_observations")
    config["adapter"] = {
        "entrypoint": "safety_observer:Adapter",
        "source_path": str(tmp_path),
    }
    config["control"]["dry_run_rate_hz"] = 100
    config_path = tmp_path / "safety-client.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    environment = {**os.environ, "EMBODIT_DEPLOYMENT_MODE": "dry_run"}
    process = subprocess.Popen([sys.executable, str(ASSET_PATH), "--config", str(config_path)], env=environment)
    try:
        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            if (tmp_path / "status.json").exists():
                status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
                if status.get("samples", 0) >= 2 and status.get("safetyPassed") is False:
                    break
            time.sleep(0.02)
        assert status is not None
        assert status["status"] == "ready"
        assert status["safetyPassed"] is False
        assert status["safetyRejections"] >= 1
        assert "101" in status["safetyError"]
        assert process.poll() is None
        monkeypatch.setattr(ModelHandler, "actions", [[0, 0, 0], [0, 0, 0]])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = json.loads((tmp_path / "status.json").read_text())
            if status.get("safetyPassed") and status.get("safetyRejections") == 0:
                break
            time.sleep(.02)
        assert status["safetyPassed"] is True
        assert status["safetyRejections"] == 0
        assert status["safetyError"] is None
        assert status["hardwareActive"] is False
    finally:
        process.terminate()
        assert process.wait(timeout=5) == 0


def test_async_execution_budget_is_applied_after_expired_prefix():
    actions = [[float(i)] for i in range(25)]
    fresh = align_async_action_chunk(actions, elapsed_steps=9, maximum_steps=10)
    assert fresh == actions[9:19]
    runtime = resolve_runtime_action_scheduler(
        {"inference_mode": "asynchronous", "action_steps": 10},
        25, available_steps=len(fresh), skipped_steps=9, inference_latency_ms=350, rate_hz=30,
    )
    assert runtime["actionSteps"] == 10
    assert runtime["requestAfterSteps"] == 1
    assert align_async_action_chunk(actions, elapsed_steps=20, maximum_steps=10) == actions[20:]


@requires_robot_runtime
def test_pose_feedback_reports_joint_exceeding_its_own_tolerance():
    from deploy.assets.python_robot_client import settle_target_feedback
    class Adapter:
        def observe(self):
            return {"state": [0.04, 0.0, 0.2]}
    config = {"action": {"baseline_observation": "state"},
              "telemetry": {"action": {"names": ["arm", "other", "gripper"]}}}
    with pytest.raises(RuntimeError, match="arm"):
        settle_target_feedback(Adapter(), config, [0.,0.,0.], 1., [.01,.01,1.], .001, .001, 1)


@requires_robot_runtime
def test_replay_refuses_to_continue_when_start_feedback_is_stuck(tmp_path):
    path = tmp_path / "stuck_replay.py"
    path.write_text("APPLIED=[]\nclass Adapter:\n def __init__(self,config): pass\n def start(self): pass\n def stop(self): pass\n def observe(self): return {'state':[0.,0.,0.]}\n def apply_action(self,row): APPLIED.append(row)\n")
    config = {"adapter": {"entrypoint": "stuck_replay:Adapter", "source_path": str(tmp_path)},
              "action": action_config(), "status_path": str(tmp_path / "status.json"),
              "control": {"rate_hz": 100, "pose_return": {"tolerance": [.01,.01,1.], "final_hold_s": 0, "settle_timeout_s": .01, "sample_interval_s": .001}}}
    with pytest.raises(RuntimeError, match="回位未达到"):
        replay_actions(config, {"actions": [[.1,0.,0.],[.2,0.,0.]], "fps": 30, "move_to_start_duration_s": .01})
    assert all(row[0] <= .1 for row in sys.modules["stuck_replay"].APPLIED)


def run_client_for_status(config):
    """Run a fake deployment without leaking its signal handlers into other tests."""
    original = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        python_robot_client.run(config)
    finally:
        for sig, handler in original.items():
            signal.signal(sig, handler)
    return json.loads(Path(config["status_path"]).read_text())


@pytest.mark.parametrize("mode", ["dry_run", "live"])
@pytest.mark.parametrize("policy", ["enforce", "warn"])
@pytest.mark.parametrize(
    "values,passed",
    [([[0.65], [0.65], [0.65]], False), ([[0], [0], [9]], True), ([[1.5], [1.5], [1.5]], False)],
)
@requires_robot_runtime
def test_dry_run_and_live_share_initial_window_rules(
    tmp_path, monkeypatch, mode, policy, values, passed
):
    class Adapter:
        def start(self):
            pass

        def start_observation(self):
            pass

        def observe(self):
            return {"state": [0.0]}

        def apply_action(self, row):
            raise AssertionError("Test must not apply actions")

        def stop(self):
            pass

        def stop_observation(self):
            pass

    class Model:
        last_metrics = {}

        def infer(self, obs):
            # Stop after validating the first prediction; no action loop runs.
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return values, 1.0

    monkeypatch.setenv("EMBODIT_DEPLOYMENT_MODE", mode)
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _: Adapter())
    monkeypatch.setattr(python_robot_client, "ModelClient", lambda _: Model())
    cfg = {
        "status_path": str(tmp_path / "status.json"),
        "adapter": {},
        "model": {},
        "dry_run_observation_source": "adapter",
        "action": {
            "width": 1,
            "horizon": 3,
            "baseline_observation": "state",
            "minimum": [-1],
            "maximum": [1],
            "max_step": [0.56],
            "initial_max_step": [2.8],
        },
        "control": {"inference_mode": "asynchronous", "rate_hz": 30, "action_steps": 2},
    }
    cfg["action"]["max_step_policy"] = policy
    is_jump = values[0][0] == 0.65
    passed = passed or (policy == "warn" and is_jump)
    status = run_client_for_status(cfg)
    assert status["safetyPassed"] == passed
    assert len(status["modelIo"]["output"]["action"]["chunk"]) == 3
    assert status["stepCheckMode"] == policy
    if is_jump and policy == "warn":
        assert status["safetyRejections"] == 0 and status["stepWarnings"]
    if not passed:
        assert ("initial_max_step=0.56" if is_jump else "绝对限位") in status["safetyError"]


def test_runtime_safety_preserves_stricter_initial_limit():
    config = {"horizon": 50, "max_step": [0.56], "initial_max_step": [0.1]}
    result = python_robot_client.runtime_safety_config(config, 10, "asynchronous")
    assert result["initial_max_step"] == [0.1]
    assert result["horizon"] == 10 and config["horizon"] == 50


@requires_robot_runtime
def test_repeated_dry_run_applies_live_first_step_limit(tmp_path, monkeypatch):
    class Adapter:
        def start_observation(self):
            pass

        def observe(self):
            return {"state": [0.0]}

        def stop_observation(self):
            pass

        def apply_action(self, row):
            raise AssertionError("Dry Run applied an action")

    class Model:
        last_metrics = {}
        calls = 0

        def infer(self, obs):
            self.calls += 1
            if self.calls == 1:
                return [[0.0], [0.0]], 1.0
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return [[0.65], [0.65]], 1.0

    monkeypatch.setenv("EMBODIT_DEPLOYMENT_MODE", "dry_run")
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _: Adapter())
    monkeypatch.setattr(python_robot_client, "ModelClient", lambda _: Model())
    cfg = {
        "status_path": str(tmp_path / "status.json"),
        "adapter": {},
        "model": {},
        "dry_run_observation_source": "adapter",
        "action": {
            "width": 1,
            "horizon": 2,
            "baseline_observation": "state",
            "minimum": [-1],
            "maximum": [1],
            "max_step": [0.56],
            "initial_max_step": [2.8],
        },
        "control": {"rate_hz": 100, "inference_mode": "asynchronous", "action_steps": 2},
    }
    status = run_client_for_status(cfg)
    assert status["samples"] == 2 and not status["safetyPassed"]
    assert "initial_max_step=0.56" in status["safetyError"]


@pytest.mark.parametrize("target", [[0.5, 3.0, 0.0], [0.5, 0.0, float("nan")]])
@requires_robot_runtime
def test_pose_invalid_target_sends_no_commands(monkeypatch, target):
    class Adapter:
        applied = []

        def observe(self):
            return {"state": [0.0, 0.0, 0.0]}

        def apply_action(self, row):
            self.applied.append(row)

    adapter = Adapter()
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _config: adapter)
    config = {"adapter": {}, "action": action_config(), "control": {"rate_hz": 30}}
    with pytest.raises(ValueError):
        move_to_pose(config, {"values": target})
    assert adapter.applied == []


@requires_robot_runtime
def test_pose_uses_robot_limits_and_prevalidates_full_path(monkeypatch):
    class Adapter:
        applied = []

        def get_action_limits(self):
            return {"minimum": [-1.0, -1.0, 0.0], "maximum": [1.0, 1.0, 100.0]}

        def observe(self):
            return {"state": [0.0, 0.0, 0.0]}

        def apply_action(self, row):
            self.applied.append(row)

    adapter = Adapter()
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _config: adapter)
    config = {"adapter": {}, "action": action_config(), "control": {"rate_hz": 30}}
    with pytest.raises(ValueError, match="绝对限位"):
        move_to_pose(config, {"values": [1.5, 0.0, 0.0]})
    assert adapter.applied == []
    adapter.observe = lambda: {"state": [0.0, 1.5, 0.0]}
    with pytest.raises(ValueError, match="绝对限位"):
        move_to_pose(config, {"values": [0.5, 0.0, 0.0]})
    assert adapter.applied == []


def test_pose_transition_respects_limits_without_changing_model_checks():
    config = {
        "width": 1,
        "horizon": 1,
        "minimum": [-1.4],
        "maximum": [1.4],
        "max_step": [0.56],
        "initial_max_step": [0.56],
    }
    current, target = [0.12], [-0.54]
    with pytest.raises(ValueError, match="initial_max_step"):
        validate_action([target], config, current)
    rows = python_robot_client.plan_pose_transition(config, current, target, 3.0, 30.0)
    assert len(rows) == 90
    assert rows[-1] == target
    assert max(abs(b[0] - a[0]) for a, b in zip([current, *rows], rows)) <= 0.66 / len(rows) + 1e-9
    with pytest.raises(ValueError, match="initial_max_step"):
        validate_action([target], config, current)


@pytest.mark.parametrize("mode", ["synchronous", "asynchronous"])
@pytest.mark.parametrize("policy", ["enforce", "warn"])
@requires_robot_runtime
def test_live_later_chunk_step_policy_with_fake_robot(tmp_path, monkeypatch, mode, policy):
    class Adapter:
        applied = []

        def start(self):
            pass

        def observe(self):
            return {"state": [0.0]}

        def apply_action(self, row):
            self.applied.append(list(row))

        def stop(self):
            pass

    adapter = Adapter()
    updates = []

    class Writer(python_robot_client.StatusWriter):
        def write(self, status, **fields):
            updates.append(dict(fields))
            return super().write(status, **fields)

    monkeypatch.setattr(python_robot_client, "StatusWriter", Writer)

    class Model:
        last_metrics = {}
        calls = 0

        def infer(self, obs):
            self.calls += 1
            return [[0.0 if self.calls == 1 else 0.65]] * 5, 0.1

    monkeypatch.setenv("EMBODIT_DEPLOYMENT_MODE", "live")
    monkeypatch.setattr(python_robot_client, "resolve_adapter", lambda _: adapter)
    monkeypatch.setattr(python_robot_client, "ModelClient", lambda _: Model())
    config = {
        "status_path": str(tmp_path / "status.json"),
        "adapter": {},
        "model": {},
        "action": {
            "width": 1,
            "horizon": 5,
            "baseline_observation": "state",
            "minimum": [-1],
            "maximum": [1],
            "max_step": [0.56],
            "initial_max_step": [0.56],
            "max_step_policy": policy,
        },
        "control": {
            "rate_hz": 100,
            "action_steps": 2,
            "asynchronous": {"request_after_steps": 1},
            "inference_mode": mode,
            "max_episode_steps": 4,
        },
    }
    status = run_client_for_status(config)
    assert len(adapter.applied) == 4 and adapter.applied[0] == [0.0]
    assert adapter.applied[-1] == [0.65 if policy == "warn" else 0.0]
    assert all(row in [[0.0], [0.65]] for row in adapter.applied)
    assert status["safetyPassed"] == (policy == "warn")
    assert any(update.get("stepWarnings") for update in updates) == (policy == "warn")


def test_warn_policy_still_checks_every_absolute_limit_and_finite_value():
    cfg = {**action_config(), "max_step_policy": "warn"}
    warnings = []
    values = [[0.8, 0.0, 0.0], [-0.8, 0.0, 0.0]]
    assert (
        python_robot_client.validate_model_action(values, cfg, [0.0, 0.0, 0.0], warnings) == values
    )
    assert len(warnings) == 2
    for rows in (
        [[0.8, 0.0, 0.0], [0.8, 3.0, 0.0]],
        [[0.8, 0.0, 0.0], [float("nan"), 0.0, 0.0]],
        [[0.0, 0.0]],
    ):
        with pytest.raises(ValueError):
            python_robot_client.validate_model_action(rows, cfg, [0.0, 0.0, 0.0], [])
    # A model policy cannot disable strict direct/replay/pose validation.
    with pytest.raises(ValueError, match="initial_max_step"):
        validate_action(values, cfg, [0.0, 0.0, 0.0])
    rows = python_robot_client.plan_pose_transition(cfg, [0.0, 0.0, 0.0], [0.8, 0.0, 0.0], 0.01, 30)
    assert len(rows) == 4
    assert rows[0][0] == 0.2


def test_invalid_step_policy_fails_closed():
    with pytest.raises(ValueError, match="max_step_policy"):
        python_robot_client.validate_model_action(
            [[0.0, 0.0, 0.0]],
            {**action_config(), "horizon": 1, "max_step_policy": "ignore"},
            [0.0, 0.0, 0.0],
            [],
        )
