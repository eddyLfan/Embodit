# Astribot S1 deployment assets

这组资产来自已有 S1 部署接入配置，供兼容训练设置的模型复用；不是厂商通用出厂参数，也不代表模型任务成功率。公开的是配置和 Embodit 薄适配器，不含权重、厂商 SDK 或私有模型。

## 文件

| 文件 | 用途 |
| --- | --- |
| `robot.json` | 一份本体配置，可与下面三种模型分别组合 |
| `astribot_s1.py` | 通用 Python Robot Adapter 接口的 S1 SDK 实现 |
| `openpi-pi05.model.json` | PI0.5，预测 50 帧，训练配置 `pi05_astribot_retrain_v1` |
| `lingbot-vla2.model.json` | LingBot VLA2，预测 50 帧，Astribot delta-action 还原由包装器处理 |
| `openvla-oft.model.json` | OFT，预测 25 帧，三图像、16 维状态、全图 resize |
| `tasks.json` | 五个任务的训练提示词和各模型的归一化/任务键；不是工作台组件配置 |

模型示例默认是 `separate_pockets2`。这些模型配置绑定本轮训练的动作约定，不能仅替换权重就当作任意同名模型的通用配置。训练时预测长度、图像处理、归一化统计和模型结构必须匹配；训练步数由所选 checkpoint 决定，不需要在公共模板文件名里编码。

## 最少需要修改的内容

1. 将 `robot.json` 和需要的 `*.model.json` 复制到 `config/local/`；不要把 `tasks.json` 当模型导入。若保留多套任务配置，给每份设置不同的 `config_id` 和易读 `name`。
2. 本体：填写 `host` 的地址、用户和密钥文件路径；将 `/path/to/astribot_workspace` 替换为本体机 SDK 工作区。校对 ROS setup、PYTHONPATH、`robot_start.service`、节点和话题是否符合该台机器的 SDK。SDK 依赖 ROS1 Noetic、NumPy、OpenCV，机器人基础服务需已启动。
3. `adapter.source_file` 是 **Embodit 管理机**上的本文件夹 `astribot_s1.py` 的绝对路径，工作台会上传这个单文件；`module_search_paths`、ROS setup 和 SDK 路径属于 **本体机**。无需在本体安装完整 Embodit 仓库。
4. 模型：将 `/path/to/Embodit` 替换为 **模型机**的仓库路径，填写 `python_executable` 和 `checkpoint`。依赖使用该模型仓库的环境，不使用管理端 Python。模型省略 `host` 表示在管理机执行；远程模型添加 [快速指南中的 host 配置](../../../../docs/deployment/quickstart.zh-CN.md)。
5. 选择任务时按 `tasks.json` 同步修改 `load_kwargs.default_prompt` 及对应键：PI 为 `norm_stats_asset_id`，LingBot 为 `task`，OFT 为 `unnorm_key`。同时换成该任务 checkpoint，不能只改提示词。

`/path/to/...` 和 `robot.example` 都是字面占位值，工作台不会自动进行变量替换。模型内部使用的相对资产路径按该模型包装器规则解析。

## 权重与辅助资产

- PI0.5：`checkpoint` 指向完整导出的 checkpoint 目录（包括参数和该任务 norm stats）。示例使用仓库已有训练配置和 `image_preprocessing.mode=policy`，避免重复预处理。
- LingBot：`checkpoint` 指向 `hf_ckpt` 或包含 `hf_ckpt` 的父目录；需要模型配置、完整 safetensors 文件及分片索引。填写本地 `tokenizer_path`，其目录须有 Qwen3-VL-4B-Instruct tokenizer 资产。包装器默认读取仓库中该任务的训练 YAML 和 norm stats；若使用重新训练的数据统计，通过 `training_config_path` / `norm_stats_path` 指向匹配文件。
- OFT：使用当前包装器支持的完整导出目录（主模型、action head、proprio projector、配置、processor、dataset statistics 等），不能只复制一个权重文件。本示例的 `ASTRIBOT_NUM_ACTIONS_CHUNK=25`、模型 `action_horizon=25` 和 `load_kwargs.action_horizon=25` 必须一起匹配训练。其他 horizon 的 checkpoint 需同步修改这三处。

## 本体与动作约定

- 观测和动作均为 16 维：左臂 7 关节、左夹爪、右臂 7 关节、右夹爪；关节为绝对角度 rad，夹爪为 0–100%。不输出躯干动作；评测前需要匹配示教覆盖的躯干姿态。
- `observation/image`、`observation/wrist_image`、`observation/right_wrist_image` 分别对应头部、左腕、右腕 RGB。适配器保留传感器图像，模型端执行训练对应的几何预处理。
- 本体采用 30 Hz、SDK `filter`、`use_wbc=False`；异步推理每次最多执行 10 个有效动作。模型预测长度由组合配置覆盖，不为每个模型再复制本体配置。
- `minimum` / `maximum` 是此接入配置的限位示例，SDK 报告的限位仍参与运行期检查。`max_step` 为相邻动作与当前状态的逐维变化阈值；公开示例省略实验中放宽的 `initial_max_step`，因此首帧同样使用 `max_step`。也省略实验中夹爪 0.5 的额外数值容差，使用默认浮点容差。现场应核对参数；Dry Run 若首帧拒绝，先确认初始姿态和动作约定。
- PI 仅将小于 0 且在 1 个百分点容差内的夹爪值归零；OFT 配置明确启用夹爪裁剪到 [0,100]。这些位于模型包装器，工作台继续检查有限值、关节限位和跳变；不把裁剪规则推广到任意本体。
- `apply_action` 返回表示 SDK 已接收提交，不表示实测已经到位；回位与回放起点使用配置中的反馈容差检查。

## 验证与使用

本次资产发布验证 JSON 解析、三种模型与本体的组合、任务键与公开资源匹配，以及保留安全检查。没有在发布过程中下发真机动作、加载 GPU 模型或重新测定控制性能；先前接通过不等于适用于所有 SDK 版本。

替换占位值后，在仓库根目录运行（只组合配置，不启动模型或本体）：

```bash
PYTHONPATH=backend .venv/bin/python -m deploy.cli compose \
  config/local/robot.json config/local/openpi-pi05.model.json \
  --output /tmp/astribot-recipe.json
```

随后在部署工作台选择本体和模型，完成预检和当前任务的 Dry Run，再进入 Live。具体流程见[部署快速指南](../../../../docs/deployment/quickstart.zh-CN.md)。
