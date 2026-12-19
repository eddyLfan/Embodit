# Embodit 贡献指南

Embodit 是 Linux 上运行的数据与机器人模型工作台。贡献前请理解数据处理、部署编排和真机安全边界。

## 开发环境

需要 Linux、Python 3.10+、uv、Git 和 Node.js 20+。

```bash
uv sync --frozen --extra dev
bash embodit.sh setup
```

Windows 只用于浏览器和 OpenSSH 转发，不参与项目开发或服务启动。

## 目录边界

| 目录 | 作用 |
|---|---|
| `backend/app.py` | HTTP API、认证、沙箱和服务配置 |
| `backend/datasets/` | 数据格式识别、读取和写入 |
| `backend/convert/` | 转换、导出和后台任务 |
| `backend/qc/` | 自动质检和报告 |
| `backend/deploy/` | 配置校验、模型管理、SSH 转发和机器人编排 |
| `web/` | 中文浏览器界面 |
| `tests/` | Python 和前端回归测试 |

## 开发约束

- 源数据只读，导出结果写入新路径。
- 任务状态必须原子更新，取消和失败路径必须有测试。
- 不要提交凭据、真实机器人地址、数据集、权重、日志或运行状态。
- 真机改动必须默认失败关闭，保留 Dry Run、动作限制和停止流程。
- Recipe、模型代码、适配器和 Checkpoint 都视为可执行的可信输入。
- 用户可见文案只维护中文，不再添加英文语言包。

## 验证命令

```bash
uv run pytest -q
for file in web/*.js; do node --check "$file"; done
node --test web/*.test.js
bash -n embodit.sh
uv run python -m compileall -q backend
git diff --check
```

真机测试前必须使用合成链路测试，再进行预检和 Dry Run。软件急停不能替代独立硬件急停。
