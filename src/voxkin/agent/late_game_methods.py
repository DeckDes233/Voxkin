from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from voxkin.agent.goal_methods import (
    FOOD_ITEMS, S2_SHELTER_BLOCKS, S3_FUEL_BURN, S3_MINING_PICKAXES, S3_WOOD_PLANKS, S3_WOOD_SOURCES, early_craft, early_planks,
    _danger_now, _hunt_closing, _nearby_crafting_table, _s3_needs_surface_route, _s3_return_to_known_surface, _s4_return_stair,
    has_furnace, normalize_s5_portal_transition,
)
from voxkin.agent.goals import inventory_count
from voxkin.agent.plans import S5_STEPS, S6_STEPS
from voxkin.agent.recovery_evidence import MAX_ADMISSION_RETRIES, _fresh_terminal_observation, _position, dry_overworld_surface
from voxkin.agent.runner import StepSpec
from voxkin.bridge.protocol import safety_holds_executor


def _flint_search_without_reachable_gravel(row: dict) -> bool:
    return (row.get("tool") == "collect_flint" and row.get("receipt_confirmed") is True
            and row.get("status") in {"partial", "failed"}
            and ((row.get("result_data") or {}).get("reason") in {"gravel_no_reachable_face", "gravel_no_dry_worksite"}
                 or "已挖 0 块砂砾" in str(row.get("result_detail") or "")))


_S5_GRAVEL_RECOVERY = "s5_gravel_recovery"
_SURFACE_CAMP_BLOCKS = 25  # 3×3 的屋顶，加两层各八格的外墙。


_S5_FLINT_SURFACE = "s5_flint_surface"
S5_FURNACE_RETREAT = "s5_furnace_retreat"
S5_COVERED_EXIT_ASCENT = "s5_covered_exit_ascent"
S5_CARRIED_KELP = "s5_carried_kelp"
S5_EMERGENCY_FOOD_EXIT = "s5_emergency_food_exit"
S5_DRY_SURFACE_RETREAT = "s5_dry_surface_retreat"
S5_FOOD_REARM = "s5_food_rearm"


def _s5_flint_surface_step(step: StepSpec, state: dict, ledger: dict) -> StepSpec | None:
    inventory = state.get("inventory") or {}
    access = state.get("surface_access") or {}
    executor = state.get("executor") or {}
    feet = state.get("position")
    sky = access.get("sky_light")
    # 重连可能缺少实体标记。血量、脚位、采矿警戒和执行器仍须有新鲜观察。
    if (ledger.get("stage") != "S5" or step.tool != "collect_flint" or inventory_count(inventory, "flint_and_steel")
            or not _position(feet) or type(sky) is not int or str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or state.get("ready") is not True or state.get("alive") is not True or state.get("on_fire") is True
            or state.get("overworld_mining_hostiles") != [] or _danger_now(state) or access.get("in_water")
            or executor.get("safety_active") is not False or executor.get("safety_handoff_pending") is not False
            or executor.get("active_action_id") or not state.get("session_id")
            or not all(type(state.get(key)) in (int, float) and math.isfinite(state[key]) and state[key] >= floor
                       for key, floor in (("health", 16), ("food", 14)))):
        return None

    # 准入拒绝没有走过这条路线，不能扣掉岸边搜索或台阶尝试。
    history = [row for row in (ledger.get("action_history") or []) if row.get("receipt_confirmed") is True
               and row.get("status") != "rejected_before_start"
               and (row.get("result_data") or {}).get("started") is not False
               and ((row.get("result_data") or {}).get("admission") or {}).get("started") is not False
               and (row.get("expected_condition") or {}).get("site") == _S5_FLINT_SURFACE]
    route = {"site": _S5_FLINT_SURFACE}
    y = math.floor(feet["y"])
    origin = tuple(feet[k] for k in "xyz")
    cell = f"{math.floor(feet['x'] / 8)}:{y}:{math.floor(feet['z'] / 8)}"
    if sky >= 12 and (access.get("connected_land") is True or access.get("dry_footing") is True):
        worksite = _observed_gravel_worksite(state) if inventory_count(inventory, "gravel") else None
        if worksite and not any((row.get("expected_condition") or {}).get("gravel_worksite") == worksite
                                for row in history if row.get("tool") == "collect_flint"):
            return replace(step, description="在已确认的干岸工作面处理背包里的砂砾",
                           arguments={**step.arguments, "range": 32, "riverbank_only": True},
                           verify={**step.verify, **route, "leg": "gravel", "cell": cell, "gravel_worksite": worksite},
                           retries=1, timeout_s=125)
        searches = [row for row in history if row.get("tool") == "collect_flint" and row.get("status") != "succeeded"
                    and (row.get("result_data") or {}).get("reason") in {"gravel_no_reachable_bank", "gravel_bank_exhausted"}]
        if len(searches) >= 12:
            return None
        stops = []
        for row in reversed(searches):
            observation = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
            stop = observation.get("position")
            if (observation.get("session_id") == state["session_id"] and _position(stop)
                    and not any(math.hypot(old["x"] - stop["x"], old["z"] - stop["z"]) <= 8 for old in stops)):
                stops.append(stop)
        nearby_stop = next((stop for stop in stops if math.hypot(feet["x"] - stop["x"], feet["z"] - stop["z"]) < 8), None)
        if nearby_stop:
            changes = [row for row in history if (row.get("expected_condition") or {}).get("leg") == "shore"]
            tried_here = sum(_position(row.get("baseline_position")) and (
                math.hypot(feet["x"] - row["baseline_position"]["x"], feet["z"] - row["baseline_position"]["z"]) < 8)
                and row.get("status") != "succeeded" for row in changes)
            if tried_here >= 2:
                return None
            minimum = 8 if tried_here else 16
            return StepSpec("这一段没有可采砂砾，沿连续干地找另一段河岸", "explore_mining_site",
                            {"connected_route": True, "surface_route": True, "prefer_riverbank": True,
                             "min_distance": minimum, "avoid_positions": stops[:12]},
                            {**route, "type": "late_material_relocation", "item": "flint", "min_distance": minimum,
                             "leg": "shore", "cell": cell},
                            retries=1, timeout_s=120, effect_class="replan")
        return replace(step, description="从已经走到的干岸采临水砂砾", arguments={**step.arguments, "range": 32, "riverbank_only": True},
                       verify={**step.verify, **route, "leg": "gravel", "cell": cell}, retries=1, timeout_s=125)

    if access.get("covered_footing") is not True or not any(inventory_count(inventory, name) for name in S3_MINING_PICKAXES):
        return None
    ascents = [row for row in history if row.get("tool") in {"strip_mine", "goto", "explore_mining_site"}]
    if len(ascents) >= 36:
        return None
    failed = [row for row in ascents if row.get("status") in {"partial", "failed", "blocked"}
              and _position(row.get("baseline_position"))
              and math.dist(origin, tuple(row["baseline_position"][k] for k in "xyz")) <= 6
              and abs(feet["y"] - row["baseline_position"]["y"]) < 2]
    tried = {(row.get("expected_condition") or {}).get("leg") for row in failed}
    failures = (ledger.get("counters") or {}).get("method_failures") or {}

    exit_pos = access.get("exit")
    # 天光搜索看得到竖直的洞口；只有附近高度差才值得先验证行走路线。
    if (_position(exit_pos) and 0 < exit_pos["y"] - feet["y"] <= 8
            and not failures.get(f"s5:flint_surface:exit:{cell}")
            and not any((row.get("expected_condition") or {}).get("target") == exit_pos for row in failed)):
        return StepSpec("沿已观察的干燥出口返回地表", "goto", {**exit_pos, "dry_only": True},
                        {**route, "type": "position", "target": dict(exit_pos), "radius": 1.8,
                         "leg": "exit", "cell": cell},
                        retries=1, timeout_s=90, effect_class="replan")

    # 可返程的 S4 阶梯已有真实坐标。没有已观察路线时，一次只开一段有支撑的台阶。
    stair = _s4_return_stair(state, ledger)
    if stair and "stairs" not in tried:
        target = stair["top"]
        return StepSpec("走已验证的旧矿道往上返回", "goto", {**target, "dry_only": True},
                        {**route, "type": "position", "target": target, "radius": 1.8, "leg": "stairs", "cell": cell},
                        retries=1, timeout_s=85, effect_class="replan")
    rise = min(6, 319 - y)
    if rise >= 2 and ("rise" not in tried or ("fill" not in tried and "rise" in tried and
            any(inventory_count(inventory, material) for material in ("cobblestone", "cobbled_deepslate")))):
        fill = "rise" in tried
        args = {"rise": rise, **({"fill_gaps": True} if fill else {})}
        if _position(exit_pos):
            dx, dz = exit_pos["x"] + 0.5 - feet["x"], exit_pos["z"] + 0.5 - feet["z"]
            if max(abs(dx), abs(dz)) >= 1:
                args["direction"] = (("east" if dx > 0 else "west") if abs(dx) > abs(dz)
                                     else ("south" if dz > 0 else "north"))
        return StepSpec("沿有支撑的短台阶上行，返回地表找河岸", "strip_mine", args,
                        {**route, "type": "min_height", "y": y + rise, "leg": "fill" if fill else "rise", "cell": cell},
                        retries=1, timeout_s=135, effect_class="replan")

    if "detour" not in tried:
        return StepSpec("上方台阶走不通，沿连通干地换个上行口", "explore_mining_site",
                        {"connected_route": True, "prefer_higher_ground": True, "min_distance": 8,
                         "avoid_positions": [dict(feet)]},
                        {**route, "type": "surface_ascent_relocation", "min_distance": 8, "leg": "detour", "cell": cell},
                        retries=1, timeout_s=130, effect_class="replan")
    return None


def _s5_flint_travel_safe(state: dict) -> bool:
    access = state.get("surface_access") or {}
    executor = state.get("executor") or {}
    return bool(_position(state.get("position")) and state.get("session_id") and state.get("ready") is True
                and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"
                and state.get("alive") is True and state.get("is_day") is True and not state.get("on_fire")
                and access.get("dry_footing") is True and not access.get("in_water")
                and state.get("overworld_mining_hostiles") == [] and not _danger_now(state)
                and not executor.get("active_action_id") and not executor.get("safety_active")
                and not executor.get("safety_handoff_pending")
                and all(type(state.get(key)) in (int, float) and math.isfinite(state[key]) and state[key] >= floor
                        for key, floor in (("health", 16), ("food", 10))))


def _s5_flint_bank_recovery(state: dict, ledger: dict) -> StepSpec | None:
    feet = state.get("position")
    if not _s5_flint_travel_safe(state) or (state.get("surface_access") or {}).get("connected_land"):
        return None
    if inventory_count(state.get("inventory") or {}, "gravel") and _observed_gravel_worksite(state):
        return None

    y = math.floor(feet["y"])
    cell = f"{math.floor(feet['x'] / 8)}:{y}:{math.floor(feet['z'] / 8)}"
    for row in reversed((ledger.get("action_history") or [])[-32:]):
        rule, args = row.get("expected_condition") or {}, row.get("arguments") or {}
        ascent = row.get("tool") == "strip_mine" and rule.get("site") == _S5_FLINT_SURFACE and rule.get("leg") == "bank_rise"
        relocation = (row.get("tool") == "explore_mining_site" and rule.get("type") == "late_material_relocation"
                      and rule.get("item") == "flint" and args.get("surface_route") is True)
        if not (ascent or relocation) or row.get("receipt_confirmed") is not True:
            continue
        if row.get("status") not in {"blocked", "failed", "partial"}:
            continue
        data = row.get("result_data") or {}
        route = data.get("relocation") or {}
        end = _fresh_terminal_observation(row, data) or {}
        origin, terminal = row.get("baseline_position") if ascent else route.get("origin"), end.get("position")
        if (data.get("started") is False or (data.get("admission") or {}).get("started") is False
                or end.get("world_id") != state.get("world_id")
                or not (_position(origin) and _position(terminal)) or end.get("session_id") != state["session_id"]
                or str(end.get("dimension") or "").removeprefix("minecraft:") != "overworld"
                or type(state.get("revision")) is not int or type(end.get("revision")) is not int
                or state["revision"] < end["revision"]
                or any(math.dist(tuple(feet[k] for k in "xyz"), tuple(point[k] for k in "xyz")) >= 2
                       for point in (origin, terminal))):
            continue
        if ascent:
            if data.get("reason") not in {"nearby_hostiles", "low_health"}:
                ledger["late_game_wait_reason"] = "当前凹口没有确认的对岸或上行路，等待新地形或落脚后再找砂砾"
            return None
        # Bridge 在没有专门原因时会把状态填入 reason。此时仍须确认已开工。
        reason = data.get("reason")
        crossing = args.get("search_surface_bank") is True
        if (reason not in (None, "", "blocked", "failed", "partial")
                or (reason and data.get("started") is not True)
                or (not crossing and (row.get("status") != "blocked" or reason not in (None, "", "blocked")))):
            # 当前位置最近一次受敌情、缺血等影响，不能退回更早的记录重派原路。
            return None
        if crossing:
            inventory = state.get("inventory") or {}
            rise = min(1, 319 - y)
            if rise < 1 or not any(inventory_count(inventory, pick) for pick in S3_MINING_PICKAXES):
                ledger["late_game_wait_reason"] = "当前没有确认能到的对岸，等待安全上行所需的工具或新地形"
                return None
            args = {"rise": rise, "prefer_connected_surface": True}
            if any(inventory_count(inventory, material) for material in ("cobblestone", "cobbled_deepslate")):
                args["fill_gaps"] = True
            return StepSpec("水面无法连到安全岸边，从凹口开一段有支撑的上行台阶", "strip_mine", args,
                            {"site": _S5_FLINT_SURFACE, "leg": "bank_rise", "cell": cell,
                             "type": "min_height", "y": y + rise},
                            retries=1, timeout_s=135, effect_class="replan")
        extent = route.get("dry_ground_extent")
        if (route.get("attempted_positions") != [] or type(extent) not in (int, float)
                or not math.isfinite(extent) or not 0 <= extent < 4):
            return None
        # 实际连通干地不足四格，先核查明水和可站立的对岸，仍以真正落脚验收。
        return StepSpec("当前干地不连通，确认安全对岸后继续找砂砾", "explore_mining_site",
                        {"min_distance": 8, "connected_route": True, "surface_route": True,
                         "allow_supported_drop": True, "search_surface_bank": True, "avoid_positions": [dict(feet)]},
                        {"site": _S5_FLINT_SURFACE, "leg": "crossing", "cell": cell,
                         "type": "late_material_relocation", "item": "flint", "min_distance": 8},
                        retries=1, timeout_s=120, effect_class="replan")
    return None


def _observed_gravel_worksite(state: dict) -> dict | None:
    site = (state.get("resource_sites") or {}).get("gravel_worksite")
    feet = state.get("position") or {}
    if not isinstance(site, dict) or site.get("kind") not in {"shelf", "sidewall", "open_ground"}:
        return None
    if not all(type(site.get(k)) is int and type(feet.get(k)) in (int, float) and math.isfinite(feet[k]) for k in "xyz"):
        return None
    if math.dist((site["x"] + 0.5, site["y"], site["z"] + 0.5), tuple(feet[k] for k in "xyz")) > 3:
        return None
    return {k: site[k] for k in ("kind", "x", "y", "z")}


def _gravel_site_still_failed(history: list, key: str, site: dict, state: dict) -> bool:
    for row in reversed(history):
        data = row.get("result_data") or {}
        if ((row.get("method_key") != key and (row.get("expected_condition") or {}).get("gravel_worksite") != site)
                or row.get("session_id") != state.get("session_id")
                or not _flint_search_without_reachable_gravel(row) or data.get("reason") != "gravel_no_dry_worksite"):
            continue
        terminal = _fresh_terminal_observation(row, data) or {}
        sites = terminal.get("resource_sites") or {}
        # 失败终态亲眼看到原格已不可用，之后重新出现的工作面可再试，仍用同一个方法预算。
        reopened = ("gravel_worksite" in sites and sites["gravel_worksite"] is None
                    and type(terminal.get("revision")) is int and type(state.get("revision")) is int
                    and state["revision"] > terminal["revision"])
        return not reopened
    return False


def _late_material_night_camp(state: dict, ledger: dict) -> StepSpec | None:
    surface = state.get("surface_access") or {}
    shelter = state.get("shelter") or {}
    stock = sum(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS)
    if (shelter.get("inside") and shelter.get("sealed")) or stock < _SURFACE_CAMP_BLOCKS or _danger_now(state):
        return None
    if (surface.get("connected_land") is not True or (surface.get("sky_light") or 0) < 12
            or state.get("overworld_mining_hostiles") != []):
        return None
    camp = StepSpec("用脚下地形搭封闭庇护所，等天亮再准备弓箭", "make_shelter", {"size": 3, "use_ground": True},
                    {"type": "sealed_camp", "camp_day": state.get("day")}, retries=1, timeout_s=120, effect_class="replan")
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    return None if failures.get(late_method_key(ledger.get("stage", ""), camp)) else camp


def s5_emergency_food_exit(state: dict, ledger: dict) -> StepSpec | None:
    surface = state.get("surface_access") or {}
    feet, opening = state.get("position"), surface.get("exit")
    health, food = state.get("health"), state.get("food")
    if (ledger.get("stage") != "S5" or not _position(feet) or not _position(opening)
            or not 1 <= opening["y"] - feet["y"] <= 8
            or math.hypot(opening["x"] - feet["x"], opening["z"] - feet["z"]) > 5
            or str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or state.get("ready") is not True or state.get("alive") is not True or state.get("is_day") is not True
            or type(state.get("time")) is not int or state["time"] % 24000 > 11800
            or type(health) not in (int, float) or not 2 < health <= 10
            or type(food) not in (int, float) or not 12 <= food < 18
            or surface.get("covered_footing") is not True or surface.get("in_water")
            or state.get("on_fire") is not False or state.get("overworld_search_hostiles") != []
            or safety_holds_executor(state)):
        return None
    for row in reversed((ledger.get("action_history") or [])[-12:]):
        if (row.get("receipt_confirmed") is not True
                or (row.get("arguments") or {}).get("emergency_food_ascent") is not True):
            continue
        old = row.get("baseline_position")
        if (_position(old) and 2 <= feet["y"] - old["y"] < 12
                and math.hypot(old["x"] - feet["x"], old["z"] - feet["z"]) <= 12):
            rise = min(3, math.floor(opening["y"] - feet["y"]))
            step = StepSpec("沿短台阶继续靠近已观察的出口",
                            "strip_mine", {"rise": rise, "clear_by_hand": True, "emergency_food_ascent": True},
                            {"type": "min_height", "y": math.floor(feet["y"]) + rise, "site": S5_EMERGENCY_FOOD_EXIT},
                            retries=1, timeout_s=100, effect_class="replan")
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            if not failures.get(late_method_key("S5", step)):
                return step
        break
    return None


