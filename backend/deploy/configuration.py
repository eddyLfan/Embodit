"""Expand concise component configs; runtime recipes remain one canonical schema."""
from copy import deepcopy
import getpass


def expand_component(raw, kind):
    if not isinstance(raw, dict):
        return raw
    value = deepcopy(raw)
    value.setdefault("name", value.get("config_id", ""))
    value.setdefault("host", {"connection": "local", "address": "127.0.0.1", "user": getpass.getuser(), "service_manager": "user"})
    if kind == "model":
        if "model" not in value and "entrypoint" in value:
            keys = ("entrypoint", "checkpoint", "python_executable", "source_path", "workdir", "environment", "setup", "load_kwargs", "predict_kwargs", "action_horizon", "startup_timeout_s")
            model = {k: value.pop(k) for k in keys if k in value}
            model["provider"] = "python"
            if "prompt" in value:
                model.setdefault("load_kwargs", {})["default_prompt"] = value.pop("prompt")
            value["model"] = model
        value.setdefault("endpoint", {"port": 8000})
    else:
        if "robot" not in value and "adapter" in value:
            client = {k: value.pop(k) for k in ("adapter", "action", "control", "telemetry", "observation_map", "default_prompt", "task_prompts") if k in value}
            client.setdefault("dry_run_observation_source", "adapter")
            action = client.get("action")
            if isinstance(action, dict):
                if "horizon" not in action:
                    action["horizon"] = (client.get("control") or {}).get("action_steps", 1)
                    client["horizon_from_model"] = True
            value["robot"] = {"ros": {"version": 0, "distro": "", "setup": []}, "bringup": {"command": ["true"]},
                              "client": {"builtin": "python_adapter", "config": client, "restart": "no"}}
        value.setdefault("tunnel", {"local_port": 8001})
    return value
