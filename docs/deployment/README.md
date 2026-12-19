# 部署配置参考


## 1. 运行环境

Linux 服务器管理本地模型和会话，Windows 通过同一条 OpenSSH 连接转发 Web 与本体 SSH。本体运行 ROS、SDK 和控制客户端。首次使用先按[快速指南](quickstart.md)运行合成测试。配置文件统一放在 Linux 的 `config/local/`。

> 配置和模型代码可以执行命令。上电或回初始位可能先于 Dry Run。核对现场条件并准备硬件急停。

## 2. 账号与端口

| 本体 `host` 字段 | 含义 |
|---|---|
| `connection` / `address` | 固定 `ssh` 和 `127.0.0.1`，可省略 |
| `port` | Linux 上的反向转发端口，默认 `2222`，与 `--bridge-port` 一致 |
| `user` / `auth` | 本体登录名和服务器端凭据。推荐 `key` 的 `identity_file` 或 `password_env` 的 `environment_variable` |
| `host_key_policy` | 默认 `accept-new` 记录首次密钥，`strict` 要求已有记录，`openssh` 严格使用 Linux 用户的 `~/.ssh/known_hosts` |
| `connect_timeout_s` | SSH 连接超时，默认 8 秒 |
| `service_manager` | 本体 systemd 的 `user` 或 `system` |

模型省略顶层 `host`，自动使用 Linux 当前账号的本地进程。模型进程、推理通道随工作台或前台 CLI 的部署会话关闭。

```bash
bash embodit.sh recipe-compose config/local/robot.minimal.json config/local/model.minimal.json \
  --output config/local/session.recipe.json
bash embodit.sh recipe-validate config/local/session.recipe.json
```

## 3. 本体 Config 字段

顶层：

| 字段 | 写法 |
|---|---|
| `version` | 固定 `1` |
| `kind` | 固定 `robot` |
| `config_id` | 唯一 ID，`A-Z/a-z/0-9/_.-`，最长 64 |
| `name` | 页面显示名 |
| `host` | Windows 转发的 SSH 目标，见第 2 节 |
| `robot` | ROS、生命周期和 Client |
| `tunnel` | 本体上的推理入口 |
| `runtime` | 停止、回滚和监控策略 |

### 3.1 `robot.ros`

| 字段 | 必填 | 写法 |
|---|---:|---|
| `version` | 是 | `1` 或 `2` |
| `distro` | 是 | 如 `noetic`、`humble`；用于记录和诊断 |
| `setup` | 是 | 本体绝对路径数组，按顺序 `source` |
| `domain_id` | ROS2 可选 | `0..232`；ROS1 禁止 |
| `master_uri` | ROS1 可选 | 如 `http://127.0.0.1:11311`；ROS2 禁止 |
| `rmw_implementation` | ROS2 可选 | 如 `rmw_cyclonedds_cpp` |

### 3.2 `robot.bringup`

Bringup 是 systemd 托管命令：

| 字段 | 写法 |
|---|---|
| `command` | argv 数组，不经过 shell，如 `["ros2","launch","pkg","robot.launch.py"]` |
| `workdir` | 本体绝对工作目录，可选 |
| `setup` | 在 `robot.ros.setup` 后额外 source 的绝对路径 |
| `environment` | 环境变量对象 |
| `startup_timeout_s` | 进入 readiness 前允许的启动时间 |
| `restart` | `no`、`on-failure` 或 `always` |

需要管道、重定向或复合 shell 时，显式使用 `["bash","-lc","..."]`。

### 3.3 `robot.readiness`

| 字段 | 写法 |
|---|---|
| `timeout_s` | 整体 readiness 超时，默认 `60` |
| `interval_s` | 重试间隔，默认 `1` |
| `nodes` | 必须存在的完整节点名 |
| `topics` | topic 名、精确类型、最低频率和新鲜度 |
| `services` | `{name,type}` 数组 |
| `actions` | `{name,type}` 数组；ROS1 不接受，应检查 actionlib topics |

Topic 字段：