def _s5_low_health_dusk(step: StepSpec, state: dict, ledger: dict) -> StepSpec | None:
    shelter = state.get("shelter") or {}
    food, health, feet = state.get("food"), state.get("health"), state.get("position")
    if (ledger.get("stage") != "S5" or step.tool == "eat_if_hungry" or not _position(feet)
            or not (state.get("is_day") is False or _hunt_closing(state))
            or type(health) not in (int, float) or not 2 < health < 14
            or type(food) not in (int, float) or not 0 <= food <= 20
            or not dry_overworld_surface(state) or state.get("on_fire") is not False
            or (shelter.get("sealed") is True and shelter.get("inside") is True)
            or (state.get("executor") or {}).get("active_action_id")
            or state.get("overworld_search_hostiles") != [] or safety_holds_executor(state)):
        return None
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    night = {"night_wood_day": state.get("day"), "cell": tuple(math.floor(feet[a] / 8) for a in "xyz")}
    if (step.tool == "hunt_animal" and health <= 10 and 12 <= food < 18 and state.get("is_day") is True
            and state["time"] % 24000 < 12200 and state.get("nearby_food_animal") is True):
        local = replace(step, description="就近拿一份口粮回血，天黑前收手",
                        arguments={**step.arguments, "radius": 8, "walk_only": True, "nearby_only": True,
                                   "late_food_contact": True, "min_health": 2},
                        verify={**step.verify, **night}, retries=1, timeout_s=20)
        if not failures.get(late_method_key("S5", local)):
            return local
    if any(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS):
        camp = StepSpec("血量不足，先在附近可封闭的干地过夜", "make_shelter",
                        {"size": 3, "use_ground": True, "ground_only": True},
                        {"type": "sealed_camp", **night}, retries=1, timeout_s=60, effect_class="replan")
        if not failures.get(late_method_key("S5", camp)):
            return camp
    return None


def _surface_camp(state: dict) -> StepSpec:
    return StepSpec("天黑前用现有方块搭就地庇护所", "make_shelter", {"size": 3},
                    {"type": "sealed_camp", "camp_day": state.get("day")},
                    retries=1, timeout_s=180, effect_class="replan")


def s5_wider_ground_camp(state: dict, ledger: dict) -> StepSpec | None:
    # 四格内没有干燥外壳时，只扩大一次选址范围。移动和挖掘仍由桥接逐格检查。
    feet = state.get("position")
    day = state.get("day")
    if (ledger.get("stage") != "S5" or not _position(feet) or type(day) is not int or not state.get("world_id")
            or not (state.get("is_day") is False or _hunt_closing(state)) or not dry_overworld_surface(state)
            or not 14 <= (state.get("health") or 0) <= 20 or not 12 <= (state.get("food") or 0) <= 20
            or (state.get("shelter") or {}).get("inside") or state.get("on_fire") is not False or _danger_now(state)
            or state.get("overworld_search_hostiles") != [] or state.get("overworld_mining_hostiles") != []
            or (state.get("executor") or {}).get("active_action_id") or safety_holds_executor(state)
            or not any(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS)):
        return None
    row = (ledger.get("action_history") or [{}])[-1]
    args = {"size": 3, "use_ground": True, "ground_only": True}
    cell = tuple(math.floor(feet[a] / 8) for a in "xyz")
    rule = {"type": "sealed_camp", "night_wood_day": day, "cell": cell}
    local = StepSpec("检查脚下庇护所", "make_shelter", args, rule)
    key = late_method_key("S5", local)
    data = row.get("result_data") or {}
    end = _fresh_terminal_observation(row, data) or {}
    old = end.get("position")
    origin = row.get("baseline_position")
    if (not state.get("session_id") or type(state.get("revision")) is not int or state["revision"] <= 0
            or type(end.get("revision")) is not int or end.get("ready") is not True or end.get("alive") is not True
            or (end.get("session_id") == state["session_id"] and state["revision"] < end["revision"])
            or not _position(old) or not _position(origin) or any(abs(old[a] - origin[a]) > 0.01 for a in "xyz")):
        return None
    expected = row.get("expected_condition") or {}
    # 旧桥接仅记录短选址未完成，要求起止位置相同。新回执区分无选址和有选址但不可达。
    old_search = data.get("reason") == "blocked" and str(row.get("result_detail") or "").endswith(
        "脚下和短干路都没有满足逐格检查的地下庇护所位置")
    if (not row.get("action_id") or row.get("goal_id") != "stage:s5" or row.get("tool") != "make_shelter"
            or row.get("method_key") != key or row.get("arguments") != args or row.get("status") != "blocked"
            or row.get("receipt_confirmed") is not True or data.get("started") is not True
            or (data.get("admission") or {}).get("started") is False
            or not (old_search or data.get("reason") == "shelter_no_site")
            or expected.get("type") != "sealed_camp" or expected.get("night_wood_day") != day
            or tuple(expected.get("cell") or ()) != cell or row.get("baseline_world_id") != state["world_id"]
            or end.get("world_id") != state["world_id"] or end.get("day") != day
            or str(end.get("dimension")).removeprefix("minecraft:") != "overworld"
            or any(math.floor(old[a]) != math.floor(feet[a]) for a in "xyz")):
        return None
    if expected.get("site") == S5_FOOD_REARM:
        rule["site"] = S5_FOOD_REARM
    wider = StepSpec("沿最多八步干路找能封顶的地下庇护所", "make_shelter", {**args, "wider_search": True},
                     rule, retries=1, timeout_s=60, effect_class="replan")
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    return wider if failures.get(key) and not failures.get(late_method_key("S5", wider)) else None


def _s5_shore_closing(state: dict, ledger: dict) -> bool:
    # 找新岸的准入在 9000 刻结束。已到岸且还没有口粮时，提早就地避难，次日再出营。
    if (ledger.get("stage") != "S5" or not ledger.get("s5_rebuilding_field_gear")
            or state.get("is_day") is not True or type(state.get("time")) is not int
            or not 9000 <= state["time"] <= 10000 or type(state.get("day")) is not int
            or type(state.get("food")) not in (int, float) or not 0 < state["food"] < 10
            or state.get("nearby_food_animal") is not False
            or any(inventory_count(state.get("inventory") or {}, item) for item in FOOD_ITEMS)):
        return False
    shelter = state.get("shelter") or {}
    camped = shelter.get("inside") is True and shelter.get("sealed") is True
    if not _position(state.get("position")) or type(state.get("revision")) is not int or state["revision"] <= 0:
        return False
    for row in reversed((ledger.get("action_history") or [])[-4:]):
        data = row.get("result_data") or {}
        rule = row.get("expected_condition") or {}
        observed = _fresh_terminal_observation(row, data) or {}
        if (not row.get("action_id") or row.get("goal_id") != "stage:s5" or row.get("receipt_confirmed") is not True
                or row.get("terminal_saved") is not True or not row.get("session_id")
                or not row.get("baseline_world_id") == observed.get("world_id") == state.get("world_id")
                or observed.get("day") != state["day"] or not dry_overworld_surface(observed)
                or type(observed.get("revision")) is not int or type(row.get("revision")) is not int
                or data.get("state_revision") != row["revision"]
                or any(data.get(k, row.get(k)) != row.get(k) for k in ("action_id","tool","goal_id","session_id"))
                or row["session_id"] == state.get("session_id") and observed["revision"] > state["revision"]
                or not _position(observed.get("position"))):
            return False
        if camped:
            center = shelter.get("position")
            if (not _position(center) or shelter.get("size") != 3
                    or any(abs(center[a] - observed["position"][a]) > 5 for a in "xyz")
                    or any(abs(center[a] - state["position"][a]) > 2 for a in "xyz")):
                return False
        elif not _same_hunt_footing(observed["position"], state["position"]):
            return False
        if (row.get("tool") == "make_shelter" and row.get("status") == "rejected_before_start"
                and data.get("started") is False and rule.get("site") == S5_FOOD_REARM
                and rule.get("type") == "sealed_camp" and rule.get("night_wood_day") == state["day"]
                and data.get("reason") == "stale_observation" and (data.get("admission") or {}).get("started") is False
                and (row.get("arguments") or {}).get("ground_only") is True):
            continue
        survey = data.get("relocation") or {}
        scans = survey.get("bridge_scans") or []
        return (row.get("tool") == "explore_mining_site" and row.get("status") == "blocked"
                and data.get("started") is True and (data.get("admission") or {}).get("started", True) is True
                and data.get("reason") == "blocked" and bool(rule.get("origin"))
                and row.get("method_key") == f"s5:{S5_FOOD_REARM}:bridge:explore_mining_site:{rule['origin']}"
                and (row.get("arguments") or {}).get("food_bridge") is True and rule.get("site") == S5_FOOD_REARM
                and rule.get("food_bridge") is True and rule.get("item") == "food"
                and survey.get("attempted_positions") == [] and data.get("food_bridge") is None
                and survey.get("destination") is None and isinstance(scans, list) and len(scans) == 3
                and all(isinstance(scan,dict) and scan.get("settled") is True for scan in scans)
                and _position(scans[1].get("approach"))
                and all(math.floor(observed["position"][k]) == scans[1]["approach"][k] for k in "xyz"))
    return False


def s5_hungry_ground_camp(state: dict, ledger: dict) -> StepSpec | None:
    # 没有口粮时仍可在脚下或附近短干路挖避难点，不解锁夜间远行、扩圈或一般施工。
    food, health, feet = state.get("food"), state.get("health"), state.get("position")
    bag, access = state.get("inventory") or {}, state.get("surface_access") or {}
    if (ledger.get("stage") != "S5" or type(food) not in (int, float) or not 0 < food < 12
            or type(health) not in (int, float) or not 14 <= health <= 20
            or not (state.get("is_day") is False or _hunt_closing(state) or _s5_shore_closing(state, ledger))
            or type(state.get("day")) is not int
            or not state.get("world_id") or not state.get("session_id") or not _position(feet)
            or (state.get("is_day") is False and (state.get("resource_sites") or {}).get("sleep_bed"))
            or state.get("alive") is not True or state.get("ready") is not True or state.get("on_fire") is not False
            or not dry_overworld_surface(state) or access.get("settled_dry_footing") is not True or access.get("in_water")
            or (state.get("shelter") or {}).get("inside") or state.get("shelter_position_inside") is True
            or state.get("overworld_search_hostiles") != [] or state.get("overworld_mining_hostiles") != []
            or safety_holds_executor(state) or _danger_now(state) or (state.get("executor") or {}).get("active_action_id")
            or any(inventory_count(bag, item) for item in FOOD_ITEMS)):
        return None
    # 与桥接的 returnableRoof 取交集，竹板不可作顶盖，花岗岩等仅能作顶盖。
    roofs = S2_SHELTER_BLOCKS - {"bamboo_planks"}
    steps = roofs - {"andesite", "granite", "diorite"}
    if sum(inventory_count(bag, item) for item in roofs) < 4 or max(inventory_count(bag, item) for item in steps) < 3:
        return None
    step = StepSpec("无口粮，先就近挖可回升的地下营地", "make_shelter",
                    {"size": 3, "use_ground": True, "ground_only": True},
                    {"type": "sealed_camp", "night_wood_day": state["day"], "site": "s5_hungry_camp",
                     "cell": tuple(math.floor(feet[a] / 8) for a in "xyz")}, retries=1, timeout_s=60, effect_class="replan")
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    return None if failures.get(late_method_key("S5", step)) else step


def _s5_night_exposure(work: StepSpec | None, state: dict, ledger: dict) -> StepSpec | None:
    shelter = state.get("shelter") or {}
    if shelter.get("inside") is True and shelter.get("sealed") is True:
        ledger["late_game_wait_reason"] = "在已确认封闭的庇护所里等天亮，再继续补给"
        return None
    surface = state.get("surface_access") or {}
    feet = state.get("position")
    food, health = state.get("food"), state.get("health")
    if (safety_holds_executor(state) or _danger_now(state)
            or state.get("overworld_mining_hostiles") != []
            or state.get("overworld_search_hostiles") != []):
        ledger["late_game_wait_reason"] = "等待安全控制交还执行权或确认附近威胁已离开"
        return None
    if (not _position(feet) or state.get("ready") is not True or state.get("alive") is not True
            or state.get("on_fire") is not False or surface.get("dry_footing") is not True
            or surface.get("in_water") or (state.get("executor") or {}).get("active_action_id")
            or type(food) not in (int, float) or not 12 <= food <= 20
            or type(health) not in (int, float) or not 14 <= health <= 20):
        ledger["late_game_wait_reason"] = "复查夜间脚位和生存状态，再决定是否能就地行动"
        return None

    night = {"night_wood_day": state.get("day"), "cell": tuple(math.floor(feet[a] / 8) for a in "xyz")}
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    local = None
    if work and work.tool == "craft":
        local = replace(work, verify={**work.verify, **night}, retries=1, timeout_s=30)
    elif work and work.tool == "mine_collect" and work.arguments.get("block") in {"wood_log", "stone"}:
        args = {**work.arguments, "range": 8, "within_reach": True}
        if args["block"] == "wood_log":
            args["surface_wood"] = True
        local = replace(work, description="确认周围安全，只采伸手够得到的材料", arguments=args,
                        verify={**work.verify, **night}, retries=1, timeout_s=25)
    if local and not failures.get(late_method_key("S5", local)):
        return local
    stock = sum(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS)
    if stock:
        args = {"size": 3, "use_ground": True}
        if stock < _SURFACE_CAMP_BLOCKS or failures.get(late_method_key("S5", _surface_camp(state))):
            # 缺料或当日地面施工已经失败时，不让桥接走到另一处再尝试地面搭建。
            args["ground_only"] = True
        camp = StepSpec("检查脚下是否能封出小庇护所", "make_shelter", args,
                        {"type": "sealed_camp", **night}, retries=1, timeout_s=40, effect_class="replan")
        if not failures.get(late_method_key("S5", camp)):
            return camp
        if wider := s5_wider_ground_camp(state, ledger):
            return wider
    if surface.get("connected_land") is True:
        route = StepSpec("沿已连通的短干路离开露天停点", "explore_mining_site",
                          {"min_distance": 8, "avoid_positions": [feet], "connected_route": True,
                           "surface_route": True, "prefer_higher_ground": True},
                          {"type": "late_threat_relocation", "min_distance": 8, "mining_threat": True, **night},
                          retries=1, timeout_s=45, effect_class="replan")
        if not failures.get(late_method_key("S5", route)):
            return route
    ledger["late_game_block_reason"] = "夜间当前位置缺少可用材料、封闭庇护所或已确认的干路"
    return None


def _s5_exit_retreat(state: dict, ledger: dict) -> StepSpec | None:
    if (str(state.get("dimension") or "").removeprefix("minecraft:") != "overworld"
            or not isinstance(state.get("health"), (int, float)) or not math.isfinite(state["health"])
            or state["health"] <= 10
            or (state.get("surface_access") or {}).get("in_water")):
        return None
    feet = state.get("position") or {}
    for row in reversed((ledger.get("action_history") or [])[-12:]):
        if not row.get("receipt_confirmed"):
            continue
        rule = row.get("expected_condition") or {}
        if row.get("status") == "succeeded" and (
            rule.get("type") == "late_threat_relocation" or rule.get("site") == S5_COVERED_EXIT_ASCENT
        ):
            break
        if row.get("tool") != "goto" or row.get("status") != "preempted":
            continue
        data = row.get("result_data") or {}
        safety = data.get("safety_interruption") or {}
        terminal = _fresh_terminal_observation(row, data) or {}
        same_session = terminal.get("session_id") == state.get("session_id")
        hazard = safety.get("position") or {}
        target = row.get("arguments") or {}
        method_key = str(row.get("method_key") or "")
        target_y = target.get("y")
        hazard_y = hazard.get("y")
        ascending = (isinstance(target_y, (int, float)) and isinstance(hazard_y, (int, float))
                     and target_y - hazard_y >= 2)
        if not (method_key.startswith("s5:surface_exit:") or (method_key == "s5:goto:default" and ascending)):
            continue
        if (not terminal or str(terminal.get("dimension") or "").removeprefix("minecraft:") != "overworld"
                or data.get("preempt_cause") != "safety_priority" or not safety.get("safety_action_id")
                or safety.get("event") not in {"hostile_nearby", "damage"}
                or (safety["event"] == "damage" and not safety.get("source_name"))
                or (not same_session and not state.get("overworld_mining_hostiles"))
                or not all(isinstance(p, dict) and all(isinstance(p.get(k), (int, float)) and math.isfinite(p[k])
                                                      for k in "xyz") for p in (hazard, feet))
                or math.dist([hazard[k] for k in "xyz"], [feet[k] for k in "xyz"]) >= 12):
            continue
        return StepSpec("先撤离有敌怪的地表出口，再继续找水和岩浆", "explore_mining_site",
                        {"min_distance": 8, "avoid_positions": [hazard], "covered_escape": True},
                        {"type": "late_threat_relocation", "min_distance": 8},
                        retries=1, timeout_s=160, effect_class="replan")
    return None


def s5_dry_surface_retreat(state: dict, failure: dict) -> StepSpec | None:
    data = failure.get("result_data") or {}
    rule = failure.get("expected_condition") or {}
    args = failure.get("arguments") or {}
    terminal = _fresh_terminal_observation(failure, data) or {}
    hazard = next(iter(args.get("avoid_positions") or []), None)
    feet, last = state.get("position"), terminal.get("position")
    if (failure.get("tool") != "explore_mining_site" or failure.get("status") not in {"failed", "blocked"}
            or failure.get("receipt_confirmed") is not True or rule.get("type") != "late_threat_relocation"
            or args.get("covered_escape") is not True or data.get("reason") != "no_safe_excavation"
            or not terminal.get("overworld_mining_hostiles") or not dry_overworld_surface(terminal)
            or not dry_overworld_surface(state) or not all(_position(pos) for pos in (feet, last, hazard))
            or not state.get("session_id") or (state.get("executor") or {}).get("active_action_id")
            or safety_holds_executor(state) or state.get("on_fire") is not False
            or not (state.get("health") or 0) >= 16 or not (state.get("food") or 0) >= 14
            or math.dist(tuple(feet[a] for a in "xyz"), tuple(last[a] for a in "xyz")) > 8
            or feet["y"] - hazard["y"] < 2):
        return None
    # 地面已经有落脚点，改用已加载的干路离开洞口，桥接仍负责逐格避敌。
    return StepSpec("已经上地面，沿另一条干路绕开有敌怪的洞口", "explore_mining_site",
                    {"min_distance": 8, "avoid_positions": [hazard], "covered_escape": True,
                     "connected_route": True, "surface_route": True, "allow_supported_drop": True},
                    {"type": "late_threat_relocation", "site": S5_DRY_SURFACE_RETREAT, "min_distance": 8,
                     "mining_threat": True},
                    retries=1, timeout_s=120, effect_class="replan")


