from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from typing import Any

from voxkin.agent.action_effects import action_effect_class
from voxkin.agent.cognitive_recovery import (
    COGNITIVE_OBSERVATION, FORTRESS_RECOVERY_SURVEY, bind_original_attempt, diagnosis_ready, fortress_survey_site,
)
from voxkin.agent.goal_methods import S3_OVERWORLD_WOOD_LOGS, _s3_wood_search_context, _s4_stable_world_id
from voxkin.agent.goals import GoalSpec, dimension_id, inventory_count
from voxkin.agent.progress_monitor import absolute_deadline
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.s4_horizontal_recovery import (
    S4_HORIZONTAL_FALLBACK, S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RELOCATION, S4_HORIZONTAL_RETREAT,
    s4_hazard_step_matches_footing,
)
from voxkin.agent.s4_ore_recovery import S4_ORE_APPROACH, ore_dispatch_eligible
from voxkin.agent.s4_surface_renewal import S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT, S4_RENEWAL_STEPS, s4_renewal_dispatch_eligible
from voxkin.agent.s4_water_layer_recovery import (
    S4_WATER_LAYER_PROBE, S4_WATER_LAYER_STEPS, s4_water_layer_dispatch_eligible,
)
from voxkin.agent.station_craft_recovery import (
    STATION_CRAFT_RECOVERY, station_craft_evidence, station_craft_method, station_craft_step_matches,
)
from voxkin.agent.terrain_policy import finite_position


@dataclass(frozen=True)
class StrategySelection:
    event_key: str
    request_id: str
    candidate: str
    original_method: str
    step: StepSpec
    context: dict[str, Any]
    revision: int
    expires_at: float
    retry_of_action_id: str | None = None


@dataclass(frozen=True)
class ActionPlan:
    step: StepSpec
    method_key: str
    step_index: int | None
    planned_scope: tuple[str | None, str] | None = None
    station_craft: dict | None = None

    @property
    def needs_fresh_footing(self) -> bool:
        site = self.step.verify.get("site")
        return bool(self.station_craft or site in S4_WATER_LAYER_STEPS or site in S4_RENEWAL_STEPS or site == S4_ORE_APPROACH)

    def stale_reason(self, checkpoint: dict, world: dict) -> str | None:
        step, method_key = self.step, self.method_key
        if step.arguments.get("known_unsupported_landings") or step.arguments.get("avoid_mining_landings"):
            scope = (_s4_stable_world_id(world), dimension_id(world.get("dimension")))
            if self.planned_scope != scope or not all(scope):
                return "landing_world_scope_changed"
        repair = self.station_craft
        if repair and (station_craft_evidence(checkpoint, world) != repair
                       or method_key != station_craft_method(repair["original_method"])
                       or not station_craft_step_matches(step, repair, world)):
            return "station_site_changed"
        site = step.verify.get("site")
        if (site in {S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RETREAT, S4_HORIZONTAL_RELOCATION}
                and not s4_hazard_step_matches_footing(step.verify, world)):
            return "horizontal_footing_changed"
        if site == S4_ORE_APPROACH and not ore_dispatch_eligible(step.verify, world):
            return "ore_approach_changed"
        if site in S4_WATER_LAYER_STEPS and not s4_water_layer_dispatch_eligible(step.verify, world):
            return "water_layer_changed"
        if site in S4_RENEWAL_STEPS and not s4_renewal_dispatch_eligible(step.verify, world):
            return "renewal_route_changed"
        return None

    @property
    def continuation(self) -> str | None:
        if self.step.verify.get("site") in {S4_HORIZONTAL_RELOCATION, S4_RENEWAL_ASCENT}:
            return self.step.verify.get("continuation_of")
        return None


@dataclass(frozen=True)
class PreparedAction:
    step: StepSpec
    pending: dict
    started_event: dict
    survey_site: list | None
    discard_followup: bool
    dragon_retry: bool


