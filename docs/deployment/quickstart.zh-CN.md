# 真机部署工作台

Embodit 管理模型、本体和测试会话。模型与本体只实现 Python 接口；部署逻辑不依赖模型家族、关节数或厂商 SDK。数据工作台不受影响。

## Windows 管理两台 Linux 主机

1. 将 [robot.json](../../config/deployment/ssh/robot.json) 和 [model.json](../../config/deployment/ssh/model.json) 复制到 `config/local/`。已有同名文件时另取文件名，保持 `config_id` 唯一。
2. 两端使用 `connection=ssh` 和 `auth.type=key`。填写 Windows 可直达的 `host.address`、`port` 和 `user`。地址用可解析的主机名或 IP，不能用 SSH 别名。`auth.identity_file` 和可选的 `adapter.source_file` 用 Windows 绝对路径。远端 SDK、模型源码、解释器和权重使用 Linux 路径。
3. 本体需要 systemd。填写适配器、观测映射和真实的动作维数、顺序、限位与步长。**切勿直接使用示例限位**。
4. 模型模板采用 `host.service_manager=ssh`。模型机需要 Linux、Bash、`python3` 和模型运行环境，无需 systemd。退出工作台服务会关闭前台 SSH 会话并停止模型，断网时回收可能延迟。

### 在模型配置中选择推理路径

| 模型 `host.tunnel_via` | 适用情况 | 启动行为 |
|---|---|---|
| `robot`（默认） | 本体能通过 SSH 访问模型机。若本体访问同一模型机时使用不同的地址或端口，可另填 `host.tunnel_address` 或 `host.tunnel_port`。 | 本体生成隧道密钥，工作台将受限公钥写入模型账户的 `authorized_keys`。 |
| `workbench` | 只有 Windows 能访问两端。两端使用不同的 SSH 地址或端口并以密钥认证，省略 `tunnel_address` 和 `tunnel_port`。 | 推理流量经过 Windows，工作台须保持在线。模型机上不会安装本体隧道公钥。 |

选择工作台转发时，在 **model.json** 的 `host` 内增加 `"tunnel_via": "workbench"`。本体的 `tunnel.local_bind` 和模型的 `endpoint.bind` 均保持默认值 `127.0.0.1`。

打开「真机部署 → 连接与任务」，选择两份配置并点「连接预检」。预检检查 SSH 登录、所选服务管理方式和模型路径。默认路径还会检查本体到模型 SSH 端口的 TCP 连通性。预检不启动服务、不安装隧道密钥，也不验证 SSH 转发权限。连接本体时可能上电或移动至初始位姿，请先确认现场条件。

## Linux 本机最小配置

复制 `config/deployment/model.minimal.json` 和 `robot.minimal.json` 到 `config/local/`，填写实际路径、适配器入口和本体动作约束。文件名可自定，`config_id` 必须唯一。模型配置约 10 行，本体配置只需适配器、动作约束和控制频率。省略版本、空对象、重复启动命令、健康检查和本机 SSH 信息。

模型：`entrypoint`、`checkpoint`、`python_executable`、`source_path`、`action_horizon`；可选 `prompt`、`load_kwargs`、`environment`。本体：`adapter`、`action`，可选 `control`、`telemetry`、`observation_map`。动作单位、顺序、逐维限位和跳变阈值由本体定义，不能根据模型输出自动猜测。示例的数值只演示格式。

未写 `host` 表示 Embodit 本机、当前用户。远程模型或本体添加：

```json
"host": {
  "address": "worker.example",
  "user": "robot",
  "auth": {"type": "key", "identity_file": "/home/user/.ssh/id_ed25519"},
  "service_manager": "user"
}
```

模型与本体客户端同机时，推理使用本地 HTTP。分机时默认由本体通过 SSH 隧道访问模型，无需向公网开放推理端口。SDK 本体的精简配置无需 ROS，已有 ROS 完整配置继续兼容。详见[部署指南](README.zh-CN.md)。

配置校验与组合（不启动服务）：

```bash
PYTHONPATH=backend .venv/bin/python -m deploy.cli compose config/local/robot.json config/local/model.json --output /tmp/embodit-recipe.json
```

## 测试流程

选择本体和模型 → 连接本体、加载模型 → 检查任务指令 → Dry Run → Live。停止执行后模型可继续驻留，避免每轮重新加载权重。模型切换自动更新任务指令和预测长度；旧任务状态不能覆盖新指令。Live 仍需要当前任务的有效 Dry Run 结果。

只读 Dry Run 不下发动作。Live 的非法动作保持处理和关节安全检查仍然有效；成功的新动作会清除当前拒绝状态。夹爪饱和等模型输出处理属于模型适配器，核心不硬编码夹爪索引或范围。

## 调度与延迟

`control.inference_mode` 支持同步或异步。同步执行动作后等待下一次推理；异步在执行中预取。`action_steps` 是每次最多执行的有效动作数，不能超过模型预测长度，配对时自动收敛到该长度。自动预取会参考最近推理耗时。

异步先从完整预测剔除已执行期间过期的前缀，再取本次执行预算；不因先截断而误丢弃后续动作。若推理慢于动作窗口，仍会等待；增加队列不会使模型计算本身变快。界面区分模型计算、网络与协议、观测、动作等待和调度抖动，并直接显示当前拒绝原因。

预览与组件监测独立调度，慢图像传输不阻塞服务健康检查；不承诺在任意网络或模型下达到某个固定频率。

## 有记忆的模型

可实现 `set_inference_context(context)`，读取 `episode_id`、`sequence`、`captured_monotonic_ns`。上下文设置和推理在同一把锁内。每轮客户端重新启动（包括 Dry Run 切 Live）获得独立 episode；独立离线推理也使用独立上下文，避免历史污染。模型自行实现记忆更新和 reset，不要求 Embodit 知道具体架构。

## 回放与回位

回放执行数据中的动作，与模型推理无关。`framesApplied` 表示指令已提交，不表示实测跟踪到位。若配置 `control.pose_return.tolerance`，回放和回位共用实测反馈到位校验；回放起点不满足容差时不继续轨迹。不同关节单位不同，失败提示按误差/容差比例选择实际越界维度。

机器人反馈延迟、控制器滤波和场景初始姿态仍需现场验证。工作台不会擅自切换厂商滤波模式或修改关节阈值。

## 可复用配置资产

[配置资产目录](../../config/deployment/assets/README.md) 提供 Astribot S1 薄适配器、观测与动作映射，以及三套模型推理配置。复制需要的配置到 `config/local/`，按说明替换主机和路径即可复用。
