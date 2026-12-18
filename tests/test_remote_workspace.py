"""Exercise the three-host setup without SSH, credentials or device access."""

import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.orchestrator import DeploymentOrchestration
from deploy.recipe import compose_recipe
from deploy.transport import RemoteResult

PROFILES = Path(__file__).resolve().parents[1] / "config" / "deployment" / "ssh"


def paired_session(tmp_path, *, override=False, reachable=True, relay=False):
    robot, model = [json.loads((PROFILES / f"{kind}.json").read_text(encoding="utf-8"))
                    for kind in ("robot", "model")]
    if override:
        model["host"].update(tunnel_address="model.lan.invalid", tunnel_port=2222)
    if relay:
        model["host"]["tunnel_via"] = "workbench"
    recipe = compose_recipe(robot, model)
    hosts = {}

    class Host:
        def __init__(self, name, _host):
            self.calls = []
            hosts[name] = self

        def run(self, args, **kwargs):
            self.calls.append((args, kwargs))
            if args[:2] != ["python3", "-c"]:
                return RemoteResult(0)
            code = args[2]
            compile(code, "<probe>", "exec")
            if "platform.node" in code:
                return RemoteResult(0, json.dumps(dict.fromkeys(
                    ("hostname", "python", "systemctl", "systemd_run", "ssh", "ssh_keygen", "ssh_keyscan", "bash"), "ok"
                ) | {"system": "Linux"}))
            if "socket.create_connection" in code or "ssh-keyscan" in code:
                return RemoteResult(0) if reachable else RemoteResult(1, stderr="No route to host")
            if "ssh-keygen" in code:
                return RemoteResult(0, "ssh-ed25519 FIXTURE")
            return RemoteResult(0, "{}")

    session = DeploymentOrchestration(recipe, tmp_path, runner_factory=Host)
    session._robot_home = "/home/robot"
    session._model_home = "/home/workspace"
    return session, hosts


@pytest.mark.parametrize("override", [True, False])
@pytest.mark.parametrize("reachable", [True, False])
def test_preflight_runs_on_robot_even_when_both_management_connections_work(tmp_path, override, reachable):
    session, hosts = paired_session(tmp_path, override=override, reachable=reachable)
    report = session.read_only_preflight()
    assert report["readOnly"] and report["ok"] is reachable
    route = next(check for check in report["checks"] if check["code"] == "tunnel.reachability")
    assert route["details"]["target"] == ("model.lan.invalid:2222" if override else "workspace.example.invalid:22")
    if not reachable:
        assert "No route" in route["details"]["error"]
    assert session.recipe.hosts["model"].address == "workspace.example.invalid"
    assert sum("socket.create_connection" in str(a) for a, _ in hosts["robot"].calls) == 1
    assert not any("socket.create_connection" in str(a) for a, _ in hosts["model"].calls)
    assert not any("authorized_keys" in str(a) or "input_data" in opts or a[0] == "systemd-run"
                   for host in hosts.values() for a, opts in host.calls)


def test_unreachable_workspace_does_not_install_keys(tmp_path):
    session, hosts = paired_session(tmp_path, reachable=False)
    with pytest.raises(RuntimeError, match="No route"):
        session._ensure_tunnel_credentials()
    assert not hosts["model"].calls
    assert len(hosts["robot"].calls) == 1


def test_robot_tunnel_uses_its_own_address_and_keeps_inference_loopback_only(tmp_path, monkeypatch):
    session, hosts = paired_session(tmp_path, override=True)
    session._ensure_tunnel_credentials()
    assert hosts["robot"].calls[0][0][3:5] == ["model.lan.invalid", "2222"]
    start = Mock(return_value="mock.service")
    monkeypatch.setattr(session.robot_manager, "start_argv", start)
    monkeypatch.setattr(session, "_clear_stale_component_units", lambda *args: None)
    session._start_tunnel()
    component, cmd = start.call_args.args
    assert component == "tunnel"
    assert cmd[-1] == "workspace@model.lan.invalid"
    assert cmd[cmd.index("-p") + 1] == "2222"
    assert cmd[cmd.index("-L") + 1] == "127.0.0.1:8001:127.0.0.1:8000"
    assert session._robot_model_endpoint() == "http://127.0.0.1:8001"


