from __future__ import annotations

from dataclasses import replace
import math

from voxkin.agent.goals import GOALS, dimension_id, hard_goal_budget_exhausted, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, _position
from voxkin.agent.runner import StepSpec


S2_DRY_BANK_RELOCATION = "s2_dirt_shoreline"
_DANGER_RADIUS = 8
_RELOCATION_DISTANCE = 12


def confirmed_s2_shoreline_preemption(action: dict) -> dict | None:
    args = action.get("arguments") or {}
    if (action.get("goal_id") != GOALS["S2"].goal_id or not action.get("action_id")
            or action.get("tool") != "mine_collect" or not isinstance(args, dict) or args.get("block") != "dirt"
            or action.get("status") != "preempted" or action.get("receipt_confirmed") is not True):
        return None
    data = action.get("result_data")
    if not isinstance(data, dict):
        return None
    safety, admission = data.get("safety_interruption"), data.get("admission")
    if (data.get("preempt_cause") != "safety_priority"
            or (isinstance(admission, dict) and admission.get("started") is False)
            or not isinstance(safety, dict) or safety.get("event") != "low_oxygen" or not safety.get("safety_action_id")):
        return None
    terminal = _fresh_terminal_observation(action, data)
    if (terminal is not None and type(terminal.get("revision")) is int and _position(terminal.get("position"))
            and dimension_id(terminal.get("dimension")) == "minecraft:overworld"
            and (terminal.get("surface_access") or {}).get("in_water") is True):
        return terminal
    return None


def _site(point: dict) -> str:
    return f"{math.floor(point['x'] / _DANGER_RADIUS)}:{math.floor(point['z'] / _DANGER_RADIUS)}"


def _near(point: dict, danger: dict) -> bool:
    return math.hypot(point["x"] - danger["x"], point["z"] - danger["z"]) < _DANGER_RADIUS


def _same_world(observation: dict, terminal: dict) -> bool:
    if observation.get("world_id") and terminal.get("world_id"):
        return observation["world_id"] == terminal["world_id"]
    return observation.get("session_id") == terminal.get("session_id")


def _recovery_was_started(history: list[dict], world: dict, feet: dict, kind: str) -> bool:
    for row in history:
        if not str(row.get("method_key") or "").startswith(f"s2:shoreline:{kind}:"):
            continue
        baseline = row.get("baseline_position")
        data = row.get("result_data") or {}
        admission = data.get("admission") or {}
        before = {"session_id": row.get("session_id"), "world_id": row.get("baseline_world_id")}
        if (admission.get("started") is not False and _same_world(world, before)
                and _position(baseline) and _near(feet, baseline)):
            return True
    return False


def plan_s2_dirt_shoreline(
    checkpoint: dict, world: dict, step: StepSpec, method_key: str,
) -> tuple[StepSpec | None, str] | None:
    """用已对账的低氧抢占改路线。None 表示沿用原策略；空动作表示等待安全世界观察。"""
    if (checkpoint.get("stage") != "S2" or step.tool != "mine_collect" or step.arguments.get("block") != "dirt"
            or dimension_id(world.get("dimension")) != "minecraft:overworld"
            or inventory_count(world.get("inventory") or {}, "bed") < 1):
        return None
    used = (checkpoint.get("counters") or {}).get("actions", 0)
    monitor, budget = checkpoint.get("autonomy") or {}, checkpoint.get("budget") or {}
    hard_limit = budget.get("hard_actions") if monitor or budget.get("mode") == "adaptive" else budget.get("max_actions")
    if hard_goal_budget_exhausted(checkpoint) or (type(hard_limit) is int and max(used, monitor.get("dispatches", 0)) >= hard_limit):
        return None  # 硬预算和终态由 GoalRuntime 处理。

    history = checkpoint.get("action_history") or []
    terminal_observations = [terminal for row in history if (terminal := confirmed_s2_shoreline_preemption(row))
                             and _same_world(world, terminal)]
    if not terminal_observations:
        return None
    executor, feet = world.get("executor") or {}, world.get("position")
    if (checkpoint.get("pending_action") or world.get("ready") is not True or world.get("alive") is not True
            or not world.get("session_id") or type(world.get("revision")) is not int or not _position(feet)
            or executor.get("safety_active") is not False or executor.get("safety_handoff_pending") is not False
            or "active_action_id" not in executor or executor["active_action_id"]
            or any(world["revision"] <= terminal["revision"] for terminal in terminal_observations
                   if world["session_id"] == terminal["session_id"])):
        return None, "低氧抢占后等待安全交还、原动作对账和更新的世界观察"

    avoid = list(step.arguments.get("avoid_positions") or [])
    dangers = [terminal["position"] for terminal in terminal_observations]
    for point in dangers:
        if point not in avoid:
            avoid.append(point)
    access = world.get("surface_access") or {}
    near = [point for point in dangers if _near(feet, point)]
    if access.get("in_water") is not True and not near:
        return replace(step, arguments={**step.arguments, "avoid_positions": avoid}), method_key

    region = _site(near[0] if near else feet)
    if access.get("in_water") is True:
        if _recovery_was_started(history, world, feet, "bank"):
            return None, "本岸靠岸动作已执行，等待位置或干地证据变化"
        open_water = access.get("open_water") is True
        args = {"shallow_exit": True, "radius": 16, "timeout": 35} if open_water else {"shallow_exit": False}
        event = "connected_bank_reached" if open_water else "dry_bank_reached"
        return (
            StepSpec("先确认安全靠岸，再继续原庇护所目标", "swim_out", args,
                     {"type": "result_event", "event": event, "site": S2_DRY_BANK_RELOCATION},
                     retries=0, timeout_s=55, effect_class="replan"),
            f"s2:shoreline:bank:{region}",
        )
    if (access.get("dry_footing") is not True or world.get("on_fire") is True
            or world.get("overworld_mining_hostiles") != []):
        return None, "等到确认干地站位及近处警戒区清空，再安全换取土点"
    if _recovery_was_started(history, world, feet, "relocate"):
        return None, "本岸干地换位已尝试，等待不同实际站位或新的安全证据"

    return (
        StepSpec("离开低氧取土点，沿连通干路找新的取土位置", "explore_mining_site",
                 {"min_distance": _RELOCATION_DISTANCE, "avoid_positions": avoid, "connected_route": True,
                  "surface_route": True, "search_surface_bank": False},
                 {"type": "s2_threat_relocation", "min_distance": _RELOCATION_DISTANCE, "site": S2_DRY_BANK_RELOCATION},
                 retries=0, timeout_s=110, effect_class="replan"),
        f"s2:shoreline:relocate:{region}",
    )
