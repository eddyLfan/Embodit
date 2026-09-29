# Deployment configuration assets / 部署配置资产

Reusable integrations live here, outside the model- and robot-independent core.
Copy a selected configuration into `config/local/`, replace its placeholders,
and keep machine-specific settings there. Assets are not automatically activated.

可复用接入配置独立于工作台核心。复制需要的配置到 `config/local/`，替换占位值后使用；
资产目录不会自动启动模型或本体，实际环境配置继续留在被 Git 忽略的 `config/local/`。

| Asset / 资产 | Includes / 内容 | Scope / 适用范围 |
| --- | --- | --- |
| [Astribot S1](astribot-s1/README.md) | SDK adapter, robot profile, PI0.5 / LingBot VLA2 / OFT profiles | 16D arms and grippers, three RGB cameras |

For a new model or robot, start with the [minimal configs](../) and the
[deployment guide](../../../docs/deployment/quickstart.zh-CN.md).
Each contributed asset should state its observation/action contract, dependencies,
checkpoint assumptions, and verification scope. Include configuration and small
integration adapters; exclude weights, vendor SDKs, credentials, private model code,
personal machine paths, and experiment-specific task prompts or normalization keys. Do not embed a new robot or model into core scheduling.