def test_tunnel_preserves_other_entries_and_refuses_changed_host_key(tmp_path, monkeypatch):
    session, hosts = paired_session(tmp_path)
    session._ensure_tunnel_credentials()
    # Execute only the embedded script against a temporary fake home. The
    # subprocess result is synthetic and no ssh-keyscan process is started.
    pin = hosts["robot"].calls[0][0][2]
    path = tmp_path / "fixture-hosts"
    result = SimpleNamespace(stdout="model ssh-ed25519 TEST1\n", stderr="")
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: result)
    monkeypatch.setattr(sys, "argv", ["-c", "model", "22", str(path)])
    exec(pin, {})
    result.stdout = "model ssh-ed25519 TEST2\n"
    with pytest.raises(SystemExit, match="changed"):
        exec(pin, {})
    assert path.read_text() == "model ssh-ed25519 TEST1\n"

    args, opts = hosts["model"].calls[0]
    deployment = session.recipe.deployment_id
    auth = tmp_path / ".ssh" / "authorized_keys"
    auth.parent.mkdir()
    entry = opts["input_data"].decode()
    auth.write_text(f"{entry}-backup\n{entry}\n")
    monkeypatch.setattr(sys, "argv", ["-c", str(tmp_path), deployment])
    monkeypatch.setattr(sys, "stdin", io.StringIO(entry))
    exec(args[2], {})
    assert auth.read_text().splitlines() == [entry + "-backup", entry]

@pytest.mark.parametrize("shutdown", ["disconnect_robot", "close_model", "stop"])
def test_workbench_relay_uses_management_sessions_only(tmp_path, monkeypatch, shutdown):
    session, hosts = paired_session(tmp_path, relay=True, reachable=False)
    report = session.read_only_preflight()
    assert report["ok"]
    checks = {check["code"]: check["status"] for check in report["checks"]}
    assert checks["host.model.ssh"] == "pass" and checks["tunnel.workbench"] == "warning"
    assert "tunnel.reachability" not in checks and "host.model.systemd" not in checks
    assert not any("socket.create_connection" in str(args) for args, _ in hosts["robot"].calls)
    for host in hosts.values():
        host.calls.clear()
    session._ensure_tunnel_credentials()
    assert not any(host.calls for host in hosts.values())
    relay = Mock()
    factory = Mock(return_value=relay)
    monkeypatch.setattr("deploy.orchestrator.WorkbenchRelay", factory)
    session._start_tunnel()
    factory.assert_called_once_with(hosts["robot"], hosts["model"], session.recipe.tunnel)
    relay.start.assert_called_once_with()
    assert session.components["tunnel"]["transport"] == "workbench"
    assert session._robot_model_endpoint() == "http://127.0.0.1:8001"
    relay.status.return_value = {"probeOk": True, "ActiveState": "active", "SubState": "running"}
    session._poll_managed_components(dict.fromkeys(session.COMPONENTS, 0), 2)
    assert session.component_logs("tunnel", 3) == relay.logs.return_value
    relay.logs.assert_called_once_with(3)
    if shutdown == "close_model":
        session.components["model"]["active"] = True
    getattr(session, shutdown)()
    relay.stop.assert_called_once_with()
    assert not session.components["tunnel"]["active"]
    assert not hosts["robot"].calls


def test_synthetic_profile_cannot_start_a_robot_task(tmp_path):
    from deploy.assets.model_runner import ConnectivityProbe
    session, hosts = paired_session(tmp_path, relay=True)
    session.recipe.model.entrypoint = "__main__:ConnectivityProbe"
    with pytest.raises(ValueError, match="连接测试"):
        session.start()
    assert not any(host.calls for host in hosts.values())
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

    session, _ = paired_session(tmp_path, relay=True)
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
    item._ensure_tunnel_credentials.assert_not_called()
    assert not registry._probing and not registry.list()
