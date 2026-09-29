"""Embodit adapter for the Astribot OpenVLA-OFT checkpoint.

The adapter deliberately keeps the camera order and state/action dimensions
explicit.  Silent auto-mapping is too risky for a physical robot deployment.
"""

from __future__ import annotations

import filecmp
import io
import json
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any


DEFAULT_PROMPT = (
    "move the gray towel aside, find the apple underneath, and put the apple "
    "into the plate on the right"
)
DEFAULT_OBSERVATION_MAP = {
    "full_image": "observation/image",
    "left_wrist_image": "observation/wrist_image",
    "right_wrist_image": "observation/right_wrist_image",
    "state": "observation/state",
}
EXPECTED_AUTO_MAP = {
    "AutoConfig": "configuration_prismatic.OpenVLAConfig",
    "AutoModelForVision2Seq": "modeling_prismatic.OpenVLAForActionPrediction",
}


def _decode_image(value: Any, *, name: str) -> Any:
    import numpy as np
    from PIL import Image

    if isinstance(value, Image.Image):
        return np.asarray(value.convert("RGB"), dtype=np.uint8)
    if isinstance(value, np.ndarray):
        image = value
    elif isinstance(value, dict):
        data = value.get("data")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError(f"{name} 缺少二进制 data")
        payload = bytes(data)
        encoding = str(value.get("encoding") or "").strip().lower()
        width = value.get("width")
        height = value.get("height")
        channels = {
            "mono8": 1,
            "8uc1": 1,
            "rgb8": 3,
            "bgr8": 3,
            "rgba8": 4,
            "bgra8": 4,
        }.get(encoding)
        if channels is not None:
            if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
                raise ValueError(f"{name} 的原始 {encoding} 图像缺少有效 width/height")
            expected_bytes = width * height * channels
            if len(payload) != expected_bytes:
                raise ValueError(f"{name} 字节数错误：收到 {len(payload)}，应为 {expected_bytes}")
            image = np.frombuffer(payload, dtype=np.uint8).reshape(height, width, channels)
            if channels == 1:
                image = np.repeat(image, 3, axis=2)
            elif encoding in {"bgr8", "bgra8"}:
                image = image[..., [2, 1, 0, *([3] if channels == 4 else [])]]
            if image.shape[-1] == 4:
                image = image[..., :3]
        else:
            try:
                image = np.asarray(Image.open(io.BytesIO(payload)).convert("RGB"), dtype=np.uint8)
            except Exception as error:  # noqa: BLE001
                raise ValueError(f"无法解码 {name}；encoding={encoding!r}") from error
    else:
        image = np.asarray(value)

    if image.ndim != 3 or image.shape[-1] not in {1, 3, 4}:
        raise ValueError(f"{name} 必须是 H×W×C 图像，收到 shape={image.shape}")
    if image.dtype != np.uint8:
        if np.issubdtype(image.dtype, np.floating):
            if not np.all(np.isfinite(image)):
                raise ValueError(f"{name} 包含 NaN 或 Inf")
            if image.size and float(np.max(image)) <= 1.0 and float(np.min(image)) >= 0.0:
                image = image * 255.0
        image = np.clip(image, 0, 255).astype(np.uint8)
    if image.shape[-1] == 1:
        image = np.repeat(image, 3, axis=2)
    elif image.shape[-1] == 4:
        image = image[..., :3]
    return np.ascontiguousarray(image)