| 字段 | 写法 |
|---|---|
| `name` | 以 `/` 开头 |
| `type` | ROS2 如 `sensor_msgs/msg/JointState`；ROS1 如 `sensor_msgs/JointState` |
| `minimum_rate_hz` | `0` 表示不检查频率 |
| `sample_seconds` | 采样窗口，`>0` 且 `<=15` |
| `maximum_age_ms` | ROS2 header 最大年龄；无 header 的类型不要配置 |

启动阶段会检查 node、topic/service/action 类型、topic 频率和新鲜度。ROS1 新鲜度只确认收到消息，不计算 header age。

### 3.4 生命周期操作

`power_on`、`power_off`、`hold`、`stop` 使用同一结构：

| 字段 | 写法 |
|---|---|
| `type` | `none`、`command`、`ros2_service`、`ros1_service` |
| `command` | `type=command` 时的 argv |
| `name` | ROS service 名 |
| `service_type` | 精确 service 类型 |
| `request` | 请求 JSON；空请求用 `{}` |
| `timeout_s` | 调用超时 |

`hold` 应停止新动作并保持安全状态；`stop` 应执行设备定义的最快软件停止。两者不能替代硬件急停。

### 3.5 `robot.initial_pose`

| 字段 | 写法 |
|---|---|
| `type` | `none`、`command`、`follow_joint_trajectory` |
| `action` | FollowJointTrajectory action 名 |
| `command` | `type=command` 时 argv |
| `joint_state_topic` | 实测位置 topic，默认 `/joint_states` |
| `joint_names` | 控制顺序 |
| `positions` | 与 `joint_names` 等长，使用控制器原生单位 |
| `duration_s` | 轨迹时长 |
| `tolerance` | 实测最大绝对误差 |
| `timeout_s` | 动作和实测确认超时 |

`follow_joint_trajectory` 当前只支持 ROS2。示例位置不是通用安全位姿。

### 3.6 `robot.client`

通用字段：

| 字段 | 写法 |
|---|---|
| `builtin` | `ros2_standard`、`python_adapter`，或不填并提供 `command` |
| `config` | 内置 Client 配置 |
| `command/workdir/setup/environment` | 自定义 Client 使用 |
| `startup_timeout_s` | Client readiness 超时 |
| `restart` | Live 推荐 `no`；编排器会避免故障后自动恢复真实动作 |
| `health` | `http/tcp/command/ros_node`；内置 Client 通常用状态节点/topic |

自定义 Client 的 `command/workdir/setup/environment/startup_timeout_s/restart` 与 Bringup 写法相同。组件 Config 中的 `client.host` 建议省略，组合时固定为 `robot`。

`health` 字段：

| 字段 | 写法 |
|---|---|
| `type` | `http`、`tcp`、`command` 或 `ros_node` |
| `url` | `type=http` 时必填 |
| `host` / `port` | TCP 目标；`host` 默认 `127.0.0.1`，`port` 在 `type=tcp` 时必填 |
| `command` | `type=command` 时的 argv |
| `name` | `type=ros_node` 时的完整节点名 |
| `startup_timeout_s` | 等待健康的总时长，默认 `60` |
| `interval_s` | 检查间隔，默认 `1` |

## 4. 标准 ROS2 Client

适用：观测来自 `JointState/Image/CompressedImage`，动作发往 `FollowJointTrajectory`。

最小结构见 [`../../examples/deployment/ros2_robot_client.example.json`](../../examples/deployment/ros2_robot_client.example.json)。主要字段：

| 字段 | 写法 |
|---|---|
| `node_name` | Client 节点名 |
| `status_topic` | Embodit 读取的状态 topic |
| `loop_rate_hz` | 推理循环频率 |
| `watchdog_timeout_s` | 完整观测→推理→校验→发送的超时 |
| `observation_timeout_s` | 等待全部观测的超时 |
| `maximum_observation_age_ms` | 本地接收观测最大年龄 |
| `observations` | 模型输入 key 到 ROS topic/type 的映射 |
| `controller.action` | FollowJointTrajectory action |
| `controller.server_timeout_s` | action server 超时 |
| `action.joints` | 模型动作维度对应的关节顺序 |
| `action.horizon` | 模型每次必须返回的行数 |
| `action.rate_hz` | 轨迹点频率 |
| `action.baseline_observation` | 首步 `max_step` 的基准观测 key |
| `action.limits.minimum/maximum` | 逐维绝对限位 |
| `action.limits.max_step` | 第一帧相对实测、后续帧相邻之间的最大变化 |

