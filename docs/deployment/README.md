# Deployment configuration reference

**English** · [中文](README.zh-CN.md) · [Startup and forwarding](quickstart.md)

## 1. Runtime

Linux manages the local model and deployment sessions. Windows forwards web access and robot SSH over a single OpenSSH connection. The robot runs ROS, the SDK and the control client. Start with the [synthetic link check](quickstart.md). Keep profiles in `config/local/` on the Linux server.

> Configurations and model code can run commands. Power-on and pose initialization may precede Dry Run. Check the site and prepare a physical emergency stop.

## 2. Accounts and ports

| Robot `host` field | Meaning |
|---|---|
| `connection` / `address` | Fixed at `ssh` and `127.0.0.1`. Both may be omitted |
| `port` | Reverse listener on Linux, default `2222`, matching `--bridge-port` |
| `user` / `auth` | Robot login with server credentials. Prefer `key` with `identity_file` or `password_env` with `environment_variable` |
| `host_key_policy` | `accept-new` records the first key by default, `strict` requires a recorded key, `openssh` uses the Linux user's existing `~/.ssh/known_hosts` |
| `connect_timeout_s` | SSH timeout, default 8 seconds |
| `service_manager` | Robot systemd manager, `user` or `system` |

Omit the top-level model `host`. The model runs as the current Linux user. The local model and inference tunnel belong to the workbench or foreground CLI session.

```bash
bash embodit.sh recipe-compose config/local/robot.minimal.json config/local/model.minimal.json \
  --output config/local/session.recipe.json
bash embodit.sh recipe-validate config/local/session.recipe.json
```

## 3. Robot Config reference

Top-level fields: `version: 1`, `kind: robot`, unique `config_id` (`A-Z/a-z/0-9/_.-`, max 64), display `name`, `host`, `robot`, `tunnel`, and `runtime`.

### 3.1 `robot.ros`

| Field | Value |
|---|---|
| `version` | `1` or `2` |
| `distro` | e.g. `noetic` or `humble` |
| `setup` | Ordered absolute paths sourced on robot |
| `domain_id` | ROS2 only, `0..232` |
| `master_uri` | ROS1 only |
| `rmw_implementation` | Optional ROS2 RMW |

### 3.2 `robot.bringup`

| Field | Value |
|---|---|
| `command` | argv array, e.g. `["ros2","launch","pkg","robot.launch.py"]` |
| `workdir` | Optional absolute robot path |
| `setup` | Additional absolute setup files |
| `environment` | Environment object |
| `startup_timeout_s` | Startup allowance before readiness |
| `restart` | `no`, `on-failure`, or `always` |

Use `['bash','-lc','...']` explicitly for shell pipelines or redirection.

### 3.3 `robot.readiness`

| Field | Value |
|---|---|
| `timeout_s` | Overall timeout, default `60` |
| `interval_s` | Retry interval, default `1` |
| `nodes` | Required full node names |
| `topics` | Exact name/type plus rate/freshness |
| `services` | `{name,type}` entries |
| `actions` | `{name,type}` entries; unavailable for ROS1 readiness |

Topic fields are `name`, exact `type`, `minimum_rate_hz` (`0` disables rate check), `sample_seconds` (`>0` and `<=15`), and optional ROS2 `maximum_age_ms`. Do not configure freshness for message types without a header.

### 3.4 Lifecycle operations

`power_on`, `power_off`, `hold`, and `stop` share:

| Field | Value |
|---|---|
| `type` | `none`, `command`, `ros2_service`, or `ros1_service` |
| `command` | argv for `command` |
| `name` / `service_type` | Exact ROS service contract |
| `request` | JSON request; `{}` for empty |
| `timeout_s` | Operation timeout |

`hold` must stop new motion while preserving a safe state. `stop` is the fastest device-defined software stop. Neither replaces a hardware E-stop.

### 3.5 `robot.initial_pose`

