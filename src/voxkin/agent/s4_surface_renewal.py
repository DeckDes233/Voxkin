from __future__ import annotations

import math
from collections.abc import Callable

from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, dry_overworld_surface
from voxkin.agent.runner import StepSpec
from voxkin.agent.s4_horizontal_recovery import (
    S4_HORIZONTAL_RELOCATION, _cell, s4_hazard_step_matches_footing,
)
from voxkin.bridge.protocol import safety_holds_executor


S4_SURFACE_RENEWAL = "s4_surface_renewal"
S4_RENEWAL_ASCENT = "s4_renewal_ascent"
S4_RENEWAL_EXIT = "s4_renewal_exit"
S4_RENEWAL_GROUND = "s4_renewal_ground"
S4_RENEWAL_STEPS = frozenset({S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT, S4_RENEWAL_GROUND})
S4_RENEWAL_PROGRESS_SITES = S4_RENEWAL_STEPS | {S4_HORIZONTAL_RELOCATION}
_RENEWAL_MAX_HEIGHT = 24
_ASCENT_LIMIT = 8
_EXIT_STEP_HEIGHT = 2


def s4_renewal_footing(rule: dict, world: dict) -> bool:
    if s4_hazard_step_matches_footing(rule, world):
        return True
    access = world.get("surface_access") or {}
    feet = _cell(world.get("position"))
    return (bool(feet) and rule.get("origin") == feet and bool(rule.get("world_id"))
            and rule["world_id"] == world.get("world_id") and dimension_id(world.get("dimension")) == "minecraft:overworld"
            and world.get("ready") is True and world.get("alive") is True and access.get("in_water") is not True
            and not (world.get("executor") or {}).get("active_action_id") and not safety_holds_executor(world)
            and world.get("overworld_mining_hostiles") == [] and world.get("on_fire") is not True
            and access.get("settled_dry_footing") is True)


def s4_surface_connected(world: dict) -> bool:
    return dry_overworld_surface(world) and (world.get("surface_access") or {}).get("connected_land") is True


def s4_renewal_dispatch_eligible(rule: dict, world: dict) -> bool:
    if not s4_renewal_footing(rule, world):
        return False
    site = rule.get("site")
    if site == S4_RENEWAL_GROUND:
        return s4_surface_connected(world)
    observed_exit = (world.get("surface_access") or {}).get("exit")
    if _cell(observed_exit) is None:
        return False
    if site == S4_RENEWAL_EXIT:
        return world.get("is_day") is True and observed_exit == rule.get("target")
    return not s4_surface_connected(world) and observed_exit == rule.get("observed_exit")


def s4_current_renewal_receipt(action: dict, status: str, data: dict, current: dict) -> dict | None:
    rule = action.get("expected_condition") or {}
    terminal = _fresh_terminal_observation(action, data)
    world_id, session = rule.get("world_id"), current.get("session_id")
    admission = data.get("admission") or action.get("admission")
    if (status != "succeeded" or action.get("receipt_confirmed") is not True or terminal is None
            or data.get("started") is False or (isinstance(admission, dict) and admission.get("started") is False)
            or not isinstance(world_id, str) or not world_id.strip() or world_id == session
            or not isinstance(session, str) or not session.strip() or terminal.get("session_id") != session
            or action.get("baseline_world_id") != world_id or _cell(action.get("baseline_position")) != rule.get("origin")
            or type(current.get("revision")) is not int or type(terminal.get("revision")) is not int
            or type(action.get("revision")) is not int
            or not action["revision"] < terminal["revision"] <= current["revision"]):
        return None
    feet = _cell(terminal.get("position"))
    actual = {**rule, "origin": feet}
    if not feet or not s4_renewal_footing(actual, terminal) or not s4_renewal_footing(actual, current):
        return None
    if rule.get("site") in {S4_RENEWAL_EXIT, S4_RENEWAL_GROUND} and not (
        s4_surface_connected(terminal) and s4_surface_connected(current)
    ):
        return None
    return terminal


def verify_s4_renewal_achievement(action: dict, status: str, data: dict, current: dict) -> bool:
    rule = action.get("expected_condition") or {}
    terminal = s4_current_renewal_receipt(action, status, data, current)
    if terminal is None:
        return False
    feet = _cell(terminal["position"])
    if rule.get("site") == S4_RENEWAL_ASCENT:
        return action.get("tool") == "strip_mine" and feet["y"] >= rule["y"] > rule["origin"]["y"]
    return action.get("tool") == "goto" and feet == rule.get("target")