模型输出必须严格是 `[horizon][joint_count]` 的有限数值，维度、顺序和单位与控制器一致。

## 5. 通用 Python Robot Adapter

适用：厂商 SDK 不适合封装为标准 ROS topic/action。复制 [`../../examples/deployment/python_robot_adapter.py`](../../examples/deployment/python_robot_adapter.py)，实现：

```python
class RobotAdapter:
    def __init__(self, config): ...
    def start(self): ...            # Live 前调用，可选
    def observe(self) -> dict: ...  # 返回模型观测和动作基准
    def apply_action(self, row): ...
    def stop(self): ...             # 暂停/退出/故障调用，可选
```

配置模板：[`../../examples/deployment/python_robot_client.example.json`](../../examples/deployment/python_robot_client.example.json)。

### 5.1 `config.adapter`

| 字段 | 写法 |
|---|---|
| `entrypoint` | `module:ClassName` |
| `source_file` | Embodit 主机上的单个 `.py` 绝对路径；会上传到本体 |
| `source_path` | Adapter 已安装在本体时的本体绝对目录 |
| `module_search_paths` | 本体上的额外 Python import 目录 |
| `python_executable` | 本体 Python/虚拟环境 |
| `config` | 原样传给 Adapter 构造函数 |

`source_file` 文件名必须等于 `entrypoint` 的模块名。`source_file` 和 `source_path` 按实际安装方式选用。

### 5.2 观测与 Dry Run

| 字段 | 写法 |
|---|---|
| `default_prompt` | 默认任务 Prompt |
| `task_prompts` | 页面可选 Prompt，最多 1000 项 |
| `observation_map` | 将 Adapter 返回 key 改成模型输入 key |
| `dry_run_observation_source` | `synthetic` 或 `adapter` |
| `dry_run_observations` | 合成 Dry Run 输入 |

合成向量：

```json
{"$synthetic":"vector","length":6,"value":0}
```

合成图像：

```json
{"$synthetic":"image","width":224,"height":224,"channels":3,"value":0}
```

`synthetic` 不导入厂商 Adapter，不碰本体；`adapter` 使用真实只读 `observe()`，仍不调用 `apply_action()`。

### 5.3 动作安全 `config.action`

| 字段 | 写法 |
|---|---|
| `width` | 每行动作维度 |
| `horizon` | 模型返回行数 |
| `baseline_observation` | Adapter 观测中作为首步基准的 key |
| `minimum` / `maximum` | 与 `width` 等长的逐维绝对限位 |
| `max_step` | 与 `width` 等长的逐步变化限位 |
| `initial_max_step` | 可选的逐维首步限位，各项必须为正，默认使用 `max_step`。异步模式逐维取两者中的较小值。 |
| `max_step_policy` | 默认 `enforce` 拒绝跳变。`warn` 记录跳变告警，其他检查通过后允许执行对应的模型动作窗口。 |
| `numerical_tolerance` | 边界浮点容差，标量或逐维数组；不是放宽限位 |

`minimum < maximum`，`max_step > 0`，所有数值必须有限。限位必须来自设备资料和受控实测。

### 5.4 调度 `config.control`

| 字段 | 写法 |
|---|---|
| `rate_hz` | Live 下发频率 |
| `dry_run_rate_hz` | Dry Run 推理频率 |
| `watchdog_timeout_s` | 单次循环超时 |
| `max_episode_steps` | 可选最大动作步数 |
| `inference_mode` | `synchronous` 或 `asynchronous` |
| `action_steps` | 每个 horizon 实际采用步数，`1..horizon` |
| `asynchronous.request_after_steps` | `1..action_steps-1` 或 `auto` |
| `asynchronous.latency_margin_ms` | 自动预取延迟余量，默认 `30` |

