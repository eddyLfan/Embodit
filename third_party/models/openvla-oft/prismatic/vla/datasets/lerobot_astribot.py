"""Astribot LeRobot v2.1 dataset for OpenVLA-OFT fine-tuning.

Reads local LeRobot v2.1 parquet (images stored as JPEG bytes, not mp4).
Yields the same keys as `RLDSBatchTransform` so `finetune.py` collators work.
"""

from __future__ import annotations

import io
import json
import random
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple, Type

import numpy as np
import pandas as pd
import torch
from PIL import Image
from torch.utils.data import IterableDataset
from transformers import PreTrainedTokenizerBase
from torchvision.transforms import ColorJitter, RandomResizedCrop

from prismatic.models.backbones.llm.prompting import PromptBuilder
from prismatic.models.backbones.vision import ImageTransform
from prismatic.vla.action_tokenizer import ActionTokenizer
from prismatic.vla.constants import (
    ACTION_DIM,
    IGNORE_INDEX,
    NUM_ACTIONS_CHUNK,
    PROPRIO_DIM,
)

CAMERA_KEYS = ("image", "wrist_image", "right_wrist_image")
NUMERIC_COLUMNS = ["state", "actions", "episode_index", "frame_index", "task_index"]


def _resolve_dataset_dir(data_root_dir: Path, dataset_name: str) -> Path:
    candidates = [
        Path(data_root_dir) / dataset_name,
        Path(data_root_dir) / "astribot" / dataset_name.split("/")[-1],
        Path(data_root_dir) / dataset_name.split("/")[-1],
    ]
    for path in candidates:
        if (path / "meta" / "info.json").exists():
            return path
    raise FileNotFoundError(
        f"Could not find LeRobot v2.1 dataset '{dataset_name}' under {data_root_dir}. Tried: {candidates}"
    )


def _decode_image(value: Any) -> Image.Image:
    if isinstance(value, dict) and value.get("bytes") is not None:
        return Image.open(io.BytesIO(value["bytes"])).convert("RGB")
    if isinstance(value, Image.Image):
        return value.convert("RGB")
    if isinstance(value, np.ndarray):
        return Image.fromarray(value.astype(np.uint8)).convert("RGB")
    raise TypeError(f"Unsupported image payload type: {type(value)}")


def _bounds_normalize(x: np.ndarray, low: np.ndarray, high: np.ndarray, mask: np.ndarray) -> np.ndarray:
    denom = np.where(mask, np.maximum(high - low, 1e-6), 1.0)
    y = np.clip(2.0 * (x - low) / denom - 1.0, -1.0, 1.0)
    return np.where(mask, y, np.zeros_like(y)).astype(np.float32)


