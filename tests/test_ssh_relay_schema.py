"""Exercise component and recipe validation using local fixture data only."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from deploy.recipe import compose_recipe, parse_model_config, parse_recipe, parse_robot_config, split_recipe


def example():
    path = Path(__file__).resolve().parents[1] / "config/deployment/recipe.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def relay():
    recipe = example()
    for side in ("robot", "model"):
        recipe["hosts"][side]["auth"] = {"type": "key", "identity_file": f"/fixture/{side}"}
    recipe["hosts"]["model"]["tunnel_via"] = "workbench"
    return recipe


def test_default_preserves_original_robot_tunnel_and_overrides():
    raw = example()
    raw["hosts"]["model"].update(tunnel_address="model.internal.invalid", tunnel_port=2222)
    recipe = parse_recipe(raw)
    assert recipe.hosts["model"].tunnel_via == "robot"
    robot, model = split_recipe(recipe)
    assert compose_recipe(robot, model).hosts == recipe.hosts


def test_relay_roundtrip_preserves_model_route_without_changing_robot():
    recipe = parse_recipe(relay())
    robot, model = split_recipe(recipe.model_dump(mode="json"))
    assert robot.host.tunnel_via == "robot"
    assert model.host.tunnel_via == "workbench"
    rebuilt = compose_recipe(robot.model_dump(mode="json"), model.model_dump(mode="json"))
    assert rebuilt.hosts == recipe.hosts
    assert rebuilt.tunnel == recipe.tunnel


@pytest.mark.parametrize("side", ["model", "robot"])
@pytest.mark.parametrize("invalid", ["local", "password", "password_env", "tunnel_address", "tunnel_port"])
def test_relay_requires_two_ssh_key_targets_without_route_overrides(side, invalid):
    raw = relay()
    host = raw["hosts"][side]
    if invalid == "local":
        host.update(connection="local", auth=None)
    elif invalid == "password":
        host["auth"] = {"type": "password", "password": "fixture"}
    elif invalid == "password_env":
        host["auth"] = {"type": "password_env", "environment_variable": "UNUSED"}
    else:
        host[invalid] = 2200 if invalid == "tunnel_port" else "model.internal.invalid"
    with pytest.raises(ValidationError, match="tunnel_via=workbench"):
        parse_recipe(raw)


@pytest.mark.parametrize(
    "robot_address,model_address",
    [("Model.invalid", "model.invalid."), ("192.0.2.1", "192.0.2.1"), ("2001:db8::1", "2001:0db8::1")],
)
def test_relay_requires_distinct_endpoints_even_for_different_accounts(robot_address, model_address):
    raw = relay()
    raw["hosts"]["robot"]["address"] = robot_address
    raw["hosts"]["model"]["address"] = model_address
    with pytest.raises(ValidationError, match="SSH 地址或端口"):
        parse_recipe(raw)
    raw["hosts"]["model"]["port"] = 2222
    assert parse_recipe(raw).hosts["model"].port == 2222


@pytest.mark.parametrize("bind", ["local_bind", "remote_bind"])
def test_relay_refuses_non_loopback_binds(bind):
    raw = relay()
    raw["tunnel"][bind] = "0.0.0.0"
    with pytest.raises(ValidationError, match=bind):
        parse_recipe(raw)


def test_relay_rejected_on_robot_and_invalid_standalone_model():
    robot, model = split_recipe(relay())
    body = robot.model_dump(mode="json")
    body["host"]["tunnel_via"] = "workbench"
    with pytest.raises(ValidationError, match="仅可设置在模型主机"):
        parse_robot_config(body)
    endpoint = model.model_dump(mode="json")
    endpoint["endpoint"]["bind"] = "localhost"
    with pytest.raises(ValidationError, match="remote_bind"):
        parse_model_config(endpoint)
    raw = relay()
    raw["hosts"]["robot"]["tunnel_via"] = "workbench"
    with pytest.raises(ValidationError, match="仅可设置在模型主机"):
        parse_recipe(raw)


def test_composition_validates_pair_and_rejects_unknown_routes():
    robot, model = split_recipe(relay())
    body = robot.model_dump(mode="json")
    body["host"]["auth"] = {"type": "password_env", "environment_variable": "UNUSED"}
    with pytest.raises(ValidationError, match="auth.type=key"):
        compose_recipe(body, model)
    raw = relay()
    raw["hosts"]["model"]["tunnel_via"] = "unknown"
    with pytest.raises(ValidationError, match="tunnel_via"):
        parse_recipe(raw)