Dry Run 和 Live 都对完整预测检查形状和有限值，再对执行窗口检查绝对限位和跳变。首个窗口以观测状态为基准。异步 Live 丢弃过期帧后，以下发的最后一帧为基准检查下一窗口。出现跳变告警时，界面显示首条告警。

回位和回放始终执行跳变检查。下发前，客户端会预检到目标位姿或回放起点的整段插值轨迹，优先采用适配器报告的限位。位姿文件变化时列表自动刷新。导入期间若文件暂时无法解析，界面会保留上次有效列表，待文件可读后再开放位姿操作。

[Astribot S1 示例](../../config/deployment/assets/astribot-s1/README.md)中的 SDK 以 250 Hz 重复提交最新目标，模型动作按 30 Hz 执行。启用 OpenPI 夹爪归零时，`astribot_gripper_zero_tolerance` 可设为 (0, 2] 个百分点，默认 1。进入 Live 前，先用模拟适配器验证首步拒绝和回位插值，再在 Dry Run 核对实测状态、限位与选中的执行窗口。

### 5.5 页面观测 `config.telemetry`

| 字段 | 写法 |
|---|---|
| `cameras` | 最多 8 项 `{key,label}` |
| `state` | `{key,label,names,units}` |
| `action` | `{label,names,units}`；`names` 长度应等于 `width` |
| `max_image_bytes` | 单图上限，默认 750 KB，最大 5 MB |
| `history_seconds` | 无图像历史窗口 |
| `history_max_points` | 历史点数上限 |

支持 JPEG/PNG/WebP 和 `mono8/rgb8/bgr8/rgba8/bgra8` 原始图像。

## 6. 模型 Config 字段

顶层：

| 字段 | 写法 |
|---|---|
| `version` | 固定 `1` |
| `kind` | 固定 `model` |
| `config_id` | 唯一 ID，最长 64 |
| `name` | 页面显示名 |
| `host` | 省略，使用 Linux 本机 |
| `model` | Provider、Checkpoint 和进程配置 |
| `endpoint` | 模型监听对象，由以下 `bind/port` 组成 |
| `endpoint.bind` | 模型监听地址，默认 `127.0.0.1` |
| `endpoint.port` | 模型端口；组合时自动写入 tunnel 远端目标 |

### 6.1 `model` 通用字段

| 字段 | 写法 |
|---|---|
| `provider` | `python/openpi/lerobot/starvla/external` |
| `host` | 组件 Config 中省略或写 `model`；组合时固定为 `model` |
| `command` | 仅 `external` 使用的 argv；其他 Provider 禁止 |
| `workdir` | 模型端绝对工作目录 |
| `setup` | 启动前 source 的绝对路径数组 |
| `environment` | 如 `CUDA_VISIBLE_DEVICES` |
| `health` | 仅 `external` 使用，字段与 5.6 节相同 |
| `entrypoint` | `python` 必填，写 `module:ClassName` 或工厂函数 |
| `checkpoint` | 模型端路径或 Provider 支持的标识 |
| `python_executable` | 模型环境 Python |
| `load_method` / `predict_method` | Python 方法名，默认 `load` / `predict` |
| `load_kwargs` | 传给加载器 |
| `predict_kwargs` | 每次推理附加参数 |
| `action_horizon` | 可选；组合时覆盖本体 Client horizon |
| `maximum_request_bytes` | 请求体上限，默认 50 MB |
| `source_path` | 固定 Provider 源码的自定义绝对路径 |
| `startup_timeout_s` | 包含权重加载时间 |
| `restart` | 固定 `no`，模型进程由工作台管理 |

`python/openpi/lerobot/starvla` 的 command、health 由 Embodit 生成，不要手填。

### 6.2 自定义 Python 模型

可从最小示例 [`my_vla.py`](../../examples/deployment/my_vla.py) 开始，或直接实现相同接口：

```python
class MyVLA:
    def load(self, checkpoint, **kwargs):
        self.model = YourModel.from_pretrained(checkpoint, **kwargs)

    def predict(self, observations, **kwargs):
        return self.model.predict(observations, **kwargs)
```

