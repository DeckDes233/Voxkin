from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from voxkin.agent.goals import GOALS, dimension_id, inventory_count

MAX_ADMISSION_RETRIES = 3


def _fresh_terminal_observation(pending: dict[str, Any], data: dict[str, Any]) -> dict[str, Any] | None:
    result_data = pending.get("result_data") or {}
    if not isinstance(result_data, dict):
        result_data = {}
    observation = data.get("observation") or result_data.get("observation")
    if not isinstance(observation, dict) or not isinstance(observation.get("position"), dict):
        return None
    try:
        if int(observation["revision"]) <= int(pending["revision"]):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    before_session = str(pending.get("session_id") or "")
    observed_session = str(observation.get("session_id") or "")
    if not before_session or not observed_session or before_session != observed_session:
        return None
    return observation


def confirmed_blaze_safety_preemption(action: dict) -> dict | None:
    if (action.get("goal_id") != GOALS["S5"].goal_id or not action.get("action_id")
            or action.get("tool") != "collect_blaze_rods" or action.get("status") != "preempted"
            or action.get("receipt_confirmed") is not True):
        return None
    data = action.get("result_data")
    if not isinstance(data, dict):
        return None
    safety, admission = data.get("safety_interruption"), data.get("admission")
    if (data.get("preempt_cause") != "safety_priority"
            or (isinstance(admission, dict) and admission.get("started") is False)
            or not isinstance(safety, dict) or not safety.get("safety_action_id")):
        return None
    # Bridge 只会给正在执行的动作附上安全反射 token。
    terminal = _fresh_terminal_observation(action, data)
    if (terminal is not None and type(terminal.get("revision")) is int
            and dimension_id(terminal.get("dimension")) == "minecraft:the_nether"):
        return terminal
    return None


def confirmed_dragon_combat_window(action: dict) -> dict | None:
    if (action.get("goal_id") != GOALS["S6"].goal_id or not action.get("action_id")
            or action.get("tool") != "fight_dragon" or action.get("status") != "partial"
            or action.get("receipt_confirmed") is not True):
        return None
    data = action.get("result_data") or {}
    window, admission = data.get("dragon_window"), data.get("admission")
    terminal = _fresh_terminal_observation(action, data)
    if ((isinstance(admission, dict) and admission.get("started") is False)
            or not isinstance(window, dict) or window.get("outcome") != "combat_window_elapsed"
            or terminal is None or terminal.get("alive") is not True
            or dimension_id(terminal.get("dimension")) != "minecraft:the_end"):
        return None
    dragon = terminal.get("end_dragon") or {}
    foot = terminal.get("end_footing")
    entity, started, remaining = (window.get(key) for key in ("entity_id", "started_health", "remaining_health"))
    duration = window.get("duration_s")
    if (type(entity) is not int or entity <= 0 or dragon.get("entity_id") != entity
            or type(terminal.get("revision")) is not int or type(dragon.get("phase")) is not int
            or not isinstance(foot, dict) or any(type(foot.get(axis)) is not int for axis in "xyz")
            or not all(type(value) in (int, float) and math.isfinite(value) and 0 < value <= 200
                       for value in (started, remaining))
            or dragon.get("health") != remaining or type(duration) not in (int, float) or not 30 <= duration <= 280):
        return None
    return terminal


