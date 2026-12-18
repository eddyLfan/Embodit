# Embodit

**English** · [中文](README.zh-CN.md) · [Data guide](docs/data/README.md) · [Deployment guide](docs/deployment/README.md) · [Security](SECURITY.md)

A local workbench for reviewing robot datasets, preparing training data and evaluating models on recorded observations or a real robot.

## Quick start

### Windows

Install 64-bit Python 3.10+ with pip (3.12 recommended). Double-click [embodit.cmd](embodit.cmd) to prepare a separate `.venv-windows` environment and open the workbench. To choose a dataset directory from PowerShell, run

```powershell
.\embodit.cmd "D:\Robot data"
```

The service listens on loopback with an automatic port. Use `--port 8765`, `--no-browser` or `.\embodit.cmd --check` as needed. Keep the window open. End deployment before pressing Ctrl+C to exit. Each checkout has separate caches and job history under `%LOCALAPPDATA%\Embodit`.

### Linux / WSL

Use Bash, Git, Python 3.10+ (`python3`), [uv](https://docs.astral.sh/uv/) and a modern browser.

```bash
git clone https://github.com/eddyLfan/Embodit.git
cd Embodit
bash embodit.sh start /path/to/datasets
```

Replace the path with your dataset directory. The first start installs the core dependencies from `uv.lock`.
Open the URL printed in the terminal. The first visit exchanges its token for a 30-day HttpOnly cookie.
Keep the URL private. The token grants access to both data and deployment APIs.

## Review data

Open LeRobot v2.1/v3, supported RoboMimic or Astribot HDF5 layouts, or MCAP files and directories.

1. Search the current directory, filter by format and page through episodes. Play state and action signals with or without video.
2. Label a whole episode or save multiple tagged intervals together. Run QC, review findings and undo the last manual decision, including a batch edit.
3. Save decisions to `*.review.json`. Labels use `labels.jsonl` in a dataset directory or `<filename>.labels.jsonl` beside a single file.
4. Export selected episodes, convert formats or merge compatible datasets of the same format. Check the conversion report for data loss.

QC, conversion and merge jobs keep running when the browser closes. See the [data guide](docs/data/README.md) for format limits, reports and retention.

## Deploy a model

> [!WARNING]
> Robot deployment is experimental. A Recipe can power on the robot or move it to its initial pose **before Dry Run**.
> Live, hardware replay and pose return can move the robot. Verify joint order, units and limits on site and keep a physical emergency stop within reach.

**Windows managing two Linux hosts** — Copy the [robot](config/deployment/ssh/robot.json) and [model](config/deployment/ssh/model.json) templates to `config/local/`. Use OpenSSH keys and directly reachable hostnames or IPs and ports. SSH aliases are unsupported. Prepare the model environment, checkpoints, drivers and ROS separately.

The robot needs systemd. The model template uses `host.service_manager=ssh` with Bash and Python 3, so the model host can run without systemd. Exiting the workbench stops the foreground model. Network loss can delay cleanup.

By default the robot connects to the model host over SSH. If it cannot, set `host.tunnel_via` to `workbench` in the model config. Inference then passes through Windows, which must stay online. Follow the [setup guide](docs/deployment/quickstart.md) and run **Setup → Preflight**. Preflight does not verify forwarding permissions.

For local Linux services, copy the [robot](config/deployment/robot.minimal.json) and [model](config/deployment/model.minimal.json) templates into the private configuration directory.

```bash
mkdir -p -m 700 config/local
cp -n config/deployment/{robot,model}.minimal.json config/local/
```

Set unique `config_id` values, paths, adapter entrypoints, observation mappings and device limits.
See the [setup guide](docs/deployment/quickstart.md) or [Astribot S1 profiles](config/deployment/assets/README.md).
Compose and validate a Recipe without starting the managed services.

```bash
bash embodit.sh recipe-compose config/local/robot.minimal.json config/local/model.minimal.json \
  --output config/local/session.recipe.json
bash embodit.sh recipe-validate config/local/session.recipe.json
```

Use **Setup** to load the model alone, then **Offline evaluation** to test a recorded frame.
**Control** groups scheduling and poses. A paused browser preview leaves the deployment running.
Follow the [deployment guide](docs/deployment/README.md) for hardware tests. Live requires a successful Dry Run.
The CLI also requires the one-time phrase within 60 seconds.

Only LeRobot and StarVLA use Git submodules. OpenPI, OpenVLA-OFT and LingBot-VLA are source snapshots.
See [model sources](third_party/README.md) for setup and licenses. Model weights are supplied separately.

## Linux / WSL service commands

Run each command as `bash embodit.sh <command>`.

| Command | Purpose |
|---|---|
| `setup` | Install core dependencies without starting the service |
| `status`, `logs 100`, `logs -f` | Inspect service status, recent logs or live logs |
| `restart [DATA_ROOT]`, `stop` | Restart or stop the web service |
| `clean --expired --dry-run` | Preview cleanup. Stop the service before deleting files. `--all` also removes job history and QC reports |
| `recipe-run FILE --mode dry_run`, `recipe-stop FILE` | Start and monitor a deployment or stop its managed services |
| `help` | Show command options |

## Linux / WSL environment

| Variable | Default or purpose |
|---|---|
| `EMBODY_ROOT` | Initial directory when the path is omitted, defaulting to the current directory |
| `EMBODY_HOST`, `EMBODY_PORT`, `EMBODY_PUBLIC_HOST` | Listen on `127.0.0.1:8765` and display `localhost` in the URL |
| `EMBODY_TOKEN` | Generated and persisted unless supplied |
| `EMBODIT_SANDBOX` | `1` confines data paths to the chosen root. The launcher enables it by default for non-loopback listeners |
| `EMBODIT_PYPI_MIRROR`, `EMBODY_PROXY` | Optional package index (`tsinghua`, `official` or a trusted Simple Index URL) and HTTP(S) proxy |
| `EMBODIT_STATE_DIR`, `EMBODIT_CACHE_DIR` | Service state in `.embodit/` and caches, jobs, reports and deployment state in `.embodit_cache/` |
| `EMBODIT_OUTPUT_DIR`, `EMBODIT_REVIEW_CONFIG` | Recordings and poses under `outputs/`, review reasons in `config/data/review.json` |

## Security and licensing

On localhost, the starting directory alone does not restrict file access. The service uses plain HTTP.
Keep it off the public internet and protect local configs, logs and reports. Deployment can send observations and prompts to the model host.
Read [SECURITY.md](SECURITY.md) before remote access or robot deployment.

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE) for Embodit code. Third-party assets retain their own terms.