`entrypoint` 写成 `module:ClassName`。也可以指向工厂函数 `create_model(checkpoint, **load_kwargs)`。默认方法名是 `load` 和 `predict`，可用 `load_method/predict_method` 修改。

输入是 Robot Client 生成的字典，二进制图像会被恢复为 bytes。输出必须为有限数值二维数组 `[horizon][width]`。Embodit 提供 `/health`、`/infer`、序列化和大小限制，并按所选方式托管模型。

### 6.3 OpenPI / LeRobot / StarVLA

| Provider | Checkpoint 要求 | 常用 `load_kwargs` |
|---|---|---|
| `openpi` | 官方目录通常可推断训练 config | 自训练或改名目录设置 `config_name` |
| `lerobot` | 完整 `save_pretrained` 目录和 processor metadata | 特殊 feature 使用 `observation_map` |
| `starvla` | 模型配置和归一化统计与权重同目录 | 多归一化域设置 `unnorm_key` |

对于内置 OpenPI、LeRobot、StarVLA Provider，`workdir` 必须指向包含 `third_party/models/<provider>` 的 Embodit checkout。Provider 环境必须按固定上游提交安装。

### 6.4 `external`

仅用于已有兼容推理服务。配置 `command`、`health` 和服务环境，且服务必须实现内部 `/health`、`/infer` 契约。普通接入优先使用其他 Provider。

## 7. Tunnel 与 Runtime

本体 Config 的 `tunnel`：

| 字段 | 写法 |
|---|---|
| `local_bind` | 本体监听地址，默认 `127.0.0.1` |
| `local_port` | Robot Client 访问端口 |
| `server_alive_interval_s` | SSH keepalive 间隔 |
| `server_alive_count_max` | 最大连续失败数 |
| `health_path` | 模型健康路径，默认 `/health` |
| `startup_timeout_s` | 隧道健康超时 |

组合时固定 `source_host=robot`、`destination_host=model`，从模型 `endpoint` 读取目标端口。工作台通过本体 SSH 建立 `-R` 转发。两端均只监听回环地址。

`runtime`：

| 字段 | 写法 |
|---|---|
| `default_mode` | 启动后请求的模式，可为 `dry_run` 或 `live`；`live` 不能绕过 Dry Run 解锁门控 |
| `auto_rollback` | 启动失败是否逆序回滚 |
| `stop_model_on_exit` | 固定 `true`，仅断开本体时保留模型 |
| `power_off_on_exit` | 退出时是否调用 `power_off` |
| `monitor_interval_s` | 组件状态轮询，默认 `2` |
| `component_failure_threshold` | 连续失败多少次确认故障，默认 `3` |

运行时安全策略已经固定为分层处理。普通“停止”是否下电由
`power_off_on_exit` 决定。启动失败、急停和组件持续故障都会优先执行
`hold`，随后强制尝试 `power_off`，即使普通停止策略关闭也不会跳过故障回滚。
推理隧道的状态来自 SSH 进程本身，进程退出会被标记为不健康并进入回滚链路。

## 8. 只读预检与启动顺序

网页“预检”会实际执行只读检查：

- Recipe schema；
- Linux 本机和本体 SSH 连通性、用户和基础命令；
- 仅对使用 systemd 的主机检查相应服务管理权限；
- 模型 workdir、Checkpoint/source、Python 可用；
- ROS setup 和 CLI 可用；
- ROS 已运行时，检查 graph、类型、频率和新鲜度；未运行时给 warning。

**预检不验证转发权限**。请用 `probe.model.json` 做端到端验证。预检不会上电、创建隧道、启动服务或发送动作。

```text
主机与服务管理方式预检
→ Model Runner + checkpoint
→ 模型直连 health
→ 推理路径及健康检查
→ ROS Bringup
→ graph/type/rate/freshness
→ power_on
→ initial_pose + 实测容差
→ Robot Client
→ 首次完整推理
→ dry_run
```

任何一步失败都会记录原因，并在 `auto_rollback=true` 时逆序清理。

