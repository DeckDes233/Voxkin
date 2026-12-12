from __future__ import annotations

import math
import time
from copy import copy, deepcopy
from dataclasses import dataclass, replace
from typing import Any, Callable, Protocol

from voxkin.agent.cognitive_recovery import FORTRESS_PASSAGE, safe_at_fortress
from voxkin.agent.goal_methods import (
    S4_DIAMOND_TARGET,
    S2_SHELTER_BLOCKS,
    S3_MINING_PICKAXES,
    S3_OVERWORLD_WOOD_LOGS,
    S3_OVERWORLD_WOOD_SOURCES,
    _danger_now,
    _hunt_closing,
    _s3_wood_search_context,
    _s4_ensure_mining_pickaxe,
    choose_early_action,
    choose_early_survival_action,
    choose_s2_action,
    choose_s3_preflight_action,
    choose_s3_resource_action,
    choose_s4_preflight_action,
    choose_s4_resource_action,
    early_craft,
    s4_method_key,
    s5_portal_hint,
)
from voxkin.agent.goals import (
    GoalSpec,
    dimension_id,
    evaluate_condition,
    inventory_count,
)
from voxkin.agent.late_game_methods import (
    _S5_FLINT_SURFACE,
    S5_COVERED_EXIT_ASCENT,
    S5_FOOD_REARM,
    choose_s5_action,
    choose_s6_action,
    late_method_key,
    prepare_late_action,
    s5_carried_kelp_meal,
    s5_dry_surface_retreat,
    s5_emergency_food_exit,
    s5_furnace_retreat,
    s5_rearm_for_food,
    s5_supply_ascent_detour,
)
from voxkin.agent.obsidian_return import next_obsidian_waypoint, restore_obsidian_trip
from voxkin.agent.plans import S6_STEPS
from voxkin.agent.progress_budget import (
    S5_WOOD_FRONTIER_PROBE,
    S5_WOOD_LEDGE_ASCENT,
    S5_WOOD_NEW_GROUND,
)
from voxkin.agent.progress_monitor import absolute_deadline, nether_site
from voxkin.agent.recovery_evidence import (
    S4_SURFACE_SUPPLY_ASCENT,
    S4_SURFACE_SUPPLY_EXIT,
    S4_SURFACE_WOOD_RELOCATION,
    SurfaceWoodEvidence,
    _fresh_terminal_observation,
    dry_overworld_surface,
    failure_reason,
    s2_wool_survey_positions,
    surface_wood_evidence,
)
from voxkin.agent.resource_policy import batch_resource_step, choose_supply_opportunity
from voxkin.agent.runner import StepSpec
from voxkin.agent.s2_shoreline_recovery import plan_s2_dirt_shoreline
from voxkin.agent.s2_wool_recovery import choose_stalled_wool_recovery, relevant_stalled_wool_review
from voxkin.agent.s4_horizontal_recovery import (
    S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RELOCATION, choose_s4_horizontal_hazard_route, verified_s4_relocation_swim_handoff,
)
from voxkin.agent.s4_surface_renewal import S4_RENEWAL_ASCENT, choose_s4_surface_renewal
from voxkin.agent.s4_water_layer_recovery import choose_s4_water_layer_recovery
from voxkin.agent.station_craft_recovery import station_craft_evidence, station_craft_method, station_craft_step_matches
from voxkin.agent.strategy_choices import safe_to_deliberate, unsearched_wood_arrival
from voxkin.bridge.protocol import safety_holds_executor

S2_WOOL_THREAT_WAIT = "等待找羊警戒区清空，再继续原任务"
S4_FURNACE_RESUME = "s4:resume_open_furnace"

S6_STRONGHOLD_MAX_DESCENT_LAYERS = 96
S6_STRONGHOLD_SEGMENT_LAYERS = 8


@dataclass(frozen=True)
class PolicyDecision:
    step: StepSpec | None = None
    method_key: str = ""
    step_index: int | None = None
    wait_reason: str = ""
    wait_timeout: float | None = None
    block_reason: str = ""
    detail: str = ""
    refresh: bool = False

    @classmethod
    def blocked(cls, reason: str, detail: str) -> PolicyDecision:
        return cls(block_reason=reason, detail=detail)


class GoalPolicy(Protocol):
    def choose(self, world: dict, checkpoint: dict) -> PolicyDecision: ...

    def complete(self, world: dict, checkpoint: dict, completed_events: set[str]) -> tuple[bool, str]: ...

    def observe_action(self, checkpoint: dict, pending: dict, data: dict, world: dict, *, verified: bool) -> None: ...


