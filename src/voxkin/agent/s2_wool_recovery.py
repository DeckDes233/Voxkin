from __future__ import annotations

import math
from dataclasses import dataclass, replace

from voxkin.agent.goal_methods import FOOD_ITEMS, _danger_now, _hunt_closing, _is_day, early_planks
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, s2_wool_search_receipt, s2_wool_survey_positions
from voxkin.agent.runner import StepSpec
from voxkin.bridge.protocol import safety_holds_executor

LOCAL_RADIUS = 2.0
REPEATED_MISSES = 2
PROVISION_TOOLS = {"observed_exit": "goto", "planks": "craft", "food": "hunt_animal", "dry_relocation": "explore_mining_site"}


@dataclass(frozen=True)
class WoolRecovery:
    step: StepSpec | None = None
    method_key: str = ""
    wait_reason: str = ""


def _position(value: object) -> dict[str, float] | None:
    if not isinstance(value, dict) or not all(type(value.get(axis)) in (float, int)
                                              and math.isfinite(value[axis]) for axis in "xyz"):
        return None
    return {axis: value[axis] for axis in "xyz"}


def _distance(left: dict, right: dict) -> float:
    return math.dist(tuple(left[axis] for axis in "xyz"), tuple(right[axis] for axis in "xyz"))


def _scope(world: dict) -> dict[str, str]:
    session = world.get("session_id") or ""
    world_id = world.get("world_id")
    if isinstance(world_id, str) and world_id.strip() and world_id != session:
        return {"world_id": world_id, "session_id": session}
    return {"session_id": session}


def _same_world(left: dict, right: dict) -> bool:
    a, b = _scope(left), _scope(right)
    if a.get("world_id") and b.get("world_id"):
        return a["world_id"] == b["world_id"]
    return bool(a["session_id"] and a["session_id"] == b["session_id"])


def _wool_stock(world: dict) -> dict[str, int]:
    inventory = world.get("inventory") or {}
    return {item: count for item, count in inventory.items()
            if item.endswith("_wool") and type(count) is int and count > 0}


def _terminal(row: dict) -> dict | None:
    data = row.get("result_data") or {}
    # 旧账本在动作历史中单独保存终态快照；仍用原动作版本和会话核验。
    return _fresh_terminal_observation(row, {"observation": data.get("observation") or row.get("terminal_observation")})


def _stalled_origin(world: dict, history: list[dict], step: StepSpec) -> dict | None:
    feet = _position(world.get("position"))
    if feet is None or not _scope(world)["session_id"] or not isinstance(world.get("inventory"), dict):
        return None
    current_stock = _wool_stock(world)
    matches: list[dict] = []
    seen: set[str] = set()
    revision = world.get("revision")
    search_tool = step.tool
    for row in reversed(history):
        if row.get("tool") != search_tool or (search_tool == "hunt_material"
                and (row.get("arguments") or {}).get("item") != "wool"):
            continue
        action_id, data = row.get("action_id"), row.get("result_data") or {}
        if (not action_id or action_id in seen or row.get("receipt_confirmed") is not True
                or data.get("started") is False or (data.get("admission") or {}).get("started") is False):
            continue
        seen.add(action_id)
        end = _terminal(row)
        baseline = {"session_id": row.get("session_id"), "world_id": row.get("baseline_world_id")}
        if (end is None or not _same_world(world, end) or not _same_world(baseline, end)
                or (row.get("dimension") is not None and dimension_id(row["dimension"]) != "minecraft:overworld")
                or dimension_id(end.get("dimension")) != "minecraft:overworld"):
            continue
        stop = _position(end.get("position"))
        start = _position(row.get("baseline_position"))
        if (row.get("status") not in {"partial", "failed", "blocked"} or end.get("alive") is not True
                or type(revision) is not int or type(end.get("revision")) is not int
                or (world.get("session_id") == end.get("session_id") and end["revision"] > revision)
                or stop is None or start is None or _distance(stop, feet) > LOCAL_RADIUS
                or _distance(start, feet) > LOCAL_RADIUS or not isinstance(end.get("inventory"), dict)
                or _wool_stock(end) != current_stock):
            break
        if search_tool == "hunt_material":
            local_survey = s2_wool_search_receipt(row, data, end)
            already_checked = [_position(site) for site in ((row.get("arguments") or {}).get("surveyed_positions") or [])]
            if any(_distance(site, feet) > LOCAL_RADIUS
                   and not any(prior is not None and _distance(site, prior) <= LOCAL_RADIUS for prior in already_checked)
                   for site in local_survey):
                break
        matches.append(stop)
        # 三份独立终态快照的相邻库存相同，才知道中间两次没有补齐任何颜色。
        if len(matches) > REPEATED_MISSES:
            return matches[0]
    return None


