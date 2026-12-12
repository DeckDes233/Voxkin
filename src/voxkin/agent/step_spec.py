from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StepSpec:
    description: str
    tool: str
    arguments: dict[str, Any]
    verify: dict[str, Any]
    retries: int = 1
    timeout_s: float = 60.0
    effect_class: str = "reconcile"