| Field | Value |
|---|---|
| `type` | `none`, `command`, or `follow_joint_trajectory` |
| `action` | FollowJointTrajectory action |
| `command` | argv when type is `command` |
| `joint_state_topic` | Measured state topic |
| `joint_names` / `positions` | Equal-length ordered arrays in controller units |
| `duration_s` | Motion duration |
| `tolerance` | Maximum measured absolute error |
| `timeout_s` | Command and measurement timeout |

FollowJointTrajectory initial pose is ROS2-only. Example positions are not universal safe values.

### 3.6 `robot.client`

| Field | Value |
|---|---|
| `builtin` | `ros2_standard`, `python_adapter`, or omitted with `command` |
| `config` | Built-in client configuration |
| `command/workdir/setup/environment` | Custom client process |
| `startup_timeout_s` | Client readiness timeout |
| `restart` | Prefer `no` for Live behavior |
| `health` | `http`, `tcp`, `command`, or `ros_node` check |

For a custom Client, `command/workdir/setup/environment/startup_timeout_s/restart` follow the Bringup rules. Omit `client.host` in a component Config; composition sets it to `robot`.

`health` fields:

| Field | Value |
|---|---|
| `type` | `http`, `tcp`, `command`, or `ros_node` |
| `url` | Required for `http` |
| `host` / `port` | TCP target; host defaults to `127.0.0.1`, port is required for `tcp` |
| `command` | argv required for `command` |
| `name` | Full node name required for `ros_node` |
| `startup_timeout_s` | Overall wait; default `60` |
| `interval_s` | Probe interval; default `1` |

## 4. Standard ROS2 Client

Use this when observations are `JointState`, `Image`, or `CompressedImage`, and actions use `FollowJointTrajectory`. See [`../../examples/deployment/ros2_robot_client.example.json`](../../examples/deployment/ros2_robot_client.example.json).

| Field | Value |
|---|---|
| `node_name` / `status_topic` | Client identity and status output |
| `loop_rate_hz` | Inference loop rate |
| `watchdog_timeout_s` | Complete observe→infer→validate→send deadline |
| `observation_timeout_s` | Wait for all observations |
| `maximum_observation_age_ms` | Maximum local receive age |
| `observations` | Model key → ROS topic/type, plus `joints` for JointState |
| `controller.action` | FollowJointTrajectory action |
| `controller.server_timeout_s` | Action-server timeout |
| `action.joints` | Model output joint order |
| `action.horizon` / `rate_hz` | Required rows and trajectory frequency |
| `action.baseline_observation` | Observation used for first-step validation |
| `action.limits.minimum/maximum/max_step` | Per-dimension absolute and step limits |

Model output must be finite `[horizon][joint_count]` values in controller order and units.

## 5. Python Robot Adapter

Use this for a vendor SDK that does not map cleanly to standard ROS actions. Implement:

```python
class RobotAdapter:
    def __init__(self, config): ...
    def start(self): ...
    def observe(self) -> dict: ...
    def apply_action(self, row): ...
    def stop(self): ...
```

See [adapter source](../../examples/deployment/python_robot_adapter.py) and [client config](../../examples/deployment/python_robot_client.example.json).

### 5.1 Adapter fields

| Field | Value |
|---|---|
| `adapter.entrypoint` | `module:ClassName` |
| `adapter.source_file` | Absolute `.py` path on Embodit host; uploaded to robot |
| `adapter.source_path` | Absolute robot path when already installed |
| `adapter.module_search_paths` | Additional robot import paths |
| `adapter.python_executable` | Robot Python environment |
| `adapter.config` | Passed unchanged to constructor |

`source_file` basename must match the entrypoint module.

### 5.2 Observations and Dry Run

`default_prompt` sets the initial Prompt; `task_prompts` provides up to 1000 choices; `observation_map` renames adapter keys for the model. `dry_run_observation_source` is `synthetic` or `adapter`.