def _has_attempt(history: list[dict], scope: dict, feet: dict, kind: str, target: dict | None) -> bool:
    for row in reversed(history):
        marker = (row.get("expected_condition") or {}).get("s2_wool_recovery")
        if not isinstance(marker, dict) or marker.get("kind") != kind or row.get("status") == "rejected_before_start":
            continue
        origin = _position(marker.get("origin"))
        previous = _position(marker.get("target"))
        if (origin is not None and _distance(origin, feet) <= LOCAL_RADIUS and _same_world(scope, marker)
                and (target is None or previous is None or _distance(previous, target) <= 1)):
            return True
    return False


def relevant_stalled_wool_review(world: dict, checkpoint: dict, monitor: dict) -> bool:
    failed_tool, failed_id = monitor.get("failed_tool"), monitor.get("failed_action_id")
    if failed_tool in {"hunt_material", "shear_sheep"}:
        return True
    if not failed_id:
        return False
    row = next((entry for entry in reversed(checkpoint.get("action_history") or [])
                if entry.get("action_id") == failed_id), {})
    marker = (row.get("expected_condition") or {}).get("s2_wool_recovery")
    if (not isinstance(marker, dict) or PROVISION_TOOLS.get(marker.get("kind")) != failed_tool
            or row.get("tool") != failed_tool or row.get("goal_id") != checkpoint["goal_id"]
            or row.get("status") not in {"partial", "failed", "blocked"} or row.get("receipt_confirmed") is not True):
        return False
    data = row.get("result_data") or {}
    terminal = _terminal(row)
    origin, feet = _position(marker.get("origin")), _position(world.get("position"))
    settled = _position(terminal.get("position")) if terminal is not None else None
    return bool(
        terminal is not None and terminal.get("alive") is True
        and data.get("started") is not False and (data.get("admission") or {}).get("started") is not False
        and _same_world(world, marker) and _same_world(world, terminal) and _same_world(marker, terminal)
        and dimension_id(world.get("dimension")) == dimension_id(terminal.get("dimension")) == "minecraft:overworld"
        and (world.get("session_id") != terminal.get("session_id")
             or type(world.get("revision")) is int and type(terminal.get("revision")) is int
             and terminal["revision"] <= world["revision"])
        and origin is not None and feet is not None and settled is not None
        and _distance(origin, feet) <= LOCAL_RADIUS and _distance(settled, feet) <= LOCAL_RADIUS
    )


