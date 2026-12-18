# Embodit

[English](README.md) · **中文** · [数据指南](docs/data/README.zh-CN.md) · [部署指南](docs/deployment/README.zh-CN.md) · [安全策略](SECURITY.md)

Linux 服务器运行数据工作台、部署管理和模型服务。Windows 打开浏览器并通过 OpenSSH 转发本体连接。本体运行 ROS、厂商 SDK 和控制客户端。

## 快速开始

在 Linux 仓库根目录执行。需要 Bash、Python 3.10+、[uv](https://docs.astral.sh/uv/) 和 OpenSSH。首次启动按 `uv.lock` 安装工作台依赖。模型环境和权重单独准备。

```bash
bash embodit.sh start /path/to/datasets
bash embodit.sh forward-command workspace --robot 192.0.2.20
```

替换 Linux 数据目录、Windows 的 SSH 别名 `workspace` 和 Windows 能访问的本体 IP。将输出的 `ssh` 命令复制到 Windows PowerShell，保持窗口打开，再用浏览器打开输出的私密链接。只看数据时可省略 `--robot 192.0.2.20`。

**首次连接请看[部署快速指南](docs/deployment/quickstart.zh-CN.md)**。在 Linux 配置本体登录凭据，先用 `probe.model.json` 验证转发，再使用真实模型。Windows 无需安装 Embodit。

> 本体启动配置可能在 Dry Run 之前上电或回初始位。Live、回放和回位可能引发实际运动。现场核对关节顺序、单位和限位，确保硬件急停可用。停止会话后再关闭 Windows 转发。

## 数据工作台

支持 LeRobot v2.1/v3、可识别的 RoboMimic 或 Astribot 风格 HDF5、MCAP 文件及目录。

1. 在当前目录搜索、按格式过滤，分页浏览 Episode。即使没有视频，也能播放状态和动作时序。
2. 标注整段 Episode，或一次保存多个区间的标签。运行自动质检并复核结果。可撤销上一次人工筛选决定，包括批量操作。
3. 筛选进度保存为 `*.review.json`。标签写入数据集目录下的 `labels.jsonl`，单文件数据集则写入同目录的 `<文件名>.labels.jsonl`。
4. 导出选定 Episode、转换格式，或合并兼容的同格式数据集。转换后请检查报告中的数据损失。

关闭浏览器后，质检、转换和合并任务仍会继续。格式限制、报告与保留策略见[数据指南](docs/data/README.zh-CN.md)。

## Linux 常用命令

下表命令均以 `bash embodit.sh` 开头。

| 命令 | 用途 |
|---|---|
| `setup` | 只安装核心依赖 |
| `status`、`logs 100`、`logs -f` | 查看服务状态、最近日志或实时日志 |
| `restart [DATA_ROOT]`、`stop` | 重启或停止 Web 服务 |
| `clean --expired --dry-run` | 预览清理范围。实际清理前先停服，`--all` 还会移除任务历史和质检报告 |
| `recipe-run FILE --mode dry_run`、`recipe-stop FILE` | 前台启动部署，或清理残留本体服务 |
| `help` | 查看命令选项 |

## Linux 启动参数

| 变量 | 默认值或用途 |
|---|---|
| `EMBODY_ROOT` | 省略启动路径时的初始目录，默认取当前目录 |
| `EMBODY_PORT` | Linux 回环 Web 端口，默认 `8765` |
| `EMBODIT_SSH_TARGET` / `EMBODIT_FORWARD_PORT` | Windows SSH 目标和浏览器端口，默认 `workspace` 和 `8765` |
| `EMBODY_TOKEN` | 未指定时自动生成并保存 |
| `EMBODIT_SANDBOX` | 设置为 `1` 可将数据路径限制在指定根目录 |
| `EMBODIT_PYPI_MIRROR`、`EMBODY_PROXY` | 可选软件源（`tsinghua`、`official` 或可信 Simple Index 地址）和 HTTP(S) 代理 |
| `EMBODIT_STATE_DIR`、`EMBODIT_CACHE_DIR` | `.embodit/` 保存服务状态，`.embodit_cache/` 保存缓存、任务、报告和部署状态 |
| `EMBODIT_OUTPUT_DIR`、`EMBODIT_REVIEW_CONFIG` | 录像和位姿默认保存在 `outputs/` 下，复核原因配置默认取 `config/data/review.json` |

## 安全与许可

Web 服务仅监听回环地址。登录链接可以访问数据和部署操作，请勿分享。默认数据目录只决定初始位置。如需限制访问范围，启动时设置 `EMBODIT_SANDBOX=1`。参阅[安全策略](SECURITY.md)。

[模型源码与许可](third_party/README.md) · [贡献指南](CONTRIBUTING.md) · [更新记录](CHANGELOG.md) · [MIT 许可](LICENSE)