Synthetic vector:

```json
{"$synthetic":"vector","length":6,"value":0}
```

Synthetic image:

```json
{"$synthetic":"image","width":224,"height":224,"channels":3,"value":0}
```

Synthetic Dry Run does not import the vendor adapter. Adapter-backed Dry Run calls read-only `observe()` but never `apply_action()`.

### 5.3 Action safety

| Field | Value |
|---|---|
| `action.width` | Row width |
| `action.horizon` | Required output rows |
| `action.baseline_observation` | Observation key for first-step comparison |
| `action.minimum/maximum` | Per-dimension absolute limits |
| `action.max_step` | Per-dimension change limits |
| `action.initial_max_step` | Optional positive first-step limits, defaulting to `max_step`. Asynchronous control uses the stricter of the two per channel. |
| `action.max_step_policy` | `enforce` (default) rejects jumps. `warn` reports them and allows the model window to execute if all other checks pass. |
| `action.numerical_tolerance` | Scalar or per-dimension floating tolerance, not extra range |

All arrays must match `width`; values must be finite; `minimum < maximum`; `max_step > 0`.

### 5.4 Scheduling

| Field | Value |
|---|---|
| `control.rate_hz` / `dry_run_rate_hz` | Live and Dry Run rates |
| `control.watchdog_timeout_s` | Loop deadline |
| `control.max_episode_steps` | Optional maximum steps |
| `control.inference_mode` | `synchronous` or `asynchronous` |
| `control.action_steps` | Used rows per horizon, `1..horizon` |
| `control.asynchronous.request_after_steps` | `1..action_steps-1` or `auto` |
| `control.asynchronous.latency_margin_ms` | Auto-prefetch margin; default `30` |

Dry Run and Live check the shape and finiteness of the full prediction, then apply absolute and step limits to the execution window. The first window starts from the observed state. Asynchronous Live drops stale rows and compares the next window with the last command sent. The UI shows the first step warning when one occurs.

Pose return and replay always enforce step limits. Before sending commands, the client checks the interpolated path to the target or replay start against the adapter's reported limits when available. The pose list reloads when its file changes. During an incomplete import the UI can show the last valid list, but pose operations require a readable file.

For the [Astribot S1 example](../../config/deployment/assets/astribot-s1/README.md), the SDK submits the latest target at 250 Hz while the action timeline runs at 30 Hz. The OpenPI gripper correction, when enabled, accepts `astribot_gripper_zero_tolerance` in (0, 2] percentage points, default 1. Before Live, use a mock adapter to verify first-step rejection and pose interpolation, then check the measured state, limits and selected action window in Dry Run.

### 5.5 Telemetry

`telemetry.cameras` contains up to eight `{key,label}` items. `telemetry.state` and `telemetry.action` may define `label`, dimension `names`, and `units`. `max_image_bytes` defaults to 750 KB and is capped at 5 MB. `history_seconds` and `history_max_points` bound history. Images support JPEG/PNG/WebP and `mono8/rgb8/bgr8/rgba8/bgra8`.

## 6. Model Config reference

Top-level fields:

| Field | Value |
|---|---|
| `version` / `kind` | Fixed to `1` / `model` |
| `config_id` | Unique ID, at most 64 `A-Z/a-z/0-9/_.-` characters |
| `name` | Display name |
| `host` | Omit to use the Linux server |
| `model` | Provider and managed-process configuration |
| `endpoint` | Model-listener object containing the following bind/port fields |
| `endpoint.bind` | Model bind address; normally `127.0.0.1` |
| `endpoint.port` | Model port; composition maps it to the tunnel destination |

### 6.1 Common `model` fields

