from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from voxkin.agent.cognitive_recovery import (
    COGNITIVE_OBSERVATION,
    FORTRESS_RECOVERY_SURVEY,
    fortress_move_verified,
    fortress_recovery_survey_verified,
)
from voxkin.agent.goal_methods import (
    _bed_inside,
    _fresh_terminal_state,
    _shelter_bounds,
    _shelter_structurally_ready,
    S4_ORE_APPROACH,
    verified_ore_stairs,
    verify_s4_depth_reached,
)
from voxkin.agent.goal_observation import GoalObservation, s4_fresh_terminal_observation
from voxkin.agent.goals import dimension_id
from voxkin.agent.late_game_methods import (
    _S5_FLINT_SURFACE,
    _S5_GRAVEL_RECOVERY,
    S5_DRY_SURFACE_RETREAT,
    S5_FOOD_REARM,
    S5_FURNACE_RETREAT,
)
from voxkin.agent.progress_budget import S5_WOOD_NEW_GROUND
from voxkin.agent.progress_monitor import nether_site
from voxkin.agent.recovery_evidence import (
    S4_SURFACE_SUPPLY_ASCENT,
    S4_SURFACE_SUPPLY_EXIT,
    S4_SURFACE_WOOD_RELOCATION,
    SURFACE_IRON_RELOCATION,
    _fresh_terminal_observation,
    dry_overworld_surface,
)
from voxkin.agent.runner import Verifier
from voxkin.agent.s2_shoreline_recovery import S2_DRY_BANK_RELOCATION
from voxkin.agent.s4_horizontal_recovery import (
    S4_HORIZONTAL_RELOCATION,
    S4_HORIZONTAL_RETREAT,
    verified_s4_hazard_retreat,
)
from voxkin.agent.s4_surface_renewal import (
    S4_RENEWAL_ASCENT,
    S4_RENEWAL_EXIT,
    S4_RENEWAL_GROUND,
    s4_current_renewal_receipt,
    verify_s4_renewal_achievement,
)
from voxkin.agent.s4_water_layer_recovery import (
    S4_WATER_LAYER_PROBE,
    S4_WATER_LAYER_STEPS,
    verify_s4_water_layer_descent,
    verify_s4_water_layer_probe,
)
from voxkin.agent.station_craft_recovery import STATION_CRAFT_RECOVERY
from voxkin.agent.terrain_policy import finite_number, finite_position
from voxkin.bridge.protocol import safety_holds_executor


