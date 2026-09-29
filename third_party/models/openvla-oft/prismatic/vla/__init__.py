"""VLA training API with inference-safe lazy imports."""

from __future__ import annotations

from typing import Any

__all__ = ["get_vla_dataset_and_collator"]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from .materialize import get_vla_dataset_and_collator

    globals()[name] = get_vla_dataset_and_collator
    return get_vla_dataset_and_collator
