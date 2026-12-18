"""Composable deployment configs and runtime recipe for real robots.

Robot/model Config documents are independently reusable. By default the robot
connects directly to the model. A workbench relay must be explicitly selected.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import os
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class SshAuth(StrictModel):
    type: Literal["key", "password", "password_env"]
    identity_file: str | None = None
    password: str | None = None
    environment_variable: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )

    @model_validator(mode="after")
    def validate_auth(self) -> "SshAuth":
        if self.type == "key":
            if not self.identity_file:
                raise ValueError("key 认证必须配置 identity_file")
        elif self.type == "password":
            if not self.password:
                raise ValueError("password 认证必须配置 password")
        elif not self.environment_variable:
            raise ValueError("password_env 认证必须配置 environment_variable")
        return self

    def resolved_password(self) -> str | None:
        if self.type == "password":
            return self.password
        if self.type == "password_env":
            value = os.environ.get(self.environment_variable or "", "")
            if not value:
                raise ValueError(f"SSH 密码环境变量未设置：{self.environment_variable}")
            return value
        return None


class RecipeHost(StrictModel):
    connection: Literal["ssh", "local"] = "ssh"
    address: str = Field(min_length=1)
    port: int = Field(default=22, ge=1, le=65535)
    # The robot may reach the model host over a different network from
    # the management PC. These settings never change the manager's SSH target.
    tunnel_via: Literal["robot", "workbench"] = "robot"
    tunnel_address: str | None = Field(default=None, min_length=1)
    tunnel_port: int | None = Field(default=None, ge=1, le=65535)
    user: str = Field(min_length=1)
    auth: SshAuth | None = None
    connect_timeout_s: int = Field(default=8, ge=1, le=60)
    host_key_policy: Literal["strict", "accept-new", "openssh"] = "accept-new"
    service_manager: Literal["system", "user", "ssh"] = "system"

    @model_validator(mode="after")
    def validate_target(self) -> "RecipeHost":
        if self.tunnel_via == "workbench":
            self.require_relay_access()
        if self.tunnel_address and (
            self.tunnel_address.startswith("-") or any(c.isspace() or c in "@,/" for c in self.tunnel_address)
        ):
            raise ValueError("tunnel_address 需要填写单个模型服务器 IP 或主机名")
        if self.service_manager == "ssh" and self.connection != "ssh":
            raise ValueError("service_manager=ssh 需要 connection=ssh 的 Linux 模型主机")
        if self.connection == "ssh" and self.auth is None:
            raise ValueError("SSH 主机必须配置 auth")
        if self.connection == "local" and self.auth is not None:
            raise ValueError("本地主机由 Embodit 直接执行，不能配置 SSH auth")
        for label, value in (("address", self.address), ("user", self.user)):
            local_account = self.connection == "local" and label == "user" and os.name == "nt"
            if not value.strip() or value.startswith("-") or any(
                char.isspace() and not (local_account and char == " ") for char in value
            ):
                raise ValueError(f"主机 {label} 非法")
        if "@" in self.user:
            raise ValueError("主机 user 不能包含 @")
        return self

    def require_systemd(self) -> None:
        if self.tunnel_via == "workbench":
            raise ValueError("tunnel_via=workbench 仅可设置在模型主机上")
        if self.service_manager == "ssh":
            raise ValueError("service_manager=ssh 仅可用于模型主机，本体必须使用 systemd")

    def require_relay_access(self) -> None:
        if self.connection != "ssh" or self.auth is None or self.auth.type != "key":
            raise ValueError("tunnel_via=workbench 要求两端均配置 connection=ssh 和 auth.type=key")
        if self.tunnel_address is not None or self.tunnel_port is not None:
            raise ValueError("tunnel_via=workbench 不能与 tunnel_address 或 tunnel_port 混用")

    def ssh_endpoint(self) -> tuple[str, int]:
        # Compare literal addresses and DNS spellings without network lookups.
        address = self.address.casefold().rstrip(".")
        try:
            address = str(ipaddress.ip_address(address.strip("[]")))
        except ValueError:
            pass
        return address, self.port

    def validate_model_manager(self, model: ModelService, bind: str) -> None:
        if self.tunnel_via == "workbench" and bind != "127.0.0.1":
            raise ValueError("tunnel_via=workbench 的模型端点 remote_bind 必须为 127.0.0.1")
        if self.service_manager != "ssh":
            return
        if model.provider == "external":
            raise ValueError("service_manager=ssh 不支持 external 模型")
        if bind != "127.0.0.1":
            raise ValueError("service_manager=ssh 的模型端点必须绑定 127.0.0.1")


class CommandSpec(StrictModel):
    command: list[str] = Field(default_factory=list)
    workdir: str | None = None
    setup: list[str] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    startup_timeout_s: PositiveFloat = 60
    restart: Literal["no", "on-failure", "always"] = "on-failure"

    @model_validator(mode="after")
    def validate_command(self) -> "CommandSpec":
        generated_model_command = getattr(self, "provider", "external") != "external"
        if not self.command and getattr(self, "builtin", None) is None and not generated_model_command:
            raise ValueError("command 至少需要一个参数")
        if any(not item or "\x00" in item for item in self.command):
            raise ValueError("command 不允许空参数或 NUL")
        # Managed services run on Linux even when the workbench runs on Windows.
        if self.workdir is not None and not PurePosixPath(self.workdir).is_absolute():
            raise ValueError("workdir 必须使用目标主机绝对路径")
        if any(not PurePosixPath(path).is_absolute() for path in self.setup):
            raise ValueError("setup 必须使用目标主机绝对路径")
        invalid_environment = [
            key for key in self.environment if not re_fullmatch_environment_name(key)
        ]
        if invalid_environment:
            raise ValueError("environment 包含非法变量名：" + ", ".join(invalid_environment))
        return self


class HealthCheck(StrictModel):
    type: Literal["http", "tcp", "command", "ros_node"]
    url: str | None = None
    host: str = "127.0.0.1"
    port: int | None = Field(default=None, ge=1, le=65535)
    command: list[str] = Field(default_factory=list)
    name: str | None = None
    startup_timeout_s: PositiveFloat = 60
    interval_s: PositiveFloat = 1

    @model_validator(mode="after")
    def validate_health(self) -> "HealthCheck":
        if self.type == "http" and not self.url:
            raise ValueError("HTTP health 必须配置 url")
        if self.type == "tcp" and self.port is None:
            raise ValueError("TCP health 必须配置 port")
        if self.type == "command" and not self.command:
            raise ValueError("command health 必须配置 command")
        if self.type == "ros_node" and not self.name:
            raise ValueError("ros_node health 必须配置 name")
        return self


class ManagedService(CommandSpec):
    host: str | None = None
    health: HealthCheck | None = None


class ModelService(ManagedService):
    """Model process description.

    Built-in OpenPI/LeRobot/StarVLA providers take a checkpoint and use a
    pinned adapter. ``python`` accepts a user entrypoint implementing ``load``
    and ``predict``. ``external`` preserves the command/HTTP contract for an
    already deployed inference service.
    """

    provider: Literal["external", "python", "openpi", "lerobot", "starvla"] = "external"
    entrypoint: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_.]*$",
    )
    checkpoint: str | None = None
    python_executable: str = "python3"
    load_method: str = Field(default="load", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    predict_method: str = Field(default="predict", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    load_kwargs: dict[str, Any] = Field(default_factory=dict)
    predict_kwargs: dict[str, Any] = Field(default_factory=dict)
    action_horizon: PositiveInt | None = None
    maximum_request_bytes: int = Field(default=50_000_000, ge=1024, le=1_000_000_000)
    source_path: str | None = None

    @model_validator(mode="after")
    def validate_provider(self) -> "ModelService":
        if self.provider == "python":
            if not self.entrypoint:
                raise ValueError("python 模型必须配置 entrypoint")
            if not self.checkpoint:
                raise ValueError("python 模型必须配置 checkpoint")
            if self.command:
                raise ValueError("python 模型由 Embodit 自动启动，不能同时配置 command")
            if self.health is not None:
                raise ValueError("python 模型健康检查由 Embodit 自动生成，不能配置 health")
        elif self.provider in {"openpi", "lerobot", "starvla"}:
            if not self.checkpoint:
                raise ValueError(f"{self.provider} 模型必须配置 checkpoint")
            if self.entrypoint:
                raise ValueError(f"{self.provider} 是内置 Provider，不能配置 entrypoint")
            if self.command:
                raise ValueError(f"{self.provider} 模型由 Embodit 自动启动，不能同时配置 command")
            if self.health is not None:
                raise ValueError(f"{self.provider} 模型健康检查由 Embodit 自动生成，不能配置 health")
            if not self.workdir:
                raise ValueError(f"{self.provider} 模型必须配置包含 third_party/models 的目标主机 workdir")
        if self.provider != "external" and (not self.python_executable or "\x00" in self.python_executable):
            raise ValueError("python_executable 非法")
        if self.source_path is not None and not PurePosixPath(self.source_path).is_absolute():
            raise ValueError("source_path 必须使用目标主机绝对路径")
        return self


class RobotClientService(ManagedService):
    builtin: Literal["ros2_standard", "python_adapter"] | None = None
    config: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_builtin(self) -> "RobotClientService":
        if self.builtin is not None and self.command:
            raise ValueError("内置 Robot Client 由 Embodit 自动生成，不能同时配置 command")
        if self.builtin == "ros2_standard":
            if not isinstance(self.config, dict):
                raise ValueError("ros2_standard Client 必须配置 config")
            required = {"observations", "controller", "action"}
            missing = sorted(required - set(self.config))
            if missing:
                raise ValueError("ros2_standard Client config 缺少：" + ", ".join(missing))
        elif self.builtin == "python_adapter":
            if not isinstance(self.config, dict):
                raise ValueError("python_adapter Client 必须配置 config")
            required = {"adapter", "action"}
            missing = sorted(required - set(self.config))
            if missing:
                raise ValueError("python_adapter Client config 缺少：" + ", ".join(missing))
            adapter = self.config.get("adapter")
            if not isinstance(adapter, dict) or not isinstance(adapter.get("entrypoint"), str):
                raise ValueError("python_adapter Client adapter.entrypoint 必须配置")
            entrypoint = adapter["entrypoint"]
            module, separator, attribute = entrypoint.partition(":")
            if not separator or not module or not attribute:
                raise ValueError("python_adapter Client adapter.entrypoint 必须使用 module:ClassName")
            source_path = adapter.get("source_path")
            if source_path is not None and (not isinstance(source_path, str) or not PurePosixPath(source_path).is_absolute()):
                raise ValueError("python_adapter Client adapter.source_path 必须是本体上的绝对路径")
            module_search_paths = adapter.get("module_search_paths", [])
            if not isinstance(module_search_paths, list) or any(
                not isinstance(path, str) or not PurePosixPath(path).is_absolute()
                for path in module_search_paths
            ):
                raise ValueError(
                    "python_adapter Client adapter.module_search_paths 必须是本体上的绝对路径数组"
                )
            source_file = adapter.get("source_file")
            if source_file is not None:
                # This optional upload is read by the workbench, not the target.
                if not isinstance(source_file, str) or not Path(source_file).is_absolute():
                    raise ValueError("python_adapter Client adapter.source_file 必须是 Embodit 主机上的绝对路径")
                if Path(source_file).suffix != ".py":
                    raise ValueError("python_adapter Client adapter.source_file 必须是 Python 文件")
                if "." in module or Path(source_file).stem != module:
                    raise ValueError("adapter.source_file 文件名必须与 entrypoint 模块名一致")
            python_executable = adapter.get("python_executable", "python3")
            if not isinstance(python_executable, str) or not python_executable or "\x00" in python_executable:
                raise ValueError("python_adapter Client adapter.python_executable 非法")
            task_prompts = self.config.get("task_prompts")
            if task_prompts is not None and (
                not isinstance(task_prompts, list)
                or not 1 <= len(task_prompts) <= 1000
                or any(
                    not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000
                    for prompt in task_prompts
                )
            ):
                raise ValueError("python_adapter Client task_prompts 必须是 1 到 1000 项的非空字符串数组")
            action = self.config.get("action")
            if not isinstance(action, dict):
                raise ValueError("python_adapter Client action 必须是对象")
            width = action.get("width")
            if not isinstance(width, int) or isinstance(width, bool) or width <= 0:
                raise ValueError("python_adapter Client action.width 必须是正整数")
            horizon = action.get("horizon", 1)
            if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
                raise ValueError("python_adapter Client action.horizon 必须是正整数")
            for name in ("minimum", "maximum", "max_step", "initial_max_step"):
                if name == "initial_max_step" and name not in action:
                    continue
                values = action.get(name)
                if not isinstance(values, list) or len(values) != width:
                    raise ValueError(f"python_adapter Client action.{name} 维度必须等于 width")
                if any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    for value in values
                ):
                    raise ValueError(f"python_adapter Client action.{name} 必须是有限数值数组")
            if any(low >= high for low, high in zip(action["minimum"], action["maximum"])):
                raise ValueError("python_adapter Client action.minimum 必须逐维小于 maximum")
            for name in ("max_step", "initial_max_step"):
                if any(step <= 0 for step in action.get(name, [])):
                    raise ValueError(f"python_adapter Client action.{name} 必须逐维大于 0")
            if action.get("max_step_policy", "enforce") not in ("enforce", "warn"):
                raise ValueError("python_adapter Client action.max_step_policy 必须是 enforce 或 warn")
            numerical_tolerance = action.get("numerical_tolerance", 1e-6)
            tolerances = (
                numerical_tolerance
                if isinstance(numerical_tolerance, list)
                else [numerical_tolerance] * width
            )
            if len(tolerances) != width or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0
                for value in tolerances
            ):
                raise ValueError(
                    "python_adapter Client action.numerical_tolerance 必须是非负有限数值或与 width 等长的数组"
                )
            baseline = action.get("baseline_observation")
            if not isinstance(baseline, str) or not baseline:
                raise ValueError("python_adapter Client action.baseline_observation 必须配置")
            dry_run_source = self.config.get("dry_run_observation_source", "synthetic")
            if dry_run_source not in {"synthetic", "adapter"}:
                raise ValueError(
                    "python_adapter Client dry_run_observation_source 必须是 synthetic 或 adapter"
                )
            if dry_run_source == "synthetic" and not isinstance(self.config.get("dry_run_observations"), dict):
                raise ValueError("python_adapter Client synthetic Dry Run 必须配置 dry_run_observations 对象")
            telemetry = self.config.get("telemetry", {})
            if not isinstance(telemetry, dict):
                raise ValueError("python_adapter Client telemetry 必须是对象")
            maximum_image_bytes = telemetry.get("max_image_bytes", 750_000)
            if (
                not isinstance(maximum_image_bytes, int)
                or isinstance(maximum_image_bytes, bool)
                or not 1 <= maximum_image_bytes <= 5_000_000
            ):
                raise ValueError("python_adapter Client telemetry.max_image_bytes 必须在 1 到 5000000 之间")
            cameras = telemetry.get("cameras", [])
            if not isinstance(cameras, list) or len(cameras) > 8:
                raise ValueError("python_adapter Client telemetry.cameras 必须是最多 8 项的数组")
            for camera in cameras:
                if not isinstance(camera, dict) or not isinstance(camera.get("key"), str) or not camera["key"]:
                    raise ValueError("python_adapter Client telemetry.cameras[].key 必须配置")
            for section_name in ("state", "action"):
                section = telemetry.get(section_name, {})
                if not isinstance(section, dict):
                    raise ValueError(f"python_adapter Client telemetry.{section_name} 必须是对象")
                names = section.get("names")
                if names is not None and (
                    not isinstance(names, list) or any(not isinstance(item, str) for item in names)
                ):
                    raise ValueError(f"python_adapter Client telemetry.{section_name}.names 必须是字符串数组")
                units = section.get("units")
                if units is not None and not isinstance(units, (str, list)):
                    raise ValueError(
                        f"python_adapter Client telemetry.{section_name}.units 必须是字符串或数组"
                    )
                if isinstance(units, list) and any(not isinstance(item, str) for item in units):
                    raise ValueError(
                        f"python_adapter Client telemetry.{section_name}.units 只能包含字符串"
                    )
            action_names = telemetry.get("action", {}).get("names")
            if isinstance(action_names, list) and len(action_names) != width:
                raise ValueError("python_adapter Client telemetry.action.names 维度必须等于 action.width")
            control = self.config.get("control", {})
            if not isinstance(control, dict):
                raise ValueError("python_adapter Client control 必须是对象")
            for name in ("rate_hz", "dry_run_rate_hz", "max_episode_steps", "watchdog_timeout_s"):
                value = control.get(name)
                if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or value <= 0
                ):
                    raise ValueError(f"python_adapter Client control.{name} 必须大于 0")
            inference_mode = control.get("inference_mode", "synchronous")
            if inference_mode not in {"synchronous", "asynchronous"}:
                raise ValueError(
                    "python_adapter Client control.inference_mode 必须是 synchronous 或 asynchronous"
                )
            action_steps = control.get("action_steps", horizon)
            if (
                isinstance(action_steps, bool)
                or not isinstance(action_steps, int)
                or not 1 <= action_steps <= horizon
            ):
                raise ValueError(
                    "python_adapter Client control.action_steps 必须在 1 到 action.horizon 之间"
                )
            asynchronous = control.get("asynchronous", {})
            if not isinstance(asynchronous, dict):
                raise ValueError("python_adapter Client control.asynchronous 必须是对象")
            request_after_steps = asynchronous.get(
                "request_after_steps",
                "auto",
            )
            if (
                request_after_steps != "auto"
                and (isinstance(request_after_steps, bool) or not isinstance(request_after_steps, int))
            ):
                raise ValueError(
                    "python_adapter Client control.asynchronous.request_after_steps 必须是整数或 auto"
                )
            if (
                inference_mode == "asynchronous"
                and request_after_steps != "auto"
                and not 1 <= request_after_steps < action_steps
            ):
                raise ValueError(
                    "异步推理要求 control.asynchronous.request_after_steps 在 1 到 action_steps-1 之间"
                )
            latency_margin_ms = asynchronous.get("latency_margin_ms", 30)
            if (
                isinstance(latency_margin_ms, bool)
                or not isinstance(latency_margin_ms, (int, float))
                or not math.isfinite(float(latency_margin_ms))
                or float(latency_margin_ms) < 0
            ):
                raise ValueError(
                    "python_adapter Client control.asynchronous.latency_margin_ms 必须是非负有限数值"
                )
        return self


class TunnelSpec(StrictModel):
    source_host: str
    destination_host: str
    local_bind: str = "127.0.0.1"
    local_port: int = Field(ge=1, le=65535)
    remote_bind: str = "127.0.0.1"
    remote_port: int = Field(ge=1, le=65535)
    server_alive_interval_s: int = Field(default=10, ge=1, le=300)
    server_alive_count_max: int = Field(default=3, ge=1, le=20)
    restart: Literal["on-failure", "always"] = "always"
    health_path: str = "/health"
    startup_timeout_s: PositiveFloat = 30


class RosRuntime(StrictModel):
    version: Literal[0, 1, 2]
    distro: str
    setup: list[str]
    domain_id: int | None = Field(default=None, ge=0, le=232)
    master_uri: str | None = None
    rmw_implementation: str | None = None

    @model_validator(mode="after")
    def validate_ros(self) -> "RosRuntime":
        if any(not PurePosixPath(path).is_absolute() for path in self.setup):
            raise ValueError("ROS setup 必须使用本体主机绝对路径")
        if self.version == 1 and self.domain_id is not None:
            raise ValueError("ROS1 不支持 domain_id")
        if self.version == 2 and self.master_uri is not None:
            raise ValueError("ROS2 不支持 master_uri")
        return self


class TopicRequirement(StrictModel):
    name: str = Field(pattern=r"^/")
    type: str
    minimum_rate_hz: float = Field(default=0, ge=0)
    sample_seconds: float = Field(default=2, gt=0, le=15)
    maximum_age_ms: float | None = Field(default=None, gt=0)


class TypedRequirement(StrictModel):
    name: str = Field(pattern=r"^/")
    type: str


class RosReadiness(StrictModel):
    timeout_s: PositiveFloat = 60
    interval_s: PositiveFloat = 1
    nodes: list[str] = Field(default_factory=list)
    topics: list[TopicRequirement] = Field(default_factory=list)
    services: list[TypedRequirement] = Field(default_factory=list)
    actions: list[TypedRequirement] = Field(default_factory=list)


class RobotOperation(StrictModel):
    type: Literal["none", "command", "ros2_service", "ros1_service"] = "none"
    command: list[str] = Field(default_factory=list)
    name: str | None = None
    service_type: str | None = None
    request: dict[str, Any] = Field(default_factory=dict)
    timeout_s: PositiveFloat = 15

    @model_validator(mode="after")
    def validate_operation(self) -> "RobotOperation":
        if self.type == "command" and not self.command:
            raise ValueError("command operation 必须配置 command")
        if self.type in {"ros1_service", "ros2_service"} and (not self.name or not self.service_type):
            raise ValueError("ROS service operation 必须配置 name 和 service_type")
        return self


class InitialPose(StrictModel):
    type: Literal["none", "follow_joint_trajectory", "command"] = "none"
    action: str | None = None
    command: list[str] = Field(default_factory=list)
    joint_state_topic: str = "/joint_states"
    joint_names: list[str] = Field(default_factory=list)
    positions: list[float] = Field(default_factory=list)
    duration_s: PositiveFloat = 5
    tolerance: PositiveFloat = 0.03
    timeout_s: PositiveFloat = 20

    @model_validator(mode="after")
    def validate_pose(self) -> "InitialPose":
        if self.type == "command" and not self.command:
            raise ValueError("command initial_pose 必须配置 command")
        if self.type == "follow_joint_trajectory":
            if not self.action or not self.joint_names or not self.positions:
                raise ValueError("trajectory initial_pose 缺少 action/joint_names/positions")
            if len(self.joint_names) != len(self.positions):
                raise ValueError("initial_pose joint_names 与 positions 维度不一致")
        return self


class RobotDeployment(StrictModel):
    host: str
    ros: RosRuntime
    bringup: CommandSpec
    readiness: RosReadiness = Field(default_factory=RosReadiness)
    power_on: RobotOperation = Field(default_factory=RobotOperation)
    power_off: RobotOperation = Field(default_factory=RobotOperation)
    hold: RobotOperation = Field(default_factory=RobotOperation)
    stop: RobotOperation = Field(default_factory=RobotOperation)
    initial_pose: InitialPose = Field(default_factory=InitialPose)
    client: RobotClientService


class RuntimePolicy(StrictModel):
    default_mode: Literal["dry_run", "live"] = "dry_run"
    auto_rollback: bool = True
    stop_model_on_exit: bool = True
    power_off_on_exit: bool = False
    monitor_interval_s: float = Field(default=2, gt=0, le=60)
    component_failure_threshold: int = Field(default=3, ge=1, le=20)


class RobotBody(StrictModel):
    """Reusable robot-only portion of a deployment.

    Host references deliberately live outside this model so one robot config
    can be paired with any model config without editing internal aliases.
    """

    ros: RosRuntime
    bringup: CommandSpec
    readiness: RosReadiness = Field(default_factory=RosReadiness)
    power_on: RobotOperation = Field(default_factory=RobotOperation)
    power_off: RobotOperation = Field(default_factory=RobotOperation)
    hold: RobotOperation = Field(default_factory=RobotOperation)
    stop: RobotOperation = Field(default_factory=RobotOperation)
    initial_pose: InitialPose = Field(default_factory=InitialPose)
    client: RobotClientService

    @model_validator(mode="after")
    def validate_client_runtime(self) -> "RobotBody":
        if self.client.builtin == "ros2_standard" and self.ros.version != 2:
            raise ValueError("内置 ros2_standard Client 只能用于 ROS2")
        return self


class RobotTunnelConfig(StrictModel):
    """Robot-side half of the managed model tunnel."""

    local_bind: str = "127.0.0.1"
    local_port: int = Field(ge=1, le=65535)
    server_alive_interval_s: int = Field(default=10, ge=1, le=300)
    server_alive_count_max: int = Field(default=3, ge=1, le=20)
    restart: Literal["on-failure", "always"] = "always"
    health_path: str = "/health"
    startup_timeout_s: PositiveFloat = 30


class ModelEndpoint(StrictModel):
    """Model-side endpoint consumed by a robot tunnel."""

    bind: str = "127.0.0.1"
    port: int = Field(ge=1, le=65535)


class RobotConfig(StrictModel):
    @model_validator(mode="before")
    @classmethod
    def expand_concise(cls, raw):
        from .configuration import expand_component
        return expand_component(raw, "robot")

    version: Literal[1] = 1
    kind: Literal["robot"] = "robot"
    config_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1)
    host: RecipeHost
    robot: RobotBody
    tunnel: RobotTunnelConfig
    runtime: RuntimePolicy = Field(default_factory=RuntimePolicy)

    @model_validator(mode="after")
    def validate_robot_host(self) -> "RobotConfig":
        self.host.require_systemd()
        return self


class ModelConfig(StrictModel):
    @model_validator(mode="before")
    @classmethod
    def expand_concise(cls, raw):
        from .configuration import expand_component
        return expand_component(raw, "model")

    version: Literal[1] = 1
    kind: Literal["model"] = "model"
    config_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1)
    host: RecipeHost
    model: ModelService
    endpoint: ModelEndpoint

    @model_validator(mode="after")
    def validate_service_host(self) -> "ModelConfig":
        # Component configs have no recipe host namespace. Accept an omitted
        # host or the canonical alias only, then normalize during composition.
        if self.model.host not in {None, "model"}:
            raise ValueError("模型配置中的 model.host 必须为空或为 model")
        self.host.validate_model_manager(self.model, self.endpoint.bind)
        return self


class DeploymentRecipe(StrictModel):
    version: Literal[2]
    deployment_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1)
    hosts: dict[str, RecipeHost]
    model: ModelService
    tunnel: TunnelSpec
    robot: RobotDeployment
    runtime: RuntimePolicy = Field(default_factory=RuntimePolicy)

    @model_validator(mode="after")
    def validate_references(self) -> "DeploymentRecipe":
        if not self.deployment_id.strip("."):
            raise ValueError("deployment_id 不能是目录标记")
        model_host = self.model.host
        if not model_host:
            raise ValueError("model.host 必须配置")
        references = {
            "model.host": model_host,
            "tunnel.source_host": self.tunnel.source_host,
            "tunnel.destination_host": self.tunnel.destination_host,
            "robot.host": self.robot.host,
        }
        missing = [f"{field}={host}" for field, host in references.items() if host not in self.hosts]
        if missing:
            raise ValueError("引用了未定义主机：" + ", ".join(missing))
        for name, host in self.hosts.items():
            if name != model_host or name == self.robot.host:
                host.require_systemd()
        model_target = self.hosts[model_host]
        model_target.validate_model_manager(self.model, self.tunnel.remote_bind)
        if model_target.tunnel_via == "workbench":
            robot_target = self.hosts[self.robot.host]
            robot_target.require_relay_access()
            if robot_target.ssh_endpoint() == model_target.ssh_endpoint():
                raise ValueError("tunnel_via=workbench 要求本体与模型使用不同的 SSH 地址或端口")
            if self.tunnel.local_bind != "127.0.0.1":
                raise ValueError("tunnel_via=workbench 的本体端点 local_bind 必须为 127.0.0.1")
        if self.tunnel.source_host != self.robot.host:
            raise ValueError("tunnel.source_host 必须与 robot.host 相同")
        if self.tunnel.destination_host != model_host:
            raise ValueError("tunnel.destination_host 必须与 model.host 相同")
        if self.robot.client.host not in {None, self.robot.host}:
            raise ValueError("robot.client.host 必须为空或与 robot.host 相同")
        if self.robot.client.builtin == "ros2_standard" and self.robot.ros.version != 2:
            raise ValueError("内置 ros2_standard Client 只能用于 ROS2")
        return self


def parse_robot_config(raw: dict[str, Any]) -> RobotConfig:
    return RobotConfig.model_validate(raw)


def parse_model_config(raw: dict[str, Any]) -> ModelConfig:
    return ModelConfig.model_validate(raw)


def parse_deployment_config(raw: dict[str, Any]) -> RobotConfig | ModelConfig:
    kind = raw.get("kind") if isinstance(raw, dict) else None
    if kind == "robot":
        return parse_robot_config(raw)
    if kind == "model":
        return parse_model_config(raw)
    raise ValueError("部署组件配置 kind 必须是 robot 或 model")


def compose_recipe(
    robot_config: RobotConfig | dict[str, Any],
    model_config: ModelConfig | dict[str, Any],
    *,
    deployment_id: str | None = None,
    name: str | None = None,
    runtime: RuntimePolicy | dict[str, Any] | None = None,
) -> DeploymentRecipe:
    """Compose independently managed robot/model configs into a Recipe."""

    robot = robot_config if isinstance(robot_config, RobotConfig) else parse_robot_config(robot_config)
    model = model_config if isinstance(model_config, ModelConfig) else parse_model_config(model_config)
    resolved_id = deployment_id or _bounded_config_id(f"{robot.config_id}--{model.config_id}")
    resolved_runtime = robot.runtime if runtime is None else RuntimePolicy.model_validate(runtime)

    model_service = model.model.model_copy(update={"host": "model"})
    robot_client_config = robot.robot.client.config
    if model.model.action_horizon is not None and robot_client_config is not None:
        robot_client_config = dict(robot_client_config)
        action = dict(robot_client_config.get("action") or {})
        previous_horizon = action.get("horizon")
        action["horizon"] = model.model.action_horizon
        robot_client_config["action"] = action
        control = dict(robot_client_config.get("control") or {})
        # An action_steps value equal to the previous horizon means "use the
        # complete chunk". Keep that intent when a different model is paired.
        inferred_horizon = robot_client_config.pop("horizon_from_model", False)
        if control.get("action_steps") == previous_horizon and not inferred_horizon:
            control["action_steps"] = model.model.action_horizon
        if isinstance(control.get("action_steps"), int):
            control["action_steps"] = min(control["action_steps"], model.model.action_horizon)
        robot_client_config["control"] = control
    if robot_client_config is not None:
        model_prompt = (model.model.load_kwargs or {}).get("default_prompt")
        if isinstance(model_prompt, str) and model_prompt.strip():
            robot_client_config = dict(robot_client_config)
            robot_client_config["default_prompt"] = model_prompt.strip()
    robot_client = robot.robot.client.model_copy(
        update={"host": "robot", "config": robot_client_config}
    )
    robot_deployment = RobotDeployment(
        host="robot",
        **robot.robot.model_dump(mode="python", exclude={"client"}),
        client=robot_client,
    )
    tunnel = TunnelSpec(
        source_host="robot",
        destination_host="model",
        remote_bind=model.endpoint.bind,
        remote_port=model.endpoint.port,
        **robot.tunnel.model_dump(mode="python"),
    )
    return DeploymentRecipe(
        version=2,
        deployment_id=resolved_id,
        name=name or f"{robot.name} + {model.name}",
        hosts={"robot": robot.host, "model": model.host},
        model=model_service,
        tunnel=tunnel,
        robot=robot_deployment,
        runtime=resolved_runtime,
    )


def split_recipe(
    recipe: DeploymentRecipe | dict[str, Any],
    *,
    robot_config_id: str | None = None,
    model_config_id: str | None = None,
) -> tuple[RobotConfig, ModelConfig]:
    """Convert a full Recipe into reusable component configs."""

    value = recipe if isinstance(recipe, DeploymentRecipe) else parse_recipe(recipe)
    robot_body = RobotBody.model_validate(value.robot.model_dump(mode="python", exclude={"host"}))
    robot = RobotConfig(
        config_id=robot_config_id or _bounded_config_id(f"{value.deployment_id}-robot"),
        name=f"{value.name} · Robot",
        host=value.hosts[value.robot.host],
        robot=robot_body,
        tunnel=RobotTunnelConfig.model_validate(
            value.tunnel.model_dump(
                mode="python",
                exclude={"source_host", "destination_host", "remote_bind", "remote_port"},
            )
        ),
        runtime=value.runtime,
    )
    model = ModelConfig(
        config_id=model_config_id or _bounded_config_id(f"{value.deployment_id}-model"),
        name=f"{value.name} · Model",
        host=value.hosts[value.model.host or ""],
        model=value.model.model_copy(update={"host": None}),
        endpoint=ModelEndpoint(bind=value.tunnel.remote_bind, port=value.tunnel.remote_port),
    )
    return robot, model


def _bounded_config_id(value: str) -> str:
    if len(value) <= 64:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:10]
    return f"{value[:53]}-{digest}"


def parse_recipe(raw: dict[str, Any]) -> DeploymentRecipe:
    return DeploymentRecipe.model_validate(raw)


def load_recipe(path: str | Path) -> DeploymentRecipe:
    import json

    recipe_path = Path(path).expanduser().resolve()
    if recipe_path.suffix.lower() != ".json":
        raise ValueError("当前版本的部署 Recipe 仅支持 .json")
    raw = json.loads(recipe_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("部署 Recipe 根节点必须是对象")
    return parse_recipe(raw)


def load_deployment_config(path: str | Path) -> RobotConfig | ModelConfig:
    import json

    config_path = Path(path).expanduser().resolve()
    if config_path.suffix.lower() != ".json":
        raise ValueError("当前版本的部署组件配置仅支持 .json")
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("部署组件配置根节点必须是对象")
    return parse_deployment_config(raw)


def redact_recipe(raw: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe copy suitable for logs and session records."""
    import copy

    value = copy.deepcopy(raw)
    for host in (value.get("hosts") or {}).values():
        auth = host.get("auth") if isinstance(host, dict) else None
        if isinstance(auth, dict) and auth.get("password"):
            auth["password"] = "********"
    standalone_auth = value.get("host", {}).get("auth") if isinstance(value.get("host"), dict) else None
    if isinstance(standalone_auth, dict) and standalone_auth.get("password"):
        standalone_auth["password"] = "********"
    _redact_environment_values(value)
    return value


def re_fullmatch_environment_name(value: str) -> bool:
    import re

    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is not None


def _redact_environment_values(value: Any) -> None:
    if isinstance(value, dict):
        for container_name in ("environment", "load_kwargs", "predict_kwargs"):
            container = value.get(container_name)
            if not isinstance(container, dict):
                continue
            for key in list(container):
                upper = key.upper()
                if any(marker in upper for marker in ("PASSWORD", "TOKEN", "SECRET", "API_KEY", "PRIVATE_KEY")):
                    container[key] = "********"
        for item in value.values():
            _redact_environment_values(item)
    elif isinstance(value, list):
        for item in value:
            _redact_environment_values(item)
