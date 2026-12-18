# Embodit

[English](README.md) · **中文** · [数据指南](docs/data/README.zh-CN.md) · [部署指南](docs/deployment/README.zh-CN.md) · [安全策略](SECURITY.md)

本地真机工作台，用于检查采集数据、整理训练集，通过已录制的观测或真实机器人评测模型。

## 快速开始

### Windows

安装 64 位 Python 3.10+（推荐 3.12，含 pip），双击 [embodit.cmd](embodit.cmd)。首次启动会准备独立的 `.venv-windows` 环境并打开浏览器。也可在 PowerShell 指定数据目录。

```powershell
.\embodit.cmd "D:\机器人数据"
```

服务仅监听本机，默认自动选端口。可加 `--port 8765`、`--no-browser`，或用 `.\embodit.cmd --check` 自检。保持窗口打开，结束部署后按 Ctrl+C 退出。缓存和任务记录默认在 `%LOCALAPPDATA%\Embodit` 下按项目隔离。

### Linux / WSL

需要 Bash、Git、Python 3.10+（`python3`）、[uv](https://docs.astral.sh/uv/) 和现代浏览器。

```bash
git clone https://github.com/eddyLfan/Embodit.git
cd Embodit
bash embodit.sh start /path/to/datasets
```

把路径替换为你的数据目录。首次启动会按 `uv.lock` 安装核心依赖。
打开终端打印的地址，浏览器首次访问时会把令牌换成有效期 30 天的 HttpOnly Cookie。
请勿分享该地址，令牌可访问数据和部署 API。

## 数据工作台

支持 LeRobot v2.1/v3、可识别的 RoboMimic 或 Astribot 风格 HDF5、MCAP 文件及目录。

1. 在当前目录搜索、按格式过滤，分页浏览 Episode。即使没有视频，也能播放状态和动作时序。
2. 标注整段 Episode，或一次保存多个区间的标签。运行自动质检并复核结果。可撤销上一次人工筛选决定，包括批量操作。
3. 筛选进度保存为 `*.review.json`。标签写入数据集目录下的 `labels.jsonl`，单文件数据集则写入同目录的 `<文件名>.labels.jsonl`。
4. 导出选定 Episode、转换格式，或合并兼容的同格式数据集。转换后请检查报告中的数据损失。

关闭浏览器后，质检、转换和合并任务仍会继续。格式限制、报告与保留策略见[数据指南](docs/data/README.zh-CN.md)。

## 真机部署

> [!WARNING]
> 真机部署仍属实验功能。根据 Recipe 配置，机器人可能在**进入 Dry Run 前**上电或移动至初始位姿。
> Live、真机回放和回位均可能使机器人运动。请在现场核对关节顺序、单位和限位，确保硬件急停随时可用。

**Windows 管理两台 Linux 主机**时，把 [SSH 本体模板](config/deployment/ssh/robot.json)和 [SSH 模型模板](config/deployment/ssh/model.json)复制到 `config/local/`。使用 OpenSSH 密钥，填写可直达的主机名或 IP 及端口，不能用 SSH 别名。模型环境、权重、驱动和 ROS 需另行准备。

本体需要 systemd。模型模板采用 `host.service_manager=ssh`，模型机需提供 Bash 和 Python 3，无需 systemd。退出工作台会停止前台模型，断网时回收可能延迟。

默认由本体通过 SSH 直连模型机。若本体无法直连，在模型配置中将 `host.tunnel_via` 设为 `workbench`。此时推理流量经过 Windows，工作台须保持在线。按[分机接入步骤](docs/deployment/quickstart.zh-CN.md)配置并点击「连接与任务 → 连接预检」。预检不验证 SSH 转发权限。

在 Linux 本机运行服务时，把[本体模板](config/deployment/robot.minimal.json)和[模型模板](config/deployment/model.minimal.json)复制到本地配置目录。

```bash
mkdir -p -m 700 config/local
cp -n config/deployment/{robot,model}.minimal.json config/local/
```

设置唯一的 `config_id`，填写实际路径、适配器入口、观测映射和设备限位。
参见[接入步骤](docs/deployment/quickstart.zh-CN.md)或 [Astribot S1 配置](config/deployment/assets/README.md)。
以下命令用于组合并校验 Recipe，不会启动受管服务。

```bash
bash embodit.sh recipe-compose config/local/robot.minimal.json config/local/model.minimal.json \
  --output config/local/session.recipe.json
bash embodit.sh recipe-validate config/local/session.recipe.json
```

在「连接与任务」中只加载模型，再到「离线评测」选取已录制的一帧进行检查。
调度参数和位姿操作集中在「调度与位姿」中。浏览器暂停预览时，部署仍在运行。
真机操作请按[部署指南](docs/deployment/README.zh-CN.md)执行。进入 Live 前必须通过 Dry Run。
命令行还要求在 60 秒内输入一次性确认短语。

仅 LeRobot 和 StarVLA 使用 Git 子模块。OpenPI、OpenVLA-OFT 和 LingBot-VLA 随仓库提供源码快照。
接入方式和许可见[模型源码说明](third_party/README.md)。模型权重需另行准备。

## Linux / WSL 常用命令

下表命令均以 `bash embodit.sh` 开头。

| 命令 | 用途 |
|---|---|
| `setup` | 只安装核心依赖 |
| `status`、`logs 100`、`logs -f` | 查看服务状态、最近日志或实时日志 |
| `restart [DATA_ROOT]`、`stop` | 重启或停止 Web 服务 |
| `clean --expired --dry-run` | 预览清理范围。实际清理前先停服，`--all` 还会移除任务历史和质检报告 |
| `recipe-run FILE --mode dry_run`、`recipe-stop FILE` | 启动并监控部署，或停止受管服务 |
| `help` | 查看命令选项 |

## Linux / WSL 启动参数

| 变量 | 默认值或用途 |
|---|---|
| `EMBODY_ROOT` | 省略启动路径时的初始目录，默认取当前目录 |
| `EMBODY_HOST`、`EMBODY_PORT`、`EMBODY_PUBLIC_HOST` | 默认监听 `127.0.0.1:8765`，浏览器地址显示 `localhost` |
| `EMBODY_TOKEN` | 未指定时自动生成并保存 |
| `EMBODIT_SANDBOX` | 设为 `1` 可将数据路径限制在指定根目录内。启动脚本在非回环地址监听时默认开启 |
| `EMBODIT_PYPI_MIRROR`、`EMBODY_PROXY` | 可选软件源（`tsinghua`、`official` 或可信 Simple Index 地址）和 HTTP(S) 代理 |
| `EMBODIT_STATE_DIR`、`EMBODIT_CACHE_DIR` | `.embodit/` 保存服务状态，`.embodit_cache/` 保存缓存、任务、报告和部署状态 |
| `EMBODIT_OUTPUT_DIR`、`EMBODIT_REVIEW_CONFIG` | 录像和位姿默认保存在 `outputs/` 下，复核原因配置默认取 `config/data/review.json` |

## 安全与许可

本机默认模式下，初始目录不限制文件访问范围。服务使用明文 HTTP。
请勿将端口暴露到公网，妥善保管本地配置、日志和报告。部署期间，观测和任务指令可能发送至模型主机。
远程访问或真机部署前请阅读[安全策略](SECURITY.md)。

[参与贡献](CONTRIBUTING.md) · [变更记录](CHANGELOG.md) · Embodit 自有代码采用 [MIT 许可证](LICENSE)，第三方资产遵循各自条款。