@dataclass(frozen=True, kw_only=True)
class MethodVerifier:
    goal_stage: str
    method_stage: str
    verifier: Verifier
    observation: GoalObservation

    def verify_pending(
        self,
        condition: dict[str, Any],
        state: dict[str, Any],
        pending: dict[str, Any],
        status: str,
        data: dict[str, Any],
    ) -> tuple[bool, str]:
        kind, site = condition.get("type"), condition.get("site")
        if site in {"s5_camp_drain", "s5_camp_exit"}:
            end = _fresh_terminal_observation(pending, data) or {}
            shelter, access = end.get("shelter") or {}, end.get("surface_access") or {}
            center = condition.get("center")
            drain = site == "s5_camp_drain"
            event = "camp_drained" if drain else "camp_column_landed"
            if (self.goal_stage != "S5" or pending.get("goal_id") != "stage:s5" or status != "succeeded"
                    or pending.get("tool") != ("swim_out" if drain else "leave_shelter")
                    or pending.get("receipt_confirmed") is not True or data.get("started") is not True
                    or (data.get("admission") or {}).get("started") is False
                    or not isinstance(data.get("events"), list) or event not in data["events"]
                    or not pending.get("baseline_world_id") or end.get("world_id") != pending["baseline_world_id"]
                    or dimension_id(end.get("dimension")) != "minecraft:overworld" or not finite_position(center)
                    or not finite_position(end.get("position")) or shelter.get("position") != center
                    or end.get("ready") is not True or end.get("alive") is not True
                    or safety_holds_executor(end) or access.get("in_water") or access.get("settled_dry_footing") is not True
                    or not finite_number(end.get("health")) or not (0 if drain else 10) < end["health"] <= 20
                    or end.get("on_fire") is not False or (not drain and end.get("overworld_search_hostiles") != [])
                    or (drain and not ((finite_number(data.get("oxygen")) and 19 <= data["oxygen"] <= 20)
                                       or (data.get("oxygen") is None and type(data.get("dry_ticks")) is int
                                           and data["dry_ticks"] >= 100)))):
                return False, "缺少本营地已站稳并脱离水险的新鲜回执"
            feet = end["position"]
            height = center["y"] + (1 if drain else 4)
            if (any(math.floor(feet[a]) != center[a] for a in "xz") or abs(feet["y"] - height) > 0.02
                    or end.get("shelter_position_inside") is not drain
                    or kind != ("sealed_camp" if drain else "outside_shelter")):
                return False, "营地回执未确认对应的室内或地表脚位"
            return self.verify(condition, end)
        if pending.get(STATION_CRAFT_RECOVERY):
            observation = _fresh_terminal_observation(pending, data)
            if (status != "succeeded" or pending.get("receipt_confirmed") is not True or not observation
                    or observation.get("ready") is not True or observation.get("alive") is not True
                    or observation.get("world_id") != pending.get("baseline_world_id")
                    or dimension_id(observation.get("dimension")) != "minecraft:overworld"):
                return False, "尚未在工作台恢复动作的新鲜回执中确认合成结果"
            return self.verifier.check(condition, observation, data)
        if site in {S4_SURFACE_SUPPLY_EXIT, S4_SURFACE_SUPPLY_ASCENT}:
            observation = _fresh_terminal_observation(pending, data) or {}
            access = observation.get("surface_access") or {}
            safe_footing = dry_overworld_surface(observation) or (site == S4_SURFACE_SUPPLY_ASCENT
                and access.get("covered_footing") is True and not access.get("in_water"))
            if (status != "succeeded" or pending.get("receipt_confirmed") is not True
                    or not _fresh_terminal_state(pending, status, state) or not safe_footing
                    or dimension_id(observation.get("dimension")) != "minecraft:overworld"
                    or observation.get("overworld_search_hostiles") != []):
                return False, "返程后尚未确认计划高度上的安全干地"
            return self.verifier.check(condition, observation, data)
        if site == _S5_FLINT_SURFACE and condition.get("leg") != "gravel":
            observation = _fresh_terminal_observation(pending, data)
            access = (observation or {}).get("surface_access") or {}
            exposed = (type(access.get("sky_light")) is int and access["sky_light"] >= 12
                       and (access.get("connected_land") is True or access.get("dry_footing") is True))
            on_dry_ground = (not access.get("in_water") and
                             (exposed or condition.get("leg") not in {"exit", "shore"} and access.get("covered_footing") is True))
            if (status != "succeeded" or pending.get("receipt_confirmed") is not True or not _fresh_terminal_state(pending, status, state)
                    or str((observation or {}).get("dimension")).removeprefix("minecraft:") != "overworld" or not on_dry_ground):
                return False, "上行或换岸后缺少主世界干地的新鲜回执"
            if condition.get("leg") == "bank_rise":
                ascent = data.get("surface_ascent")
                ascent = ascent if isinstance(ascent, dict) else {}
                feet, landed = observation.get("position"), ascent.get("position")
                extent = ascent.get("connected_extent")
                if (not finite_position(feet) or not finite_position(landed)
                        or any(math.floor(float(feet[a])) != math.floor(float(landed[a])) for a in "xz")
                        or abs(float(feet["y"]) - float(landed["y"])) > 1
                        or not finite_number(extent) or float(extent) < 8
                        or access.get("connected_land") is not True):
                    return False, "短台阶后还没有确认通向新干地的实际落脚"
            if kind in {"min_height", "position"}:
                return self.verify(condition, observation)
        if kind == COGNITIVE_OBSERVATION:
            observation = _fresh_terminal_observation(pending, data)
            measured = (status == "succeeded" and pending.get("receipt_confirmed") is True and observation is not None
                        and self.observation.state_usable(observation)[0])
            return measured, "已收到 Bridge 同会话的新鲜观察" if measured else "缺少 Bridge 同会话的新鲜观察"
        if kind == FORTRESS_RECOVERY_SURVEY:
            measured = status == "succeeded" and fortress_recovery_survey_verified(condition, pending, data)
            return measured, "已确认当前脚位的要塞观察" if measured else "原地侦察缺少同一脚位的新鲜干地回执"
        if kind == "cognitive_fortress_move":
            reached = (status == "succeeded" and _fresh_terminal_state(pending, status, state)
                       and fortress_move_verified(pending, data))
            return reached, "已实际抵达选中的要塞干地" if reached else "缺少更新后的要塞落脚点或未到达所选走廊"
        if self.method_stage == "S4" and site in S4_WATER_LAYER_STEPS:
            check = verify_s4_water_layer_probe if site == S4_WATER_LAYER_PROBE else verify_s4_water_layer_descent
            verified = self.observation.state_usable(state)[0] and check(pending, status, data, state)
            return verified, "已确认计划的干燥脚位" if verified else "缺少原动作的同世界干燥脚位证据"
        if self.method_stage == "S4" and site in {S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT}:
            verified = self.observation.state_usable(state)[0] and verify_s4_renewal_achievement(pending, status, data, state)
            return verified, "已确认上行的新脚位" if verified else "缺少新鲜回执确认上行高度或露天出口"
        if self.method_stage == "S4" and site == S4_HORIZONTAL_RETREAT:
            settled = verified_s4_hazard_retreat(pending, status, data, state)
            return settled, "已确认退回原来走过的干燥检查点" if settled else "缺少在旧干地脚位落脚的终态证据"
        if (self.method_stage, kind) in {
            ("S4", "s4_water_bypass"), ("S4", "s4_ledge_bypass"),
            ("S5", "s5_shaft_displacement"), ("S5", "s5_nether_portal_detour"), ("S5", "s5_nether_short_retreat"),
        }:
            return self._verify_displacement(condition, state, pending, status, data)
        if kind in {"surface_ascent_relocation", "cognitive_relocation", "autonomy_relocation"} or (self.method_stage, kind) in {
            ("S3", "s3_mining_relocation"), ("S3", "s3_wood_relocation"), ("S2", "s2_wool_relocation"), ("S2", "s3_wood_relocation"),
            ("S4", "s3_wood_relocation"), ("S5", "s3_wood_relocation"), ("S6", "s3_wood_relocation"),
            ("S2", "s2_threat_relocation"), ("S4", "s4_water_relocation"), ("S4", "s4_surface_relocation"), ("S4", "s4_threat_relocation"),
            ("S4", "s4_iron_relocation"),
            ("S5", "s5_obsidian_relocation"), ("S5", "s5_portal_relocation"),
            ("S5", "late_threat_relocation"), ("S6", "late_threat_relocation"),
            ("S5", "late_material_relocation"), ("S6", "late_material_relocation"),
        }:
            return self._verify_relocation(condition, state, pending, status, data)
        if self.method_stage == "S4" and kind == "s4_depth_reached":
            if condition.get("site") == S4_ORE_APPROACH:
                verified = verified_ore_stairs(pending, status, data, state)
                return verified, "已实走返程台阶并站稳" if verified else "未确认完整矿道及干燥落点"
            if status not in {"succeeded", "blocked", "failed"}:
                return False, f"S4 下探只接受 confirmed terminal receipt，当前状态={status}"
            observation = s4_fresh_terminal_observation(pending, status, state, data)
            if observation is None:
                return False, "等待同一 Bridge session 中 revision 前进后的 S4 下探观察"
            return verify_s4_depth_reached(condition, observation)
        return self.verify(condition, state)

    def _verify_displacement(
        self, condition: dict[str, Any], state: dict[str, Any], pending: dict[str, Any],
        status: str, data: dict[str, Any],
    ) -> tuple[bool, str]:
        observation = _fresh_terminal_observation(pending, data)
        origin = pending.get("baseline_position")
        end = (observation or {}).get("position")
        if (not finite_position(origin) or not finite_position(end)
                or pending.get("receipt_confirmed") is not True or not _fresh_terminal_state(pending, status, state)):
            return False, "改道缺少新鲜位置回执"
        distance = math.hypot(end["x"] - origin["x"], end["z"] - origin["z"])
        kind, site = condition.get("type"), condition.get("site")
        if kind in {"s5_nether_portal_detour", "s5_nether_short_retreat"}:
            if (observation.get("alive") is not True or observation.get("ready") is not True
                    or nether_site(observation) is None
                    or observation["nether_footing"]["y"] not in {math.floor(end["y"]), math.ceil(end["y"])}):
                return False, "未确认返门改道后踩到下界安全干地"
            if condition.get("threat_free") and observation.get("nether_mining_hostiles") != []:
                return False, "返门改道后未确认附近没有敌怪"
            if kind == "s5_nether_short_retreat":
                moved = any(math.floor(end[a]) != math.floor(origin[a]) for a in "xz")
                return status == "succeeded" and moved, "已短撤到新的干地" if moved else "短撤后仍在原格"
        if self.method_stage == "S4":
            hazard = condition.get("hazard") or {}
            if (not finite_position(hazard) or math.hypot(end["x"] - hazard["x"], end["z"] - hazard["z"]) < 7
                    or (observation.get("surface_access") or {}).get("in_water")):
                return False, "尚未在离进水点足够远的干地确认新矿道"
        if site == _S5_GRAVEL_RECOVERY:
            access = observation.get("surface_access") or {}
            if (str(observation.get("dimension")).removeprefix("minecraft:") != "overworld"
                    or access.get("covered_footing") is not True or access.get("in_water")):
                return False, "横移后缺少有顶干地回执"
            target = condition.get("gravel_target")
            if (finite_position(target)
                    and math.hypot(end["x"] - target["x"] - 0.5, end["z"] - target["z"] - 0.5) > 1.5):
                return False, "实际横移后尚未到已观察的砂砾旁"
        minimum = condition.get("min_distance", 4) if site == _S5_GRAVEL_RECOVERY else 4
        return status == "succeeded" and distance >= minimum, f"已观察到水平位移 {distance:.1f} 格"

    def _verify_relocation(
        self, condition: dict[str, Any], state: dict[str, Any], pending: dict[str, Any],
        status: str, data: dict[str, Any],
    ) -> tuple[bool, str]:
        observation = _fresh_terminal_observation(pending, data)
        if status != "succeeded" or pending.get("receipt_confirmed") is not True or observation is None or not _fresh_terminal_state(pending, status, state):
            return False, "换矿区缺少成功回执及同 session 新鲜观察"
        site = condition.get("site")
        if (site in {SURFACE_IRON_RELOCATION, S5_DRY_SURFACE_RETREAT, S5_WOOD_NEW_GROUND, S5_FOOD_REARM, S2_DRY_BANK_RELOCATION}
                and not dry_overworld_surface(observation)):
            return False, "未在主世界确认新的露天干地落点"
        if site == S4_SURFACE_WOOD_RELOCATION and not dry_overworld_surface(observation):
            return False, "未在主世界确认新的露天找木落脚点"
        if (site in {S4_HORIZONTAL_RELOCATION, S4_RENEWAL_GROUND}
                and (not self.observation.state_usable(state)[0] or s4_current_renewal_receipt(pending, status, data, state) is None)):
            return False, "缺少当前同会话、同脚位的安全换矿落脚证据"
        if condition.get("mining_threat") and observation.get("overworld_mining_hostiles") != []:
            return False, "撤离后还未确认采矿警戒区清空"
        if condition.get("wool_search_threat") and observation.get("overworld_search_hostiles") != []:
            return False, "撤离后还未确认找羊警戒区清空"
        if site == S5_FURNACE_RETREAT:
            access = observation.get("surface_access") or {}
            if (dimension_id(observation.get("dimension")) != "minecraft:overworld"
                    or observation.get("overworld_search_hostiles") != [] or access.get("in_water")
                    or not (access.get("covered_footing") or access.get("dry_footing"))):
                return False, "撤离后还未确认主世界干地及开炉警戒区清空"
        if site == "s5_supply_ascent_detour":
            access = observation.get("surface_access") or {}
            if (str(observation.get("dimension")).removeprefix("minecraft:") != "overworld"
                    or access.get("in_water") or not (access.get("covered_footing") or access.get("dry_footing"))):
                return False, "补粮改道后还未在主世界确认干地落脚点"
        if condition.get("type") == "autonomy_relocation":
            expected = str(condition["dimension"]).removeprefix("minecraft:")
            if (str(observation.get("dimension")).removeprefix("minecraft:") != expected or
                    (expected == "the_nether" and nether_site(observation) is None)):
                return False, "没有在原维度确认新的稳定落点"
        relocation = data.get("relocation") or {}
        origin = relocation.get("origin") or {}
        destination = relocation.get("destination") or {}
        actual = observation.get("position") or {}
        baseline = pending.get("baseline_position") or {}
        try:
            numbers = [float(p[a]) for p in (origin, destination, actual, baseline) for a in "xyz"]
            if not all(math.isfinite(v) for v in numbers):
                raise ValueError
            distance = math.hypot(actual["x"] - origin["x"], actual["z"] - origin["z"])
            baseline_error = math.dist([origin[a] for a in "xyz"], [baseline[a] for a in "xyz"])
            endpoint_error = math.dist([actual[a] for a in "xyz"], [destination[a] for a in "xyz"])
            args = pending.get("arguments") or {}
            avoid = args.get("avoid_positions") or []
            if distance < float(condition.get("min_distance", 16)) or baseline_error > 3 or endpoint_error > 3:
                return False, "换矿区实际位置或位移未达要求"
            if site in {S4_HORIZONTAL_RELOCATION, S4_RENEWAL_GROUND}:
                avoid = [*avoid, *(p for p in args.get("avoid_mining_landings") or [] if abs(actual["y"] - p["y"]) <= 1)]
            if any(math.hypot(actual["x"] - p["x"], actual["z"] - p["z"]) < 8 for p in avoid):
                return False, "换矿区仍在已尝试区域"
        except (TypeError, ValueError, KeyError):
            return False, "换矿区坐标无效"
        if site == S5_FOOD_REARM and condition.get("food_bridge"):
            bridge = data.get("food_bridge")
            bridge = bridge if isinstance(bridge, dict) else {}
            first, last = bridge.get("departure"), bridge.get("bank")
            blocks = bridge.get("blocks")
            surface = observation.get("surface_access") or {}
            if (args.get("food_bridge") is not True or args.get("search_surface_bank") is not False
                    or data.get("started") is not True or (data.get("admission") or {}).get("started", True) is not True
                    or observation.get("world_id") != pending.get("baseline_world_id") or not observation.get("world_id")
                    or surface.get("settled_dry_footing") is not True or observation.get("on_fire") is not False
                    or type(blocks) is not int or not 1 <= blocks <= 8 or not finite_position(first) or not finite_position(last)
                    or any(type(p[a]) is not int for p in (first, last) for a in "xyz")
                    or first["y"] != last["y"] or first["x"] != last["x"] and first["z"] != last["z"]
                    or math.hypot(first["x"] - last["x"], first["z"] - last["z"]) != blocks + 1
                    or any(math.floor(actual[a]) != last[a] for a in "xyz")):
                return False, "缺少同一世界浅水铺路和对岸站稳的证据"
        if site == S5_FOOD_REARM and condition.get("wood_worksite"):
            target = (pending.get("arguments") or {}).get("toward")
            if (not finite_position(target)
                    or math.hypot(origin["x"] - target["x"], origin["z"] - target["z"])
                    - math.hypot(actual["x"] - target["x"], actual["z"] - target["z"]) < 12):
                return False, "尚未实走到更靠近已知木材的干地"
        return True, "已在新鲜观察中确认换矿区"

    def verify(self, condition: dict[str, Any], state: dict[str, Any]) -> tuple[bool, str]:
        kind = condition.get("type")
        if kind == "inside_shelter":
            ok = (state.get("shelter") or {}).get("inside") is True
            return ok, "角色已进入庇护所" if ok else "角色尚未进入庇护所"
        if kind == "sealed_camp":
            shelter = state.get("shelter") or {}
            ok = shelter.get("sealed") is True and shelter.get("inside") is True
            return ok, "已在封闭营地内" if ok else "尚未确认角色在封闭营地内"
        if kind == "outside_shelter":
            if (state.get("surface_access") or {}).get("in_water") is True or safety_holds_executor(state):
                return False, "出营后仍在水中或避险尚未交权"
            # 敞开的庇护所也可以仍在里面。新 Bridge 单独报告脚位与边界的关系。
            shelter = state.get("shelter") or {}
            if "shelter_position_inside" in state:
                ok = state["shelter_position_inside"] is False
            elif "position" in shelter or "bounds" in shelter:
                bounds = _shelter_bounds(shelter)
                feet = state.get("position")
                ok = bool(bounds and finite_position(feet) and all(
                    finite_position(bounds[edge]) for edge in ("min", "max")
                ) and all(bounds["min"][axis] < bounds["max"][axis] for axis in "xyz") and any(
                    not bounds["min"][axis] <= math.floor(float(feet[axis])) <= bounds["max"][axis]
                    for axis in "xyz"
                ))
            else:
                ok = shelter.get("inside") is False
            return ok, "角色已离开庇护所" if ok else "尚未确认角色已离开庇护所"
        if self.method_stage == "S4" and kind == "s4_depth_reached":
            if condition.get("site") == S4_ORE_APPROACH:
                return False, "采钻换路必须核验实际阶梯回执"
            return verify_s4_depth_reached(condition, state)
        if self.goal_stage == "S2":
            if kind == "shelter":
                ok = _shelter_structurally_ready(state)
                return ok, "庇护所结构已逐格封闭" if ok else "庇护所尚未逐格封闭"
            if kind == "bed_inside":
                ok = _bed_inside(state)
                return ok, "庇护所内床位已观察到" if ok else "庇护所内未观察到床位"
        return self.verifier.check(condition, state)