| Field | Value |
|---|---|
| `provider` | `python`, `openpi`, `lerobot`, `starvla`, or `external` |
| `host` | Omit or use `model` in a component Config; composition sets `model` |
| `command` | argv for `external` only; forbidden for managed providers |
| `workdir` | Absolute model-host working directory |
| `setup` | Absolute scripts sourced in order |
| `environment` | Process environment variables |
| `health` | `external` only; fields are defined in section 5.6 |
| `entrypoint` | Required for Python: `module:ClassName` or a factory |
| `checkpoint` | Host path or provider-supported identifier |
| `python_executable` | Provider Python environment |
| `load_method` / `predict_method` | Python method names; defaults `load` / `predict` |
| `load_kwargs` / `predict_kwargs` | Loader and inference arguments |
| `action_horizon` | Optional override composed into Robot Client horizon |
| `maximum_request_bytes` | Default 50 MB |
| `source_path` | Optional absolute provider source override |
| `startup_timeout_s` | Must include checkpoint load time |
| `restart` | Fixed at `no` for the supervised model process |

Do not set `command` or `health` for managed `python/openpi/lerobot/starvla` providers.

### 6.2 Custom Python model

Start from the minimal [`my_vla.py`](../../examples/deployment/my_vla.py)
example, or implement the same contract directly:

```python
class MyVLA:
    def load(self, checkpoint, **kwargs):
        self.model = YourModel.from_pretrained(checkpoint, **kwargs)

    def predict(self, observations, **kwargs):
        return self.model.predict(observations, **kwargs)
```

Set `entrypoint` to `module:ClassName`, or use a factory `create_model(checkpoint, **load_kwargs)`. `load_method` and `predict_method` override method names. Output must be finite `[horizon][width]`. Embodit supplies `/health`, `/infer`, serialization and request limits, then runs the model with the selected service manager.

### 6.3 Built-in checkpoint providers

| Provider | Checkpoint requirement | Typical option |
|---|---|---|
| OpenPI | Official directory normally identifies training config | `load_kwargs.config_name` for renamed/custom checkpoints |
| LeRobot | Complete `save_pretrained` directory and processors | `observation_map` for special feature names |
| StarVLA | Model config and normalization statistics beside weights | `load_kwargs.unnorm_key` for multiple domains |

For built-in OpenPI, LeRobot, and StarVLA providers, `workdir` must point to an
Embodit checkout containing `third_party/models/<provider>`. Install each provider
at the pinned source revision.

### 6.4 External provider

Use `external` only for an existing compatible service. Supply `command`, `health`, and runtime environment; the service must implement the internal `/health` and `/infer` contract.

## 7. Tunnel and runtime

Robot `tunnel` fields:

| Field | Value |
|---|---|
| `local_bind` / `local_port` | Robot-side endpoint used by Client |
| `server_alive_interval_s` / `server_alive_count_max` | SSH keepalive policy |
| `health_path` | Default `/health` |
| `startup_timeout_s` | Tunnel health timeout |

Composition sets `source_host=robot` and `destination_host=model` and takes the destination from the model `endpoint`. Linux opens the `-R` forward over robot SSH. Both ends bind to loopback.

Runtime fields:

| Field | Value |
|---|---|
| `default_mode` | Requested post-start mode, `dry_run` or `live`; `live` never bypasses the Dry Run arming gate |
| `auto_rollback` | Reverse rollback on startup failure |
| `stop_model_on_exit` | Fixed at `true`. Disconnect the robot alone to retain the model |
| `power_off_on_exit` | Call `power_off` on exit |
| `monitor_interval_s` | Component poll interval; default `2` |
| `component_failure_threshold` | Consecutive failures before fault; default `3` |

## 8. Read-only preflight and startup

Preflight checks the schema, host connectivity, users, required tools, model paths and Python. It checks systemd only where configured. For ROS it checks setup and CLI, then graph, types, rates and freshness if ROS is running. A stopped ROS graph produces a warning.

**Preflight cannot verify forwarding permissions.** Use `probe.model.json` to verify the route. Preflight opens no tunnel, starts no services and sends no power or motion commands.