def _baselines(goal: GoalSpec, method_stage: str, plan: ActionPlan, world: dict, pending: dict, adaptive: bool) -> None:
    step, key = plan.step, plan.method_key
    stage, tool, inventory = goal.stage, step.tool, world.get("inventory") or {}
    kind, site = step.verify.get("type"), step.verify.get("site")
    block = step.arguments.get("block")
    if stage == "S5" and tool == "collect_obsidian":
        pending["baseline_obsidian"] = inventory_count(inventory, "obsidian")
    wool = (stage == "S2" and (tool == "shear_sheep" or (tool == "hunt_material" and step.arguments.get("item") == "wool"))
            and world.get("session_id") and dimension_id(world.get("dimension")) == "minecraft:overworld"
            and finite_position(world.get("position")))
    if (adaptive or wool or tool == "explore_segment" or key == S4_HORIZONTAL_FALLBACK
            or kind in {"cognitive_relocation", "cognitive_fortress_move", "s4_water_bypass", "s4_ledge_bypass",
                        "s5_shaft_displacement", "s4_depth_reached"}
            or site in {"s5_nether_portal_approach", S4_HORIZONTAL_RETREAT, S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT, S4_WATER_LAYER_PROBE}
            or (stage in {"S2", "S3", "S4", "S5", "S6"} and tool == "explore_mining_site")
            or (stage in {"S5", "S6"} and tool == "hunt_material")
            or (stage == "S5" and (key.startswith("s5:water_surface:")
                                   or tool == "strip_mine" and step.verify.get("dimension") == "the_nether"))):
        pending["baseline_position"] = dict(world.get("position") or {})
    if kind == "s4_depth_reached":
        pending["baseline_connected_land"] = (world.get("surface_access") or {}).get("connected_land") is True
    if tool != "mine_collect":
        return
    if stage == "S3" and block in {"iron_ore", "deepslate_iron_ore"}:
        pending["baseline_raw_iron"] = inventory_count(inventory, "raw_iron")
    if method_stage == "S4" and block == "diamond_ore":
        pending["baseline_health"] = world.get("health")
        pending["baseline_diamond_count"] = inventory_count(inventory, "diamond")
    if block in {*S3_OVERWORLD_WOOD_LOGS, "wood_log"} and (stage == "S3" or method_stage == "S4"):
        pending["wood_search_context"] = _s3_wood_search_context(world)
        if method_stage == "S4":
            pending["baseline_wood_count"] = inventory_count(inventory, block)


def prepare_action(
    goal: GoalSpec, method_stage: str, plan: ActionPlan, checkpoint: dict, world: dict, *,
    action_id: str, now: float, strategy: StrategySelection | None = None,
) -> PreparedAction | None:
    # 只生成候选记录。世界、进度和预算在所有检查通过前保持原样。
    step, method_key, step_index = plan.step, plan.method_key, plan.step_index
    recovery = checkpoint.get("cognitive_checkpoint") or {}
    diagnosis = recovery.get("diagnosis_attempt") or {}
    is_probe = (method_key == diagnosis.get("method_key")
                and step.verify.get("type") in {COGNITIVE_OBSERVATION, FORTRESS_RECOVERY_SURVEY})
    if is_probe and (world.get("session_id") != diagnosis["session_id"] or not diagnosis_ready(world, checkpoint)):
        return None
    survey_site = None
    if step.verify.get("type") == FORTRESS_RECOVERY_SURVEY:
        survey_site = fortress_survey_site(world)
        if not survey_site or world["nether_footing"] != step.verify["origin"]:
            return None
    pending = {
        "action_id": action_id,
        "goal_id": goal.goal_id,
        "intent_id": f"{goal.goal_id}:{checkpoint.get('method_index', 0)}:{step.tool}",
        "method_id": goal.method_id,
        "method_key": method_key,
        "step_index": step_index,
        "tool": step.tool,
        "arguments": dict(step.arguments),
        "timeout_s": float(step.timeout_s),
        "expected_condition": dict(step.verify),
        "effect_class": action_effect_class(step.tool, step.effect_class),
        "session_id": world.get("session_id", ""),
        "revision": world.get("revision"),
        "baseline_world_id": world.get("world_id"),
        "dimension": world.get("dimension"),
        "started_at": now,
        "status": "running",
    }
    if method_key == recovery.get("method_key"):
        pending["cognitive_recovery"] = dict(recovery)
    if is_probe:
        pending["cognitive_probe"] = dict(diagnosis)
    if strategy:
        pending["strategy_selection"] = {"event_key": strategy.event_key, "request_id": strategy.request_id,
                                         "strategy_candidate": strategy.candidate}
        if strategy.retry_of_action_id:
            pending["strategy_selection"]["retry_of_action_id"] = strategy.retry_of_action_id
    followup_state = {"cognitive_followup": checkpoint.get("cognitive_followup")}
    bind_original_attempt(followup_state, pending, world)
    followup = (pending.get("cognitive_followup") or {}).get("evidence") or {}
    epoch = (world.get("executor") or {}).get("epoch")
    if (goal.stage == "S5" and checkpoint.get("autonomy") and step.tool == "collect_blaze_rods"
            and method_key == followup.get("original_method")
            and (followup.get("accepted_condition") or {}).get("type") == "cognitive_fortress_move"
            and type(epoch) is int and isinstance(world.get("inventory"), dict)
            and (fortress_site := fortress_survey_site(world))):
        pending["blaze_followup_admission"] = {
            "site": fortress_site, "inventory": dict(world["inventory"]), "epoch": epoch,
            "health": world["health"], "step": asdict(step),
        }
    monitor = checkpoint.get("autonomy")
    _baselines(goal, method_stage, plan, world, pending, bool(monitor))
    remaining = absolute_deadline(checkpoint) - now
    if remaining <= 0:
        return None
    step = replace(step, timeout_s=min(step.timeout_s, remaining))
    pending["timeout_s"] = step.timeout_s
    if plan.continuation:
        pending["s4_interrupted_relocation_reservation"] = plan.continuation
    if plan.station_craft:
        pending[STATION_CRAFT_RECOVERY] = plan.station_craft
    if method_key.startswith("s3:wood_after_relocation:"):
        stock = world.get("inventory") or {}
        pending["s3_probe_wood_stock"] = {name: inventory_count(stock, name) for name in S3_OVERWORLD_WOOD_LOGS}
    dragon_retry = step.tool == "fight_dragon" and (checkpoint.get("s6_dragon_window") or {}).get("waiting") is True
    action_event = {key: pending[key] for key in ("action_id", "goal_id", "method_id", "method_key", "tool", "arguments", "session_id", "revision")}
    cognitive = pending.get("cognitive_recovery") or pending.get("cognitive_probe")
    if cognitive:
        action_event.update(event_key=cognitive.get("event_key"), request_id=cognitive.get("request_id"),
                            diagnosis_request_id=cognitive.get("diagnosis_request_id"))
    action_event.update(pending.get("strategy_selection") or {})
    return PreparedAction(step, deepcopy(pending), deepcopy(action_event), survey_site,
                          "cognitive_followup" not in followup_state, dragon_retry)


