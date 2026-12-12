from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from voxkin.agent.goal_methods import S3_MINING_PICKAXES, _danger_now
from voxkin.agent.goals import inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, failure_reason
from voxkin.agent.step_spec import StepSpec


def failed_attempts(failures: Mapping[str, Any], method_key: str) -> int:
    try:
        return max(0, int(failures.get(method_key, 0) or 0))
    except (TypeError, ValueError):
        return 0


def finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False

def finite_position(value: Any) -> bool:
    return isinstance(value, dict) and all(finite_number(value.get(axis)) for axis in "xyz")


def relocation_emergency(state: dict[str, Any]) -> bool:
    try:
        health = float(state.get("health", 0))
        food = float(state.get("food", 0))
    except (TypeError, ValueError):
        return True
    return not math.isfinite(health) or not math.isfinite(food) or health <= 10 or food < 8 or _danger_now(state)


def can_climb_for_supply(state: dict, *, require_daylight: bool = True) -> bool:
    return ((not require_daylight or state.get("is_day") is True)
            and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"
            and not relocation_emergency(state)
            and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES))


def plan_surface_ascent(
    state: dict, route_key: str, target: dict | None, history: Sequence[dict], failures: Mapping[str, Any],
) -> tuple[StepSpec, str]:
    position = state["position"]
    start_y = math.floor(position["y"])
    args = {"rise": 6}
    target = target or (state.get("surface_access") or {}).get("exit")
    if finite_position(target) and target["y"] > position["y"]:
        args["rise"] = min(6, max(1, math.floor(target["y"]) - start_y))
        dx, dz = target["x"] - position["x"], target["z"] - position["z"]
        if max(abs(dx), abs(dz)) >= 1:
            args["direction"] = ("east" if dx > 0 else "west") if abs(dx) > abs(dz) else ("south" if dz > 0 else "north")
    key = f"{route_key}:ascent:{start_y}"
    if not any(inventory_count(state.get("inventory") or {}, item) for item in (*S3_MINING_PICKAXES, "wooden_pickaxe", "golden_pickaxe")):
        args.update(rise=min(2, args["rise"]), clear_by_hand=True)
        key += ":hand"
    for row in reversed(history):
        if not str(row.get("method_key") or "").startswith(f"{route_key}:ascent:") or failure_reason(row) != "no_safe_ascent":
            continue
        terminal = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
        stop = terminal.get("position")
        if (terminal.get("session_id") != state.get("session_id") or not finite_position(stop)
                or math.floor(stop["y"]) != start_y
                or math.dist([position[a] for a in "xyz"], [stop[a] for a in "xyz"]) >= 4):
            continue
        gap_key = f"{key}:fill_gaps"
        if inventory_count(state.get("inventory") or {}, "cobblestone") and not failed_attempts(failures, gap_key):
            args["fill_gaps"] = True
            key = gap_key
            break
        escape_args = {"min_distance": 8, "avoid_positions": [stop], "connected_route": True}
        if finite_position(target):
            escape_args["toward"] = target
        return (StepSpec("沿已连通的干地离开卡住的阶梯", "explore_mining_site", escape_args,
                         {"type": "surface_ascent_relocation", "min_distance": 8}, retries=1, timeout_s=120,
                         effect_class="replan"), f"{key}:dry_route")
    return (StepSpec("沿安全台阶分段返回地表", "strip_mine", args,
                     {"type": "min_height", "y": start_y + args["rise"]}, retries=1, timeout_s=160,
                     effect_class="replan"), key)
