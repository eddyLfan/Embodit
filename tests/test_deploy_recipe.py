import io
import importlib.util
import json
import os
import threading
import time
from pathlib import Path

import pytest

from app import DeploymentComposeRequest, DeploymentConfigRequest, DeploymentRecipeRequest, build_app
import deploy.cli as deploy_cli
from deploy.orchestrator import (
    DeploymentOrchestration,
    OrchestrationRegistry,
    OrchestrationState,
    RemoteServiceManager,
)
from deploy.cli import promote_live_interactively
from deploy.recipe import CommandSpec, compose_recipe, parse_model_config, parse_recipe, parse_robot_config, redact_recipe, split_recipe
from deploy.store import DeploymentConfigStore, RecipeStore
from deploy.transport import LocalCommandRunner, RecipeSshRunner, RemoteResult
from private_paths import is_private


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPLOYMENT_CONFIG_DIR = PROJECT_ROOT / "config" / "deployment"
MODEL_CONFIG_DIR = DEPLOYMENT_CONFIG_DIR / "models"
RECIPE_PATH = DEPLOYMENT_CONFIG_DIR / "recipe.example.json"
ROBOT_CONFIG_PATH = DEPLOYMENT_CONFIG_DIR / "robot.example.json"
MODEL_CONFIG_PATH = MODEL_CONFIG_DIR / "python.example.json"
CHECKPOINT_MODEL_PATHS = {
    provider: MODEL_CONFIG_DIR / f"{provider}.example.json"
    for provider in ("openpi", "lerobot", "starvla")
}
PYTHON_ADAPTER_CLIENT_PATH = PROJECT_ROOT / "examples" / "deployment" / "python_robot_client.example.json"
PYTHON_ADAPTER_SOURCE_PATH = PROJECT_ROOT / "examples" / "deployment" / "python_robot_adapter.py"
PYTHON_CLIENT_SOURCE_PATH = PROJECT_ROOT / "backend" / "deploy" / "assets" / "python_robot_client.py"
PYTHON_CLIENT_SPEC = importlib.util.spec_from_file_location("embodit_test_python_robot_client", PYTHON_CLIENT_SOURCE_PATH)
assert PYTHON_CLIENT_SPEC and PYTHON_CLIENT_SPEC.loader
PYTHON_CLIENT = importlib.util.module_from_spec(PYTHON_CLIENT_SPEC)
PYTHON_CLIENT_SPEC.loader.exec_module(PYTHON_CLIENT)


def raw_recipe() -> dict:
    raw = json.loads(RECIPE_PATH.read_text(encoding="utf-8"))
    # Keep credential and path behavior tests independent from the safe public
    # example values. The committed Recipe intentionally contains no secrets.
    raw["hosts"]["model"]["auth"] = {
        "type": "password",
        "password": "CHANGE_ME_MODEL_PASSWORD",
    }
    raw["hosts"]["robot"]["auth"] = {
        "type": "password",
        "password": "CHANGE_ME_ROBOT_PASSWORD",
    }
    raw["model"]["workdir"] = "/root/vla"
    raw["model"]["checkpoint"] = "/root/checkpoints/my-vla"
    raw["model"]["python_executable"] = "/root/miniconda3/envs/vla/bin/python"
    return raw


def python_adapter_recipe() -> dict:
    raw = raw_recipe()
    raw["robot"]["client"] = {
        "host": "robot",
        "builtin": "python_adapter",
        "config": {
            "default_prompt": "pick up the object",
            "adapter": {
                "entrypoint": "vendor_adapter:RobotAdapter",
                "source_path": "/opt/robot_adapter",
                "python_executable": "/usr/bin/python3",
                "config": {"device": "robot0"},
            },
            "dry_run_observations": {
                "joint_position": {"$synthetic": "vector", "length": 6},
                "camera": {"$synthetic": "image", "width": 224, "height": 224, "channels": 3},
            },
            "telemetry": {
                "cameras": [{"key": "camera", "label": "Main camera"}],
                "state": {"key": "joint_position", "names": [f"joint_{index}" for index in range(6)]},
                "action": {"names": [f"joint_{index}" for index in range(6)]},
            },
            "action": {
                "width": 6,
                "horizon": 2,
                "baseline_observation": "joint_position",
                "minimum": [-2.8] * 6,
                "maximum": [2.8] * 6,
                "max_step": [0.2] * 6,
            },
            "control": {"rate_hz": 10, "max_episode_steps": 100},
        },
        "startup_timeout_s": 60,
        "restart": "no",
    }
    return raw


class FakeRunner:
    def run(self, args, **kwargs):
        return RemoteResult(0, "")


class CapturingManager:
    deployment_dir = "/root/.embodit/deployments/robot-a-vla"

    def __init__(self):
        self.files = {}
        self.started = None

    def write_file(self, path, payload, mode=0o700):
        self.files[path] = (payload, mode)

    def start(self, component, spec, environment=None):
        self.started = (component, spec, environment)
        return "embodit-client.service"


class SequenceStatusManager:
    def __init__(self, statuses=None):
        self.statuses = statuses or {}

    def status(self, component):
        sequence = self.statuses.get(
            component,
            [{"probeOk": True, "ActiveState": "active", "SubState": "running", "Result": "success"}],
        )
        if len(sequence) > 1:
            return sequence.pop(0)
        return sequence[0]


class HarnessOrchestration(DeploymentOrchestration):
    def __init__(self, *args, fail_at=None, **kwargs):
        self.calls = []
        self.fail_at = fail_at
        super().__init__(*args, **kwargs)

    def _called(self, name):
        self.calls.append(name)
        if self.fail_at == name:
            raise RuntimeError(f"failed at {name}")

    def _precheck(self): self._called("precheck")
    def _precheck_model_only(self):
        self._called("precheck")
        self._model_home = "/home/model"
    def _precheck_robot_only(self):
        self._called("robot_precheck")
        self._robot_home = "/home/robot"
    def _ensure_tunnel_credentials(self): self._called("tunnel_credentials")
    def _start_model(self): self._called("model")
    def _wait_model_health(self): self._called("model_health")
    def _start_tunnel(self): self._called("tunnel")
    def _wait_tunnel_health(self): self._called("tunnel_health")
    def _start_ros(self): self._called("ros")
    def _wait_ros_readiness(self): self._called("ros_readiness")
    def _run_operation(self, operation, label): self._called("power_on" if label == "上电" else label)
    def _move_initial_pose(self): self._called("initial_pose")
    def _stop_observation_client(self):
        self._called("observation_client_stop")
        self.components["client"]["active"] = False
    def _start_client(self): self._called("client")
    def _wait_client_health(self): self._called("client_health")
    def _monitor(self): self._called("monitor")


def _endpoint(app, path: str, method: str = "POST"):
    return next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set())
    )


def test_recipe_example_is_valid_and_references_two_hosts() -> None:
    recipe = parse_recipe(raw_recipe())
    assert recipe.version == 2
    assert recipe.model.provider == "python"
    assert recipe.model.entrypoint == "my_vla:MyVLA"
    assert recipe.model.command == []
    assert recipe.model.host == "model"
    assert recipe.robot.host == "robot"
    assert recipe.tunnel.source_host == "robot"
    assert recipe.tunnel.destination_host == "model"
    assert recipe.runtime.monitor_interval_s == 2
    assert recipe.runtime.component_failure_threshold == 3


def test_runtime_monitor_policy_rejects_invalid_values() -> None:
    raw = raw_recipe()
    raw.setdefault("runtime", {})["component_failure_threshold"] = 0
    with pytest.raises(ValueError, match="component_failure_threshold"):
        parse_recipe(raw)

    raw = raw_recipe()
    raw.setdefault("runtime", {})["monitor_interval_s"] = 0
    with pytest.raises(ValueError, match="monitor_interval_s"):
        parse_recipe(raw)


def test_recipe_can_be_split_and_recomposed_from_independent_configs() -> None:
    robot, model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    assert parse_robot_config(robot.model_dump(mode="json")).kind == "robot"
    assert parse_model_config(model.model_dump(mode="json")).kind == "model"
    assert robot.robot.client.host == "robot"
    assert model.model.host is None

    recipe = compose_recipe(robot, model, deployment_id="robot-a--vla-a", name="Robot A + VLA A")
    assert recipe.deployment_id == "robot-a--vla-a"
    assert recipe.hosts["robot"].address == raw_recipe()["hosts"]["robot"]["address"]
    assert recipe.hosts["model"].address == raw_recipe()["hosts"]["model"]["address"]
    assert recipe.robot.host == "robot"
    assert recipe.robot.client.host == "robot"
    assert recipe.model.host == "model"
    assert recipe.tunnel.source_host == "robot"
    assert recipe.tunnel.destination_host == "model"


def test_model_action_horizon_overrides_generic_robot_chunk_during_composition() -> None:
    robot, model = split_recipe(
        python_adapter_recipe(), robot_config_id="robot-a", model_config_id="vla-50"
    )
    robot.robot.client.config["control"]["action_steps"] = 2
    model.model.action_horizon = 50

    recipe = compose_recipe(robot, model)

    assert recipe.model.action_horizon == 50
    assert recipe.robot.client.config["action"]["horizon"] == 50
    assert recipe.robot.client.config["control"]["action_steps"] == 50
    assert robot.robot.client.config["action"]["horizon"] == 2


def test_separate_component_examples_compose_without_recipe_internal_references() -> None:
    robot_raw = json.loads(ROBOT_CONFIG_PATH.read_text(encoding="utf-8"))
    model_raw = json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8"))
    robot = parse_robot_config(robot_raw)
    model = parse_model_config(model_raw)
    assert "host" not in robot_raw["robot"]
    assert "source_host" not in robot_raw["tunnel"]
    assert "host" not in model_raw["model"]

    recipe = compose_recipe(robot, model)
    assert model.host.connection == "local"
    assert model.host.auth is None
    assert recipe.hosts["model"].connection == "local"
    assert recipe.deployment_id == "robot-a--my-vla"
    assert recipe.tunnel.local_port == 8000
    assert recipe.tunnel.remote_port == 8000


@pytest.mark.parametrize("provider", ["openpi", "lerobot", "starvla"])
def test_checkpoint_model_examples_require_no_user_entrypoint(provider: str) -> None:
    raw = json.loads(CHECKPOINT_MODEL_PATHS[provider].read_text(encoding="utf-8"))
    config = parse_model_config(raw)
    assert config.model.provider == provider
    assert config.model.checkpoint
    assert config.model.entrypoint is None
    assert config.model.command == []


@pytest.mark.parametrize("provider", ["openpi", "lerobot", "starvla"])
def test_checkpoint_model_provider_rejects_missing_checkpoint(provider: str) -> None:
    raw = json.loads(CHECKPOINT_MODEL_PATHS[provider].read_text(encoding="utf-8"))
    raw["model"].pop("checkpoint")
    with pytest.raises(ValueError, match="checkpoint"):
        parse_model_config(raw)