class OpenVLAOFTAdapter:
    """Load a merged OpenVLA-OFT checkpoint and expose Embodit's model API."""

    specification: dict[str, Any]

    def load(
        self,
        checkpoint: str,
        *,
        unnorm_key: str = "find_fruit_under_towel",
        default_prompt: str = DEFAULT_PROMPT,
        observation_map: dict[str, str] | None = None,
        action_horizon: int = 50,
        action_dim: int = 16,
        proprio_dim: int = 16,
        num_images_in_input: int = 3,
        center_crop: bool = True,
        image_resize_mode: str = "legacy",
        use_proprio: bool = True,
        lora_rank: int = 32,
        seed: int = 7,
        clip_astribot_grippers: bool = True,
        **_: Any,
    ) -> None:
        if type(clip_astribot_grippers) is not bool:
            raise ValueError("clip_astribot_grippers must be a boolean")
        self.clip_astribot_grippers = clip_astribot_grippers
        if image_resize_mode not in {"legacy", "astribot_retrain_v1"}:
            raise ValueError("Unknown image_resize_mode")
        if image_resize_mode == "astribot_retrain_v1" and center_crop:
            raise ValueError("Retraining used full-frame images; set center_crop=False")
        checkpoint_path = Path(checkpoint).expanduser().resolve()
        if not checkpoint_path.is_dir():
            raise FileNotFoundError(f"checkpoint 目录不存在：{checkpoint_path}")
        if type(action_horizon) is not int or action_horizon not in (25, 50) or (action_dim, proprio_dim, num_images_in_input) != (16, 16, 3):
            raise ValueError("Astribot requires action=(25 or 50)x16, proprio=16, images=3")
        if not isinstance(default_prompt, str) or not default_prompt.strip():
            raise ValueError("default_prompt 必须是非空字符串")

        config_path = checkpoint_path / "config.json"
        stats_path = checkpoint_path / "dataset_statistics.json"
        if not config_path.is_file() or not stats_path.is_file():
            raise FileNotFoundError("checkpoint 缺少 config.json 或 dataset_statistics.json")
        checkpoint_config = json.loads(config_path.read_text(encoding="utf-8"))
        if checkpoint_config.get("model_type") != "openvla":
            raise ValueError(f"checkpoint model_type 不是 openvla：{checkpoint_config.get('model_type')!r}")
        if checkpoint_config.get("auto_map") != EXPECTED_AUTO_MAP:
            raise ValueError("checkpoint auto_map 与 OpenVLA-OFT 预期不一致")
        norm_stats = json.loads(stats_path.read_text(encoding="utf-8"))
        if unnorm_key not in norm_stats:
            raise ValueError(f"dataset_statistics.json 不含 unnorm_key={unnorm_key!r}")
        for field, expected_dim in (("action", action_dim), ("proprio", proprio_dim)):
            values = norm_stats[unnorm_key].get(field, {}).get("min")
            if not isinstance(values, list) or len(values) != expected_dim:
                raise ValueError(f"归一化统计 {unnorm_key}.{field}.min 不是 {expected_dim} 维")

        action_heads = list(checkpoint_path.glob("*action_head*checkpoint.pt"))
        proprio_heads = list(checkpoint_path.glob("*proprio_projector*checkpoint.pt"))
        if len(action_heads) != 1 or len(proprio_heads) != 1:
            raise ValueError("checkpoint 必须各含一个 action_head 与 proprio_projector 权重")

        configured_chunk = os.environ.get("ASTRIBOT_NUM_ACTIONS_CHUNK")
        if configured_chunk is not None and configured_chunk != str(action_horizon):
            raise ValueError("ASTRIBOT_NUM_ACTIONS_CHUNK conflicts with action_horizon")
        os.environ["ASTRIBOT_NUM_ACTIONS_CHUNK"] = str(action_horizon)

        # Platform constants are selected from argv in the upstream training code.
        # Import with an explicit marker, then verify the selected values.
        marker_added = not any("astribot" in str(item).lower() for item in sys.argv)
        if marker_added:
            sys.argv.append("--astribot")
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
        try:
            import torch
            import tensorflow as tf

            try:
                tf.config.set_visible_devices([], "GPU")
            except RuntimeError as error:
                raise RuntimeError("TensorFlow 已提前初始化 GPU，无法隔离图像预处理显存") from error

            from prismatic.vla.constants import ACTION_DIM, NUM_ACTIONS_CHUNK, PROPRIO_DIM
            from experiments.robot import openvla_utils
        finally:
            if marker_added:
                sys.argv.pop()

        if (NUM_ACTIONS_CHUNK, ACTION_DIM, PROPRIO_DIM) != (action_horizon, 16, 16):
            raise RuntimeError(
                "Astribot 常量选择失败："
                f"chunk={NUM_ACTIONS_CHUNK}, action={ACTION_DIM}, proprio={PROPRIO_DIM}"
            )
        if not torch.cuda.is_available():
            raise RuntimeError("OpenVLA-OFT 7B 推理要求 CUDA GPU，但 torch.cuda.is_available() 为 False")

        # Upstream's local-checkpoint helper rewrites checkpoint files on every
        # load.  Deployment must be read-only: first prove the embedded model
        # logic matches this pinned source revision, then disable that rewrite.
        repo_root = Path(__file__).resolve().parent
        logic_files = {
            "configuration_prismatic.py": repo_root / "prismatic/extern/hf/configuration_prismatic.py",
            "modeling_prismatic.py": repo_root / "prismatic/extern/hf/modeling_prismatic.py",
        }
        for name, source in logic_files.items():
            embedded = checkpoint_path / name
            if not source.is_file() or not embedded.is_file() or not filecmp.cmp(source, embedded, shallow=False):
                raise ValueError(f"checkpoint 内嵌 {name} 与当前子仓库不一致，拒绝自动覆盖")
        openvla_utils.update_auto_map = lambda _path: None
        openvla_utils.check_model_logic_mismatch = lambda _path: None

        cfg = SimpleNamespace(
            model_family="openvla",
            pretrained_checkpoint=str(checkpoint_path),
            unnorm_key=unnorm_key,
            use_l1_regression=True,
            use_diffusion=False,
            use_film=False,
            use_proprio=use_proprio,
            num_images_in_input=num_images_in_input,
            center_crop=center_crop,
            image_resize_mode=image_resize_mode,
            lora_rank=lora_rank,
            load_in_8bit=False,
            load_in_4bit=False,
            num_diffusion_steps_train=100,
            num_diffusion_steps_inference=10,
            seed=seed,
        )
        torch.manual_seed(seed)
        torch.cuda.manual_seed_all(seed)

        self.cfg = cfg
        self.vla = openvla_utils.get_vla(cfg)
        self.processor = openvla_utils.get_processor(cfg)
        self.action_head = openvla_utils.get_action_head(cfg, self.vla.llm_dim)
        self.proprio_projector = openvla_utils.get_proprio_projector(cfg, self.vla.llm_dim, proprio_dim)
        self.get_vla_action = openvla_utils.get_vla_action
        self.default_prompt = default_prompt.strip()
        self.observation_map = {**DEFAULT_OBSERVATION_MAP, **(observation_map or {})}
        if set(self.observation_map) != set(DEFAULT_OBSERVATION_MAP):
            raise ValueError("observation_map 目标键必须恰好是 full/left wrist/right wrist/state")
        self.action_horizon = action_horizon
        self.action_dim = action_dim
        self.specification = {
            "family": "openvla-oft",
            "checkpoint": str(checkpoint_path),
            "unnorm_key": unnorm_key,
            "action_horizon": action_horizon,
            "action_dim": action_dim,
            "proprio_dim": proprio_dim,
            "num_images_in_input": num_images_in_input,
            "camera_order": ["full_image", "left_wrist_image", "right_wrist_image"],
            "observation_map": self.observation_map,
            "center_crop": center_crop,
            "image_resize_mode": image_resize_mode,
            "normalization": "bounds",
            "merged_lora": True,
            "clip_astribot_grippers": clip_astribot_grippers,
            "default_prompt": self.default_prompt,
        }

    def predict(self, observations: dict[str, Any], **_: Any) -> Any:
        import numpy as np

        missing = [source for source in self.observation_map.values() if source not in observations]
        if missing:
            raise ValueError("缺少模型观测：" + ", ".join(sorted(missing)))
        mapped = {target: observations[source] for target, source in self.observation_map.items()}
        state = np.asarray(mapped["state"], dtype=np.float32)
        if state.shape != (self.action_dim,):
            raise ValueError(f"observation/state 必须是 ({self.action_dim},)，收到 {state.shape}")
        if not np.all(np.isfinite(state)):
            raise ValueError("observation/state 包含 NaN 或 Inf")

        model_observation = {
            "full_image": _decode_image(mapped["full_image"], name="头部相机"),
            "left_wrist_image": _decode_image(mapped["left_wrist_image"], name="左腕相机"),
            "right_wrist_image": _decode_image(mapped["right_wrist_image"], name="右腕相机"),
            "state": state.copy(),
        }
        prompt_value = observations.get("prompt", self.default_prompt)
        prompt = prompt_value.strip() if isinstance(prompt_value, str) else ""
        if not prompt:
            prompt = self.default_prompt

        actions = self.get_vla_action(
            self.cfg,
            self.vla,
            self.processor,
            model_observation,
            prompt,
            action_head=self.action_head,
            proprio_projector=self.proprio_projector,
            noisy_action_projector=None,
            use_film=False,
        )
        result = np.asarray(actions, dtype=np.float32)
        expected_shape = (self.action_horizon, self.action_dim)
        if result.shape != expected_shape:
            raise ValueError(f"模型输出 shape={result.shape}，预期 {expected_shape}")
        if not np.all(np.isfinite(result)):
            raise ValueError("模型输出包含 NaN 或 Inf")
        if not all(math.isfinite(float(value)) for value in result.flat):
            raise ValueError("模型输出包含非有限数值")
        if getattr(self, "clip_astribot_grippers", True):
            result = result.copy()
            result[:, [7, 15]] = np.clip(result[:, [7, 15]], 0.0, 100.0)
        return result
