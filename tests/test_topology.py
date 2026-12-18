"""Validate the Linux workbench topology without opening a connection."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from deploy.recipe import compose_recipe, parse_model_config, parse_recipe, parse_robot_config, split_recipe


def _example(name):
    path = Path(__file__).resolve().parents[1] / "config" / "deployment" / name
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("provider", ["python", "openpi", "lerobot", "starvla"])
def test_model_composes_on_linux_without_model_ssh(provider):
    model = parse_model_config(_example(f"models/{provider}.example.json"))
    recipe = compose_recipe(_example("robot.example.json"), model)
    assert recipe.hosts["model"].service_manager == "process"
    assert {"port", "auth", "user"}.isdisjoint(recipe.model_dump()["hosts"]["model"])
    assert recipe.hosts["robot"].port == 2222
    robot, restored = split_recipe(parse_recipe(recipe.model_dump()))
    assert restored.host == model.host
    assert restored.model.provider == provider
    assert compose_recipe(robot, restored).tunnel == recipe.tunnel


@pytest.mark.parametrize("host", [
    {"connection": "ssh", "user": "model", "auth": {"type": "key", "identity_file": "/fixture/key"}},
    {"connection": "local", "service_manager": "ssh"},
    {"connection": "local", "tunnel_via": "workbench"},
    {"connection": "local", "address": "0.0.0.0"},
])
def test_reject_remote_or_ambiguous_model(host):
    with pytest.raises(ValidationError):
        parse_model_config({**_example("model.minimal.json"), "host": host})
    raw = _example("recipe.example.json")
    raw["hosts"]["model"] = host
    with pytest.raises(ValidationError):
        parse_recipe(raw)


@pytest.mark.parametrize("kind,section,key", [
    ("robot", "host", "address"), ("robot", "tunnel", "local_bind"), ("model", "endpoint", "bind"),
])
def test_listener_cannot_leave_loopback(kind, section, key):
    config = _example("robot.example.json" if kind == "robot" else "models/python.example.json")
    config[section][key] = "0.0.0.0"
    with pytest.raises(ValidationError):
        (parse_robot_config if kind == "robot" else parse_model_config)(config)


def test_conflicting_server_ports_are_rejected():
    raw = _example("recipe.example.json")
    raw["hosts"]["robot"]["port"] = raw["tunnel"]["remote_port"]
    with pytest.raises(ValidationError, match="端口冲突"):
        parse_recipe(raw)