def s5_supply_ascent_detour(state: dict, ledger: dict) -> StepSpec | None:
    position = state.get("position")
    surface = state.get("surface_access") or {}
    health, food = state.get("health"), state.get("food")
    if (not _position(position) or state.get("ready") is not True or state.get("alive") is not True
            or str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or surface.get("covered_footing") is not True or surface.get("in_water")
            or state.get("is_day") is not True or _hunt_closing(state) or _danger_now(state) or state.get("on_fire")
            or state.get("overworld_mining_hostiles") != [] or type(health) not in (int, float) or health <= 10
            or type(food) not in (int, float) or food < 8 or not math.isfinite(health) or not math.isfinite(food)):
        return None

    def same_pocket(p: Any) -> bool:
        return (_position(p) and abs(p["y"] - position["y"]) <= 1
                and math.hypot(p["x"] - position["x"], p["z"] - position["z"]) < 8)

    blocked_cells = {}
    filled = False
    history = ledger.get("action_history") or []
    for row in reversed(history[-40:]):
        if row.get("receipt_confirmed") is not True or row.get("status") == "rejected_before_start":
            continue
        args = row.get("arguments") or {}
        rule = row.get("expected_condition") or {}
        if rule.get("site") == "s5_supply_ascent_detour" and same_pocket(row.get("baseline_position")):
            return None
        data = row.get("result_data") or {}
        if (row.get("tool") != "strip_mine" or not args.get("rise") or row.get("status") not in {"blocked", "failed"}
                or not str(row.get("method_key")).startswith("s5:ascent:") or data.get("reason") != "no_safe_ascent"):
            continue
        stop = _fresh_terminal_observation(row, data) or {}
        reference = stop.get("position")
        if str(stop.get("dimension")).removeprefix("minecraft:") != "overworld" or not same_pocket(reference):
            continue
        cell = tuple(math.floor(reference[a]) for a in "xyz")
        blocked_cells[cell] = dict(zip("xyz", cell))
        filled |= args.get("fill_gaps") is True
    if not filled:
        return None
    return StepSpec("沿原干地台阶换到未尝试的上行位置", "explore_mining_site",
                    {"min_distance": 8, "connected_route": True, "prefer_higher_ground": True,
                     "avoid_positions": list(blocked_cells.values())[:8]},
                    {"type": "surface_ascent_relocation", "min_distance": 8, "site": "s5_supply_ascent_detour"},
                    retries=0, timeout_s=90, effect_class="replan")