## 9. 离线评测、Dry Run、Live 与停止

### 9.1 离线单帧评测

离线单帧评测是面向已录制数据集的纯模型检查。先单独准备模型，并等待 Orchestration 进入 `MODEL_READY`；此时本体观测/控制链路、ROS Bringup、Tunnel 和 Robot Client 都不应连接。选择数据集的 Episode 和帧后，Embodit 读取该帧已记录的 state、相机图像和任务 Prompt，直接请求已驻留模型，再将预测动作块与时间对齐后的记录 action 对比，返回逐维和整体误差指标。

该路径不会给本体上电，不会读取真实本体观测，不会启动控制 Client，也绝不会发送动作。单次模型推理超时为 30 秒。每个 Orchestration 一次只允许一个离线请求（single-flight）；并发请求或在请求未结束时切换其他运行模式会被拒绝。

离线评测不等于 Dry Run 或 Live：

- 离线单帧评测只读取一帧记录数据，且只与 `MODEL_READY` 模型服务交互；
- Dry Run 运行已配置的观测/Tunnel/模型/动作校验链路，可能持续使用合成观测或只读 Adapter 观测，但不发送控制器/Adapter 动作；
- Live 连接本体控制链路，并且只在全部 readiness 和解锁要求通过后执行真实动作。

### 9.2 Dry Run 到 Live 的解锁门控

所有 Orchestration 都从 Dry Run 启动，包括 `runtime.default_mode=live` 的 Recipe。Web 与 CLI 都只能在 Dry Run 就绪且最近动作安全检查通过后提升到 Live。网页将点击“进入 Live”作为明确的切换请求，不再要求额外手工输入短语；CLI 仍要求操作者在 60 秒有效期内原样输入服务端生成的一次性短语：

```text
LIVE <deployment_id> <6 位大写十六进制 token>
```

Web 只会从已就绪且安全检查通过的 Dry Run 发起 Live 切换。CLI 的 `recipe-run --mode live`（以及默认模式为 `live` 的 Recipe）会在启动任何服务前检查交互式 TTY，随后先等待 Dry Run，再打印 Challenge 并读取一整行精确输入。短语过期或不匹配时，Orchestration 保持 Dry Run。系统不存在绕过 Dry Run 直达 Live 的路径。

### 9.3 运行与停止行为

- `dry_run`：执行观测、隧道、模型和动作校验，不向控制器/Adapter 发送动作；
- `live`：通过全部 readiness 和 Dry Run 解锁门控后才执行真实动作；
- 暂停：调用 hold，停止真实动作并保持模型/观测；
- 断开：停止 Client、ROS 和 tunnel，保留模型；
- 关闭：同时停止模型；
- 急停：优先调用 `robot.stop`，不等待模型或监控防抖。

软件停止不能替代硬件急停。正式实验前应在低速、可触达急停的环境测试：正常停止、hold、急停、Client 崩溃、模型超时、网络断开、ROS 故障和下电。

## 10. 日志与排查

- Web 无法访问时在 Linux 查看 `bash embodit.sh status`、`bash embodit.sh logs 100`，核对 Windows 转发进程和端口。
- 本体离线时检查 Windows 到本体的 SSH 连通性、Linux 的 `host.port`、密钥和本体 systemd 权限。模型和隧道日志在工作台查看，本体 ROS 与 Client 单元可在本体查看 journal。
- 转发中断时先确认本体安全，再恢复转发，检查残留服务并重做预检和 Dry Run。前台 CLI 用 Ctrl+C 正常停止。`recipe-stop FILE` 用于清理残留本体服务，可触发配置的停止、断电操作。
- 模型请求使用长连接复用，机器人客户端启动文件会批量上传。若仍出现启动缓慢，优先检查 SSH 往返耗时和本体端 ROS readiness 采样窗口。

## 内部 HTTP 路由

Web UI 与 `embodit.sh` 是受支持的操作入口。`/api/...` 路由属于 pre-1.0
内部实现，可能不提供兼容保证；请勿基于这些路由构建外部控制客户端。