def record_s4_surface_renewal(state: dict, action: dict, world: dict) -> str | None:
    rule = action.get("expected_condition") or {}
    site = rule.get("site")
    feet = _cell(world.get("position"))
    if (not feet or not s4_renewal_footing({**rule, "origin": feet}, world)
            or action.get("receipt_confirmed") is not True):
        return None
    if site == S4_HORIZONTAL_RELOCATION and not s4_surface_connected(world):
        start = _cell(action.get("baseline_position"))
        if not start or state.get(S4_SURFACE_RENEWAL):
            return None
        dx, dz = feet["x"] - start["x"], feet["z"] - start["z"]
        heading = ("east" if dx > 0 else "west") if abs(dx) > abs(dz) else ("south" if dz > 0 else "north")
        args = action.get("arguments") or {}
        state[S4_SURFACE_RENEWAL] = {
            "world_id": world["world_id"], "action_id": action["action_id"], "start_y": feet["y"],
            "highest_y": feet["y"], "heading": heading, "avoid_positions": args.get("avoid_positions") or [],
            "avoid_mining_landings": args.get("avoid_mining_landings") or [],
        }
        return S4_SURFACE_RENEWAL
    renewal = state.get(S4_SURFACE_RENEWAL) or {}
    continuation = rule.get("continuation_of")
    if (site == S4_RENEWAL_ASCENT and not renewal and continuation
            and continuation == rule.get("renewal_action_id")
            and continuation in ((state.get("autonomy") or {}).get("s4_interrupted_relocation_proofs") or [])):
        heading = (action.get("arguments") or {}).get("direction")
        origin = _cell(rule.get("origin"))
        if not origin or feet["y"] <= origin["y"] or heading not in {"north", "south", "east", "west"}:
            return None
        state[S4_SURFACE_RENEWAL] = {
            "world_id": world["world_id"], "action_id": continuation, "start_y": origin["y"],
            "highest_y": feet["y"], "heading": heading, "avoid_positions": rule.get("renewal_avoid_positions") or [],
            "avoid_mining_landings": rule.get("renewal_avoid_mining_landings") or [],
        }
        return site
    if not renewal or rule.get("renewal_action_id") != renewal["action_id"]:
        return None
    if site == S4_RENEWAL_ASCENT and feet["y"] > renewal["highest_y"]:
        renewal["highest_y"] = feet["y"]
        return site
    if site == S4_RENEWAL_EXIT and not renewal.get("at_surface") and s4_surface_connected(world):
        renewal["at_surface"] = True
        return site
    if site == S4_RENEWAL_GROUND and s4_surface_connected(world):
        state.pop(S4_SURFACE_RENEWAL, None)
        return site
    return None


def _use_standard_recovery(renewal: dict, reason: str) -> None:
    renewal["block_reason"] = reason


def choose_s4_surface_renewal(
    world: dict, state: dict, failures: Callable[[str], int],
) -> tuple[StepSpec | None, str] | None:
    renewal = state.get(S4_SURFACE_RENEWAL)
    if not renewal:
        return None
    feet = _cell(world.get("position"))
    rule = {"world_id": renewal["world_id"], "origin": feet, "renewal_action_id": renewal["action_id"]}
    if not feet or not s4_renewal_footing(rule, world):
        return _use_standard_recovery(renewal, "缺少原世界可立足的干地证据")
    renewal.pop("block_reason", None)
    route_key = f"s4:surface_renewal:{renewal['action_id']}"
    if s4_surface_connected(world):
        return StepSpec(
            "沿已连通的露天干地寻找新的开矿点", "explore_mining_site",
            {"min_distance": 12, "connected_route": True, "surface_route": True, "covered_escape": True,
             "search_surface_bank": False, "avoid_positions": renewal["avoid_positions"],
             "avoid_mining_landings": renewal["avoid_mining_landings"]},
            {**rule, "type": "s4_surface_relocation", "site": S4_RENEWAL_GROUND, "min_distance": 12},
            retries=1, timeout_s=150, effect_class="replan",
        ), route_key + ":ground"
    exit_cell = _cell((world.get("surface_access") or {}).get("exit"))
    if not exit_cell:
        return _use_standard_recovery(renewal, "未观察到可核对的地表出口")
    remaining = min(exit_cell["y"], renewal["start_y"] + _RENEWAL_MAX_HEIGHT) - feet["y"]
    horizontal = math.hypot(exit_cell["x"] - feet["x"], exit_cell["z"] - feet["z"])
    if abs(exit_cell["y"] - feet["y"]) <= _EXIT_STEP_HEIGHT and horizontal <= 8:
        if world.get("is_day") is not True:
            if (world.get("surface_access") or {}).get("covered_footing") is True:
                return None, "留在矿道遮挡下，等待出口附近白天安全通行"
            return _use_standard_recovery(renewal, "夜间出口附近脚位没有已确认的遮挡")
        key = f"{route_key}:exit:{exit_cell['x']}:{exit_cell['y']}:{exit_cell['z']}"
        if not failures(key):
            return StepSpec(
                "沿已有干路站到观测确认的地表出口", "goto", {**exit_cell, "dry_only": True, "exact_surface": True},
                {**rule, "type": "position", "target": exit_cell, "radius": 1, "site": S4_RENEWAL_EXIT},
                retries=0, timeout_s=70, effect_class="replan",
            ), key
        return _use_standard_recovery(renewal, "已观察的地表出口当前走不通")
    if remaining <= 0 or horizontal > 16:
        return _use_standard_recovery(renewal, "地表出口超出有界安全上行范围")
    inventory = world.get("inventory") or {}
    if not any(inventory_count(inventory, p) for p in ("stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe")):
        return _use_standard_recovery(renewal, "缺少可安全开出上行台阶的镐")
    rise = min(_ASCENT_LIMIT, remaining)
    key = f"{route_key}:ascent:{feet['x']}:{feet['y']}:{feet['z']}"
    if failures(key):
        return _use_standard_recovery(renewal, "当前脚位的上行台阶已确认受阻")
    return StepSpec(
        "沿已测干地向地表出口开一段经实时检查的上行台阶", "strip_mine",
        {"rise": rise, "direction": renewal["heading"]},
        {**rule, "type": "min_height", "y": feet["y"] + rise, "site": S4_RENEWAL_ASCENT,
         "observed_exit": exit_cell},
        retries=0, timeout_s=160, effect_class="replan",
    ), key
