"""Public assets compose without importing a vendor SDK or loading weights."""
import ast
import copy
import json
from pathlib import Path

import pytest

from deploy.recipe import compose_recipe, parse_model_config

ROOT = Path(__file__).resolve().parents[1]
ASSET = ROOT / "config/deployment/assets/astribot-s1"
TASKS = json.loads((ASSET / "tasks.json").read_text())["tasks"]
MODELS = sorted(ASSET.glob("*.model.json"))


@pytest.mark.parametrize("model_path", MODELS, ids=lambda p: p.stem)
@pytest.mark.parametrize("task", TASKS, ids=lambda t: t["task"])
def test_task_profiles_compose_with_s1(model_path, task):
    robot = json.loads((ASSET / "robot.json").read_text())
    model = json.loads(model_path.read_text())
    body = model.get("model", model)
    kwargs = body["load_kwargs"]
    kwargs["default_prompt"] = task["prompt"]
    if "norm_stats_asset_id" in kwargs:
        kwargs["norm_stats_asset_id"] = task["openpi_norm_stats_asset_id"]
    elif "task" in kwargs:
        kwargs["task"] = task["lingbot_task"]
    else:
        kwargs["unnorm_key"] = task["openvla_unnorm_key"]
    before = copy.deepcopy((robot, model))
    recipe = compose_recipe(robot, model)
    assert (robot, model) == before
    client = recipe.robot.client.config
    assert client["action"]["width"] == 16
    assert client["action"]["horizon"] == recipe.model.action_horizon
    assert client["control"]["action_steps"] == 10
    assert client["default_prompt"] == task["prompt"]
    assert client["dry_run_observation_source"] == "adapter"
    assert "dry_run_observations" not in client
    # A public asset must not inherit the experiment's relaxed first step.
    assert "initial_max_step" not in client["action"]
    assert "numerical_tolerance" not in client["action"]
    for key in ("minimum", "maximum", "max_step"):
        assert len(client["action"][key]) == 16
    assert client["adapter"]["config"]["part_sizes"] == [7, 1, 7, 1]
    assert [c["observation_key"] for c in client["adapter"]["config"]["cameras"]] == [
        "observation/image", "observation/wrist_image", "observation/right_wrist_image"]
    if model_path.name.startswith("openvla"):
        assert recipe.model.action_horizon == 25
        assert recipe.model.environment["ASTRIBOT_NUM_ACTIONS_CHUNK"] == "25"
        assert kwargs["action_horizon"] == 25
    else:
        assert recipe.model.action_horizon == 50


def test_asset_sources_and_task_norms_exist():
    # Parse source syntax without importing hardware/GPU dependencies.
    for path in MODELS:
        config = parse_model_config(json.loads(path.read_text()))
        if config.model.provider == "python":
            source = config.model.source_path.replace("/path/to/Embodit", str(ROOT))
            module, symbol = config.model.entrypoint.split(":")
            tree = ast.parse((Path(source) / (module + ".py")).read_text())
            assert any(isinstance(n, ast.ClassDef) and n.name == symbol for n in tree.body)
    robot = json.loads((ASSET / "robot.json").read_text())
    adapter = robot["robot"]["client"]["config"]["adapter"]
    source = Path(adapter["source_file"].replace("/path/to/Embodit", str(ROOT)))
    assert source.stem == adapter["entrypoint"].split(":")[0]
    ast.parse(source.read_text())
    ling = ROOT / "third_party/models/lingbot-vla-v2"
    for task in TASKS:
        name = task["task"]
        assert task["lingbot_task"] == task["openvla_unnorm_key"] == name
        assert task["openpi_norm_stats_asset_id"] == "astribot_retrain_v1/" + name
        assert (ling / "deploy/embodit/retrain_v1" / name / "lingbotvla_cli.yaml").is_file()
        assert (ling / "assets/norm_stats" / ("astribot_retrain_v1_" + name + ".json")).is_file()


def test_public_assets_do_not_include_local_machine_settings():
    for path in ASSET.glob("*.json"):
        text = path.read_text()
        for private in ("/home/acting/", "/home/astribot/", "/media/vlm/", "geomem", "password"):
            assert private not in text.lower()
    robot = json.loads((ASSET / "robot.json").read_text())
    assert robot["host"]["address"] == "robot.example"
    assert robot["host"]["auth"]["identity_file"].startswith("/path/to/")
