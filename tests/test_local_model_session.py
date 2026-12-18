"""Linux process ownership tests. All command execution is simulated in memory."""

import io
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy.assets.model_runner import ModelRequestHandler
from deploy.orchestrator import DeploymentOrchestration, OrchestrationRegistry, LocalModelManager
from deploy.recipe import parse_recipe
from deploy.transport import RemoteResult


class PipeRunner:
    system = "Linux"
    instance = None

    def __init__(self):
        self.commands = []
        self.process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b"model logs\n"))
        self.process.poll.return_value = None
        self.process.wait.side_effect = self.exited

    def exited(self, **kwargs):
        self.process.poll.return_value = 0
        return 0

    def run(self, args, *, input_data=None, **kwargs):
        self.commands.append(args)
        assert args[0] == "python3"
        if "platform.system()" in args[2]:
            return RemoteResult(0, json.dumps({"system": self.system, "bash": "/bin/bash", "ssh": "/usr/bin/ssh", "user": __import__("getpass").getuser()}))
        if "Path.home" in args[2]:
            return RemoteResult(0, "/home/model")
        if "http.client" in args[2]:
            return RemoteResult(0, json.dumps({"instanceId": self.instance, "ready": True}))
        return RemoteResult(0)

    def local_request(self, port, path, *, timeout, payload=None):
        if path == "/health":
            return {"instanceId": self.instance, "ready": True}
        assert path == "/infer"
        self.request = json.loads(payload)
        return {"instanceId": self.instance, "action": {"values": [1]}}


@pytest.fixture
def session(tmp_path, monkeypatch):
    from deploy.services import subprocess as process_module
    template = Path(__file__).resolve().parents[1] / "config/deployment/recipe.example.json"
    raw = json.loads(template.read_text(encoding="utf-8"))
    item = DeploymentOrchestration(parse_recipe(raw), tmp_path, runner_factory=lambda *_: PipeRunner())
    def spawn(args, **kwargs):
        directory = Path(args[-1]).parent
        assert directory.stat().st_mode & 0o777 == 0o700
        config = json.loads((directory / "model_runner.json").read_text())
        item.model_runner.instance = config["instance_id"]
        return item.model_runner.process
    monkeypatch.setattr(process_module, "Popen", spawn)
    monkeypatch.setattr(item.model_manager, "request", item.model_runner.local_request)
    return item


def test_linux_model_starts_logs_and_stops_without_touching_robot(session):
    session._precheck_model_only()
    session._start_model()
    session._wait_model_health()
    manager = session.model_manager
    assert isinstance(manager, LocalModelManager)
    assert manager.status("model")["ActiveState"] == "active"
    manager._reader.join(timeout=1)
    assert session.component_logs("model")["stdout"] == "model logs"
    session.stop()
    assert session.model_runner.process.stdin.closed
    assert not manager.active("model")
    assert not session.robot_runner.commands


def test_collision_does_not_accept_foreign_ready_service(session):
    session._start_model()
    session.model_runner.instance = "previous-model"
    with pytest.raises(RuntimeError, match="其他实例"):
        session._wait_model_health()
    assert session.model_runner.process.stdin.closed
    assert not session.components["model"]["active"]


def test_tunnel_health_also_requires_the_current_instance(session):
    session._start_model()
    session.robot_runner.instance = "different-model"
    with pytest.raises(RuntimeError, match="其他实例"):
        session._wait_tunnel_health()
    session.model_manager.stop_many(["model"])
    assert session.model_runner.process.stdin.closed


def test_unexpected_exit_fails_fast_and_reports_tail(session):
    session._start_model()
    session.model_runner.process.poll.return_value = 1
    with pytest.raises(RuntimeError, match="model logs"):
        session._wait_model_health()
    assert session.model_runner.process.stdin.closed


def test_unresponsive_session_signals_only_owned_guardian(session):
    session._start_model()
    process = session.model_runner.process
    process.wait.side_effect = [subprocess.TimeoutExpired("fake session", 10), 1]
    with pytest.raises(RuntimeError, match="关闭超时"):
        session.model_manager.stop("model")
    process.terminate.assert_called_once_with()
    assert process.stdin.closed


def test_non_linux_foreground_and_non_systemd_robot_fail_preflight(session):
    session.model_runner.system = "other"
    with pytest.raises(RuntimeError, match="Linux"):
        session._precheck_model_only()
    with pytest.raises(RuntimeError, match="systemctl"):
        session._precheck_robot_only()


def test_disconnect_invalidates_resident_model_and_stops_offline_inference(session):
    session._run_model_only()
    assert session.snapshot()["state"] == "model_ready"
    session.model_runner.process.poll.return_value = 255
    assert session.snapshot()["state"] == "fault"
    assert not session.components["model"]["active"]
    assert session.model_runner.process.stdin.closed
    with pytest.raises(ValueError, match="模型服务尚未启动"):
        session.infer_observations({})


def test_shutdown_of_model_only_session_never_contacts_robot(session, tmp_path):
    session._run_model_only()
    registry = OrchestrationRegistry(tmp_path / "registry")
    registry._items[session.id] = session
    session._run_operation = Mock()
    registry.stop_all()
    session._run_operation.assert_not_called()
    assert session.model_runner.process.stdin.closed
    assert not session.robot_runner.commands


def test_offline_inference_checks_instance_id(session):
    session._run_model_only()
    response = session.infer_observations({})
    assert response["instanceId"] == session.model_runner.request["instanceId"]
    session.model_runner.instance = "other-model"
    with pytest.raises(RuntimeError, match="其他模型实例"):
        session.infer_observations({})
    session.close_model()


@pytest.mark.parametrize(("status", "data", "error"), [
    (200, b'{"echo":"test"}', None),
    (200, b"[]", "必须是对象"),
    (200, b"invalid", "非法 JSON"),
    (503, b"unavailable", "503"),
])
def test_local_model_request_uses_loopback_and_closes_connections(monkeypatch, status, data, error):
    connection = Mock()
    factory = Mock(return_value=connection)
    monkeypatch.setattr("deploy.services.http.client.HTTPConnection", factory)
    response = connection.getresponse.return_value
    response.status = status
    response.read.return_value = data

    def infer():
        return LocalModelManager.request(8000, "/infer", timeout=30, payload=b"{}")

    if error:
        with pytest.raises(RuntimeError, match=error):
            infer()
    else:
        assert infer() == {"echo": "test"}
    factory.assert_called_once_with("127.0.0.1", 8000, timeout=30)
    connection.request.assert_called_once_with("POST", "/infer", b"{}", {"Content-Type": "application/json"})
    connection.close.assert_called_once_with()


def test_runner_checks_the_instance_before_prediction():
    handler = Mock(path="/health")
    provider = handler.server.provider
    provider.config = {"instance_id": "current"}
    provider.ready = True
    ModelRequestHandler.do_GET(handler)
    assert handler.send_json.call_args.args[1]["instanceId"] == "current"
    body = json.dumps({"observations": {}, "instanceId": "old", "protocolVersion": 2, "sequence": 0}).encode()
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.path = "/infer"
    handler.server.maximum_request_bytes = 1000
    ModelRequestHandler.do_POST(handler)
    assert handler.send_json.call_args.args[0] == 400
    provider.predict.assert_not_called()
