"""Training API with inference-safe lazy imports."""

from __future__ import annotations

from typing import Any

__all__ = ["get_train_strategy", "Metrics", "VLAMetrics"]


def __getattr__(name: str) -> Any:
    if name == "get_train_strategy":
        from .materialize import get_train_strategy

        value = get_train_strategy
    elif name in {"Metrics", "VLAMetrics"}:
        from .metrics import Metrics, VLAMetrics

        value = {"Metrics": Metrics, "VLAMetrics": VLAMetrics}[name]
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value
