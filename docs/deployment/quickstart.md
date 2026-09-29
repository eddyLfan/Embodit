# Deployment workbench

Start with `config/deployment/model.minimal.json` and `robot.minimal.json`. Copy them to `config/local/`, set real paths and robot action limits. Models implement `load`/`predict`; robot adapters implement observation and action submission. No vendor or model-specific assumptions are required by the scheduler.

Omit `host` to run on the Embodit machine as its current user. For SSH hosts supply address, user and key/password-environment authentication. Same-host model/robot processes use direct HTTP; separate hosts use a managed SSH tunnel. SDK-only concise robot configs do not require ROS. Existing full configs remain supported.

Pairing binds the model horizon and task prompt. Dry Run validates current output before Live; stopping execution can retain the loaded model. Asynchronous scheduling discards the elapsed prefix from the complete prediction before taking the execution budget. The UI separates compute, transport and action waiting, and shows current rejection reasons. Preview transfer cannot block component health supervision.

Stateful models may implement `set_inference_context` using episode ID, sequence and monotonic capture time. Independent offline evaluations use isolated contexts. Replay and pose return share measured-arrival checks when per-joint feedback tolerances are configured. Submitted commands are not proof of physical arrival.

See [the detailed guide](quickstart.zh-CN.md) for configuration, timing and lifecycle contracts. No model weights, credentials or private model implementations are included.

## Reusable configuration assets / 可复用配置资产

[Astribot S1 and model profiles / S1 本体与模型配置](../../config/deployment/assets/README.md) include the SDK adapter, observation/action mapping, and model-specific inference settings. Copy selected profiles to `config/local/` and replace the documented placeholders.
