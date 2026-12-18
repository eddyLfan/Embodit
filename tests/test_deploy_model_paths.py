"""Exercise the two-host model configuration without SSH or a listening socket."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from deploy.assets import model_runner
from deploy.orchestrator import DeploymentOrchestration
from deploy.recipe import compose_recipe


CONFIG = Path(__file__).resolve().parents[1] / "config" / "deployment"


def _runner_config(tmp_path, model):
    robot = json.loads((CONFIG / "robot.example.json").read_text(encoding="utf-8"))
    for component, name in ((robot, "robot"), (model, "model")):
        component["host"] = {
            "connection": "ssh", "address": f"{name}.example", "user": name,
            "auth": {"type": "key", "identity_file": str(tmp_path / f"{name}.key")},
        }
    recipe = compose_recipe(robot, model)
    session = DeploymentOrchestration(recipe, tmp_path, runner_factory=lambda *_: None)
    manager = Mock(spec=["start", "write_file"], deployment_dir="/home/model/.embodit/test")
    session._managers["model"] = manager
    session._start_model()
    assert manager.start.call_args.args[1].workdir == recipe.model.workdir
    return json.loads(manager.write_file.call_args.args[1])


@pytest.mark.parametrize("template", ["model.minimal.json", "models/python.example.json"])
def test_python_model_supports_source_only_and_legacy_workdir(tmp_path, template):
    model = json.loads((CONFIG / template).read_text(encoding="utf-8"))
    body = model.get("model", model)
    config = _runner_config(tmp_path, model)
    assert config["module_search_path"] == (body.get("source_path") or body["workdir"])
    assert "source_path" not in config["load_kwargs"]


def test_builtin_model_leaves_source_override_to_adapter(tmp_path):
    template = CONFIG / "assets/astribot-s1/openpi-pi05.model.json"
    model = json.loads(template.read_text(encoding="utf-8"))
    config = _runner_config(tmp_path, model)
    assert config["module_search_path"] == model["model"]["workdir"]
    assert config["load_kwargs"]["source_path"] == model["model"]["source_path"]


def test_python_model_imports_source_first_and_keeps_workdir_dependencies(tmp_path, monkeypatch):
    model = json.loads((CONFIG / "model.minimal.json").read_text(encoding="utf-8"))
    model.update(source_path="/srv/workspace/model src", workdir="/srv/workspace")
    config = _runner_config(tmp_path, model)
    assert config["module_search_path"] == model["source_path"]
    assert config["workdir"] == model["workdir"]

    # Map the simulated Linux directories onto the local pytest filesystem.
    source = tmp_path / "model src"
    source.mkdir()
    (tmp_path / "my_vla.py").write_text("raise ImportError('wrong module')", encoding="utf-8")
    (tmp_path / "model_helper.py").write_text("value = 42", encoding="utf-8")
    (source / "my_vla.py").write_text(
        "from model_helper import value\n"
        "class MyVLA:\n"
        "    def load(self, checkpoint, **kwargs): pass\n"
        "    def predict(self, observations): return [value]\n",
        encoding="utf-8",
    )
    config.update(module_search_path=str(source), workdir=str(tmp_path))
    path = tmp_path / "runner.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["runner", "--config", str(path), "--port", "8000"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(model_runner.signal, "signal", Mock())
    server = Mock()
    monkeypatch.setattr(model_runner, "ModelHttpServer", server)
    with patch.dict(sys.modules):
        sys.modules.pop("my_vla", None)
        sys.modules.pop("model_helper", None)
        assert model_runner.main() == 0
        provider = server.call_args.args[1]
        assert provider.predict({}) == {"action": {"values": [42]}}
