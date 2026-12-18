# Embodit

**English** · [中文](README.zh-CN.md) · [Data guide](docs/data/README.md) · [Deployment guide](docs/deployment/README.md) · [Security](SECURITY.md)

Run the data workbench, deployment manager and model on a Linux server. Windows provides a browser and OpenSSH forwarding to the robot. The robot runs ROS, its SDK and the control client.

## Quick start

From the Linux checkout, use Bash, Python 3.10+, [uv](https://docs.astral.sh/uv/) and OpenSSH. The first launch installs core dependencies from `uv.lock`. Prepare model environments and checkpoints separately.

```bash
bash embodit.sh start /path/to/datasets
bash embodit.sh forward-command workspace --robot 192.0.2.20
```

Replace the Linux data path, Windows SSH alias `workspace` and robot IP reachable from Windows. Run the printed `ssh` command in Windows PowerShell, keep that window open and open the private URL in a browser. Omit `--robot 192.0.2.20` for data access alone.

**Follow the [deployment quick start](docs/deployment/quickstart.md)** to configure robot credentials on Linux. Verify forwarding with `probe.model.json` before selecting a real model. Windows needs no Embodit installation.

> Robot startup may power on hardware or move to an initial pose before Dry Run. Live, hardware replay and pose return can move the robot. Verify joint order, units and limits on site. Keep a physical emergency stop accessible and end the session before closing the Windows forward.

## Review data

Open LeRobot v2.1/v3, supported RoboMimic or Astribot HDF5 layouts, or MCAP files and directories.

1. Search the current directory, filter by format and page through episodes. Play state and action signals with or without video.
2. Label a whole episode or save multiple tagged intervals together. Run QC, review findings and undo the last manual decision, including a batch edit.
3. Save decisions to `*.review.json`. Labels use `labels.jsonl` in a dataset directory or `<filename>.labels.jsonl` beside a single file.
4. Export selected episodes, convert formats or merge compatible datasets of the same format. Check the conversion report for data loss.

QC, conversion and merge jobs keep running when the browser closes. See the [data guide](docs/data/README.md) for format limits, reports and retention.

## Linux service commands

Run each command as `bash embodit.sh <command>`.

| Command | Purpose |
|---|---|
| `setup` | Install core dependencies without starting the service |
| `status`, `logs 100`, `logs -f` | Inspect service status, recent logs or live logs |
| `restart [DATA_ROOT]`, `stop` | Restart or stop the web service |
| `clean --expired --dry-run` | Preview cleanup. Stop the service before deleting files. `--all` also removes job history and QC reports |
| `recipe-run FILE --mode dry_run`, `recipe-stop FILE` | Run in the foreground or clean up remaining robot services |
| `help` | Show command options |

## Linux environment

| Variable | Default or purpose |
|---|---|
| `EMBODY_ROOT` | Initial directory when the path is omitted, defaulting to the current directory |
| `EMBODY_PORT` | Linux loopback web port, default `8765` |
| `EMBODIT_SSH_TARGET` / `EMBODIT_FORWARD_PORT` | Windows SSH target and browser port, defaults `workspace` and `8765` |
| `EMBODY_TOKEN` | Generated and persisted unless supplied |
| `EMBODIT_SANDBOX` | Set to `1` to confine data paths to the specified root |
| `EMBODIT_PYPI_MIRROR`, `EMBODY_PROXY` | Optional package index (`tsinghua`, `official` or a trusted Simple Index URL) and HTTP(S) proxy |
| `EMBODIT_STATE_DIR`, `EMBODIT_CACHE_DIR` | Service state in `.embodit/` and caches, jobs, reports and deployment state in `.embodit_cache/` |
| `EMBODIT_OUTPUT_DIR`, `EMBODIT_REVIEW_CONFIG` | Recordings and poses under `outputs/`, review reasons in `config/data/review.json` |

## Security and licensing

The web service listens on loopback only. Keep the login URL private as it grants access to data and deployment controls. The starting path only sets the initial directory. Set `EMBODIT_SANDBOX=1` at startup to restrict data access. See [security guidance](SECURITY.md).

[Model sources and licenses](third_party/README.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)