def failure_reason(row: dict) -> str | None:
    if row.get("receipt_confirmed") is not True or row.get("status") not in {"blocked", "failed", "partial"}:
        return None
    data = row.get("result_data") or {}
    reason = data.get("reason")
    if isinstance(reason, str) and reason:
        return reason
    # 旧存档只有中文回执。新的原因码优先，避免文字相同却覆盖其他已确认的原因。
    detail = str(row.get("result_detail") or "")
    if "血量不足" in detail:
        return "low_health"
    if "干燥矿道未能通到" in detail:
        return "no_dry_retreat"
    if ("格内有敌对生物（" in detail and detail.endswith("），停止采矿")) or detail.endswith("附近有敌对生物，先处理生存恢复"):
        return "nearby_hostiles"
    if row.get("tool") == "collect_obsidian" and detail.endswith((
        "附近有敌对生物，停止资源探索", "移动后发现敌对生物，停止资源探索",
        "附近有敌对生物，停止靠近岩浆浇铸", "寻路后发现敌对生物，停止浇铸", "靠近岩浆后发现敌对生物，停止浇铸",
    )):
        return "nearby_hostiles"
    if row.get("tool") == "strip_mine":
        if "未找到有支撑的安全上行台阶（已横移 " in detail:
            return "no_safe_ascent"
        if "开挖会暴露流体、落块或未知地形" in detail and "已停止挖矿：坐标 " in detail:
            return "hazard"
    if "太远走不过去" in detail:
        return "surface_route_stalled"
    if "附近" in detail and "一个都没有找到" in detail:
        return "resource_not_found"
    return None


def _position(value: object) -> bool:
    return isinstance(value, dict) and all(type(value.get(k)) in (int, float) and math.isfinite(value[k]) for k in "xyz")


def _same_ground(a: dict, b: dict) -> bool:
    return abs(a["y"] - b["y"]) < 3 and math.hypot(a["x"] - b["x"], a["z"] - b["z"]) < 8


SURFACE_IRON_RELOCATION = "surface_iron_relocation"
S4_SURFACE_SUPPLY_EXIT = "s4_surface_supply_exit"
S4_SURFACE_SUPPLY_ASCENT = "s4_surface_supply_ascent"
S4_SURFACE_WOOD_RELOCATION = "s4_surface_wood_relocation"


def dry_overworld_surface(state: dict) -> bool:
    surface = state.get("surface_access") or {}
    sky = surface.get("sky_light")
    return (state.get("ready") is True and state.get("alive") is True
            and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"
            and surface.get("dry_footing") is True and not surface.get("in_water")
            and type(sky) is int and sky >= 12)


def s2_wool_search_receipt(row: dict, data: dict, end: dict) -> list[dict]:
    search = data.get("resource_search")
    if (row.get("tool") != "hunt_material" or (row.get("arguments") or {}).get("item") != "wool"
            or row.get("receipt_confirmed") is not True or not row.get("action_id")
            or row.get("status") not in {"blocked", "failed", "partial"}
            or str(end.get("dimension")).removeprefix("minecraft:") != "overworld" or end.get("alive") is not True
            or (data.get("admission") or {}).get("started") is False or not isinstance(search, dict)
            or search.get("resource") != "wool" or search.get("no_eligible_sheep") is not True
            or type(search.get("inventory_count")) is not int
            or search["inventory_count"] != inventory_count(end.get("inventory") or {}, "wool")):
        return []
    positions = search.get("surveyed_positions")
    if not isinstance(positions, list):
        return []
    return [{axis: feet[axis] for axis in "xyz"} for feet in positions[:9] if _position(feet)]


def s2_wool_survey_positions(history: list[dict], state: dict) -> list[dict]:
    if not dry_overworld_surface(state):
        return []
    stock = inventory_count(state.get("inventory") or {}, "wool")
    surveyed = {}
    for row in reversed(history[-32:]):
        if (row.get("tool") != "hunt_material" or (row.get("arguments") or {}).get("item") != "wool"
                or not row.get("action_id") or row.get("receipt_confirmed") is not True):
            continue
        data = row.get("result_data") or {}
        end = _fresh_terminal_observation(row, data)
        if (end is None or end.get("session_id") != state.get("session_id")
                or str(end.get("dimension")).removeprefix("minecraft:") != "overworld"
                or end.get("alive") is not True or (data.get("admission") or {}).get("started") is False):
            continue
        if row.get("status") == "succeeded":
            break
        if inventory_count(end.get("inventory") or {}, "wool") != stock:
            continue
        for feet in reversed(s2_wool_search_receipt(row, data, end)):
            key = tuple(math.floor(feet[axis]) for axis in "xyz")
            surveyed.setdefault(key, feet)
        if len(surveyed) >= 64:
            break
    return list(reversed(list(surveyed.values())[:64]))