def _s5_return_to_portal(step: StepSpec, index: int | None, state: dict, ledger: dict) -> tuple[StepSpec | None, int | None]:
    def point(p: Any) -> tuple[int, int, int] | None:
        if isinstance(p, dict) and all(type(p.get(a)) in (float, int) and math.isfinite(p[a]) for a in "xyz"):
            return tuple(math.floor(p[a]) for a in "xyz")
        return None

    checkpoint = ledger.get("s5_portal_checkpoint") or {}
    transition = normalize_s5_portal_transition(checkpoint.get("transition")) or {}
    anchor = next((point(side["position"]) for side in transition.values()
                   if side["dimension"] == "minecraft:the_nether"), None)
    feet = point(state.get("position"))
    if feet is None or anchor is None or math.dist(feet, anchor) <= 12:
        radius = 16 if anchor is not None else step.arguments.get("radius", 32)
        return replace(step, arguments={**step.arguments, "radius": radius, "local_only": True}), index

    visited = set()
    tried = set()
    interrupted = set()
    return_origins = {p for value in ledger.get("s5_return_origins", []) if (p := point(value)) is not None}
    recent_trail = []
    for row in reversed(ledger.get("action_history") or []):
        if row.get("status") != "rejected_before_start":
            if (row.get("status") == "preempted" and row.get("receipt_confirmed") is True
                    and (row.get("result_data") or {}).get("preempt_cause") == "safety_priority"):
                interrupted.add(row.get("method_key"))
            else:
                tried.add(row.get("method_key"))
            if (row.get("expected_condition") or {}).get("site") == "s5_nether_portal_approach":
                origin = point(row.get("baseline_position"))
                if origin:
                    return_origins.add(origin)
        if row.get("receipt_confirmed") is not True:
            continue
        terminal = row.get("terminal_observation") or {}
        if str(terminal.get("dimension")).removeprefix("minecraft:") != "the_nether":
            continue
        if row.get("tool") == "nether_travel" and row.get("status") == "succeeded":
            break
        route = ((row.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
        if str(route.get("dimension")).removeprefix("minecraft:") == "the_nether":
            visited.update(filter(None, map(point, route.get("visited") or [])))
        route_section = {"collect_blaze_rods": "patrol", "hunt_enderman": "pearl_search"}.get(row.get("tool"))
        if route_section:
            data = row.get("result_data") or {}
            fresh = _fresh_terminal_observation(row, data)
            if fresh and fresh.get("dimension") == terminal.get("dimension") and fresh.get("alive") is True:
                patrol = (data.get(route_section) or {}).get("visited") or []
                segment = [p for value in patrol if (p := point(value)) is not None]
                # 巡查一次可经过上百格，保留有间距的实走点和终点供返程重新验路。
                previous = None
                for p in reversed(segment):
                    if previous is None or math.dist(previous, p) >= 3:
                        recent_trail.append(p)
                        visited.add(p)
                        previous = p
        landing = point(terminal.get("position"))
        if landing and (row.get("status") == "succeeded" or row.get("tool") == "raid_fortress"):
            visited.add(landing)

    trail = list(reversed(recent_trail[:256])) + [p for value in ledger.get("s5_fortress_footsteps", []) if (p := point(value)) is not None]
    visited.update(trail)
    unavailable = tried | interrupted

    def approach(target: tuple, toward: bool = False) -> StepSpec:
        p = dict(zip("xyz", target))
        return StepSpec("沿已走过的下界路标返回原门" if not toward else "沿已加载的下界干地向原门靠近", "goto",
                        {**p, "nether_safe": True, "nether_toward": toward},
                        {"type": "position", "target": p, "radius": math.dist(feet, target) - 4 if toward else 2,
                         "dimension": "the_nether", "site": "s5_nether_portal_approach"},
                        retries=1, timeout_s=90, effect_class="replan")

    # 用已落脚的点连接返程；每一段都由 Bridge 重查脚下干地与可达性。
    nearby = {p for p in visited if 8 <= math.dist(feet, p) <= 22
              and abs(feet[0] - p[0]) + abs(feet[2] - p[2]) <= 26}
    frontier = {p for p in visited if math.dist(p, anchor) <= 10}
    remaining = visited - frontier
    waypoints = []
    while frontier and nearby:
        for p in sorted(frontier & nearby, key=lambda p: (math.dist(feet, p), p)):
            waypoints.append(p)
        if len(waypoints) == len(nearby):
            break
        frontier = {p for p in remaining if any(math.dist(p, neighbor) <= 22 for neighbor in frontier)}
        remaining -= frontier

    # 旧存档不一定能连到几百格外的门。先沿当前一段已走的走廊倒着走，允许转角先远离门。
    for p in trail:
        if math.dist(feet, p) < 3:
            break
        if p in nearby and p not in waypoints:
            waypoints.append(p)
    direct = approach(anchor, toward=True)
    direct_key = late_method_key("S5", direct, state["position"])
    hostiles = state.get("nether_mining_hostiles")
    unsafe_return = bool(hostiles) or direct_key in interrupted or (isinstance(state.get("health"), (int, float)) and state["health"] <= 10)
    # 安全抢占不能证明这段地形无路。眼下只能迈出一格也先脱离火力，让 Bridge 逐格重查。
    def short_retreat(target: tuple) -> StepSpec:
        p = dict(zip("xyz", target))
        # 敌人真正离开、换种类或跨过距离带后可重查掩体；单纯刷新 revision 不触发重试。
        contacts = "unknown"
        if isinstance(hostiles, list):
            contacts = ",".join(sorted({f"{h['name']}:{int(h['distance'] // 4)}" for h in hostiles
                                       if isinstance(h, dict) and isinstance(h.get("name"), str)
                                       and type(h.get("distance")) in (int, float) and math.isfinite(h["distance"])})) or "clear"
        return StepSpec("沿下界干地向返程路标或掩体短撤", "goto",
                        {**p, "nether_safe": True, "nether_toward": True, "nether_retreat": True,
                         "nether_avoid": [dict(zip("xyz", q)) for q in sorted(return_origins) if q != feet]},
                        {"type": "s5_nether_short_retreat", "site": "s5_nether_portal_approach",
                         "contacts": contacts}, retries=1, timeout_s=30, effect_class="replan")

    if unsafe_return:
        for target in dict.fromkeys([*waypoints, anchor]):
            retreat = short_retreat(target)
            if late_method_key("S5", retreat, state["position"]) not in unavailable:
                return retreat, None
        ledger["late_game_wait_reason"] = "当前撤离方向均未确认安全落脚，等敌情、干地或位置变化后重新验路"
        return None, None
    for p in waypoints:
        move = approach(p)
        if late_method_key("S5", move, state["position"]) not in unavailable:
            return move, None

    # 旧存档可能只有门址。由 Bridge 在当前已加载的干地中选一小段，收据必须验证实际靠近。
    move = direct
    if direct_key not in unavailable:
        return move, None
    # 岩台拐角可能需要横移或暂时远离门。只选本轮没从那里试过的实测干地。
    detour = replace(move, description="沿已加载干地绕开返门岔路",
                     arguments={**move.arguments, "nether_avoid": [dict(zip("xyz", p)) for p in sorted(return_origins)]},
                     verify={"type": "s5_nether_portal_detour", "site": "s5_nether_portal_approach",
                             "threat_free": state.get("nether_mining_hostiles") == []})
    if late_method_key("S5", detour, state["position"]) not in unavailable:
        return detour, None
    retreat = short_retreat(anchor)
    if state.get("nether_footing") and late_method_key("S5", retreat, state["position"]) not in unavailable:
        return retreat, None
    ledger["late_game_wait_reason"] = "已检查返门路段与本地短撤方向，等待地形或敌情出现新的安全通路"
    return None, None


def s5_furnace_retreat(state: dict, ledger: dict) -> StepSpec | None:
    feet = state.get("position")
    access = state.get("surface_access") or {}
    health = state.get("health")
    if (str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or not _position(feet) or access.get("covered_footing") is not True or access.get("in_water")
            or state.get("is_day") is not True or state.get("on_fire") or _danger_now(state)
            or type(health) not in (int, float) or not math.isfinite(health) or health <= 10
            or state.get("overworld_mining_hostiles") != []
            or not state.get("overworld_search_hostiles")):
        return None
    for row in reversed((ledger.get("action_history") or [])[-24:]):
        prior = row.get("baseline_position")
        if ((row.get("expected_condition") or {}).get("site") == S5_FURNACE_RETREAT
                and row.get("status") != "rejected_before_start" and row.get("receipt_confirmed") is True
                and _position(prior) and math.dist([feet[a] for a in "xyz"], [prior[a] for a in "xyz"]) < 4):
            return None
    return StepSpec("先沿干地撤出开炉警戒区", "explore_mining_site",
                    {"min_distance": 8, "avoid_positions": [dict(feet)], "furnace_threat_recovery": True},
                    {"type": "late_threat_relocation", "min_distance": 8, "site": S5_FURNACE_RETREAT},
                    retries=0, timeout_s=100, effect_class="replan")


def prepare_late_action(step: StepSpec | None, index: int | None, state: dict, ledger: dict) -> tuple[StepSpec | None, int | None]:
    ledger.pop("late_game_wait_reason", None)
    if (ledger.get("stage") == "S5" and step is not None
            and step.tool in {"goto", "eat_if_hungry", "hunt_animal", "collect_obsidian", "strip_mine"}):
        retreat = _s5_exit_retreat(state, ledger)
        if retreat:
            return retreat, None
        if step.tool == "hunt_animal" and (detour := s5_supply_ascent_detour(state, ledger)):
            return detour, None
    if step is None:
        return None, index
    if dusk := _s5_low_health_dusk(step, state, ledger):
        return dusk, None
    if (ledger.get("stage") == "S5" and step.tool == "smelt_batch"
            and str(state.get("dimension") or "").removeprefix("minecraft:") == "overworld"
            and state.get("overworld_search_hostiles")):
        retreat = s5_furnace_retreat(state, ledger)
        if retreat:
            return retreat, None
        ledger["late_game_wait_reason"] = "等开炉警戒区清空，再继续熔炼"
        return None, None
    if (ledger.get("stage") == "S5" and state.get("on_fire") is True
            and str(state.get("dimension") or "").removeprefix("minecraft:") == "the_nether"
            and step.tool in {"collect_blaze_rods", "fight_blaze", "raid_fortress"}):
        ledger["late_game_wait_reason"] = "身上仍在燃烧，先由本地反射举盾撤离，火熄灭后再接敌"
        return None, None
    if ledger.get("stage") == "S5" and step.tool == "nether_travel" and step.arguments.get("mode") == "exit":
        return _s5_return_to_portal(step, index, state, ledger)
    if (ledger.get("stage") == "S5" and step.tool == "eat_if_hungry"
            and str(state.get("dimension") or "").removeprefix("minecraft:") == "the_nether"
            and state.get("nether_mining_hostiles")):
        ledger["late_game_wait_reason"] = "身边有敌怪，等安全控制脱离接触再进食"
        return None, None
    if step.tool == "hunt_animal" and str(state.get("dimension") or "").removeprefix("minecraft:") == "overworld":
        shelter = state.get("shelter") or {}
        camped = shelter.get("inside") is True and shelter.get("sealed") is True
        evening = state.get("is_day") is False or _hunt_closing(state)
        if not evening and _s5_shore_closing(state, ledger):
            if camped:
                ledger["late_game_wait_reason"] = "已在岸边封闭掩体，天亮后出营补粮"
                return None, None
            if nearby_camp := s5_hungry_ground_camp(state, ledger):
                return nearby_camp, None
        if camped and not evening and state.get("is_day") is True:
            return StepSpec("天亮后离开庇护所补粮", "leave_shelter", {"range": 3}, {"type": "outside_shelter"},
                            retries=1, timeout_s=90, effect_class="replan"), None
        if evening and not _danger_now(state):
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            if state.get("is_day") is False and (state.get("resource_sites") or {}).get("sleep_bed"):
                sleep = StepSpec("在已观察到的床上过夜", "sleep_safe", {"range": 32},
                                 {"type": "daylight", "min_health": 1, "camp_day": state.get("day")},
                                 retries=1, timeout_s=90, effect_class="replan")
                if not failures.get(late_method_key(ledger.get("stage", ""), sleep)):
                    return sleep, None
            if camped:
                ledger["late_game_wait_reason"] = "已在封闭庇护所内，天亮后开出口补粮"
                return None, None
            if nearby_camp := s5_hungry_ground_camp(state, ledger):
                return nearby_camp, None
            access = state.get("surface_access") or {}
            stock = sum(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS)
            camp = _surface_camp(state)
            camp_failed = failures.get(late_method_key(ledger.get("stage", ""), camp))
            if not camp_failed and stock >= _SURFACE_CAMP_BLOCKS and access.get("connected_land") is True and not access.get("in_water"):
                return camp, None
            # 天黑前已有封顶材料，就检查附近的地下避难点，不等地面搭建先失败。
            if (ledger.get("stage") == "S5" and dry_overworld_surface(state)
                    and (state.get("is_day") is False or camp_failed or 0 < stock < _SURFACE_CAMP_BLOCKS)):
                work = None
                inventory = state.get("inventory") or {}
                if (state.get("is_day") is False and ledger.get("s5_rebuilding_field_gear")
                        and (state.get("food") or 0) >= 18
                        and not any(inventory_count(inventory, item) for item in S3_MINING_PICKAXES)):
                    # 饱食充足时先就地恢复工具，额外储备等安全时再补。
                    work = _s5_pick_replacement(inventory, _nearby_crafting_table(state))
                return _s5_night_exposure(work, state, ledger), None
    foraging = (ledger.get("stage") == "S5" and step.tool == "mine_collect"
                and step.arguments.get("block") in ("red_mushroom", "brown_mushroom", "crimson_stem", "warped_stem")
                and str(state.get("dimension") or "").removeprefix("minecraft:") == "the_nether"
                and state.get("nether_mining_hostiles") == [])
    needs_health = not foraging and step.tool in {
        "hunt_animal", "hunt_material", "hunt_enderman", "raid_fortress", "collect_blaze_rods", "fight_dragon",
        "collect_obsidian", "collect_flint", "mine_collect", "safe_descend", "strip_mine", "explore_mining_site",
    }
    min_health = 16 if step.tool in {"collect_blaze_rods", "hunt_material"} else 10
    if needs_health and isinstance(state.get("health"), (int, float)) and state["health"] <= min_health:
        inventory = state.get("inventory") or {}
        if state.get("food", 20) < 20 and any(inventory_count(inventory, name) for name in FOOD_ITEMS):
            return StepSpec("先吃一份口粮恢复血量", "eat_if_hungry", {"threshold": 20, "count": 0},
                            {"type": "food", "min": min(20, math.floor(state["food"]) + 1)}, retries=2, timeout_s=60, effect_class="replan"), None
        if state.get("food", 20) < 18 and inventory_count(inventory, "rotten_flesh"):
            return StepSpec("缺粮且无法自然回血，吃一份腐肉应急", "eat", {"item": "rotten_flesh", "count": 1},
                            {"type": "food", "min": math.floor(state["food"]) + 1}, retries=1, timeout_s=25, effect_class="replan"), None
        surface = state.get("surface_access") or {}
        if step.tool == "hunt_animal" and (ascent := s5_emergency_food_exit(state, ledger)):
            return ascent, None
        if (step.tool == "hunt_animal" and state["health"] > 2 and state.get("food", 20) < 18
                and state.get("is_day") is True and not _hunt_closing(state) and state.get("nearby_food_animal") is True
                and not surface.get("in_water") and not (state.get("executor") or {}).get("safety_active")):
            return replace(step, arguments={**step.arguments, "radius": 24, "walk_only": True,
                                            "nearby_only": True, "min_health": 2},
                           retries=1, timeout_s=45), None
        if (ledger.get("stage") == "S5" and step.tool == "hunt_animal" and 2 < state["health"]
                and 12 <= state.get("food", 20) < 18 and state.get("nearby_food_animal") is False
                and state.get("is_day") is True and not _hunt_closing(state) and dry_overworld_surface(state)
                and state.get("on_fire") is False and surface.get("connected_land") is True
                and state.get("overworld_search_hostiles") == [] and not safety_holds_executor(state)
                and _position(state.get("position"))):
            nearby = replace(step, description="差一点饱食才能回血，沿已确认的短干路找一份食物",
                             arguments={**step.arguments, "radius": 24, "walk_only": True,
                                        "nearby_only": True, "short_dry_search": True, "min_health": 2},
                             retries=1, timeout_s=55)
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            history = (ledger.get("action_history") or [])[-12:]
            surveys = [row for row in history if row.get("receipt_confirmed") is True
                       and row.get("status") != "rejected_before_start"
                       and (row.get("arguments") or {}).get("short_dry_search") is True]
            if len(surveys) < 3 and not failures.get(late_method_key("S5", nearby, state["position"])):
                return nearby, None
            travelled = 0
            for row in surveys:
                start = row.get("baseline_position")
                end = (_fresh_terminal_observation(row, row.get("result_data") or {}) or {}).get("position")
                if _position(start) and _position(end) and math.hypot(end["x"] - start["x"], end["z"] - start["z"]) >= 3:
                    travelled += 1
            ascents = [row for row in history if row.get("receipt_confirmed") is True
                       and row.get("status") != "rejected_before_start"
                       and (row.get("arguments") or {}).get("emergency_food_ascent") is True]
            prior = (ascents[0].get("result_data") or {}) if len(ascents) == 1 else {}
            changed_route = prior.get("reason") == "no_safe_ascent" and (prior.get("lateral") or 0) > 0
            if travelled >= 2 and (not ascents or changed_route):
                return StepSpec("短干路没有食物，先确认侧路能接上台阶再出发",
                                "strip_mine", {"rise": 3, "clear_by_hand": True, "emergency_food_ascent": True},
                                {"type": "min_height", "y": math.floor(state["position"]["y"]) + 3},
                                retries=1, timeout_s=100, effect_class="replan"), None
        ledger["late_game_wait_reason"] = "血量不足，先由安全控制撤离并等待恢复"
        return None, None
    if ledger.get("stage") in {"S5", "S6"} and step.tool in {"hunt_material", "collect_flint"}:
        if (step.tool == "hunt_material" and str(state.get("dimension") or "").removeprefix("minecraft:") == "overworld"
                and (state.get("is_day") is False or _hunt_closing(state))):
            sites = (state.get("resource_sites") or {}).get("combat_materials") or {}
            nearby = state.get("overworld_mining_hostiles")
            if (step.arguments.get("item") == "string" and sites.get("local_spider") is True
                    and (state.get("health") or 0) >= 18 and not (state.get("surface_access") or {}).get("in_water")
                    and isinstance(nearby, list) and len(nearby) <= 1
                    and all(entry.get("name") in {"spider", "蜘蛛"} for entry in nearby)):
                close_spider = replace(step, arguments={**step.arguments, "radius": 26, "min_health": 16, "nearby_only": True},
                                       timeout_s=45)
                return close_spider, index
            camp = _late_material_night_camp(state, ledger)
            if camp:
                return camp, None
            ledger["late_game_wait_reason"] = "等天亮后沿干地寻找弓箭材料"
            return None, None
        latest = next((row for row in reversed(ledger.get("action_history") or [])
                       if row.get("status") != "rejected_before_start"), {})
        data = latest.get("result_data") or {}
        terminal = _fresh_terminal_observation(latest, data) or {}
        hazard, feet = terminal.get("position"), state.get("position")
        if (latest.get("tool") == "explore_mining_site" and latest.get("receipt_confirmed") is True
                and (latest.get("expected_condition") or {}).get("type") == "late_threat_relocation"
                and data.get("reason") in {"no_dry_retreat", "no_safe_excavation"}
                and state.get("overworld_mining_hostiles") and terminal.get("session_id") == state.get("session_id")):
            ledger["late_game_wait_reason"] = "原撤离路线走不通，等待敌怪位置有变化再尝试"
            return None, None
        if (latest.get("tool") in {"hunt_material", "collect_flint"} and latest.get("receipt_confirmed") is True
                and terminal.get("session_id") == state.get("session_id")
                and all(isinstance(p, dict) and all(isinstance(p.get(k), (int, float)) for k in "xyz") for p in (hazard, feet))
                and math.dist(tuple(hazard[k] for k in "xyz"), tuple(feet[k] for k in "xyz")) < 4):
            if data.get("reason") == "nearby_hostiles" and data.get("hostiles"):
                surface = state.get("surface_access") or {}
                arguments = {"min_distance": 8, "avoid_positions": [hazard], "covered_escape": True}
                if surface.get("connected_land") is True:
                    arguments["connected_route"] = True
                return StepSpec("撤离有敌怪的材料搜索点，再继续准备弓箭", "explore_mining_site",
                                arguments,
                                {"type": "late_threat_relocation", "min_distance": 8},
                                retries=1, timeout_s=160, effect_class="replan"), None
            if (data.get("reason") == "combat_safety_unobserved"
                    and isinstance(state.get("revision"), int) and state["revision"] <= terminal["revision"] + 3):
                ledger["late_game_wait_reason"] = "材料搜索缺少安全观察，等待新状态"
                return None, None
    if step.tool == "mine_collect" and step.arguments.get("block") == "stone" and (state.get("position") or {}).get("y", 64) < 0:
        target = step.arguments["count"]
        step = replace(step, arguments={**step.arguments, "block": "deepslate"},
                       verify={"type": "inventory", "items": {"cobbled_deepslate": target}})
    surface = state.get("surface_access") or {}
    overworld = str(state.get("dimension") or "").removeprefix("minecraft:") == "overworld"
    flint_exit = needs_new_worksite = False
    if step.tool == "collect_flint" and overworld:
        if ledger.get("stage") == "S5":
            crossing = _s5_flint_bank_recovery(state, ledger)
            if crossing is not None or ledger.get("late_game_wait_reason"):
                return crossing, None
        surface_step = _s5_flint_surface_step(step, state, ledger)
        if surface_step is not None:
            return surface_step, index if surface_step.tool == "collect_flint" else None
        has_gravel = inventory_count(state.get("inventory") or {}, "gravel") > 0
        site = _observed_gravel_worksite(state) if has_gravel else None
        if site:
            candidate = replace(step, verify={**step.verify, "gravel_worksite": site})
            key = late_method_key(ledger.get("stage", ""), candidate)
            if not _gravel_site_still_failed(ledger.get("action_history") or [], key, site, state):
                return candidate, index
        placement_checked = has_gravel and "gravel_worksite" in (state.get("resource_sites") or {})
        feet = state.get("position") or {}
        missing_worksite = False
        for row in reversed(ledger.get("action_history") or []):
            if not _flint_search_without_reachable_gravel(row):
                continue
            data = row.get("result_data") or {}
            observation = _fresh_terminal_observation(row, data) or {}
            if not observation:
                continue
            end = observation.get("position") or {}
            nearby_failure = (all(isinstance(p.get(k), (int, float)) and math.isfinite(p[k]) for p in (end, feet) for k in "xyz")
                              and math.dist(tuple(end[k] for k in "xyz"), tuple(feet[k] for k in "xyz")) < 6)
            # 已经带着砂砾上行时，路段终点和跨越高度网格不会改变放置条件。
            missing_worksite = (has_gravel and data.get("reason") == "gravel_no_dry_worksite"
                                and (data.get("gravel_search") or {}).get("broken") == 0
                                and observation.get("session_id") == state.get("session_id") and bool(end))
            if (nearby_failure or missing_worksite) and state.get("is_day") is False:
                ledger["late_game_wait_reason"] = "等天亮后换到干地处理砂砾"
                return None, None
            flint_exit = (missing_worksite or nearby_failure) and not surface.get("connected_land")
            break
        needs_new_worksite = placement_checked and missing_worksite
        follow_surface = needs_new_worksite and surface.get("connected_land") is True
        relocation = _material_search_relocation(step, state, ledger, missing_surface_worksite=follow_surface)
        if relocation:
            return relocation, None
        if follow_surface:
            ledger["late_game_wait_reason"] = "等待安全的地表路线或可处理砂砾的新位置"
            return None, None
    outdoor = flint_exit or step.tool in {"hunt_animal", "hunt_material", "hunt_enderman", "prepare_bow_arrows"} or (
        step.tool == "mine_collect" and step.arguments.get("block") == "wood_log"
        and not (step.verify.get("site") == S5_FOOD_REARM and step.arguments.get("within_reach") is True)
    ) or (
        step.tool == "goto" and step.verify.get("site") == "nether_portal_approach"
    )
    shelter = state.get("shelter") or {}
    camped = shelter.get("inside") is True and shelter.get("sealed") is True
    if outdoor and overworld and camped and state.get("is_day") is True and not _hunt_closing(state):
        return StepSpec("天亮后打开庇护所的出口", "leave_shelter", {"range": 3}, {"type": "outside_shelter"},
                        retries=1, timeout_s=90, effect_class="replan"), None
    if step.tool == "prepare_bow_arrows" and overworld and (state.get("is_day") is False or _hunt_closing(state)):
        inventory = state.get("inventory") or {}
        if camped:
            ledger["late_game_wait_reason"] = "留在封闭庇护所内，天亮后再做弓箭"
            return None, None
        camp = _late_material_night_camp(state, ledger)
        if camp:
            return camp, None
        needed_arrows = max(0, step.arguments["count"] - inventory_count(inventory, "arrow"))
        sticks = math.ceil(needed_arrows / 4) + (0 if inventory_count(inventory, "bow") else 3)
        planks = 2 * math.ceil(max(0, sticks - inventory_count(inventory, "stick")) / 4)
        if not (inventory_count(inventory, "crafting_table") or state.get("nearby_crafting_table")):
            planks += 4
        if planks and not any(inventory_count(inventory, plank) + 4 * inventory_count(inventory, log) >= planks
                              for plank, log in S3_WOOD_SOURCES):
            if (not inventory_count(inventory, "bow") and inventory_count(inventory, "stick") >= 3
                    and inventory_count(inventory, "string") >= 3 and inventory_count(inventory, "crafting_table")
                    and state.get("overworld_mining_hostiles") == [] and not _danger_now(state)):
                return action("craft", {"item": "bow", "count": 1}, {"bow": 1},
                              "用随身材料就地做弓", 45), None
            ledger["late_game_wait_reason"] = "弓箭材料已到手，等天亮再出门补木材"
            return None, None
    exit_position = surface.get("exit")
    route = None
    if outdoor and overworld and state.get("is_day") is True and _position(exit_position):
        target = dict(exit_position)
        arguments = dict(target)
        radius = 2.0
        if ledger.get("stage") == "S5":
            arguments["exact_surface"] = True
            target = {**target, "x": target["x"] + 0.5, "z": target["z"] + 0.5}
            radius = 0.8
        route = StepSpec("先到已观察的露天地面再搜索", "goto", arguments,
                         {"type": "position", "target": target, "radius": radius, "site": "surface_exit"},
                         retries=2, timeout_s=90, effect_class="replan")
    elif outdoor and overworld and surface.get("sky_light", 0) < 12 and _s3_needs_surface_route(state):
        ledger.pop("s3_preflight_terminal_reason", None)
        ledger.pop("s3_preflight_wait_reason", None)
        route = _s3_return_to_known_surface(state, ledger, staged_supply_route=True)
        if route is None:
            ledger["late_game_block_reason"] = ledger.get("s3_preflight_terminal_reason")
            ledger["late_game_wait_reason"] = ledger.get("s3_preflight_wait_reason")
            return None, None
    if (ledger.get("stage") == "S5" and step.tool == "mine_collect" and step.arguments.get("block") == "wood_log"
            and overworld and route is None and state.get("is_day") is False):
        return _s5_night_exposure(step, state, ledger), None
    if route is not None:
        for previous in reversed(ledger.get("action_history") or []):
            if previous.get("status") == "rejected_before_start":
                continue
            data = previous.get("result_data") or {}
            hazard = (data.get("observation") or {}).get("position") or {}
            position = state.get("position") or {}
            if (previous.get("tool") == "strip_mine" and previous.get("receipt_confirmed") is True
                    and data.get("reason") == "nearby_hostiles" and (previous.get("arguments") or {}).get("rise")
                    and all(isinstance(p.get(k), (int, float)) for p in (position, hazard) for k in "xyz")
                    and math.dist(tuple(position[k] for k in "xyz"), tuple(hazard[k] for k in "xyz")) < 6):
                return StepSpec("从敌怪把守的出口侧向撤离，再找上行路线", "explore_mining_site",
                                {"min_distance": 8, "avoid_positions": [hazard], "covered_escape": True},
                                {"type": "late_threat_relocation", "min_distance": 8}, retries=1, timeout_s=240,
                                effect_class="replan"), None
            break
        failures = (ledger.get("counters") or {}).get("method_failures") or {}
        if route.tool == "goto" and failures.get(late_method_key(ledger.get("stage", ""), route)) and not _danger_now(state):
            position = state["position"]
            rise = min(6, math.floor(route.arguments["y"]) - math.floor(position["y"]))
            if rise >= 2:
                dx, dz = route.arguments["x"] - position["x"], route.arguments["z"] - position["z"]
                direction = ("east" if dx > 0 else "west") if abs(dx) > abs(dz) else ("south" if dz > 0 else "north")
                args = {"rise": rise, "direction": direction}
                prior = f"{str(ledger.get('stage', '')).lower()}:ascent:{math.floor(position['y'])}"
                inventory = state.get("inventory") or {}
                if failures.get(prior) and not any(inventory_count(inventory, name) for name in (*S3_MINING_PICKAXES, "wooden_pickaxe", "golden_pickaxe")):
                    rise = min(rise, 2)
                    args.update(rise=rise, clear_by_hand=True)
                elif failures.get(prior) and inventory_count(inventory, "cobblestone") > 0:
                    args["fill_gaps"] = True
                return StepSpec("上行寻路失败，改挖有支撑的短阶梯", "strip_mine", args,
                                {"type": "min_height", "y": math.floor(position["y"]) + rise},
                                retries=1, timeout_s=160, effect_class="replan"), None
        return route, None
    if flint_exit and needs_new_worksite:
        relocation = _material_search_relocation(step, state, ledger, missing_surface_worksite=True)
        if relocation:
            return relocation, None
        ledger["late_game_wait_reason"] = "等待可上行的出口或可处理砂砾的新位置"
        return None, None
    if step.tool == "hunt_animal" and (state.get("is_day") is False or _hunt_closing(state)):
        ledger["late_game_wait_reason"] = (
            "尚未确认进入封闭庇护所，复查脚位与周围威胁"
            if ledger.get("stage") == "S5" and overworld else "等天亮后再寻找食物，保留狩猎预算"
        )
        return None, None
    if (ledger.get("stage") == "S5" and step.tool == "hunt_animal" and overworld
            and step.verify.get("site") != "s5_meal_stock"):
        relocation = _material_search_relocation(step, state, ledger)
        if relocation:
            return relocation, None
    if (step.tool == "hunt_animal" and overworld and ledger.get("stage") in {"S5", "S6"}
            and not step.arguments.get("walk_only") and surface.get("connected_land")):
        step = replace(step, arguments={**step.arguments, "walk_only": True})
    if step.tool == "hunt_animal" and step.arguments.get("walk_only"):
        failures = (ledger.get("counters") or {}).get("method_failures") or {}
        if failures.get(late_method_key(ledger.get("stage", ""), step)):
            step = replace(step, arguments={**step.arguments, "radius": 64})
    if step.tool == "hunt_material" and ledger.get("stage") in {"S5", "S6"}:
        relocation = _material_search_relocation(step, state, ledger)
        if relocation:
            return relocation, None
        bearing = step.arguments.get("search_heading")
        if bearing is None:
            bearing = _continuing_material_bearing(step, state, ledger)
        if bearing is not None:
            step = replace(step, arguments={**step.arguments, "search_heading": bearing})
    return step, index


def _material_search_relocation(step: StepSpec, state: dict, ledger: dict, *, missing_surface_worksite: bool = False) -> StepSpec | None:
    item = {"collect_flint": "flint", "hunt_animal": "food"}.get(step.tool, step.arguments.get("item"))
    sites = (state.get("resource_sites") or {}).get("combat_materials") or {}
    surface = state.get("surface_access") or {}
    if (item not in {"feather", "string", "flint", "food"} or (item != "flint" and sites.get(item)) or state.get("is_day") is not True
            or _danger_now(state) or state.get("overworld_mining_hostiles") != []
            or not (surface.get("connected_land") or surface.get("dry_footing"))):
        return None
    feet = state.get("position") or {}
    if not all(isinstance(feet.get(axis), (int, float)) and math.isfinite(feet[axis]) for axis in "xyz"):
        return None
    searched = {}
    if missing_surface_worksite:
        searched[(math.floor(feet["x"] / 8), math.floor(feet["z"] / 8))] = dict(feet)
    relocated = False
    local_failures = 0
    isolated_shore = False
    checkpoint = (ledger.get("late_material_relocation_after") or {}).get(item)
    for row in reversed((ledger.get("action_history") or [])[-32:]):
        search = (_flint_search_without_reachable_gravel(row) if item == "flint" else
                  row.get("tool") == "hunt_material" and (row.get("arguments") or {}).get("item") == item
                  and row.get("status") in {"partial", "failed"})
        rule = row.get("expected_condition") or {}
        if item == "food":
            search = row.get("tool") == "hunt_animal" and row.get("status") in {"partial", "failed"}
        visit = rule.get("type") == "late_material_relocation" and rule.get("item") == item
        if (visit and row.get("status") == "succeeded") or (checkpoint and row.get("action_id") == checkpoint):
            relocated = True
        if not (search or visit) or not row.get("receipt_confirmed"):
            continue
        observation = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
        end = observation.get("position") or {}
        if not all(isinstance(end.get(axis), (int, float)) and math.isfinite(end[axis]) for axis in "xyz"):
            continue
        if item == "flint" and abs(feet["y"] - end["y"]) > 8:
            continue
        distance = math.hypot(feet["x"] - end["x"], feet["z"] - end["z"])
        if search and not relocated and distance <= 16:
            local_failures += 1
        if visit and not relocated and distance <= 2:
            route = (row.get("result_data") or {}).get("relocation") or {}
            isolated_shore |= route.get("min_distance") == 32 and route.get("dry_ground_extent") == 0
        if distance <= 80:
            cell = (math.floor(end["x"] / 8), math.floor(end["z"] / 8))
            searched.setdefault(cell, end)
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    local_key = late_method_key(ledger.get("stage", ""), step, feet)
    if not missing_surface_worksite and local_failures < 2 and not (local_failures and failures.get(local_key, 0) >= 2):
        return None
    new_ground = item in {"feather", "food"} and (len(searched) >= 4 or not surface.get("connected_land"))
    minimum = (8 if isolated_shore else 32) if new_ground else 20
    args = {"min_distance": minimum, "connected_route": True, "surface_route": True,
            "avoid_positions": list(searched.values())[:12]}
    if new_ground:
        args["search_surface_bank"] = True
    if item == "flint" and ledger.get("stage") == "S5" and _s5_flint_travel_safe(state):
        # 普通干路优先。下两格前由 Bridge 验证落点及足够长的后续路线。
        args["allow_supported_drop"] = True
    return StepSpec("附近缺少食物，沿连通地面换一片区域" if item == "food" else "附近反复找不到弓箭材料，沿连通地面换一片区域", "explore_mining_site",
                    args, {"type": "late_material_relocation", "min_distance": minimum, "item": item},
                    retries=1, timeout_s=120, effect_class="replan")


def _continuing_material_bearing(step: StepSpec, state: dict, ledger: dict) -> float | None:
    current = state.get("position") or {}
    for row in reversed(ledger.get("action_history") or []):
        if (row.get("tool") != "hunt_material" or not row.get("receipt_confirmed")
                or (row.get("arguments") or {}).get("item") != step.arguments.get("item")):
            continue
        start = row.get("baseline_position") or {}
        terminal = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
        end = terminal.get("position") or {}
        if not all(isinstance(p.get(axis), (int, float)) and math.isfinite(p[axis])
                   for p in (current, start, end) for axis in "xz"):
            return None
        if math.hypot(current["x"] - end["x"], current["z"] - end["z"]) > 12:
            return None
        dx, dz = end["x"] - start["x"], end["z"] - start["z"]
        if math.hypot(dx, dz) >= 16:
            return math.atan2(dz, dx)
        previous = (row.get("arguments") or {}).get("search_heading")
        if isinstance(previous, (int, float)) and math.isfinite(previous):
            return (previous + 1.5 * math.pi) % (2 * math.pi) - math.pi
        return None
    return None


def action(tool: str, arguments: dict, items: dict, description: str, timeout: float = 250) -> StepSpec:
    return StepSpec(description, tool, arguments, {"type": "inventory", "items": items},
                    retries=2, timeout_s=timeout, effect_class="replan")


def ingot_dependency(inventory: dict, count: int, *, table_available: bool = False,
                     nearby_owned_furnace: bool | None = None) -> StepSpec | None:
    # 三种石材各有合法配方；只替换规划视图，真实背包和动作验收仍使用原物品。
    stone_inventory = dict(inventory)
    stone_inventory["cobblestone"] = max(inventory_count(inventory, name) for name in ("cobblestone", "cobbled_deepslate", "blackstone"))
    missing = max(0, count - inventory_count(inventory, "iron_ingot"))
    if not missing:
        return None
    if inventory_count(inventory, "raw_iron") < missing:
        if not any(inventory_count(inventory, item) for item in S3_MINING_PICKAXES):
            return early_craft(stone_inventory, "stone_pickaxe", table_available)
        return action("mine_collect", {"block": "iron_ore", "count": missing, "range": 64},
                      {"raw_iron": missing}, "按当前配方缺口补齐铁矿")
    if not has_furnace(inventory, nearby_owned=nearby_owned_furnace):
        return early_craft(stone_inventory, "furnace", table_available)
    fuel = max(S3_FUEL_BURN, key=lambda name: inventory_count(inventory, name) * S3_FUEL_BURN[name])
    capacity = math.floor(inventory_count(inventory, fuel) * S3_FUEL_BURN[fuel])
    if (not capacity and inventory_count(inventory, "wooden_pickaxe")
            and any(inventory_count(inventory, item) for item in S3_MINING_PICKAXES if item != "wooden_pickaxe")):
        fuel, capacity = "wooden_pickaxe", 1
    if not capacity:
        return early_planks({name: amount for name, amount in inventory.items()
                             if not name.startswith(("crimson_", "warped_"))}, 2, "熔炼燃料")
    batch = min(8, missing, capacity)
    return action("smelt_batch", {"item": "raw_iron", "count": batch, "output": "iron_ingot", "fuel": fuel},
                  {"iron_ingot": inventory_count(inventory, "iron_ingot") + batch}, "按净缺口熔炼铁锭")


S5_PREPARED_FOOD = ("cooked_beef", "cooked_porkchop", "cooked_mutton", "cooked_chicken", "cooked_rabbit",
                    "cooked_salmon", "cooked_cod", "bread", "baked_potato", "mushroom_stew", "rabbit_stew")
S5_TRAVEL_MEALS = 8


def _s5_keeps_last_mining_meal(state: dict, inventory: dict) -> bool:
    surface = state.get("surface_access") or {}
    health, food = state.get("health"), state.get("food")
    # 采集还没结束时，掩护里的最后一顿留到饱食或血量真正下降。遇险立即走正常补给。
    return (surface.get("covered_footing") is True and not surface.get("in_water")
            and state.get("overworld_mining_hostiles") == [] and state.get("ready") is True
            and state.get("alive") is True and state.get("on_fire") is False and not _danger_now(state)
            and type(health) in (int, float) and math.isfinite(health) and health >= 18
            and type(food) in (int, float) and math.isfinite(food) and food >= 17
            and inventory_count(inventory, "flint_and_steel") and inventory_count(inventory, "water_bucket")
            and any(inventory_count(inventory, item) for item in ("diamond_pickaxe", "netherite_pickaxe"))
            and sum(inventory_count(inventory, name) for name in FOOD_ITEMS) == 1
            and any(inventory_count(inventory, name) for name in S5_PREPARED_FOOD))


def s5_carried_kelp_meal(state: dict, ledger: dict) -> StepSpec | None:
    inventory = state.get("inventory") or {}
    kelp = inventory_count(inventory, "kelp")
    if not kelp or any(inventory_count(inventory, name) for name in FOOD_ITEMS):
        return None
    health, food = state.get("health"), state.get("food")
    surface, shelter = state.get("surface_access") or {}, state.get("shelter") or {}
    sheltered = shelter.get("inside") is True and shelter.get("sealed") is True and shelter.get("size") != 3
    daylight = state.get("is_day") is True and not _hunt_closing(state) and surface.get("dry_footing") is True
    if (state.get("ready") is not True or state.get("alive") is not True or state.get("on_fire") is not False
            or str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or not _position(state.get("position")) or safety_holds_executor(state)
            or (state.get("executor") or {}).get("active_action_id") or surface.get("in_water")
            or _danger_now(state) or state.get("overworld_search_hostiles") != [] or not (sheltered or daylight)
            or type(health) not in (int, float) or not 10 < health <= 20
            or type(food) not in (int, float) or not 10 <= food <= 20):
        return None

    # 只处理现成的原料与燃料；紧急补粮不另开采矿、伐木或狩猎任务。
    fuels = {name: math.floor(inventory_count(inventory, name) * burn)
             for name, burn in S3_FUEL_BURN.items()}
    fuel = max(fuels, key=fuels.__getitem__)
    target = min(8, kelp)
    step = None
    if fuels[fuel] < target and any(inventory_count(inventory, log) for plank, log in S3_WOOD_SOURCES if plank in fuels):
        wood = early_planks({name: count for name, count in inventory.items() if not name.startswith(("crimson_", "warped_"))},
                            math.ceil(target / S3_FUEL_BURN["oak_planks"]), "烘干海带")
        if wood and wood.tool == "craft" and wood.arguments["item"] in fuels:
            step = wood
    if step is None:
        if not fuels[fuel]:
            return None
        table = _nearby_crafting_table(state)
        if not has_furnace(inventory, nearby_owned=state.get("nearby_owned_furnace")):
            if inventory_count(inventory, "cobblestone") < 8:
                return None
            step = early_craft(inventory, "furnace", table)
            if step.tool != "craft":
                return None
        else:
            batch = min(target, fuels[fuel])
            step = action("smelt_batch", {"item": "kelp", "count": batch, "output": "dried_kelp", "fuel": fuel},
                          {"dried_kelp": batch}, "用已采海带和现成燃料烘制应急口粮", 150)
    step = replace(step, verify={**step.verify, "site": S5_CARRIED_KELP}, retries=1)
    failed = (ledger.get("counters") or {}).get("method_failures") or {}
    return step if failed.get(late_method_key("S5", step, state.get("position")), 0) < 2 else None


def sustenance(state: dict, *, reserve: int = 0, cook_for: int = 0) -> StepSpec | None:
    inventory = state.get("inventory") or {}
    food = state.get("food")
    if not isinstance(food, (int, float)):
        return None
    stock = sum(inventory_count(inventory, name) for name in FOOD_ITEMS)
    dimension = str(state.get("dimension") or "").removeprefix("minecraft:")
    overworld = dimension == "overworld"
    shelter = state.get("shelter") or {}
    surface = state.get("surface_access") or {}
    nearby_furnace = state.get("nearby_owned_furnace")
    mine_station = ((state.get("nearby_owned_crafting_table") is True or nearby_furnace is True) and _s3_needs_surface_route(state)
                    and surface.get("sky_light") == 0)
    sheltered_portal = ((state.get("resource_sites") or {}).get("nether_portal") and surface.get("sky_light") == 0
                        and state.get("overworld_mining_hostiles") == [])
    in_tight_shelter = shelter.get("inside") is True and shelter.get("size") == 3
    safe_to_cook = not in_tight_shelter and (
        (state.get("is_day") is True and not _hunt_closing(state))
        or (shelter.get("inside") is True and shelter.get("sealed") is True)
        or mine_station or sheltered_portal
    )
    health = state.get("health")
    nether_cook = dimension == "the_nether" and state.get("nether_mining_hostiles") == []
    if (((overworld and reserve and safe_to_cook) or nether_cook) and food >= 14 and isinstance(health, (int, float)) and health > 10
            and not (overworld and cook_for and state.get("overworld_mining_hostiles"))
            and not _danger_now(state) and not state.get("overworld_search_hostiles")
            and not (state.get("surface_access") or {}).get("in_water")
            and has_furnace(inventory, nearby_owned=nearby_furnace)):
        fuel = next((name for name in ("coal", "charcoal") if inventory_count(inventory, name) >= (1 if cook_for else 2)), None)
        meats = ("beef", "porkchop", "mutton", "chicken", "salmon", "cod")
        if cook_for:
            meats += ("rabbit",)
        raw = max(meats, key=lambda name: inventory_count(inventory, name))
        batch = min(8, inventory_count(inventory, raw))
        prepared = sum(inventory_count(inventory, item) for item in S5_PREPARED_FOOD)
        needs_cooking = (prepared < cook_for if cook_for
                         else not any(inventory_count(inventory, f"cooked_{name}") for name in meats))
        minimum_batch = 1 if cook_for and not prepared and food < 18 else 2
        if fuel and batch >= minimum_batch and needs_cooking:
            cooked = f"cooked_{raw}"
            return action("smelt_batch", {"item": raw, "count": batch, "output": cooked, "fuel": fuel},
                          {cooked: inventory_count(inventory, cooked) + batch}, "用现有熔炉和燃料烤制远行口粮")
    if food < 18 and stock:
        return StepSpec("行动前用现有食物恢复", "eat_if_hungry", {"threshold": 18, "count": 0},
                        {"type": "food", "min": min(18, math.floor(food) + 1)}, retries=2, timeout_s=60, effect_class="replan")
    if overworld and (stock < reserve or (food < 12 and not stock)):
        raw = sum(inventory_count(inventory, name) for name in ("beef", "porkchop", "mutton", "chicken", "rabbit"))
        arguments = {"count": raw + 1, "radius": 64, "min_health": 10}
        if food < 8 and not stock:
            arguments.update(radius=24, walk_only=True)
        return StepSpec("先取得一份新口粮，再按实际库存继续备粮", "hunt_animal", arguments,
                        {"type": "inventory_any", "items": sorted(FOOD_ITEMS), "count": stock + 1},
                        retries=2, timeout_s=250, effect_class="replan")
    return None


def _s5_nearby_food_stock(state: dict, ledger: dict) -> StepSpec | None:
    inventory = state.get("inventory") or {}
    surface = state.get("surface_access") or {}
    prepared = sum(inventory_count(inventory, item) for item in S5_PREPARED_FOOD)
    if (prepared >= S5_TRAVEL_MEALS or state.get("nearby_food_animal") is not True
            or state.get("is_day") is not True or _hunt_closing(state) or _danger_now(state)
            or state.get("overworld_mining_hostiles") != [] or (state.get("health") or 0) < 16
            or (state.get("food") or 0) < 18 or surface.get("in_water")
            or not (surface.get("dry_footing") or surface.get("connected_land"))
            or not has_furnace(inventory, nearby_owned=state.get("nearby_owned_furnace"))
            or not any(inventory_count(inventory, item) for item in ("coal", "charcoal"))):
        return None
    raw_names = ("beef", "porkchop", "mutton", "chicken", "rabbit")
    raw = sum(inventory_count(inventory, item) for item in raw_names)
    hunt = StepSpec("就近狩猎已观察到的动物，补齐下界战斗口粮", "hunt_animal",
                    {"count": raw + min(3, S5_TRAVEL_MEALS - prepared), "radius": 24, "walk_only": True,
                     "nearby_only": True, "min_health": 16},
                    {"type": "inventory_any", "items": list(raw_names), "count": raw + 1, "site": "s5_meal_stock"},
                    retries=1, timeout_s=55, effect_class="replan")
    key = late_method_key("S5", hunt, state.get("position"))
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    return None if failures.get(key) else hunt


def late_method_key(stage: str, step: StepSpec, position: dict | None = None) -> str:
    prefix = stage.lower()
    if "night_wood_day" in step.verify:
        x, y, z = step.verify["cell"]
        resource = step.arguments.get("item") or step.arguments.get("block")
        tool = f"{step.tool}:{resource}" if resource else step.tool
        if step.tool == "make_shelter" and step.arguments.get("wider_search") is True:
            tool += ":wider"
        return f"{prefix}:night_wood:{tool}:{step.verify['night_wood_day']}:{x}:{y}:{z}"
    if step.verify.get("site") == S5_CARRIED_KELP:
        item = step.arguments["item"]
        output = step.arguments.get("output")
        return f"{prefix}:carried_kelp:{item}:{output}" if output else f"{prefix}:carried_kelp:{item}"
    if step.verify.get("site") == _S5_FLINT_SURFACE:
        return f"{prefix}:flint_surface:{step.verify['leg']}:{step.verify['cell']}"
    if step.verify.get("site") == _S5_GRAVEL_RECOVERY:
        return f"{prefix}:gravel_recovery:{step.verify['gravel_failure']}:{step.verify['leg']}"
    if step.verify.get("site") == "s5_supply_ascent_detour":
        stop = step.arguments["avoid_positions"][0]
        return f"{prefix}:supply_ascent_detour:{stop['x']}:{stop['y']}:{stop['z']}"
    if step.verify.get("site") == "s5_nether_portal_approach" and position:
        start = tuple(math.floor(position[axis] / 4) for axis in "xyz")
        target = tuple(step.arguments[axis] for axis in "xyz")
        if step.verify.get("type") == "s5_nether_short_retreat":
            cell = tuple(math.floor(position[a]) for a in "xyz")
            return f"{prefix}:portal_retreat:{cell}:{target}:{step.verify['contacts']}"
        if step.verify.get("type") == "s5_nether_portal_detour":
            return f"{prefix}:portal_approach:{start}:{target}:detour:{step.verify['threat_free']}"
        return f"{prefix}:portal_approach:{start}:{target}:{bool(step.arguments.get('nether_toward'))}"
    if step.verify.get("type") == "late_threat_relocation":
        hazard = step.arguments["avoid_positions"][0]
        method = {S5_FURNACE_RETREAT: "furnace_retreat", S5_DRY_SURFACE_RETREAT: "dry_surface_retreat"}.get(
            step.verify.get("site"), "leave_threat")
        return f"{prefix}:{method}:{math.floor(hazard['x'] / 8)}:{math.floor(hazard['y'] / 4)}:{math.floor(hazard['z'] / 8)}"
    if step.verify.get("site") == S5_FOOD_REARM and step.verify.get("food_bridge"):
        return f"{prefix}:{S5_FOOD_REARM}:bridge:{step.tool}:{step.verify['origin']}"
    if step.verify.get("type") == "late_material_relocation":
        if (worksite := step.verify.get("wood_worksite")):
            return f"{prefix}:{S5_FOOD_REARM}:approach:{worksite}"
        site = step.arguments["avoid_positions"][0]
        key = f"{prefix}:relocate_material:{step.verify['item']}:{math.floor(site['x'] / 32)}:{math.floor(site['z'] / 32)}"
        return f"{key}:shore" if step.verify["min_distance"] == 8 else key
    if (step.verify.get("type") == "s5_portal_relocation" and position
            and all(isinstance(position.get(axis), (int, float)) and math.isfinite(position[axis]) for axis in "xz")):
        return f"{prefix}:portal_return:{math.floor(position['x'] / 16)}:{math.floor(position['z'] / 16)}"
    if "camp_day" in step.verify:
        return f"{prefix}:{step.tool}:day:{step.verify['camp_day']}"
    if step.tool == "goto" and step.verify.get("site") == "surface_exit":
        target = step.arguments
        return f"{prefix}:surface_exit:{math.floor(target['x'] / 8)}:{math.floor(target['y'] / 4)}:{math.floor(target['z'] / 8)}"
    if step.tool == "strip_mine" and step.arguments.get("rise"):
        key = f"{prefix}:ascent:{step.verify['y'] - step.arguments['rise']}"
        if step.arguments.get("clear_by_hand"):
            return key + ":hand"
        return key + ":fill" if step.arguments.get("fill_gaps") else key
    if step.verify.get("site") == S5_FOOD_REARM:
        if (worksite := step.verify.get("wood_worksite")):
            return f"{prefix}:{S5_FOOD_REARM}:return:{worksite}"
        if step.tool == "mine_collect" and _position(position):
            return (f"{prefix}:{S5_FOOD_REARM}:wood:{math.floor(position['x'] / 16)}:"
                    f"{math.floor(position['z'] / 16)}:{step.arguments['range']}")
        return f"{prefix}:{S5_FOOD_REARM}:{step.arguments.get('item', 'wood')}"
    if step.tool == "eat_if_hungry":
        return f"{prefix}:eat_to:{step.verify['min']}"
    if step.tool == "hunt_animal":
        if step.verify.get("site") == "s5_meal_stock" and position and all(
                isinstance(position.get(axis), (int, float)) and math.isfinite(position[axis]) for axis in "xz"):
            return f"{prefix}:meal_stock:{math.floor(position['x'] / 48)}:{math.floor(position['z'] / 48)}"
        if step.arguments.get("short_dry_search") and _position(position):
            return f"{prefix}:hunt_animal:dry:{math.floor(position['x'] / 4)}:{math.floor(position['z'] / 4)}:short"
        if step.arguments.get("nearby_only"):
            return f"{prefix}:hunt_animal:nearby:{step.verify['count']}"
        mode = "walking" if step.arguments.get("walk_only") else "stock"
        if mode == "walking" and step.arguments.get("radius", 24) > 24:
            mode = "walking_wide"
        key = f"{prefix}:hunt_animal:{mode}:{step.verify['count']}"
        if mode != "walking" and position and all(isinstance(position.get(axis), (float, int)) and math.isfinite(position[axis]) for axis in ("x", "z")):
            return f"{key}:area:{math.floor(position['x'] / 64)}:{math.floor(position['z'] / 64)}"
        return key
    if step.tool in {"collect_obsidian", "collect_blaze_rods"}:
        key = f"{prefix}:{step.tool}:stock:{step.arguments['count']}"
        if step.tool == "collect_blaze_rods" and position and all(
                isinstance(position.get(axis), (float, int)) and math.isfinite(position[axis]) for axis in ("x", "z")):
            return f"{key}:area:{math.floor(position['x'] / 32)}:{math.floor(position['z'] / 32)}"
        return key
    if step.tool == "collect_flint" and (site := step.verify.get("gravel_worksite")):
        return f"{prefix}:collect_flint:{site['kind']}:{site['x']}:{site['y']}:{site['z']}"
    if step.tool == "collect_flint" and position and all(
            isinstance(position.get(axis), (int, float)) and math.isfinite(position[axis]) for axis in "xyz"):
        return f"{prefix}:collect_flint:area:{math.floor(position['x'] / 8)}:{math.floor(position['z'] / 8)}:{math.floor(position['y'] / 4)}"
    resource = step.arguments.get("item") or step.arguments.get("block")
    if stage in {"S5", "S6"} and step.tool == "hunt_material" and position and all(
        isinstance(position.get(axis), (float, int)) and math.isfinite(position[axis]) for axis in ("x", "z")
    ):
        if stage == "S5" and resource == "feather":
            # 沿开阔水面换岸后，仍可能落在同一个 64 格旧搜索区。
            return f"{prefix}:{step.tool}:{resource}:cell:{math.floor(position['x'] / 32)}:{math.floor(position['z'] / 32)}"
        return f"{prefix}:{step.tool}:{resource}:area:{math.floor(position['x'] / 64)}:{math.floor(position['z'] / 64)}"
    if step.tool == "pickup_items" and position and all(
        isinstance(position.get(axis), (float, int)) and math.isfinite(position[axis]) for axis in ("x", "z")
    ):
        return f"{prefix}:{step.tool}:{resource}:area:{math.floor(position['x'] / 8)}:{math.floor(position['z'] / 8)}"
    if stage == "S5" and not resource:
        resource = step.arguments.get("mode")
    return f"{prefix}:{step.tool}:{resource or 'default'}"


def _s5_pick_replacement(inventory: dict[str, Any], table_available: bool = False) -> StepSpec:
    materials = (("diamond", "diamond_pickaxe"), ("iron_ingot", "iron_pickaxe"),
                 ("cobblestone", "stone_pickaxe"), ("blackstone", "stone_pickaxe"), ("cobbled_deepslate", "stone_pickaxe"))
    pick = next((p for material, p in materials if inventory_count(inventory, material) >= 3), None)
    if pick is None:
        return early_craft(inventory, "stone_pickaxe", table_available)
    if not inventory_count(inventory, "crafting_table") and not table_available:
        return early_craft(inventory, "crafting_table")
    if inventory_count(inventory, "stick") < 2:
        return early_planks(inventory, 2, "镐柄") or action("craft", {"item": "stick", "count": 4}, {"stick": 2}, "制作镐柄", 60)
    return action("craft", {"item": pick, "count": 1}, {pick: 1}, "用随身材料补做要塞用镐", 60)


_S5_FIELD_SWORDS = ("netherite_sword", "diamond_sword", "iron_sword")


def _hunts_before_unstarted_sword(state: dict, ledger: dict, history: list) -> list:
    # 工作台还未收到合成操作，过期拒绝不能代替最后两次真实的空手狩猎。
    key = f"s5:{S5_FOOD_REARM}:wooden_sword"
    counters = ledger.get("counters") or {}
    rejected = max(counters.get("admission_rejections_total", {}).get(key, 0),
                   counters.get("admission_retries", {}).get(key, 0))
    seen = set()
    while history and history[-1].get("status") == "rejected_before_start":
        row = history[-1]
        data = row.get("result_data")
        if not isinstance(data, dict) or not isinstance(data.get("admission"), dict):
            return []
        admission = data["admission"]
        end = _fresh_terminal_observation(row, data) or {}
        aid = row.get("action_id")
        revision = row.get("revision")
        if (not isinstance(aid, str) or not aid or aid in seen or row.get("goal_id") != "stage:s5"
                or row.get("tool") != "craft" or row.get("method_key") != key
                or row.get("arguments") != {"item": "wooden_sword", "count": 1}
                or row.get("expected_condition") != {"type": "inventory", "items": {"wooden_sword": 1}, "site": S5_FOOD_REARM}
                or not state.get("world_id") or row.get("baseline_world_id") != state["world_id"]
                or row.get("receipt_confirmed") is not True or row.get("terminal_saved") is not True
                or admission.get("source") not in (None, "bridge") or admission.get("reason") != "stale_observation"
                or data.get("action_id", aid) != aid or data.get("tool", "craft") != "craft"
                or data.get("world_id", state["world_id"]) != state["world_id"]
                or admission.get("started") is not False or data.get("started") is not False or admission.get("retryable") is not True
                or type(revision) is not int or not row.get("session_id") or row["session_id"] != state.get("session_id")
                or data.get("session_id") != row["session_id"] or data.get("goal_id") != row["goal_id"]
                or end.get("world_id") != state["world_id"] or end.get("session_id") != state["session_id"]
                or end.get("day") != state.get("day") or end.get("alive") is not True
                or str(end.get("dimension")).removeprefix("minecraft:") != "overworld"
                or data.get("requested_revision") != revision or type(data.get("expected_revision")) is not int
                or type(end.get("revision")) is not int or type(state.get("revision")) is not int
                or not revision < data["expected_revision"] <= end["revision"] <= state["revision"]):
            return []
        seen.add(aid)
        if max(len(seen), rejected) >= MAX_ADMISSION_RETRIES:
            return []
        history = history[:-1]
    return history


def _empty_hunt_pair(state: dict, history: list) -> bool:
    # 续跑可以换会话。两次狩猎各自都要有同世界、同一天的最新回执，不能重复使用一次失败。
    if not state.get("world_id") or type(state.get("day")) is not int or len(history) < 2:
        return False
    first, last = history[-2:]
    if first.get("action_id") == last.get("action_id"):
        return False
    for row in (first, last):
        data = row.get("result_data") or {}
        if not isinstance(data, dict):
            return False
        admission, effects = data.get("admission", {}), data.get("effects", {})
        if not isinstance(admission, dict) or not isinstance(effects, dict) or admission.get("started", True) is not True:
            return False
        gained = effects.get("inventory_gained", {})
        if not isinstance(gained, dict) or any(inventory_count(gained, item) for item in FOOD_ITEMS):
            return False
        end = _fresh_terminal_observation(row, data) or {}
        if (not row.get("action_id") or row.get("goal_id") != "stage:s5" or row.get("tool") != "hunt_animal"
                or row.get("status") not in {"failed", "blocked", "partial"}
                or row.get("receipt_confirmed") is not True or data.get("started") is not True
                or row.get("baseline_world_id") != state["world_id"] or end.get("world_id") != state["world_id"]
                or str(end.get("dimension")).removeprefix("minecraft:") != "overworld"
                or end.get("day") != state["day"] or end.get("alive") is not True or end.get("ready") is not True
                or end.get("nearby_food_animal") is not False or not isinstance(end.get("inventory"), dict)
                or any(inventory_count(end["inventory"], item) for item in FOOD_ITEMS)):
            return False
    return True


def _same_hunt_footing(before: dict | None, after: dict) -> bool:
    # 重新登录允许坐标细微抖动，但脚位不能跨格。
    return _position(before) and all(math.floor(before[k]) == math.floor(after[k])
                                     and abs(before[k] - after[k]) <= 0.03 for k in "xyz")


def _stationary_food_survey(row: dict, data: dict, relocation: dict) -> bool:
    if (data.get("reason") != "blocked" or relocation.get("attempted_positions") != []
            or relocation.get("destination") is not None or data.get("food_bridge") is not None
            or relocation.get("min_distance") != 8 or type(relocation.get("dry_ground_extent")) not in (int, float)
            or not 0 < relocation["dry_ground_extent"] < math.inf):
        return False
    if "bridge_scans" not in relocation:
        # 旧桥接没有结构化的选路记录，只有这一条终态是在筛选阶段结束。
        return row.get("result_detail") == "动作 explore_mining_site 执行失败: 眼前没有材料足够、能连到新岸的浅水干路"
    scans = relocation["bridge_scans"]
    return (isinstance(scans, list) and 1 <= len(scans) <= 2
            and all(isinstance(scan, dict) and scan.get("settled") is True and "approach" not in scan
                    and type(scan.get("available")) is int and 0 < scan["available"] <= 8
                    and type(scan.get("dry")) is int and scan["dry"] > 0 for scan in scans))


def _s5_food_bridge(state: dict, ledger: dict) -> StepSpec | None:
    # 两次同一猎场的空猎只能触发一次找新岸。桥接在现场独立确认整条路，不提供地图坐标。
    bag = state.get("inventory") or {}
    access = state.get("surface_access") or {}
    world = state.get("world_id")
    if (not world or not state.get("session_id") or type(state.get("revision")) is not int or state["revision"] < 1
            or type(state.get("day")) is not int or type(state.get("time")) is not int or not 0 <= state["time"] < 9000
            or type(state.get("food")) not in (int, float) or not 0 < state["food"] < 10
            or type(state.get("health")) not in (int, float) or not 16 <= state["health"] <= 20
            or state.get("nearby_food_animal") is not False or not dry_overworld_surface(state)
            or access.get("settled_dry_footing") is not True or (state.get("shelter") or {}).get("inside")
            or state.get("shelter_position_inside") is True):
        return None
    checkpoint = (ledger.get("late_material_relocation_after") or {}).get("food")
    misses = []
    prepared_for = None
    surveyed_for = None
    last_hunt = None
    avoid = [dict(state["position"])]
    for prior in reversed(ledger.get("action_history") or []):
        if (prior.get("tool") != "explore_mining_site" or prior.get("baseline_world_id") != world
                or (prior.get("arguments") or {}).get("food_bridge") is not True
                or prior.get("status") == "rejected_before_start"):
            continue
        outcome = prior.get("result_data") or {}
        # 换一个狩猎动作编号不代表同一岸边就可以再铺一次。
        anchor = prior.get("baseline_position")
        if _position(anchor) and math.hypot(anchor["x"] - avoid[0]["x"], anchor["z"] - avoid[0]["z"]) < 8:
            return None
        bank = (outcome.get("food_bridge") or {}).get("bank")
        points = (outcome.get("relocation") or {}).get("attempted_positions") or []
        for site in [bank, *points]:
            if _position(site) and site not in avoid:
                avoid.append(dict(site))
        if len(avoid) > 12:
            return None
    revisions = {state["session_id"]: state["revision"]}
    for row in reversed((ledger.get("action_history") or [])[-6:]):
        data = row.get("result_data") or {}
        if checkpoint == row.get("action_id"):
            break
        rule = row.get("expected_condition") or {}
        observed = _fresh_terminal_observation(row, data) or {}
        session = row.get("session_id")
        if (not row.get("action_id") or row.get("goal_id") != "stage:s5" or row.get("receipt_confirmed") is not True
                or not isinstance(session, str) or not session or row.get("terminal_saved") is not True
                or row.get("baseline_world_id") != world or observed.get("world_id") != world
                or any(data.get(k, row.get(k)) != row.get(k) for k in ("action_id", "tool", "goal_id", "session_id"))
                or type(row.get("revision")) is not int or type(observed.get("revision")) is not int
                or data.get("state_revision", row["revision"]) != row["revision"]
                or observed["revision"] > revisions.get(session, observed["revision"])
                or not dry_overworld_surface(observed) or observed.get("day") != state.get("day")):
            return None
        revisions[session] = row["revision"]
        admission = data.get("admission") or {}
        if (row.get("status") == "rejected_before_start" and data.get("started") is False
                and admission.get("started", False) is False):
            if rule.get("food_bridge") is True and rule.get("site") == S5_FOOD_REARM:
                continue
            # 同一脚位在开工前被版本检查挡回的狩猎不算空猎，也不能抹去真实的前一次搜索。
            if (last_hunt and not surveyed_for and admission.get("started") is False
                    and admission.get("reason") == "stale_observation" and admission.get("retryable") is True
                    and data.get("reason") == "stale_observation" and type(data.get("requested_revision")) is int
                    and type(data.get("expected_revision")) is int
                    and data["requested_revision"] == row["revision"] < data["expected_revision"] <= observed["revision"]
                    and row.get("tool") == "hunt_animal" and row.get("method_key") == last_hunt.get("method_key")
                    and isinstance(row.get("arguments"), dict) and row["arguments"] == last_hunt.get("arguments")
                    and rule.get("type") == "inventory_any" and rule == last_hunt.get("expected_condition")
                    and row.get("session_id") == last_hunt.get("session_id")
                    and _position(row.get("baseline_position"))
                    and row["baseline_position"] == observed.get("position") == last_hunt.get("baseline_position")
                    and observed.get("inventory") == bag and observed.get("nearby_food_animal") is False):
                continue
            return None
        if data.get("started") is not True or (data.get("admission") or {}).get("started", True) is not True:
            return None
        # 上次仅在原地查看地形，确实没有出发或放块。后续空猎走到不同地点后才可用新视野再看一次。
        if row.get("tool") == "explore_mining_site":
            relocation = data.get("relocation") or {}
            anchor = row.get("baseline_position")
            if (not last_hunt or surveyed_for or row.get("status") != "blocked"
                    or not rule.get("origin") or rule.get("site") != S5_FOOD_REARM or rule.get("food_bridge") is not True
                    or rule.get("item") != "food" or rule.get("type") != "late_material_relocation"
                    or row.get("method_key") != f"s5:{S5_FOOD_REARM}:bridge:explore_mining_site:{rule['origin']}"
                    or (row.get("arguments") or {}).get("food_bridge") is not True
                    or not _stationary_food_survey(row, data, relocation) or not _position(anchor)
                    or not anchor == relocation.get("origin") == observed.get("position") == last_hunt.get("baseline_position")
                    or observed.get("inventory") != bag or observed.get("nearby_food_animal") is not False
                    or not _same_hunt_footing(last_hunt["result_data"]["observation"].get("position"), state["position"])
                    or last_hunt["result_data"]["observation"].get("inventory") != bag):
                return None
            surveyed_for = rule["origin"]
            continue
        # 正常合成直接验收入包；中断后对账可能把成功制板也保存到历史。
        item = (row.get("arguments") or {}).get("item")
        required = (rule.get("items") or {}).get(item) if isinstance(rule.get("items"), dict) else None
        if (not misses and not prepared_for and row.get("tool") == "craft" and row.get("status") == "succeeded"
                and rule.get("food_bridge") is True and rule.get("site") == S5_FOOD_REARM and rule.get("origin")
                and row.get("method_key") == f"s5:{S5_FOOD_REARM}:bridge:craft:{rule['origin']}"
                and item in S3_WOOD_PLANKS and type(required) is int and 0 < required <= 8
                and inventory_count(observed.get("inventory") or {}, item) >= required and inventory_count(bag, item) >= required):
            prepared_for = rule["origin"]
            continue
        gained = (data.get("effects") or {}).get("inventory_gained") or {}
        if (row.get("tool") != "hunt_animal" or row.get("status") not in {"failed", "partial"}
                or not str(row.get("method_key") or "").startswith("s5:hunt_animal:")
                or observed.get("nearby_food_animal") is not False or not dry_overworld_surface(observed)
                or not isinstance(observed.get("inventory"), dict) or any(name in gained for name in FOOD_ITEMS)
                or any(inventory_count(observed["inventory"], name) for name in FOOD_ITEMS)):
            return None
        misses.append(row["action_id"])
        last_hunt = row
        if len(misses) == 2:
            if len(set(misses)) != 2:
                return None
            break
    if len(misses) != 2 or prepared_for and prepared_for != misses[0] or surveyed_for and surveyed_for != misses[1]:
        return None
    rule = {"site": S5_FOOD_REARM, "food_bridge": True, "origin": misses[0]}
    stocks = [inventory_count(bag, name) for name in ("dirt", "cobblestone", *S3_WOOD_PLANKS)
              if name in S2_SHELTER_BLOCKS]
    stock = sum(stocks)
    # 两根原木能做八块木板。预留四块给夜间避难和天亮回升，砂砾不能充当悬空支撑。
    if stock < 12 and any(inventory_count(bag, log) for _, log in S3_WOOD_SOURCES):
        step = early_planks(bag, 8, "浅水干路")
        if step and step.tool == "craft":
            prep = replace(step, verify={**step.verify, **rule}, retries=1)
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            return None if failures.get(late_method_key("S5", prep)) else prep
    if stock <= 4 or max(stocks) < 4:
        return None
    step = StepSpec("陆路多次找不到食物，检查能否铺短干路到新岸",
                    "explore_mining_site", {"min_distance": 8, "connected_route": True, "surface_route": True,
                                            "search_surface_bank": False, "food_bridge": True,
                                            "avoid_positions": avoid},
                    {"type": "late_material_relocation", "min_distance": 8, "item": "food", **rule},
                    retries=1, timeout_s=110, effect_class="replan")
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    return None if failures.get(late_method_key("S5", step)) else step


def s5_rearm_for_food(state: dict, ledger: dict) -> StepSpec | None:
    bag = state.get("inventory") or {}
    feet = state.get("position")
    surface = state.get("surface_access") or {}
    outside = dry_overworld_surface(state)
    covered = surface.get("covered_footing") is True and not surface.get("in_water")
    food = state.get("food") or 0
    if (ledger.get("stage") != "S5" or not ledger.get("s5_rebuilding_field_gear")
            or not _position(feet) or not (outside or covered)
            or not (state.get("ready") is True and state.get("alive") is True)
            or str(state.get("dimension")).removeprefix("minecraft:") != "overworld"
            or state.get("is_day") is not True or _hunt_closing(state)
            or not 10 < (state.get("health") or 0) <= 20 or not 0 < food < 18
            or state.get("on_fire") is not False or _danger_now(state)
            or state.get("overworld_search_hostiles") != [] or state.get("overworld_mining_hostiles") != []
            or (state.get("executor") or {}).get("active_action_id") or safety_holds_executor(state)
            or any(inventory_count(bag, item) for item in FOOD_ITEMS)):
        return None
    if any(inventory_count(bag, item) for item in (*_S5_FIELD_SWORDS, "stone_sword", "wooden_sword", "golden_sword")):
        return _s5_food_bridge(state, ledger)
    history = (ledger.get("action_history") or [])[-16:]
    misses = sum(row.get("tool") == "hunt_animal" and row.get("receipt_confirmed") is True
                 and row.get("status") in {"failed", "blocked", "partial"} for row in history)
    if misses < 2:
        return None
    step = early_craft(bag, "wooden_sword", _nearby_crafting_table(state))
    if state["health"] > 16:
        # 满血时只用手边已有的材料做剑，不为此绕路采木，也不抢走眼前的猎物。
        if (step.tool != "craft" or step.arguments.get("item") != "wooden_sword"
                or not (_nearby_crafting_table(state) or inventory_count(bag, "crafting_table"))
                or state.get("nearby_food_animal") is not False
                or not _empty_hunt_pair(state, _hunts_before_unstarted_sword(state, ledger, history))):
            return None
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    step = replace(step, verify={**step.verify, "site": S5_FOOD_REARM}, retries=1)
    if step.tool == "mine_collect":
        if food < 12:
            if ((_nearby_crafting_table(state) or inventory_count(bag, "crafting_table"))
                    and state.get("nearby_food_animal") is False):
                local = replace(step, description="先补一根伸手够得到的原木，留力气做剑",
                                arguments={**step.arguments, "range": 8, "within_reach": True}, timeout_s=30)
                if not failures.get(late_method_key("S5", local, feet)):
                    return local
                worksite = ledger.get("s5_food_wood_worksite") or {}
                origin = worksite.get("position")
                if outside and not surface.get("exit") and _position(origin) and worksite.get("action_id"):
                    distance = math.dist([origin[a] for a in "xyz"], [feet[a] for a in "xyz"])
                    if 96 < distance <= 192 and surface.get("connected_land") is True:
                        known = StepSpec("沿干地靠近实际采过木的区域", "explore_mining_site",
                                         {"min_distance": 20, "avoid_positions": [feet], "toward": origin,
                                          "search_surface_bank": False, "connected_route": True, "surface_route": True},
                                         {"type": "late_material_relocation", "min_distance": 20, "item": "wood_log",
                                          "site": S5_FOOD_REARM, "wood_worksite": worksite["action_id"],
                                          "mining_threat": True}, retries=1, timeout_s=60, effect_class="replan")
                        if not failures.get(late_method_key("S5", known, feet)):
                            return known
                    elif distance <= 96:
                        known = replace(step, description="把实际采过木的地方纳入下一次搜索",
                                        arguments={**step.arguments, "range": max(24, math.ceil(distance) + 4), "surface_wood": True},
                                        verify={**step.verify, "wood_worksite": worksite["action_id"]}, timeout_s=90)
                        if not failures.get(late_method_key("S5", known, feet)):
                            return known
            return None
        if (not outside or surface.get("exit") or surface.get("connected_land") is not True
                or state.get("nearby_food_animal") is not False):
            return None
        checked = set()
        empty_sites = {}
        for row in history:
            if ((row.get("expected_condition") or {}).get("site") != S5_FOOD_REARM
                    or row.get("receipt_confirmed") is not True or row.get("status") != "blocked"):
                continue
            data = row.get("result_data") or {}
            origin = (data.get("resource_search") or {}).get("origin")
            if data.get("reason") != "resource_not_found" or not _position(origin):
                continue
            scanned = (row.get("arguments") or {}).get("range")
            if math.dist([origin[a] for a in "xyz"], [feet[a] for a in "xyz"]) <= 3:
                checked.add(scanned)
            if scanned == 64:
                empty_sites[(math.floor(origin["x"] / 16), math.floor(origin["z"] / 16))] = origin
        reach = 128 if len(empty_sites) >= 3 else 64 if 24 in checked else 24
        if reach in checked:
            if reach == 128:
                return None
            avoid = [feet, *empty_sites.values()]
            step = StepSpec("这一带没有树，沿连通干地换地方找食物或木材", "explore_mining_site",
                            {"min_distance": 20, "avoid_positions": avoid, "connected_route": True,
                             "surface_route": True, "allow_supported_drop": True},
                            {"type": "late_material_relocation", "site": S5_FOOD_REARM, "item": "wood_log",
                             "min_distance": 20, "mining_threat": True}, retries=1, timeout_s=70, effect_class="replan")
        else:
            step = replace(step, description="沿附近干地取木材，先做木剑再继续狩猎",
                           arguments={**step.arguments, "range": reach, "surface_wood": True}, timeout_s=60)
    return None if failures.get(late_method_key("S5", step, feet)) else step


def _s5_can_scout_with_shield(inventory: dict) -> bool:
    return (inventory_count(inventory, "shield") > 0
            and any(inventory_count(inventory, item) for item in _S5_FIELD_SWORDS)
            and any(inventory_count(inventory, item) for item in S3_MINING_PICKAXES)
            and sum(inventory_count(inventory, item) for item in ("cobblestone", "cobbled_deepslate", "blackstone", "netherrack")) >= 16)


def _s5_legacy_loadout_missing(state: dict, ledger: dict, cursor: int) -> bool:
    session = state.get("session_id")
    stock = state["inventory"]
    portal = (state.get("resource_sites") or {}).get("nether_portal") or {}
    if (not session or type(state.get("revision")) is not int or not _position(state.get("position"))
            or state.get("ready") is not True or state.get("alive") is not True
            or cursor >= 6 or ledger.get("s5_active_portal") or ledger.get("s5_portal_site")
            or portal.get("name") == "nether_portal" or inventory_count(stock, "flint_and_steel")
            or inventory_count(stock, "obsidian") >= 10):
        return False
    # 只认同任务另一会话的实际装备回执。旧账本无需补写死亡或重生事件。
    for row in reversed(ledger.get("action_history") or []):
        if (row.get("receipt_confirmed") is not True or row.get("status") != "succeeded"
                or not row.get("action_id") or row.get("session_id") == session):
            continue
        observed = _fresh_terminal_observation(row, {"observation": row.get("terminal_observation")}) or {}
        previous = observed.get("inventory")
        if (isinstance(previous, dict) and observed.get("alive") is True and observed.get("ready") is True
                and str(observed.get("dimension") or "").removeprefix("minecraft:") == "overworld"
                and any(inventory_count(previous, item) for item in S3_MINING_PICKAXES)
                and any(inventory_count(previous, item) for item in _S5_FIELD_SWORDS)
                and (inventory_count(previous, "shield") or observed.get("off_hand") == "shield")):
            return True
    return False


def _s5_bootstrap_pick_on_dry_land(state: dict, ledger: dict, table: bool) -> StepSpec | None:
    surface = state.get("surface_access") or {}
    executor = state.get("executor") or {}
    sky = surface.get("sky_light")
    if (state.get("ready") is not True or state.get("alive") is not True
            or state.get("is_day") is not True or _hunt_closing(state)
            or surface.get("dry_footing") is not True or surface.get("in_water")
            or type(sky) is not int or sky < 12 or state.get("on_fire") is True
            or executor.get("safety_active") is not False or safety_holds_executor(state)
            or executor.get("active_action_id") or _danger_now(state)
            or state.get("overworld_mining_hostiles") != [] or state.get("overworld_search_hostiles")
            or not all(type(state.get(key)) in (int, float) and math.isfinite(state[key]) and state[key] >= floor
                       for key, floor in (("health", 18), ("food", 17)))):
        return None
    step = _s5_pick_replacement(state["inventory"], table)
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    if failures.get(late_method_key("S5", step, state.get("position"))):
        return None
    if step.tool == "mine_collect" and step.arguments.get("block") == "wood_log":
        shelter = state.get("shelter") or {}
        if surface.get("exit") or (shelter.get("inside") is True and shelter.get("sealed") is True):
            return None
        return replace(step, arguments={**step.arguments, "range": 8, "surface_wood": True, "within_reach": True},
                       retries=1, timeout_s=45)
    return step if step.tool == "craft" else None


def _s5_respawn_loadout(state: dict, ledger: dict, cursor: int) -> StepSpec | None:
    inventory = state.get("inventory")
    if not isinstance(inventory, dict):
        return None
    has_pick = any(inventory_count(inventory, item) for item in S3_MINING_PICKAXES)
    has_sword = any(inventory_count(inventory, item) for item in _S5_FIELD_SWORDS)
    has_shield = bool(inventory_count(inventory, "shield") or state.get("off_hand") == "shield")
    if has_pick and has_sword and has_shield:
        ledger.pop("s5_rebuilding_field_gear", None)
        return None
    # 旧存档可能只保留已进下界的游标或往返记录；空手且没有远程武器才补认丢装。
    bare = not any(inventory_count(inventory, name) for name in (
        *S3_MINING_PICKAXES, "wooden_pickaxe", "golden_pickaxe", *_S5_FIELD_SWORDS, "wooden_sword", "stone_sword", "bow", "crossbow",
    )) and not has_shield
    if not (ledger.get("s5_rebuilding_field_gear") or type(ledger.get("last_death_at_action")) is int
            or (bare and state.get("alive") is True and (cursor >= 7 or ledger.get("s5_prior_portal_hint")
                                                        or _s5_legacy_loadout_missing(state, ledger, cursor)))):
        return None
    ledger["s5_rebuilding_field_gear"] = True
    supply = sustenance(state, reserve=1)
    if supply and supply.tool == "eat_if_hungry":
        return supply
    drops = (state.get("resource_sites") or {}).get("gear_drops") or []
    if (drops and not _danger_now(state) and state.get("overworld_mining_hostiles") == []
            and (state.get("health") or 0) > 12):
        useful = [*(_S5_FIELD_SWORDS if not has_sword else ()), *(("shield",) if not has_shield else ()),
                  *(reversed(S3_MINING_PICKAXES) if not has_pick else ()), "furnace", "crafting_table"]
        failures = (ledger.get("counters") or {}).get("method_failures") or {}
        for name in useful:
            if name in drops and not inventory_count(inventory, name):
                pickup = action("pickup_items", {"item": name, "range": 5}, {name: 1}, "收回附近干地上已看到的装备", 12)
                if not failures.get(late_method_key("S5", pickup, state.get("position"))):
                    return pickup
    table = _nearby_crafting_table(state)
    if supply:
        if supply.tool == "hunt_animal" and (rearm := s5_rearm_for_food(state, ledger)):
            return rearm
        if (supply.tool == "hunt_animal" and not has_pick
                and not any(inventory_count(inventory, tool) for tool in ("wooden_pickaxe", "golden_pickaxe"))):
            bootstrap = _s5_bootstrap_pick_on_dry_land(state, ledger, table)
            if bootstrap is not None:
                return bootstrap
        return supply
    if not has_pick:
        if inventory_count(inventory, "cobblestone") >= 3:
            return early_craft(inventory, "stone_pickaxe", table)
        return _s5_pick_replacement(inventory, table)
    if not table and not inventory_count(inventory, "crafting_table"):
        return early_craft(inventory, "crafting_table")
    ingots = inventory_count(inventory, "iron_ingot")
    if not has_sword and ingots >= 2:
        if not inventory_count(inventory, "stick"):
            return early_planks(inventory, 2, "剑柄") or action("craft", {"item": "stick", "count": 4}, {"stick": 1}, "补做剑柄", 60)
        return action("craft", {"item": "iron_sword", "count": 1}, {"iron_sword": 1}, "补做铁剑", 60)
    if not has_shield and ingots >= 1:
        return early_planks(inventory, 6, "盾牌") or action("craft", {"item": "shield", "count": 1}, {"shield": 1}, "补做盾牌", 60)
    return ingot_dependency(inventory, 2 * int(not has_sword) + int(not has_shield), table_available=table,
                            nearby_owned_furnace=state.get("nearby_owned_furnace"))


def _s5_pearl_batch(inventory: dict) -> StepSpec:
    target = min(24, inventory_count(inventory, "ender_pearl") + 2)
    hunt = S5_STEPS[9]
    return replace(hunt, arguments={**hunt.arguments, "count": target},
                   verify={"type": "inventory", "items": {"ender_pearl": target}})


def choose_s5_action(state: dict[str, Any], ledger: dict[str, Any]) -> tuple[StepSpec | None, int | None]:
    inventory = state.get("inventory") or {}
    dimension = str(state.get("dimension") or "").removeprefix("minecraft:")
    rods = inventory_count(inventory, "blaze_rod") >= 12
    pearls = inventory_count(inventory, "ender_pearl") >= 24
    cursor = int(ledger.get("method_index", 0))
    if dimension == "the_nether":
        # 已完成补给或饥饿且无食物时直接返回；不在下界寻找主世界木材、牛羊或圆石。
        food = state.get("food", 20)
        stocked = any(inventory_count(inventory, name) for name in FOOD_ITEMS)
        if (rods and pearls) or ledger.get("s5_supply_retreat_pending"):
            return S5_STEPS[10], 10
        transition = normalize_s5_portal_transition((ledger.get("s5_portal_checkpoint") or {}).get("transition")) or {}
        feet = state.get("position") or {}
        for anchor in transition.values():
            point = anchor.get("position") or {}
            if (ledger.get("s5_prior_portal_hint") and anchor.get("dimension") == "minecraft:the_nether" and not rods
                    and (inventory_count(inventory, "bow") == 0 or inventory_count(inventory, "arrow") < 8)
                    and not _s5_can_scout_with_shield(inventory)
                    and all(isinstance(p.get(axis), (int, float)) and math.isfinite(p[axis]) for p in (feet, point) for axis in "xyz")
                    and math.dist([feet[axis] for axis in "xyz"], [point[axis] for axis in "xyz"]) < 12):
                return S5_STEPS[10], 10
        if isinstance(food, (int, float)) and food < 18 and not stocked and state.get("nether_mining_hostiles") == []:
            meal = nether_mushroom_meal(state)
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            if meal and failures.get(late_method_key("S5", meal, state.get("position")), 0) < 2:
                return meal, None
        if (isinstance(food, (int, float)) and not stocked
                and (food < 12 or (food < 18 and transition and (cursor >= 8 or (state.get("health") or 20) <= 16)))):
            ledger.update(s5_returned_for_food=True, s5_supply_retreat_pending=True)
            return S5_STEPS[10], 10
        supply = sustenance(state, cook_for=S5_TRAVEL_MEALS)
        keep_moving = (supply and supply.tool == "eat_if_hungry" and state.get("nether_mining_hostiles")
                       and isinstance(food, (int, float)) and food >= 14 and (state.get("health") or 0) >= 16)
        if supply and not keep_moving:
            return supply, None
        if not rods:
            if not any(inventory_count(inventory, p) for p in (*S3_MINING_PICKAXES, "wooden_pickaxe", "golden_pickaxe")):
                repair = _s5_pick_replacement(inventory)
                if repair.tool == "craft":
                    return repair, None
                if transition and isinstance(state.get("resource_sites"), dict):
                    ledger["s5_returned_for_pick"] = True
                    return S5_STEPS[10], 10
            routed = not ledger.get("s5_fortress_approach_required") and (
                cursor >= 8 or any(entry.get("tool") == "raid_fortress" and entry.get("status") == "succeeded"
                                   for entry in ledger.get("action_history", []))
            )
            if not routed:
                surveyed = [p for p in ledger.get("s5_fortress_footsteps", [])
                            if isinstance(p, dict) and all(type(p.get(a)) is int for a in "xyz")]
                walk_misses = []
                stalled_routes = 0
                empty_frontier = None
                first_origin = None
                upper_shelf = ledger.get("s5_upper_shelf")
                upper_stalls = 0
                for entry in ledger.get("action_history", []):
                    obs = entry.get("terminal_observation") or {}
                    if (entry.get("tool") not in {"raid_fortress", "strip_mine"} or not entry.get("receipt_confirmed")
                            or str(obs.get("dimension")).removeprefix("minecraft:") != "the_nether"):
                        continue
                    if (entry.get("tool") == "strip_mine" and entry.get("status") == "succeeded"
                            and (entry.get("expected_condition") or {}).get("type") == "min_height"
                            and isinstance(obs.get("position"), dict)):
                        upper_shelf = obs["position"]
                    route = ((entry.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
                    if entry.get("tool") == "raid_fortress":
                        exhausted = route.get("terrain_exhausted") is True or route.get("attempted_waypoints") == 0
                        stalled_routes = stalled_routes + 1 if exhausted else 0
                        empty_frontier = (obs.get("position") if route.get("terrain_exhausted") is True
                                          and type(route.get("attempted_waypoints")) is int
                                          and route["attempted_waypoints"] == 0 and not route.get("visited")
                                          and obs.get("session_id") and obs["session_id"] == state.get("session_id") else None)
                        height = (entry.get("arguments") or {}).get("min_survey_y")
                        if (type(height) is int and isinstance(upper_shelf, dict)
                                and isinstance(upper_shelf.get("y"), (int, float))
                                and height == math.floor(upper_shelf["y"]) - 1):
                            upper_stalls = upper_stalls + 1 if exhausted else 0
                    origin = route.get("origin")
                    if first_origin is None and isinstance(origin, dict) and all(
                            isinstance(origin.get(a), (int, float)) and math.isfinite(origin[a]) for a in ("x", "z")):
                        first_origin = origin
                    if isinstance(route.get("walk_misses"), list):
                        walk_misses = route["walk_misses"][-16:]
                    for pos in (entry.get("baseline_position"), route.get("origin"), *(route.get("visited") or [])[-24:], obs.get("position")):
                        if isinstance(pos, dict) and all(isinstance(pos.get(a), (int, float)) and math.isfinite(pos[a]) for a in ("x", "z")):
                            point = {"x": pos["x"], "z": pos["z"]}
                            if type(pos.get("y")) in (int, float) and math.isfinite(pos["y"]):
                                point["y"] = pos["y"]
                            surveyed.append(point)
                current = state.get("position") or {}
                for leg in ledger.get("s5_passage_traversals") or []:
                    for pos in leg:
                        if isinstance(pos, list) and len(pos) == 3 and all(type(a) is int for a in pos):
                            surveyed.append(dict(zip("xyz", pos)))
                if not surveyed and all(isinstance(current.get(a), (int, float)) and math.isfinite(current[a]) for a in "xz"):
                    surveyed.append({a: current[a] for a in "xyz" if type(current.get(a)) in (int, float) and math.isfinite(current[a])})
                if surveyed:
                    # 一次原地失败只能占一个位置。保留最近区域的实际足迹与下界入口参照点。
                    locations = {(math.floor(p["x"] / 3), math.floor(p["y"] / 6) if "y" in p else None,
                                  math.floor(p["z"] / 3)): p for p in surveyed}
                    here = state.get("position") or {}
                    if not all(isinstance(here.get(a), (int, float)) and math.isfinite(here[a]) for a in ("x", "z")):
                        here = surveyed[-1]
                    level = here.get("y")
                    nearby = sorted(locations.values(), key=lambda p: math.hypot(p["x"] - here["x"], p["z"] - here["z"],
                                    p.get("y", level) - level if type(level) in (int, float) and math.isfinite(level) else 0))
                    checkpoint = ((ledger.get("s5_portal_checkpoint") or {}).get("transition") or {}).get("target") or {}
                    anchor = checkpoint.get("position") if checkpoint.get("dimension") == "minecraft:the_nether" else None
                    anchor = anchor if isinstance(anchor, dict) and all(isinstance(anchor.get(a), (int, float)) and
                        math.isfinite(anchor[a]) for a in ("x", "z")) else (first_origin or surveyed[0])
                    reference = {a: anchor[a] for a in "xyz" if type(anchor.get(a)) in (int, float) and math.isfinite(anchor[a])}
                    arguments = {**S5_STEPS[7].arguments, "surveyed": [reference, *(p for p in nearby if p != reference)][:128]}
                    if walk_misses:
                        arguments["walk_misses"] = walk_misses
                    # 最近一次在此实地确认前方没有落点，走短巷后仍可选相连的未访侧路。
                    same_frontier = (isinstance(empty_frontier, dict) and all(type(p.get(a)) in (int, float)
                                     and math.isfinite(p[a]) for p in (empty_frontier, here) for a in "xyz")
                                     and abs(empty_frontier["y"] - here["y"]) <= 3
                                     and math.hypot(empty_frontier["x"] - here["x"], empty_frontier["z"] - here["z"]) <= 8)
                    if stalled_routes >= 2 or same_frontier:
                        arguments["allow_branch_change"] = True
                    if (isinstance(upper_shelf, dict) and upper_stalls < 2
                            and all(isinstance(p.get(a), (int, float)) and math.isfinite(p[a])
                                            for p in (here, upper_shelf) for a in "xyz")
                            and here["y"] >= upper_shelf["y"] - 1
                            and math.hypot(here["x"] - upper_shelf["x"], here["z"] - upper_shelf["z"]) < 24):
                        arguments["min_survey_y"] = math.floor(upper_shelf["y"]) - 1
                    return replace(S5_STEPS[7], arguments=arguments), 7
                return S5_STEPS[7], 7
            target = min(12, inventory_count(inventory, "blaze_rod") + 2)
            combat = S5_STEPS[8]
            return replace(combat, arguments={**combat.arguments, "count": target},
                           verify={"type": "inventory", "items": {"blaze_rod": target}}), 8
        return _s5_pearl_batch(inventory), 9
    if dimension != "overworld":
        ledger["late_game_block_reason"] = "S5 需要主世界或下界的新鲜维度观察"
        return None, None
    ledger.pop("s5_supply_retreat_pending", None)
    if not (rods and pearls):
        meal = s5_carried_kelp_meal(state, ledger)
        if meal:
            return meal, None
        rebuild = _s5_respawn_loadout(state, ledger, cursor)
        if rebuild:
            return rebuild, None
    obsidian = inventory_count(inventory, "obsidian")
    active_portal = (state.get("resource_sites") or {}).get("nether_portal") or {}
    if active_portal.get("name") == "nether_portal" and all(
            isinstance(active_portal.get(axis), (int, float)) and math.isfinite(active_portal[axis]) for axis in "xyz"):
        ledger["s5_active_portal"] = {axis: active_portal[axis] for axis in "xyz"}
    portal_anchor = ledger.get("s5_active_portal")
    if not portal_anchor:
        transition = normalize_s5_portal_transition((ledger.get("s5_portal_checkpoint") or {}).get("transition")) or {}
        portal_anchor = next((side["position"] for side in transition.values() if side["dimension"] == "minecraft:overworld"), None)
    can_enter = cursor >= 6 or bool(portal_anchor)
    # 分批采到第一块后游标已指向建门；仍按实有数量判断是否还在矿点。
    local_preparation = not can_enter and obsidian < 10 and not rods
    # 主世界备料期间按最低口粮继续，门料齐备后再按下界远行量补给。
    reserve = 1 if local_preparation else 4
    # 两份牛排或熟猪排即可回复 16 点饥饿。门料齐备时，再带一份口粮便可出发。
    hearty = inventory_count(inventory, "cooked_beef") + inventory_count(inventory, "cooked_porkchop")
    if (obsidian >= 10 or can_enter) and hearty >= 2 and inventory_count(inventory, "flint_and_steel"):
        reserve = 3
    if ledger.get("s5_returned_for_food"):
        reserve = 8
    arrow_target = int(ledger.get("s5_arrow_target", 32))
    available = inventory_count(inventory, "arrow") + inventory_count(inventory, "flint") * 4
    if (can_enter and not rods and 16 <= available < arrow_target and not inventory_count(inventory, "gravel")
            and sum(_flint_search_without_reachable_gravel(row) for row in (ledger.get("action_history") or [])[-12:]) >= 2):
        # 这一带缺砂砾时，先用已有的可合成箭量推进。烈焰棒和珍珠数量保持原验收条件。
        arrow_target = available
        ledger["s5_arrow_target"] = arrow_target
    loadout = None
    if can_enter and not rods and isinstance(state.get("resource_sites"), dict):
        materials = state["resource_sites"].get("combat_materials")
        if _s5_can_scout_with_shield(inventory):
            # 剑盾、镐和掩体方块已齐时就能侦察。出发前把已有材料做成能用的弓箭。
            batches = min(inventory_count(inventory, "flint"), inventory_count(inventory, "feather"))
            ready_arrows = min(arrow_target, inventory_count(inventory, "arrow") + 4 * batches)
            if ready_arrows and (inventory_count(inventory, "bow") or inventory_count(inventory, "string") >= 3):
                loadout, _ = ranged_loadout(inventory, ready_arrows, materials, state.get("is_day"))
        else:
            loadout, _ = ranged_loadout(inventory, arrow_target, materials, state.get("is_day"))
        if loadout and (state.get("food") or 0) >= 18 and (state.get("health") or 0) > 16:
            # 材料搜索可用现有口粮推进；进门前再恢复下界远行的储备。
            reserve = min(reserve, 2)
    preparing_for_nether = not rods and (obsidian >= 10 or can_enter)
    supply = sustenance(state, reserve=reserve, cook_for=S5_TRAVEL_MEALS if preparing_for_nether else 0)
    if (local_preparation and reserve == 1 and supply and supply.tool == "eat_if_hungry"
            and _s5_keeps_last_mining_meal(state, inventory)):
        supply = None
    if preparing_for_nether and (supply is None or supply.tool == "hunt_animal"):
        nearby_stock = _s5_nearby_food_stock(state, ledger)
        if nearby_stock:
            return nearby_stock, None
    if supply:
        # 地下等天亮补粮时，先用背包现成的材料准备点火器；仍在出发前检查口粮。
        health = state.get("health")
        if (supply.tool == "hunt_animal" and _s3_needs_surface_route(state)
                and state.get("is_day") is False and state.get("food", 0) >= 12
                and isinstance(health, (int, float)) and health > 10 and not _danger_now(state)
                and not state.get("overworld_search_hostiles")
                and cursor < 6 and not rods and not inventory_count(inventory, "flint_and_steel")):
            dependency = ingot_dependency(inventory, 1, nearby_owned_furnace=state.get("nearby_owned_furnace"))
            if dependency and dependency.tool == "smelt_batch":
                return dependency, None
            if dependency is None and inventory_count(inventory, "flint"):
                return S5_STEPS[3], 3
        return supply, None
    if rods:
        return _s5_pearl_batch(inventory), 9
    # 已确认建门/过门的游标只作为门址提示，nether_travel 仍需实测门块及维度变化。
    if can_enter:
        if ledger.get("s5_returned_for_pick"):
            if not any(inventory_count(inventory, p) for p in S3_MINING_PICKAXES):
                return _s5_pick_replacement(inventory), None
            ledger.pop("s5_returned_for_pick", None)
        if isinstance(state.get("resource_sites"), dict):
            pickup = ranged_pickup("S5", state, ledger, arrow_target)
            if pickup:
                return pickup, None
            if loadout:
                position = state.get("position") or {}
                batches = math.ceil(max(0, arrow_target - inventory_count(inventory, "arrow")) / 4)
                if (loadout.arguments.get("item") == "string" and portal_anchor
                        and all(inventory_count(inventory, item) >= batches for item in ("feather", "flint"))
                        and all(isinstance(p.get(axis), (int, float)) and math.isfinite(p[axis])
                                for p in (position, portal_anchor) for axis in "xz")):
                    dx, dz = portal_anchor["x"] - position["x"], portal_anchor["z"] - position["z"]
                    if math.hypot(dx, dz) >= 48:
                        loadout = replace(loadout, arguments={**loadout.arguments, "search_heading": math.atan2(dz, dx)})
                return loadout, None
            if inventory_count(inventory, "stick") < 2:
                return early_planks(inventory, 2, "备用镐柄") or action(
                    "craft", {"item": "stick", "count": 4}, {"stick": 2}, "入下界前留两根备用镐柄", 60
                ), None
        position = state.get("position") or {}
        if portal_anchor and all(isinstance(position.get(axis), (int, float)) and math.isfinite(position[axis]) for axis in "xyz"):
            distance = math.dist([position[axis] for axis in "xyz"], [portal_anchor[axis] for axis in "xyz"])
            if distance >= 24:
                surface = state.get("surface_access") or {}
                horizontal = math.hypot(position["x"] - portal_anchor["x"], position["z"] - portal_anchor["z"])
                if (horizontal >= 40 and surface.get("connected_land") is True and state.get("is_day") is True):
                    leg = StepSpec("沿已看到的露天干地向原下界门靠拢", "explore_mining_site",
                                   {"min_distance": 16, "connected_route": True, "surface_route": True, "toward": dict(portal_anchor)},
                                   {"type": "s5_portal_relocation", "min_distance": 16},
                                   retries=1, timeout_s=150, effect_class="replan")
                    failures = (ledger.get("counters") or {}).get("method_failures") or {}
                    if not failures.get(late_method_key("S5", leg, position)):
                        return leg, None
                return StepSpec("回到之前实际看见的下界门附近", "goto", dict(portal_anchor),
                                {"type": "position", "target": dict(portal_anchor), "radius": 3, "site": "nether_portal_approach"},
                                retries=1, timeout_s=170, effect_class="replan"), None
        return S5_STEPS[6], 6
    site = ledger.get("s5_portal_site")
    if site:
        origin = site["origin"]
        position = state.get("position") or {}
        if not all(isinstance(position.get(axis), (int, float)) and math.isfinite(position[axis]) for axis in "xyz"):
            ledger["late_game_wait_reason"] = "等待当前位置后返回已记录的下界门址"
            return None, None
        if math.dist(tuple(position[a] for a in "xyz"), tuple(origin[a] for a in "xyz")) > 12:
            beside = dict(origin)
            beside["z" if site["axis"] == "x" else "x"] += 3
            return StepSpec("返回中断前的下界门址旁", "goto", beside,
                            {"type": "position", "target": beside, "radius": 3}, effect_class="replan"), None
        return replace(S5_STEPS[5], arguments={"resume_site": site}), 5
    if inventory_count(inventory, "flint_and_steel") < 1:
        dependency = ingot_dependency(inventory, 1, nearby_owned_furnace=state.get("nearby_owned_furnace"))
        if dependency:
            return dependency, None
        if inventory_count(inventory, "flint") < 1:
            return S5_STEPS[2], 2
        return S5_STEPS[3], 3
    if inventory_count(inventory, "obsidian") < 10:
        if not any(inventory_count(inventory, item) for item in ("diamond_pickaxe", "netherite_pickaxe")):
            ledger["s5_rebuild_pickaxe"] = True
            return None, None
        if not inventory_count(inventory, "water_bucket") and not inventory_count(inventory, "bucket"):
            dependency = ingot_dependency(inventory, 3, nearby_owned_furnace=state.get("nearby_owned_furnace"))
            if dependency:
                return dependency, None
            if not inventory_count(inventory, "crafting_table"):
                return early_craft(inventory, "crafting_table"), None
            return action("craft", {"item": "bucket", "count": 1}, {"bucket": 1}, "补回浇铸用桶", 60), None
        target = min(10, inventory_count(inventory, "obsidian") + 2)
        return replace(S5_STEPS[4], arguments={**S5_STEPS[4].arguments, "count": target},
                       verify={"type": "inventory", "items": {"obsidian": target}}), 4
    position = state.get("position") or {}
    stops = ledger.get("s5_portal_search_stops") or []
    if (stops and all(isinstance(position.get(a), (int, float)) for a in "xyz")
            and any(abs(position["y"] - p["y"]) < 4 and math.hypot(position["x"] - p["x"], position["z"] - p["z"]) < 10
                    for p in stops)):
        above = (state.get("surface_access") or {}).get("exit") or {}
        if all(isinstance(above.get(a), (int, float)) for a in "xyz") and 2 < above["y"] - position["y"] <= 24:
            climb = StepSpec("到已观察的地面寻找足够大的干燥门址", "goto", dict(above),
                             {"type": "position", "target": dict(above), "radius": 2, "site": "surface_exit"},
                             timeout_s=90, effect_class="replan")
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            if not failures.get(late_method_key("S5", climb, position)):
                return climb, None
        return StepSpec("离开低顶或无地基的门址，到新的干地建门", "explore_mining_site",
                        {"min_distance": 16, "avoid_positions": stops},
                        {"type": "s5_portal_relocation", "min_distance": 16}, timeout_s=150, effect_class="replan"), None
    return S5_STEPS[5], 5


def nether_mushroom_meal(state: dict) -> StepSpec | None:
    inventory = state.get("inventory") or {}
    sites = (state.get("resource_sites") or {}).get("nether_food") or {}
    missing = [item for item in ("red_mushroom", "brown_mushroom") if not inventory_count(inventory, item)]
    if any(not sites.get(item) for item in missing):
        return None
    if missing:
        item = missing[0]
        return action("mine_collect", {"block": item, "count": 2, "minimum_count": 1, "range": 64},
                      {item: 1}, "在已观察的安全地形采集下界蘑菇", 170)
    if inventory_count(inventory, "bowl"):
        return action("craft", {"item": "mushroom_stew", "count": 1}, {"mushroom_stew": 1}, "用两种蘑菇做口粮", 60)
    has_table = inventory_count(inventory, "crafting_table") or state.get("nearby_crafting_table")
    planks_needed = 3 if has_table else 7
    if sum(inventory_count(inventory, name) for name in S3_WOOD_PLANKS) < planks_needed:
        planks = early_planks(inventory, planks_needed, "蘑菇煲用木碗")
        if planks:
            return planks
        stem = next((item for item in ("crimson_stem", "warped_stem") if sites.get(item)), None)
        if stem:
            target = inventory_count(inventory, stem) + 2
            return action("mine_collect", {"block": stem, "count": target, "range": 64}, {stem: target}, "收集实测菌柄制作木碗", 170)
        return None
    if not has_table:
        return early_craft(inventory, "crafting_table")
    return action("craft", {"item": "bowl", "count": 4}, {"bowl": 1}, "制作用于蘑菇煲的木碗", 60)


def ranged_pickup(stage: str, state: dict, ledger: dict, arrow_target: int) -> StepSpec | None:
    drops = (state.get("resource_sites") or {}).get("ranged_drops")
    if not drops or (state.get("health") or 0) <= 16 or _danger_now(state) or state.get("overworld_mining_hostiles") != []:
        return None
    inventory = state.get("inventory") or {}
    need_bow = inventory_count(inventory, "bow") == 0
    missing_arrows = max(0, arrow_target - inventory_count(inventory, "arrow"))
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    for item, target in (("bow", int(need_bow)), ("arrow", arrow_target), ("string", 3 if need_bow else 0),
                         ("feather", math.ceil(missing_arrows / 4))):
        count = inventory_count(inventory, item)
        if count < target and item in drops:
            pickup = action("pickup_items", {"item": item, "range": 5}, {item: count + 1},
                            "拾取附近干地上实际看见的弓箭材料", 12)
            if not failures.get(late_method_key(stage, pickup, state.get("position"))):
                return pickup
    return None


def ranged_loadout(inventory: dict, arrow_target: int, materials: dict | None = None,
                   is_day: bool | None = None) -> tuple[StepSpec | None, int | None]:
    has_bow = inventory_count(inventory, "bow") > 0
    needs_string = not has_bow and inventory_count(inventory, "string") < 3
    if needs_string and (not isinstance(materials, dict) or materials.get("string") is True
                         or materials.get("local_spider") is True):
        return S6_STEPS[0], 0
    arrows_missing = max(0, arrow_target - inventory_count(inventory, "arrow"))
    batches = math.ceil(arrows_missing / 4)
    for index, item in ((1, "feather"), (2, "flint")):
        if needs_string and not (materials.get("feather") if item == "feather" else inventory_count(inventory, "gravel")):
            continue
        if inventory_count(inventory, item) < batches:
            step = S6_STEPS[index]
            return replace(step, arguments={**step.arguments, "count": batches},
                           verify={"type": "inventory", "items": {item: batches}}), index
    if needs_string:
        if is_day is True and inventory_count(inventory, "feather") < batches:
            step = S6_STEPS[1]
            return replace(step, arguments={**step.arguments, "count": batches},
                           verify={"type": "inventory", "items": {"feather": batches}}), 1
        return S6_STEPS[0], 0
    if not has_bow or arrows_missing:
        step = S6_STEPS[3]
        return replace(step, description=f"准备弓与 {arrow_target} 支箭",
                       arguments={**step.arguments, "count": arrow_target},
                       verify={"type": "inventory", "items": {"bow": 1, "arrow": arrow_target}}), 3
    return None, None


def choose_s6_action(state: dict[str, Any], ledger: dict[str, Any], completed_events: set[str]) -> tuple[StepSpec | None, int | None]:
    inventory = state.get("inventory") or {}
    dimension = str(state.get("dimension") or "").removeprefix("minecraft:")
    if dimension == "the_end":
        if "ender_dragon_killed" in completed_events:
            return S6_STEPS[10], 10
        supply = sustenance(state)
        # 已进末地不要求重新猎鸡/蜘蛛，也不把用掉一支箭当成必须补回 64 支。
        return (supply, None) if supply else (S6_STEPS[9], 9)
    if dimension == "the_nether":
        return S5_STEPS[10], None
    if dimension != "overworld":
        ledger["late_game_block_reason"] = "S6 需要先从下界返回主世界"
        return None, None
    search = ledger.get("stronghold_search") or {}
    if search.get("phase") == "frames_found":
        position = state.get("position") or {}
        scan = search.get("scan") or {}
        frames = scan.get("frames") or []
        if scan.get("source") == "corridor_views" and len(frames) == 12:
            step = S6_STEPS[7]
            return replace(step, arguments={**step.arguments, "observed_frames": frames}), 7
        if frames and all(isinstance(position.get(axis), (float, int)) for axis in "xyz"):
            frame = min(frames, key=lambda f: sum((position[a] - f[a]) ** 2 for a in "xyz"))
            height = math.floor(position["y"])
            dx, dz = frame["x"] + 0.5 - position["x"], frame["z"] + 0.5 - position["z"]
            distance = math.hypot(dx, dz)
            if distance > 7:
                stride = min(8, distance - 4)
                target = {"x": math.floor(position["x"] + stride * dx / distance),
                          "z": math.floor(position["z"] + stride * dz / distance),
                          "y": max(frame["y"] + 1, height - 2) if height > frame["y"] else height}
                return StepSpec("分段走向门房外侧，绕开起点竖井", "goto", target,
                                {"type": "position", "target": target, "radius": 3},
                                retries=1, timeout_s=100, effect_class="replan"), None
            if height > frame["y"] + 5:
                target = max(height - 6, math.floor(frame["y"] + 3))
                return StepSpec("沿已确认门框的高度安全下探", "safe_descend",
                                {"targetY": target, "maxLayers": height - target, "fill": True, "detour": False},
                                {"type": "position", "target": {**position, "y": target}, "radius": 1.5},
                                retries=1, timeout_s=100, effect_class="replan"), None
        return S6_STEPS[7], 7
    supply = sustenance(state, reserve=4)
    if supply:
        return supply, None
    pickup = ranged_pickup("S6", state, ledger, 64)
    if pickup:
        return pickup, None
    loadout, loadout_index = ranged_loadout(inventory, 64, (state.get("resource_sites") or {}).get("combat_materials"),
                                           state.get("is_day"))
    if loadout:
        return loadout, loadout_index
    eyes_missing = max(0, 24 - inventory_count(inventory, "ender_eye"))
    if inventory_count(inventory, "ender_pearl") < eyes_missing:
        return action("hunt_enderman", {"count": eyes_missing, "radius": 48}, {"ender_pearl": eyes_missing}, "补齐剩余末影之眼所需珍珠", 310), None
    powder_missing = max(0, eyes_missing - inventory_count(inventory, "blaze_powder"))
    if powder_missing:
        if inventory_count(inventory, "blaze_rod") * 2 < powder_missing:
            ledger["late_game_block_reason"] = "缺少烈焰棒，当前库存不足以补齐末影之眼；需恢复 S5 下界补给"
            return None, None
        return action("craft", {"item": "blaze_powder", "count": powder_missing},
                      {"blaze_powder": eyes_missing}, "按现有眼与烈焰粉净缺口合成", 60), 4
    if eyes_missing:
        return action("craft", {"item": "ender_eye", "count": eyes_missing}, {"ender_eye": 24}, "补齐定位和激活所需末影之眼", 60), 5
    return S6_STEPS[6], 6
