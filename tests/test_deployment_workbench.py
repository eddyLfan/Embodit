import json
import threading
import time

import pytest
from tests.test_deploy_recipe import raw_recipe, python_adapter_recipe, FakeRunner
from deploy.recipe import parse_recipe
from deploy.orchestrator import DeploymentOrchestration, OrchestrationState


def session(tmp_path, raw=None):
    return DeploymentOrchestration(parse_recipe(raw or python_adapter_recipe()), tmp_path,
                                   runner_factory=lambda *_: FakeRunner())


@pytest.mark.parametrize("local", [True, False])
def test_same_host_skips_credentials_and_forward(tmp_path, local):
    raw = raw_recipe()
    for name in ("robot", "model"):
        raw["hosts"][name] = {"connection": "local" if local else "ssh", "address": "127.0.0.1" if local else "worker", "user": "test", "service_manager": "user"}
    if not local:
        for name in ("robot", "model"):
            raw["hosts"][name]["auth"] = {"type": "key", "identity_file": "/tmp/test-key"}
    s = session(tmp_path, raw)
    assert s._uses_direct_model_connection()
    assert s._robot_model_endpoint().endswith(":" + str(s.recipe.tunnel.remote_port))
    s._ensure_tunnel_credentials()
    s._start_tunnel()
    assert s.components["tunnel"]["transport"] == "direct"
    assert not s.components["tunnel"]["active"]


def test_remote_hosts_keep_tunnel_endpoint(tmp_path):
    s = session(tmp_path, raw_recipe())
    assert not s._uses_direct_model_connection()
    assert s._robot_model_endpoint().endswith(":" + str(s.recipe.tunnel.local_port))


def test_no_dry_run_result_cannot_arm(tmp_path):
    s = session(tmp_path)
    s.state = OrchestrationState.DRY_RUN
    s.mode = "dry_run"
    with pytest.raises(ValueError, match="Dry Run"):
        s.arm_challenge()
    s.dry_run_safety = {"passed": True, "rejections": 0}
    assert s.arm_challenge()["phrase"].startswith("LIVE ")
    s._set_task_prompt("a different task")
    assert s.dry_run_safety is None
    with pytest.raises(ValueError, match="Dry Run"):
        s.arm_challenge()


def test_old_prompt_status_cannot_revalidate_new_task(tmp_path):
    s = session(tmp_path)
    s._set_task_prompt("new")
    s._ingest_python_adapter_status(json.dumps({"mode": "dry_run", "safetyPassed": True,
        "modelIo": {"input": {"prompt": "old"}, "output": {}}}))
    assert s.dry_run_safety is None


def test_preview_cannot_block_component_supervision(tmp_path):
    s = session(tmp_path)
    s.recipe.runtime.monitor_interval_s = 0.02
    s.components["client"]["active"] = True
    entered = threading.Event()
    release = threading.Event()
    polled = threading.Event()
    def preview():
        entered.set()
        release.wait(2)
    def poll(*args):
        polled.set()
        s._monitor_stop.set()
    s._refresh_python_adapter_live_preview = preview
    s._refresh_python_adapter_model_io = lambda: None
    s._poll_managed_components = poll
    thread = threading.Thread(target=s._monitor)
    thread.start()
    try:
        assert entered.wait(1)
        assert polled.wait(0.5), "blocked preview delayed health checks"
    finally:
        release.set()
        s._monitor_stop.set()
        thread.join(3)
    assert not thread.is_alive()


def test_concise_configs_compose_without_ros_or_ssh():
    from deploy.recipe import compose_recipe, parse_model_config, parse_robot_config
    model = {"kind": "model", "config_id": "policy", "entrypoint": "policy:Policy", "checkpoint": "/weights", "action_horizon": 25, "prompt": "move"}
    robot = {"kind": "robot", "config_id": "robot", "adapter": {"entrypoint": "robot:Adapter"},
             "action": {"width": 2, "baseline_observation": "state", "minimum": [-1, -1], "maximum": [1, 1], "max_step": [.1, .1]},
             "control": {"action_steps": 50}}
    combined = compose_recipe(robot, model)
    assert combined.robot.ros.version == 0
    assert combined.robot.client.config["action"]["horizon"] == 25
    assert combined.robot.client.config["control"]["action_steps"] == 25
    assert combined.robot.client.config["default_prompt"] == "move"
    assert "host" not in model and "robot" not in robot
    with pytest.raises(ValueError):
        parse_model_config({**model, "chekpoint": "/typo"})
    missing_limits = {**robot, "action": {"width": 2}}
    with pytest.raises(ValueError):
        parse_robot_config(missing_limits)