class StageGoalPolicy:
    def __init__(
        self,
        goal: GoalSpec,
        checkpoint: dict,
        *,
        choose_s5: Callable = choose_s5_action,
        events: Callable[[int], list[dict]] | None = None,
    ) -> None:
        self.goal = goal
        self.state = checkpoint
        self.choose_s5 = choose_s5
        self._events = events

    @property
    def _method_stage(self) -> str:
        return method_stage(self.goal.stage, self.state)

    def choose(self, world: dict, completed_events: set[str]) -> PolicyDecision:
        stage = self.goal.stage
        if stage in {"S0", "S1"}:
            return self._choose_early(world)
        if stage == "S2":
            return self._choose_s2(world)
        if stage == "S3":
            return self._choose_s3(world)
        if self._method_stage == "S4":
            return self._choose_s4(world)
        if stage == "S5":
            return self._choose_s5(world)
        search = self.state.get("stronghold_search")
        if (isinstance(search, dict) and search.get("phase") != "frames_found"
                and str(world.get("dimension") or "").removeprefix("minecraft:") == "overworld"):
            return self._choose_stronghold(world)
        return self._choose_s6(world, completed_events)

    def complete(self, world: dict, completed_events: set[str], context: dict) -> tuple[bool, str]:
        return evaluate_condition(self.goal.acceptance, world, completed_events=completed_events, context=context)

    def prepare(
        self, state: dict, step: StepSpec, method_key: str, step_index: int | None,
    ) -> tuple[StepSpec, str, int | None]:
        if (
            self.goal.stage == "S5"
            and step.tool == "nether_travel"
        ):
            portal_hint = s5_portal_hint(self.state, state)
            if portal_hint is not None:
                step = replace(
                    step,
                    arguments={**step.arguments, "portal_hint": portal_hint},
                )

        if self._method_stage in {"S3", "S4"} and step.tool == "sleep_safe":
            method_key = f"wood_sleep:day{state.get('day')}"
        if step.tool == "hunt_animal" and self._method_stage in {"S3", "S4"} and self._method_failure_count(method_key):
            # 旧版曾把黄昏未开始的搜索记满次数。只有全部失败回执均来自关窗时段，才准入白天的新路线。
            failures = [entry for entry in self.state.get("action_history", [])
                        if entry.get("method_key") == method_key and entry.get("receipt_confirmed")
                        and entry.get("status") in {"failed", "blocked"}]
            if (len(failures) >= self._method_failure_count(method_key) and not _hunt_closing(state)
                    and all(_hunt_closing(e.get("terminal_observation") or {}) for e in failures)):
                method_key += ":daylight"
        if self.goal.stage == "S3" and step.tool == "hunt_animal" and self._can_climb_for_supply(state):
            access = state.get("surface_access") or {}
            exit_point = access.get("exit")
            position = state.get("position")
            if (self._finite_position(exit_point) and self._finite_position(position)
                    and access.get("in_water") is not True
                    and 2 <= exit_point["y"] - position["y"] <= 24
                    and math.hypot(exit_point["x"] - position["x"], exit_point["z"] - position["z"]) <= 8
                    and any(entry.get("tool") == "hunt_animal" and entry.get("receipt_confirmed")
                            and entry.get("status") in {"partial", "failed", "blocked"}
                            and self._finite_position(origin := entry.get("baseline_position"))
                            and math.dist(tuple(origin[a] for a in "xyz"), tuple(position[a] for a in "xyz")) <= 4
                            for entry in (self.state.get("action_history") or [])[-8:])):
                method_key = "s3:food_surface:exit:" + ",".join(str(math.floor(position[a] / 4)) for a in "xyz")
                step = StepSpec("从附近已观察的出口回到地表，再找食物", "goto", {**exit_point, "dry_only": True},
                                {"type": "position", "target": dict(exit_point), "radius": 2, "site": "surface_exit"},
                                retries=1, timeout_s=90, effect_class="replan")
        s1_wood_recovery = self.goal.stage == "S1"
        if (self.goal.stage in {"S1", "S2", "S3", "S4", "S5", "S6"} and step.tool == "mine_collect"
                and step.arguments.get("block") == "wood_log" and not step.arguments.get("within_reach")
                and step.verify.get("site") != S5_FOOD_REARM
                and (not s1_wood_recovery or self._method_failure_count(method_key))):
            step = replace(step, arguments={**step.arguments, "surface_wood": True})
            if self.goal.stage in {"S1", "S2", "S5", "S6"}:
                method_key += f":{_s3_wood_search_context(state) or 'unknown'}"
                step_index = None
            access = state.get("surface_access") or {}
            exit_point = access.get("exit")
            position = state.get("position")
            if (self._finite_position(exit_point) and self._finite_position(position)
                    and (access.get("connected_land") is not True or (
                        self._finite_number(access.get("sky_light")) and access["sky_light"] < 12))
                    and exit_point["y"] - position["y"] >= 2 and state.get("is_day") is True
                    and self._method_failure_count(f"{method_key}:exit") < 2):
                method_key += ":exit"
                step = StepSpec("先到已观察的见天出口，再找地表原木", "goto", dict(exit_point),
                                {"type": "position", "target": dict(exit_point), "radius": 2},
                                retries=1, timeout_s=90, effect_class="replan")
            elif s1_wood_recovery and self._finite_position(position):
                step, method_key = self._expand_wood_search(step, state, method_key)
            elif self._finite_position(position):
                step, method_key = self._plan_surface_wood_search(step, state, method_key)
        if self._method_stage in {"S3", "S4"} and step.tool == "goto" and self._method_failure_count(method_key):
            exit_point = (state.get("surface_access") or {}).get("exit")
            position = state.get("position")
            if step.verify.get("site") == "supply_ascent":
                exit_point = step.arguments
            if (self._finite_position(exit_point) and self._finite_position(position)
                    and self._finite_position(step.arguments) and step.arguments["y"] > position["y"]
                    and 2 <= exit_point["y"] - position["y"] <= 24
                    and math.hypot(exit_point["x"] - position["x"], exit_point["z"] - position["z"]) <= 9
                    and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"
                    and not _s3_relocation_emergency(state)):
                step, method_key = self._surface_ascent(state, method_key, exit_point)
            elif (self.goal.stage == "S3" and method_key == "s3:surface_route:shelter_anchor"
                  and exit_point is None and self._finite_position(position) and self._finite_position(step.arguments)
                  and step.arguments["y"] - position["y"] >= 6
                  and (state.get("surface_access") or {}).get("covered_footing") is True
                  and self._can_climb_for_supply(state)
                  and self._s3_anchor_unreachable_here(state, step.verify.get("target"))):
                step, method_key = self._surface_ascent(state, method_key)
                if step.tool == "strip_mine" and not step.arguments.get("fill_gaps"):
                    step = replace(step, arguments={**step.arguments, "prefer_connected_surface": True})
        if (self._method_stage in {"S3", "S4"} and step.tool == "strip_mine" and step.arguments.get("rise")
                and self._method_failure_count(method_key) and self._can_climb_for_supply(state)):
            water_y = (state.get("surface_access") or {}).get("shallow_exit_y")
            if self._finite_number(water_y) and 2 <= water_y - math.floor(state["position"]["y"]) <= 5:
                step = StepSpec("从已观察的浅水出口上浮并靠岸", "swim_out", {"shallow_exit": True},
                                {"type": "min_height", "y": water_y}, retries=1, timeout_s=55, effect_class="replan")
                method_key += ":shore"
        water_station = step.tool in {"craft", "smelt", "smelt_batch"}
        water_route = (self.goal.stage in {"S1", "S2", "S3", "S4", "S5", "S6"}
                       and step.tool in {"strip_mine", "goto", "mine_collect", "explore_mining_site", "collect_obsidian", "safe_descend"})
        water_shelter = self.goal.stage == "S2" and step.tool in {"hunt_material", "hunt_animal", "shear_sheep", "make_shelter"}
        if ((state.get("surface_access") or {}).get("in_water") is True
                and (water_station or water_route or water_shelter)):
            open_water = state["surface_access"].get("open_water") is True
            swim_args = {"shallow_exit": True, "radius": 16, "timeout": 35} if open_water else {"shallow_exit": False}
            step = StepSpec("先游到干地，再继续当前目标", "swim_out", swim_args,
                            {"type": "result_event", "event": "connected_bank_reached" if open_water else "dry_bank_reached"},
                            retries=1, timeout_s=55, effect_class="replan")
            method_key = f"{self.goal.stage.lower()}:swim_to_bank:{_s3_wood_search_context(state)}"
            ceiling = state["surface_access"].get("bank_ceiling")
            if self._finite_position(ceiling):
                method_key += f":headroom:{ceiling['x']}:{ceiling['y']}:{ceiling['z']}"
            if open_water:
                method_key += ":connected"
            if self.state.get("s4_flooded_shaft") and not open_water:
                step = replace(step, arguments={"block_flow": True})
                method_key += ":upstream"
            step_index = None
        return step, method_key, step_index

    def _choose_early(self, state: dict) -> PolicyDecision:
        step = choose_early_survival_action(state) or choose_early_action(self.goal.stage, state)
        if step is None:
            return PolicyDecision.blocked("early_dependencies", "目标未验收且没有可执行依赖")
        resource = step.arguments.get("block") or step.arguments.get("item") or "default"
        method_key = f"{self.goal.stage.lower()}:{step.tool}:{resource}"
        step_index = None
        return PolicyDecision(step, method_key)


    def _choose_s2(self, state: dict) -> PolicyDecision:
        step = choose_s2_action(state, self.state)
        if step is None:
            return PolicyDecision(wait_reason=self.state.get("s2_wait_reason") or "等待下一次夜晚或新鲜状态变化")
        stalled = choose_stalled_wool_recovery(state, self.state, step)
        if stalled is not None:
            return PolicyDecision(step=stalled.step, method_key=stalled.method_key,
                                  wait_reason=stalled.wait_reason, wait_timeout=15)
        method_key = f"s2:{step.tool}:{step.arguments.get('block') or step.arguments.get('item') or 'default'}"
        if step.verify.get("s2_meal_route"):
            site = ",".join(str(coord) for coord in step.verify["origin"])
            target = step.verify.get("target")
            destination = ":" + ",".join(str(target[axis]) for axis in "xyz") if target else ""
            method_key += f":meal:{site}{destination}"
        surface = state.get("surface_access") or {}
        feet = state.get("position")
        exit_point = surface.get("exit")
        isolated = (self._finite_position(feet) and self._finite_position(exit_point)
                    and exit_point["y"] >= feet["y"] + 2 and any(
                        a.get("receipt_confirmed") and (a.get("expected_condition") or {}).get("type") == "s2_wool_relocation"
                        and self._finite_number((path := (a.get("result_data") or {}).get("relocation") or {}).get("dry_ground_extent"))
                        and path["dry_ground_extent"] < 2 and self._finite_position(path.get("origin"))
                        and math.dist(tuple(feet[k] for k in "xyz"), tuple(path["origin"][k] for k in "xyz")) <= 2
                        for a in (self.state.get("action_history") or [])[-12:]))
        if (step.tool in {"hunt_material", "hunt_animal", "shear_sheep"} and self._finite_position(feet)
                and (isolated or self._finite_number(surface.get("sky_light")) and surface["sky_light"] < 8)
                and not surface.get("in_water") and self._can_climb_for_supply(state)):
            exit_key = f"s2:animal_surface:exit:{math.floor(feet['y'])}"
            if (not isolated and self._finite_position(exit_point) and feet["y"] + 1 < exit_point["y"] <= feet["y"] + 24
                    and not self._method_failure_count(exit_key)):
                step = StepSpec("先沿已观察的出口回到露天地面找动物", "goto", dict(exit_point),
                                {"type": "position", "target": dict(exit_point), "radius": 3, "site": "surface_exit"},
                                retries=1, timeout_s=80, effect_class="replan")
                method_key = exit_key
            else:
                step, method_key = self._surface_ascent(state, "s2:animal_surface", exit_point)
        if method_key == "s2:mine_collect:dirt":
            shoreline = plan_s2_dirt_shoreline(self.state, state, step, method_key)
            if shoreline is not None:
                step, method_key = shoreline
                if step is None:
                    return PolicyDecision(wait_reason=method_key)
                if step.tool != "mine_collect":
                    return PolicyDecision(step, method_key)
            step, method_key = self._plan_s2_dirt_collection(step, method_key, state)
            if step is None:
                return PolicyDecision(wait_reason="夜间取土点有敌怪，退路受阻，等待敌情、位置或天光变化")
            if (step.tool == "mine_collect" and state.get("is_day") is False and self._finite_position(feet)
                    and surface.get("connected_land") is True and not surface.get("in_water")
                    and state.get("overworld_mining_hostiles") == []
                    and any(inventory_count(state.get("inventory") or {}, item) for item in S2_SHELTER_BLOCKS)):
                camp_key = "s2:make_shelter:camp:site:" + ",".join(str(math.floor(feet[a] / 4)) for a in "xyz")
                if not self._method_failure_count(camp_key):
                    step = StepSpec("方块不足，先用脚下地形封闭一格营地", "make_shelter", {"size": 3, "use_ground": True},
                                    {"type": "sealed_camp"}, retries=1, timeout_s=85, effect_class="replan")
                    method_key = camp_key
        if step.tool == "make_shelter" and step.verify.get("type") == "shelter":
            site = (state.get("shelter") or {}).get("position") or state.get("position")
            if self._finite_position(site):
                method_key += ":site:" + ",".join(str(math.floor(site[a] / 4)) for a in "xyz")
        if method_key == "s2:hunt_material:wool":
            region = int(self.state.get("s2_wool_search_region", 0))
            if surface.get("connected_land") and self._finite_position(feet):
                previous_key = f"s2:wool_relocate:region{region}"
                for attempt in reversed((self.state.get("action_history") or [])[-16:]):
                    failure_key = str(attempt.get("method_key") or "")
                    if (failure_key != previous_key and not failure_key.startswith(previous_key + ":")) or not attempt.get("receipt_confirmed"):
                        continue
                    origin = ((attempt.get("result_data") or {}).get("relocation") or {}).get("origin")
                    if self._finite_position(origin) and feet["y"] - origin["y"] >= 3:
                        region += 1
                        self.state["s2_wool_search_region"] = region
                    break
            if region:
                method_key += f":region{region}"
            if self._method_failure_count(method_key) >= self.goal.budget.max_attempts_per_method:
                position = state.get("position") or {}
                if not all(self._finite_number(position.get(axis)) for axis in "xyz"):
                    return PolicyDecision.blocked("s2_wool_position_unknown", "缺少有效坐标，无法安全换区找羊")
                avoid = list(self.state.get("s2_wool_avoid_positions") or [])
                origin = {axis: float(position[axis]) for axis in "xyz"}
                if not any(math.hypot(p["x"] - origin["x"], p["z"] - origin["z"]) < 8 for p in avoid):
                    avoid.append(origin)
                self.state["s2_wool_avoid_positions"] = avoid[-128:]
                step = StepSpec("离开已搜索区域，寻找新的羊群", "explore_mining_site",
                                {"min_distance": 24, "avoid_positions": avoid[-128:]},
                                {"type": "s2_wool_relocation", "min_distance": 24},
                                retries=1, timeout_s=180.0, effect_class="replan")
                method_key = f"s2:wool_relocate:region{region}"
                if self._method_failure_count(method_key) and (
                        surface.get("connected_land") or
                        self._finite_number(surface.get("sky_light")) and surface["sky_light"] >= 12):
                    step = replace(step, arguments={**step.arguments, "connected_route": True, "surface_route": True})
                    method_key += ":connected"
                    if self._method_failure_count(method_key):
                        step = replace(step, arguments={**step.arguments, "min_distance": 10},
                                       verify={"type": "s2_wool_relocation", "min_distance": 10})
                        method_key += ":short"
            if step.tool == "hunt_material":
                surveyed = s2_wool_survey_positions(self.state.get("action_history") or [], state)
                if surveyed:
                    step = replace(step, arguments={**step.arguments, "surveyed_positions": surveyed})
        step_index: int | None = None
        return PolicyDecision(step, method_key)


    def _choose_s3(self, state: dict) -> PolicyDecision:
        relocation_required = bool(self.state.get("s3_low_oxygen_relocation_required"))
        preflight_ready, preflight_step = ((True, None) if relocation_required and not _s3_relocation_emergency(state)
                                           else choose_s3_preflight_action(state, self.state))
        if not preflight_ready and preflight_step is None:
            terminal_reason = str(self.state.pop("s3_preflight_terminal_reason", "") or "")
            if terminal_reason:
                return PolicyDecision.blocked("s3_preflight_route_exhausted", terminal_reason)
            return PolicyDecision(wait_reason=str(self.state.get("s3_preflight_wait_reason") or "等待 S3 下矿前置条件满足"))
        step = preflight_step or choose_s3_resource_action(state, self.state)
        if step is None:
            if self.state.get("s3_preflight_wait_reason"):
                return PolicyDecision(wait_reason=self.state["s3_preflight_wait_reason"])
            return PolicyDecision.blocked(
                "s3_ore_route_exhausted",
                str(self.state.get("s3_resource_block_reason") or "当前观察下没有可执行的 S3 资源动作"),
            )
        step_index = None
        resource = step.arguments.get("block") or step.arguments.get("item") or "default"
        if step.tool == "mine_collect" and resource in {"iron_ore", "deepslate_iron_ore"}:
            resource = f"{resource}:raw{inventory_count(state.get('inventory') or {}, 'raw_iron')}:region{int(self.state.get('s3_ore_regions', 0))}:route{int(self.state.get('s3_ore_expose_used', 0))}"
        if step.tool == "smelt_batch":
            resource = f"raw{inventory_count(state.get('inventory') or {}, 'raw_iron')}:ingot{inventory_count(state.get('inventory') or {}, 'iron_ingot')}"
        if step.tool == "goto":
            method_key = (f"s3:ore_return_surface:{int(self.state.get('s3_ore_regions', 0))}"
                          if step.description == "换矿区受阻，沿已知庇护所路线返回地表"
                          else "s3:surface_route:shelter_anchor")
        elif step.tool == "mine_collect" and resource == "wood_log" and step.arguments.get("within_reach"):
            method_key = "s3:surface_fuel_wood"
        elif step.tool == "mine_collect" and resource == "coal_ore" and step.arguments.get("local_vein"):
            method_key = "s3:nearby_coal"
        elif step.tool == "mine_collect" and resource in {*S3_OVERWORLD_WOOD_LOGS, "wood_log"}:
            context = _s3_wood_search_context(state) or "unknown"
            method_key = f"s3:wood_search:{context}:{resource}"
        else:
            method_key = f"s3:{step.tool}:{resource}"
        if step.arguments.get("stationary") and step.verify.get("stationary_method"):
            method_key = step.verify["stationary_method"]
        elif step.arguments.get("recover_owned") and step.verify.get("furnace_recovery_method"):
            method_key = step.verify["furnace_recovery_method"]
        if step.tool == "strip_mine" and step.verify.get("site") == "mining_exit":
            p = state["position"]
            method_key = f"s3:ore_relocate:climb:{math.floor(p['x']/8)}:{math.floor(p['y'])}:{math.floor(p['z']/8)}"
        elif step.tool == "strip_mine":
            method_key = f"s3:ore_expose:region{int(self.state.get('s3_ore_regions', 0))}:{int(self.state.get('s3_ore_expose_used', 0)) + 1}"
        elif step.tool == "explore_mining_site" and step.verify.get("type") == "s3_mining_relocation":
            method_key = f"s3:ore_relocate:{int(self.state.get('s3_ore_regions', 0))}"
            if step.arguments.get("connected_route"):
                p = state["position"]
                method_key += f":connected:{math.floor(p['x']/8)}:{math.floor(p['y']/4)}:{math.floor(p['z']/8)}"
        return PolicyDecision(step, method_key)


    def _choose_s4(self, state: dict) -> PolicyDecision:
        preflight_ready, preflight_step = choose_s4_preflight_action(state, self.state)
        if not preflight_ready and preflight_step is None:
            block_reason = str(self.state.get("s4_preflight_block_reason") or "")
            if block_reason:
                return PolicyDecision.blocked("s4_preflight_blocked", block_reason)
            return PolicyDecision(wait_reason=str(self.state.get("s4_preflight_wait_reason") or "等待 S4 下矿前置条件满足"))
        self.state.pop("s4_resource_block_reason", None)
        if preflight_step is None and not self.state.get("s4_threat_position"):
            if (self.state.get("s4_safe_route_fallback_pending") and not self.state.get("s4_flooded_shaft")
                    and not self.state.get(S4_HORIZONTAL_HAZARD)
                    and inventory_count(state.get("inventory") or {}, "diamond") < S4_DIAMOND_TARGET):
                water_route = choose_s4_water_layer_recovery(state, self.state, self._method_failure_count)
                if water_route is not None:
                    return PolicyDecision(*water_route)
            renewal = choose_s4_surface_renewal(state, self.state, self._method_failure_count)
            if renewal is not None:
                proposed, route = renewal
                return PolicyDecision(proposed, route) if proposed else PolicyDecision(wait_reason=route, wait_timeout=10)
        step = preflight_step or choose_s4_resource_action(state, self.state)
        if step is None:
            return PolicyDecision.blocked(
                "s4_resource_route_exhausted",
                str(self.state.get("s4_resource_block_reason") or "当前观察下没有可执行的 S4 资源动作"),
            )
        step_index = None
        method_key = s4_method_key(step, state, self.state)
        horizontal = choose_s4_horizontal_hazard_route(step, method_key, state, self.state, self._method_failure_count)
        if horizontal is not None:
            proposed, route = horizontal
            if (proposed and proposed.verify.get("site") in {S4_HORIZONTAL_RELOCATION, S4_RENEWAL_ASCENT}
                    and proposed.verify.get("continuation_of")):
                monitor = self.state.get("autonomy") or {}
                incident = (self.state.get(S4_HORIZONTAL_HAZARD) or {}).get("incident_action_id")
                watchdog = self.state.get("progress_watchdog") or {}
                if (not incident or monitor.get("s4_horizontal_recovery_incident") != incident
                        or (self.state.get("counters") or {}).get("actions", 0) >= watchdog.get("action_limit", 0)
                        or self._events is None or not verified_s4_relocation_swim_handoff(proposed.verify, self._events(128), state)):
                    return PolicyDecision(wait_reason="等待核对脱险后的新干地脚位", wait_timeout=10)
            return PolicyDecision(proposed, route) if proposed else PolicyDecision(wait_reason=route, wait_timeout=10)
        if step.arguments.get("prefer_higher_ground") and self._method_failure_count(method_key):
            step = replace(step, arguments={**step.arguments, "connected_route": False})
            method_key += ":sampled"
        if step.verify.get("type") == "s4_threat_relocation" and self._method_failure_count(method_key):
            walk_key = method_key + ":connected_retreat"
            walk = not self._method_failure_count(walk_key)
            step = replace(step, arguments={**step.arguments, "covered_escape": True, "connected_route": walk})
            method_key = walk_key if walk else method_key + ":covered_escape"
        flood = self.state.get("s4_flooded_shaft")
        bypass_type = "s4_water_bypass"
        hazard = None
        returned_to_ledge = False
        if flood and step.tool == "strip_mine" and step.arguments.get("shaft"):
            step = StepSpec("离开进水的阶梯，再从干地重新下探", "explore_mining_site",
                            {"min_distance": 12, "avoid_positions": [flood["position"]]},
                            {"type": "s4_water_relocation", "min_distance": 12},
                            retries=1, timeout_s=160, effect_class="replan")
            method_key = f"s4:leave_flood:{flood['action_id']}"
            hazard = flood["position"]
        elif step.verify.get("type") == "s4_surface_relocation" and (state.get("surface_access") or {}).get("sky_light") == 0:
            hazard = step.arguments["avoid_positions"][-1]
            bypass_type = "s4_ledge_bypass"
            # 走回旧阶梯也可能满足换位距离；再次抵达同一悬空点时改挖侧路。
            returned_to_ledge = hazard in (self.state.get("s4_surface_stops") or [])
        if hazard and (returned_to_ledge or self._method_failure_count(method_key)):
            for direction in ("east", "west", "north", "south"):
                bypass_key = f"{method_key}:tunnel:{direction}"
                if bypass_type == "s4_ledge_bypass":
                    bypass_key += f":{hazard['x']}:{hazard['z']}"
                if self._method_failure_count(bypass_key):
                    continue
                step = StepSpec("从干燥侧壁开出新矿道并复核水平位移", "strip_mine",
                                {"direction": direction, "length": 8, "branches": 0, "torchInterval": 0},
                                {"type": bypass_type, "hazard": hazard},
                                retries=1, timeout_s=160, effect_class="replan")
                method_key = bypass_key
                break
        return PolicyDecision(step, method_key)


    def _choose_s5(self, state: dict) -> PolicyDecision:
        step, step_index = self.choose_s5(state, self.state)
        if step is None and self.state.get("s5_rebuild_pickaxe"):
            return PolicyDecision(refresh=True)
        step, step_index = prepare_late_action(step, step_index, state, self.state)
        if step is None:
            if self.state.get("late_game_wait_reason"):
                return PolicyDecision(wait_reason=self.state["late_game_wait_reason"])
            return PolicyDecision.blocked("s5_dependencies", str(self.state.get("late_game_block_reason") or "等待 S5 补给或可用路线"))
        method_key = late_method_key("S5", step, state.get("position"))
        if step.tool == "raid_fortress" and step.arguments.get("scout_only") and self._finite_position(state.get("position")):
            step, method_key = self._fortress_scout_method(step, state, method_key)
            if step.tool != "raid_fortress":
                step_index = None
        if step.tool == "collect_obsidian":
            step, method_key = self._s5_obsidian_site(step, state, method_key)
            if step.tool != "collect_obsidian" or step.arguments.get("water_only"):
                step_index = None
        return PolicyDecision(step, method_key, step_index)


    def _choose_stronghold(self, state: dict) -> PolicyDecision:
        search = self.state["stronghold_search"]
        if search.get("phase") not in {"descend", "bearing"}:
            recovery = self.state.get("recovery")
            explicitly_resuming = isinstance(recovery, dict) and (
                recovery.get("reason") == "explicit_resume"
                or recovery.get("s6_explicit_search_resume") is True
            )
            if search.get("phase") == "blocked" and search.get("resume_allowed") is True and explicitly_resuming:
                # 显式恢复只重试保存的搜索；Bridge 会重新核对安全条件和门框。
                search = {**search, "phase": "descend", "resume_allowed": False}
            else:
                return PolicyDecision.blocked(
                    "s6_stronghold_search_stopped",
                    str(search.get("stop_reason") or "本次要塞搜索没有可安全续跑的下探阶段；不会重投末影之眼"),
                )
        search_id = str(search.get("search_id") or "")
        if not search_id:
            return PolicyDecision.blocked("s6_stronghold_search_id_missing", "要塞搜索账本缺少 search_id；不会重投末影之眼")
        descent = search.get("descent")
        try:
            layers = int(descent.get("layers_completed", 0)) if isinstance(descent, dict) else -1
            max_layers = int(descent.get("max_layers", 0)) if isinstance(descent, dict) else 0
            segment_layers = int(descent.get("segment_layers", 0)) if isinstance(descent, dict) else 0
        except (TypeError, ValueError, OverflowError):
            layers, max_layers, segment_layers = -1, 0, 0
        if (
            not 0 <= layers <= S6_STRONGHOLD_MAX_DESCENT_LAYERS
            or not 1 <= max_layers <= S6_STRONGHOLD_MAX_DESCENT_LAYERS
            or layers > max_layers
            or not 1 <= segment_layers <= S6_STRONGHOLD_SEGMENT_LAYERS
        ):
            return PolicyDecision.blocked("s6_stronghold_search_invalid_budget", "要塞搜索下探账本无效；不会重投末影之眼")
        corridor = search.get("corridor")
        if layers >= max_layers and not corridor:
            return PolicyDecision.blocked("s6_stronghold_descent_budget", "要塞下探层数预算耗尽；没有观察到门框")
        step = StepSpec(
            "安全分段下探并新扫描要塞门框",
            "throw_eye",
            {"resume_search": dict(search)},
            {"type": "always"},
            retries=0,
            timeout_s=120,
            effect_class="non_replayable",
        )
        step_index = None
        method_key = f"s6:stronghold_search:{search_id}:layer:{layers}"
        if isinstance(corridor, dict):
            step = replace(step, description="沿已观察的要塞走廊探索并核对门框")
            method_key = f"s6:stronghold_search:{search_id}:corridor:{corridor.get('steps')}"
        if search.get("phase") == "bearing":
            used = search["eye_accounting"]["throws_completed"]
            step = replace(step, description="从已观察的投眼方向恢复定位",
                           arguments={**S6_STEPS[6].arguments, "count": search["throw_limit"], "resume_search": dict(search)},
                           timeout_s=310)
            method_key = f"s6:stronghold_search:{search_id}:bearing:{used}"
        return PolicyDecision(step, method_key)


    def _choose_s6(self, state: dict, completed_events: set[str]) -> PolicyDecision:
        step, step_index = choose_s6_action(state, self.state, completed_events)
        step, step_index = prepare_late_action(step, step_index, state, self.state)
        if step is None:
            if self.state.get("late_game_wait_reason"):
                return PolicyDecision(wait_reason=self.state["late_game_wait_reason"])
            return PolicyDecision.blocked("s6_dependencies", str(self.state.get("late_game_block_reason") or "等待 S6 补给或可用路线"))
        method_key = late_method_key("S6", step, state.get("position"))
        return PolicyDecision(step, method_key, step_index)


    def _s3_anchor_unreachable_here(self, state: dict, target: dict | None) -> bool:
        if not self._finite_position(target):
            return False
        position = state["position"]
        for row in reversed(self.state.get("action_history", [])):
            if (row.get("method_key") != "s3:surface_route:shelter_anchor" or row.get("tool") != "goto"
                    or row.get("status") not in {"failed", "blocked"} or failure_reason(row) != "coordinate_unreachable"
                    or (row.get("expected_condition") or {}).get("target") != target):
                continue
            terminal = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
            end = terminal.get("position")
            if (terminal.get("session_id") == state.get("session_id") and self._finite_position(end)
                    and math.dist([end[a] for a in "xyz"], [position[a] for a in "xyz"]) < 8):
                return True
        return False

    @staticmethod
    def _can_climb_for_supply(state: dict, *, require_daylight: bool = True) -> bool:
        return ((not require_daylight or state.get("is_day") is True)
                and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"
                and not _s3_relocation_emergency(state)
                and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES))

    def _surface_ascent(self, state: dict, route_key: str, target: dict | None = None) -> tuple[StepSpec, str]:
        position = state["position"]
        start_y = math.floor(position["y"])
        args = {"rise": 6}
        target = target or (state.get("surface_access") or {}).get("exit")
        if self._finite_position(target) and target["y"] > position["y"]:
            args["rise"] = min(6, max(1, math.floor(target["y"]) - start_y))
            dx, dz = target["x"] - position["x"], target["z"] - position["z"]
            if max(abs(dx), abs(dz)) >= 1:
                args["direction"] = ("east" if dx > 0 else "west") if abs(dx) > abs(dz) else ("south" if dz > 0 else "north")
        key = f"{route_key}:ascent:{start_y}"
        if not any(inventory_count(state.get("inventory") or {}, item) for item in (*S3_MINING_PICKAXES, "wooden_pickaxe", "golden_pickaxe")):
            args.update(rise=min(2, args["rise"]), clear_by_hand=True)
            key += ":hand"
        for row in reversed(self.state.get("action_history", [])):
            if not str(row.get("method_key") or "").startswith(f"{route_key}:ascent:") or failure_reason(row) != "no_safe_ascent":
                continue
            terminal = _fresh_terminal_observation(row, row.get("result_data") or {}) or {}
            stop = terminal.get("position")
            if (terminal.get("session_id") != state.get("session_id") or not self._finite_position(stop)
                    or math.floor(stop["y"]) != start_y
                    or math.dist([position[a] for a in "xyz"], [stop[a] for a in "xyz"]) >= 4):
                continue
            gap_key = f"{key}:fill_gaps"
            if inventory_count(state.get("inventory") or {}, "cobblestone") and not self._method_failure_count(gap_key):
                args["fill_gaps"] = True
                key = gap_key
                break
            escape_args = {"min_distance": 8, "avoid_positions": [stop], "connected_route": True}
            if self._finite_position(target):
                escape_args["toward"] = target
            return (StepSpec("沿已连通的干地离开卡住的阶梯", "explore_mining_site", escape_args,
                             {"type": "surface_ascent_relocation", "min_distance": 8}, retries=1, timeout_s=120,
                             effect_class="replan"), f"{key}:dry_route")
        return (StepSpec("沿安全台阶分段返回地表", "strip_mine", args,
                         {"type": "min_height", "y": start_y + args["rise"]}, retries=1, timeout_s=160,
                         effect_class="replan"), key)

    def _plan_s2_dirt_collection(self, step: StepSpec, key: str, state: dict) -> tuple[StepSpec | None, str]:
        history = self.state.get("action_history", [])
        failure_count = self._method_failure_count(key)
        if failure_count and self._finite_number(state.get("health")) and float(state["health"]) > 10:
            failures = [row for row in history if row.get("method_key") == key and row.get("receipt_confirmed")
                        and row.get("status") in {"blocked", "failed"}]
            if (len(failures) >= failure_count and all(failure_reason(row) == "low_health"
                    and self._finite_number(hp := (row.get("terminal_observation") or {}).get("health"))
                    and float(hp) <= 8 for row in failures)):
                key += ":healthy"
        feet = state.get("position")
        if not self._finite_position(feet):
            return step, key
        for row in reversed(history):
            data = row.get("result_data") or {}
            if (row.get("tool") != "mine_collect" or (row.get("arguments") or {}).get("block") != "dirt"
                    or row.get("status") not in {"blocked", "failed"} or failure_reason(row) != "nearby_hostiles"):
                continue
            terminal = _fresh_terminal_observation(row, data) or {}
            hazard = terminal.get("position")
            if (terminal.get("session_id") != state.get("session_id") or terminal.get("dimension") != state.get("dimension")
                    or not self._finite_position(hazard) or abs(hazard["y"] - feet["y"]) >= 8):
                continue
            site = f"{math.floor(hazard['x'] / 8)}:{math.floor(hazard['z'] / 8)}"
            if math.hypot(feet["x"] - hazard["x"], feet["z"] - hazard["z"]) < 8:
                if state.get("overworld_mining_hostiles") == []:
                    return step, f"{key}:clear:{site}"
                retreat_key = f"s2:shelter_retreat:{site}"
                args = {"min_distance": 12, "avoid_positions": [hazard], "connected_route": True}
                if self._method_failure_count(retreat_key):
                    args["covered_escape"] = True
                    retreat_key += ":covered"
                    if any(r.get("method_key") == retreat_key and failure_reason(r) == "no_dry_retreat"
                           and ((r.get("result_data") or {}).get("relocation") or {}).get("attempted_positions") == []
                           for r in history):
                        args["connected_route"] = False
                        retreat_key += ":dig"
                        if self._method_failure_count(retreat_key):
                            if state.get("is_day") is False:
                                return None, retreat_key
                            if state.get("is_day") is True and any(r.get("method_key") == retreat_key
                                    and r.get("receipt_confirmed") is True
                                    and (r.get("terminal_observation") or {}).get("is_day") is False for r in history):
                                args = {"min_distance": 12, "avoid_positions": [hazard], "connected_route": True}
                                retreat_key += ":daylight"
                retreat = StepSpec("离开有敌怪的取土点，再补建棚材料", "explore_mining_site",
                                   args,
                                   {"type": "s2_threat_relocation", "min_distance": 12}, timeout_s=150, effect_class="replan")
                return retreat, retreat_key
            return replace(step, arguments={**step.arguments, "avoid_positions": [hazard]}), f"{key}:away_from:{site}"
        return step, key

    def _plan_surface_wood_search(self, step: StepSpec, state: dict, local_key: str) -> tuple[StepSpec, str]:
        site = self.state.get("s4_wood_rescan_site") or {}
        position, arrived = state.get("position"), site.get("position")
        if (self._method_stage == "S4" and site.get("action_id") and site.get("session_id") == state.get("session_id")
                and self._finite_position(position) and self._finite_position(arrived)
                and math.dist([position[a] for a in "xyz"], [arrived[a] for a in "xyz"]) < 8):
            local_key += f":after_move:{site['action_id']}"
        evidence = surface_wood_evidence(self.state.get("action_history", []), state)
        if (not self._method_failure_count(local_key) and not evidence.stalled_here
                and evidence.searched_range < step.arguments.get("range", 64)):
            return step, local_key
        return self._expand_wood_search(step, state, local_key, evidence)

    def _expand_wood_search(self, step: StepSpec, state: dict, local_key: str, evidence: SurfaceWoodEvidence | None = None) -> tuple[StepSpec, str]:
        wide_key = f"{local_key}:wide"
        position = state["position"]
        access = state.get("surface_access") or {}
        evidence = evidence or surface_wood_evidence(self.state.get("action_history", []), state)
        trunks, unreachable = evidence.trunks, evidence.avoid
        args = {**step.arguments, "range": 128}
        if unreachable:
            wide_key += ":other_trees"
            args["avoid_positions"] = [*(args.get("avoid_positions") or []), *unreachable][-128:]
            trunks = [p for p in trunks if all(math.hypot(p["x"] - q["x"], p["z"] - q["z"]) >= 8 for q in unreachable)]
        if evidence.searched_range < 128 and not self._method_failure_count(wide_key):
            return replace(step, arguments=args), wide_key
        frontier = evidence.frontier_trunk
        nearest = min(trunks, key=lambda p: math.hypot(p["x"] - position["x"], p["z"] - position["z"]), default=frontier)
        sky = access.get("sky_light")
        exit_point = access.get("exit")
        confined = (self._finite_position(exit_point) and access.get("connected_land") is not True
                    and 2 <= exit_point["y"] - position["y"] <= 24)
        relocation_key = f"{local_key}:relocate"
        connected_key = f"{relocation_key}:connected"
        survey = {}
        survey_at_feet = False
        seen_site = False
        for entry in reversed(self.state.get("action_history", [])):
            key = str(entry.get("method_key") or "")
            if (key != connected_key and not key.startswith(connected_key + ":site:")) or not entry.get("receipt_confirmed"):
                continue
            data = entry.get("result_data") or {}
            measured = data.get("relocation") or {}
            start = measured.get("origin")
            if entry.get("status") not in {"blocked", "failed"} or not self._finite_position(start):
                continue
            seen_site = True
            if abs(position["y"] - start["y"]) < 3 and math.hypot(position["x"] - start["x"], position["z"] - start["z"]) < 8:
                survey = measured
                connected_key = key
                if self._method_stage == "S4" and measured.get("attempted_positions") == []:
                    observed = _fresh_terminal_observation(entry, data) or {}
                    end = observed.get("position")
                    survey_at_feet = (
                        observed.get("alive") is True and observed.get("session_id") == state.get("session_id")
                        and self._finite_position(end)
                        and all(math.dist([p[a] for a in "xyz"], [position[a] for a in "xyz"]) <= 1 for p in (start, end))
                    )
                break
        if seen_site and not survey:
            # 角色已上到另一层或走出旧岸边，旧地面的半径与次数不能描述此处的通路。
            connected_key += ":site:" + ":".join(str(math.floor(position[axis])) for axis in "xyz")
        extent = survey.get("dry_ground_extent")
        on_surface = access.get("connected_land") is True or (self._finite_number(sky) and sky >= 12)
        connected = bool(on_surface and (self._method_failure_count(relocation_key) or frontier))
        # 连通干地的候选必须比期望位移多一格。已测不到 17 格时，先沿现有干地短走。
        short_supported = (connected and survey_at_feet and access.get("dry_footing") is True
                           and type(extent) in (float, int) and 13 <= extent < 17)
        short_key = f"{connected_key}:short"
        use_short = short_supported and not self._method_failure_count(short_key)
        pocket = short_supported or self._finite_number(extent) and float(extent) < 16
        if (not use_short and self._method_failure_count(relocation_key)
                and ((self._finite_number(sky) and sky < 12) or confined or pocket)
                and str(state.get("dimension")).removeprefix("minecraft:") == "overworld" and not _s3_relocation_emergency(state)):
            ascent, ascent_key = self._surface_ascent(state, local_key)
            if nearest and pocket and ascent.tool == "strip_mine" and "direction" not in ascent.arguments:
                dx, dz = nearest["x"] - position["x"], nearest["z"] - position["z"]
                if max(abs(dx), abs(dz)) >= 1:
                    direction = ("east" if dx > 0 else "west") if abs(dx) > abs(dz) else ("south" if dz > 0 else "north")
                    ascent = replace(ascent, arguments={**ascent.arguments, "direction": direction})
            if (ascent.tool == "explore_mining_site" or self._can_climb_for_supply(state)
                    or ascent.arguments.get("clear_by_hand")) and not self._method_failure_count(ascent_key):
                return ascent, ascent_key
        avoid = self.state.setdefault("s3_wood_avoid_positions", [])
        if not any(math.hypot(p["x"] - position["x"], p["z"] - position["z"]) < 8 for p in avoid):
            avoid.append({axis: position[axis] for axis in "xyz"})
        del avoid[:-128]
        minimum = (12 if use_short else 16) if connected else 40
        arguments = {"min_distance": minimum, "avoid_positions": list(avoid)}
        if connected:
            arguments["connected_route"] = True
            if nearest:
                arguments["toward"] = nearest
            if frontier:
                arguments["surface_route"] = True
        verification = {"type": "s3_wood_relocation", "min_distance": minimum}
        if use_short:
            verification["site"] = "s4_short_wood_relocation"
        relocation = StepSpec("离开已搜索的林木区域，寻找新的干燥落脚点", "explore_mining_site", arguments,
                              verification, retries=1, timeout_s=180, effect_class="replan")
        return relocation, short_key if use_short else connected_key if connected else relocation_key

    def _fortress_scout_method(self, step: StepSpec, world: dict, key: str) -> tuple[StepSpec, str]:
        # 局部失败次数属于已走到的区块；阶段总预算仍覆盖全部区块。
        pos = world["position"]
        key += f":chunk:{math.floor(pos['x'] / 16)}:{math.floor(pos['z'] / 16)}"
        return self._fortress_portal_exit(step, world, key)

    def _s5_terrain_detour(self, world: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S5" or world.get("on_fire"):
            return None
        if str(world.get("dimension")).removeprefix("minecraft:") == "overworld":
            detour = s5_supply_ascent_detour(world, self.state)
            if detour:
                original, _ = choose_s5_action(world, self.state)
                if original and original.tool == "hunt_animal":
                    return detour, late_method_key("S5", detour)
            return None
        if not safe_at_fortress(world):
            return None
        history = self.state.get("action_history") or []
        scout = next((row for row in reversed(history) if row.get("tool") == "raid_fortress"), {})
        data = scout.get("result_data") or {}
        evidence = data.get("fortress_evidence") or {}
        route = evidence.get("route") or {}
        terminal = _fresh_terminal_observation(scout, data) or {}
        if (scout.get("receipt_confirmed") is not True or scout.get("status") != "blocked"
                or route.get("terrain_exhausted") is not True or evidence.get("observed_blocks")
                or route.get("origin") != world.get("nether_footing")
                or nether_site(terminal) != nether_site(world)
                or type(terminal.get("revision")) is not int or type(world.get("revision")) is not int
                or terminal["revision"] > world["revision"]):
            return None
        scout_step, _ = choose_s5_action(world, self.state)
        if scout_step is None or scout_step.tool != "raid_fortress" or not scout_step.arguments.get("scout_only"):
            return None
        key = late_method_key("S5", scout_step, world.get("position"))
        detour, key = self._fortress_scout_method(scout_step, world, key)
        if detour.tool in {"strip_mine", "safe_descend", "goto"} and not self._method_failure_count(key):
            return detour, key
        return None

    def _fortress_portal_exit(self, step: StepSpec, state: dict, key: str) -> tuple[StepSpec, str]:
        position = state["position"]
        history = self.state.get("action_history") or []
        # 本区可步行地形已走遍，按实到过的位置向外开巷。每次开挖仍由桥接逐格检查。
        scout = next((a for a in reversed(history) if a.get("tool") == "raid_fortress"
                      and a.get("receipt_confirmed") and a.get("status") in {"failed", "blocked"}), {})
        evidence = (scout.get("result_data") or {}).get("fortress_evidence") or {}
        route = evidence.get("route") or {}
        origin = route.get("origin")
        scoped_key = str(scout.get("method_key") or "")
        observed_survey = self._finite_position(origin) and bool(step.arguments.get("surveyed"))
        x, y, z = (math.floor(position[a]) for a in "xyz")
        footing_y = state.get("nether_footing_y")
        if type(footing_y) is int and footing_y == y + 1 and footing_y - position["y"] <= 0.15:
            y = footing_y
        stay_high = step.arguments.get("min_survey_y")
        gallery = f"{key}:gallery:{x // 8}:{y // 4}:{z // 8}"
        if type(stay_high) is int:
            gallery += f":shelf:{stay_high}"
        excavated = self.state.get("s5_scout_after_excavation")
        if self._finite_position(excavated) and math.dist((x + 0.5, y, z + 0.5), tuple(excavated[a] for a in "xyz")) <= 2:
            sample_key = f"{gallery}:sample:{x}:{y}:{z}"
            if not any(a.get("method_key") == sample_key and a.get("receipt_confirmed")
                       and a.get("status") != "rejected_before_start" for a in history):
                return step, sample_key
        for descent in reversed(history):
            if (descent.get("tool") != "strip_mine" or not descent.get("receipt_confirmed")
                    or (descent.get("result_data") or {}).get("reason") != "no_safe_stair"):
                continue
            before = descent.get("baseline_position")
            after = (descent.get("terminal_observation") or {}).get("position")
            departure_y = before["y"] if self._finite_position(before) else None
            rule = descent.get("expected_condition") or {}
            shaft = (descent.get("arguments") or {}).get("shaft")
            if (departure_y is None and str(descent.get("method_key") or "").endswith(":descend")
                    and rule.get("type") == "max_height" and rule.get("dimension") == "the_nether"
                    and type(rule.get("y")) is int and type(shaft) is int and 2 <= shaft <= 8):
                departure_y = rule["y"] + shaft
            if (departure_y is not None and self._finite_position(after)
                    and 2 <= departure_y - y <= 8 and math.dist((x + 0.5, y, z + 0.5), tuple(after[a] for a in "xyz")) <= 3):
                recovery_key = f"{gallery}:restore_stairs:{x}:{y}:{z}"
                if (not self._method_failure_count(recovery_key) and not _s3_relocation_emergency(state)
                        and inventory_count(state.get("inventory") or {}, "cobblestone") >= 4):
                    rise = math.ceil(departure_y - y)
                    return (StepSpec("补上断开的落脚格，沿原坡回到下探前的高度", "strip_mine",
                                     {"rise": rise, "fill_gaps": True},
                                     {"type": "min_height", "y": y + rise, "dimension": "the_nether"},
                                     retries=1, timeout_s=110, effect_class="replan"), recovery_key)
            break
        lengths = None
        for action in reversed(history):
            if not action.get("receipt_confirmed") or action.get("status") == "rejected_before_start":
                continue
            terminal = action.get("terminal_observation") or {}
            if not state.get("session_id") or terminal.get("session_id") != state["session_id"]:
                continue
            data = action.get("result_data") or {}
            passages = data.get("nether_passages") or {}
            if (action.get("tool") == "strip_mine" and passages.get("origin") == {"x": x, "y": y, "z": z}
                    and isinstance(passages.get("lengths"), dict)):
                lengths = passages["lengths"]
                break
            # 角色从当前格启程并实际改动地形后，需要重新测这格。原地失败的步行和观察保留证据。
            start = action.get("baseline_position")
            if (action.get("tool") in {"strip_mine", "safe_descend", "raid_fortress"}
                    and self._finite_position(start) and tuple(math.floor(start[a]) for a in "xyz") == (x, y, z)
                    and action.get("status") == "succeeded"):
                break
        revisiting = observed_survey and self._method_failure_count(gallery) >= 2
        local_origins = [
            (((a.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}).get("origin")
            for a in history if a.get("tool") == "raid_fortress" and a.get("status") == "blocked" and a.get("receipt_confirmed")
        ][-12:]
        nearby_heights = [p["y"] for p in local_origins if self._finite_position(p)
                          and math.hypot(x - p["x"], z - p["z"]) <= 24]
        same_level = observed_survey and sum(abs(y - h) < 4 for h in nearby_heights) >= 4
        no_lower_bank = sum(
            1 for a in history[-32:] if a.get("tool") in {"safe_descend", "strip_mine"} and a.get("receipt_confirmed")
            and (a.get("result_data") or {}).get("reason") == "no_exit_bank"
            and self._finite_position(p := (a.get("terminal_observation") or {}).get("position"))
            and abs(y - p["y"]) <= 1 and math.hypot(x - p["x"], z - p["z"]) <= 8
        ) >= 2
        if (observed_survey and y <= 64 and route.get("attempted_waypoints") == 0
                and not evidence.get("observed_blocks") and not _s3_relocation_emergency(state)
                and state.get("nether_mining_hostiles") == []):
            no_exit = [p for p in local_origins if self._finite_position(p)
                       and abs(p["y"] - y) <= 0.15 and math.hypot(x + 0.5 - p["x"], z + 0.5 - p["z"]) <= 2]
            escape_key = f"{gallery}:column_exit:{x}:{y}:{z}"
            if len(no_exit) >= 2 and not self._method_failure_count(escape_key):
                return (StepSpec("底层已反复确认无路，沿已观察竖井回到上层", "goto",
                                 {"x": x, "y": y + 32, "z": z, "nether_column": True},
                                 {"type": "min_height", "y": y + 4, "dimension": "the_nether"},
                                 retries=1, timeout_s=75, effect_class="replan"), escape_key)
        branch_key = f"{gallery}:branch"
        if (observed_survey and step.arguments.get("allow_branch_change")
                and not any(a.get("method_key") == branch_key and a.get("receipt_confirmed")
                            and a.get("status") != "rejected_before_start" for a in history)):
            return step, branch_key
        short_passages_only = lengths is not None and not any(type(n) is int and n >= 4 for n in lengths.values())
        resurvey_key = f"{gallery}:resurvey:{x}:{y}:{z}"
        if observed_survey and short_passages_only and not any(
            a.get("method_key") == resurvey_key and a.get("status") != "rejected_before_start" for a in history
        ) and (not lengths or any(
            a.get("tool") == "strip_mine" and a.get("receipt_confirmed")
            and (a.get("terminal_observation") or {}).get("session_id") == state.get("session_id")
            and str(a.get("method_key") or "").startswith(f"{key}:passage:{x}:{y}:{z}:")
            for a in history
        )):
            return replace(step, arguments={**step.arguments, "allow_branch_change": True}), resurvey_key
        wide_ledge_key = f"{gallery}:widen:{x}:{y}:{z}"
        if (observed_survey and route.get("attempted_waypoints") == 0 and state.get("nether_mining_hostiles") == []
                and inventory_count(state.get("inventory") or {}, "cobblestone") >= 4
                and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)
                and not _s3_relocation_emergency(state) and not self._method_failure_count(wide_ledge_key)):
            for action in reversed(history[-32:]):
                terminal = (action.get("terminal_observation") or {}).get("position")
                if (action.get("tool") == "strip_mine" and action.get("receipt_confirmed")
                        and (action.get("result_data") or {}).get("reason") == "no_safe_ascent"
                        and self._finite_position(terminal)
                        and math.dist((x + 0.5, y, z + 0.5), tuple(terminal[a] for a in "xyz")) <= 2):
                    return (StepSpec("先加宽可见岩台，再沿干地开两级台阶", "strip_mine", {"rise": 2, "fill_gaps": True},
                                     {"type": "min_height", "y": y + 2, "dimension": "the_nether"},
                                     retries=1, timeout_s=110, effect_class="replan"), wide_ledge_key)
        stationary = (scoped_key.startswith(key + ":") and (scoped_key.endswith(":follow_cells") or ":gallery:" in scoped_key)
                      and not route.get("visited") and self._finite_position(origin))
        if ((revisiting or stationary or same_level or no_lower_bank)
                and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)
                and not _s3_relocation_emergency(state)):
            if not (revisiting or same_level or no_lower_bank) and math.dist((x, y, z), tuple(origin[a] for a in "xyz")) >= 4:
                return step, gallery
            ascent_key = f"{gallery}:ascend"
            if state.get("nether_mining_hostiles") == [] and any(
                a.get("method_key") == ascent_key and a.get("receipt_confirmed")
                and (a.get("result_data") or {}).get("reason") == "nearby_hostiles" for a in history
            ):
                ascent_key += ":threat_cleared"
            ascent_ceiling = 90 if no_lower_bank or step.arguments.get("allow_branch_change") else 72
            if ((same_level or no_lower_bank) and y < ascent_ceiling
                    and not any(abs(y + 6 - h) < 3 for h in nearby_heights)
                    and not self._method_failure_count(ascent_key)):
                return (StepSpec("当前高度已反复侦察，开安全上行台阶到未走过的岩层", "strip_mine", {"rise": 6},
                                 {"type": "min_height", "y": y + 6, "dimension": "the_nether"},
                                 retries=1, timeout_s=140, effect_class="replan"), ascent_key)
            descent_key = f"{gallery}:descend"
            shelf = next((a.get("result_data") or {} for a in reversed(history)
                          if a.get("method_key") == descent_key and a.get("receipt_confirmed")
                          and (a.get("result_data") or {}).get("reason") == "no_safe_stair"), {})
            column_key = f"{gallery}:column:{x}:{z}"
            if (y >= 54 and stay_high is None and not no_lower_bank and len(shelf.get("candidates") or []) == 4
                    and all(c.get("reason") == "unsupported" for c in shelf["candidates"])
                    and not self._method_failure_count(column_key)
                    and any(inventory_count(state.get("inventory") or {}, item) >= 8 for item in
                            ("cobblestone", "dirt", "stone", "deepslate", "netherrack", "cobbled_deepslate"))):
                return (StepSpec("核对玄武岩台地下方落脚点，逐层垫方块下降", "safe_descend",
                                 {"targetY": y - 8, "maxLayers": 8, "fill": True, "detour": False, "require_exit_bank": True},
                                 {"type": "max_height", "y": y - 8, "dimension": "the_nether"},
                                 retries=1, timeout_s=130, effect_class="replan"), column_key)
            if ((revisiting or same_level) and stay_high is None and not no_lower_bank
                    and y >= 54 and not any(abs(y - 6 - h) < 3 for h in nearby_heights)
                    and not self._method_failure_count(descent_key)):
                return (StepSpec("从反复走过的高台开六级安全台阶，换一层侦察要塞", "strip_mine",
                                 {"shaft": 6, "length": 1, "branches": 0, "torchInterval": 0, "require_exit_bank": True},
                                 {"type": "max_height", "y": y - 6, "dimension": "the_nether"},
                                 retries=1, timeout_s=140, effect_class="replan"), descent_key)
            surveyed = [p for p in step.arguments.get("surveyed", []) if isinstance(p, dict)
                        and self._finite_number(p.get("x")) and self._finite_number(p.get("z"))]
            occupied_cells = set()
            for action in history[-48:]:
                if action.get("tool") not in {"raid_fortress", "strip_mine"} or not action.get("receipt_confirmed"):
                    continue
                terminal = action.get("terminal_observation") or {}
                ground = terminal.get("position")
                if (str(terminal.get("dimension")).removeprefix("minecraft:") == "the_nether"
                        and self._finite_position(ground) and abs(ground["y"] - y) <= 0.15):
                    occupied_cells.add((math.floor(ground["x"]), math.floor(ground["z"])))
            structures = [entry["position"] for entry in (evidence.get("observed_blocks") or [])
                          if isinstance(entry, dict) and self._finite_position(entry.get("position"))]
            toward = min(structures, key=lambda p: math.hypot(x - p["x"], z - p["z"]), default=None)
            directions = [("east", 1, 0), ("south", 0, 1), ("west", -1, 0), ("north", 0, -1)]
            length = 24 if revisiting else 12
            def frontier_score(direction):
                _, dx, dz = direction
                end_x, end_z = x + length * dx, z + length * dz
                if toward:
                    return -math.hypot(end_x - toward["x"], end_z - toward["z"])
                distances = [math.hypot(end_x - p["x"], end_z - p["z"]) for p in surveyed]
                return min(distances) + distances[0] if distances else 0
            directions.sort(key=frontier_score, reverse=True)
            for heading, dx, dz in directions:
                dig_key = f"{key}:passage:{x}:{y}:{z}:{heading}"
                if self._method_failure_count(dig_key):
                    continue
                span = length
                if lengths is not None:
                    safe = lengths.get(heading, 0)
                    if type(safe) is not int or not 1 <= safe <= 4:
                        continue
                    if safe < 4:
                        span = safe
                if span < 4 and (x + span * dx, z + span * dz) in occupied_cells:
                    continue
                start, stop = sorted([[x, y, z], [x + span * dx, y, z + span * dz]])
                if any(isinstance(leg, list) and len(leg) == 2 and all(isinstance(p, list) and len(p) == 3 for p in leg)
                       and all(leg[0][a] <= start[a] <= stop[a] <= leg[1][a] for a in range(3))
                       for leg in self.state.get("s5_passage_traversals") or []):
                    continue
                target = {"x": x + span * dx + 0.5, "y": y, "z": z + span * dz + 0.5}
                return (StepSpec("沿有支撑的下界岩层开巷，到新位置侦察要塞", "strip_mine",
                                 {"direction": heading, "length": span, "branches": 0, "torchInterval": 0},
                                 {"type": "position", "target": target, "radius": 0.45 if span < 4 else 2,
                                  "dimension": "the_nether", "site": FORTRESS_PASSAGE},
                                 retries=1, timeout_s=140, effect_class="replan"), dig_key)
        if not observed_survey and not self._method_failure_count(key):
            return step, key
        for action in reversed(self.state.get("action_history") or []):
            if action.get("method_key") != key or action.get("status") not in {"failed", "blocked"}:
                continue
            route = ((action.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
            origin = route.get("origin")
            if route.get("attempted_waypoints") != 0 or not self._finite_position(origin):
                break
            position = state["position"]
            y = math.floor(position["y"])
            if abs(y - origin["y"]) >= 4:
                return step, f"{key}:layer:{y // 4}"
            bank = state.get("nether_portal_bank")
            if (bank in {"north", "south", "west", "east"} and not _s3_relocation_emergency(state)
                    and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)):
                return (StepSpec("从下界门旁的实心岩坡分段上行", "strip_mine", {"rise": 4, "direction": bank},
                                 {"type": "min_height", "y": y + 4}, retries=1, timeout_s=150, effect_class="replan"),
                        f"{key}:bank:{bank}:{y}")
            break
        if observed_survey and (lengths is not None or self._method_failure_count(gallery) >= self.goal.budget.max_attempts_per_method):
            # 穷尽当前落脚点后，沿已走过的下界干地回到另一个路口，再从那里向外找。
            tried = {a.get("method_key") for a in history if a.get("status") != "rejected_before_start"}
            candidates = []
            for entry in reversed(history):
                if entry.get("tool") != "raid_fortress" or not entry.get("receipt_confirmed"):
                    continue
                route = ((entry.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
                if str(route.get("dimension")).removeprefix("minecraft:") != "the_nether":
                    continue
                for p in route.get("visited") or []:
                    if self._finite_position(p) and abs(y - p["y"]) <= 4 and (stay_high is None or p["y"] >= stay_high):
                        distance = math.hypot(x - p["x"], z - p["z"])
                        if 8 <= distance <= 24:
                            candidates.append((abs(distance - 14), p))
            for _, p in sorted(candidates, key=lambda candidate: candidate[0]):
                target = {a: math.floor(p[a]) for a in "xyz"}
                move_key = f"{gallery}:regroup:{target['x']}:{target['y']}:{target['z']}"
                if move_key not in tried:
                    return (StepSpec("沿实走过的安全路线回到另一个下界路口", "goto", {**target, "nether_safe": True},
                                     {"type": "position", "target": target, "radius": 2, "dimension": "the_nether"},
                                     timeout_s=90, effect_class="replan"), move_key)
        if observed_survey:
            return step, gallery
        return step, key

    def _s5_obsidian_site(self, step: StepSpec, state: dict, key: str) -> tuple[StepSpec, str]:
        region = int(self.state.get("s5_obsidian_region", 0))
        sites = self.state.setdefault("s5_obsidian_avoid_positions", [])
        position = state.get("position") or {}
        access = state.get("surface_access") or {}
        inventory = state.get("inventory") or {}
        sky = access.get("sky_light")
        loaded_lava_only = self._finite_number(sky) and sky < 12 and inventory_count(inventory, "water_bucket") > 0
        if loaded_lava_only:
            step = replace(step, arguments={**step.arguments, "range": 16, "loaded_lava_only": True})
            key += ":loaded_lava"
        water_failures = ("没有装到水", "没有已加载的静止水源")
        local_failures = (*water_failures, "静止岩浆源耗尽")
        water_unreachable = False
        exhausted_lava = None
        for entry in reversed(self.state.get("action_history", [])):
            if entry.get("status") == "succeeded" and str(entry.get("method_key") or "").startswith("s5:obsidian_retreat:"):
                break
            if entry.get("tool") != "collect_obsidian" or not entry.get("receipt_confirmed") or entry.get("status") == "rejected_before_start":
                continue
            if failure_reason(entry) == "nearby_hostiles":
                data = entry.get("result_data") or {}
                hostiles = data.get("hostiles") or []
                if (loaded_lava_only and state.get("overworld_mining_hostiles") == [] and hostiles
                        and all(isinstance(hostile, dict) and self._finite_number(hostile.get("distance"))
                                and hostile["distance"] > 8 for hostile in hostiles)):
                    # 扩区搜索的十格警戒圈仍有效。在原地扫描时，沿用更近的采矿警戒圈。
                    break
                terminal = _fresh_terminal_observation(entry, data) or {}
                stop = terminal.get("position")
                if (terminal.get("session_id") == state.get("session_id") and self._finite_position(stop)
                        and self._finite_position(position) and math.dist(
                            [position[a] for a in "xyz"], [stop[a] for a in "xyz"]) < 12):
                    site = ":".join(str(math.floor(stop[a] / 8)) for a in "xyz")
                    retreat_key = f"s5:obsidian_retreat:{site}"
                    walk = not self._method_failure_count(retreat_key)
                    retreat = StepSpec("先离开有敌怪的黑曜石采集点", "explore_mining_site",
                                       {"min_distance": 12, "avoid_positions": [stop], "connected_route": walk, "covered_escape": True},
                                       {"type": "late_threat_relocation", "min_distance": 12},
                                       retries=1, timeout_s=160, effect_class="replan")
                    return retreat, retreat_key if walk else f"{retreat_key}:covered"
            detail = str(entry.get("result_detail") or "")
            if entry.get("status") in {"blocked", "failed", "partial"} and any(reason in detail for reason in local_failures):
                site = (entry.get("terminal_observation") or (entry.get("result_data") or {}).get("observation") or {}).get("position")
                water_unreachable = any(reason in detail for reason in water_failures)
                if self._finite_position(site):
                    if "静止岩浆源耗尽" in detail:
                        exhausted_lava = site
                    if not any(abs(float(site["y"]) - p["y"]) < 5 and math.hypot(float(site["x"]) - p["x"], float(site["z"]) - p["z"]) < 8 for p in sites):
                        sites.append({a: float(site[a]) for a in "xyz"})
                        del sites[:-128]
            break
        looking_for_water = water_unreachable and inventory_count(inventory, "bucket") and not inventory_count(inventory, "water_bucket")
        if self.state.get("stage") == "S5" and not self.state.get("s5_obsidian_trip_restored"):
            restore_obsidian_trip(self.state, lambda: self._events(2048) if self._events else [])
            self.state["s5_obsidian_trip_restored"] = True
        trip = self.state.get("s5_obsidian_trip")
        if (trip and not trip["closed"] and state.get("overworld_mining_hostiles") == [] and not access.get("in_water")
                and not _s3_relocation_emergency(state)
                and self._finite_position(position) and state.get("ready") and state.get("alive")
                and str(state.get("dimension")).removeprefix("minecraft:") == "overworld"):
            if inventory_count(inventory, "water_bucket"):
                target = next_obsidian_waypoint(trip, state)
                if target:
                    if math.dist([position[a] for a in "xyz"], [trip["outward"][0][a] for a in "xyz"]) <= 3:
                        return replace(step, arguments={**step.arguments, "range": 16, "loaded_lava_only": True}), key
                    label = ":".join(str(target[a]) for a in "xyz")
                    args = {**target, "obsidian_return": True}
                    if target["y"] < position["y"] - 3 and trip.get("old_exits"):
                        args["old_exits"] = trip["old_exits"][-16:]
                    return (StepSpec("沿已走过的干地返回原黑曜石采集点", "goto", args,
                                     {"type": "position", "target": target, "radius": 2.5, "site": "obsidian_return"},
                                     retries=1, timeout_s=150, effect_class="replan"), f"s5:obsidian_return:{trip['source_id']}:{label}")
            if inventory_count(inventory, "bucket") and not inventory_count(inventory, "water_bucket"):
                step = replace(step, arguments={**step.arguments, "water_only": True},
                               verify={"type": "inventory", "items": {"water_bucket": 1}})
        if (looking_for_water and self._finite_position(position) and self._finite_number(sky) and sky < 12
                and not access.get("in_water") and self._can_climb_for_supply(state, require_daylight=False)):
            # 上升一段仍在地下时继续向地表走，避免每升几格就重搜同一批无法取用的水源。
            route_key = f"s5:water_surface:{region}"
            anchor = self.state.get("s5_water_ascent_anchor")
            lowered_position = self.state.get("s5_water_lowered_position")
            beneath_blocked_level = self._finite_position(lowered_position) and math.floor(position["y"]) == math.floor(lowered_position["y"])
            ascent_key = route_key
            if self._finite_position(anchor):
                ascent_key += ":" + ":".join(str(math.floor(anchor[axis])) for axis in "xyz")
            exit_point = access.get("exit")
            y = math.floor(position["y"])
            if not beneath_blocked_level and self._finite_position(exit_point) and exit_point["y"] >= y + 2:
                exit_key = f"{ascent_key}:exit:{y}"
                if not self._method_failure_count(exit_key):
                    args = {**exit_point, **({"obsidian_return": True} if trip and not trip["closed"] else {})}
                    return (StepSpec("沿已观察的出口到地表找水", "goto", args,
                                     {"type": "position", "target": dict(exit_point), "radius": 2},
                                     retries=1, timeout_s=100, effect_class="replan"), exit_key)
            climb, climb_key = self._surface_ascent(state, ascent_key, exit_point)
            if self._method_failure_count(climb_key) and not beneath_blocked_level:
                failed = [row for row in self.state.get("action_history", []) if row.get("method_key") == climb_key
                          and row.get("status") in {"failed", "blocked", "partial"}]
                if (len(failed) >= self._method_failure_count(climb_key)
                        and all(failure_reason(row) == "nearby_hostiles" for row in failed)):
                    # 敌怪打断采矿仅证明当时不能开工，未证明上方顶板不可通过。
                    climb_key += ":after_hostiles"
            if not beneath_blocked_level and not self._method_failure_count(climb_key):
                return climb, climb_key
            # 上行受阻后沿有支撑的侧壁换到另一处。成功退低一层后先横移，避免走回原顶板。
            x, z = (math.floor(position[axis]) for axis in ("x", "z"))
            tried = {
                tuple(math.floor(start[axis]) for axis in "xyz")
                for row in self.state.get("action_history", [])
                if row.get("receipt_confirmed") and row.get("status") in {"blocked", "failed", "partial"}
                and str(row.get("method_key") or "").startswith(f"{route_key}:under_roof:")
                and self._finite_position(start := row.get("baseline_position"))
            }
            headings = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
            for heading in sorted(headings, key=lambda h: (x + headings[h][0], y, z + headings[h][1]) in tried):
                bypass_key = f"{route_key}:under_roof:cell:{x}:{y}:{z}:{heading}"
                if not self._method_failure_count(bypass_key):
                    return (StepSpec("绕开阻挡上行的顶板，再继续找地表水源", "strip_mine",
                                     {"direction": heading, "length": 5, "branches": 0, "torchInterval": 0, "keep_roof": True},
                                     {"type": "s5_shaft_displacement"},
                                     retries=1, timeout_s=120, effect_class="replan"), bypass_key)
            lower_key = f"{route_key}:lower:{x // 8}:{y}:{z // 8}"
            if not beneath_blocked_level and not self._method_failure_count(lower_key):
                return (StepSpec("退到下一层有支撑的岩石，再横移避开水底顶板", "safe_descend",
                                 {"targetY": y - 1, "maxLayers": 1, "fill": False, "detour": False},
                                 {"type": "max_height", "y": y - 1, "dimension": "overworld"},
                                 retries=1, timeout_s=45, effect_class="replan"), lower_key)
        near_failed_site = self._finite_position(position) and any(
            abs(position["y"] - p["y"]) < 5 and math.hypot(position["x"] - p["x"], position["z"] - p["z"]) < 12
            for p in sites
        )
        # 底层开巷一旦离开已扫描的矿点，先从新落脚点扫描，不继续盲目开巷。
        leaving_aquifer = self.state.get("s5_wet_region") == region and (
            not self._finite_position(position) or position["y"] > -54 or near_failed_site
        )
        if self._finite_position(position) and (leaving_aquifer or near_failed_site):
            y = math.floor(float(position["y"]))
            cell = f"{math.floor(position['x'] / 8)}:{math.floor(position['z'] / 8)}"
            descent_key = f"s5:lava_descent:{region}:{y}:{cell}"
            # 分段下探可能在新高度才遇到含水层。用实际停点识别同一障碍，保留起点的原始回执。
            wet_stop = next(((row.get("terminal_observation") or {}).get("position")
                             for row in reversed(self.state.get("action_history", []))
                             if row.get("receipt_confirmed") and row.get("status") in {"failed", "blocked"}
                             and str(row.get("method_key") or "").startswith(f"s5:lava_descent:{region}:")
                             and "竖井连通水层" in str(row.get("result_detail") or "")), None)
            obstructed = self._method_failure_count(descent_key) or (
                self._finite_position(wet_stop) and abs(position["y"] - wet_stop["y"]) < 3
                and math.hypot(position["x"] - wet_stop["x"], position["z"] - wet_stop["z"]) < 4)
            if (not leaving_aquifer and exhausted_lava and abs(y - float(exhausted_lava["y"])) < 5 and y > -54
                    and inventory_count(state.get("inventory") or {}, "water_bucket") and not obstructed):
                target = max(-54, y - 8)
                descend = StepSpec("带水桶分段下探，在新高度重新寻找岩浆", "safe_descend",
                                   {"targetY": target, "maxLayers": y - target, "fill": True, "detour": False},
                                   {"type": "position", "target": {**position, "y": target}, "radius": 1.5},
                                   retries=1, timeout_s=110, effect_class="replan")
                return descend, descent_key
            if ((not leaving_aquifer or y <= -54) and exhausted_lava and inventory_count(state.get("inventory") or {}, "water_bucket")
                    and (obstructed or y <= -54)):
                completed = self.state.get("s5_lava_bypasses") or []
                if y <= -54:
                    # 同一片砾石的转角有不同落脚格。保留每个格子的开路回执。
                    cell = f"cell:{math.floor(position['x'])}:{math.floor(position['z'])}"
                for heading in ("east", "north", "west", "south"):
                    bypass_key = f"s5:lava_bypass:{region}:{math.floor(y / 8)}:{cell}:{heading}"
                    if bypass_key in completed or self._method_failure_count(bypass_key):
                        continue
                    bypass = StepSpec("沿有支撑的岩层横移，再寻找可达岩浆源", "strip_mine",
                                      {"direction": heading, "length": 8, "branches": 0, "torchInterval": 0, "keep_roof": True},
                                      {"type": "s5_shaft_displacement"}, retries=1, timeout_s=120, effect_class="replan")
                    return bypass, bypass_key
                if y <= -54:
                    rise_key = f"s5:lava_bypass:{region}:{y}:{cell}:over_ledge"
                    if rise_key not in completed and not self._method_failure_count(rise_key):
                        return (StepSpec("沿安全台阶抬高两层，绕开低处的阻挡", "strip_mine", {"rise": 2},
                                         {"type": "min_height", "y": y + 2},
                                         retries=1, timeout_s=90, effect_class="replan"), rise_key)
                self.state["s5_wet_region"] = region
                leaving_aquifer = True
            surface_exit = (state.get("surface_access") or {}).get("exit")
            exit_key = f"s5:obsidian_exit:{region}:{y}"
            exit_above = self._finite_position(surface_exit) and float(surface_exit["y"]) > float(position["y"]) + 1
            exit_beside = (leaving_aquifer and self._finite_position(surface_exit) and not exit_above
                           and float(surface_exit["y"]) >= y
                           and math.hypot(surface_exit["x"] - position["x"], surface_exit["z"] - position["z"]) > 2)
            if exit_beside:
                exit_key += ":ledge"
            if ((not exhausted_lava or leaving_aquifer) and (exit_above or exit_beside)
                    and self._method_failure_count(exit_key) < 2):
                target = {**surface_exit, "y": min(surface_exit["y"], y + 6)} if leaving_aquifer else dict(surface_exit)
                climb = StepSpec("向已观察到的出口上行，再换干地寻找资源", "goto", target,
                                 {"type": "position", "target": target, "radius": 2},
                                 retries=1, timeout_s=100, effect_class="replan")
                return climb, exit_key
            avoided = list(sites)
            relocation_key = f"s5:obsidian_relocate:{region}"
            if ((state.get("surface_access") or {}).get("sky_light") == 0
                    and self._can_climb_for_supply(state, require_daylight=False)):
                exhausted = next((row for row in reversed(self.state.get("action_history", []))
                                  if str(row.get("method_key") or "").startswith(relocation_key)
                                  and row.get("tool") == "explore_mining_site"
                                  and row.get("receipt_confirmed") is True and row.get("status") in {"blocked", "failed"}), {})
                data = exhausted.get("result_data") or {}
                origin = (data.get("relocation") or {}).get("origin")
                if ((data.get("relocation") or {}).get("attempted_positions") == []
                        and _fresh_terminal_observation(exhausted, data)
                        and self._finite_position(origin)
                        and math.dist([origin[a] for a in "xyz"], [position[a] for a in "xyz"]) < 4):
                    climb, climb_key = self._surface_ascent(state, relocation_key, surface_exit)
                    if self._method_failure_count(climb_key) < 1:
                        if state.get("is_day") is True:
                            return climb, climb_key
                        if (state.get("is_day") is False and not (state.get("surface_access") or {}).get("in_water")
                                and state.get("overworld_mining_hostiles") == []):
                            wait_key = f"{climb_key}:daybreak"
                            if not self._method_failure_count(wait_key):
                                return StepSpec("留在干燥矿道等天亮，再沿台阶上行", "wait_for_day", {"timeout_s": 280},
                                                {"type": "daylight", "min_health": 1}, retries=1, timeout_s=295,
                                                effect_class="replan"), wait_key
            for entry in reversed(self.state.get("action_history", [])):
                prior_key = str(entry.get("method_key") or "")
                if (prior_key != relocation_key and not prior_key.startswith(relocation_key + ":")) or entry.get("status") not in {"failed", "blocked"}:
                    continue
                route = (entry.get("result_data") or {}).get("relocation") or {}
                # 井底出发时无法走到的岸上落点，上岸后应按新的连通地形重新寻路。
                origin = route.get("origin")
                if leaving_aquifer and self._finite_position(origin) and abs(float(origin["y"]) - y) >= 8:
                    continue
                avoided.extend(p for p in route.get("attempted_positions", []) if self._finite_position(p))
            if leaving_aquifer and self._finite_number(sky) and sky >= 12:
                # 天光能照进竖井。先实测相通的干地，走不通才给井口挖台阶。
                cell = ":".join(str(math.floor(position[axis] / 8)) for axis in "xyz")
                land_connected = access.get("connected_land") is True
                surface_key = f"{relocation_key}:surface:{cell}:{'connected' if land_connected else 'shaft'}"
                if not self._method_failure_count(surface_key):
                    return (StepSpec("沿连通的干地离开含水层", "explore_mining_site",
                                     {"min_distance": 24, "avoid_positions": [p for p in sites if abs(p["y"] - y) < 8],
                                      "connected_route": True, "prefer_higher_ground": True},
                                     {"type": "s5_obsidian_relocation", "min_distance": 24},
                                     retries=1, timeout_s=160, effect_class="replan"), surface_key)
                if not land_connected and self._can_climb_for_supply(state, require_daylight=False):
                    climb, climb_key = self._surface_ascent(state, f"{surface_key}:shaft_lip", surface_exit)
                    if not self._method_failure_count(climb_key):
                        return climb, climb_key
            relocation = StepSpec("前往新的干燥区域寻找水源和岩浆", "explore_mining_site",
                                  {"min_distance": 32, "avoid_positions": avoided[:128]},
                                  {"type": "s5_obsidian_relocation", "min_distance": 32},
                                  retries=1, timeout_s=160, effect_class="replan")
            if looking_for_water and self._finite_number(sky) and sky >= 12:
                # 地表的水源搜索是新路线，井底的换位失败不占用地表搜索次数。
                return relocation, f"{relocation_key}:surface_water"
            return relocation, f"{relocation_key}:{math.floor(y / 8)}" if leaving_aquifer else relocation_key
        if self._finite_position(position):
            # 重生后可能带着空桶在完全不同的矿区，正在找水和已经带水找岩浆也需要单独对账。
            search = "lava" if inventory_count(state.get("inventory") or {}, "water_bucket") else "water"
            x, y, z = (math.floor(position[a] / d) for a, d in (("x", 32), ("y", 8), ("z", 32)))
            return step, f"{key}:region{region}:{search}:{x}:{y}:{z}"
        return step, f"{key}:region{region}" if region else key

    def _method_failure_count(self, method_key: str) -> int:
        counters = self.state.get("counters") or {}
        method_failures = counters.get("method_failures")
        if isinstance(method_failures, dict):
            try:
                return max(0, int(method_failures.get(method_key, 0) or 0))
            except (TypeError, ValueError):
                return 0
        attempts = counters.get("attempts") or {}
        try:
            return max(0, int(attempts.get(method_key, 0) or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _finite_number(value: Any) -> bool:
        if isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError):
            return False

    @classmethod
    def _finite_position(cls, value: Any) -> bool:
        return isinstance(value, dict) and all(cls._finite_number(value.get(axis)) for axis in "xyz")


    def _wood_probe_after_relocation(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S3" or self._events is None or self.state.get("s3_low_oxygen_relocation_required"):
            return None
        used = self.state["counters"]["actions"]
        budget = self.state["budget"]
        window = (self.state.get("progress_watchdog") or {}).get("action_limit", budget["max_actions"])
        due = (monitor.get("review_reason") or self.state.get("cognitive_signal") or used >= window
               or time.time() >= self.state["deadline_at"] or monitor["phase"] in {"ESCALATING", "RECOVERING"})
        if (not due or max(used, monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)
                or (world.get("surface_access") or {}).get("dry_footing") is not True or not safe_to_deliberate(world)):
            return None
        _, step = choose_s3_preflight_action(world, dict(self.state))
        if step is None:
            return None
        use = self.state.get("s3_recovered_wood") or {}
        log = dict(S3_OVERWORLD_WOOD_SOURCES).get(step.arguments.get("item"))
        revision = world.get("revision")
        if (use and step.tool == "craft" and log in use["logs"] and use["session"] == world.get("session_id")
                and type(revision) is int and use["revision"] <= revision
                and inventory_count(world.get("inventory") or {}, log) >= use["logs"][log]):
            # 拿到的原木等于旧库存峰值时，仍允许兑现一次缺失的木板配方。
            return step, f"s3:craft_recovered_wood:{use['action_id']}"
        if step.tool != "mine_collect" or step.arguments.get("block") != "wood_log" or step.arguments.get("within_reach"):
            return None
        move = unsearched_wood_arrival(world, self._events(48), self.state)
        if move is None:
            return None
        step = batch_resource_step("S3", step, world)
        return (replace(step, arguments={**step.arguments, "range": 128, "surface_wood": True}),
                f"s3:wood_after_relocation:{move}")

    def _s5_wood_new_ground_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        feet = world.get("position")
        tick = world.get("time")
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not str(monitor.get("last_method") or "").startswith("s5:wood_other_trees:")
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)
                or world.get("is_day") is not True or type(tick) is not int or tick % 24000 >= 11000
                or not self._finite_position(feet) or not dry_overworld_surface(world)
                or (world.get("surface_access") or {}).get("connected_land") is not True
                or (world.get("health") or 0) < 16 or (world.get("food") or 0) < 16
                or world.get("on_fire") is not False or world.get("overworld_search_hostiles") != []
                or (world.get("executor") or {}).get("active_action_id") or safety_holds_executor(world)):
            return None
        failed = monitor.get("failed_action_id")
        row = next((r for r in reversed((self.state.get("action_history") or [])[-12:])
                    if failed and r.get("action_id") == failed and r.get("goal_id") == self.goal.goal_id), {})
        data = row.get("result_data") or {}
        search = data.get("resource_search") or {}
        end = (_fresh_terminal_observation(row, data) or {}).get("position")
        if (row.get("tool") != "mine_collect" or row.get("status") != "blocked" or row.get("receipt_confirmed") is not True
                or data.get("reason") != "resource_not_found" or search.get("resource") != "wood_log"
                or search.get("range") != 128 or search.get("attempted") != 0 or not self._finite_position(end)
                or math.dist([feet[a] for a in "xyz"], [end[a] for a in "xyz"]) > 2):
            return None
        step = StepSpec("这一片未发现其他树，沿连通干地换到新区域", "explore_mining_site",
                        {"min_distance": 20, "avoid_positions": [end], "connected_route": True, "surface_route": True,
                         "allow_supported_drop": True},
                        {"type": "late_material_relocation", "item": "wood_log", "min_distance": 20,
                         "site": S5_WOOD_NEW_GROUND, "mining_threat": True},
                        retries=1, timeout_s=65, effect_class="replan")
        key = late_method_key("S5", step)
        return (step, key) if not self._method_failure_count(key) else None

    def _s5_wood_ledge_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        bag, feet = world.get("inventory") or {}, world.get("position")
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not self.state.get("s5_rebuilding_field_gear") or inventory_count(bag, "wood_log")
                or not self._finite_position(feet) or not dry_overworld_surface(world)
                or not safe_to_deliberate(world) or world.get("overworld_search_hostiles") != []
                or safety_holds_executor(world) or (world.get("health") or 0) < 16
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        failed = monitor.get("failed_action_id")
        history = (self.state.get("action_history") or [])[-20:]
        row = next((row for row in reversed(history) if failed and row.get("action_id") == failed), {})
        data = row.get("result_data") or {}
        last = _fresh_terminal_observation(row, data) or {}
        trunk, end = data.get("surface_trunk"), last.get("position")
        search = data.get("resource_search") or {}
        if (row.get("goal_id") == self.goal.goal_id and row.get("receipt_confirmed") is True
                and str(row.get("method_key") or "").startswith("s5:near_wood_after_ascent:")
                and row.get("tool") == "mine_collect" and row.get("status") == "blocked"
                and data.get("reason") == "surface_route_stalled" and search.get("resource") == "wood_log"
                and self._finite_position(end) and math.dist([feet[a] for a in "xyz"], [end[a] for a in "xyz"]) <= 2):
            avoid = [p for p in (search.get("failed_positions") or []) if self._finite_position(p)]
            step, _ = self.choose_s5(world, dict(self.state))
            key = f"s5:wood_other_trees:{row['action_id']}"
            if (avoid and step and step.tool == "mine_collect" and step.arguments.get("block") == "wood_log"
                    and not self._method_failure_count(key)):
                return replace(step, arguments={**step.arguments, "range": 128, "surface_wood": True, "avoid_positions": avoid},
                               verify={**step.verify, "site": S5_WOOD_FRONTIER_PROBE}), key
            return None
        if (row.get("goal_id") == self.goal.goal_id and row.get("receipt_confirmed") is True
                and row.get("tool") == "strip_mine" and row.get("status") == "failed"
                and (row.get("expected_condition") or {}).get("site") == S5_WOOD_LEDGE_ASCENT
                and data.get("reason") == "no_safe_ascent" and (data.get("progress") or 0) >= 1
                and self._finite_position(end) and world["food"] >= 16
                and math.dist([feet[a] for a in "xyz"], [end[a] for a in "xyz"]) <= 2):
            # 台阶只升了一段，真实落点已改变，重新找当前地形能接近的树面。
            step, _ = self.choose_s5(world, dict(self.state))
            key = f"s5:near_wood_after_ascent:{row['action_id']}"
            if (step and step.tool == "mine_collect" and step.arguments.get("block") == "wood_log"
                    and not self._method_failure_count(key)):
                return replace(step, arguments={**step.arguments, "range": 64, "surface_wood": True},
                               verify={**step.verify, "site": S5_WOOD_FRONTIER_PROBE}), key
            return None
        if (row.get("goal_id") != self.goal.goal_id or row.get("tool") != "mine_collect"
                or row.get("status") != "blocked" or row.get("receipt_confirmed") is not True
                or data.get("reason") != "surface_route_stalled" or (row.get("arguments") or {}).get("block") != "wood_log"
                or not self._finite_position(trunk) or not self._finite_position(end)
                or math.dist([feet[a] for a in "xyz"], [end[a] for a in "xyz"]) > 2
                or math.hypot(feet["x"] - trunk["x"], feet["z"] - trunk["z"]) > 8
                or not 4 <= trunk["y"] - feet["y"] <= 10):
            return None
        meal, _ = self.choose_s5(world, dict(self.state))
        if meal and meal.tool == "eat_if_hungry":
            meal_key = late_method_key("S5", meal)
            return (meal, meal_key) if not self._method_failure_count(meal_key) else None
        if world["food"] < 16:
            return None
        stair, key = self._surface_ascent(world, f"s5:wood_ledge:{trunk['x']}:{trunk['z']}", trunk)
        if stair.tool != "strip_mine" or self._method_failure_count(key):
            return None
        rise = min(3, max(1, math.floor(trunk["y"] - feet["y"]) - 3))
        return replace(stair, description="从树下开短台阶，站近后再取木",
                       arguments={**stair.arguments, "rise": rise},
                       verify={**stair.verify, "y": math.floor(feet["y"]) + rise, "site": S5_WOOD_LEDGE_ASCENT}), key

    def _s5_wood_frontier_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        feet = world.get("position")
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not self.state.get("s5_rebuilding_field_gear") or not self._finite_position(feet)
                or str(monitor.get("last_method") or "").endswith(":wide")
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)
                or not dry_overworld_surface(world) or not safe_to_deliberate(world)
                or world.get("overworld_search_hostiles") != [] or safety_holds_executor(world)):
            return None
        history = (self.state.get("action_history") or [])[-20:]
        failed_id = monitor.get("failed_action_id")
        narrow = next((row for row in reversed(history) if failed_id and row.get("action_id") == failed_id), {})
        data = narrow.get("result_data") or {}
        search = data.get("resource_search") or {}
        miss = _fresh_terminal_observation(narrow, data) or {}
        here = miss.get("position")
        if (narrow.get("goal_id") != self.goal.goal_id or narrow.get("tool") != "mine_collect"
                or narrow.get("receipt_confirmed") is not True or narrow.get("status") != "blocked"
                or data.get("reason") != "resource_not_found" or search.get("resource") != "wood_log"
                or search.get("range") != 64 or search.get("attempted") != 0 or search.get("inventory_count") != 0
                or miss.get("day") != world.get("day") or not self._finite_position(here)
                or math.dist([feet[a] for a in "xyz"], [here[a] for a in "xyz"]) > 2):
            return None
        for row in reversed(history):
            data = row.get("result_data") or {}
            survey = data.get("resource_search") or {}
            target = survey.get("frontier_trunk")
            old = _fresh_terminal_observation(row, data) or {}
            if (row.get("goal_id") != self.goal.goal_id or row.get("receipt_confirmed") is not True
                    or row.get("tool") != "mine_collect" or row.get("status") != "blocked"
                    or data.get("reason") != "resource_not_found" or survey.get("resource") != "wood_log"
                    or survey.get("range") != 128 or old.get("day") != world.get("day")
                    or old.get("session_id") != miss.get("session_id") or not self._finite_position(target)):
                continue
            distance = math.dist([feet[a] for a in "xyz"], [target[a] for a in "xyz"])
            if 64 < distance <= 127:
                break
        else:
            return None
        step, _ = self.choose_s5(world, dict(self.state))
        key = f"{narrow['method_key']}:wide"
        if (step is None or step.tool != "mine_collect" or step.arguments.get("block") != "wood_log"
                or step.arguments.get("within_reach") or self._method_failure_count(key)):
            return None
        step = replace(step, arguments={**step.arguments, "range": 128, "surface_wood": True},
                       verify={**step.verify, "site": S5_WOOD_FRONTIER_PROBE})
        return step, key

    def _flint_surface_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if (self.goal.stage != "S5" or self._events is None
                or str(world.get("dimension")).removeprefix("minecraft:") != "overworld"):
            return None
        now = time.time()
        used = self.state["counters"]["actions"]
        budget = self.state["budget"]
        window = (self.state.get("progress_watchdog") or {}).get("action_limit", budget["max_actions"])
        if ((not monitor.get("review_reason") and used < min(window, monitor["window_end"])
             and now < self.state["deadline_at"] and monitor["phase"] not in {"RECOVERING", "ESCALATING"})
                or max(used, monitor["dispatches"]) >= budget["hard_actions"] or now >= absolute_deadline(self.state)):
            return None
        planned = dict(self.state)
        step, index = self.choose_s5(world, planned)
        step, _ = prepare_late_action(step, index, world, planned)
        if step is None or step.verify.get("site") != _S5_FLINT_SURFACE:
            return None
        key = late_method_key("S5", step, world.get("position"))
        if self._method_failure_count(key) >= self.goal.budget.max_attempts_per_method:
            return None
        return step, key

    def _s5_emergency_food_exit_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or monitor.get("failed_tool") != "hunt_animal"
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        step = s5_emergency_food_exit(world, self.state)
        return (step, late_method_key("S5", step)) if step else None

    def _carried_kelp_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        last_method = str(monitor.get("last_method") or "")
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not (monitor.get("failed_tool") == "hunt_animal" or last_method.startswith(
                    ("s5:hunt_animal:", "s5:relocate_material:food:", "s5:carried_kelp:")))
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        step = s5_carried_kelp_meal(world, self.state)
        return (step, late_method_key("S5", step)) if step else None

    def _s5_food_rearm_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not (monitor.get("failed_tool") == "hunt_animal"
                        or str(monitor.get("last_method") or "").startswith(f"s5:{S5_FOOD_REARM}:"))
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        step = s5_rearm_for_food(world, self.state)
        if step is None:
            planned = dict(self.state)
            intended, index = self.choose_s5(world, planned)
            prepared, _ = prepare_late_action(intended, index, world, planned)
            if prepared and prepared.tool == "make_shelter" and prepared.arguments.get("ground_only") is True:
                step = replace(prepared, verify={**prepared.verify, "site": S5_FOOD_REARM})
        return (step, late_method_key("S5", step, world.get("position"))) if step else None

    def _furnace_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec | None, str] | None:
        budget = self.state["budget"]
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or monitor.get("failed_tool") != "smelt_batch" or monitor["local_recoveries"] >= budget["max_local_recoveries"]
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        failed_id = monitor.get("failed_action_id")
        history = self.state.get("action_history") or []
        row = next((entry for entry in reversed(history) if entry.get("action_id") == failed_id), {})
        data = row.get("result_data") or {}
        terminal = _fresh_terminal_observation(row, data) or {}
        feet, old_feet = world.get("position"), terminal.get("position")
        hostiles = world.get("overworld_search_hostiles")
        access = world.get("surface_access") or {}
        if (not failed_id or row.get("tool") != "smelt_batch" or row.get("receipt_confirmed") is not True
                or row.get("status") != "failed" or row.get("goal_id") != self.goal.goal_id
                or not str(row.get("result_detail") or "").endswith("当前脚位或附近威胁不适合开炉")
                or data.get("phase") != "running" or data.get("progress") != 0
                or dimension_id(terminal.get("dimension")) != dimension_id(world.get("dimension"))
                or dimension_id(world.get("dimension")) != "minecraft:overworld"
                or not self._finite_position(feet) or not self._finite_position(old_feet)
                or math.dist([feet[a] for a in "xyz"], [old_feet[a] for a in "xyz"]) > 2
                or not terminal.get("overworld_search_hostiles") or not isinstance(hostiles, list)
                or access.get("covered_footing") is not True or access.get("in_water")):
            return None
        planned = dict(self.state)
        if hostiles:
            step = s5_furnace_retreat(world, planned)
            if step is None:
                return None, "留在干燥掩体内，等开炉警戒区清空或出现安全撤离条件"
        else:
            step, index = self.choose_s5(world, planned)
            step, _ = prepare_late_action(step, index, world, planned)
            if step is None or step.tool != "smelt_batch" or step.arguments.get("item") != (row.get("arguments") or {}).get("item"):
                return None
        key = f"s5:furnace_recovery:{failed_id}"
        if self._method_failure_count(key) >= self.goal.budget.max_attempts_per_method:
            return None
        return replace(step, verify={**step.verify, "furnace_incident": failed_id}), key

    def _s5_surface_retreat_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        if (self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted"
                or not str(monitor.get("last_method") or "").startswith("s5:leave_threat:")
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        last_method = monitor["last_method"]
        row = next((row for row in reversed((self.state.get("action_history") or [])[-12:])
                    if row.get("method_key") == last_method and row.get("goal_id") == self.goal.goal_id
                    and failure_reason(row) == "no_safe_excavation"), {})
        step = s5_dry_surface_retreat(world, row)
        if step is None:
            return None
        method = late_method_key("S5", step)
        return (step, method) if not self._method_failure_count(method) else None

    def _s5_covered_exit_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec | None, str] | None:
        if self.goal.stage != "S5" or monitor.get("reason") != "budget_recovery_exhausted":
            return None
        budget = self.state["budget"]
        surface = world.get("surface_access") or {}
        if (max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state)
                or surface.get("covered_footing") is not True or surface.get("in_water")):
            return None
        history = self.state.get("action_history") or []
        row = next((entry for entry in reversed(history[-12:])
                    if (entry.get("expected_condition") or {}).get("type") == "late_threat_relocation"
                    and entry.get("status") == "blocked" and entry.get("receipt_confirmed") is True), {})
        data = row.get("result_data") or {}
        feet = world.get("position")
        old_feet = (_fresh_terminal_observation(row, data) or {}).get("position")
        if (row.get("tool") != "explore_mining_site"
                or not (data.get("relocation") or {}).get("attempted_positions")
                or not self._finite_position(feet) or not self._finite_position(old_feet)
                or math.dist([feet[a] for a in "xyz"], [old_feet[a] for a in "xyz"]) > 24):
            return None
        exit_point = surface.get("exit")
        near_opening = self._finite_position(exit_point) and exit_point["y"] - feet["y"] <= 8
        if (not self._can_climb_for_supply(world, require_daylight=near_opening)
                or world.get("overworld_mining_hostiles") != [] or safety_holds_executor(world)):
            return None, "留在掩护内，等待近处敌怪清空再开上行台阶"
        step, key = self._surface_ascent(world, "s5:covered_exit")
        if step.tool != "strip_mine" or self._method_failure_count(key) >= 2:
            return None
        rise = min(3, step.arguments["rise"])
        return replace(step, arguments={**step.arguments, "rise": rise},
                       verify={**step.verify, "y": math.floor(feet["y"]) + rise, "site": S5_COVERED_EXIT_ASCENT}), key

    def _s4_portable_table_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S4":
            return None
        budget = self.state["budget"]
        access, bag = world.get("surface_access") or {}, world.get("inventory") or {}
        stations = access.get("stationary_work")
        if (max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state) or _s3_relocation_emergency(world)
                or world.get("overworld_mining_hostiles") != [] or access.get("covered_footing") is not True
                or access.get("in_water") or not isinstance(stations, list) or "crafting_table" in stations
                or inventory_count(bag, "iron_ingot") < 3 or inventory_count(bag, "stick") < 2):
            return None
        history = self.state.get("action_history") or []
        failure = next((row for row in reversed(history[-12:]) if row.get("method_key") == "s4:craft:iron_pickaxe"
                        and row.get("receipt_confirmed") is True and row.get("status") == "blocked"
                        and "还没有找到能使用工作台的站位" in str(row.get("result_detail") or "")), {})
        feet = world.get("position")
        old_feet = (_fresh_terminal_observation(failure, {}) or {}).get("position")
        if (not self._finite_position(feet) or not self._finite_position(old_feet)
                or math.dist([feet[a] for a in "xyz"], [old_feet[a] for a in "xyz"]) > 2):
            return None
        step = (_s4_ensure_mining_pickaxe(bag, world, self.state) if inventory_count(bag, "crafting_table")
                else early_craft(bag, "crafting_table"))
        if step is None or step.tool != "craft":
            return None
        item = step.arguments["item"]
        method = f"s4:recover_pickaxe:{item}"
        if self._method_failure_count(method) >= 2:
            return None
        verify = {**step.verify, "site": "s4_pickaxe_rebuilt_at_portable_table"} if item == "iron_pickaxe" else step.verify
        return replace(step, verify=verify, retries=1), method

    def _s4_furnace_window_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        budget = self.state["budget"]
        if (self.goal.stage != "S4" or monitor.get("reason") != "budget_recovery_exhausted"
                or monitor.get("failed_tool") != "smelt_batch"
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or time.time() >= absolute_deadline(self.state) or world.get("container_window_open") is not False
                or world.get("overworld_mining_hostiles") != [] or _s3_relocation_emergency(world)
                or dimension_id(world.get("dimension")) != "minecraft:overworld"):
            return None
        history = self.state.get("action_history") or []
        key = S4_FURNACE_RESUME
        if any(row.get("method_key") == key and row.get("status") != "rejected_before_start" for row in history):
            return None
        failed_id = monitor.get("failed_action_id")
        row = next((entry for entry in reversed(history) if entry.get("action_id") == failed_id), {})
        data = row.get("result_data") or {}
        terminal = _fresh_terminal_observation(row, data) or {}
        old_feet, feet = terminal.get("position"), world.get("position")
        surface = world.get("surface_access") or {}
        if (not failed_id or row.get("goal_id") != self.goal.goal_id or row.get("receipt_confirmed") is not True
                or row.get("status") != "failed" or row.get("method_key") != "s4:smelt_batch:raw_iron"
                or data.get("progress") != 0
                or "已有容器打开，无法确认熔炉窗口归属" not in str(row.get("result_detail") or "")
                or not terminal.get("session_id") or terminal["session_id"] == world.get("session_id")
                or not self._finite_position(old_feet) or not self._finite_position(feet)
                or math.dist([old_feet[a] for a in "xyz"], [feet[a] for a in "xyz"]) > 2
                or surface.get("in_water") or not (surface.get("covered_footing") or surface.get("dry_footing"))):
            return None
        # 同一位置已确认窗口关闭。只重做尚未入炉的原料，原目标的硬预算和失败账保留。
        args, verify = row.get("arguments") or {}, row.get("expected_condition") or {}
        count = args.get("count")
        if (args.get("item") != "raw_iron" or args.get("output") != "iron_ingot"
                or verify.get("type") != "inventory" or type(count) is not int or count < 1
                or inventory_count(world.get("inventory") or {}, "raw_iron") < count):
            return None
        return StepSpec("重连后重新打开熔炉，处理原批粗铁", "smelt_batch", args, verify,
                        retries=0, timeout_s=190, effect_class="replan"), key

    def _s4_supply_exit_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S4" or self._events is None:
            return None
        now = time.time()
        budget = self.state["budget"]
        used = self.state["counters"]["actions"]
        window = (self.state.get("progress_watchdog") or {}).get("action_limit", budget["max_actions"])
        due = now >= self.state["deadline_at"] or used >= window or monitor.get("review_reason") == "STAGNATION"
        access = world.get("surface_access") or {}
        feet, target = world.get("position"), access.get("exit")
        if (not due or max(used, monitor["dispatches"]) >= budget["hard_actions"] or now >= absolute_deadline(self.state)
                or dimension_id(world.get("dimension")) != "minecraft:overworld" or world.get("is_day") is not True
                or world.get("on_fire") is not False or _danger_now(world) or (world.get("health") or 0) <= 12
                or world.get("overworld_search_hostiles") != [] or access.get("covered_footing") is not True
                or access.get("in_water") or not self._finite_position(feet) or not self._finite_position(target)
                or not 3 <= target["y"] - feet["y"] <= 12 or math.hypot(target["x"] - feet["x"], target["z"] - feet["z"]) > 6):
            return None
        events = self._events(40)
        done = next((row["payload"] for row in reversed(events) if row["kind"] == "goal_action_finished"), {})
        started = next((row["payload"] for row in reversed(events) if row["kind"] == "goal_action_started"
                        and row["payload"].get("action_id") == done.get("action_id")), {})
        waypoint = started.get("arguments")
        if (done.get("status") != "succeeded" or done.get("tool") != "goto" or not started.get("action_id")
                or not str(started.get("method_key") or "").startswith("s4:return_stair:")
                or not self._finite_position(waypoint) or math.dist([feet[a] for a in "xyz"], [waypoint[a] for a in "xyz"]) > 2):
            return None
        key = f"s4:surface_supply_exit:{started['action_id']}"
        if any(row["kind"] == "goal_action_started" and row["payload"].get("method_key") == key for row in events):
            blocked = next((row for row in reversed(self.state.get("action_history") or [])
                            if row.get("method_key") == key and row.get("receipt_confirmed") is True), {})
            if blocked.get("status") != "failed" or failure_reason(blocked) != "coordinate_unreachable":
                return None
            ascent, ascent_key = self._surface_ascent(world, key, target)
            if ascent.tool != "strip_mine" or any(row["kind"] == "goal_action_started"
                                                   and row["payload"].get("method_key") == ascent_key for row in events):
                return None
            return replace(ascent, verify={**ascent.verify, "site": S4_SURFACE_SUPPLY_ASCENT}), ascent_key
        destination = dict(target)
        return StepSpec("沿已走的矿道到现场看见的露天出口", "goto", {**destination, "dry_only": True},
                        {"type": "position", "target": destination, "radius": 1.5, "site": S4_SURFACE_SUPPLY_EXIT},
                        retries=0, timeout_s=60, effect_class="replan"), key

    def _s4_wood_relocation_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if (self.goal.stage != "S4" or monitor.get("reason") != "budget_recovery_exhausted"
                or monitor.get("review_reason") != "RECOVERY_FAILED" or not dry_overworld_surface(world)
                or world.get("is_day") is not True or world.get("on_fire") is not False or _danger_now(world)
                or world.get("overworld_search_hostiles") != []
                or any(inventory_count(world.get("inventory") or {}, item) for item in (*S3_MINING_PICKAXES, "wood_log"))
                or max(monitor["dispatches"], self.state["counters"]["actions"]) >= self.state["budget"]["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            return None
        failed_id = monitor.get("failed_action_id")
        failed = next((row for row in reversed(self.state.get("action_history") or []) if row.get("action_id") == failed_id), {})
        if (not failed_id or failed.get("method_key") != "autonomy:recovery:explore_mining_site"
                or failed.get("receipt_confirmed") is not True or failed.get("status") != "failed"
                or failed.get("tool") != "explore_mining_site"):
            return None
        args, data = failed.get("arguments") or {}, failed.get("result_data") or {}
        rule = failed.get("expected_condition") or {}
        relocation = data.get("relocation") or {}
        end = _fresh_terminal_observation(failed, data) or {}
        feet, stop, origin = world.get("position"), end.get("position"), relocation.get("origin")
        extent, distance = relocation.get("dry_ground_extent"), args.get("min_distance")
        if (args.get("connected_route") is not True or rule.get("type") != "autonomy_relocation"
                or not self._finite_number(extent) or type(distance) is not int or not 8 <= distance <= 24 or extent < distance + 1
                or not dry_overworld_surface(end) or not all(self._finite_position(p) for p in (feet, stop, origin))
                or any(math.dist([feet[a] for a in "xyz"], [p[a] for a in "xyz"]) > 1.5 for p in (stop, origin))):
            return None
        key = f"s4:walk_supported_grade:{failed_id}"
        if any(row.get("method_key") == key for row in self.state.get("action_history") or []):
            return None
        return StepSpec("沿已观察的相邻干地台阶换区找木", "explore_mining_site", args,
                        {**rule, "site": S4_SURFACE_WOOD_RELOCATION}, retries=0, timeout_s=90, effect_class="replan"), key

    def _mining_threat_handoff(
        self, step: StepSpec, method: str, index: int | None, world: dict,
    ) -> tuple[StepSpec, str, int | None] | None:
        hostiles = world.get("overworld_mining_hostiles")
        session, revision = world.get("session_id"), world.get("revision")
        hold = self.state.get("mining_threat_hold")
        if hold and (not session or type(revision) is not int):
            return None
        if hold and hold["session"] != session:
            # 断线重连本身不能证明敌情改变。已试过的撤离只在新位置或明确清空后重新开放。
            origin, feet = hold.get("origin"), world.get("position")
            if self._finite_position(origin) and self._finite_position(feet) and math.dist(
                    [origin[a] for a in "xyz"], [feet[a] for a in "xyz"]) >= 8:
                self.state.pop("mining_threat_hold")
                hold = None
            else:
                hold.update(session=session, revision=-1)
        if hold and revision < hold["revision"]:
            return None
        if hostiles == []:
            if hold and (type(revision) is not int or revision <= hold["revision"]):
                return None
            self.state.pop("mining_threat_hold", None)
            return step, method, index
        if not isinstance(hostiles, list) or not session or type(revision) is not int:
            return None if hold else (step, method, index)
        if hold is None:
            hold = self.state["mining_threat_hold"] = {"session": session, "revision": revision, "origin": dict(world.get("position") or {})}
        else:
            hold["revision"] = max(hold["revision"], revision)
        feet = world.get("position") or {}
        if (hold.get("retreat_action_id") or not self._finite_position(feet) or not self._finite_number(world.get("health")) or world["health"] <= 10
                or world.get("on_fire") or (world.get("surface_access") or {}).get("in_water")):
            return None
        # 此组合只沿相连干地步行，Bridge 每格检查与敌人的距离；找不到退路就停。
        retreat = StepSpec("沿原矿道步行离开敌怪，再继续采矿", "explore_mining_site",
                          {"min_distance": 8, "avoid_positions": [dict(feet)], "covered_escape": True, "connected_route": True},
                          {"type": "surface_ascent_relocation", "min_distance": 8, "mining_threat": True},
                          retries=0, timeout_s=45, effect_class="replan")
        return retreat, f"{self.goal.stage.lower()}:mining_threat_retreat:{session}:{hold['revision']}", None

    def stalled_wool_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        # 先看当前现场是否仍需要找羊，预选替代动作时不改写夜间或等待状态。
        if not relevant_stalled_wool_review(world, self.state, monitor):
            return None
        step = choose_s2_action(world, dict(self.state))
        stalled = choose_stalled_wool_recovery(world, self.state, step)
        return (stalled.step, stalled.method_key) if stalled is not None and stalled.step is not None else None

    def _plan_s2_wool_threat(self, world: dict) -> tuple[StepSpec | None, str] | None:
        if world.get("is_day") is not True or str(world.get("dimension") or "").removeprefix("minecraft:") != "overworld":
            # 入夜时沿用 S2 的搭棚或留在庇护所方案。
            return None
        hostiles = world.get("overworld_search_hostiles")
        hold = self.state.get("s2_wool_threat_hold")
        session, revision = world.get("session_id"), world.get("revision")
        key = "s2:wool_threat_retreat"
        if hostiles == [] and hold and session and type(revision) is int:
            if session != hold["session"] or revision > hold["revision"]:
                self.state.pop("s2_wool_threat_hold")
                if self.state.get("block_reason") == S2_WOOL_THREAT_WAIT:
                    self.state.update(status="active", block_reason="")
                return None
        if not hold and not hostiles:
            return None
        monitor = self.state.get("autonomy")
        count, budget = self.state["counters"]["actions"], self.state["budget"]
        limit = budget["hard_actions"] if monitor else budget["max_actions"]
        if max(count, monitor["dispatches"] if monitor else 0) >= limit:
            return None
        if not isinstance(hostiles, list) or not session or type(revision) is not int or hostiles == []:
            return None, key
        if hold is None:
            step = choose_s2_action(world, self.state)
            if step is None or not (step.tool == "shear_sheep"
                                    or step.tool == "hunt_material" and step.arguments.get("item") == "wool"):
                return None
            hold = self.state["s2_wool_threat_hold"] = {"session": session, "revision": revision,
                                                        "method": f"{key}:{session}:{revision}"}
        elif hold["session"] != session or revision > hold["revision"]:
            hold.update(session=session, revision=revision)
        feet, surface = world.get("position"), world.get("surface_access") or {}
        if (hold.get("retreat_action_id") or hold.get("admission_exhausted") or not self._finite_position(feet)
                or world.get("on_fire") is True
                or not self._finite_number(world.get("health")) or world["health"] <= 10 or surface.get("in_water")
                or not any(surface.get(field) is True for field in ("dry_footing", "covered_footing", "connected_land"))):
            return None, key
        return (StepSpec("先沿连通干地离开敌怪，再继续找羊", "explore_mining_site",
                         {"min_distance": 8, "avoid_positions": [dict(feet)], "wool_search_recovery": True},
                         {"type": "s2_threat_relocation", "min_distance": 8, "wool_search_threat": True},
                         timeout_s=45, effect_class="replan"), hold["method"])

    def station_craft_repair(self, world: dict, completed_events: set[str]) -> tuple[StepSpec, str, dict] | None:
        evidence = station_craft_evidence(self.state, world)
        if evidence is None:
            return None
        # 预检阶段策略是否仍要合成同一物品。其探索账本只由正常选路推进。
        preview = copy(self)
        preview.state = deepcopy(self.state)
        supply = (None if self.goal.stage == "S3" and self.state.get("s3_low_oxygen_relocation_required")
                  else choose_supply_opportunity(self.goal.stage, world, preview.state))
        if supply and supply[1] == evidence["original_method"]:
            step, key = supply
        else:
            decision = preview.choose(world, completed_events)
            step, key = decision.step, decision.method_key
            if step is None or key is None:
                return None
        step, key, _ = preview.prepare(world, step, key, None)
        if key != evidence["original_method"] or not station_craft_step_matches(step, evidence, world):
            return None
        return replace(step, description="在安全干地让开台位后合成", retries=1), station_craft_method(key), evidence

    def next_repair(
        self, world: dict, monitor: dict, s5_exit: tuple[StepSpec | None, str] | None,
    ) -> tuple[StepSpec | None, str] | None:
        methods = (
            self._s4_furnace_window_before_review,
            self._s4_portable_table_before_review,
            self._s4_supply_exit_before_review,
            self._s4_wood_relocation_before_review,
            lambda *_: s5_exit,
            self._s5_surface_retreat_before_review,
            self._s5_emergency_food_exit_before_review,
            self._carried_kelp_before_review,
            self._s5_food_rearm_before_review,
            self._s5_wood_ledge_before_review,
            self._s5_wood_new_ground_before_review,
            self._s5_wood_frontier_before_review,
            self._flint_surface_before_review,
        )
        for method in methods:
            proposal = method(world, monitor)
            if proposal is not None:
                return proposal
        return None


def _s3_relocation_emergency(state: dict[str, Any]) -> bool:
    try:
        health = float(state.get("health", 0))
        food = float(state.get("food", 0))
    except (TypeError, ValueError):
        return True
    return not math.isfinite(health) or not math.isfinite(food) or health <= 10 or food < 8 or _danger_now(state)


def method_stage(stage: str, checkpoint: dict) -> str:
    # S5 丢镐时复用 S4 的采钻与对账，验收和预算仍属于原目标。
    return "S4" if stage == "S5" and checkpoint.get("s5_rebuild_pickaxe") else stage
