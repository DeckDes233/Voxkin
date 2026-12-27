from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from voxkin.agent.goal_methods import _s4_stable_world_id
from voxkin.agent.goals import inventory_count
from voxkin.agent.obsidian_return import next_obsidian_waypoint
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, failure_reason
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.terrain_policy import (
    can_climb_for_supply,
    failed_attempts,
    finite_number,
    finite_position,
    plan_surface_ascent,
    relocation_emergency,
)


@dataclass(frozen=True)
class ObsidianSiteEvidence:
    avoid_positions: Sequence[dict]
    loaded_lava_only: bool
    water_unreachable: bool = False
    exhausted_lava: dict | None = None
    retreat: tuple[StepSpec, str] | None = None


@dataclass(frozen=True)
class ObsidianRouteProgress:
    history: Sequence[dict]
    failures: Mapping[str, Any]
    region: int
    trip: dict | None
    ascent_anchor: dict | None
    lowered_position: dict | None
    wet_region: int | None
    completed_bypasses: Sequence[str]


@dataclass(frozen=True)
class ObsidianRoutePlan:
    step: StepSpec
    method_key: str
    wet_region: int | None = None
    return_index: int | None = None


def inspect_obsidian_site(
    state: dict, history: Sequence[dict], avoid_positions: Sequence[dict], failures: Mapping[str, Any],
) -> ObsidianSiteEvidence:
    sites = avoid_positions
    position = state.get("position") or {}
    sky = (state.get("surface_access") or {}).get("sky_light")
    inventory = state.get("inventory") or {}
    loaded_lava_only = finite_number(sky) and sky < 12 and inventory_count(inventory, "water_bucket") > 0
    water_failures = ("没有装到水", "没有已加载的静止水源")
    local_failures = (*water_failures, "静止岩浆源耗尽")
    water_unreachable = False
    exhausted_lava = None
    for entry in reversed(history):
        if entry.get("status") == "succeeded" and str(entry.get("method_key") or "").startswith("s5:obsidian_retreat:"):
            break
        if entry.get("tool") != "collect_obsidian" or not entry.get("receipt_confirmed") or entry.get("status") == "rejected_before_start":
            continue
        if failure_reason(entry) == "nearby_hostiles":
            data = entry.get("result_data") or {}
            hostiles = data.get("hostiles") or []
            if (loaded_lava_only and state.get("overworld_mining_hostiles") == [] and hostiles
                    and all(isinstance(hostile, dict) and finite_number(hostile.get("distance"))
                            and hostile["distance"] > 8 for hostile in hostiles)):
                # 扩区搜索的十格警戒圈仍有效。在原地扫描时，沿用更近的采矿警戒圈。
                break
            terminal = _fresh_terminal_observation(entry, data) or {}
            stop = terminal.get("position")
            if (terminal.get("session_id") == state.get("session_id") and finite_position(stop)
                    and finite_position(position) and math.dist(
                        [position[a] for a in "xyz"], [stop[a] for a in "xyz"]) < 12):
                site = ":".join(str(math.floor(stop[a] / 8)) for a in "xyz")
                retreat_key = f"s5:obsidian_retreat:{site}"
                walk = not failed_attempts(failures, retreat_key)
                retreat = StepSpec("先离开有敌怪的黑曜石采集点", "explore_mining_site",
                                   {"min_distance": 12, "avoid_positions": [stop], "connected_route": walk, "covered_escape": True},
                                   {"type": "late_threat_relocation", "min_distance": 12},
                                   retries=1, timeout_s=160, effect_class="replan")
                return ObsidianSiteEvidence(
                    sites, loaded_lava_only, retreat=(retreat, retreat_key if walk else f"{retreat_key}:covered"),
                )
        detail = str(entry.get("result_detail") or "")
        if entry.get("status") in {"blocked", "failed", "partial"} and any(reason in detail for reason in local_failures):
            terminal = entry.get("terminal_observation") or (entry.get("result_data") or {}).get("observation") or {}
            old_world = _s4_stable_world_id(terminal)
            current_world = _s4_stable_world_id(state)
            if old_world and current_world and old_world != current_world:
                continue
            site = terminal.get("position")
            water_unreachable = any(reason in detail for reason in water_failures)
            if finite_position(site):
                if "静止岩浆源耗尽" in detail:
                    exhausted_lava = site
                if not any(abs(float(site["y"]) - p["y"]) < 5 and math.hypot(float(site["x"]) - p["x"], float(site["z"]) - p["z"]) < 8 for p in sites):
                    sites = [*sites, {a: float(site[a]) for a in "xyz"}][-128:]
        break
    return ObsidianSiteEvidence(sites, loaded_lava_only, water_unreachable=water_unreachable,
                                exhausted_lava=exhausted_lava)


