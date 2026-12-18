# Linux server, Windows forwarding and robot

**English** · [中文](quickstart.zh-CN.md) · [Configuration reference](README.md)

| Location | Role | Default loopback ports |
|---|---|---|
| Linux server | Embodit, data, model environment and checkpoints | Web `8765`, model `8000`, forwarded robot SSH `2222` |
| Windows | Browser and OpenSSH client with access to both server and robot SSH | Browser `8765` |
| Linux robot | SSH server, Python 3, systemd, ROS and SDK | Inference `8001` |

## 1. Prepare files on Linux

Windows signs in to the server with `ssh workspace`. The server authenticates to the robot through the forwarded TCP connection. Keep the Windows private key on Windows. Authorize a separate Linux public key on the robot account or use an environment variable as described below. The server needs no systemd and the robot needs no login to the server.

```bash
mkdir -p -m 700 config/local
cp -n config/deployment/{robot.minimal,model.minimal,probe.model}.json config/local/
```

- Set `host.user` in the robot profile. The default private key is `~/.ssh/embodit_robot` on Linux with mode `600`. For password authentication set `host.auth` to `{"type":"password_env","environment_variable":"ROBOT_PASSWORD"}` and supply the variable to the server before startup.
- `host.address` is always `127.0.0.1`. `host.port` defaults to `2222`. Supply the real IP only in the forwarding command. Select the robot's systemd manager with `host.service_manager`, either `user` (default) or `system`.
- Omit the model `host`. Model interpreter, source and checkpoint paths are on Linux. Adapter `source_path` refers to the robot, while `source_file` is uploaded from Linux. See the [Astribot profiles](../../config/deployment/assets/astribot-s1/README.md).
- For migration remove model SSH settings, `tunnel_via` and model and tunnel `restart`. Preserve mappings, training and action settings, give each file a unique `config_id` and recompose old Recipes.

## 2. Start on Linux and generate the command

```bash
bash embodit.sh start /path/to/datasets
bash embodit.sh forward-command workspace --robot 192.0.2.20
```

Replace the data directory, Windows SSH alias and robot IP. Paste the entire printed `ssh` line into Windows PowerShell and keep it running. After `EMBODIT_RELAY_READY` appears, open the private URL printed separately. Keep the URL secret as it grants deployment access.

- `-L` forwards the browser to the Linux web service. Omit `--robot IP` for data alone.
- `-R` forwards Linux `127.0.0.1:2222` through Windows to robot SSH. During inference Embodit uses that connection to forward robot `127.0.0.1:8001` back to Linux `127.0.0.1:8000`.
- Use `forward-command workspace 9876 --robot 192.0.2.20` to change the Windows port. `--robot-port` selects the actual robot SSH port. `--bridge-port` must match the profile's `host.port` on Linux. Set `EMBODY_PORT` before startup to change the server web port.
- Both sshd instances must permit the relevant TCP forwards and keep `GatewayPorts no`. Verify robot identity on any host key change. Use distinct bridge ports for different robots.

## 3. Verify before hardware use

1. In Setup select the robot and `workspace-probe`. Run Preflight, then Test inference link. Preflight checks prerequisites. The link test starts a temporary CPU service and sends ten synthetic requests from the robot to verify responses and round-trip times. It returns empty actions and starts neither ROS nor the control client.
2. Switch to a real model. Check SDK paths, observations, action order, units, rates and limits. Load the model alone for offline evaluation on recorded frames.
3. **Have an operator and physical emergency stop ready before connecting hardware.** Configured power-on and pose initialization can happen before Dry Run. Only consider Live after a successful Dry Run.
4. Stop the deployment and verify the robot state before pressing Ctrl+C in PowerShell. Closing a browser leaves services running. A network failure can interrupt remote cleanup, so verify the robot processes on site. Finally run `bash embodit.sh stop` on Linux.
