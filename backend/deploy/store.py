"""Secure, atomic persistence for recipes and reusable deployment configs."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from compat import replace_file
from private_paths import private_directory, private_file

from .recipe import DeploymentRecipe, ModelConfig, RobotConfig, parse_deployment_config, parse_recipe


SAFE_DEPLOYMENT_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


def save_private_json(path: Path, payload: dict[str, Any]) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            private_file(Path(temporary))
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(Path(temporary), path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _saved_paths(root: Path) -> list[Path]:
    """Order by last update, allowing concurrent deletion from the workbench."""
    modified = {}
    for path in root.glob("*.json"):
        try:
            modified[path] = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
    return sorted(modified, key=modified.__getitem__, reverse=True)


class RecipeStore:
    def __init__(self, root: Path):
        self.root = root.absolute()
        private_directory(self.root)

    def _path(self, deployment_id: str) -> Path:
        if not SAFE_DEPLOYMENT_ID.fullmatch(deployment_id):
            raise ValueError("deployment_id 非法")
        return self.root / f"{deployment_id}.json"

    def save(self, raw: dict[str, Any]) -> dict[str, Any]:
        recipe = parse_recipe(raw)
        save_private_json(self._path(recipe.deployment_id), recipe.model_dump(mode="json"))
        return self._describe(recipe)

    def get(self, deployment_id: str) -> dict[str, Any]:
        path = self._path(deployment_id)
        if not path.is_file():
            raise KeyError(f"部署 Recipe 不存在：{deployment_id}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        return parse_recipe(raw).model_dump(mode="json")

    def list(self) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for path in _saved_paths(self.root):
            try:
                raw = json.loads(self._path(path.stem).read_text(encoding="utf-8"))
                values.append(self.describe(raw))
            except FileNotFoundError:
                continue
            except Exception as error:  # noqa: BLE001
                values.append({
                    "deploymentId": path.stem,
                    "name": path.stem,
                    "version": 2,
                    "valid": False,
                    "error": str(error),
                })
        return values

    def delete(self, deployment_id: str) -> bool:
        path = self._path(deployment_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    @staticmethod
    def describe(raw: dict[str, Any]) -> dict[str, Any]:
        return RecipeStore._describe(parse_recipe(raw))

    @staticmethod
    def _describe(recipe: DeploymentRecipe) -> dict[str, Any]:
        auth = {
            name: {
                "connection": host.connection,
                "type": host.auth.type if host.auth else None,
                "configured": bool(
                    host.auth
                    and (host.auth.identity_file or host.auth.password or host.auth.environment_variable)
                ),
            }
            for name, host in recipe.hosts.items()
        }
        return {
            "deploymentId": recipe.deployment_id,
            "name": recipe.name,
            "version": 2,
            "modelHost": recipe.model.host,
            "robotHost": recipe.robot.host,
            "defaultMode": recipe.runtime.default_mode,
            "auth": auth,
            "valid": True,
        }


class DeploymentConfigStore:
    """Private persistence for independently reusable robot/model configs."""

    def __init__(self, root: Path, kind: str, discovery_roots: list[Path] | None = None):
        if kind not in {"robot", "model"}:
            raise ValueError("部署配置类型必须是 robot 或 model")
        self.kind = kind
        self.root = (root / kind).absolute()
        private_directory(self.root)
        self.discovery_roots = [path.resolve() for path in (discovery_roots or [])]

    def _path(self, config_id: str) -> Path:
        if not SAFE_DEPLOYMENT_ID.fullmatch(config_id):
            raise ValueError("config_id 非法")
        return self.root / f"{config_id}.json"

    def _parse(self, raw: dict[str, Any]) -> RobotConfig | ModelConfig:
        value = parse_deployment_config(raw)
        if value.kind != self.kind:
            raise ValueError(f"此存储仅接受 {self.kind} 配置")
        return value

    def save(self, raw: dict[str, Any]) -> dict[str, Any]:
        value = self._parse(raw)
        save_private_json(self._path(value.config_id), value.model_dump(mode="json"))
        return self._describe(value)

    def get(self, config_id: str) -> dict[str, Any]:
        path = self._path(config_id)
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            return self._parse(raw).model_dump(mode="json")
        return self.get_discovered(config_id)

    def get_discovered(self, config_id: str) -> dict[str, Any]:
        """Return a config discovered from an explicit project config root."""
        if not SAFE_DEPLOYMENT_ID.fullmatch(config_id):
            raise ValueError("config_id 非法")
        value = next(self._discover(config_id), None)
        if value is None:
            raise KeyError(f"{self.kind} 配置不存在：{config_id}")
        return value.model_dump(mode="json")

    def _discover(self, config_id: str | None = None) -> Iterator[RobotConfig | ModelConfig]:
        """Yield the first valid definition of each ID in discovery order."""
        seen: set[str] = set()
        for root in self.discovery_roots:
            for path in sorted(root.glob("*.json")):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict) or raw.get("kind") != self.kind:
                        continue
                    candidate = raw.get("config_id")
                    if candidate in seen or (config_id is not None and candidate != config_id):
                        continue
                    value = self._parse(raw)
                except Exception:
                    continue
                seen.add(value.config_id)
                yield value

    def list(self) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        saved_ids: set[str] = set()
        for path in _saved_paths(self.root):
            try:
                raw = json.loads(self._path(path.stem).read_text(encoding="utf-8"))
                described = self.describe(raw)
                described["source"] = "saved"
                values.append(described)
                saved_ids.add(described["configId"])
            except FileNotFoundError:
                continue
            except Exception as error:  # noqa: BLE001
                values.append({
                    "configId": path.stem,
                    "name": path.stem,
                    "kind": self.kind,
                    "version": 1,
                    "valid": False,
                    "error": str(error),
                    "source": "saved",
                })
        values.extend(item for item in self.list_discovered() if item["configId"] not in saved_ids)
        return values

    def list_discovered(self) -> list[dict[str, Any]]:
        """List only configs found in explicit project config roots."""
        return [{**self._describe(value), "source": "project"} for value in self._discover()]

    def delete(self, config_id: str) -> bool:
        path = self._path(config_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    def describe(self, raw: dict[str, Any]) -> dict[str, Any]:
        return self._describe(self._parse(raw))

    @staticmethod
    def _describe(value: RobotConfig | ModelConfig) -> dict[str, Any]:
        return {
            "configId": value.config_id,
            "name": value.name,
            "kind": value.kind,
            "version": value.version,
            "host": (
                "Embodit local · " if value.host.connection == "local" else ""
            ) + f"{value.host.user}@{value.host.address}:{value.host.port}",
            "valid": True,
        }