def plan_obsidian_route(
    step: StepSpec, state: dict, key: str, evidence: ObsidianSiteEvidence, progress: ObsidianRouteProgress,
) -> ObsidianRoutePlan:
    region = progress.region
    position = state.get("position") or {}
    access = state.get("surface_access") or {}
    inventory = state.get("inventory") or {}
    sky = access.get("sky_light")
    if evidence.loaded_lava_only:
        step = replace(step, arguments={**step.arguments, "range": 16, "loaded_lava_only": True})
        key += ":loaded_lava"
    looking_for_water = bool(evidence.water_unreachable and inventory_count(inventory, "bucket")
                             and not inventory_count(inventory, "water_bucket"))
    trip = progress.trip
    if (trip and not trip["closed"] and state.get("overworld_mining_hostiles") == [] and not access.get("in_water")
            and not relocation_emergency(state)
            and finite_position(position) and state.get("ready") and state.get("alive")
            and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"):
        if inventory_count(inventory, "water_bucket"):
            route = dict(trip)
            target = next_obsidian_waypoint(route, state)
            if target:
                return_index = route.get("return_index")
                if math.dist([position[a] for a in "xyz"], [trip["outward"][0][a] for a in "xyz"]) <= 3:
                    collect = replace(step, arguments={**step.arguments, "range": 16, "loaded_lava_only": True})
                    return ObsidianRoutePlan(collect, key, return_index=return_index)
                label = ":".join(str(target[a]) for a in "xyz")
                args = {**target, "obsidian_return": True}
                if target["y"] < position["y"] - 3 and trip.get("old_exits"):
                    args["old_exits"] = trip["old_exits"][-16:]
                waypoint = StepSpec("沿已走过的干地返回原黑曜石采集点", "goto", args,
                                    {"type": "position", "target": target, "radius": 2.5, "site": "obsidian_return"},
                                    retries=1, timeout_s=150, effect_class="replan")
                return ObsidianRoutePlan(waypoint, f"s5:obsidian_return:{trip['source_id']}:{label}",
                                         return_index=return_index)
        if inventory_count(inventory, "bucket") and not inventory_count(inventory, "water_bucket"):
            step = replace(step, arguments={**step.arguments, "water_only": True},
                           verify={"type": "inventory", "items": {"water_bucket": 1}})
    if (looking_for_water and finite_position(position) and finite_number(sky) and sky < 12
            and not access.get("in_water") and can_climb_for_supply(state, require_daylight=False)):
        ascent = _plan_water_ascent(state, progress)
        if ascent is not None:
            return ascent
    relocation = _plan_region_exit(state, evidence, progress, looking_for_water=looking_for_water)
    if relocation is not None:
        return relocation
    if finite_position(position):
        # 重生后可能带着空桶在完全不同的矿区，正在找水和已经带水找岩浆也需要单独对账。
        search = "lava" if inventory_count(inventory, "water_bucket") else "water"
        x, y, z = (math.floor(position[a] / d) for a, d in (("x", 32), ("y", 8), ("z", 32)))
        return ObsidianRoutePlan(step, f"{key}:region{region}:{search}:{x}:{y}:{z}")
    return ObsidianRoutePlan(step, f"{key}:region{region}" if region else key)


def _plan_water_ascent(state: dict, progress: ObsidianRouteProgress) -> ObsidianRoutePlan | None:
    position = state["position"]
    access = state.get("surface_access") or {}
    trip = progress.trip
    history = progress.history
    region = progress.region
    # 上升一段仍在地下时继续向地表走，避免每升几格就重搜同一批无法取用的水源。
    route_key = f"s5:water_surface:{region}"
    anchor = progress.ascent_anchor
    lowered_position = progress.lowered_position
    beneath_blocked_level = finite_position(lowered_position) and math.floor(position["y"]) == math.floor(lowered_position["y"])
    ascent_key = route_key
    if finite_position(anchor):
        ascent_key += ":" + ":".join(str(math.floor(anchor[axis])) for axis in "xyz")
    exit_point = access.get("exit")
    y = math.floor(position["y"])
    if not beneath_blocked_level and finite_position(exit_point) and exit_point["y"] >= y + 2:
        exit_key = f"{ascent_key}:exit:{y}"
        if not failed_attempts(progress.failures, exit_key):
            args = {**exit_point, **({"obsidian_return": True} if trip and not trip["closed"] else {})}
            climb = StepSpec("沿已观察的出口到地表找水", "goto", args,
                             {"type": "position", "target": dict(exit_point), "radius": 2},
                             retries=1, timeout_s=100, effect_class="replan")
            return ObsidianRoutePlan(climb, exit_key)
    climb, climb_key = plan_surface_ascent(state, ascent_key, exit_point, history, progress.failures)
    if failed_attempts(progress.failures, climb_key) and not beneath_blocked_level:
        failed = [row for row in history if row.get("method_key") == climb_key
                  and row.get("status") in {"failed", "blocked", "partial"}]
        if (len(failed) >= failed_attempts(progress.failures, climb_key)
                and all(failure_reason(row) == "nearby_hostiles" for row in failed)):
            # 敌怪打断采矿仅证明当时不能开工，未证明上方顶板不可通过。
            climb_key += ":after_hostiles"
    if not beneath_blocked_level and not failed_attempts(progress.failures, climb_key):
        return ObsidianRoutePlan(climb, climb_key)
    # 上行受阻后沿有支撑的侧壁换到另一处。成功退低一层后先横移，避免走回原顶板。
    x, z = (math.floor(position[axis]) for axis in ("x", "z"))
    tried = {
        tuple(math.floor(start[axis]) for axis in "xyz")
        for row in history
        if row.get("receipt_confirmed") and row.get("status") in {"blocked", "failed", "partial"}
        and str(row.get("method_key") or "").startswith(f"{route_key}:under_roof:")
        and finite_position(start := row.get("baseline_position"))
    }
    headings = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
    for heading in sorted(headings, key=lambda h: (x + headings[h][0], y, z + headings[h][1]) in tried):
        bypass_key = f"{route_key}:under_roof:cell:{x}:{y}:{z}:{heading}"
        if not failed_attempts(progress.failures, bypass_key):
            bypass = StepSpec("绕开阻挡上行的顶板，再继续找地表水源", "strip_mine",
                              {"direction": heading, "length": 5, "branches": 0, "torchInterval": 0, "keep_roof": True},
                              {"type": "s5_shaft_displacement"}, retries=1, timeout_s=120, effect_class="replan")
            return ObsidianRoutePlan(bypass, bypass_key)
    lower_key = f"{route_key}:lower:{x // 8}:{y}:{z // 8}"
    if not beneath_blocked_level and not failed_attempts(progress.failures, lower_key):
        lower = StepSpec("退到下一层有支撑的岩石，再横移避开水底顶板", "safe_descend",
                         {"targetY": y - 1, "maxLayers": 1, "fill": False, "detour": False},
                         {"type": "max_height", "y": y - 1, "dimension": "overworld"},
                         retries=1, timeout_s=45, effect_class="replan")
        return ObsidianRoutePlan(lower, lower_key)
    return None


def _plan_region_exit(
    state: dict, evidence: ObsidianSiteEvidence, progress: ObsidianRouteProgress, *, looking_for_water: bool,
) -> ObsidianRoutePlan | None:
    position = state.get("position") or {}
    access = state.get("surface_access") or {}
    sky = access.get("sky_light")
    region = progress.region
    history = progress.history
    sites = evidence.avoid_positions
    exhausted_lava = evidence.exhausted_lava
    near_failed_site = finite_position(position) and any(
        abs(position["y"] - p["y"]) < 5 and math.hypot(position["x"] - p["x"], position["z"] - p["z"]) < 12
        for p in sites
    )
    # 底层开巷一旦离开已扫描的矿点，先从新落脚点扫描，不继续盲目开巷。
    leaving_aquifer = progress.wet_region == region and (
        not finite_position(position) or position["y"] > -54 or near_failed_site
    )
    if finite_position(position) and (leaving_aquifer or near_failed_site):
        mark_wet_region = None
        y = math.floor(float(position["y"]))
        cell = f"{math.floor(position['x'] / 8)}:{math.floor(position['z'] / 8)}"
        descent_key = f"s5:lava_descent:{region}:{y}:{cell}"
        # 分段下探可能在新高度才遇到含水层。用实际停点识别同一障碍，保留起点的原始回执。
        wet_stop = next(((row.get("terminal_observation") or {}).get("position")
                         for row in reversed(history)
                         if row.get("receipt_confirmed") and row.get("status") in {"failed", "blocked"}
                         and str(row.get("method_key") or "").startswith(f"s5:lava_descent:{region}:")
                         and "竖井连通水层" in str(row.get("result_detail") or "")), None)
        obstructed = failed_attempts(progress.failures, descent_key) or (
            finite_position(wet_stop) and abs(position["y"] - wet_stop["y"]) < 3
            and math.hypot(position["x"] - wet_stop["x"], position["z"] - wet_stop["z"]) < 4)
        if (not leaving_aquifer and exhausted_lava and abs(y - float(exhausted_lava["y"])) < 5 and y > -54
                and inventory_count(state.get("inventory") or {}, "water_bucket") and not obstructed):
            target = max(-54, y - 8)
            descend = StepSpec("带水桶分段下探，在新高度重新寻找岩浆", "safe_descend",
                               {"targetY": target, "maxLayers": y - target, "fill": True, "detour": False},
                               {"type": "position", "target": {**position, "y": target}, "radius": 1.5},
                               retries=1, timeout_s=110, effect_class="replan")
            return ObsidianRoutePlan(descend, descent_key)
        if ((not leaving_aquifer or y <= -54) and exhausted_lava and inventory_count(state.get("inventory") or {}, "water_bucket")
                and (obstructed or y <= -54)):
            completed = progress.completed_bypasses
            if y <= -54:
                # 同一片砾石的转角有不同落脚格。保留每个格子的开路回执。
                cell = f"cell:{math.floor(position['x'])}:{math.floor(position['z'])}"
            for heading in ("east", "north", "west", "south"):
                bypass_key = f"s5:lava_bypass:{region}:{math.floor(y / 8)}:{cell}:{heading}"
                if bypass_key in completed or failed_attempts(progress.failures, bypass_key):
                    continue
                bypass = StepSpec("沿有支撑的岩层横移，再寻找可达岩浆源", "strip_mine",
                                  {"direction": heading, "length": 8, "branches": 0, "torchInterval": 0, "keep_roof": True},
                                  {"type": "s5_shaft_displacement"}, retries=1, timeout_s=120, effect_class="replan")
                return ObsidianRoutePlan(bypass, bypass_key)
            if y <= -54:
                rise_key = f"s5:lava_bypass:{region}:{y}:{cell}:over_ledge"
                if rise_key not in completed and not failed_attempts(progress.failures, rise_key):
                    rise = StepSpec("沿安全台阶抬高两层，绕开低处的阻挡", "strip_mine", {"rise": 2},
                                    {"type": "min_height", "y": y + 2},
                                    retries=1, timeout_s=90, effect_class="replan")
                    return ObsidianRoutePlan(rise, rise_key)
            mark_wet_region = region
            leaving_aquifer = True
        surface_exit = access.get("exit")
        exit_key = f"s5:obsidian_exit:{region}:{y}"
        exit_above = finite_position(surface_exit) and float(surface_exit["y"]) > float(position["y"]) + 1
        exit_beside = (leaving_aquifer and finite_position(surface_exit) and not exit_above
                       and float(surface_exit["y"]) >= y
                       and math.hypot(surface_exit["x"] - position["x"], surface_exit["z"] - position["z"]) > 2)
        if exit_beside:
            exit_key += ":ledge"
        if ((not exhausted_lava or leaving_aquifer) and (exit_above or exit_beside)
                and failed_attempts(progress.failures, exit_key) < 2):
            target = {**surface_exit, "y": min(surface_exit["y"], y + 6)} if leaving_aquifer else dict(surface_exit)
            climb = StepSpec("向已观察到的出口上行，再换干地寻找资源", "goto", target,
                             {"type": "position", "target": target, "radius": 2},
                             retries=1, timeout_s=100, effect_class="replan")
            return ObsidianRoutePlan(climb, exit_key, wet_region=mark_wet_region)
        avoided = list(sites)
        relocation_key = f"s5:obsidian_relocate:{region}"
        if ((state.get("surface_access") or {}).get("sky_light") == 0
                and can_climb_for_supply(state, require_daylight=False)):
            exhausted = next((row for row in reversed(history)
                              if str(row.get("method_key") or "").startswith(relocation_key)
                              and row.get("tool") == "explore_mining_site"
                              and row.get("receipt_confirmed") is True and row.get("status") in {"blocked", "failed"}), {})
            data = exhausted.get("result_data") or {}
            origin = (data.get("relocation") or {}).get("origin")
            if ((data.get("relocation") or {}).get("attempted_positions") == []
                    and _fresh_terminal_observation(exhausted, data)
                    and finite_position(origin)
                    and math.dist([origin[a] for a in "xyz"], [position[a] for a in "xyz"]) < 4):
                climb, climb_key = plan_surface_ascent(state, relocation_key, surface_exit, history, progress.failures)
                if failed_attempts(progress.failures, climb_key) < 1:
                    if state.get("is_day") is True:
                        return ObsidianRoutePlan(climb, climb_key, wet_region=mark_wet_region)
                    if (state.get("is_day") is False and not (state.get("surface_access") or {}).get("in_water")
                            and state.get("overworld_mining_hostiles") == []):
                        wait_key = f"{climb_key}:daybreak"
                        if not failed_attempts(progress.failures, wait_key):
                            wait = StepSpec("留在干燥矿道等天亮，再沿台阶上行", "wait_for_day", {"timeout_s": 280},
                                            {"type": "daylight", "min_health": 1}, retries=1, timeout_s=295,
                                            effect_class="replan")
                            return ObsidianRoutePlan(wait, wait_key, wet_region=mark_wet_region)
        for entry in reversed(history):
            prior_key = str(entry.get("method_key") or "")
            if (prior_key != relocation_key and not prior_key.startswith(relocation_key + ":")) or entry.get("status") not in {"failed", "blocked"}:
                continue
            route = (entry.get("result_data") or {}).get("relocation") or {}
            # 井底出发时无法走到的岸上落点，上岸后应按新的连通地形重新寻路。
            origin = route.get("origin")
            if leaving_aquifer and finite_position(origin) and abs(float(origin["y"]) - y) >= 8:
                continue
            avoided.extend(p for p in route.get("attempted_positions", []) if finite_position(p))
        if leaving_aquifer and finite_number(sky) and sky >= 12:
            # 天光能照进竖井。先实测相通的干地，走不通才给井口挖台阶。
            cell = ":".join(str(math.floor(position[axis] / 8)) for axis in "xyz")
            land_connected = access.get("connected_land") is True
            surface_key = f"{relocation_key}:surface:{cell}:{'connected' if land_connected else 'shaft'}"
            if not failed_attempts(progress.failures, surface_key):
                relocation = StepSpec("沿连通的干地离开含水层", "explore_mining_site",
                                      {"min_distance": 24, "avoid_positions": [p for p in sites if abs(p["y"] - y) < 8],
                                       "connected_route": True, "prefer_higher_ground": True},
                                      {"type": "s5_obsidian_relocation", "min_distance": 24},
                                      retries=1, timeout_s=160, effect_class="replan")
                return ObsidianRoutePlan(relocation, surface_key, wet_region=mark_wet_region)
            if not land_connected and can_climb_for_supply(state, require_daylight=False):
                climb, climb_key = plan_surface_ascent(state, f"{surface_key}:shaft_lip", surface_exit, history, progress.failures)
                if not failed_attempts(progress.failures, climb_key):
                    return ObsidianRoutePlan(climb, climb_key, wet_region=mark_wet_region)
        relocation = StepSpec("前往新的干燥区域寻找水源和岩浆", "explore_mining_site",
                              {"min_distance": 32, "avoid_positions": avoided[:128]},
                              {"type": "s5_obsidian_relocation", "min_distance": 32},
                              retries=1, timeout_s=160, effect_class="replan")
        if looking_for_water and finite_number(sky) and sky >= 12:
            # 地表的水源搜索是新路线，井底的换位失败不占用地表搜索次数。
            return ObsidianRoutePlan(relocation, f"{relocation_key}:surface_water", wet_region=mark_wet_region)
        if leaving_aquifer:
            relocation_key += f":{math.floor(y / 8)}"
        return ObsidianRoutePlan(relocation, relocation_key, wet_region=mark_wet_region)
    return None