```text
host and service manager
→ Model Runner + checkpoint
→ direct model health
→ inference route and health check
→ ROS bring-up
→ graph/type/rate/freshness
→ power_on
→ initial pose + measured tolerance
→ Robot Client
→ first complete inference
→ dry_run
```

With `auto_rollback=true`, any failure is recorded and cleaned up in reverse order.

## 9. Offline evaluation, Dry Run, Live, and stop behavior

### 9.1 Offline single-frame evaluation

Offline single-frame evaluation is a model-only check against a recorded dataset.
Prepare the model and wait until the orchestration reaches `MODEL_READY`; the
robot observation/control path, ROS bring-up, tunnel, and Robot Client must not be
connected. Select a dataset episode and frame. Embodit reads that frame's recorded
state, camera images, and task prompt, sends the observations directly to the
resident model, and compares the predicted action chunk with the aligned recorded
action. The result reports per-dimension and overall error metrics.

This path never powers the robot, reads live robot observations, starts a control
client, or sends an action. Model inference has a 30-second timeout. Each
orchestration permits only one offline request at a time (single-flight); a
concurrent request or an attempt to enter another mode while the request is active
is rejected.

Offline evaluation is not Dry Run or Live:

- Offline single-frame evaluation reads one recorded frame and talks only to a
  `MODEL_READY` model service.
- Dry Run runs the configured observation/tunnel/model/action-validation path,
  potentially using repeated synthetic or read-only adapter observations, but
  does not send controller/adapter actions.
- Live connects the robot control path and executes real actions only after all
  readiness and arming requirements succeed.

### 9.2 Dry Run-to-Live gate

Every orchestration starts in Dry Run, including a Recipe whose
`runtime.default_mode` is `live`. Both the Web UI and CLI may promote it to Live
only after Dry Run is ready and the latest action safety check passes. The Web
UI treats the explicit Enter Live click as the transition request and does not
ask for a second manual phrase. The CLI still requires the exact server-issued
one-time phrase within its 60-second validity window:

```text
LIVE <deployment_id> <6-character uppercase hexadecimal token>
```

The Web flow can request Live only from a ready, safety-passing Dry Run. CLI
`recipe-run --mode live` (and a Recipe default of `live`) requires an interactive
TTY before starting any service, waits for Dry Run, prints the challenge, and
reads one exact line.
An expired or mismatched phrase leaves the orchestration in Dry Run. There is no
path that bypasses Dry Run to reach Live.

### 9.3 Runtime behavior

- Dry Run executes observation, tunnel, model, and action validation without sending controller/adapter actions.
- Live executes real actions only after readiness and the Dry Run arming gate.
- Pause calls hold and keeps model/observations resident.
- Disconnect stops Client, ROS, and tunnel but keeps the model.
- Close also stops the model.
- Emergency stop prioritizes `robot.stop` without monitor debounce or waiting for the model.

Before normal experiments, test stop, hold, E-stop, Client crash, model timeout, network loss, ROS failure, and power-off at low speed with hardware E-stop reachable.

## 10. Diagnostics

- For web access check `bash embodit.sh status` and `bash embodit.sh logs 100` on Linux, then the Windows SSH process and ports.
- For robot access check SSH reachability from Windows, `host.port`, Linux credentials and robot systemd permissions. View model and tunnel logs in the workbench and ROS and Client unit journals on the robot.
- After network loss verify hardware safety, restore forwarding, check for remaining services and repeat Preflight and Dry Run. Use Ctrl+C to stop a foreground CLI session. Recovery with `recipe-stop FILE` targets remaining robot services and may trigger configured stop or power-off operations.

## Internal HTTP routes

The Web UI and `embodit.sh` are the supported operator interfaces. Routes under
`/api/...` are pre-1.0 implementation details and may change without a
compatibility guarantee; do not build an external control client against them.