def test_robot_config_can_be_freely_paired_with_a_different_model() -> None:
    robot, first_model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    second_model = first_model.model_copy(deep=True)
    second_model.config_id = "vla-b"
    second_model.name = "VLA B"
    second_model.host.address = "192.0.2.199"
    second_model.model.checkpoint = "/root/checkpoints/vla-b"
    second_model.endpoint.port = 8100

    recipe = compose_recipe(robot, second_model)
    assert recipe.deployment_id == "robot-a--vla-b"
    assert recipe.hosts["robot"].address == robot.host.address
    assert recipe.hosts["model"].address == "192.0.2.199"
    assert recipe.model.checkpoint == "/root/checkpoints/vla-b"
    assert recipe.tunnel.local_port == robot.tunnel.local_port
    assert recipe.tunnel.remote_port == 8100


def test_recipe_rejects_tunnel_that_does_not_start_on_robot() -> None:
    raw = raw_recipe()
    raw["tunnel"]["source_host"] = "model"
    with pytest.raises(ValueError, match="source_host"):
        parse_recipe(raw)


def test_recipe_accepts_local_robot_host_without_ssh_auth() -> None:
    raw = raw_recipe()
    raw["hosts"]["robot"]["connection"] = "local"
    raw["hosts"]["robot"].pop("auth")
    recipe = parse_recipe(raw)
    assert recipe.hosts["robot"].connection == "local"
    assert recipe.hosts["robot"].auth is None


