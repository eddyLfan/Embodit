# Linux 服务器、Windows 转发与本体


| 位置 | 职责 | 默认回环端口 |
|---|---|---|
| Linux 服务器 | Embodit、数据、模型环境和权重 | Web `8765`，模型 `8000`，接收本体 SSH 转发 `2222` |
| Windows | 浏览器和 OpenSSH 客户端，能登录 Linux 并访问本体 SSH | 浏览器 `8765` |
| 本体 Linux | SSH 服务、Python 3、systemd、ROS 和 SDK | 推理入口 `8001` |

## 1. 在服务器准备配置

Windows 通过 `ssh workspace` 登录服务器。服务器使用自己的凭据，通过 Windows 提供的 TCP 通道登录本体。Windows 的私钥留在 Windows。为服务器准备单独的本体密钥，授权其公钥到本体账号，或使用下方的密码环境变量。服务器无需 systemd，本体无需登录服务器。

```bash
mkdir -p -m 700 config/local
cp -n config/deployment/{robot.minimal,model.minimal,probe.model}.json config/local/
```

- 本体配置填写 `host.user`，默认密钥路径为 Linux 上的 `~/.ssh/embodit_robot`，私钥权限设为 `600`。密码认证可将 `host.auth` 改为 `{"type":"password_env","environment_variable":"ROBOT_PASSWORD"}`，在启动前给服务器进程设置变量。
- `host.address` 固定为 `127.0.0.1`，`host.port` 默认为 `2222`。本体真实 IP 仅用于下一步生成转发命令。选择匹配本体权限的 `host.service_manager`，默认 `user`，也支持 `system`。
- 模型配置省略 `host`。解释器、模型源码和权重均填写服务器路径。适配器的 `source_path` 指向本体目录，`source_file` 是由服务器上传的单个文件。使用 S1 时见 [Astribot 模板](../../config/deployment/assets/astribot-s1/README.md)。
- 从旧版迁移时删除模型 SSH 配置、`tunnel_via` 和模型、隧道的 `restart`。保留各自的动作、观测及训练参数。为每份配置设置唯一的 `config_id`，重新组合旧 Recipe。

## 2. 在 Linux 启动并生成命令

```bash
bash embodit.sh start /path/to/datasets
bash embodit.sh forward-command workspace --robot 192.0.2.20
```

请替换数据目录、Windows 的 SSH 别名和本体 IP。复制输出的整行 `ssh` 到 Windows PowerShell 并保持窗口开启。出现 `EMBODIT_RELAY_READY` 后，打开命令下方的私密链接。SSH 命令不含访问令牌，链接可操作部署，请勿分享。

- `-L` 将 Windows 浏览器端口转发到 Linux Web 服务。只看数据时可省略 `--robot IP`。
- `-R` 将 Linux 的 `127.0.0.1:2222` 经 Windows 转到本体 SSH。启动推理时，Embodit 通过该连接建立本体 `127.0.0.1:8001` 到服务器 `127.0.0.1:8000` 的反向转发。
- Windows 端口冲突时用 `forward-command workspace 9876 --robot 192.0.2.20`。本体 SSH 非标准端口用 `--robot-port`。Linux 转发端口用 `--bridge-port`，须同步修改本体配置 `host.port`。Web 服务端口用 `EMBODY_PORT` 在启动前设置。
- 两端 sshd 需允许对应的 TCP 转发并保持 `GatewayPorts no`。如出现主机密钥变更，先核实本体身份。多台本体请分配不同的 `host.port`。

转发窗口关闭后，Embodit 会把隧道标记为失败并停止继续执行部署。现场先确认本体处于安全状态，再重新运行生成的 PowerShell 命令。恢复窗口后需要重新执行预检和 Dry Run，不要直接沿用旧的 Live 会话。

## 3. 先测链路，再接真机

1. 在部署配置页选择本体和 `workspace-probe`，运行连接预检，然后点击“测试推理链路”。预检只检查环境。链路测试临时启动 CPU 服务，让本体发送 10 组合成请求，验证响应和往返耗时。它不会启动 ROS 或控制客户端，输出动作为空。
2. 切换到真实模型，填写并核实 SDK 路径、观测映射、动作顺序、单位、频率和限位。可单独启动模型，用录制帧做离线评测。
3. **启动本体前确保现场人员就位并备好硬件急停。** 配置的上电、回初始位可能在 Dry Run 前执行。确认 Dry Run 通过后再决定是否进入 Live。
4. 先在页面停止部署并确认本体状态，再在 PowerShell 按 Ctrl+C。关闭浏览器不会停止服务。断网可能导致远端清理失败，需在本体侧核实控制进程。最后在 Linux 运行 `bash embodit.sh stop`。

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
