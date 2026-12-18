"""Validate the foreground SSH model mode without opening a connection."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from deploy.recipe import compose_recipe, parse_model_config, parse_recipe, parse_robot_config, split_recipe


def _example(name):
    path = Path(__file__).resolve().parents[1] / "config" / "deployment" / name
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def model():
    raw = _example("models/python.example.json")
    raw["host"] = {
        "connection": "ssh",
        "service_manager": "ssh",
        "address": "workspace.example",
        "user": "model",
        "auth": {"type": "key", "identity_file": "/example/key"},
    }
    return raw


@pytest.mark.parametrize("provider", ["python", "openpi", "lerobot", "starvla"])
def test_ssh_model_composes_and_round_trips(model, provider):
    model["model"]["provider"] = provider
    if provider != "python":
        model["model"].pop("entrypoint")
    parsed = parse_model_config(model)
    recipe = compose_recipe(_example("robot.example.json"), parsed)
    assert recipe.hosts["model"].service_manager == "ssh"
    assert recipe.hosts["robot"].service_manager == "user"
    assert recipe.tunnel.remote_bind == "127.0.0.1"
    _, restored = split_recipe(parse_recipe(recipe.model_dump()))
    assert restored.host == parsed.host
    assert restored.model.provider == provider


def test_ssh_manager_rejects_local_model(model):
    model["host"]["connection"] = "local"
    model["host"].pop("auth")
    with pytest.raises(ValidationError, match="connection=ssh"):
        parse_model_config(model)


def test_ssh_manager_rejects_robot_even_when_model_shares_alias():
    robot = _example("robot.example.json")
    robot["host"]["service_manager"] = "ssh"
    with pytest.raises(ValidationError, match="systemd"):
        parse_robot_config(robot)
    raw = _example("recipe.example.json")
    raw["hosts"]["robot"]["service_manager"] = "ssh"
    for alias in ("model", "robot"):
        raw["model"]["host"] = raw["tunnel"]["destination_host"] = alias
        with pytest.raises(ValidationError, match="systemd"):
            parse_recipe(raw)


def test_ssh_manager_requires_actual_model_role(model):
    raw = _example("recipe.example.json")
    raw["hosts"]["workspace"] = model["host"]
    with pytest.raises(ValidationError, match="service_manager=ssh"):
        parse_recipe(raw)
    raw["model"]["host"] = raw["tunnel"]["destination_host"] = "workspace"
    assert parse_recipe(raw).hosts["workspace"].service_manager == "ssh"


def test_ssh_manager_rejects_external_command_in_config_and_recipe(model):
    raw = compose_recipe(_example("robot.example.json"), model).model_dump()
    model["model"] = {"provider": "external", "command": ["custom-model"]}
    raw["model"] = {**model["model"], "host": "model"}
    with pytest.raises(ValidationError, match="external"):
        parse_model_config(model)
    with pytest.raises(ValidationError, match="external"):
        parse_recipe(raw)


@pytest.mark.parametrize("bind", ["0.0.0.0", "::1", "localhost", "127.0.0.2"])
def test_ssh_model_requires_exact_loopback_in_config_and_recipe(model, bind):
    raw = compose_recipe(_example("robot.example.json"), model).model_dump()
    model["endpoint"]["bind"] = raw["tunnel"]["remote_bind"] = bind
    with pytest.raises(ValidationError, match=r"127\.0\.0\.1"):
        parse_model_config(model)
    with pytest.raises(ValidationError, match=r"127\.0\.0\.1"):
        parse_recipe(raw)