def test_minimal_templates_are_loadable_and_compose():
    from pathlib import Path
    from deploy.recipe import compose_recipe
    root = Path(__file__).resolve().parents[1] / "config/deployment"
    recipe = compose_recipe(json.loads((root / "robot.minimal.json").read_text()), json.loads((root / "model.minimal.json").read_text()))
    assert recipe.robot.client.config["action"]["horizon"] == 25
    assert recipe.robot.client.config["control"]["action_steps"] == 10
    assert recipe.robot.ros.version == 0


def test_direct_preflight_does_not_require_ssh_tools(tmp_path):
    import getpass
    from types import SimpleNamespace
    from deploy.transport import RemoteResult
    raw = raw_recipe()
    for name in ("robot", "model"):
        raw["hosts"][name] = {"connection":"local", "address":"127.0.0.1", "user":getpass.getuser(), "service_manager":"user"}
    s = session(tmp_path, raw)
    info = json.dumps({"hostname":"local", "user":getpass.getuser(), "python":"3", "systemctl":"systemctl", "systemd_run":"systemd-run"})
    for name in s._runners:
        s._runners[name] = SimpleNamespace(run=lambda *args, **kwargs: RemoteResult(0, info))
    result = s.read_only_preflight()
    connections = [item for item in result["checks"] if item["code"].endswith("connectivity")]
    assert len(connections) == 2
    assert all(item["status"] == "pass" for item in connections)


def test_imported_poses_refresh_without_recreating_session(tmp_path, monkeypatch):
    s = session(tmp_path)
    pose = {
        "poseId": "imported",
        "name": "imported",
        "values": [0.0] * 6,
        "names": [],
        "units": [],
        "createdNs": 1,
    }
    s.pose_path.write_text(json.dumps({"version": 1, "poses": [pose]}))
    assert s.snapshot()["recordedPoses"] == [pose]
    # Unchanged files are not reparsed on every UI polling request.
    with monkeypatch.context() as patch:
        patch.setattr(s, "_load_recorded_poses", lambda: pytest.fail("unnecessary reload"))
        assert s.snapshot()["recordedPoses"] == [pose]
    s.pose_path.write_text("{")
    assert s.snapshot()["recordedPoses"] == [pose]
    with pytest.raises(ValueError, match="位姿文件读取失败"):
        s.delete_pose("imported")
    assert s.pose_path.read_text() == "{"
    second = dict(pose, poseId="second", name="second")
    s.pose_path.write_text(json.dumps({"version": 1, "poses": [pose, second]}))
    # A delete arriving before the next UI poll must preserve the new import.
    assert s.delete_pose("imported")["recordedPoses"] == [second]
    assert json.loads(s.pose_path.read_text())["poses"] == [second]
    s.pose_path.unlink()
    assert s.snapshot()["recordedPoses"] == []


def test_step_warning_visible_and_does_not_block_but_hard_failure_does(tmp_path):
    s = session(tmp_path)
    s.state = OrchestrationState.DRY_RUN
    s.mode = "dry_run"
    payload = {
        "mode": "dry_run",
        "safetyPassed": True,
        "safetyRejections": 0,
        "stepCheckMode": "warn",
        "stepWarnings": ["joint jump"],
        "safetyError": None,
    }
    s._ingest_python_adapter_status(json.dumps(payload))
    snap = s.snapshot()
    assert snap["dryRunSafety"]["stepCheckMode"] == "warn"
    assert snap["dryRunSafety"]["stepWarnings"] == ["joint jump"]
    assert snap["clientRuntime"]["stepWarnings"] == ["joint jump"]
    assert s.arm_challenge()["phrase"].startswith("LIVE ")
    payload.update(safetyPassed=False, safetyRejections=1, safetyError="absolute limit")
    s._ingest_python_adapter_status(json.dumps(payload))
    with pytest.raises(ValueError):
        s.arm_challenge()
