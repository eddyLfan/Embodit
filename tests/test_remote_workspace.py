"""Exercise the three-host setup without SSH, credentials or device access."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy.orchestrator import DeploymentOrchestration
from deploy.recipe import compose_recipe
from deploy.transport import RemoteResult

PROFILES = Path(__file__).resolve().parents[1] / "config" / "deployment"


def paired_session(tmp_path):
    robot, model = [json.loads((PROFILES / f"{kind}.minimal.json").read_text())
                    for kind in ("robot", "model")]
    hosts = {name: Mock() for name in ("robot", "model")}
    return DeploymentOrchestration(compose_recipe(robot, model), tmp_path,
                                   runner_factory=lambda name, _: hosts[name]), hosts


def test_read_only_preflight_requires_systemd_only_on_robot(tmp_path):
    session, hosts = paired_session(tmp_path)
    def run(args, **kwargs):
        if "platform.node" in str(args):
            return RemoteResult(0, json.dumps({"user": "robot", "system": "Linux",
                                               "systemctl": "ok", "systemd_run": "ok"}))
        return RemoteResult(0)
    hosts["robot"].run.side_effect = run
    from deploy.transport import LocalCommandRunner
    session._runners["model"] = LocalCommandRunner()
    session.recipe.model = compose_recipe(
        json.loads((PROFILES / "robot.minimal.json").read_text()),
        json.loads((PROFILES / "probe.model.json").read_text()),
    ).model
    report = session.read_only_preflight()
    assert report["ok"], report
    codes = {check["code"] for check in report["checks"]}
    assert {"host.model.process", "host.robot.systemd", "tunnel.windows"} <= codes
    assert "host.model.systemd" not in codes
    assert not any("authorized_keys" in str(call) or "systemd-run " in str(call)
                   for call in hosts["robot"].run.call_args_list)


def test_synthetic_profile_cannot_start_a_robot_task(tmp_path):
    from deploy.assets.model_runner import ConnectivityProbe
    session, hosts = paired_session(tmp_path)
    session.recipe.model.entrypoint = "__main__:ConnectivityProbe"
    for operation in (session.start, session.connect_robot, session.prepare_model,
                      lambda: session.switch_model(session.recipe.model_dump())):
        with pytest.raises(ValueError, match="连接测试"):
            operation()
    assert not any(host.mock_calls for host in hosts.values())
    probe = ConnectivityProbe()
    probe.load("synthetic")
    response = probe.predict({"probe": list(range(16))})
    assert response["action"] == {"values": []}
    assert response["probe"] == [i / 4 + 1 for i in range(16)]
    for obs in ({"observation/state": list(range(16))}, {"probe": [False] * 16}, {"probe": [0]}):
        with pytest.raises(ValueError):
            probe.predict(obs)

@pytest.mark.parametrize("succeeds", [True, False])
def test_probe_only_runs_diagnostics_and_releases_reservation(tmp_path, monkeypatch, succeeds):
    from deploy.orchestrator import OrchestrationRegistry

    session, _ = paired_session(tmp_path)
    model = session.recipe.model
    raw = session.recipe.model_dump(mode="json")
    registry = OrchestrationRegistry(tmp_path)
    with pytest.raises(ValueError, match="合成连接测试"):
        registry.test_inference_route(raw)
    model.entrypoint = "__main__:ConnectivityProbe"
    model.checkpoint = "synthetic"
    model.load_kwargs.clear()
    model.source_path, model.workdir = None, None
    model.python_executable = "python3"
    raw = session.recipe.model_dump(mode="json")
    item = Mock(last_error=None)
    item.model_manager.instance_id = "test"
    monkeypatch.setattr("deploy.orchestrator.DeploymentOrchestration", Mock(return_value=item))

    def probe(args, timeout):
        assert args[:3] == ["python3", "-B", "-c"]
        assert args[-2:] == ["8001", "test"]
        with pytest.raises(ValueError, match="进行中"):
            registry.test_inference_route(raw)
        return RemoteResult(0, '{"count":10}') if succeeds else RemoteResult(1, stderr="disconnected")

    item.robot_runner.run.side_effect = probe
    if succeeds:
        assert registry.test_inference_route(raw)["count"] == 10
    else:
        with pytest.raises(RuntimeError, match="disconnected"):
            registry.test_inference_route(raw)
    item.stop.assert_called_once_with()
    item._start_client.assert_not_called()
    item._start_ros.assert_not_called()
    assert not registry._probing and not registry.list()