def _dry_surface_receipt_here(row: dict, data: dict, state: dict) -> dict | None:
    admission = data.get("admission") or row.get("admission") or {}
    if not row.get("action_id") or row.get("receipt_confirmed") is not True or admission.get("started") is False:
        return None
    end = _fresh_terminal_observation(row, data)
    feet = state.get("position")
    if (end is None or end.get("session_id") != state.get("session_id") or not dry_overworld_surface(end)
            or not _position(feet) or not _position(end["position"]) or not _same_ground(end["position"], feet)):
        return None
    return end


def surface_iron_relocation_tried(history: list[dict], state: dict) -> bool:
    for row in reversed(history[-40:]):
        if (row.get("tool") != "explore_mining_site"
                or (row.get("expected_condition") or {}).get("site") != SURFACE_IRON_RELOCATION
                or row.get("status") not in {"succeeded", "blocked", "failed"}):
            continue
        data = row.get("result_data") or {}
        origin = (data.get("relocation") or {}).get("origin")
        if (_position(origin) and _dry_surface_receipt_here(row, data, state)
                and _same_ground(origin, state["position"])):
            return True
    return False


def s3_surface_iron_stair_blocked(row: dict, state: dict) -> bool:
    if (row.get("tool") != "strip_mine" or row.get("status") not in {"blocked", "failed"}
            or (row.get("arguments") or {}).get("target") not in {"iron_ore", "deepslate_iron_ore"}):
        return False
    data = row.get("result_data") or {}
    candidates = data.get("candidates")
    if (data.get("reason") != "no_safe_stair" or not isinstance(candidates, list) or not candidates
            or _dry_surface_receipt_here(row, data, state) is None):
        return False
    # 水、落块和未知区块仍沿已有脱险流程处理。
    open_cells = {"air", "cave_air", "void_air", "short_grass", "tall_grass", "fern", "large_fern"}
    return all(isinstance(candidate, dict) and candidate.get("loaded") is True
               and candidate.get("reason") == "unsupported" and candidate.get("name") in open_cells
               for candidate in candidates)


def s4_surface_iron_avoid_positions(history: list[dict], state: dict) -> list[dict]:
    feet = state.get("position")
    if not _position(feet) or not dry_overworld_surface(state):
        return []
    stock = inventory_count(state.get("inventory") or {}, "raw_iron")
    avoid = []
    for row in reversed(history[-40:]):
        if (row.get("tool") != "mine_collect" or not str(row.get("method_key") or "").startswith("s4:mine_collect:iron_ore:")
                or (row.get("arguments") or {}).get("block") != "iron_ore"):
            continue
        data = row.get("result_data") or {}
        end = _dry_surface_receipt_here(row, data, state)
        if end is None:
            continue
        collected = data.get("collected")
        # 已观察到原铁入包时，早先在同一区域受阻的候选可以重新检查。
        if row.get("status") == "succeeded" or (type(collected) is int and collected > 0):
            break
        search = data.get("resource_search")
        if (failure_reason(row) != "ore_route_stalled" or row.get("status") not in {"blocked", "failed"}
                or type(collected) is not int or collected != 0 or not isinstance(search, dict)):
            continue
        if (search.get("resource") != "iron_ore" or not _position(search.get("origin")) or not _same_ground(search["origin"], feet)
                or type(search.get("inventory_count")) is not int or search["inventory_count"] != stock
                or inventory_count(end.get("inventory") or {}, "raw_iron") != stock
                or type(search.get("attempted")) is not int or search["attempted"] < 1
                or type(search.get("route_scans")) is not int or search["route_scans"] < 1):
            continue
        failed = search.get("failed_positions")
        if isinstance(failed, list):
            for target in failed[:32]:
                if _position(target) and target not in avoid:
                    avoid.append({axis: target[axis] for axis in "xyz"})
            if len(avoid) >= 128:
                break
    return avoid[:128]


