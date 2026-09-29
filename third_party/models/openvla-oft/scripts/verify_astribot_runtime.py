from __future__ import annotations

import importlib.metadata as metadata
import json
import sys
from pathlib import Path


repo = Path(__file__).resolve().parents[1]
checkpoint = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(repo))
sys.argv.append("--astribot")

import tensorflow as tf

tf.config.set_visible_devices([], "GPU")

import numpy as np
import torch
import transformers

from openvla_oft_embodit import _decode_image
from experiments.robot import openvla_utils
from prismatic.vla.constants import ACTION_DIM, NUM_ACTIONS_CHUNK, PROPRIO_DIM


assert torch.__version__ == "2.2.0+cu121"
assert transformers.__version__ == "4.40.1"
assert torch.cuda.is_available()
assert (NUM_ACTIONS_CHUNK, ACTION_DIM, PROPRIO_DIM) == (50, 16, 16)
assert checkpoint.is_dir()
assert openvla_utils.NormalizationType.BOUNDS.value == "bounds"
stats = json.loads((checkpoint / "dataset_statistics.json").read_text(encoding="utf-8"))
assert "find_fruit_under_towel" in stats

rgb = bytes([10, 20, 30]) * 4
bgr = bytes([30, 20, 10]) * 4
assert _decode_image(
    {"data": rgb, "encoding": "rgb8", "width": 2, "height": 2}, name="rgb"
).shape == (2, 2, 3)
assert np.array_equal(
    _decode_image({"data": bgr, "encoding": "bgr8", "width": 2, "height": 2}, name="bgr"),
    np.frombuffer(rgb, dtype=np.uint8).reshape(2, 2, 3),
)

print(
    json.dumps(
        {
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "torch": torch.__version__,
            "torch_cuda": torch.version.cuda,
            "cuda_available": torch.cuda.is_available(),
            "gpu": torch.cuda.get_device_name(0),
            "transformers": transformers.__version__,
            "transformers_source": str(Path(transformers.__file__).resolve()),
            "tensorflow": tf.__version__,
            "peft": metadata.version("peft"),
            "accelerate": metadata.version("accelerate"),
            "constants": {
                "action_horizon": NUM_ACTIONS_CHUNK,
                "action_dim": ACTION_DIM,
                "proprio_dim": PROPRIO_DIM,
            },
            "image_decode": "rgb8/bgr8 ok",
            "checkpoint": str(checkpoint),
        },
        ensure_ascii=False,
        indent=2,
    )
)
