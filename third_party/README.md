# Optional model sources

The deployment workbench is model- and robot-independent. Python entrypoints can live in any local or remote project; bundled model sources are optional integrations, not the deployment core. Keep model environments and checkpoints separate from the web environment.

| Source | Distribution | Upstream |
| --- | --- | --- |
| OpenPI | Source snapshot with Astribot integration | https://github.com/Physical-Intelligence/openpi |
| OpenVLA-OFT | Source snapshot with Astribot integration | https://github.com/moojink/openvla-oft |
| LingBot-VLA | Existing source snapshot with integration | https://github.com/Robbyant/lingbot-vla-v2 |
| LeRobot | Pinned submodule | https://github.com/huggingface/lerobot |
| StarVLA | Pinned submodule | https://github.com/starVLA/starVLA |

`source-provenance.json` records the upstream and previously local integration revisions for the converted snapshots. They were converted because official upstream remotes cannot supply Embodit's local-only commits. Source files and original licenses are preserved; environments and model weights are excluded. Do not silently replace a snapshot with a floating upstream branch.

Initialize remaining dependencies with `GIT_LFS_SKIP_SMUDGE=1 git submodule update --init --recursive`. Use each provider's documented environment. OpenVLA-OFT supports explicit 25/50-step Astribot chunks; checkpoint normalization and model source must match training. These details stay in the provider integration.

Private GeoMem source and local experiment scripts remain ignored. Only the generic inference-context contract is public. For custom providers use the minimal model configuration and the public `load`/`predict` contract; no edits to Embodit's control loop are needed.