@dataclass
class SurfaceWoodEvidence:
    trunks: list[dict] = field(default_factory=list)
    avoid: list[dict] = field(default_factory=list)
    searched_range: int = 0
    stalled_here: bool = False
    frontier_trunk: dict | None = None


def surface_wood_evidence(history: list[dict], state: dict) -> SurfaceWoodEvidence:
    evidence = SurfaceWoodEvidence()
    feet = state.get("position")
    inventory = state.get("inventory") or {}
    if not _position(feet):
        return evidence
    for row in history[-40:]:
        args = row.get("arguments") or {}
        if row.get("tool") != "mine_collect" or row.get("receipt_confirmed") is not True or not args.get("surface_wood"):
            continue
        data = row.get("result_data") or {}
        search = data.get("resource_search")
        if search is not None:
            end = _fresh_terminal_observation(row, data) or {}
            if not isinstance(search, dict) or not end or end.get("session_id") != state.get("session_id"):
                continue
        else:
            end = data.get("observation") or row.get("terminal_observation") or {}
        if (end.get("dimension") != state.get("dimension")
                or (end.get("session_id") and end["session_id"] != state.get("session_id"))):
            continue
        trunk = data.get("surface_trunk")
        reason = failure_reason(row)
        stop = end.get("position")
        gained = data.get("collected")
        if (row.get("status") in {"succeeded", "partial"} and type(gained) is int and gained > 0
                and _position(stop) and _same_ground(stop, feet) and _fresh_terminal_observation(row, data)
                and inventory_count(end.get("inventory") or {}, "wood_log") >= gained):
            # 之后在这里拿到了木头。即使已经把原木合成木板，也不能重新采用更早的空扫描。
            evidence = SurfaceWoodEvidence()
        if _position(trunk) and math.hypot(trunk["x"] - feet["x"], trunk["z"] - feet["z"]) <= 128:
            if trunk not in evidence.trunks:
                evidence.trunks.append(trunk)
            if (search is None and reason == "surface_route_stalled" and _position(stop) and trunk["y"] - stop["y"] >= 5
                    and math.hypot(trunk["x"] - stop["x"], trunk["z"] - stop["z"]) <= 12 and trunk not in evidence.avoid):
                evidence.avoid.append(trunk)
        if not search:
            continue
        origin = search.get("origin")
        # 同一动作确实从这里出发、停在这里，并且仍然处于相同地形。走到对岸后重新观察树木。
        if (reason not in {"resource_not_found", "surface_route_stalled"} or row.get("status") == "partial"
                or args.get("block") != "wood_log" or search.get("resource") != "wood_log"
                or type(end.get("day")) is not int or end["day"] < 0 or end["day"] != state.get("day")
                or end.get("alive") is not True or end.get("ready") is not True
                or type(search.get("inventory_count")) is not int or search["inventory_count"] != inventory_count(inventory, "wood_log")
                or not _position(origin) or not _position(stop) or not _same_ground(origin, feet) or not _same_ground(stop, feet)):
            continue
        if reason == "resource_not_found":
            radius = search.get("range")
            if search.get("attempted") == 0 and not args.get("avoid_positions") and type(radius) is int and 0 < radius <= 128:
                evidence.searched_range = max(evidence.searched_range, radius)
                if radius == 128:
                    observed = search.get("frontier_trunk")
                    evidence.frontier_trunk = None
                    if _position(observed):
                        distance = math.dist(
                            [math.floor(origin[a]) for a in "xyz"], [observed[a] for a in "xyz"],
                        )
                        if radius < distance <= 160:
                            evidence.frontier_trunk = observed
        elif type(search.get("attempted")) is int and search["attempted"] > 0:
            for target in search.get("failed_positions") or []:
                if _position(target):
                    evidence.stalled_here = True
                    if target not in evidence.avoid:
                        evidence.avoid.append(target)
    return evidence