def choose_stalled_wool_recovery(world: dict, checkpoint: dict, wool_step: StepSpec | None) -> WoolRecovery | None:
    if (wool_step is None or (wool_step.tool != "shear_sheep" and
            (wool_step.tool != "hunt_material" or wool_step.arguments.get("item") != "wool"))
            or dimension_id(world.get("dimension")) != "minecraft:overworld"):
        return None
    history = checkpoint.get("action_history") or []
    origin = _stalled_origin(world, history, wool_step)
    if origin is None:
        return None

    access = world.get("surface_access") or {}
    if safety_holds_executor(world) or (world.get("executor") or {}).get("active_action_id") or access.get("in_water"):
        return None
    wait = WoolRecovery(wait_reason="同一带反复找羊无新增羊毛，等待新落脚点或可用补给")
    health, food = world.get("health"), world.get("food")
    if (world.get("ready") is not True or world.get("alive") is not True or _is_day(world) is not True
            or type(health) not in (int, float) or not 10 < health <= 20
            or type(food) not in (int, float) or not 8 <= food <= 20
            or _danger_now(world) or world.get("on_fire") is True or world.get("weather") == "thunder"
            or world.get("overworld_search_hostiles") != []
            or not (access.get("dry_footing") is True or access.get("covered_footing") is True)):
        return wait

    scope = _scope(world)
    region = int(checkpoint.get("s2_wool_search_region", 0))
    local_key = ",".join(str(math.floor(origin[axis] / 4)) for axis in "xyz")
    counters = checkpoint.get("counters") or {}
    failed = counters.get("method_failures") or {}

    def plan(step: StepSpec, kind: str, key: str, *, target: dict | None = None) -> WoolRecovery | None:
        if failed.get(key) or _has_attempt(history, scope, origin, kind, target):
            return None
        marker = {**scope, "origin": origin, "kind": kind}
        if target is not None:
            marker["target"] = target
        return WoolRecovery(replace(step, verify={**step.verify, "s2_wool_recovery": marker}, retries=0), key)

    exit_point = _position(access.get("exit"))
    if (exit_point is not None and access.get("connected_land") is not True
            and 2 <= exit_point["y"] - origin["y"] <= 12 and _distance(origin, exit_point) <= 16):
        step = StepSpec("从停滞的找羊点沿实测干地出口回到地面", "goto", {**exit_point, "dry_only": True},
                        {"type": "position", "target": exit_point, "radius": 2, "dimension": "overworld"},
                        timeout_s=45, effect_class="replan")
        exit_key = ",".join(str(math.floor(exit_point[axis])) for axis in "xyz")
        if decision := plan(step, "observed_exit", f"s2:animal_surface:stalled:{local_key}:exit:{exit_key}", target=exit_point):
            return decision

    inventory = world.get("inventory") or {}
    planks = early_planks(inventory, 3, "床")
    if planks is not None and planks.tool == "craft":
        key = f"s2:wool_prepare:planks:{planks.arguments['item']}:{local_key}"
        if decision := plan(planks, "planks", key):
            return decision

    if (food < 16 and world.get("nearby_food_animal") is True and not _hunt_closing(world)
            and world.get("inventory_free_slots") != 0
            and not any(inventory_count(inventory, item) for item in FOOD_ITEMS)):
        step = StepSpec("补一份已观察到的近处食物，再继续找羊", "hunt_animal",
                        {"count": 1, "radius": 24, "min_health": 10, "walk_only": True, "nearby_only": True},
                        {"type": "inventory_any", "items": ["beef", "porkchop", "chicken", "rabbit", "mutton"], "count": 1},
                        timeout_s=35, effect_class="replan")
        if decision := plan(step, "food", f"s2:wool_prepare:food:{local_key}"):
            return decision

    if not _hunt_closing(world) and type(access.get("sky_light")) is int and access["sky_light"] >= 12:
        checked = s2_wool_survey_positions(history, world)
        nearby = [position for position in checked if LOCAL_RADIUS < _distance(origin, position) <= 24][-12:]
        step = StepSpec("沿已加载的干地离开重复搜索区，寻找未观察的新区域", "explore_mining_site",
                        {"min_distance": 12, "avoid_positions": [origin, *nearby], "connected_route": True,
                         "surface_route": True, "search_surface_bank": False},
                        {"type": "s2_wool_relocation", "min_distance": 12},
                        timeout_s=50, effect_class="replan")
        if decision := plan(step, "dry_relocation", f"s2:wool_relocate:region{region}:stalled:{local_key}"):
            return decision
    return wait
