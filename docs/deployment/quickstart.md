# Deployment workbench

## Windows workbench with separate Linux robot and inference hosts

1. Copy [robot.json](../../config/deployment/ssh/robot.json) and [model.json](../../config/deployment/ssh/model.json) into `config/local/`. Keep each `config_id` unique and preserve existing files.
2. Both hosts use `connection=ssh` and `auth.type=key`. Set each `host.address`, `port` and `user` to a login reachable directly from Windows. Use a DNS name or IP. SSH aliases are unsupported. Set `auth.identity_file` and any `adapter.source_file` to absolute Windows paths. Use Linux paths for the remote SDK, model code, interpreter and weights.
3. The robot needs systemd. Configure its adapter, observation mapping, action dimensions, order, limits and step sizes. **Replace the example limits before use.**
4. The model template uses `host.service_manager=ssh`. Its Linux host needs Bash, `python3` and the model environment. It can run without systemd. Exiting the workbench service closes the foreground SSH session and stops the model. Cleanup may be delayed after a network failure.

### Choose the inference route in the model config

| Model `host.tunnel_via` | When to use it | What happens |
|---|---|---|
| `robot` (default) | The robot can reach the model host over SSH. If the robot uses another address or port for the same host, set `host.tunnel_address` or `host.tunnel_port`. | At startup the robot creates a tunnel key. Embodit installs its restricted public key in the model account's `authorized_keys`. |
| `workbench` | Only Windows can reach both hosts. Use two distinct SSH endpoints with key authentication. Omit `tunnel_address` and `tunnel_port`. | Inference passes through Windows. Keep the workbench online. No robot tunnel key is installed on the model host. |

For the relay, add `"tunnel_via": "workbench"` inside `host` in **model.json**. Keep the robot's `tunnel.local_bind` and the model's `endpoint.bind` at their default `127.0.0.1`.

Open **Robot deployment → Setup**, select both configs and run **Preflight**. It checks SSH logins, the selected service managers, model paths and, for the default route, TCP reachability from the robot. It does not start services, install tunnel keys or verify SSH forwarding permissions. Connecting the robot can power it on or move it to its initial pose.

## Local Linux setup

Start with `config/deployment/model.minimal.json` and `robot.minimal.json`. Copy them to `config/local/`, set real paths and robot action limits. Models implement `load`/`predict`; robot adapters implement observation and action submission. No vendor or model-specific assumptions are required by the scheduler.

Omit `host` to run on the Embodit machine as its current user. For SSH hosts supply address, user and key/password-environment authentication. Same-host model/robot processes use direct HTTP; separate hosts use a managed SSH tunnel. SDK-only concise robot configs do not require ROS. Existing full configs remain supported.

Pairing binds the model horizon and task prompt. Dry Run validates current output before Live; stopping execution can retain the loaded model. Asynchronous scheduling discards the elapsed prefix from the complete prediction before taking the execution budget. The UI separates compute, transport and action waiting, and shows current rejection reasons. Preview transfer cannot block component health supervision.

Stateful models may implement `set_inference_context` using episode ID, sequence and monotonic capture time. Independent offline evaluations use isolated contexts. Replay and pose return share measured-arrival checks when per-joint feedback tolerances are configured. Submitted commands are not proof of physical arrival.

See [the detailed guide](README.md) for configuration, timing and lifecycle contracts. No model weights, credentials or private model implementations are included.

## Reusable configuration assets / 可复用配置资产

[Astribot S1 and model profiles / S1 本体与模型配置](../../config/deployment/assets/README.md) include the SDK adapter, observation/action mapping, and model-specific inference settings. Copy selected profiles to `config/local/` and replace the documented placeholders.