def _stack_vector_column(series: pd.Series, dim: int) -> np.ndarray:
    arr = np.stack(series.to_numpy())
    arr = np.asarray(arr, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(-1, dim)
    return arr


class AstribotLeRobotDataset(IterableDataset):
    """Infinite iterable over Astribot single-task LeRobot v2.1 episodes."""

    def __init__(
        self,
        data_root_dir: Path,
        dataset_name: str,
        action_tokenizer: ActionTokenizer,
        base_tokenizer: PreTrainedTokenizerBase,
        image_transform: ImageTransform,
        prompt_builder_fn: Type[PromptBuilder],
        resize_resolution: Tuple[int, int],
        image_aug: bool = True,
        use_wrist_image: bool = True,
        use_proprio: bool = True,
        episode_cache_size: int = 2,
        train: bool = True,
    ) -> None:
        self.dataset_name = dataset_name.split("/")[-1]
        self.dataset_dir = _resolve_dataset_dir(Path(data_root_dir), dataset_name)
        self.action_tokenizer = action_tokenizer
        self.base_tokenizer = base_tokenizer
        self.image_transform = image_transform
        self.prompt_builder_fn = prompt_builder_fn
        self.resize_resolution = resize_resolution
        self.image_aug = image_aug and train
        self.use_wrist_image = use_wrist_image
        self.use_proprio = use_proprio
        self.episode_cache_size = episode_cache_size

        with open(self.dataset_dir / "meta" / "info.json", "r") as f:
            self.info = json.load(f)
        self.chunks_size = int(self.info.get("chunks_size", 1000))
        self.data_path_template = self.info.get(
            "data_path", "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet"
        )

        self.tasks = self._load_tasks()
        self.states, self.actions, self.episode_indices, self.task_indices, self.episode_bounds = self._load_numeric()
        self.dataset_statistics = self._build_dataset_statistics()

        action_stats = self.dataset_statistics[self.dataset_name]["action"]
        proprio_stats = self.dataset_statistics[self.dataset_name]["proprio"]
        self.action_low = np.asarray(action_stats["min"], dtype=np.float32)
        self.action_high = np.asarray(action_stats["max"], dtype=np.float32)
        self.action_mask = np.asarray(action_stats["mask"], dtype=bool)
        self.proprio_low = np.asarray(proprio_stats["min"], dtype=np.float32)
        self.proprio_high = np.asarray(proprio_stats["max"], dtype=np.float32)
        self.proprio_mask = np.asarray(proprio_stats["mask"], dtype=bool)

        self._episode_cache: OrderedDict[int, pd.DataFrame] = OrderedDict()
        crop_size = int(resize_resolution[0])
        self._crop = RandomResizedCrop(crop_size, scale=(0.9, 0.9), ratio=(1.0, 1.0))
        self._jitter = ColorJitter(brightness=0.2, contrast=0.2, saturation=0.2, hue=0.05)

    def _load_tasks(self) -> List[str]:
        tasks_path = self.dataset_dir / "meta" / "tasks.jsonl"
        tasks: List[str] = []
        with open(tasks_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                idx = int(rec.get("task_index", len(tasks)))
                while len(tasks) <= idx:
                    tasks.append("")
                tasks[idx] = rec["task"]
        if not tasks:
            raise ValueError(f"No tasks found in {tasks_path}")
        return tasks

    def _episode_parquet_path(self, episode_index: int) -> Path:
        chunk = episode_index // self.chunks_size
        return self.dataset_dir / self.data_path_template.format(
            episode_chunk=chunk, episode_index=episode_index
        )

    def _load_numeric(
        self,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, Dict[int, Tuple[int, int]]]:
        parquet_files = sorted((self.dataset_dir / "data").glob("chunk-*/episode_*.parquet"))
        if not parquet_files:
            raise FileNotFoundError(f"No parquet files under {self.dataset_dir / 'data'}")

        states, actions, episode_indices, task_indices = [], [], [], []
        for path in parquet_files:
            df = pd.read_parquet(path, columns=NUMERIC_COLUMNS, engine="pyarrow")
            states.append(_stack_vector_column(df["state"], PROPRIO_DIM))
            actions.append(_stack_vector_column(df["actions"], ACTION_DIM))
            episode_indices.append(df["episode_index"].to_numpy(dtype=np.int64))
            task_indices.append(df["task_index"].to_numpy(dtype=np.int64))

        states_arr = np.concatenate(states, axis=0)
        actions_arr = np.concatenate(actions, axis=0)
        episode_arr = np.concatenate(episode_indices, axis=0)
        task_arr = np.concatenate(task_indices, axis=0)

        bounds: Dict[int, Tuple[int, int]] = {}
        start = 0
        for i in range(1, len(episode_arr) + 1):
            if i == len(episode_arr) or episode_arr[i] != episode_arr[start]:
                bounds[int(episode_arr[start])] = (start, i)
                start = i
        return states_arr, actions_arr, episode_arr, task_arr, bounds

    def _build_dataset_statistics(self) -> Dict[str, Any]:
        def _from_array(arr: np.ndarray) -> Dict[str, Any]:
            low = arr.min(axis=0).astype(np.float32)
            high = arr.max(axis=0).astype(np.float32)
            mean = arr.mean(axis=0).astype(np.float32)
            std = arr.std(axis=0).astype(np.float32)
            mask = (high - low) > 1e-6
            return {
                "min": low,
                "max": high,
                "mean": mean,
                "std": std,
                "q01": np.quantile(arr, 0.01, axis=0).astype(np.float32),
                "q99": np.quantile(arr, 0.99, axis=0).astype(np.float32),
                "mask": mask,
            }

        return {
            self.dataset_name: {
                "action": _from_array(self.actions),
                "proprio": _from_array(self.states),
                "num_transitions": int(len(self.actions)),
                "num_trajectories": int(len(self.episode_bounds)),
            }
        }

    def __len__(self) -> int:
        return int(len(self.actions))

    def _get_episode_images(self, episode_index: int) -> pd.DataFrame:
        if episode_index in self._episode_cache:
            self._episode_cache.move_to_end(episode_index)
            return self._episode_cache[episode_index]
        path = self._episode_parquet_path(episode_index)
        df = pd.read_parquet(path, columns=list(CAMERA_KEYS), engine="pyarrow")
        self._episode_cache[episode_index] = df
        while len(self._episode_cache) > self.episode_cache_size:
            self._episode_cache.popitem(last=False)
        return df

    def _augment_image(self, image: Image.Image) -> Image.Image:
        if not self.image_aug:
            return image.resize(self.resize_resolution, Image.BICUBIC)
        image = self._crop(image)
        image = self._jitter(image)
        return image

    def _make_example(self, global_idx: int) -> Dict[str, Any]:
        episode_index = int(self.episode_indices[global_idx])
        ep_start, ep_end = self.episode_bounds[episode_index]
        local_idx = global_idx - ep_start

        chunk = np.empty((NUM_ACTIONS_CHUNK, ACTION_DIM), dtype=np.float32)
        for t in range(NUM_ACTIONS_CHUNK):
            src = min(global_idx + t, ep_end - 1)
            chunk[t] = self.actions[src]
        chunk = _bounds_normalize(chunk, self.action_low, self.action_high, self.action_mask)

        proprio = _bounds_normalize(
            self.states[global_idx], self.proprio_low, self.proprio_high, self.proprio_mask
        )

        images_df = self._get_episode_images(episode_index)
        primary = self._augment_image(_decode_image(images_df["image"].iloc[local_idx]))
        left_wrist = self._augment_image(_decode_image(images_df["wrist_image"].iloc[local_idx]))
        right_wrist = self._augment_image(_decode_image(images_df["right_wrist_image"].iloc[local_idx]))

        lang = self.tasks[int(self.task_indices[global_idx])].lower()
        future_actions_string = "".join(self.action_tokenizer(chunk[1:]))
        current_action_string = self.action_tokenizer(chunk[0])
        action_chunk_string = current_action_string + future_actions_string
        action_chunk_len = len(action_chunk_string)

        prompt_builder = self.prompt_builder_fn("openvla")
        conversation = [
            {"from": "human", "value": f"What action should the robot take to {lang}?"},
            {"from": "gpt", "value": action_chunk_string},
        ]
        for turn in conversation:
            prompt_builder.add_turn(turn["from"], turn["value"])

        input_ids = self.base_tokenizer(prompt_builder.get_prompt(), add_special_tokens=True).input_ids
        labels = list(input_ids)
        input_ids_t, labels_t = torch.tensor(input_ids), torch.tensor(labels)
        labels_t[: -(action_chunk_len + 1)] = IGNORE_INDEX

        pixel_values = self.image_transform(primary)
        return_dict: Dict[str, Any] = dict(
            pixel_values=pixel_values,
            input_ids=input_ids_t,
            labels=labels_t,
            dataset_name=self.dataset_name,
            actions=chunk,
        )
        if self.use_wrist_image:
            wrist_pixels = torch.cat(
                [self.image_transform(left_wrist), self.image_transform(right_wrist)], dim=0
            )
            return_dict["pixel_values_wrist"] = wrist_pixels
        if self.use_proprio:
            return_dict["proprio"] = proprio
        return return_dict

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        worker = torch.utils.data.get_worker_info()
        seed = 0 if worker is None else worker.seed
        rng = random.Random(seed)
        n = len(self.actions)
        while True:
            yield self._make_example(rng.randrange(n))