def test_robot_component_config_accepts_local_host() -> None:
    raw = json.loads(ROBOT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["host"] = {
        "connection": "local",
        "address": "127.0.0.1",
        "user": "embodit",
        "service_manager": "user",
    }
    robot = parse_robot_config(raw)
    assert robot.host.connection == "local"
    assert robot.host.auth is None


def test_all_local_recipe_allows_direct_endpoint_without_second_port() -> None:
    raw = raw_recipe()
    for name in ("robot", "model"):
        raw["hosts"][name] = {
            "connection": "local",
            "address": "127.0.0.1",
            "user": "embodit",
            "service_manager": "user",
        }
    assert parse_recipe(raw).tunnel.local_port == raw["tunnel"]["remote_port"]

    raw["tunnel"]["local_port"] = raw["tunnel"]["remote_port"] + 1
    recipe = parse_recipe(raw)
    assert recipe.hosts["robot"].connection == "local"
    assert recipe.hosts["model"].connection == "local"


def test_local_model_host_rejects_unused_ssh_auth() -> None:
    raw = json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["host"]["auth"] = {"type": "password", "password": "unused"}
    with pytest.raises(ValueError, match="不能配置 SSH auth"):
        parse_model_config(raw)


def test_recipe_redaction_removes_plaintext_passwords() -> None:
    raw = raw_recipe()
    raw["model"]["environment"]["MODEL_API_TOKEN"] = "sensitive"
    raw["model"]["load_kwargs"]["access_token"] = "also-sensitive"
    redacted = redact_recipe(raw)
    assert redacted["hosts"]["model"]["auth"]["password"] == "********"
    assert redacted["hosts"]["robot"]["auth"]["password"] == "********"
    assert "CHANGE_ME" not in json.dumps(redacted)
    assert redacted["model"]["environment"]["MODEL_API_TOKEN"] == "********"
    assert redacted["model"]["load_kwargs"]["access_token"] == "********"


def test_python_model_rejects_user_managed_http_fields() -> None:
    raw = raw_recipe()
    raw["model"]["command"] = ["python3", "serve.py"]
    with pytest.raises(ValueError, match="自动启动"):
        parse_recipe(raw)

    raw = raw_recipe()
    raw["model"]["health"] = {"type": "http", "url": "http://127.0.0.1:8000/health"}
    with pytest.raises(ValueError, match="自动生成"):
        parse_recipe(raw)


def test_external_model_provider_is_supported() -> None:
    raw = raw_recipe()
    raw["model"] = {
        "host": "model",
        "workdir": "/root/vla",
        "command": ["python3", "serve.py"],
        "health": {"type": "http", "url": "http://127.0.0.1:8000/health"},
    }
    recipe = parse_recipe(raw)
    assert recipe.model.provider == "external"
    assert recipe.model.command == ["python3", "serve.py"]


def test_python_robot_adapter_is_vendor_neutral_and_config_driven() -> None:
    recipe = parse_recipe(python_adapter_recipe())
    client = recipe.robot.client
    assert client.builtin == "python_adapter"
    assert client.config["adapter"]["entrypoint"] == "vendor_adapter:RobotAdapter"
    assert client.config["telemetry"]["cameras"][0]["key"] == "camera"
    assert client.command == []


def test_python_robot_adapter_model_io_is_exposed_in_snapshot(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    model_io = {
        "input": {"cameras": [], "state": {"values": [0.1]}, "prompt": "test"},
        "output": {"action": {"chunk": [[0.2]]}, "inferenceLatencyMs": 5.0},
    }
    orchestration._ingest_python_adapter_status(json.dumps({"status": "ready", "modelIo": model_io}))
    assert orchestration.snapshot()["modelIo"] == model_io


def test_python_robot_adapter_live_preview_is_exposed_in_snapshot(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )

    class PreviewRunner:
        def run(self, args, **kwargs):
            return RemoteResult(
                0,
                json.dumps({"capturedMonotonicNs": 123, "cameras": [], "state": {"values": [0.1]}, "rateHz": 8}),
            )

    preview_runner = PreviewRunner()
    orchestration._runners[orchestration.robot_host_name] = preview_runner
    orchestration.robot_manager.runner = preview_runner
    orchestration.robot_manager._home = "/root"
    orchestration._refresh_python_adapter_live_preview()
    assert orchestration.snapshot()["livePreview"] == {
        "capturedMonotonicNs": 123,
        "cameras": [],
        "state": {"values": [0.1]},
        "rateHz": 8,
    }
    assert orchestration.snapshot(include_preview=False)["livePreview"] is None
    assert orchestration.live_preview_snapshot()["livePreview"]["capturedMonotonicNs"] == 123


def test_python_robot_preview_snapshot_uses_telemetry_state_metadata() -> None:
    config = python_adapter_recipe()["robot"]["client"]["config"]
    preview = PYTHON_CLIENT.observation_preview_snapshot(
        {"joint_position": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]},
        config,
    )
    assert preview["state"]["key"] == "joint_position"
    assert preview["state"]["names"] == [f"joint_{index}" for index in range(6)]
    assert preview["state"]["values"] == [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]


def test_latest_dry_run_safety_rejection_blocks_live_challenge(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration._ingest_python_adapter_status(
        json.dumps(
            {
                "status": "ready",
                "mode": "dry_run",
                "safetyPassed": True,
                "safetyError": "action exceeds limit",
                "safetyRejections": 1,
                "updatedMonotonicNs": 123,
            }
        )
    )
    assert orchestration.snapshot()["dryRunSafety"] == {
        "passed": True,
        "error": "action exceeds limit",
        "rejections": 1,
        "stepCheckMode": "enforce",
        "stepWarnings": [],
        "updatedMonotonicNs": 123,
    }
    with pytest.raises(ValueError, match="action exceeds limit"):
        orchestration.arm_challenge()



def test_python_robot_replay_status_preserves_delivery_timing(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration._ingest_python_adapter_status(
        json.dumps(
            {
                "status": "replaying",
                "mode": "replay",
                "totalFrames": 100,
                "framesApplied": 60,
                "commandsSent": 42,
                "framesSkipped": 18,
                "timingDegraded": True,
                "effectiveCommandHz": 20.8,
                "replayDurationS": 2.0,
                "fps": 30.0,
            }
        )
    )

    replay = orchestration.snapshot()["hardwareReplay"]
    assert replay["framesApplied"] == 60
    assert replay["commandsSent"] == 42
    assert replay["framesSkipped"] == 18
    assert replay["timingDegraded"] is True
    assert replay["effectiveCommandHz"] == 20.8
    assert replay["replayDurationS"] == 2.0

def test_component_monitor_debounces_transient_failure_and_records_recovery(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.components["model"]["active"] = True
    orchestration._managers[orchestration.model_host_name] = SequenceStatusManager(
        {
            "model": [
                {
                    "probeOk": False,
                    "returnCode": 255,
                    "probeError": "temporary SSH transport error",
                },
                {"probeOk": True, "ActiveState": "active", "SubState": "running", "Result": "success"},
            ]
        }
    )
    orchestration._managers[orchestration.robot_host_name] = SequenceStatusManager()
    failures = {component: 0 for component in orchestration.COMPONENTS}

    orchestration._poll_managed_components(failures, threshold=3)
    assert failures["model"] == 1
    assert orchestration.events[-1]["event"] == "component_unhealthy_observed"
    assert orchestration.events[-1]["component"] == "model"

    orchestration._poll_managed_components(failures, threshold=3)
    assert failures["model"] == 0
    assert orchestration.events[-1]["event"] == "component_recovered"
    assert orchestration.events[-1]["failedChecks"] == 1


def test_component_monitor_faults_only_after_persistent_inactive_status(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.components["client"]["active"] = True
    orchestration._managers[orchestration.model_host_name] = SequenceStatusManager()
    orchestration._managers[orchestration.robot_host_name] = SequenceStatusManager(
        {
            "client": [
                {
                    "probeOk": True,
                    "ActiveState": "failed",
                    "SubState": "failed",
                    "Result": "exit-code",
                }
            ]
        }
    )
    failures = {component: 0 for component in orchestration.COMPONENTS}

    orchestration._poll_managed_components(failures, threshold=3)
    orchestration._poll_managed_components(failures, threshold=3)
    with pytest.raises(RuntimeError, match=r"client.*3"):
        orchestration._poll_managed_components(failures, threshold=3)


def test_remote_service_status_preserves_systemd_diagnostics() -> None:
    class StatusRunner:
        def run(self, args, **kwargs):
            return RemoteResult(
                0,
                "LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\n"
                "ExecMainCode=0\nExecMainStatus=0\nNRestarts=2\n",
            )

    recipe = parse_recipe(raw_recipe())
    manager = RemoteServiceManager(StatusRunner(), recipe.hosts[recipe.model.host], recipe.deployment_id)
    status = manager.status("model")
    assert status == {
        "probeOk": True,
        "returnCode": 0,
        "LoadState": "loaded",
        "ActiveState": "active",
        "SubState": "running",
        "Result": "success",
        "ExecMainCode": "0",
        "ExecMainStatus": "0",
        "NRestarts": "2",
    }


def test_stop_many_uses_one_systemd_round_trip() -> None:
    class RecordingRunner:
        def __init__(self):
            self.commands = []

        def run(self, args, **_kwargs):
            self.commands.append(args)
            return RemoteResult(0, "")

    recipe = parse_recipe(raw_recipe())
    runner = RecordingRunner()
    manager = RemoteServiceManager(runner, recipe.hosts[recipe.robot.host], recipe.deployment_id)

    manager.stop_many(["client", "ros", "tunnel"])

    assert len(runner.commands) == 1
    assert runner.commands[0][: len(manager.systemctl) + 1] == [*manager.systemctl, "stop"]
    assert runner.commands[0][len(manager.systemctl) + 1 :] == [
        manager.unit_name("client"),
        manager.unit_name("ros"),
        manager.unit_name("tunnel"),
    ]


def test_remote_manager_cleans_only_other_embodit_component_units() -> None:
    class UnitRunner:
        def __init__(self):
            self.commands = []

        def run(self, args, **_kwargs):
            self.commands.append(args)
            if "list-units" in args:
                return RemoteResult(
                    0,
                    "\n".join(
                        [
                            "embodit-model-robot-a--model-a.service loaded active running own",
                            "embodit-model-robot-a--model-b.service loaded active running stale",
                            "unrelated.service loaded active running unrelated",
                        ]
                    ),
                )
            return RemoteResult(0, "")

    recipe = parse_recipe(raw_recipe())
    recipe.deployment_id = "robot-a--model-a"
    runner = UnitRunner()
    manager = RemoteServiceManager(runner, recipe.hosts[recipe.model.host], recipe.deployment_id)

    stopped = manager.stop_other_units("model")

    assert stopped == ["embodit-model-robot-a--model-b.service"]
    stop_command = next(command for command in runner.commands if "stop" in command)
    assert stop_command[-1] == "embodit-model-robot-a--model-b.service"


def test_python_robot_adapter_rejects_wrong_action_telemetry_width() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["telemetry"]["action"]["names"] = ["too_short"]
    with pytest.raises(ValueError, match="telemetry.action.names"):
        parse_recipe(raw)


def test_python_robot_adapter_rejects_invalid_numerical_tolerance() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["action"]["numerical_tolerance"] = -1
    with pytest.raises(ValueError, match="numerical_tolerance"):
        parse_recipe(raw)

    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["action"]["numerical_tolerance"] = [1e-6]
    with pytest.raises(ValueError, match="numerical_tolerance"):
        parse_recipe(raw)


def test_python_robot_adapter_accepts_configured_prompt_list() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["task_prompts"] = ["pick the ball", "put it back"]
    recipe = parse_recipe(raw)
    assert recipe.robot.client.config["task_prompts"] == ["pick the ball", "put it back"]

    raw["robot"]["client"]["config"]["task_prompts"] = [""]
    with pytest.raises(ValueError, match="task_prompts"):
        parse_recipe(raw)


def test_python_robot_adapter_accepts_large_formal_task_registry() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["task_prompts"] = [
        f"formal task prompt {index}" for index in range(110)
    ]
    recipe = parse_recipe(raw)
    assert len(recipe.robot.client.config["task_prompts"]) == 110

    raw["robot"]["client"]["config"]["task_prompts"] = [
        f"task {index}" for index in range(1001)
    ]
    with pytest.raises(ValueError, match="1 到 1000"):
        parse_recipe(raw)

def test_python_robot_adapter_accepts_configurable_async_scheduler() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["control"].update(
        {
            "inference_mode": "asynchronous",
            "action_steps": 2,
            "asynchronous": {"request_after_steps": 1},
        }
    )
    recipe = parse_recipe(raw)
    control = recipe.robot.client.config["control"]
    assert control["inference_mode"] == "asynchronous"
    assert control["action_steps"] == 2
    assert control["asynchronous"]["request_after_steps"] == 1


def test_python_robot_adapter_rejects_async_request_after_chunk_end() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["control"].update(
        {
            "inference_mode": "asynchronous",
            "action_steps": 2,
            "asynchronous": {"request_after_steps": 2},
        }
    )
    with pytest.raises(ValueError, match="action_steps-1"):
        parse_recipe(raw)


def test_python_robot_adapter_accepts_adapter_backed_dry_run_without_synthetic_inputs() -> None:
    raw = python_adapter_recipe()
    config = raw["robot"]["client"]["config"]
    config["dry_run_observation_source"] = "adapter"
    config.pop("dry_run_observations")
    config["control"]["dry_run_rate_hz"] = 5
    recipe = parse_recipe(raw)
    assert recipe.robot.client.config["dry_run_observation_source"] == "adapter"


def test_python_robot_adapter_accepts_absolute_vendor_module_search_paths() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["adapter"]["module_search_paths"] = ["/opt/vendor/sdk"]
    recipe = parse_recipe(raw)
    assert recipe.robot.client.config["adapter"]["module_search_paths"] == ["/opt/vendor/sdk"]


def test_python_robot_adapter_rejects_relative_vendor_module_search_path() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["adapter"]["module_search_paths"] = ["relative/sdk"]
    with pytest.raises(ValueError, match="module_search_paths"):
        parse_recipe(raw)


def test_python_robot_adapter_rejects_unknown_dry_run_observation_source() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["dry_run_observation_source"] = "camera_magic"
    with pytest.raises(ValueError, match="dry_run_observation_source"):
        parse_recipe(raw)


def test_python_robot_adapter_examples_are_valid() -> None:
    raw = raw_recipe()
    raw["robot"]["client"] = {
        "host": "robot",
        **json.loads(PYTHON_ADAPTER_CLIENT_PATH.read_text(encoding="utf-8")),
    }
    if os.name == "nt":
        adapter = raw["robot"]["client"]["config"]["adapter"]
        adapter["source_file"] = str(PYTHON_ADAPTER_SOURCE_PATH.parent / Path(adapter["source_file"]).name)
    recipe = parse_recipe(raw)
    assert recipe.robot.client.builtin == "python_adapter"
    compile(PYTHON_ADAPTER_SOURCE_PATH.read_text(encoding="utf-8"), str(PYTHON_ADAPTER_SOURCE_PATH), "exec")


def test_builtin_robot_client_rejects_ambiguous_command() -> None:
    raw = python_adapter_recipe()
    raw["robot"]["client"]["command"] = ["python3", "legacy_client.py"]
    with pytest.raises(ValueError, match="自动生成"):
        parse_recipe(raw)


def test_recipe_store_uses_private_permissions(tmp_path: Path) -> None:
    store = RecipeStore(tmp_path / "recipes")
    description = store.save(raw_recipe())
    path = tmp_path / "recipes" / "robot-a-vla.json"
    assert description["version"] == 2
    assert store.get("robot-a-vla")["hosts"]["model"]["auth"]["password"]
    assert is_private(path)
    assert is_private(path.parent)


def test_recipe_store_describes_local_model_without_auth(tmp_path: Path) -> None:
    robot = parse_robot_config(json.loads(ROBOT_CONFIG_PATH.read_text(encoding="utf-8")))
    model = parse_model_config(json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8")))
    recipe = compose_recipe(robot, model)
    description = RecipeStore(tmp_path / "recipes").save(recipe.model_dump(mode="json"))
    assert description["auth"]["model"] == {
        "connection": "local",
        "type": None,
        "configured": False,
    }


def test_component_config_stores_are_separate_and_private(tmp_path: Path) -> None:
    robot, model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    robot_store = DeploymentConfigStore(tmp_path / "configs", "robot")
    model_store = DeploymentConfigStore(tmp_path / "configs", "model")
    robot_store.save(robot.model_dump(mode="json"))
    model_store.save(model.model_dump(mode="json"))

    assert robot_store.get("robot-a")["kind"] == "robot"
    assert model_store.get("vla-a")["kind"] == "model"
    assert is_private(tmp_path / "configs" / "robot" / "robot-a.json")
    assert is_private(tmp_path / "configs" / "model" / "vla-a.json")
    with pytest.raises(ValueError, match="仅接受 robot"):
        robot_store.save(model.model_dump(mode="json"))


def test_component_config_store_discovers_project_configs_and_saved_override(tmp_path: Path) -> None:
    robot, _model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    project = tmp_path / "project-configs"
    project.mkdir()
    (project / "custom-name.json").write_text(
        json.dumps(robot.model_dump(mode="json")), encoding="utf-8"
    )
    store = DeploymentConfigStore(
        tmp_path / "cache", "robot", discovery_roots=[project]
    )
    assert store.get("robot-a")["config_id"] == "robot-a"
    assert store.list()[0]["source"] == "project"
    assert store.get_discovered("robot-a")["name"] == robot.name
    assert store.list_discovered()[0]["source"] == "project"

    saved = robot.model_copy(update={"name": "Saved robot"})
    store.save(saved.model_dump(mode="json"))
    listed = store.list()
    assert len([item for item in listed if item["configId"] == "robot-a"]) == 1
    assert listed[0]["source"] == "saved"
    assert store.get("robot-a")["name"] == "Saved robot"
    assert store.get_discovered("robot-a")["name"] == robot.name
    assert store.list_discovered()[0]["name"] == robot.name


def test_password_ssh_transport_keeps_password_out_of_argv(tmp_path: Path) -> None:
    host = parse_recipe(raw_recipe()).hosts["model"]
    runner = RecipeSshRunner(host, tmp_path / "known_hosts", tmp_path / "askpass")
    if os.name == "nt":
        with pytest.raises(ValueError, match="SSH 密钥"):
            runner.base_command()
        assert not (tmp_path / "askpass" / "ssh-askpass").exists()
        return
    command, environment = runner.base_command()
    assert "CHANGE_ME_MODEL_PASSWORD" not in " ".join(command)
    assert environment["EMBODIT_RECIPE_SSH_PASSWORD"] == "CHANGE_ME_MODEL_PASSWORD"
    assert environment["SSH_ASKPASS_REQUIRE"] == "force"
    assert any("ControlMaster=auto" in item for item in command)


def test_password_ssh_transport_can_execute_with_resolved_auth(tmp_path: Path, monkeypatch) -> None:
    host = parse_recipe(raw_recipe()).hosts["model"]
    runner = RecipeSshRunner(host, tmp_path / "known_hosts", tmp_path / "askpass")
    captured = {}

    class Completed:
        returncode = 0
        stdout = b"ok\n"
        stderr = b""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return Completed()

    monkeypatch.setattr("deploy.transport.subprocess.run", fake_run)
    if os.name == "nt":
        with pytest.raises(ValueError, match="SSH 密钥"):
            runner.run(["python3", "-c", "print('ok')"])
        assert not captured
        return
    result = runner.run(["python3", "-c", "print('ok')"])
    assert result.stdout == "ok\n"
    assert captured["kwargs"]["start_new_session"] is True
    assert "CHANGE_ME_MODEL_PASSWORD" not in " ".join(captured["command"])


def test_local_runner_executes_model_commands_without_ssh() -> None:
    runner = LocalCommandRunner()
    if os.name == "nt":
        with pytest.raises(ValueError, match="Linux/systemd"):
            runner.run(["python3", "-c", "print('test')"])
        return
    result = runner.run(
        ["python3", "-c", "import sys; print(sys.stdin.buffer.read().decode().upper())"],
        input_data=b"embodit",
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "EMBODIT"


def test_orchestration_uses_local_runner_for_local_model(tmp_path: Path) -> None:
    robot = parse_robot_config(json.loads(ROBOT_CONFIG_PATH.read_text(encoding="utf-8")))
    model = parse_model_config(json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8")))
    orchestration = DeploymentOrchestration(compose_recipe(robot, model), tmp_path)
    assert isinstance(orchestration.model_runner, LocalCommandRunner)
    assert isinstance(orchestration.robot_runner, RecipeSshRunner)


def test_orchestration_uses_local_runner_for_local_robot(tmp_path: Path) -> None:
    raw = raw_recipe()
    raw["hosts"]["robot"] = {
        "connection": "local",
        "address": "127.0.0.1",
        "user": "embodit",
        "service_manager": "user",
    }
    orchestration = DeploymentOrchestration(parse_recipe(raw), tmp_path)
    assert isinstance(orchestration.robot_runner, LocalCommandRunner)
    assert isinstance(orchestration.model_runner, RecipeSshRunner)


def test_remote_wrapper_enables_nounset_after_sourcing_setup() -> None:
    script = RemoteServiceManager._wrapper(
        CommandSpec(command=["/usr/bin/true"], setup=["/opt/ros/noetic/setup.bash"]),
        {},
    )
    lines = script.splitlines()
    assert lines[:4] == [
        "#!/usr/bin/env bash",
        "set -eo pipefail",
        "source /opt/ros/noetic/setup.bash",
        "set -u",
    ]


def test_ros_command_enables_nounset_after_sourcing_setup(tmp_path: Path) -> None:
    captured = {}

    class CaptureRunner:
        def run(self, args, **kwargs):
            captured["args"] = args
            return RemoteResult(0, "")

    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: CaptureRunner(),
    )
    orchestration._run_ros(["ros2", "node", "list"])
    bootstrap = captured["args"][4]
    assert bootstrap.startswith('set -eo pipefail; count="$1"')
    assert 'source "$1" >&2; shift; done; set -u; env_count=' in bootstrap


def test_ros1_topic_rate_uses_remote_timeout_and_unbuffered_output(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.recipe.robot.ros.version = 1
    topic = orchestration.recipe.robot.readiness.topics[0]
    topic.sample_seconds = 1.5
    captured = {}

    def fake_run_ros(command, timeout=15):
        captured["command"] = command
        captured["timeout"] = timeout
        return RemoteResult(124, "average rate: 250.0\n")

    orchestration._run_ros = fake_run_ros
    orchestration._check_topic_rates()
    assert captured["command"] == [
        "env", "PYTHONUNBUFFERED=1", "timeout", "--signal=INT", "1.5s",
        "rostopic", "hz", "-w", "5", topic.name,
    ]
    assert captured["timeout"] == 4.5


def test_ros_topic_observability_checks_topics_in_parallel(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    template = orchestration.recipe.robot.readiness.topics[0]
    orchestration.recipe.robot.readiness.topics = [
        template.model_copy(update={"name": f"/camera_{index}"})
        for index in range(3)
    ]
    lock = threading.Lock()
    release = threading.Event()
    active = 0
    peak = 0

    def check_freshness(_topic):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 3:
                release.set()
        assert release.wait(timeout=1)
        with lock:
            active -= 1

    orchestration._check_single_topic_freshness = check_freshness
    orchestration._check_single_topic_rate = lambda _topic: None

    orchestration._check_topic_observability()

    assert peak == 3


def test_tunnel_credential_python_snippets_are_valid(tmp_path: Path) -> None:
    class CredentialRunner:
        def __init__(self, host_name: str):
            self.host_name = host_name
            self.calls = []

        def run(self, args, **kwargs):
            self.calls.append((args, kwargs))
            if args[:2] == ["python3", "-c"]:
                compile(args[2], f"<{self.host_name}-credential-script>", "exec")
                if "ssh-keygen" in args[2]:
                    return RemoteResult(0, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKey test\n")
            return RemoteResult(0, "")

    runners = {}

    def runner_factory(name, _host):
        runners[name] = CredentialRunner(name)
        return runners[name]

    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=runner_factory,
    )
    orchestration._robot_home = "/home/robot"
    orchestration._model_home = "/home/model"
    orchestration._ensure_tunnel_credentials()

    model_installer = runners[orchestration.model_host_name].calls[0]
    assert model_installer[1]["input_data"].startswith(b'restrict,port-forwarding,permitopen="')
    robot_scripts = [call[0][2] for call in runners[orchestration.robot_host_name].calls]
    assert any("ssh-keygen" in script for script in robot_scripts)
    assert any("ssh-keyscan" in script for script in robot_scripts)


def test_orchestration_runs_fixed_order_and_finishes_in_dry_run(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.start()
    orchestration._thread.join(timeout=2)
    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.calls == [
        "precheck", "tunnel_credentials", "model", "model_health", "tunnel", "tunnel_health",
        "ros", "ros_readiness", "power_on", "initial_pose", "client", "client_health", "monitor",
    ]
    assert all(step["status"] == "passed" for step in orchestration.steps)


def test_recipe_default_live_cannot_bypass_dry_run(tmp_path: Path) -> None:
    raw = raw_recipe()
    raw["runtime"]["default_mode"] = "live"
    orchestration = HarnessOrchestration(
        parse_recipe(raw),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )

    orchestration.start()
    orchestration._thread.join(timeout=2)

    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.mode == "dry_run"


def test_orchestration_can_prepare_model_then_start_prompted_dry_run(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.prepare_model()
    orchestration._thread.join(timeout=2)
    assert orchestration.state == OrchestrationState.MODEL_READY
    assert orchestration.calls == ["precheck", "model", "model_health"]

    # The harness records calls but does not materialize service state like the real implementation.
    orchestration.components["model"]["active"] = True
    orchestration.start(task_prompt="pick up the red block")
    orchestration._thread.join(timeout=2)
    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.recipe.robot.client.config["task_prompt"] == "pick up the red block"
    assert orchestration.calls == [
        "precheck", "model", "model_health", "robot_precheck", "tunnel_credentials", "tunnel", "tunnel_health",
        "ros", "ros_readiness", "power_on", "initial_pose", "client", "client_health", "monitor",
    ]


def test_robot_connection_starts_observation_without_model_tunnel_or_actions(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )

    orchestration.connect_robot()
    orchestration._thread.join(timeout=2)

    assert orchestration.state == OrchestrationState.ROBOT_READY
    assert orchestration.mode == "observe"
    assert orchestration.components["model"]["active"] is False
    assert orchestration.calls == [
        "robot_precheck", "ros", "ros_readiness", "client", "client_health", "monitor",
    ]
    assert "model" not in orchestration.calls
    assert "tunnel" not in orchestration.calls
    assert "initial_pose" not in orchestration.calls
    assert "power_on" not in orchestration.calls


def test_robot_observation_can_prepare_model_then_upgrade_to_dry_run(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.mode = "observe"
    orchestration.components["ros"]["active"] = True
    orchestration.components["client"]["active"] = True

    orchestration.prepare_model()
    operation = orchestration._operation_thread
    if operation is not None:
        operation.join(timeout=2)
    orchestration.components["model"]["active"] = True

    assert orchestration.state == OrchestrationState.ROBOT_READY
    assert orchestration.calls == ["precheck", "model", "model_health"]

    orchestration.start(task_prompt="pick the object")
    orchestration._thread.join(timeout=2)

    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.mode == "dry_run"
    assert orchestration.recipe.robot.client.config["task_prompt"] == "pick the object"
    assert orchestration.calls == [
        "precheck", "model", "model_health", "observation_client_stop",
        "tunnel_credentials", "tunnel", "tunnel_health", "client", "client_health", "monitor",
    ]


def test_robot_observation_can_switch_model_without_dropping_robot(tmp_path: Path) -> None:
    class StoppingManager:
        def __init__(self):
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)

    orchestration = HarnessOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        model_config_id="model-a",
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    previous_manager = StoppingManager()
    orchestration._managers[orchestration.model_host_name] = previous_manager
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.mode = "observe"
    orchestration.components["client"]["active"] = True
    orchestration.components["ros"]["active"] = True
    orchestration.components["model"]["active"] = True
    replacement = python_adapter_recipe()
    replacement["deployment_id"] = "robot-a--model-b"
    replacement["name"] = "Robot A + Model B"
    replacement["model"]["checkpoint"] = "/root/checkpoints/model-b"

    snapshot = orchestration.switch_model(replacement, model_config_id="model-b")
    assert snapshot["state"] == "starting"
    operation = orchestration._operation_thread
    assert operation is not None
    operation.join(timeout=2)

    snapshot = orchestration.snapshot()
    assert snapshot["state"] == "robot_ready"
    assert snapshot["modelConfigId"] == "model-b"
    assert snapshot["components"]["client"]["active"] is True
    assert snapshot["components"]["ros"]["active"] is True
    assert previous_manager.stopped == ["model"]
    assert orchestration.recipe.model.checkpoint == "/root/checkpoints/model-b"
    assert orchestration.calls == ["precheck", "model", "model_health"]


def test_tunnel_credentials_lazily_resolve_missing_host_homes(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    homes = []

    class HomeManager:
        def __init__(self, home):
            self._home = home

        def home(self):
            homes.append(self._home)
            return self._home

    orchestration._managers[orchestration.robot_host_name] = HomeManager("/home/robot")
    orchestration._managers[orchestration.model_host_name] = HomeManager("/home/model")

    with pytest.raises(RuntimeError):
        orchestration._ensure_tunnel_credentials()

    assert orchestration._robot_home == "/home/robot"
    assert orchestration._model_home == "/home/model"
    assert homes == ["/home/robot", "/home/model"]


def test_switching_to_same_active_model_reuses_service(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        model_config_id="model-a",
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.components["client"]["active"] = True
    orchestration.components["model"]["active"] = True

    snapshot = orchestration.switch_model(python_adapter_recipe(), model_config_id="model-a")

    assert snapshot["state"] == "robot_ready"
    assert orchestration._operation_thread is None
    assert orchestration.events[-1]["event"] == "model_reused"


def test_legacy_start_evaluation_from_model_ready_only_starts_dry_run(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.MODEL_READY
    orchestration.components["model"]["active"] = True

    snapshot = orchestration.start_evaluation(task_prompt="pick the blue block")
    assert snapshot["state"] == "starting"
    orchestration._thread.join(timeout=2)

    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.mode == "dry_run"
    assert orchestration.recipe.robot.client.config["task_prompt"] == "pick the blue block"
    assert "model" not in orchestration.calls
    assert orchestration.calls[-1] == "monitor"


def test_failed_live_client_switch_stops_new_client_and_restores_dry_run(
    tmp_path: Path,
) -> None:
    class RecordingManager:
        def __init__(self):
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)

    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = RecordingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration.mode = "dry_run"
    orchestration.components["model"]["active"] = True
    orchestration.components["client"]["active"] = True
    previous_config = json.loads(json.dumps(orchestration.recipe.robot.client.config))
    started_modes = []
    health_checks = 0

    def start_client():
        started_modes.append(orchestration.mode)
        orchestration.components["client"]["active"] = True

    def wait_client_health():
        nonlocal health_checks
        health_checks += 1
        if health_checks == 1:
            raise RuntimeError("new live client unhealthy")
        orchestration.state = OrchestrationState.STOPPED
        orchestration.mode = "mutated-by-health-check"
        orchestration.recipe.robot.client.config = {"mutated": True}

    orchestration._start_client = start_client
    orchestration._wait_client_health = wait_client_health

    orchestration.dry_run_safety = {"passed": True, "rejections": 0, "error": None}
    challenge = orchestration.arm_challenge()
    with pytest.raises(RuntimeError, match="new live client unhealthy"):
        orchestration.promote_live(challenge["phrase"])

    assert manager.stopped == ["client", "client"]
    assert started_modes == ["live", "dry_run"]
    assert orchestration.state == OrchestrationState.DRY_RUN
    assert orchestration.mode == "dry_run"
    assert orchestration.components["client"]["active"] is True
    assert orchestration.recipe.robot.client.config == previous_config


def test_failed_live_client_switch_faults_when_previous_client_cannot_recover(
    tmp_path: Path,
) -> None:
    class RecordingManager:
        def __init__(self):
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)

    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = RecordingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration.mode = "dry_run"
    orchestration.components["model"]["active"] = True
    orchestration.components["client"]["active"] = True
    previous_config = json.loads(json.dumps(orchestration.recipe.robot.client.config))
    started_modes = []

    def start_client():
        started_modes.append(orchestration.mode)
        orchestration.components["client"]["active"] = True

    orchestration._start_client = start_client
    orchestration._wait_client_health = lambda: (_ for _ in ()).throw(
        RuntimeError("client health failed")
    )

    orchestration.dry_run_safety = {"passed": True, "rejections": 0, "error": None}
    challenge = orchestration.arm_challenge()
    with pytest.raises(RuntimeError, match="恢复原 Client 失败"):
        orchestration.promote_live(challenge["phrase"])

    assert manager.stopped == ["client", "client", "client"]
    assert started_modes == ["live", "dry_run"]
    assert orchestration.state == OrchestrationState.FAULT
    assert orchestration.mode == "dry_run"
    assert orchestration.components["client"]["active"] is False
    assert orchestration.components["model"]["active"] is True
    assert orchestration.recipe.robot.client.config == previous_config
    assert "恢复原 Client 失败" in orchestration.last_error


def test_live_requires_fresh_challenge_and_exact_confirmation(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration.mode = "dry_run"
    orchestration.components["client"]["active"] = True

    with pytest.raises(ValueError, match="无效或已过期"):
        orchestration.promote_live("LIVE robot-a--my-vla guessed")

    class RecordingManager:
        def __init__(self):
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)

    manager = RecordingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration._start_client = lambda: orchestration.components["client"].update(active=True)
    orchestration._wait_client_health = lambda: None

    orchestration.dry_run_safety = {"passed": True, "rejections": 0, "error": None}
    challenge = orchestration.arm_challenge()
    snapshot = orchestration.promote_live(challenge["phrase"])

    assert snapshot["state"] == "running"
    assert snapshot["mode"] == "live"
    assert manager.stopped == ["client"]
    with pytest.raises(ValueError, match="无效或已过期"):
        orchestration.promote_live(challenge["phrase"])


def test_cli_live_confirmation_rejects_noninteractive_input() -> None:
    class LiveItem:
        def __init__(self):
            self.challenge_requests = 0

        def arm_challenge(self):
            self.challenge_requests += 1
            return {"phrase": "LIVE demo ABC123", "expiresInSeconds": 60}

    item = LiveItem()
    with pytest.raises(ValueError, match="交互式终端"):
        promote_live_interactively(item, input_stream=io.StringIO("LIVE demo ABC123\n"))
    assert item.challenge_requests == 0


def test_cli_live_mode_fails_before_starting_services_without_tty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recipe_path = tmp_path / "recipe.json"
    recipe_path.write_text(json.dumps(raw_recipe()), encoding="utf-8")
    constructed = False

    def construct(*_args, **_kwargs):
        nonlocal constructed
        constructed = True
        raise AssertionError("orchestration must not be constructed")

    monkeypatch.setattr(deploy_cli, "DeploymentOrchestration", construct)
    monkeypatch.setattr(deploy_cli.sys, "argv", [
        "embodit-recipe", "run", str(recipe_path), "--mode", "live",
    ])
    monkeypatch.setattr(deploy_cli.sys, "stdin", io.StringIO())

    with pytest.raises(SystemExit) as exit_info:
        deploy_cli.main()

    assert exit_info.value.code == 2
    assert constructed is False


def test_cli_live_confirmation_forwards_exact_server_phrase() -> None:
    class InteractiveInput(io.StringIO):
        def isatty(self):
            return True

    class LiveItem:
        def __init__(self):
            self.confirmations = []

        def arm_challenge(self):
            return {"phrase": "LIVE demo ABC123", "expiresInSeconds": 60}

        def promote_live(self, confirmation):
            self.confirmations.append(confirmation)
            return {"state": "running", "mode": "live"}

    item = LiveItem()
    output = io.StringIO()
    snapshot = promote_live_interactively(
        item,
        input_stream=InteractiveInput("LIVE demo ABC123\n"),
        output_stream=output,
    )

    assert snapshot == {"state": "running", "mode": "live"}
    assert item.confirmations == ["LIVE demo ABC123\n"]
    assert "LIVE demo ABC123" in output.getvalue()


def test_prompt_can_change_while_model_stays_ready(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.MODEL_READY
    orchestration.components["model"]["active"] = True
    snapshot = orchestration.update_task_prompt("put the block in the tray")
    assert snapshot["state"] == "model_ready"
    assert snapshot["components"]["model"]["active"] is True
    assert orchestration.recipe.robot.client.config["task_prompt"] == "put the block in the tray"
    assert orchestration.events[-1]["event"] == "prompt_updated"
    assert orchestration.events[-1]["clientRestarted"] is False


def test_python_adapter_prompt_hot_reload_does_not_restart_client(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = CapturingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration.components["model"]["active"] = True
    orchestration.components["client"]["active"] = True

    snapshot = orchestration.update_task_prompt("place the red cube in the tray")

    assert snapshot["state"] == "dry_run"
    assert snapshot["components"]["client"]["active"] is True
    control_payload = next(
        payload for path, (payload, _mode) in manager.files.items()
        if path.endswith("python_robot_client.control.json")
    )
    assert json.loads(control_payload)["task_prompt"] == "place the red cube in the tray"
    assert orchestration.events[-1]["clientRestarted"] is False
    assert orchestration.events[-1]["hotReloaded"] is True


def test_dry_run_scheduler_change_is_deferred_without_client_restart(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.DRY_RUN
    orchestration.components["model"]["active"] = True
    orchestration.components["client"]["active"] = True

    snapshot = orchestration.update_action_scheduler(
        mode="asynchronous",
        action_steps=2,
        request_after_steps=1,
    )

    assert snapshot["state"] == "dry_run"
    assert snapshot["components"]["client"]["active"] is True
    assert snapshot["scheduler"]["mode"] == "asynchronous"
    assert orchestration.events[-1]["clientRestarted"] is False
    assert orchestration.events[-1]["effectiveOnNextLive"] is True


def test_pose_record_captures_robot_state_without_model(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.components["client"]["active"] = True
    orchestration.live_preview = {
        "capturedMonotonicNs": 123,
        "state": {
            "values": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
            "names": [f"joint_{index}" for index in range(6)],
            "units": ["rad"] * 6,
        },
        "cameras": [{"key": "camera", "dataUrl": "ignored"}],
    }
    orchestration.model_io = None
    orchestration._refresh_python_adapter_live_preview = lambda: None

    snapshot = orchestration.record_pose("实验起点")
    assert snapshot["robotState"] == orchestration.live_preview["state"]
    assert snapshot["recordedPoses"] == [
        {
            "poseId": snapshot["recordedPoses"][0]["poseId"],
            "name": "实验起点",
            "values": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
            "names": [f"joint_{index}" for index in range(6)],
            "units": ["rad"] * 6,
            "createdNs": snapshot["recordedPoses"][0]["createdNs"],
        }
    ]
    assert "cameras" not in snapshot["recordedPoses"][0]
    assert orchestration.events[-1]["stateSource"] == "livePreview"
    assert snapshot["poseStorage"] == {
        "persistent": True,
        "path": str((tmp_path / "poses.json").resolve()),
        "count": 1,
    }
    stored = json.loads((tmp_path / "poses.json").read_text(encoding="utf-8"))
    assert stored["version"] == 1
    assert stored["poses"] == snapshot["recordedPoses"]

    reloaded = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    assert reloaded.snapshot()["recordedPoses"] == snapshot["recordedPoses"]

    pose_id = snapshot["recordedPoses"][0]["poseId"]
    deleted = orchestration.delete_pose(pose_id)
    assert deleted["recordedPoses"] == []
    assert json.loads((tmp_path / "poses.json").read_text(encoding="utf-8"))["poses"] == []


def test_hardware_replay_restores_observation_client_after_completion(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.mode = "observe"
    orchestration.components["client"]["active"] = True
    replay_payloads = []

    def fake_start_client(*, replay_payload=None):
        if replay_payload is not None:
            replay_payloads.append(replay_payload)
        orchestration.components["client"]["active"] = True

    def fake_refresh():
        orchestration.hardware_replay["status"] = "finished"
        orchestration.hardware_replay["framesApplied"] = 2

    orchestration._start_client = fake_start_client
    orchestration._wait_client_health = lambda: None
    orchestration._refresh_python_adapter_model_io = fake_refresh
    replay = {
        "dataset": "/data/demo.hdf5",
        "episodeIndex": 3,
        "startFrame": 1,
        "endFrame": 3,
        "fps": 10,
        "action": {
            "names": [f"joint_{index}" for index in range(6)],
            "values": [[0.0] * 6, [0.1] * 6],
        },
    }

    orchestration.request_hardware_replay(replay, move_to_start_duration_s=0.1)
    thread = orchestration._operation_thread
    assert thread is not None
    thread.join(timeout=2)

    snapshot = orchestration.snapshot()
    assert thread.is_alive() is False
    assert snapshot["state"] == "robot_ready"
    assert snapshot["mode"] == "observe"
    assert snapshot["components"]["client"]["active"] is True
    assert snapshot["hardwareReplay"]["status"] == "finished"
    assert snapshot["hardwareReplay"]["framesApplied"] == 2
    assert len(replay_payloads) == 1
    assert replay_payloads[0]["actions"] == replay["action"]["values"]


def test_python_adapter_replay_readiness_accepts_action_phase(tmp_path: Path) -> None:
    class ReplayReadyRunner:
        def __init__(self):
            self.calls = []

        def run(self, args, **_kwargs):
            self.calls.append(args)
            if len(args) >= 3 and "Path.home" in args[2]:
                return RemoteResult(0, "/home/robot\n")
            return RemoteResult(
                0,
                json.dumps({"status": "moving_to_start", "mode": "replay"}),
            )

    runner = ReplayReadyRunner()
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: runner,
    )
    orchestration.mode = "replay"

    orchestration._wait_python_adapter_client_ready()

    readiness_call = runner.calls[-1]
    assert readiness_call[-1] == "replay"
    assert orchestration.client_runtime["status"] == "moving_to_start"


def test_registry_scopes_persisted_poses_by_robot_config(tmp_path: Path) -> None:
    registry = OrchestrationRegistry(
        tmp_path / "orchestrations",
        pose_root=tmp_path / "outputs" / "deployment-poses",
    )
    orchestration = registry.create(python_adapter_recipe(), robot_config_id="robot-a")

    assert orchestration.pose_path == (tmp_path / "outputs" / "deployment-poses" / "robot-a.json").resolve()


def test_pose_record_requires_robot_observation_link_not_model_io(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.model_io = {
        "input": {
            "state": {
                "values": [0.1] * 6,
                "names": [f"joint_{index}" for index in range(6)],
                "units": ["rad"] * 6,
            }
        }
    }

    with pytest.raises(ValueError, match="本体观测链路尚未连接"):
        orchestration.record_pose("不应记录")


def test_pose_move_rejects_concurrent_deployment_transition(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.components["client"]["active"] = True
    orchestration.recorded_poses = [
        {"poseId": "pose-a", "name": "起点", "values": [0.0] * 6, "names": [], "units": [], "createdNs": 1}
    ]
    orchestration._maintenance.set()

    with pytest.raises(ValueError, match="部署切换正在进行"):
        orchestration.move_to_recorded_pose("pose-a")


def test_failed_pose_move_is_recorded_for_execution_log(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.ROBOT_READY
    orchestration.components["client"]["active"] = True
    orchestration.recorded_poses = [
        {
            "poseId": "pose-a",
            "name": "起点",
            "values": [0.0] * 6,
            "names": [],
            "units": [],
            "createdNs": 1,
        }
    ]

    class PoseManager(CapturingManager):
        def stop(self, _component):
            pass

    orchestration._managers[orchestration.robot_host_name] = PoseManager()
    orchestration._run_robot_environment = lambda *_args, **_kwargs: RemoteResult(
        1, "", "simulated pose failure"
    )
    orchestration._start_client = lambda: orchestration.components["client"].update(active=True)
    orchestration._wait_client_health = lambda: None

    with pytest.raises(RuntimeError, match="simulated pose failure"):
        orchestration.move_to_recorded_pose("pose-a")

    event = orchestration.events[-1]
    assert event["event"] == "pose_move_failed"
    assert event["name"] == "起点"
    assert "simulated pose failure" in event["reason"]
    assert "simulated pose failure" in orchestration.last_error


def test_failed_dry_run_returns_to_model_ready_without_stopping_model(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
        fail_at="client_health",
    )

    class RecordingManager:
        def __init__(self): self.stopped = []
        def stop(self, component): self.stopped.append(component)

    robot_manager = RecordingManager()
    model_manager = RecordingManager()
    orchestration._managers[orchestration.robot_host_name] = robot_manager
    orchestration._managers[orchestration.model_host_name] = model_manager
    orchestration.state = OrchestrationState.MODEL_READY
    for component in ("model", "tunnel", "ros", "client"):
        orchestration.components[component]["active"] = True

    orchestration.start()
    orchestration._thread.join(timeout=2)

    assert orchestration.state == OrchestrationState.MODEL_READY
    assert "failed at client_health" in orchestration.last_error
    assert robot_manager.stopped == ["client", "ros", "tunnel"]
    assert model_manager.stopped == []
    assert orchestration.components["model"]["active"] is True


def test_stop_evaluation_returns_to_dry_run_without_stopping_model_stack(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )

    class RecordingManager:
        def __init__(self): self.stopped = []
        def stop(self, component): self.stopped.append(component)

    manager = RecordingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.RUNNING
    orchestration.mode = "live"
    for component in ("model", "tunnel", "ros", "client"):
        orchestration.components[component]["active"] = True

    def start_client():
        orchestration._called("client")
        orchestration.components["client"]["active"] = True

    orchestration._start_client = start_client
    snapshot = orchestration.stop_evaluation()

    assert snapshot["state"] == "dry_run"
    assert orchestration.mode == "dry_run"
    assert manager.stopped == ["client"]
    assert orchestration.calls == ["结束评测 hold", "client", "client_health"]
    assert all(orchestration.components[name]["active"] for name in ("model", "tunnel", "ros", "client"))


def test_stop_evaluation_request_returns_while_dry_run_recovery_continues(tmp_path: Path) -> None:
    class BlockingManager:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)
            self.started.set()
            assert self.release.wait(timeout=2)

    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = BlockingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.RUNNING
    orchestration.mode = "live"
    for component in ("model", "tunnel", "ros", "client"):
        orchestration.components[component]["active"] = True

    def start_client():
        orchestration._called("client")
        orchestration.components["client"]["active"] = True

    orchestration._start_client = start_client
    snapshot = orchestration.request_stop_evaluation()

    assert snapshot["state"] == "stopping"
    assert snapshot["currentStep"] in {"evaluation_hold", "evaluation_client_stop"}
    assert manager.started.wait(timeout=1)
    assert snapshot["components"]["model"]["active"] is True
    manager.release.set()
    operation = orchestration._operation_thread
    assert operation is not None
    operation.join(timeout=2)
    snapshot = orchestration.snapshot()
    assert snapshot["state"] == "dry_run"
    assert snapshot["currentStep"] is None
    assert manager.stopped == ["client"]
    assert snapshot["components"]["model"]["active"] is True


def test_orchestration_failure_is_reported_as_fault(tmp_path: Path) -> None:
    orchestration = HarnessOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
        fail_at="tunnel_health",
    )
    orchestration.start()
    orchestration._thread.join(timeout=2)
    assert orchestration.state == OrchestrationState.FAULT
    assert "failed at tunnel_health" in orchestration.last_error
    assert orchestration.steps[-1]["status"] == "failed"


def test_fault_with_active_components_must_be_cleaned_before_restart(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.state = OrchestrationState.FAULT
    orchestration.components["model"]["active"] = True

    with pytest.raises(ValueError, match="仍有活动组件"):
        orchestration.start()
    with pytest.raises(ValueError, match="仍有活动组件"):
        orchestration.prepare_model()


def test_registry_treats_fault_with_active_components_as_active(tmp_path: Path) -> None:
    registry = OrchestrationRegistry(tmp_path)
    existing = registry.create(raw_recipe())
    existing.state = OrchestrationState.FAULT
    existing.components["model"]["active"] = True

    with pytest.raises(ValueError, match="已有活动编排"):
        registry.create(raw_recipe())


def test_registry_rejects_parallel_active_deployment_ids(tmp_path: Path) -> None:
    registry = OrchestrationRegistry(tmp_path)
    existing = registry.create(raw_recipe())
    existing.state = OrchestrationState.MODEL_READY
    existing.components["model"]["active"] = True
    replacement = raw_recipe()
    replacement["deployment_id"] = "robot-a--another-model"

    with pytest.raises(ValueError, match="复用当前本体/模型会话"):
        registry.create(replacement)


def test_registry_stop_all_cleans_fault_with_active_components(tmp_path: Path) -> None:
    class RecordingManager:
        def __init__(self):
            self.stopped = []

        def stop(self, component):
            self.stopped.append(component)

    registry = OrchestrationRegistry(tmp_path)
    item = registry.create(raw_recipe())
    manager = RecordingManager()
    item._managers[item.robot_host_name] = manager
    item.state = OrchestrationState.FAULT
    item.components["client"]["active"] = True

    registry.stop_all()

    assert manager.stopped == ["client"]
    assert item.components["client"]["active"] is False


def test_disconnect_request_returns_progress_before_remote_stop_finishes(tmp_path: Path) -> None:
    class BlockingManager:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.stopped = []

        def stop_many(self, components):
            self.stopped.append(list(components))
            self.started.set()
            assert self.release.wait(timeout=2)

    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = BlockingManager()
    orchestration._managers[orchestration.robot_host_name] = manager
    orchestration.state = OrchestrationState.DRY_RUN
    for component in ("model", "tunnel", "ros", "client"):
        orchestration.components[component]["active"] = True

    snapshot = orchestration.request_disconnect_robot()

    assert snapshot["state"] == "stopping"
    assert snapshot["currentStep"] == "robot_disconnect"
    assert manager.started.wait(timeout=1)
    assert orchestration.components["model"]["active"] is True
    manager.release.set()
    operation = orchestration._operation_thread
    assert operation is not None
    operation.join(timeout=2)
    snapshot = orchestration.snapshot()
    assert snapshot["state"] == "model_ready"
    assert snapshot["currentStep"] is None
    assert manager.stopped == [["client", "ros", "tunnel"]]
    assert snapshot["components"]["model"]["active"] is True


def test_lightweight_snapshot_omits_model_camera_payload(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.model_io = {
        "input": {
            "cameras": [{"key": "head", "label": "Head", "dataUrl": "data:image/jpeg;base64,AAAA"}],
            "state": {"values": [0.0]},
        },
        "output": {"action": {"chunk": [[0.0]]}},
    }

    full = orchestration.snapshot()
    light = orchestration.snapshot(include_model_images=False)

    assert full["modelIo"]["input"]["cameras"][0]["dataUrl"].startswith("data:image")
    assert "dataUrl" not in light["modelIo"]["input"]["cameras"][0]
    assert light["modelIo"]["input"]["state"] == {"values": [0.0]}


def test_snapshot_downsamples_trajectory_history_for_ui(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    planned = [{"tNs": index, "values": [float(index)]} for index in range(2000)]
    state = [{"tNs": index, "values": [float(index)]} for index in range(100)]
    orchestration.trajectory_history = {
        "windowSeconds": 60.0,
        "names": ["joint_1"],
        "planned": planned,
        "state": state,
        "executed": [],
    }

    compact = orchestration.snapshot()
    full = orchestration.snapshot(trajectory_max_points=None)

    compact_planned = compact["trajectoryHistory"]["planned"]
    assert len(compact_planned) == 360
    assert compact_planned[0] == planned[0]
    assert compact_planned[-1] == planned[-1]
    assert compact["trajectoryHistory"]["state"] == state
    assert len(full["trajectoryHistory"]["planned"]) == 2000


def test_recording_uses_primary_camera_or_first_configured_camera(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    telemetry = {
        "cameras": [
            {"key": "left_wrist", "label": "Left wrist"},
            {"key": "head", "label": "Head camera", "role": "primary"},
        ]
    }

    assert orchestration._recording_camera_spec(telemetry) == ("head", "Head camera")
    assert orchestration._recording_camera_spec({"cameras": telemetry["cameras"][:1]}) == (
        "left_wrist",
        "Left wrist",
    )


def test_builtin_ros2_client_is_materialized_on_robot(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = CapturingManager()
    orchestration._managers["robot"] = manager
    orchestration._start_client()
    assert any(path.endswith("ros2_robot_client.py") for path in manager.files)
    assert any(path.endswith("ros2_robot_client.json") and mode == 0o600 for path, (_, mode) in manager.files.items())
    component, spec, environment = manager.started
    assert component == "client"
    assert spec.command[0] == "python3"
    assert environment["EMBODIT_DEPLOYMENT_MODE"] == "dry_run"


def test_python_adapter_runtime_is_materialized_on_robot(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(python_adapter_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    orchestration.recipe.robot.client.config["task_prompt"] = "move the object"
    source_file = tmp_path / "vendor_adapter.py"
    source_file.write_text("class RobotAdapter: pass\n", encoding="utf-8")
    orchestration.recipe.robot.client.config["adapter"]["source_file"] = str(source_file)
    orchestration.recipe.robot.client.config["adapter"].pop("source_path")
    manager = CapturingManager()
    orchestration._managers["robot"] = manager
    orchestration._start_client()

    assert any(path.endswith("python_robot_client.py") for path in manager.files)
    assert any(path.endswith("python_adapter/vendor_adapter.py") for path in manager.files)
    status_payload, status_mode = next(
        value for path, value in manager.files.items() if path.endswith("python_robot_client.status.json")
    )
    preview_payload, preview_mode = next(
        value for path, value in manager.files.items() if path.endswith("python_robot_client.preview.json")
    )
    control_payload, control_mode = next(
        value for path, value in manager.files.items() if path.endswith("python_robot_client.control.json")
    )
    config_payload, config_mode = next(
        value for path, value in manager.files.items() if path.endswith("python_robot_client.json")
    )
    generated = json.loads(config_payload)
    assert status_payload == b'{"status":"pending"}\n'
    assert status_mode == 0o600
    assert preview_payload == b'{"status":"pending"}\n'
    assert preview_mode == 0o600
    assert json.loads(control_payload)["task_prompt"] == "move the object"
    assert control_mode == 0o600
    assert config_mode == 0o600
    assert generated["task_prompt"] == "move the object"
    assert generated["model"]["endpoint"] == "http://127.0.0.1:8000"
    assert generated["preview_status_path"].endswith("/python_robot_client.preview.json")
    assert generated["runtime_control_path"].endswith("/python_robot_client.control.json")
    assert generated["adapter"]["source_path"].endswith("/python_adapter")
    assert "source_file" not in generated["adapter"]
    component, spec, environment = manager.started
    assert component == "client"
    assert spec.command[0] == "/usr/bin/python3"
    assert environment["EMBODIT_DEPLOYMENT_MODE"] == "dry_run"


def test_python_model_runner_is_materialized_on_model_host(tmp_path: Path) -> None:
    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = CapturingManager()
    orchestration._managers["model"] = manager
    orchestration._start_model()

    assert any(path.endswith("model_runner.py") for path in manager.files)
    config_payload, config_mode = next(
        value for path, value in manager.files.items() if path.endswith("model_runner.json")
    )
    generated = json.loads(config_payload)
    assert config_mode == 0o600
    assert generated["entrypoint"] == "my_vla:MyVLA"
    assert generated["checkpoint"] == "/root/checkpoints/my-vla"
    component, spec, _environment = manager.started
    assert component == "model"
    assert spec.restart == "no"
    assert spec.command[0] == "/root/miniconda3/envs/vla/bin/python"
    assert spec.command[-2:] == ["--port", "8000"]


@pytest.mark.parametrize(
    ("provider", "entrypoint", "source_suffix"),
    [
        ("openpi", "model_adapters:OpenPIAdapter", "third_party/models/openpi/src"),
        ("lerobot", "model_adapters:LeRobotAdapter", "third_party/models/lerobot/src"),
        ("starvla", "model_adapters:StarVLAAdapter", "third_party/models/starvla"),
    ],
)
def test_checkpoint_provider_is_materialized_with_pinned_adapter(
    tmp_path: Path,
    provider: str,
    entrypoint: str,
    source_suffix: str,
) -> None:
    raw = raw_recipe()
    raw["model"].update({
        "provider": provider,
        "checkpoint": f"/root/checkpoints/{provider}",
        "workdir": "/root/Embodit",
        "python_executable": f"/root/miniconda3/envs/{provider}/bin/python",
    })
    raw["model"].pop("entrypoint", None)
    orchestration = DeploymentOrchestration(
        parse_recipe(raw),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    manager = CapturingManager()
    orchestration._managers["model"] = manager
    orchestration._start_model()

    assert any(path.endswith("model_adapters.py") for path in manager.files)
    config_payload = next(
        payload for path, (payload, _mode) in manager.files.items() if path.endswith("model_runner.json")
    )
    generated = json.loads(config_payload)
    assert generated["entrypoint"] == entrypoint
    assert generated["checkpoint"] == f"/root/checkpoints/{provider}"
    assert generated["load_kwargs"]["source_path"] == f"/root/Embodit/{source_suffix}"
    assert manager.started[1].command[0].endswith(f"/{provider}/bin/python")


def test_api_validates_saves_and_serves_recipe_example(tmp_path: Path, monkeypatch) -> None:
    import settings

    monkeypatch.setattr(settings, "CACHE_DIR", tmp_path / "cache")
    app = build_app("token", tmp_path, tmp_path)
    validate = _endpoint(app, "/api/deploy/recipes/validate")
    save = _endpoint(app, "/api/deploy/recipes")
    list_recipes = _endpoint(app, "/api/deploy/recipes", method="GET")
    example = _endpoint(app, "/api/deploy/examples/{name}", method="GET")

    checked = validate(DeploymentRecipeRequest(recipe=raw_recipe()))
    assert checked["valid"] is True
    assert checked["version"] == 2
    assert checked["recipe"]["hosts"]["model"]["auth"]["password"] == "********"
    assert save(DeploymentRecipeRequest(recipe=raw_recipe()))["recipe"]["version"] == 2
    assert list_recipes()["recipes"][0]["version"] == 2
    assert example("recipe")["recipe"]["version"] == 2
    assert example("robot-config")["config"]["kind"] == "robot"
    assert example("model-config")["config"]["kind"] == "model"


def test_orchestration_offline_inference_uses_resident_model_endpoint(tmp_path: Path) -> None:
    class OfflineInferenceRunner:
        def __init__(self):
            self.call = None

        def run(self, args, **kwargs):
            self.call = (args, kwargs)
            return RemoteResult(0, json.dumps({"action": {"values": [[1.0, 2.0]]}}))

    recipe = raw_recipe()
    recipe["model"]["startup_timeout_s"] = 600
    orchestration = DeploymentOrchestration(
        parse_recipe(recipe),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    runner = OfflineInferenceRunner()
    orchestration._runners[orchestration.model_host_name] = runner
    orchestration.state = OrchestrationState.MODEL_READY
    orchestration.components["model"]["active"] = True

    result = orchestration.infer_observations({"observation.state": [0.1, 0.2]})

    assert result["action"]["values"] == [[1.0, 2.0]]
    args, kwargs = runner.call
    assert f"http://127.0.0.1:{orchestration.recipe.tunnel.remote_port}/infer" in args
    assert float(args[-2]) == 30.0
    assert kwargs["timeout"] == 35.0
    request = json.loads(kwargs["input_data"])
    assert request["mode"] == "offline_evaluation"
    assert request["sequence"] == 0
    assert request["context"]["episode_id"]
    assert request["context"]["sequence"] == 0
    assert request["observations"]["observation.state"] == [0.1, 0.2]


def test_orchestration_offline_inference_is_single_flight_and_blocks_robot_start(
    tmp_path: Path,
) -> None:
    started = threading.Event()
    release = threading.Event()

    class BlockingInferenceRunner:
        def __init__(self):
            self.calls = 0

        def run(self, _args, **_kwargs):
            self.calls += 1
            started.set()
            assert release.wait(timeout=2)
            return RemoteResult(0, json.dumps({"action": {"values": [[1.0, 2.0]]}}))

    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    runner = BlockingInferenceRunner()
    orchestration._runners[orchestration.model_host_name] = runner
    orchestration.state = OrchestrationState.MODEL_READY
    orchestration.components["model"]["active"] = True
    result = {}

    worker = threading.Thread(
        target=lambda: result.update(
            orchestration.infer_observations({"observation.state": [0.1, 0.2]})
        )
    )
    worker.start()
    assert started.wait(timeout=2)

    with pytest.raises(ValueError, match="离线评测正在进行"):
        orchestration.infer_observations({"observation.state": [0.3, 0.4]})
    with pytest.raises(ValueError, match="不能启动本体链路"):
        orchestration.start(task_prompt="pick the cube")
    with pytest.raises(ValueError, match="不能开始真机评测"):
        orchestration.start_evaluation(task_prompt="pick the cube")

    assert orchestration.state == OrchestrationState.MODEL_READY
    assert orchestration.recipe.robot.client.config.get("task_prompt") is None
    assert runner.calls == 1
    release.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert result["action"]["values"] == [[1.0, 2.0]]


def test_orchestration_offline_inference_releases_single_flight_after_failure(
    tmp_path: Path,
) -> None:
    class SequenceInferenceRunner:
        def __init__(self):
            self.calls = 0

        def run(self, _args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return RemoteResult(1, "", "temporary failure")
            return RemoteResult(0, json.dumps({"action": {"values": [[1.0, 2.0]]}}))

    orchestration = DeploymentOrchestration(
        parse_recipe(raw_recipe()),
        tmp_path,
        runner_factory=lambda _name, _host: FakeRunner(),
    )
    runner = SequenceInferenceRunner()
    orchestration._runners[orchestration.model_host_name] = runner
    orchestration.state = OrchestrationState.MODEL_READY
    orchestration.components["model"]["active"] = True

    with pytest.raises(RuntimeError, match="temporary failure"):
        orchestration.infer_observations({"observation.state": [0.1, 0.2]})

    result = orchestration.infer_observations({"observation.state": [0.1, 0.2]})
    assert result["action"]["values"] == [[1.0, 2.0]]
    assert runner.calls == 2


def test_model_only_precheck_does_not_connect_to_robot(tmp_path: Path) -> None:
    class HostProbeRunner:
        def __init__(self, name):
            self.name = name
            self.calls = []

        def run(self, args, **kwargs):
            self.calls.append((args, kwargs))
            if "platform.node" in args[2]:
                return RemoteResult(0, json.dumps({
                    "hostname": self.name,
                    "python": "3.12",
                    "systemctl": "/usr/bin/systemctl",
                    "systemd_run": "/usr/bin/systemd-run",
                    "ssh": "/usr/bin/ssh",
                    "ssh_keygen": "/usr/bin/ssh-keygen",
                    "ssh_keyscan": "/usr/bin/ssh-keyscan",
                }))
            return RemoteResult(0, f"/home/{self.name}\n")

    runners = {}

    def factory(name, _host):
        runners[name] = HostProbeRunner(name)
        return runners[name]

    orchestration = DeploymentOrchestration(parse_recipe(raw_recipe()), tmp_path, runner_factory=factory)
    orchestration._precheck_model_only()

    assert runners[orchestration.robot_host_name].calls == []
    assert len(runners[orchestration.model_host_name].calls) == 2
    assert orchestration._model_home == f"/home/{orchestration.model_host_name}"
    assert orchestration._robot_home is None


def test_api_saves_components_and_composes_a_recipe(tmp_path: Path, monkeypatch) -> None:
    import settings

    monkeypatch.setattr(settings, "CACHE_DIR", tmp_path / "cache")
    app = build_app("token", tmp_path, tmp_path)
    robot, model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    save_config = _endpoint(app, "/api/deploy/configs/{kind}")
    list_configs = _endpoint(app, "/api/deploy/configs/{kind}", method="GET")
    compose = _endpoint(app, "/api/deploy/compose")

    save_config("robot", DeploymentConfigRequest(config=robot.model_dump(mode="json")))
    save_config("model", DeploymentConfigRequest(config=model.model_dump(mode="json")))
    assert list_configs("robot")["configs"][0]["configId"] == "robot-a"
    assert list_configs("model")["configs"][0]["configId"] == "vla-a"

    result = compose(DeploymentComposeRequest(
        robot=robot.model_dump(mode="json"),
        model=model.model_dump(mode="json"),
        deployment_id="robot-a--vla-a",
        name="Robot A + VLA A",
    ))
    assert result["valid"] is True
    assert result["recipe"]["deployment_id"] == "robot-a--vla-a"
    assert result["recipe"]["hosts"]["robot"]["auth"]["password"] == "CHANGE_ME_ROBOT_PASSWORD"


def test_api_project_config_source_excludes_saved_configs(tmp_path: Path, monkeypatch) -> None:
    import settings

    local = tmp_path / "config" / "local"
    local.mkdir(parents=True)
    robot, model = split_recipe(raw_recipe(), robot_config_id="robot-a", model_config_id="vla-a")
    (local / "robot.json").write_text(
        json.dumps(robot.model_dump(mode="json")), encoding="utf-8"
    )
    (local / "model.json").write_text(
        json.dumps(model.model_dump(mode="json")), encoding="utf-8"
    )
    monkeypatch.setattr(settings, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(settings, "CACHE_DIR", tmp_path / "cache")
    app = build_app("token", tmp_path, tmp_path)
    save_config = _endpoint(app, "/api/deploy/configs/{kind}")
    list_configs = _endpoint(app, "/api/deploy/configs/{kind}", method="GET")
    get_config = _endpoint(app, "/api/deploy/configs/{kind}/{config_id}", method="GET")

    saved = robot.model_copy(update={"name": "Cached robot"})
    save_config("robot", DeploymentConfigRequest(config=saved.model_dump(mode="json")))

    assert list_configs("robot")["configs"][0]["name"] == "Cached robot"
    project_configs = list_configs("robot", "project")["configs"]
    assert [item["configId"] for item in project_configs] == ["robot-a"]
    assert project_configs[0]["name"] == robot.name
    assert project_configs[0]["source"] == "project"
    assert get_config("robot", "robot-a", "project")["config"]["name"] == robot.name


def test_api_checks_local_robot_on_embodit_host(tmp_path: Path, monkeypatch) -> None:
    import settings

    if os.name == "nt":
        import getpass
        local_user = getpass.getuser()
    else:
        import pwd
        local_user = pwd.getpwuid(os.geteuid()).pw_name

    monkeypatch.setattr(settings, "CACHE_DIR", tmp_path / "cache")
    app = build_app("token", tmp_path, tmp_path)
    check_connection = _endpoint(app, "/api/deploy/robot-connection")
    robot, _model = split_recipe(
        raw_recipe(), robot_config_id="local-robot", model_config_id="vla-a"
    )
    raw = robot.model_dump(mode="json")
    raw["host"] = {
        "connection": "local",
        "address": "127.0.0.1",
        "user": local_user,
        "service_manager": "user",
    }

    if os.name == "nt":
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            check_connection(DeploymentConfigRequest(config=raw))
        assert "Linux/systemd" in error.value.detail
        return
    result = check_connection(DeploymentConfigRequest(config=raw))

    assert result["connected"] is True
    assert result["configId"] == "local-robot"
    assert result["connection"] == "local"
    assert result["hostname"]


def test_api_exposes_orchestration_control_routes(tmp_path: Path) -> None:
    app = build_app("token", tmp_path, tmp_path)
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/deploy/orchestrations" in paths
    assert "/api/deploy/robot-connection" in paths
    assert "/api/deploy/orchestrations/prepare-model" in paths
    assert "/api/deploy/orchestrations/connect-robot" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/connect-robot" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/prepare-model" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/switch-model" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/live-preview" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/start-dry-run" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/start-evaluation" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/offline-evaluation" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/prompt" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/poses" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/poses/{pose_id}/move" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/hardware-replay" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/hardware-replay/stop" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/poses/{pose_id}" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/start-live" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/stop-evaluation" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/emergency-stop" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/logs" in paths
    assert "/api/deploy/orchestrations/{orchestration_id}/components/{component}/restart" in paths
    assert "/api/deploy/recipes" in paths
    assert "/api/deploy/model-catalog" in paths
    assert not any(path.startswith("/api/deploy/sessions") for path in paths)
    assert not any(path.startswith("/api/deploy/profiles") for path in paths)

    capabilities = _endpoint(app, "/api/deploy/capabilities", method="GET")()
    catalog = _endpoint(app, "/api/deploy/model-catalog", method="GET")()
    assert capabilities["features"]["localModelHost"] is (os.name != "nt")
    assert capabilities["features"]["localRobotHost"] is (os.name != "nt")
    assert capabilities["features"]["offlineSingleFrameEvaluation"] is True
    assert capabilities["features"]["hardwareDatasetReplay"] is True
    assert capabilities["features"]["observationOnlyRobotConnection"] is True
    assert capabilities["checkpointModelProviders"] == ["openpi", "lerobot", "starvla"]
    assert capabilities["robotClients"] == ["ros2_standard", "python_adapter", "custom"]
    assert {item["id"] for item in catalog["models"]} == {"openpi", "lerobot", "starvla"}
    assert all(item["checkpointOnly"] and len(item["revision"]) == 40 for item in catalog["models"])


def test_web_workspace_keeps_deployment_config_read_only() -> None:
    html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    javascript = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
    backend = (PROJECT_ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    settings_source = (PROJECT_ROOT / "backend" / "settings.py").read_text(encoding="utf-8")
    assert 'os.environ.get("EMBODIT_OUTPUT_DIR"' in settings_source
    assert 'recording_root=settings.OUTPUT_DIR / "deployment-recordings"' in backend
    assert 'pose_root=settings.OUTPUT_DIR / "deployment-poses"' in backend
    assert 'id="deploymentComponents"' not in html
    assert 'id="deploymentModelIo"' in html
    assert 'id="deploymentCameraGrid"' in html
    assert 'id="deploymentStateGrid"' not in html
    assert 'id="deploymentActionGrid"' not in html
    assert 'id="deploymentActionTrajectory"' in html
    assert 'class="deployment-trajectory-line-keys"' in html
    assert 'id="deployMetricSteps"' not in html
    assert 'id="splitDeploymentSidebar"' in html
    assert 'id="deploymentRobotConfig" readonly' in html
    assert 'id="deploymentModelConfig" readonly' in html
    assert 'id="deploymentId" value="robot-a--my-vla" readonly' in html
    assert 'id="deploymentName" value="Robot A + My VLA" readonly' in html
    assert 'id="deploymentRobotSelect"' in html
    assert 'id="deploymentRobotStatus"' in html
    assert 'id="checkDeploymentRobot"' in html
    assert 'id="deploymentModelSelect"' in html
    assert 'id="deploymentModelStatus"' in html
    assert 'id="prepareDeploymentModel"' in html
    assert 'id="deploymentTaskPrompt"' in html
    assert 'id="quickstartDeployment"' not in html
    assert 'id="startLiveDeployment"' in html
    assert 'id="stopLiveDeployment"' in html
    assert 'id="applyDeploymentPrompt"' in html
    assert 'id="deploymentPoseSelect"' in html
    assert 'id="deploymentPoseName"' in html
    assert 'id="recordDeploymentPose"' in html
    assert 'id="moveDeploymentPose"' in html
    assert 'id="deploymentExecutionLog"' in html
    assert 'id="deploymentActionTrajectory"' in html
    assert 'id="deploymentOfflineDataset"' in html
    assert 'id="deploymentOfflineEpisode"' in html
    assert 'id="deploymentOfflineFrame"' in html
    assert 'id="runDeploymentOfflineEvaluation"' in html
    assert 'id="deploymentOfflineResult"' in html
    assert 'id="loadDeploymentExample"' not in html
    assert 'id="deploymentSavedRobot"' not in html
    assert 'id="deploymentSavedModel"' not in html
    assert 'id="deploymentFile"' not in html
    assert 'id="exportDeployment"' not in html
    assert 'id="deploymentModelFamily"' not in html
    assert 'id="deploymentCheckpoint"' not in html
    assert "saveDeploymentConfig" not in javascript
    assert "deleteSavedDeploymentConfig" not in javascript
    assert "importDeploymentFile" not in javascript
    assert "/api/deploy/orchestrations/prepare-model" in javascript
    assert "/api/deploy/orchestrations/connect-robot" in javascript
    assert "/connect-robot" in javascript
    assert "/start-dry-run" in javascript
    assert 'id="disconnectDeploymentRobot"' in html
    assert 'id="closeDeploymentModel"' in html
    assert 'id="splitDeploymentLog"' in html
    assert 'id="emergencyStopDeployment"' not in html
    assert "/start-evaluation" not in javascript
    assert "/offline-evaluation" in javascript
    assert "/prompt" in javascript
    assert "/poses" in javascript
    assert "/arm-challenge" in javascript
    assert "window.prompt" not in javascript
    assert "confirmation: challenge.phrase" in javascript
    assert "/start-live" in javascript
    assert "给当前模型关节位姿命名" not in javascript
    assert "/stop-evaluation" in javascript
    assert "taskPrompt" in javascript
    assert "/api/deploy/compose" in javascript
    assert "/api/deploy/configs/robot" in javascript
    assert "/api/deploy/configs/model" in javascript
    assert "/api/deploy/configs/robot?source=project" in javascript
    assert "/api/deploy/configs/model?source=project" in javascript
    assert "item.valid && item.source === 'project'" in javascript
    assert "/api/deploy/examples/component-configs" not in javascript
    assert "/api/deploy/orchestrations" in javascript
    assert "renderDeploymentModelIo(snapshot.modelIo, snapshot.dryRunSafety, snapshot.trajectoryHistory, snapshot.runtimeTiming, snapshot.clientRuntime)" in javascript
    assert 'id="deploymentInferenceMode"' in html
    assert 'id="disconnectDeploymentRobot"' in html
    assert 'id="closeDeploymentModel"' in html
    assert 'id="deploymentLogFilter"' in html
    assert "snapshot?.state === 'dry_run'" in javascript
    assert "/api/deploy/sessions" not in javascript


@pytest.mark.parametrize("policy", ["enforce", "warn", "ignore", None, True])
def test_model_step_policy_config_is_explicit(policy):
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["action"]["max_step_policy"] = policy
    if policy in ("enforce", "warn"):
        assert parse_recipe(raw).robot.client.config["action"]["max_step_policy"] == policy
    else:
        with pytest.raises(ValueError, match="max_step_policy"):
            parse_recipe(raw)


@pytest.mark.parametrize("limit", [[0.1], [0.0] * 6, [float("nan")] * 6])
def test_invalid_initial_step_limits_fail_before_startup(limit):
    raw = python_adapter_recipe()
    raw["robot"]["client"]["config"]["action"]["initial_max_step"] = limit
    with pytest.raises(ValueError, match="initial_max_step"):
        parse_recipe(raw)