def reserve_action(state: dict, action: PreparedAction) -> bool:
    # 仅运行器调用一次。在途记录、独占恢复机会和复活标记随同一次检查点写入。
    pending, step, survey_site = action.pending, action.step, action.survey_site
    method_key, action_id = pending["method_key"], pending["action_id"]
    if state.get("pending_action"):
        raise RuntimeError("已有在途动作，不能覆盖")
    if action.discard_followup:
        state.pop("cognitive_followup", None)
    state.update(pending_action=pending, status="active", block_reason="")
    if action.dragon_retry:
        state["s6_dragon_window"].update(waiting=False, used=True)
    if survey_site:
        surveyed = state.setdefault("s5_recovery_survey_sites", [])
        if survey_site not in surveyed:
            pending["fortress_survey_reservation"] = survey_site
            surveyed.append(survey_site)
            pending["fortress_survey_trimmed"] = surveyed[:-32]
            del surveyed[:-32]
    if method_key.startswith("s3:wood_after_relocation:"):
        probed = state.setdefault("s3_wood_probed_moves", [])
        probed.append(method_key.rsplit(":", 1)[-1])
        del probed[:-32]
    if method_key.startswith("s3:craft_recovered_wood:"):
        state.pop("s3_recovered_wood", None)
    if continuation_proof := pending.get("s4_interrupted_relocation_reservation"):
        proofs = state["autonomy"].setdefault("s4_interrupted_relocation_proofs", [])
        proofs.append(continuation_proof)
        del proofs[:-32]
    if pending.get(STATION_CRAFT_RECOVERY):
        state.setdefault("station_craft_attempts", {})[method_key] = action_id
    if step.verify.get("mining_threat") and state.get("mining_threat_hold"):
        state["mining_threat_hold"]["retreat_action_id"] = action_id
    if step.verify.get("wool_search_threat") and state.get("s2_wool_threat_hold"):
        state["s2_wool_threat_hold"]["retreat_action_id"] = action_id
    respawn = state.pop("pending_respawn", None)
    if respawn is not None:
        # 首个经过准入的新动作和任务总表一起提交；普通观察与后续派发不写任务总表。
        if respawn.get("lifecycle_id"):
            state["last_respawn_lifecycle_id"] = respawn["lifecycle_id"]
    return respawn is not None
