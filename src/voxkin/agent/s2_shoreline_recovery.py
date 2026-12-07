from __future__ import annotations

from dataclasses import replace
import math

from voxkin.agent.goals import GOALS, dimension_id, hard_goal_budget_exhausted, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, _position
from voxkin.agent.runner import StepSpec


S2_DRY_BANK_RELOCATION = "s2_dirt_shoreline"
_DANGER_RADIUS = 8
_RELOCATION_DISTANCE = 12
_TERRAIN_EVIDENCE = "shoreline_terrain"
# 同岸只有一次初次尝试和一次由地形变化触发的重查。
_MAX_NEARBY_ATTEMPTS = 2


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


def _terrain_evidence(world: dict, feet: dict) -> dict:
    access = world.get("surface_access") or {}
    evidence: dict = {"foot_cell": {axis: math.floor(feet[axis]) for axis in "xyz"}}
    if access.get("dry_footing") is True and type(access.get("sky_light")) is int and access["sky_light"] >= 12:
        evidence["connected_land"] = access.get("connected_land") is True
    if access.get("in_water") is True and type(access.get("open_water")) is bool:
        evidence["open_water"] = access["open_water"]
    exit_point = access.get("exit")
    if (_position(exit_point) and 0 < exit_point["y"] - feet["y"] <= 24
            and math.hypot(exit_point["x"] - feet["x"], exit_point["z"] - feet["z"]) <= 12):
        evidence["exit"] = {axis: math.floor(exit_point[axis]) for axis in "xyz"}
    elif "exit" in access and exit_point is None:
        evidence["exit"] = None
    return evidence


def _legacy_site_near(key: str, feet: dict) -> bool:
    # 旧版游泳回执可能只有方法里的区块，无原脚位。以整个旧区域为保守边界。
    try:
        x, z = (int(value) * _DANGER_RADIUS for value in key.split(":")[3:5])
    except ValueError:
        return False
    return math.hypot(max(x - feet["x"], feet["x"] - x - _DANGER_RADIUS, 0),
                      max(z - feet["z"], feet["z"] - z - _DANGER_RADIUS, 0)) < _DANGER_RADIUS


def _can_try_recovery(history: list[dict], world: dict, feet: dict, kind: str, current: dict) -> bool:
    attempts = []
    for row in history:
        key = str(row.get("method_key") or "")
        if not key.startswith(f"s2:shoreline:{kind}:"):
            continue
        before_world = row.get("baseline_world_id")
        if before_world and world.get("world_id") and before_world != world["world_id"]:
            continue
        data = row.get("result_data") or {}
        if (data.get("admission") or {}).get("started") is False:
            continue
        previous = (row.get("expected_condition") or {}).get(_TERRAIN_EVIDENCE) or {}
        baseline = row.get("baseline_position") or previous.get("foot_cell")
        if not (_near(feet, baseline) if _position(baseline) else _legacy_site_near(key, feet)):
            continue
        terminal = _fresh_terminal_observation(row, data) if row.get("receipt_confirmed") is True else None
        revision = terminal["revision"] if terminal else row.get("revision")
        if (row.get("session_id") == world.get("session_id") and type(revision) is int
                and world["revision"] <= revision):
            return False
        if not previous and terminal and _position(terminal.get("position")) and _same_world(world, terminal):
            previous = _terrain_evidence(terminal, terminal["position"])
        attempts.append(previous)
    if not attempts:
        return True
    if len(attempts) >= _MAX_NEARBY_ATTEMPTS:
        return False
    previous = attempts[0]
    if previous.get("foot_cell") != current["foot_cell"]:
        return False
    # 只认可同一个脚格观察到的更好连接、开放水面或不同的已观察出口。
    connection = "connected_land" if kind == "relocate" else "open_water"
    return (previous.get(connection) is False and current.get(connection) is True
            or ("exit" in previous and current.get("exit") is not None and previous["exit"] != current["exit"]))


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
    terrain = _terrain_evidence(world, feet)
    if access.get("in_water") is True:
        if not _can_try_recovery(history, world, feet, "bank", terrain):
            return None, "本岸靠岸动作已执行，等待位置或干地证据变化"
        open_water = access.get("open_water") is True
        args = {"shallow_exit": True, "radius": 16, "timeout": 35} if open_water else {"shallow_exit": False}
        event = "connected_bank_reached" if open_water else "dry_bank_reached"
        return (
            StepSpec("先确认安全靠岸，再继续原庇护所目标", "swim_out", args,
                     {"type": "result_event", "event": event, "site": S2_DRY_BANK_RELOCATION, _TERRAIN_EVIDENCE: terrain},
                     retries=0, timeout_s=55, effect_class="replan"),
            f"s2:shoreline:bank:{region}",
        )
    if (access.get("dry_footing") is not True or world.get("on_fire") is True
            or world.get("overworld_mining_hostiles") != []):
        return None, "等到确认干地站位及近处警戒区清空，再安全换取土点"
    if not _can_try_recovery(history, world, feet, "relocate", terrain):
        return None, "本岸干地换位已尝试，等待不同实际站位或新的安全证据"

    return (
        StepSpec("离开低氧取土点，沿连通干路找新的取土位置", "explore_mining_site",
                 {"min_distance": _RELOCATION_DISTANCE, "avoid_positions": avoid, "connected_route": True,
                  "surface_route": True, "search_surface_bank": False},
                 {"type": "s2_threat_relocation", "min_distance": _RELOCATION_DISTANCE, "site": S2_DRY_BANK_RELOCATION,
                  _TERRAIN_EVIDENCE: terrain},
                 retries=0, timeout_s=110, effect_class="replan"),
        f"s2:shoreline:relocate:{region}",
    )
