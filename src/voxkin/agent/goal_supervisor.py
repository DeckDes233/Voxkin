from __future__ import annotations

import asyncio
import inspect
import math
import re
import time
import uuid
from dataclasses import asdict, dataclass, replace
from typing import Any, Awaitable, Callable

from voxkin.agent.action_effects import REPLAN_EFFECT_TOOLS, action_effect_class
from voxkin.agent.blaze_progress import restore_combat_method_retries
from voxkin.agent.cognitive_recovery import (
    COGNITIVE_OBSERVATION, EXPERIENCE_TTL_S, EXPERIENCE_VERSION, FORTRESS_PASSAGE, FORTRESS_RECOVERY_SURVEY,
    FOLLOWUP_TTL_S, FORTRESS_SAFETY_WAIT_REASON, Interrupt,
    bind_original_attempt, diagnosis_ready, fortress_move_verified, fortress_recovery_survey_verified,
    fortress_safety_wait_ready, fortress_survey_site, interrupt_plan, interrupt_suppression, record_fortress_routes,
    record_original_attempt, recovery_diagnoses,
    remember_outcome, safe_at_fortress, terminal_failure,
)
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.obsidian_return import next_obsidian_waypoint, record_obsidian_trip, restore_obsidian_trip
from voxkin.agent.late_game_methods import (
    S5_COVERED_EXIT_ASCENT, S5_FURNACE_RETREAT, _S5_FLINT_SURFACE, _S5_GRAVEL_RECOVERY, choose_s5_action, choose_s6_action, late_method_key,
    S5_DRY_SURFACE_RETREAT, S5_FOOD_REARM, prepare_late_action, s5_carried_kelp_meal, s5_dry_surface_retreat, s5_emergency_food_exit, s5_furnace_retreat,
    s5_rearm_for_food, s5_supply_ascent_detour,
)
from voxkin.agent.plans import S6_STEPS
from voxkin.agent.progress_budget import (
    S5_WOOD_FRONTIER_PROBE, S5_WOOD_LEDGE_ASCENT, S5_WOOD_NEW_GROUND, SURVIVAL_SHELTER_READY, _extend,
    observe_progress, observe_s5_rebuild_baseline, record_action_progress,
)
from voxkin.agent.progress_monitor import (
    _open_recovery_window, absolute_deadline, initialize_monitor, nether_site, restore_s4_retreat_window, review, site_method,
)
from voxkin.agent.recovery_evidence import (
    S4_SURFACE_SUPPLY_ASCENT,
    S4_SURFACE_SUPPLY_EXIT,
    S4_SURFACE_WOOD_RELOCATION,
    SURFACE_IRON_RELOCATION,
    SurfaceWoodEvidence,
    _fresh_terminal_observation,
    dry_overworld_surface,
    failure_reason,
    s2_wool_survey_positions,
    surface_wood_evidence,
)
from voxkin.agent.resource_policy import batch_resource_step, choose_supply_opportunity
from voxkin.agent.recovery_evidence import confirmed_blaze_safety_preemption, confirmed_dragon_combat_window
from voxkin.agent.goals import (
    GOAL_IMMUTABLE_STATES,
    GoalSpec,
    dimension_id,
    evaluate_condition,
    goal_for_stage,
    goal_state_blocks_automatic_transition,
    inventory_count,
)
from voxkin.agent.runner import StepSpec, Verifier
from voxkin.agent.strategy_choices import (
    OPTIONAL_STRATEGIES, WoodPrefetch, major_fork, remember_wood_fork, safe_to_deliberate, similar_wood_fork,
    unsearched_wood_arrival,
)
from voxkin.agent.stronghold_progress import verify_corridor_search
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult, safety_holds_executor

Dispatch = Callable[..., Awaitable[Any]]
StateProvider = Callable[[], dict[str, Any]]
StatusQuery = Callable[..., Awaitable[ActionStatusResult]]
Announce = Callable[[str], Awaitable[None]]
StateAge = Callable[[], float]

GOAL_STATE_VERSION = 2
MAX_READY_WAIT_S = 30.0
MAX_ACTION_RECONCILE_S = 30.0
MAX_PREEMPTIONS = 3
MAX_ADMISSION_RETRIES = 3
S2_WOOL_THREAT_WAIT = "等待找羊警戒区清空，再继续原任务"
S4_FURNACE_RESUME = "s4:resume_open_furnace"
S6_ADMISSION_OBSERVATION_WAIT_S = 0.5
RECOVERY_BUDGET_VERSION = 1
S6_STRONGHOLD_MAX_DESCENT_LAYERS = 96
S6_STRONGHOLD_SEGMENT_LAYERS = 8

SAFE_REPLAN_TOOLS = REPLAN_EFFECT_TOOLS

from voxkin.agent.goal_methods import (
    FOOD_ITEMS,
    S2_SHELTER_BLOCKS,
    S2_WOOD_BLOCKS,
    S3_ANY_PICKAXES,
    S3_FOOD_RESERVE,
    S3_IRON_COSTS,
    S3_MINING_PICKAXES,
    S3_ORE_EXPOSE_MAX,
    S3_OVERWORLD_WOOD_LOGS,
    S3_OVERWORLD_WOOD_SOURCES,
    S3_SAFE_FOOD,
    S3_SURFACE_ROUTE_MAX_HORIZONTAL,
    S3_SURFACE_ROUTE_MIN_VERTICAL,
    S3_WOOD_PLANKS,
    S3_WOOD_SOURCES,
    S3_FUEL_BURN,
    S4_DESCENT_STEP,
    S4_DIAMOND_MINING_PICKAXES,
    S4_DIAMOND_TARGET,
    S4_FOOD_RESERVE,
    S4_HORIZONTAL_LENGTH,
    S4_IRON_MINING_PICKAXES,
    S4_MAX_DESCENT_SEGMENTS,
    S4_MAX_SAFE_ROUTE_FALLBACKS,
    S4_MIN_HEALTH,
    S4_TARGET_Y,
    _bed_ids,
    _bed_inside,
    _bed_is_inside,
    _bed_wool_color,
    _danger_now,
    _fresh_terminal_state,
    _hunt_closing,
    _is_day,
    _position_y,
    _s3_action,
    _s3_ensure_planks,
    _s3_ensure_sticks,
    _s3_food_count,
    _s3_iron_ingot_requirement,
    _s3_needs_surface_route,
    _s3_return_to_known_surface,
    _s3_smelt_fuel_need,
    _s3_wood_search_context,
    _s4_ensure_mining_pickaxe,
    _shelter_bounds,
    _shelter_missing_blocks,
    _shelter_structurally_ready,
    canonical_s5_portal_dimension,
    choose_s2_action,
    choose_early_action,
    choose_early_survival_action,
    choose_s3_preflight_action,
    choose_s3_resource_action,
    start_s3_ore_region,
    choose_s4_preflight_action,
    choose_s4_resource_action,
    early_craft,
    mark_s4_known_no_safe_stair,
    normalize_s5_portal_transition,
    record_s4_descent_success,
    record_s4_diamond_outcome,
    record_s4_horizontal_fallback_success,
    record_s4_wood_search_outcome,
    s4_method_key,
    s5_portal_hint,
    verify_s4_depth_reached,
)

def _s3_relocation_emergency(state: dict[str, Any]) -> bool:
    try:
        health = float(state.get("health", 0))
        food = float(state.get("food", 0))
    except (TypeError, ValueError):
        return True
    return not math.isfinite(health) or not math.isfinite(food) or health <= 10 or food < 8 or _danger_now(state)


def _safety_rejection(pending: dict, data: dict) -> tuple[bool, int | None]:
    baseline = pending.get("revision")
    sample = data.get("observation")
    if isinstance(sample, dict) and pending.get("session_id") and sample.get("session_id") == pending["session_id"]:
        revision = sample.get("revision")
        if type(revision) is int and type(baseline) is int and revision >= baseline and safety_holds_executor(sample):
            # 旧桥可以同时回报 stale_observation 和一个已生效的本地安全反射。
            return True, revision
    return (data.get("admission") or {}).get("reason") in {"safety_active", "mining_hostiles"}, None


@dataclass(frozen=True)
class _StrategySelection:
    event_key: str
    request_id: str
    candidate: str
    original_method: str
    step: StepSpec
    context: dict[str, Any]
    revision: int
    expires_at: float
    retry_of_action_id: str | None = None


class GoalSupervisor:
    """持久化目标闭环：观察、选择方法动作、核验、依赖修复与对账。"""

    def __init__(
        self,
        goal: GoalSpec,
        store: TaskStore,
        dispatch: Dispatch,
        state_provider: StateProvider,
        *,
        action_status: StatusQuery | None = None,
        announce: Announce | None = None,
        state_age_provider: StateAge | None = None,
        observation_event: asyncio.Event | None = None,
        require_protocol: bool = True,
        verifier: Verifier | None = None,
        decision_brain: DecisionBrain | None = None,
        interrupts_enabled: bool | None = None,
        yield_for_shelter: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        self.goal = goal
        self.store = store
        self.dispatch = dispatch
        self.state_provider = state_provider
        self.action_status = action_status
        self.announce = announce
        self.state_age_provider = state_age_provider
        self._observation_event = observation_event
        self._yield_for_shelter = yield_for_shelter
        self.require_protocol = require_protocol
        self.verifier = verifier or Verifier()
        self.decision_brain = decision_brain
        self.interrupts_enabled = (bool(decision_brain and decision_brain.config.interrupts_enabled)
                                   if interrupts_enabled is None else interrupts_enabled)
        if decision_brain is not None:
            decision_brain.bind_accounting(self._admit_model, self.store.finish_cognitive_call)
        self._deciding = False
        self._fortress_decision = False
        self._diagnosing_recovery = False
        self._wood_prefetch: WoodPrefetch | None = None
        self._strategy_selection: _StrategySelection | None = None
        self._strategy_admission_retry: _StrategySelection | None = None
        self._decision_after: tuple[str, int | None] | None = None
        self._s6_reflex_generation = 0
        self.task_id: int | None = None
        self.state: dict[str, Any] = {}
        self._stop_requested = False
        self._cached_state: dict[str, Any] = {}

    @property
    def _method_stage(self) -> str:
        # S5 丢镐时复用 S4 的采钻与对账逻辑；验收、任务号和总预算始终属于原目标。
        if self.goal.stage == "S5" and self.state.get("s5_rebuild_pickaxe"):
            return "S4"
        return self.goal.stage

    def invalidate_decision(self) -> None:
        self._fortress_decision = False
        self._diagnosing_recovery = False
        self._wood_prefetch = None
        if self._deciding and self.decision_brain is not None:
            self.decision_brain.cancel()
        self._deciding = False

    def _admit_model(self, request_id: str, key: str) -> str:
        if self.task_id is None:
            return "missing_task"
        layer, fault = ("L2", key.split(":")[1]) if key.startswith("L2:") else ("L3", key)
        admission = self.store.admit_cognitive_call(self.task_id, request_id, layer, fault, key, self.decision_brain.config,
                                                    identity=self.decision_brain.request_identity())
        if admission != "admitted":
            if layer == "L2":
                checkpoint = self.state.get("cognitive_checkpoint") or {}
                facts = checkpoint.get("facts") or {}
                self._log_cognitive_skip(admission, fault, key, facts, request_id=request_id)
            else:
                self.store.log_event(self.task_id, "cognitive_call_skipped", {
                    "layer": layer, "reason": admission, "fault": fault, "event_key": key, "request_id": request_id,
                })
        return admission

    def request_cognitive_interrupt(self, reason: str) -> None:
        self.state["cognitive_signal"] = reason

    @staticmethod
    def _cognitive_payload(fault: str, key: str, facts: dict, *, request_id: str | None = None) -> dict:
        return {"layer": "L2", "fault": fault, "event_key": key, "request_id": request_id,
                "interrupt": facts.get("interrupt"), "session_id": facts.get("session_id"),
                "revision": facts.get("revision"),
                "action_id": facts.get("failed_action_id") or next(iter(reversed(facts.get("failed_actions") or [])), None)}

    def _log_cognitive_skip(self, reason: str, fault: str, key: str, facts: dict, *, request_id: str | None = None) -> None:
        if self.task_id is None:
            return
        signature = [key, reason]
        if self.state.get("cognitive_last_skip") == signature:
            return
        self.state["cognitive_last_skip"] = signature
        self.store.log_event(self.task_id, "cognitive_call_skipped",
                             {**self._cognitive_payload(fault, key, facts, request_id=request_id), "reason": reason})

    def _recovery_model_skip(self) -> str | None:
        brain = self.decision_brain
        if brain is None:
            return "missing_brain"
        if not brain.config.enabled:
            return "brain_disabled"
        if not brain.config.interrupts_enabled or not self.interrupts_enabled:
            return "interrupts_disabled"
        return None

    async def _query_recovery_model(self, plan: Interrupt, choices: dict[str, str], *, diagnostic: bool = False
                                    ) -> tuple[str | None, str | None, bool]:
        brain = self.decision_brain
        remaining = max(0.0, min(self.state["deadline_at"], absolute_deadline(self.state)) - time.time())
        if remaining <= 0:
            self._log_cognitive_skip("deadline", plan.fault, plan.key, plan.facts)
            return None, None, True
        facts = plan.facts
        if diagnostic:
            facts = {**facts, "decision_mode": "diagnosis", "selected_plan": None,
                     "inferences": {**facts["inferences"], "recovery_gate": "NO_VALID_RECOVERY"}}
        brain.select(plan.key, choices, facts)
        answer = await brain.wait_ready(plan.key, remaining)
        request_id, outcome, admitted = brain.attempt(plan.key)
        if not admitted and outcome == "accounting_unavailable":
            self._log_cognitive_skip(outcome, plan.fault, plan.key, facts, request_id=request_id)
        elif not request_id and self._deciding:
            self._log_cognitive_skip("invalid_context", plan.fault, plan.key, facts)
        return answer, request_id if admitted else None, brain.pending_for(plan.key)

    def _recheck_recovery(self, plan: Interrupt, fresh: dict, step: StepSpec, method_key: str, *,
                          diagnostic: bool = False, read_only_probe: bool = False) -> bool:
        if (not self._deciding or self._stop_requested or not self._state_usable(fresh)[0]
                or time.time() >= self.state["deadline_at"] or time.time() >= absolute_deadline(self.state)):
            return False
        current = interrupt_plan(self.goal.stage, fresh, self.state, step, method_key)
        equivalent_heartbeat = diagnostic or current is not None and "survey_receipt" in plan.facts and "survey_receipt" in current.facts
        if current is not None and equivalent_heartbeat and current.facts["revision"] >= plan.facts["revision"]:
            comparable = {**current.facts, "revision": plan.facts["revision"]}
            before, after = plan.facts["health"], current.facts["health"]
            if (diagnostic and read_only_probe and diagnosis_ready(fresh, self.state)
                    and self._finite_number(before) and self._finite_number(after) and after >= before):
                # 原地读状态不受回血影响。掉血或其它现场差异仍走原来的逐项比较。
                comparable["health"] = before
            current = replace(current, facts=comparable)
        return current == plan

    def _select_recovery_step(self, plan: Interrupt, chosen: str, source: str, options: dict[str, StepSpec],
                              request_id: str | None, *, diagnostic: bool = False) -> tuple[StepSpec, str, None]:
        key = f"l2:{plan.fault}:{chosen}"
        checkpoint = self.state["cognitive_checkpoint"]
        probe = checkpoint.get("diagnosis_attempt") or {}
        links = ({"diagnosis_request_id": probe.get("request_id"), "diagnosis_action_id": probe.get("observed_action_id")}
                 if probe.get("verified") is True else {})
        checkpoint.update(candidate=chosen, method_key=key, source=source, goal=self.goal.goal_id, context=plan.context,
                          position=plan.facts["position"], dimension=plan.facts["dimension"], food=plan.facts["food"],
                          goal_resource=plan.goal_resource, event_key=plan.key, request_id=request_id, **links)
        if "survey_receipt" in plan.facts:
            checkpoint["selection_inventory"] = plan.inventory
        handled = self.state.setdefault("cognitive_handled", [])
        handled.append(plan.event)
        del handled[:-32]
        self.state.pop("cognitive_signal", None)
        self.store.log_event(self.task_id, "cognitive_recovery_selected", {
            **self._cognitive_payload(plan.fault, plan.key, plan.facts, request_id=request_id),
            "source": source, "candidate": chosen, "event": plan.event, "candidates": list(options), "snapshot": plan.facts,
            "mode": "diagnosis" if diagnostic else "recovery", **links,
        })
        return options[chosen], key, None

    async def _select_recovery(self, plan: Interrupt, step: StepSpec, method_key: str, world: dict):
        self.invalidate_decision()
        experiences = self.store.recovery_experiences(plan.context, EXPERIENCE_VERSION)
        latest = {}
        for row in experiences:
            if row["outcome"] in {"success", "failure"}:
                latest.setdefault(row["candidate"], row)
        options = {k: v for k, v in plan.options.items()
                   if self._method_failure_count(f"l2:{plan.fault}:{k}") < self.goal.budget.max_attempts_per_method
                   and not any(r["candidate"] == k and r["outcome"] == "failure" and r["task_id"] == self.task_id
                               and r["evidence"].get("fault") == plan.fault for r in experiences)}
        previous = self.state.get("cognitive_checkpoint") or {}
        checkpoint = self.state["cognitive_checkpoint"] = {"original_method": method_key, "original_goal": self.goal.goal_id,
                                                          "cursor": self.state.get("method_index", 0), "fault": plan.fault,
                                                          "event": plan.event, "facts": plan.facts}
        if previous.get("fault") == plan.fault and previous.get("event") == plan.event:
            for name in ("footing_check", "diagnosis_attempt"):
                if name in previous:
                    checkpoint[name] = previous[name]
        if not options:
            return await self._select_recovery_diagnosis(plan, step, method_key, world, checkpoint)
        chosen = next((r["candidate"] for r in latest.values() if r["outcome"] == "success" and r["candidate"] in options), None)
        source = "experience" if chosen else "local"
        self._fortress_decision = "survey_receipt" in plan.facts
        if self._fortress_decision:
            checkpoint["original_step"] = asdict(step)
        self._save()
        self._deciding = True
        try:
            request_id = None
            if chosen is not None:
                skip = "experience"
            elif len(options) == 1:
                skip = "single_candidate"
            else:
                skip = self._recovery_model_skip()
            if skip:
                self._log_cognitive_skip(skip, plan.fault, plan.key, plan.facts)
            else:
                choices = {k: v.description for k, v in options.items()}
                answer, request_id, pending = await self._query_recovery_model(plan, choices)
                if pending:
                    return None
                if answer in options:
                    chosen, source = answer, "llm"
            fresh = self.state_provider() or {}
            if not self._recheck_recovery(plan, fresh, step, method_key):
                if request_id is not None:
                    self.store.log_event(self.task_id, "cognitive_recovery_invalidated", {
                        **self._cognitive_payload(plan.fault, plan.key, plan.facts, request_id=request_id), "reason": "observation_changed",
                    })
                return None
            return self._select_recovery_step(plan, chosen or next(iter(options)), source, options, request_id)
        finally:
            self.invalidate_decision()

    async def _select_recovery_diagnosis(self, plan: Interrupt, step: StepSpec, method_key: str, world: dict, checkpoint: dict):
        terrain = plan.facts.get("fortress_recovery_status")
        if terrain == "awaiting_footing":
            self._log_cognitive_skip("observation_pending", plan.fault, plan.key, plan.facts)
            if await self._resample_fortress_footing(checkpoint, world) or time.time() >= absolute_deadline(self.state):
                return None
        options = recovery_diagnoses(plan, world, self.state)
        attempt = checkpoint.get("diagnosis_attempt") or {}
        retry = attempt.pop("survey_admission_retry", None)
        survey = options.get("survey_routes")
        if (retry and survey and self._state_usable(world)[0]
                and fortress_survey_site(world) == retry["site"] and type(world.get("revision")) is int
                and world["revision"] >= retry["revision"]
                and (world.get("executor") or {}).get("epoch") == retry["epoch"]
                and world.get("inventory") == retry["inventory"] and world["health"] >= retry["health"]
                and time.time() < min(self.state["deadline_at"], absolute_deadline(self.state))):
            attempt["survey_retry_used"] = True
            self.store.log_event(self.task_id, "cognitive_diagnosis_resumed", {
                "request_id": attempt.get("request_id"), "event_key": attempt["event_key"],
                "action_id": retry["action_id"], "session_id": world["session_id"], "revision": world["revision"],
            })
            self._save()
            return survey, attempt["method_key"], None
        if not options:
            skip = "unsafe_context"
        elif checkpoint.get("diagnosis_attempt"):
            skip = "diagnosis_already_tried"
        else:
            skip = self._recovery_model_skip()
        if skip:
            self._log_cognitive_skip(skip, plan.fault, plan.key, plan.facts)
            self._suspend_recovery(plan)
            return None
        self._save()
        self._deciding = self._diagnosing_recovery = True
        try:
            choices = {**{key: value.description for key, value in options.items()},
                       "suspend_goal": "没有可执行方案时保留原目标和检查点，等待条件变化"}
            answer, request_id, pending = await self._query_recovery_model(plan, choices, diagnostic=True)
            if pending:
                return None
            fresh = self.state_provider() or {}
            proposal = options.get(answer)
            read_only_probe = proposal is not None and proposal.verify.get("type") == COGNITIVE_OBSERVATION
            if (not self._recheck_recovery(plan, fresh, step, method_key, diagnostic=True, read_only_probe=read_only_probe)
                    or recovery_diagnoses(plan, fresh, self.state) != options):
                if request_id is not None:
                    self.store.log_event(self.task_id, "cognitive_recovery_invalidated", {
                        **self._cognitive_payload(plan.fault, plan.key, plan.facts, request_id=request_id), "reason": "observation_changed",
                    })
                return None
            chosen = answer or ("survey_routes" if "survey_routes" in options else "observe_here")
            source = "llm" if answer is not None else "local"
            payload = {**self._cognitive_payload(plan.fault, plan.key, plan.facts, request_id=request_id),
                       "mode": "diagnosis", "source": source, "candidate": chosen, "candidates": list(choices),
                       "reason": "NO_VALID_RECOVERY", "requested_revision": plan.facts["revision"],
                       "revision": fresh["revision"]}
            self.store.log_event(self.task_id, "cognitive_diagnosis_selected", payload)
            key = f"l2:{plan.fault}:{chosen}"
            checkpoint["diagnosis_attempt"] = {**payload, "method_key": key}
            self._save()
            if chosen == "suspend_goal":
                self._suspend_recovery(plan)
                return None
            if chosen == "replan_region":
                return self._select_recovery_step(plan, chosen, source, options, request_id, diagnostic=True)
            return options[chosen], key, None
        finally:
            self.invalidate_decision()

    def _suspend_recovery(self, plan: Interrupt) -> None:
        reasons = {"awaiting_footing": "最新观察未确认角色踩在安全干地", "unsafe_state": "要塞当前不宜换位",
                   "no_current_survey": "当前落脚点没有有效的掩体路线侦察", "no_safe_route": "实测路线没有可行的恢复动作"}
        detail = reasons.get(plan.facts.get("fortress_recovery_status"), "当前没有满足地形、资源和次数要求的恢复动作")
        self._block("budget_recovery_exhausted", f"已暂停原目标，{plan.facts['interrupt']}：{detail}")

    async def _resample_fortress_footing(self, checkpoint: dict, world: dict) -> bool:
        check = checkpoint.get("footing_check")
        if check is None:
            check = checkpoint["footing_check"] = {"session": world["session_id"], "revision": world["revision"],
                "deadline_at": min(time.time() + MAX_READY_WAIT_S, absolute_deadline(self.state), self.state["deadline_at"])}
            self._save()
        # 同一故障只等一份更新的观察，恢复检查点也继承这个上限，不重发动作。
        if world["session_id"] != check["session"] or world["revision"] > check["revision"]:
            return False
        while time.time() < check["deadline_at"]:
            if self._observation_event is not None:
                self._observation_event.clear()
            current = self.state_provider() or {}
            if (self._stop_requested or current.get("alive") is False or current.get("session_id") != check["session"]
                    or type(current.get("revision")) is int and current["revision"] > check["revision"]):
                return True
            await self._wait_for_observation(timeout=check["deadline_at"] - time.time())
        return self._stop_requested

    def observe_decision_safety(self, world: dict) -> None:
        if not self._deciding:
            return
        prefetch = self._wood_prefetch
        if self._diagnosing_recovery:
            safe = diagnosis_ready(world, self.state)
        elif self._fortress_decision:
            safe = safe_at_fortress(world)
        else:
            safe = safe_to_deliberate(world, active_search=prefetch.action_id if prefetch else None)
        if (not safe
                or (prefetch is not None and not prefetch.matches_world(world))):
            self.invalidate_decision()

    def interrupt_decision(self, event: dict) -> None:
        self._strategy_selection = None
        self._strategy_admission_retry = None
        if self.goal.stage == "S6":
            self._s6_reflex_generation += 1
        if self._deciding:
            # 反射通知可以先于新世界快照到达。旧帧仍然显示安全，不可据此重新出发。
            world = self.state_provider() or {}
            session = str(event.get("session_id") or world.get("session_id") or "")
            revision = self._maybe_int(event.get("state_revision"))
            if revision is None:
                revision = self._maybe_int(world.get("revision"))
            if session and revision is not None:
                self._decision_after = (session, revision)
        self.invalidate_decision()

    async def _select_strategy(
        self, step: StepSpec, method_key: str, step_index: int | None, world: dict,
    ) -> tuple[StepSpec, str, int | None] | None:
        default = (step, method_key, step_index)
        retry, self._strategy_admission_retry = self._strategy_admission_retry, None
        self._strategy_selection = None
        if self.state.get("cognitive_signal") or self.interrupts_enabled:
            plan = interrupt_plan(self.goal.stage, world, self.state, step, method_key)
            if plan is not None:
                return await self._select_recovery(plan, step, method_key, world)
            if signal := self.state.get("cognitive_signal"):
                # 安全技能仍由本地规则优先执行；信号留给安全后的新观察。
                monitor = self.state.get("autonomy") or {}
                suppression = interrupt_suppression(world, step) or "fault_mismatch"
                self._log_cognitive_skip(suppression, signal, f"L2:{signal}:{method_key}",
                                         {"interrupt": signal, "failed_action_id": monitor.get("failed_action_id"),
                                          "session_id": world.get("session_id"), "revision": world.get("revision")})
        limit = self.goal.budget.max_attempts_per_method
        exhausted = self._method_failure_count(method_key) >= limit
        retry_here = retry is not None and retry.original_method == method_key and not self.state.get("cognitive_signal")
        fork = major_fork(self.goal.stage, step, method_key, world, self.state, include_resolved=exhausted or retry_here)
        if fork is None:
            self.invalidate_decision()
            return default
        choices = fork.choices(self._method_failure_count, method_key, limit)
        if (retry_here and fork.key == retry.event_key and retry.candidate in choices
                and fork.options[retry.candidate] == retry.step and self._strategy_admission_matches(retry, world)):
            self._strategy_selection = retry
            return retry.step, f"{method_key}:{retry.candidate}", None
        if not exhausted and fork.resolved(self.state):
            self.invalidate_decision()
            return default
        if not choices or choices.keys() == {"continue_task"}:
            self.invalidate_decision()
            return default
        equivalent_wood = similar_wood_fork(fork, choices, self.state)
        if equivalent_wood and "continue_task" in choices:
            self.invalidate_decision()
            self.store.log_event(self.task_id, "goal_strategy_coalesced", {
                "method_key": method_key, "wood_failure_action_id": fork.facts["wood_failure_action_id"],
                "candidates": list(choices),
            })
            return default
        prefetch = self._wood_prefetch
        reusable = bool(prefetch and prefetch.key == fork.key and prefetch.facts == fork.facts
                        and prefetch.choices == choices and prefetch.matches_world(world))
        if prefetch and not reusable:
            self.invalidate_decision()
        brain = self.decision_brain
        self._deciding = True
        try:
            selected = None
            asked = (brain is not None and brain.config.enabled and len(choices) >= 2
                     and not equivalent_wood and not fork.resolved(self.state))
            if asked:
                selected = brain.select(fork.key, choices, fork.facts)
                if selected is None and not reusable:
                    remaining = max(0.0, self.state["deadline_at"] - time.time())
                    selected = await brain.wait_ready(fork.key, remaining)
                    # Windows 定时器可在墙钟截止前数毫秒唤醒；阶段窗口用完时不再派发回退动作。
                    if remaining <= brain.config.timeout_s and brain.pending_for(fork.key):
                        return None
            if not self._deciding or self._stop_requested:
                return None
            fresh = self.state_provider() or {}
            if (not self._state_usable(fresh)[0] or world.get("inventory") != fresh.get("inventory")
                    or time.time() >= self.state["deadline_at"]):
                return None
            current = major_fork(self.goal.stage, step, method_key, fresh, self.state, include_resolved=exhausted)
            if current != fork or current.choices(self._method_failure_count, method_key, limit) != choices:
                return None
            # 一次分叉只生效一次。超时也走原策略，避免同地再次停下等模型。
            resolved = self.state.setdefault("resolved_strategy_forks", [])
            if fork.key not in resolved:
                resolved.append(fork.key)
                del resolved[:-32]
            if "wood_failure_action_id" in fork.facts:
                self.state["resolved_wood_fork"] = fork.key
                if asked and fork.wood_scope:
                    remember_wood_fork(fork, choices, self.state)
                    self._save()
            selected = selected if selected in choices else None
            chosen = selected or next(iter(choices))
            failed_action_id = fork.facts.get("wood_failure_action_id")
            request_id = None
            if selected:
                decision_id, _, admitted = brain.attempt(fork.key)
                request_id = decision_id if admitted else None
            self.store.log_event(self.task_id, "goal_strategy_selected", {
                "reason": fork.facts["reason"], "candidates": list(choices), "choice": chosen,
                "source": "llm" if selected else "local", "method_key": method_key,
                "prefetched": reusable, "wood_failure_action_id": failed_action_id,
                "event_key": fork.key, "request_id": request_id,
                "session_id": fresh.get("session_id"), "revision": fresh.get("revision"),
            })
            if request_id and chosen != "continue_task" and failed_action_id and any(
                row.get("action_id") == failed_action_id and row.get("receipt_confirmed") is True
                for row in self.state.get("action_history", [])
            ):
                context = self._strategy_admission_context(fresh)
                if context is not None and type(fresh.get("revision")) is int:
                    self._strategy_selection = _StrategySelection(
                        fork.key, request_id, chosen, method_key, fork.options[chosen], context, fresh["revision"],
                        time.time() + min(brain.config.result_ttl_s, MAX_READY_WAIT_S),
                    )
            if chosen != "continue_task":
                return fork.options[chosen], f"{method_key}:{chosen}", None
            return default
        finally:
            self.invalidate_decision()

    @staticmethod
    def _strategy_admission_context(world: dict) -> dict | None:
        executor = world.get("executor") or {}
        surface = world.get("surface_access") or {}
        if (not safe_to_deliberate(world) or safety_holds_executor(world) or world.get("on_fire") is not False
                or surface.get("dry_footing") is not True or type(executor.get("epoch")) is not int
                or not isinstance(world.get("inventory"), dict) or not world.get("session_id")):
            return None
        return {"session_id": world["session_id"], "dimension": world["dimension"],
                "position": dict(world["position"]), "inventory": dict(world["inventory"]),
                "health": world["health"], "food": world["food"], "epoch": executor["epoch"]}

    def _strategy_admission_matches(self, selection: _StrategySelection, world: dict) -> bool:
        revision = world.get("revision")
        return (not self._stop_requested
                and time.time() < min(selection.expires_at, self.state["deadline_at"], absolute_deadline(self.state))
                and type(revision) is int and revision >= selection.revision and self._state_usable(world)[0]
                and self._strategy_admission_context(world) == selection.context)

    def _prefetch_stalled_wood(self, pending: dict, world: dict, progress: dict) -> None:
        args = pending.get("arguments") or {}
        data = progress.get("data") or {}
        if (self.decision_brain is None or self._stop_requested or self._decision_after or self._deciding
                or pending.get("wood_prefetch_started") or pending.get("status") != "running"
                or data.get("resource") != "wood_log" or data.get("failed_targets") != 2
                or not isinstance(world.get("inventory"), dict)):
            return
        session = world.get("session_id")
        revision = self._maybe_int(world.get("revision"))
        progress_revision = self._maybe_int(progress.get("state_revision"))
        baseline = self._maybe_int(pending.get("revision"))
        age = self.state_age_provider() if self.state_age_provider is not None else 0
        if (not session or session != pending.get("session_id") or session != progress.get("session_id")
                or None in (baseline, revision, progress_revision) or not baseline <= revision <= progress_revision
                or (world.get("executor") or {}).get("safety_active") is not False
                or not self._finite_number(age) or not 0 <= float(age) <= 15
                or time.time() >= float(self.state.get("deadline_at") or 0)):
            return
        # 只是预测下一次分叉；正式方法和所有动作参数仍由下一轮地形、库存和终态回执确定。
        predicted = StepSpec("", "mine_collect", {**args, "range": 128}, pending.get("expected_condition") or {})
        method_key = f"{pending.get('method_key')}:wide"
        fork = major_fork(self.goal.stage, predicted, method_key, world, self.state, pending_wood=pending)
        if fork is None:
            return
        choices = fork.choices(self._method_failure_count, method_key, self.goal.budget.max_attempts_per_method)
        if len(choices) < 2:
            return
        self._wood_prefetch = WoodPrefetch(pending["action_id"], session, fork.key, fork.facts, choices,
                                           dict(world["position"]), dict(world["inventory"]))
        self._deciding = True
        self.decision_brain.select(fork.key, choices, fork.facts)
        pending["wood_prefetch_started"] = True

    def _wood_probe_after_relocation(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S3" or self.task_id is None or self.state.get("s3_low_oxygen_relocation_required"):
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
        move = unsearched_wood_arrival(world, self.store.events(self.task_id, limit=48), self.state)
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
            step, _ = choose_s5_action(world, dict(self.state))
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
            step, _ = choose_s5_action(world, dict(self.state))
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
        meal, _ = choose_s5_action(world, dict(self.state))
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
        step, _ = choose_s5_action(world, dict(self.state))
        key = f"{narrow['method_key']}:wide"
        if (step is None or step.tool != "mine_collect" or step.arguments.get("block") != "wood_log"
                or step.arguments.get("within_reach") or self._method_failure_count(key)):
            return None
        step = replace(step, arguments={**step.arguments, "range": 128, "surface_wood": True},
                       verify={**step.verify, "site": S5_WOOD_FRONTIER_PROBE})
        return step, key

    def _flint_surface_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if (self.goal.stage != "S5" or self.task_id is None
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
        step, index = choose_s5_action(world, planned)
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
            intended, index = choose_s5_action(world, planned)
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
            step, index = choose_s5_action(world, planned)
            step, _ = prepare_late_action(step, index, world, planned)
            if step is None or step.tool != "smelt_batch" or step.arguments.get("item") != (row.get("arguments") or {}).get("item"):
                return None
        key = f"s5:furnace_recovery:{failed_id}"
        if self._method_failure_count(key) >= self.goal.budget.max_attempts_per_method:
            return None
        return replace(step, verify={**step.verify, "furnace_incident": failed_id}), key

    def _restore_s5_after_lost_worksite(self, world: dict) -> None:
        monitor, budget = self.state.get("autonomy") or {}, self.state["budget"]
        watchdog = self.state.get("progress_watchdog")
        now = time.time()
        if (monitor.get("reason") != "budget_recovery_exhausted" or not watchdog
                or world.get("ready") is not True or world.get("alive") is not True or not world.get("session_id")
                or dimension_id(world.get("dimension")) != "minecraft:overworld"
                or max(self.state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
                or now >= absolute_deadline(self.state)):
            return
        if (self.state.get("s5_recovered_lost_worksite") and "s5_rebuild_peaks" not in watchdog
                and watchdog.get("last_progress") == "s5_new_landfall_without_tools"
                and inventory_count(world.get("inventory") or {}, "stone_pickaxe")):
            # 旧记录已走到重生重建阶段。存档中真实重做的石镐作为这次恢复窗口的证据。
            self._start_s5_rebuild_window(world, "s5_verified_rebuild", now)
            return
        failed_id = monitor.get("failed_action_id")
        if not failed_id or failed_id == self.state.get("s5_recovered_lost_worksite"):
            return
        history = self.state.get("action_history") or []
        failed = next((row for row in reversed(history) if row.get("action_id") == failed_id), {})
        receipt = _fresh_terminal_observation(failed, {}) or {}
        old_feet, feet = receipt.get("position"), world.get("position")
        old_items, items = receipt.get("inventory") or {}, world.get("inventory") or {}
        tools = (*S3_MINING_PICKAXES, "wooden_pickaxe")
        surface = world.get("surface_access") or {}
        if (failed.get("goal_id") != self.goal.goal_id or failed.get("receipt_confirmed") is not True
                or receipt.get("session_id") == world["session_id"]
                or dimension_id(receipt.get("dimension")) != "minecraft:overworld"
                or not self._finite_position(old_feet) or not self._finite_position(feet)
                or math.hypot(feet["x"] - old_feet["x"], feet["z"] - old_feet["z"]) < 64
                or not any(inventory_count(old_items, tool) for tool in tools)
                or any(inventory_count(items, tool) for tool in tools)
                or surface.get("connected_land") is not True or surface.get("in_water")):
            return
        # 已确认角色回到远处干地且丢失工具。旧地点的路线结论失效，动作数和硬上限仍保留。
        self.state["s5_recovered_lost_worksite"] = failed_id
        self._start_s5_rebuild_window(world, "s5_new_landfall_without_tools", now)

    def _start_s5_rebuild_window(self, world: dict, reason: str, now: float) -> None:
        monitor, budget = self.state["autonomy"], self.state["budget"]
        used = self.state["counters"]["actions"]
        monitor.update(phase="PROGRESSING", reason="", objective="", review_reason="", incident_open=False, failed_streak=0,
                       recent_routes=[], window_end=used + budget["batch_actions"],
                       window_failures=monitor["ineffective_actions"], window_progress=monitor["verified_progress"])
        self.state.pop("cognitive_signal", None)
        self.state.pop("cognitive_checkpoint", None)
        observe_s5_rebuild_baseline(self.state, world)
        _extend(self.state, reason, now)
        self._save()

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

    def _clear_s4_furnace_fault(self) -> bool:
        checkpoint = self.state.get("cognitive_checkpoint") or {}
        if (self.state.get("cognitive_signal") in {"REPEATED_FAILURE", "STAGNATION"}
                and checkpoint.get("original_goal") == self.goal.goal_id
                and checkpoint.get("original_method") in {"s4:smelt_batch:raw_iron", "s4:craft:iron_pickaxe"}):
            self.state.pop("cognitive_signal")
            self.state.pop("cognitive_checkpoint")
            if monitor := self.state.get("autonomy"):
                monitor.update(phase="PROGRESSING", reason="", review_reason="", incident_open=False, failed_streak=0)
            return True
        return False

    def _restore_s4_furnace_progress(self, world: dict) -> None:
        watchdog = self.state.get("progress_watchdog") or {}
        monitor = self.state.get("autonomy") or {}
        if (self.state.get("cognitive_signal") not in {"REPEATED_FAILURE", "STAGNATION"}
                or monitor.get("last_method") != "s4:smelt_batch:raw_iron" or monitor.get("failed_action_id")
                or watchdog.get("last_progress") != "milestone:iron_ingot"
                or inventory_count(world.get("inventory") or {}, "iron_ingot") < 3):
            return
        events = self.store.events(self.task_id, limit=24)
        started = next((event["payload"] for event in reversed(events) if event["kind"] == "goal_action_started"), {})
        if started.get("method_key") == S4_FURNACE_RESUME and any(
            event["kind"] == "goal_action_finished" and event["payload"].get("action_id") == started["action_id"]
            and event["payload"].get("status") == "succeeded" for event in events
        ):
            # 旧版已验收熔出的铁锭，只解除仍指向旧窗口的中断。
            if self._clear_s4_furnace_fault():
                now = time.time()
                budget = self.state["budget"]
                used = self.state["counters"]["actions"]
                if used >= watchdog.get("action_limit", budget["max_actions"]) or now >= self.state["deadline_at"]:
                    _open_recovery_window(self.state, monitor, budget, watchdog, "", used, now)

    def _s4_supply_exit_before_review(self, world: dict, monitor: dict) -> tuple[StepSpec, str] | None:
        if self.goal.stage != "S4" or self.task_id is None:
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
        events = self.store.events(self.task_id, limit=40)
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

    def stop(self, reason: str = "user_stop") -> None:
        self.invalidate_decision()
        persisted = self.store.load_goal_state(self.task_id) if self.task_id is not None else None
        status = str((persisted or self.state).get("status") or "")
        if status in GOAL_IMMUTABLE_STATES:
            self.state = dict(persisted or self.state)
            return
        self._stop_requested = True
        if self._observation_event is not None:
            self._observation_event.set()
        if not self.state:
            return
        self.state["status"] = "paused_by_user"
        self.state["block_reason"] = reason
        self.state["updated_at"] = time.time()
        self.state.setdefault("paused_at", self.state["updated_at"])
        if self.task_id is not None:
            self.store.save_goal_state(self.task_id, self.state)
            self.store.set_status(self.task_id, "cancelled")

    def snapshot(self) -> dict[str, Any]:
        return dict(self.state)

    def on_progress(self, progress: dict[str, Any]) -> bool:
        pending = self.state.get("pending_action")
        if not isinstance(pending, dict) or str(pending.get("action_id") or "") != str(progress.get("action_id") or ""):
            return False
        expected_session = str(pending.get("session_id") or "")
        progress_session = str(progress.get("session_id") or "")
        current = dict(self.state_provider() or {})
        current_session = str(current.get("session_id") or "")
        if expected_session and progress_session and expected_session != progress_session:
            return False
        if current_session and progress_session and current_session != progress_session:
            return False
        expected_revision = self._maybe_int(pending.get("revision"))
        progress_revision = self._maybe_int(progress.get("state_revision"))
        if expected_revision is not None and progress_revision is not None and progress_revision < expected_revision:
            return False
        entries = pending.setdefault("progress", [])
        if not isinstance(entries, list):
            entries = []
            pending["progress"] = entries
        entries.append(
            {
                "phase": str(progress.get("phase") or ""),
                "progress": progress.get("progress"),
                "session_id": progress_session,
                "state_revision": progress_revision,
                "executor_epoch": progress.get("executor_epoch"),
                "data": dict(progress.get("data") or {}),
                "detail": str(progress.get("detail") or ""),
                "received_at": time.time(),
            }
        )
        del entries[:-32]
        if progress.get("phase") == "search_stalled":
            self._prefetch_stalled_wood(pending, current, progress)
        self._save()
        if self.task_id is not None:
            self.store.log_event(
                self.task_id,
                "goal_action_progress",
                {"action_id": pending["action_id"], "phase": progress.get("phase"), "progress": progress.get("progress"), "data": progress.get("data") or {}},
            )
        return True

    def observe_fortress_footing(self, world: dict) -> None:
        pending = self.state.get("pending_action")
        if (self.goal.stage != "S5" or not isinstance(pending, dict)
                or pending.get("tool") not in {"raid_fortress", "collect_blaze_rods"} or pending.get("status") != "running"):
            return
        executor = world.get("executor") or {}
        foot = world.get("nether_footing")
        revision = self._maybe_int(world.get("revision"))
        previous = self._maybe_int(pending.get("footing_revision", pending.get("revision")))
        if (not pending.get("action_id") or executor.get("active_action_id") != pending["action_id"]
                or executor.get("safety_active") is not False or world.get("ready") is not True or world.get("alive") is not True
                or not world.get("session_id") or world["session_id"] != pending.get("session_id")
                or canonical_s5_portal_dimension(world.get("dimension")) != "minecraft:the_nether"
                or revision is None or previous is None or revision <= previous
                or not isinstance(foot, dict) or any(type(foot.get(a)) is not int for a in "xyz")):
            return
        pending["footing_revision"] = revision
        # 只存真实踩过的格。动作被打断后，终态观察、常规存盘和停服对账均保留已经走过的路。
        trail = self.state.setdefault("s5_fortress_footsteps", [])
        if trail and math.dist([trail[-1][a] for a in "xyz"], [foot[a] for a in "xyz"]) < 3:
            return
        trail.append({a: foot[a] for a in "xyz"})
        del trail[:-256]

    async def run(self, task_id: int, *, resume: bool = False) -> dict[str, Any]:
        self.task_id = task_id
        task_status = self.store.get_task(task_id).status
        task_was_dead = task_status == "dead"
        persisted = self.store.load_goal_state(task_id)
        saved = persisted if resume or task_was_dead else None
        # Studio 的手动恢复先将任务总表标为 active，原恢复请求保存在目标账本中。
        explicit_resume = (saved and saved.get("status") == "recovering"
                           and (saved.get("recovery") or {}).get("reason") == "explicit_resume")
        if saved and task_was_dead and not saved.get("pending_respawn"):
            # 旧存档可能已继续行动，唯独任务总表仍为 dead。只在恢复这类存档时读取死亡事件。
            death = self.store.last_death_observation(task_id) or saved.get("last_observation") or {}
            saved["pending_respawn"] = {key: death.get(key) for key in ("lifecycle_id", "session_id", "revision")}
        if saved and saved.get("status") == "paused_by_user":
            return self._result(False, "cancelled", str(saved.get("block_reason") or "目标由用户停止"))
        if saved and saved.get("status") == "done":
            self.state = saved
            self.store.set_status(task_id, "done")
            return self._result(True, "done", str(saved.get("detail") or "持久化目标已完成"))
        if saved:
            saved_budget = saved.get("budget") or {}
            mode = saved_budget.get("mode", "acceptance")
            if mode != self.goal.budget.mode:
                original = goal_for_stage(self.goal.stage, budget_mode=mode)
                if original is not None:
                    self.goal = replace(self.goal, budget=original.budget)
            method_limit = saved_budget.get("max_attempts_per_method")
            if type(method_limit) is int and method_limit > 0:
                self.goal = replace(self.goal, budget=replace(self.goal.budget, max_attempts_per_method=method_limit))
        if saved and isinstance(saved.get("unresolved_action"), dict):
            self.state = saved
            unresolved = saved["unresolved_action"]
            current = dict(self.state_provider() or {})
            if (unresolved.get("tool") == "fight_dragon" and unresolved.get("status") == "preempted"
                    and unresolved.get("receipt_confirmed") is True and str(current.get("dimension")).removeprefix("minecraft:") == "the_end"):
                # 重连时地形往往先于实体和 Boss 栏到达。等待同一末地内的服务器观察。
                deadline = min(time.monotonic() + 10, time.monotonic() + max(0.0, float(saved.get("deadline_at", 0)) - time.time()))
                while not current.get("end_dragon") and time.monotonic() < deadline and not self._stop_requested:
                    if self._observation_event is not None:
                        self._observation_event.clear()
                    await self._wait_for_observation(timeout=deadline - time.monotonic())
                    current = dict(self.state_provider() or {})
                    if str(current.get("dimension")).removeprefix("minecraft:") != "the_end":
                        break
            if self._migrate_known_s3_stripmine_terminal(saved["unresolved_action"]):
                saved = self.state
                terminal = self._saved_terminal_result()
                if terminal is not None:
                    return terminal
            elif (self._recover_s4_known_stair_stop(unresolved, current)
                  or self._recover_s4_surface_fallback(unresolved, current)
                  or self._recover_s4_interrupted_mining(unresolved, current)
                  or self._late_action_recovery(unresolved, current)):
                self.state.pop("unresolved_action")
                self.state["pending_action"] = None
                self.state["status"] = "active"
                self.state["block_reason"] = ""
                self._save()
            else:
                reason = str(saved.get("block_reason") or "非重放动作结果缺少可验证证据")
                self.state["status"] = "blocked"
                self._save()
                self.store.set_status(task_id, "blocked")
                return self._result(False, "blocked", reason)
        if resume and saved is not None:
            recovery = saved.setdefault("recovery", {})
            if recovery.get("reason") != "known_terminal_s3_stripmine_replanned_from_fresh_observation":
                recovery["reason"] = "explicit_resume"
            search = saved.get("stronghold_search")
            # 旧版门框扫描能穿墙。恢复时只继承实际投眼轨迹和已下探层数。
            if (self.goal.stage == "S6" and isinstance(search, dict) and search.get("phase") == "frames_found"
                    and (search.get("scan") or {}).get("frames") and not search["scan"].get("line_of_sight")):
                search["scan"] = {**search["scan"], "frames": []}
                if (search.get("evidence") or {}).get("kind") == "eye_overhead":
                    search["phase"] = "descend"
                else:
                    saved.pop("stronghold_search")
                    search = None
            recovery["s6_explicit_search_resume"] = bool(
                self.goal.stage == "S6"
                and isinstance(search, dict)
                and search.get("phase") == "blocked"
                and search.get("resume_allowed") is True
            )
        self.state = saved or self._new_state()
        if persisted and "survival_plan" in persisted:
            self.state["survival_plan"] = persisted["survival_plan"]
        self.state["schema_version"] = GOAL_STATE_VERSION
        self.state["goal_id"] = self.goal.goal_id
        self.state["stage"] = self.goal.stage
        self.state["title"] = self.goal.title
        self.state.setdefault("method_id", self.goal.method_id)
        self.state.setdefault("created_at", time.time())
        self.state.setdefault("deadline_at", time.time() + self.goal.budget.max_elapsed_s)
        budget = self.state.setdefault("budget", asdict(self.goal.budget))
        if saved:
            budget.setdefault("policy_version", 1)
        for key, default in asdict(self.goal.budget).items():
            budget.setdefault(key, default)
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        counters.setdefault("actions", 0)
        initialize_monitor(self.state)
        if resume and (self.state.get("autonomy") or {}).get("phase") == "SUSPENDED":
            self.state["autonomy"]["phase"] = "STAGNATING"
        counters.setdefault("admission_retries", {})
        counters.setdefault("admission_rejections_total", {})
        if saved:
            self._restore_admission_streaks()
        self._initialize_recovery_budgets()
        restore_combat_method_retries(self.state)
        self.state.setdefault("method_index", 0)
        self.state.setdefault("recovery", {"reason": "", "needs_reconcile": resume, "baseline_session_id": "", "baseline_revision": None})
        self.state.setdefault("night_required", False)
        self.state.setdefault("sleep_confirmed", False)
        self.state["status"] = "active"
        self.state["updated_at"] = time.time()
        if self._stop_requested:
            self.state["status"] = "paused_by_user"
            self.state["block_reason"] = "目标由用户停止"
            self._save()
            self.store.set_status(task_id, "cancelled")
            return self._result(False, "cancelled", "目标由用户停止")
        self._save()
        if resume:
            self.store.log_event(task_id, "goal_recovery_started", {"goal_id": self.goal.goal_id})

        try:
            pending = self.state.get("pending_action")
            has_pending_action = isinstance(pending, dict)
            expired = time.time() >= absolute_deadline(self.state)
            if expired and not has_pending_action:
                return await self._finish_at_deadline()
            reconciliation_baseline = (
                self._pending_reconciliation_baseline(pending)
                if has_pending_action
                else None
            )
            state = await self._wait_for_usable_state(after=reconciliation_baseline)
            if state is None:
                status = str(self.state.get("status") or "blocked")
                return self._result(False, status, str(self.state.get("block_reason") or "等待新鲜世界观察超时"))
            if (self.goal.stage == "S5" and not self.state.get("s5_portal_checkpoint")
                    and self._finite_position(state.get("position"))):
                self._restore_s5_portal_hint(task_id, state)
            recovery = self.state.setdefault("recovery", {})
            if has_pending_action and not recovery.get("needs_reconcile"):
                recovery.update(
                    {
                        "needs_reconcile": True,
                        "reason": "pending_action_requires_fresh_observation",
                    }
                )
                self._save()
            if recovery.get("needs_reconcile"):
                recovered = await self._reconcile_pending(state)
                if not recovered:
                    return self._result(False, str(self.state.get("status") or "unknown"), str(self.state.get("block_reason") or "动作结果待对账"))
            if (resume and self.goal.stage == "S4" and (explicit_resume or task_status in {"blocked", "cancelled"})
                    and not has_pending_action
                    and (self.state.get("autonomy") or {}).get("reason") == "budget_recovery_exhausted"):
                restore_s4_retreat_window(self.state, state, self.store.events(task_id, limit=64))
                self._restore_s4_furnace_progress(state)
            if resume and self.goal.stage == "S5" and not has_pending_action:
                self._restore_s5_after_lost_worksite(state)
            if (resume and self.goal.stage == "S5" and self.state.get("s5_rebuilding_field_gear")
                    and not self.state.get("s5_food_wood_worksite")):
                self._restore_s5_food_wood_worksite(task_id)
            if has_pending_action and time.time() >= float(self.state.get("deadline_at") or 0):
                self._record_observation(state)
            if time.time() >= absolute_deadline(self.state):
                return await self._finish_at_deadline()
            preemptions = 0
            while True:
                if self._stop_requested:
                    self.stop()
                    return self._result(False, "cancelled", "目标由用户停止")
                if time.time() >= absolute_deadline(self.state):
                    return await self._finish_at_deadline()
                monitor = self.state.get("autonomy") or {}
                resample = monitor.get("resample_after")
                original_retry = self.state.get("s5_original_blaze_admission_retry")
                baseline = (resample["session"], resample["revision"]) if resample else self._decision_after
                if original_retry:
                    baseline = (original_retry["site"][0], original_retry["revision"] - 1)
                if self._decision_after and (not baseline or self._decision_after[0] != baseline[0]
                        or (self._decision_after[1] or 0) > (baseline[1] or 0)):
                    baseline = self._decision_after
                state = await self._wait_for_usable_state(after=baseline)
                self._decision_after = None
                if state is None:
                    return self._result(False, str(self.state.get("status") or "blocked"), str(self.state.get("block_reason") or "世界未就绪"))
                if waiting := self.state.pop("s5_fortress_safety_wait", None):
                    self.state.update(status="active", block_reason="")
                    self.store.log_event(self.task_id, "fortress_safety_wait_resolved", {
                        **waiting, "safe_session_id": state["session_id"], "safe_revision": state["revision"],
                    })
                if resample:
                    monitor.pop("resample_after")
                    if resample["local"]:
                        monitor["verified_local_recoveries"] += 1
                        monitor["phase"] = "STAGNATING"
                try:
                    context = self._condition_context(state)
                    if self.state.get("s5_rebuild_pickaxe") and any(
                        inventory_count(state.get("inventory") or {}, item) for item in ("diamond_pickaxe", "netherite_pickaxe")
                    ):
                        self.state.pop("s5_rebuild_pickaxe")
                    completed_events = self._completed_events()
                    complete, reason = evaluate_condition(
                        self.goal.acceptance,
                        state,
                        completed_events=completed_events,
                        context=context,
                    )
                    self.state["night_required"] = bool(context.get("night_required"))
                    self.state["sleep_confirmed"] = bool(context.get("sleep_confirmed"))
                finally:
                    # 同一次提交保存观察和验收上下文，验收抛错时也保留现场。
                    self._record_observation(state)
                terminal = self._saved_terminal_result()
                if terminal is not None:
                    return terminal
                if complete and not (self.goal.stage == "S3" and self.state.get("s3_low_oxygen_relocation_required")):
                    return await self._complete(reason)
                if self._transport_recovery_budget_exhausted():
                    return self._block_transport_recovery_budget()
                if (self._yield_for_shelter and not self.state.get("s3_low_oxygen_relocation_required")
                        and not self.state.get("pending_action")
                        and not (state.get("executor") or {}).get("active_action_id")
                        and self._yield_for_shelter(state)):
                    # 等当前动作对账后才切换，保留铁装任务与剩余预算。
                    detail = "可以继续找羊或做床，先保留当前铁装任务"
                    self.state.update(status="waiting", block_reason=SURVIVAL_SHELTER_READY, detail=detail)
                    self._save()
                    return self._result(False, "waiting", detail)
                limit = budget["max_actions"]
                recovery_step = None
                monitor = self.state.get("autonomy")
                shelter_before_review = (self.goal.stage == "S2" and state.get("is_day") is False
                                         and bool(self.state.get("s2_wool_threat_hold")))
                wool_recovery = self._plan_s2_wool_threat(state) if self.goal.stage == "S2" else None
                if wool_recovery is not None and wool_recovery[0] is None:
                    if self.state.get("status") != "waiting" or self.state.get("block_reason") != S2_WOOL_THREAT_WAIT:
                        self.state.update(status="waiting", block_reason=S2_WOOL_THREAT_WAIT)
                        self._save()
                    await self._wait_for_observation(timeout=absolute_deadline(self.state) - time.time())
                    continue
                if original_retry:
                    admission_retry = self._retry_original_blaze_admission(state)
                    if admission_retry is None:
                        return self._saved_terminal_result()
                else:
                    admission_retry = self._retry_fortress_admission(state) if monitor is not None else None
                wood_probe = self._wood_probe_after_relocation(state, monitor) if monitor is not None and not admission_retry else None
                furnace_repair = self._furnace_before_review(state, monitor) if monitor is not None else None
                if furnace_repair is not None and furnace_repair[0] is None:
                    wait_reason = furnace_repair[1]
                    if self.state.get("status") != "waiting" or self.state.get("block_reason") != wait_reason:
                        self.state.update(status="waiting", block_reason=wait_reason)
                        self._save()
                    await self._wait_for_observation(timeout=absolute_deadline(self.state) - time.time())
                    continue
                s5_exit = self._s5_covered_exit_before_review(state, monitor) if monitor is not None else None
                if s5_exit is not None and s5_exit[0] is None:
                    self.state.update(status="waiting", block_reason=s5_exit[1])
                    self._save()
                    await self._wait_for_observation(timeout=absolute_deadline(self.state) - time.time())
                    continue
                stage_repair = (self._s4_furnace_window_before_review(state, monitor)
                                or self._s4_portable_table_before_review(state, monitor)
                                or self._s4_supply_exit_before_review(state, monitor)
                                or self._s4_wood_relocation_before_review(state, monitor)
                                or s5_exit
                                or self._s5_surface_retreat_before_review(state, monitor)
                                or self._s5_emergency_food_exit_before_review(state, monitor)
                                or self._carried_kelp_before_review(state, monitor)
                                or self._s5_food_rearm_before_review(state, monitor)
                                or self._s5_wood_ledge_before_review(state, monitor)
                                or self._s5_wood_new_ground_before_review(state, monitor)
                                or self._s5_wood_frontier_before_review(state, monitor)
                                or self._flint_surface_before_review(state, monitor)) if monitor is not None else None
                local_repair = admission_retry or wood_probe or wool_recovery or furnace_repair or stage_repair
                if local_repair:
                    recovery_step, recovery_key = local_repair
                elif monitor is not None and (not shelter_before_review or
                        max(monitor["dispatches"], self.state["counters"]["actions"]) >= budget["hard_actions"]):
                    disposition, recovery_step = review(self.state, state, time.time(),
                                                        terrain_detour=lambda: self._s5_terrain_detour(state))
                    if disposition == "interrupt":
                        self.request_cognitive_interrupt(monitor["reason"])
                    elif disposition:
                        return self._block(disposition, "达到任务硬上限" if disposition == "budget_hard_limit" else "可用的局部恢复和认知升级次数已用完")
                elif budget["mode"] == "adaptive":
                    limit = (self.state.get("progress_watchdog") or {}).get("action_limit", limit)
                if monitor is None and int(self.state["counters"]["actions"]) >= limit:
                    if budget["mode"] == "adaptive":
                        return self._block("budget_no_progress", f"连续 {budget['max_actions']} 个动作未取得新进展")
                    return self._block("budget_actions", "目标动作预算耗尽")

                supply = (None if recovery_step is not None or self.goal.stage == "S3" and self.state.get("s3_low_oxygen_relocation_required")
                          else choose_supply_opportunity(self.goal.stage, state, self.state))
                if recovery_step is not None:
                    step = recovery_step
                    method_key = (recovery_key if local_repair else monitor.pop("local_stage_method", None)
                                  or f"autonomy:recovery:{step.tool}")
                    step_index = None
                elif supply is not None:
                    step, method_key = supply
                    step_index = None
                elif self.goal.stage in {"S0", "S1"}:
                    step = choose_early_survival_action(state) or choose_early_action(self.goal.stage, state)
                    if step is None:
                        return self._block("early_dependencies", "目标未验收且没有可执行依赖")
                    resource = step.arguments.get("block") or step.arguments.get("item") or "default"
                    method_key = f"{self.goal.stage.lower()}:{step.tool}:{resource}"
                    step_index = None
                elif self.goal.stage == "S2":
                    step = choose_s2_action(state, self.state)
                    if step is None:
                        self.state["status"] = "waiting"
                        self.state["block_reason"] = self.state.get("s2_wait_reason") or "等待下一次夜晚或新鲜状态变化"
                        self._save()
                        wait = absolute_deadline(self.state) - time.time() if shelter_before_review else None
                        await self._wait_for_observation(timeout=wait)
                        continue
                    method_key = f"s2:{step.tool}:{step.arguments.get('block') or step.arguments.get('item') or 'default'}"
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
                        step, method_key = self._plan_s2_dirt_collection(step, method_key, state)
                        if step is None:
                            self.state.update(status="waiting", block_reason="夜间取土点有敌怪，退路受阻，等待敌情、位置或天光变化")
                            self._save()
                            await self._wait_for_observation()
                            continue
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
                                return self._block("s2_wool_position_unknown", "缺少有效坐标，无法安全换区找羊")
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
                elif self.goal.stage == "S3":
                    relocation_required = bool(self.state.get("s3_low_oxygen_relocation_required"))
                    preflight_ready, preflight_step = ((True, None) if relocation_required and not _s3_relocation_emergency(state)
                                                       else choose_s3_preflight_action(state, self.state))
                    if not preflight_ready and preflight_step is None:
                        terminal_reason = str(self.state.pop("s3_preflight_terminal_reason", "") or "")
                        if terminal_reason:
                            return self._block("s3_preflight_route_exhausted", terminal_reason)
                        self.state["status"] = "waiting"
                        self.state["block_reason"] = str(
                            self.state.get("s3_preflight_wait_reason")
                            or "等待 S3 下矿前置条件满足"
                        )
                        self._save()
                        await self._wait_for_observation()
                        continue
                    step = preflight_step or choose_s3_resource_action(state, self.state)
                    if step is None:
                        if self.state.get("s3_preflight_wait_reason"):
                            self.state["status"] = "waiting"
                            self.state["block_reason"] = self.state["s3_preflight_wait_reason"]
                            self._save()
                            await self._wait_for_observation()
                            continue
                        return self._block(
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
                elif self._method_stage == "S4":
                    latest = (self.state.get("action_history") or [{}])[-1]
                    last_position = (latest.get("terminal_observation") or {}).get("position")
                    if (latest.get("action_id") and latest["action_id"] != self.state.get("s4_last_threat_action")
                            and self._finite_position(last_position) and self._finite_position(state.get("position"))
                            and math.dist(tuple(last_position[a] for a in "xyz"), tuple(state["position"][a] for a in "xyz")) <= 3):
                        self._recover_s4_mining_threat(latest)
                    preflight_ready, preflight_step = choose_s4_preflight_action(state, self.state)
                    if not preflight_ready and preflight_step is None:
                        block_reason = str(self.state.get("s4_preflight_block_reason") or "")
                        if block_reason:
                            return self._block("s4_preflight_blocked", block_reason)
                        self.state["status"] = "waiting"
                        self.state["block_reason"] = str(
                            self.state.get("s4_preflight_wait_reason")
                            or "等待 S4 下矿前置条件满足"
                        )
                        self._save()
                        await self._wait_for_observation()
                        continue
                    self.state.pop("s4_resource_block_reason", None)
                    step = preflight_step or choose_s4_resource_action(state, self.state)
                    if step is None:
                        return self._block(
                            "s4_resource_route_exhausted",
                            str(self.state.get("s4_resource_block_reason") or "当前观察下没有可执行的 S4 资源动作"),
                        )
                    step_index = None
                    method_key = s4_method_key(step, state, self.state)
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
                elif self.goal.stage == "S5":
                    collect = next((entry for entry in reversed(self.state.get("action_history", []))
                                    if entry.get("tool") == "collect_blaze_rods" and entry.get("receipt_confirmed")), {})
                    collect_id = collect.get("action_id")
                    if collect_id and collect_id != self.state.get("s5_blaze_approach_receipt"):
                        self.state["s5_blaze_approach_receipt"] = collect_id
                        self._late_action_recovery(collect, state)
                    step, step_index = choose_s5_action(state, self.state)
                    if step is None and self.state.get("s5_rebuild_pickaxe"):
                        self._save()
                        continue
                    step, step_index = prepare_late_action(step, step_index, state, self.state)
                    if step is None:
                        if self.state.get("late_game_wait_reason"):
                            self.state["status"] = "waiting"
                            self.state["block_reason"] = self.state["late_game_wait_reason"]
                            self._save()
                            await self._wait_for_observation()
                            continue
                        return self._block("s5_dependencies", str(self.state.get("late_game_block_reason") or "等待 S5 补给或可用路线"))
                    method_key = late_method_key("S5", step, state.get("position"))
                    if step.tool == "raid_fortress" and step.arguments.get("scout_only") and self._finite_position(state.get("position")):
                        step, method_key = self._fortress_scout_method(step, state, method_key)
                        if step.tool != "raid_fortress":
                            step_index = None
                    if step.tool == "collect_obsidian":
                        step, method_key = self._s5_obsidian_site(step, state, method_key)
                        if step.tool != "collect_obsidian" or step.arguments.get("water_only"):
                            step_index = None
                elif (self.goal.stage == "S6" and isinstance(self.state.get("stronghold_search"), dict)
                      and self.state["stronghold_search"].get("phase") != "frames_found"
                      and str(state.get("dimension") or "").removeprefix("minecraft:") == "overworld"):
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
                            return self._block(
                                "s6_stronghold_search_stopped",
                                str(search.get("stop_reason") or "本次要塞搜索没有可安全续跑的下探阶段；不会重投末影之眼"),
                            )
                    search_id = str(search.get("search_id") or "")
                    if not search_id:
                        return self._block("s6_stronghold_search_id_missing", "要塞搜索账本缺少 search_id；不会重投末影之眼")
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
                        return self._block("s6_stronghold_search_invalid_budget", "要塞搜索下探账本无效；不会重投末影之眼")
                    corridor = search.get("corridor")
                    if layers >= max_layers and not corridor:
                        return self._block("s6_stronghold_descent_budget", "要塞下探层数预算耗尽；没有观察到门框")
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
                elif self.goal.stage == "S6":
                    step, step_index = choose_s6_action(state, self.state, completed_events)
                    step, step_index = prepare_late_action(step, step_index, state, self.state)
                    if step is None:
                        if self.state.get("late_game_wait_reason"):
                            self.state["status"] = "waiting"
                            self.state["block_reason"] = self.state["late_game_wait_reason"]
                            self._save()
                            await self._wait_for_observation()
                            continue
                        return self._block("s6_dependencies", str(self.state.get("late_game_block_reason") or "等待 S6 补给或可用路线"))
                    method_key = late_method_key("S6", step, state.get("position"))
                else:
                    steps = self._method_steps()
                    step_index = int(self.state.get("method_index", 0))
                    while step_index < len(steps):
                        candidate = steps[step_index]
                        if candidate.verify.get("type") != "always":
                            verified, _ = self.verifier.check(candidate.verify, state)
                            if verified:
                                self.state["method_index"] = step_index + 1
                                self._save()
                                self.store.log_event(task_id, "method_step_reconciled", {"index": step_index, "tool": candidate.tool})
                                step_index += 1
                                continue
                        break
                    self.state["method_index"] = step_index
                    self._save()
                    if step_index >= len(steps):
                        if not self.state.get("replanned_after_method_exhaustion"):
                            self.state["method_index"] = 0
                            self.state["replanned_after_method_exhaustion"] = True
                            self.store.log_event(task_id, "method_replanned_from_observation", {"reason": reason})
                            self._save()
                            continue
                        return self._block("method_exhausted", f"方法已执行完，但目标条件仍不满足：{reason}")
                    step = steps[step_index]
                    method_key = f"{self.goal.method_id}:{step_index}"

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
                if monitor is not None and not admission_retry:
                    method_key = site_method(monitor, step, method_key, state)
                if not local_repair and not shelter_before_review and step.verify.get("site") != _S5_FLINT_SURFACE and step.verify.get("type") != FORTRESS_RECOVERY_SURVEY and (
                        self.decision_brain is not None or self.state.get("cognitive_signal")
                        or (self.interrupts_enabled and self.state.get("cognitive_failures"))
                        or self._method_failure_count(method_key) >= self.goal.budget.max_attempts_per_method):
                    selection = await self._select_strategy(step, method_key, step_index, state)
                    if selection is None:
                        if self.state.get("status") == "blocked":
                            return self._result(False, "blocked", self.state["detail"])
                        continue
                    step, method_key, step_index = selection
                if step.verify.get("site") != S5_FOOD_REARM:
                    step = batch_resource_step(self.goal.stage, step, state)
                if step.tool == "strip_mine" and str(state.get("dimension", "")).removeprefix("minecraft:") == "overworld":
                    mining = self._mining_threat_handoff(step, method_key, step_index, state)
                    if mining is None:
                        self.state.update(status="waiting", block_reason="暂停采矿，等待八格警戒区清空或安全反射接管")
                        self._save()
                        await self._wait_for_observation()
                        continue
                    step, method_key, step_index = mining
                outcome = await self._execute_step(step, method_key, step_index)
                if outcome == "preempted":
                    preemptions += 1
                    if step.tool == "fight_dragon" and self._record_dragon_damage(state):
                        preemptions = 0
                    if preemptions > MAX_PREEMPTIONS:
                        return self._block("preemption_budget", "安全抢占次数超出目标重评预算")
                    safe_state = await self._wait_after_safety()
                    if safe_state is None:
                        return self._result(False, "preempted", "等待 Bridge 安全动作完成与新观察")
                    pending = self.state.get("pending_action")
                    if isinstance(pending, dict) and pending.get("status") in {"preempted", "cancelled"}:
                        resolved = self._resolve_interrupted_action(
                            pending,
                            str(pending.get("status")),
                            safe_state,
                            dict(pending.get("result_data") or {}),
                        )
                        if not resolved:
                            return self._result(False, str(self.state.get("status") or "blocked"), str(self.state.get("block_reason") or "中断动作需要处理"))
                    verified_goal, _ = evaluate_condition(
                        self.goal.acceptance,
                        safe_state,
                        completed_events=self._completed_events(),
                        context=self._condition_context(safe_state),
                    )
                    if verified_goal and not (self.goal.stage == "S3" and self.state.get("s3_low_oxygen_relocation_required")):
                        return await self._complete("抢占后的新观察满足目标")
                    # 抢占不计方法失败和重试预算，重新读取依赖后再选择方法。
                    continue
                if self._stop_requested:
                    self.stop()
                    return self._result(False, "cancelled", "目标由用户停止")
                preemptions = 0
                if outcome == "waiting":
                    return self._result(False, "waiting", str(self.state.get("block_reason") or "等待新鲜观察"))
                if outcome == "unknown":
                    return self._result(False, "unknown", str(self.state.get("block_reason") or "动作结果未知，保留 action_id 等待对账"))
                if outcome == "failed":
                    return self._block(
                        "budget_method_attempts",
                        str(self.state.get("block_reason") or "目标方法失败次数达到上限"),
                    )
                if outcome in {"dead", "disconnected", "cancelled", "blocked", "failed"}:
                    return self._result(False, outcome, str(self.state.get("block_reason") or outcome))
        except asyncio.CancelledError:
            if self._stop_requested:
                self.stop()
                return self._result(False, "cancelled", "目标由用户停止")
            if self.state.get("status") in {"done", "paused_by_user", "cancelled", "blocked"}:
                # 完成播报/blocked 状态收尾期间的 Core shutdown 不应复活终态任务。
                self._save()
                raise
            recovery = self.state.setdefault("recovery", {})
            recovery["needs_reconcile"] = True
            recovery["reason"] = "core_restart"
            self.state["status"] = "recovering"
            self.state["block_reason"] = "Core 停止時保留目标，等待重连后对账"
            self._save()
            self.store.set_status(task_id, "disconnected")
            raise

    def _new_state(self) -> dict[str, Any]:
        now = time.time()
        return {
            "schema_version": GOAL_STATE_VERSION,
            "goal_id": self.goal.goal_id,
            "stage": self.goal.stage,
            "title": self.goal.title,
            "status": "active",
            "method_id": self.goal.method_id,
            "method_index": 0,
            "created_at": now,
            "deadline_at": now + self.goal.budget.max_elapsed_s,
            "budget": asdict(self.goal.budget),
            "counters": {
                "actions": 0,
                "attempts": {},
                "method_failures": {},
                "transport_recoveries": 0,
                "transport_recovery_action_ids": [],
                "recovery_budget_version": RECOVERY_BUDGET_VERSION,
                "admission_retries": {},
                "admission_rejections_total": {},
            },
            "pending_action": None,
            "recovery": {"reason": "", "needs_reconcile": False, "baseline_session_id": "", "baseline_revision": None},
            "s4_terminal_action_events": {},
            "night_required": False,
            "sleep_confirmed": False,
            "block_reason": "",
        }

    def _save(self, *, migrating_terminal_receipt: bool = False, task_status: str | None = None,
              action_outcome: tuple[str, dict] | None = None) -> None:
        if self.task_id is None:
            return
        persisted = self.store.load_goal_state(self.task_id)
        persisted_status = str((persisted or {}).get("status") or "")
        next_status = str(self.state.get("status") or "")
        explicit_resume = str((self.state.get("recovery") or {}).get("reason") or "") == "explicit_resume"
        migrated = migrating_terminal_receipt and persisted_status in {"blocked", "failed"} and next_status == "active"
        if persisted_status in GOAL_IMMUTABLE_STATES and next_status not in GOAL_IMMUTABLE_STATES:
            self.state = dict(persisted or self.state)
            return
        if (
            goal_state_blocks_automatic_transition(persisted_status)
            and next_status != persisted_status
            and (not explicit_resume or self._stop_requested)
            and not migrated
        ):
            # 保持用户暂停/blocked 作为当前状态，但仍持久化取消竞态产生的
            # pending receipt、结构化进度与恢复元数据。
            self.state["status"] = persisted_status
            if persisted is not None:
                self.state["block_reason"] = persisted.get("block_reason", self.state.get("block_reason", ""))
        self.state["updated_at"] = time.time()
        if action_outcome:
            self.store.save_goal_state(self.task_id, self.state, action_outcome=action_outcome,
                                       task_status=task_status if task_status == self.state["status"] else None)
        elif task_status is not None and task_status == self.state["status"]:
            self.store.save_goal_state(self.task_id, self.state, task_status=task_status)
        else:
            self.store.save_goal_state(self.task_id, self.state)

    def _mark_reconciliation_active(self) -> None:
        # 死亡前的回执可以完成对账，但只有新的存活动作或目标验收才结束死亡状态。
        if self.state.get("pending_respawn") is None and not goal_state_blocks_automatic_transition(self.state.get("status")):
            self.store.set_status(self.task_id, "active")

    def _saved_terminal_result(self) -> dict[str, Any] | None:
        status = self.state["status"]
        if not goal_state_blocks_automatic_transition(status):
            return None
        result_status = "cancelled" if status == "paused_by_user" else status
        detail = self.state.get("block_reason") or self.state.get("detail") or ""
        return self._result(status == "done", result_status, str(detail))

    def _result(self, ok: bool, status: str, detail: str) -> dict[str, Any]:
        return {
            "ok": ok,
            "status": status,
            "goal_id": self.goal.goal_id,
            "stage": self.goal.stage,
            "detail": detail,
            "method_index": int(self.state.get("method_index", 0)),
            "actions": int((self.state.get("counters") or {}).get("actions", 0)),
            "block_reason": self.state.get("block_reason", ""),
        }

    async def _finish_at_deadline(self) -> dict[str, Any]:
        if self.state.get("autonomy") and not self.state.get("pending_action"):
            world = dict(self.state_provider() or {})
            if self._state_usable(world)[0]:
                complete, detail = evaluate_condition(self.goal.acceptance, world,
                                                      completed_events=self._completed_events(),
                                                      context=self._condition_context(world))
                if complete and not (self.goal.stage == "S3" and self.state.get("s3_low_oxygen_relocation_required")):
                    self._record_observation(world)
                    return await self._complete(detail)
        return self._block_elapsed()

    def _block_elapsed(self) -> dict[str, Any]:
        if self.state.get("autonomy"):
            return self._block("budget_hard_limit", "已达到任务的绝对时限")
        if self.state["budget"].get("mode") == "adaptive":
            return self._block("budget_no_progress", f"连续 {self.state['budget']['max_elapsed_s']:g} 秒未取得新进展")
        return self._block("budget_elapsed", "目标执行时长预算耗尽")

    def _block(self, reason: str, detail: str) -> dict[str, Any]:
        if monitor := self.state.get("autonomy"):
            if reason == "budget_recovery_exhausted":
                monitor["review_reason"] = monitor["reason"] or "STAGNATION"
            monitor.update(phase="SUSPENDED", reason=reason)
        self.state["status"] = "blocked"
        self.state["block_reason"] = reason
        self.state["detail"] = detail
        self._save()
        if self.task_id is not None:
            self.store.set_status(self.task_id, "blocked")
            self.store.log_event(self.task_id, "goal_blocked", {"goal_id": self.goal.goal_id, "reason": reason, "detail": detail})
        return self._result(False, "blocked", detail)

    async def _handle_admission_rejection(
        self,
        pending: dict[str, Any],
        data: dict[str, Any],
        method_key: str,
        *,
        s6_admission_baseline: tuple[dict[str, Any], int] | None = None,
        strategy_selection: _StrategySelection | None = None,
    ) -> str | None:
        admission = data.get("admission")
        if not isinstance(admission, dict) or not (
            admission.get("started") is False
            and admission.get("retryable") is True
            and admission.get("reason") in {"stale_observation", "safety_active", "mining_hostiles"}
        ):
            return None

        baseline_session = str(pending.get("session_id") or "")
        safety, baseline_revision = _safety_rejection(pending, data)
        deferral = "mining_hostiles" if admission["reason"] == "mining_hostiles" else "safety_handoff"
        arguments = pending.get("arguments") or {}
        if (self.goal.stage == "S5" and pending.get("tool") == "raid_fortress"
                and arguments.get("scout_only") is True and not arguments.get("recovery_survey_only")
                and pending.get("receipt_confirmed") is True and admission.get("source") in (None, "bridge")
                and admission["reason"] in {"stale_observation", "safety_active"}):
            observed = _fresh_terminal_observation(pending, data) or {}
            threats = observed.get("nether_mining_hostiles")
            if (canonical_s5_portal_dimension(observed.get("dimension")) == "minecraft:the_nether"
                    and type(observed.get("revision")) is int and isinstance(threats, list) and threats):
                # 要塞侦察尚未开始。附近有真实威胁时，等 Bridge 交回安全的新观察。
                safety, baseline_revision, deferral = True, observed["revision"], "fortress_safety_wait"
        if baseline_revision is None:
            baseline_revision = self._maybe_int(pending.get("revision"))
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        retries = counters.setdefault("admission_retries", {})
        lifetime_rejections = counters.setdefault("admission_rejections_total", {})
        retry_count = int(retries.get(method_key, 0))
        if not safety:
            retry_count += 1
            retries[method_key] = retry_count
        lifetime_rejections[method_key] = int(lifetime_rejections.get(method_key, 0)) + 1
        pending["status"] = "rejected_before_start"
        for hold_key in ("mining_threat_hold", "s2_wool_threat_hold"):
            hold = self.state.get(hold_key) or {}
            if pending.get("action_id") and hold.get("retreat_action_id") == pending["action_id"]:
                hold.pop("retreat_action_id")
        if safety:
            pending["admission_deferral"] = deferral
        pending["result_data"] = data
        pending["resolved_at"] = time.time()
        history = self.state.setdefault("action_history", [])
        history.append(pending)
        del history[:-128]
        self.state["pending_action"] = None
        counters["actions"] = max(0, int(counters.get("actions", 0)) - 1)
        monitor = self.state.get("autonomy")
        if monitor and admission.get("source") == "core" and pending.get("receipt_confirmed") is False:
            # 本地拦截发生在 WebSocket 发送之前，保留未启动回执，但不占用传输次数。
            monitor["dispatches"] = max(0, monitor["dispatches"] - 1)
        if not safety and retry_count < MAX_ADMISSION_RETRIES:
            self._hold_strategy_admission(strategy_selection, pending, data)
            self._hold_fortress_admission(pending, data)
            survey_retry_revision = self._release_unstarted_fortress_survey(pending, data)
            if survey_retry_revision is not None:
                baseline_revision = survey_retry_revision - 1

        recovery = self.state.setdefault("recovery", {})
        recovery.update(
            {
                "needs_reconcile": False,
                "reason": deferral if safety else "stale_observation_admission",
                "baseline_session_id": baseline_session,
                "baseline_revision": baseline_revision,
            }
        )
        self.store.log_event(
            self.task_id,
            "action_rejected_before_start",
            {
                "action_id": pending.get("action_id"),
                "method_key": method_key,
                "retry": retry_count,
                "reason": deferral if safety else "stale_observation",
                "session_id": baseline_session,
                "revision": baseline_revision,
                **({"survey_retry_available": True} if pending.get("survey_reservation_released") else {}),
                **(pending.get("strategy_selection") or {}),
            },
        )
        if deferral == "fortress_safety_wait":
            self.state["s5_fortress_safety_wait"] = {
                "action_id": pending.get("action_id"), "method_key": method_key,
                "session_id": baseline_session, "revision": baseline_revision,
            }
            self.state.update(status="waiting", block_reason=FORTRESS_SAFETY_WAIT_REASON)
            self._save()
            return "retry"
        if (pending.get("blaze_followup_admission") and not safety and admission["reason"] == "stale_observation"
                and pending.get("receipt_confirmed") is True and admission.get("source") in (None, "bridge")):
            return self._hold_original_blaze_admission(pending, data)
        if not safety and retry_count >= MAX_ADMISSION_RETRIES:
            if (pending.get("expected_condition") or {}).get("wool_search_threat") and (
                hold := self.state.get("s2_wool_threat_hold")
            ):
                hold["admission_exhausted"] = True
                self.state.update(status="waiting", block_reason=S2_WOOL_THREAT_WAIT)
                self._save()
                return "retry"
            if monitor := self.state.get("autonomy"):
                local = not monitor["incident_open"] and monitor["local_recoveries"] < self.state["budget"]["max_local_recoveries"]
                monitor.update(reason="STALE_ADMISSION", incident_open=True,
                               resample_after={"session": baseline_session, "revision": baseline_revision, "local": local})
                if local:
                    monitor["local_recoveries"] += 1
                    monitor["phase"] = "RECOVERING"
                    retries[method_key] = 0
                else:
                    monitor.update(phase="STAGNATING", review_reason="STALE_ADMISSION")
                self._save()
                return "retry"
            self._block(
                "budget_admission_retries",
                f"方法 {method_key} 因 stale_observation 连续被 Bridge 拒绝 {retry_count} 次",
            )
            return "blocked"

        if (not safety and retry_count == 1 and s6_admission_baseline is not None
                and pending.get("receipt_confirmed") is True and admission.get("source") != "core"):
            replanned = await self._replan_s6_dragon_admission(pending, data, *s6_admission_baseline)
            if replanned is not None:
                return replanned

        current = dict(self.state_provider() or {})
        usable, reason = self._state_usable(
            current,
            after=(baseline_session, baseline_revision),
        )
        if not usable:
            self.state["status"] = "waiting"
            self.state["block_reason"] = f"动作未执行；等待新的 ready observation：{reason}"
            self._save()
            return "waiting"

        self.state["status"] = "active"
        self.state["block_reason"] = ""
        self._save()
        return "retry"

    def _hold_strategy_admission(self, selection: _StrategySelection | None, pending: dict, data: dict) -> None:
        admission = data["admission"]
        if (selection is None or selection.retry_of_action_id or pending.get("receipt_confirmed") is not True
                or admission.get("source") not in (None, "bridge") or admission["reason"] != "stale_observation"):
            return
        requested, expected = data.get("requested_revision"), data.get("expected_revision")
        observed = _fresh_terminal_observation(pending, data)
        if (type(requested) is not int or requested != pending["revision"] or type(expected) is not int
                or expected <= requested or observed is None or type(observed.get("revision")) is not int
                or observed["revision"] < expected or not self._strategy_admission_matches(selection, observed)):
            return
        # 仅保留本轮已付费的分岔选择；下一轮仍由普通规划、预算和 Bridge 准入决定。
        self._strategy_admission_retry = replace(selection, revision=observed["revision"],
                                                 retry_of_action_id=pending["action_id"])

    def _same_blaze_admission_context(self, world: dict, context: dict) -> bool:
        return (self._state_usable(world)[0] and diagnosis_ready(world, self.state)
                and fortress_survey_site(world) == context["site"]
                and world.get("inventory") == context["inventory"]
                and world["health"] >= context["health"]
                and (world.get("executor") or {}).get("epoch") == context["epoch"])

    def _hold_original_blaze_admission(self, pending: dict, data: dict) -> str:
        context = pending["blaze_followup_admission"]
        followup = self.state.get("cognitive_followup") or {}
        observed = _fresh_terminal_observation(pending, data) or {}
        requested, expected = data.get("requested_revision"), data.get("expected_revision")
        if followup.get("blaze_admission_retry_used"):
            self._block("budget_admission_retries", "原采棒动作重新准入仍被拒绝，保留目标等待现场变化")
            return "blocked"
        if (not followup or followup["action_id"] != pending["cognitive_followup"]["action_id"]
                or type(requested) is not int or requested != pending["revision"]
                or type(expected) is not int or expected <= requested
                or not self._same_blaze_admission_context(observed, context) or observed["revision"] < expected):
            self._block("blaze_admission_context_changed", "原采棒动作未启动，现场条件已变化")
            return "blocked"

        # 同一次已验证走位只给原动作一次技术重验。每次真实派发仍计入总上限。
        followup["blaze_admission_retry_used"] = True
        self.state["s5_original_blaze_admission_retry"] = {
            **context, "health": observed["health"], "revision": observed["revision"],
            "recovery_action_id": followup["action_id"], "candidate": followup["candidate"],
            "method_key": pending["method_key"],
            "expires_at": min(time.time() + MAX_READY_WAIT_S, followup["verified_at"] + FOLLOWUP_TTL_S,
                              self.state["deadline_at"], absolute_deadline(self.state)),
        }
        self.state.update(status="waiting", block_reason="等待当前安全脚位的新观察，重新准入原采棒动作")
        self._save()
        return "retry"

    def _retry_original_blaze_admission(self, world: dict) -> tuple[StepSpec, str] | None:
        retry = self.state.pop("s5_original_blaze_admission_retry")
        followup = self.state.get("cognitive_followup") or {}
        monitor = self.state["autonomy"]
        if self._stop_requested:
            self.stop()
            return None
        if (max(monitor["dispatches"], self.state["counters"]["actions"]) >= self.state["budget"]["hard_actions"]
                or time.time() >= absolute_deadline(self.state)):
            self._block("budget_hard_limit", "达到任务硬上限")
            return None
        if (followup.get("action_id") != retry["recovery_action_id"] or followup.get("candidate") != retry["candidate"]
                or time.time() >= retry["expires_at"]
                or not self._same_blaze_admission_context(world, retry) or world["revision"] < retry["revision"]):
            self._block("blaze_admission_context_changed", "原采棒动作未启动，现场条件已变化或重验已过期")
            return None
        return StepSpec(**retry["step"]), retry["method_key"]

    def _release_unstarted_fortress_survey(self, pending: dict, data: dict) -> int | None:
        reserved = pending.get("fortress_survey_reservation")
        admission = data["admission"]
        if (not reserved or pending.get("receipt_confirmed") is not True
                or admission.get("source") not in (None, "bridge") or admission["started"] is not False
                or admission["reason"] != "stale_observation"):
            return None
        observed = _fresh_terminal_observation(pending, data) or {}
        if fortress_survey_site(observed) != reserved or not diagnosis_ready(observed, self.state):
            return None
        surveyed = self.state.get("s5_recovery_survey_sites") or []
        if reserved not in surveyed:
            return None
        surveyed.remove(reserved)
        surveyed[:0] = pending.get("fortress_survey_trimmed", [])
        pending["survey_reservation_released"] = True
        probe = pending.get("cognitive_probe") or {}
        attempt = (self.state.get("cognitive_checkpoint") or {}).get("diagnosis_attempt") or {}
        epoch = (observed.get("executor") or {}).get("epoch")
        if (probe and attempt.get("candidate") == "survey_routes" and not attempt.get("survey_retry_used")
                and all(probe.get(key) == attempt.get(key) for key in ("method_key", "event_key", "request_id"))
                and type(epoch) is int and type(observed.get("revision")) is int and isinstance(observed.get("inventory"), dict)):
            # Bridge 还未执行选中的补查。保留原决策，仅允许在同一安全上下文再准入一次。
            attempt["survey_admission_retry"] = {
                "action_id": pending["action_id"], "site": reserved, "revision": observed["revision"],
                "epoch": epoch, "inventory": dict(observed["inventory"]), "health": observed["health"],
            }
            return observed["revision"]
        return None

    def _hold_fortress_admission(self, pending: dict, data: dict) -> None:
        tag = pending.get("cognitive_recovery") or {}
        facts = tag.get("facts") or {}
        monitor = self.state.get("autonomy") or {}
        admission = data["admission"]
        if (pending.get("receipt_confirmed") is not True or admission.get("source") not in (None, "bridge")
                or admission["reason"] != "stale_observation" or admission["started"] is not False
                or pending.get("budget_phase") != "ESCALATING" or monitor.get("phase") != "ESCALATING"
                or not tag.get("original_step") or "selection_inventory" not in tag or "survey_receipt" not in facts):
            return
        observed = _fresh_terminal_observation(pending, data) or {}
        foot = (facts.get("observations") or {}).get("nether_footing")
        if (foot is None or fortress_survey_site(observed) != [pending["session_id"], *foot]
                or observed.get("inventory") != tag["selection_inventory"]):
            return
        # 准入拒绝没有执行动作。保留这次已经记账的升级，下一份可用观察仍需核验原候选。
        self.state["cognitive_admission_retry"] = {
            "action_id": pending["action_id"], "session_id": pending["session_id"], "revision": observed["revision"],
            "foot": list(foot), "event_key": tag["event_key"], "method_key": pending["method_key"],
            "escalations": monitor["escalations"], "progress": monitor["verified_progress"],
            "expires_at": min(time.time() + MAX_READY_WAIT_S, self.state["deadline_at"], absolute_deadline(self.state)),
            "tool": pending["tool"], "arguments": pending["arguments"], "verify": pending["expected_condition"],
        }

    def _retry_fortress_admission(self, world: dict) -> tuple[StepSpec, str] | None:
        retry = self.state.pop("cognitive_admission_retry", None)
        if not retry:
            return None
        checkpoint = self.state.get("cognitive_checkpoint") or {}
        facts = checkpoint.get("facts") or {}
        monitor = self.state["autonomy"]
        budget = self.state["budget"]
        step = None
        matching = (checkpoint.get("event_key") == retry["event_key"] and checkpoint.get("original_goal") == self.goal.goal_id
                    and monitor["phase"] == "ESCALATING" and monitor["escalations"] == retry["escalations"]
                    and monitor["verified_progress"] == retry["progress"] and not monitor.get("review_reason")
                    and max(monitor["dispatches"], self.state["counters"]["actions"]) < budget["hard_actions"]
                    and time.time() < min(retry["expires_at"], self.state["deadline_at"], absolute_deadline(self.state))
                    and self._state_usable(world)[0] and diagnosis_ready(world, self.state)
                    and fortress_survey_site(world) == [retry["session_id"], *retry["foot"]]
                    and type(world.get("revision")) is int and world["revision"] >= retry["revision"]
                    and world.get("inventory") == checkpoint.get("selection_inventory")
                    and self._method_failure_count(retry["method_key"]) < budget["max_attempts_per_method"])
        if matching:
            original = StepSpec(**checkpoint["original_step"])
            plan = interrupt_plan(self.goal.stage, world, {**self.state, "cognitive_signal": facts["interrupt"]},
                                  original, checkpoint["original_method"])
            if plan and plan.key == retry["event_key"]:
                choice = plan.options.get(checkpoint.get("candidate"))
                if choice is not None:
                    effective = batch_resource_step(self.goal.stage, choice, world)
                    if (effective.tool == retry["tool"] and effective.arguments == retry["arguments"]
                            and effective.verify == retry["verify"]):
                        step = choice
        payload = {**self._cognitive_payload(checkpoint.get("fault"), retry["event_key"], facts,
                                             request_id=checkpoint.get("request_id")),
                   "action_id": retry["action_id"], "revision": world.get("revision"), "session_id": world.get("session_id")}
        if step is None:
            self.store.log_event(self.task_id, "cognitive_recovery_invalidated", {**payload, "reason": "admission_context_changed"})
            return None
        self.store.log_event(self.task_id, "cognitive_recovery_admission_retried", {**payload, "candidate": checkpoint["candidate"]})
        return step, retry["method_key"]

    async def _replan_s6_dragon_admission(
        self, pending: dict, data: dict, before: dict, reflex_generation: int,
    ) -> str | None:
        task_id = self.task_id
        session = pending.get("session_id")
        footing = before.get("end_footing")
        epoch = (before.get("executor") or {}).get("epoch")
        requested = data.get("requested_revision")
        rejected_at = data.get("expected_revision")
        receipt = data.get("observation")
        if (task_id is None or not session or type(epoch) is not int or not isinstance(footing, dict)
                or any(type(footing.get(axis)) is not int for axis in "xyz")
                or type(requested) is not int or requested != pending.get("revision")
                or type(rejected_at) is not int or rejected_at <= requested or not isinstance(receipt, dict)):
            return None
        receipt_revision = receipt.get("revision")
        if type(receipt_revision) is not int or receipt_revision <= rejected_at:
            return None
        dragon_health = (before.get("end_dragon") or {}).get("health")
        health = before.get("health")
        if (not isinstance(health, (int, float)) or not 10 < health <= 20
                or not isinstance(dragon_health, (int, float)) or not math.isfinite(dragon_health) or dragon_health <= 0):
            return None

        def same_safe_footing(world: dict) -> bool:
            hp = world.get("health")
            return (world.get("session_id") == session
                    and str(world.get("dimension") or "").removeprefix("minecraft:") == "the_end"
                    and self._state_usable(world)[0] and (world.get("executor") or {}).get("epoch") == epoch
                    and world.get("end_footing") == footing and world.get("on_fire") is False
                    and isinstance(hp, (int, float)) and health <= hp <= 20 and not _danger_now(world)
                    and (world.get("end_dragon") or {}).get("health") == dragon_health
                    and world.get("inventory") == before.get("inventory") and world.get("food") == before.get("food"))

        if not same_safe_footing(before) or not same_safe_footing(receipt):
            return None
        deadline = time.monotonic() + min(
            S6_ADMISSION_OBSERVATION_WAIT_S, max(0.0, absolute_deadline(self.state) - time.time())
        )
        saved = False
        while (time.monotonic() < deadline and self.task_id == task_id and not self._stop_requested
                and self._s6_reflex_generation == reflex_generation and not self.state.get("pending_respawn")
                and not self.state.get("pending_action") and not goal_state_blocks_automatic_transition(self.state["status"])):
            if self._observation_event is not None:
                self._observation_event.clear()
            current = dict(self.state_provider() or {})
            revision = current.get("revision")
            if not same_safe_footing(current) or type(revision) is not int:
                return None
            if revision >= receipt_revision:
                break
            if not saved:
                self._save()
                saved = True
            await self._wait_for_observation(timeout=deadline - time.monotonic())
        else:
            return None
        if current["health"] < receipt["health"] or self._decision_after or self.state.get("cognitive_signal"):
            return None
        budget = self.state["budget"]
        monitor = self.state.get("autonomy") or {}
        action_limit = (self.state.get("progress_watchdog") or {}).get("action_limit", budget["max_actions"])
        if (time.time() >= min(self.state["deadline_at"], absolute_deadline(self.state))
                or self.state["counters"]["actions"] >= action_limit
                or monitor and (monitor.get("phase") != "PROGRESSING" or monitor.get("review_reason")
                                or monitor.get("resample_after") or self.state["counters"]["actions"] >= monitor["window_end"])
                or choose_supply_opportunity("S6", current, self.state)):
            return None
        step, index = choose_s6_action(current, self.state, self._completed_events())
        step, index = prepare_late_action(step, index, current, self.state)
        if step is None or step.tool != "fight_dragon" or late_method_key("S6", step, current["position"]) != pending["method_key"]:
            return None
        pending["admission_replan"] = {
            "receipt_revision": receipt_revision, "revision": revision, "executor_epoch": epoch, "end_footing": dict(footing),
        }
        # 重用同一派发入口、硬预算和新 action_id。未启动的回执不能减少真实派发次数。
        return await self._execute_step(step, pending["method_key"], index)

    def _restore_admission_streaks(self) -> None:
        # 老存档把安全让行记进了连续拒绝。只撤销可核实的那几次，保留累计尝试和真正的 stale。
        retries = self.state["counters"]["admission_retries"]
        remaining = {method: count for method, count in retries.items() if isinstance(count, int) and count > 0}
        for entry in reversed(self.state.get("action_history") or []):
            if not remaining:
                break
            method = entry.get("method_key")
            if method not in remaining:
                continue
            if entry.get("status") != "rejected_before_start":
                remaining.pop(method)
                continue
            if entry.get("admission_deferral"):
                continue
            data = entry.get("result_data") or {}
            admission = data.get("admission") or {}
            if admission.get("started") is False and admission.get("reason") == "stale_observation" and _safety_rejection(entry, data)[0]:
                retries[method] -= 1
                entry["admission_deferral"] = "safety_handoff"
            remaining[method] -= 1
            if not remaining[method]:
                remaining.pop(method)

    def _reset_admission_retry_streak(self, method_key: str) -> None:
        """已收到非 stale 的 Bridge 回执后，清除此方法连续准入拒绝数。"""
        counters = self.state.setdefault("counters", {})
        retries = counters.setdefault("admission_retries", {})
        if int(retries.get(method_key, 0)):
            retries[method_key] = 0

    async def _complete(self, detail: str) -> dict[str, Any]:
        persisted = self.store.load_goal_state(self.task_id) if self.task_id is not None else None
        persisted_status = str((persisted or {}).get("status") or "")
        if persisted_status == "done":
            self.state = dict(persisted or self.state)
            return self._result(True, "done", str(self.state.get("detail") or detail))
        if persisted_status in {"paused_by_user", "cancelled"}:
            self.state = dict(persisted or self.state)
            return self._result(False, "cancelled", str(self.state.get("block_reason") or "目标由用户停止"))
        self.state["status"] = "done"
        if monitor := self.state.get("autonomy"):
            monitor.update(phase="COMPLETED", reason="accepted")
        self.state["block_reason"] = ""
        self.state["detail"] = detail
        self.state["pending_action"] = None
        assert self.task_id is not None
        self.state["updated_at"] = time.time()
        self.store.complete_goal(self.task_id, self.state)
        self.store.log_event(self.task_id, "goal_done", {"goal_id": self.goal.goal_id, "evidence": self.state.get("last_observation", {})})
        if self.announce is not None:
            await self.announce(f"目标「{self.goal.title}」已由当前观察验收完成。")
        return self._result(True, "done", detail)

    def _method_steps(self) -> tuple[StepSpec, ...]:
        from voxkin.agent.goals import method_for_goal

        return method_for_goal(self.goal).steps

    def _s4_action_event_seen(self, pending: dict[str, Any], event: str) -> bool:
        action_id = str(pending.get("action_id") or "")
        if not action_id:
            return False
        receipts = self.state.setdefault("s4_terminal_action_events", {})
        if not isinstance(receipts, dict):
            receipts = {}
            self.state["s4_terminal_action_events"] = receipts
        return event in (receipts.get(action_id) or [])

    def _mark_s4_action_event(self, pending: dict[str, Any], event: str) -> None:
        action_id = str(pending.get("action_id") or "")
        if not action_id:
            return
        receipts = self.state.setdefault("s4_terminal_action_events", {})
        if not isinstance(receipts, dict):
            receipts = {}
            self.state["s4_terminal_action_events"] = receipts
        events = receipts.setdefault(action_id, [])
        if event not in events:
            events.append(event)

    def _s4_fresh_terminal_observation(
        self,
        pending: dict[str, Any],
        status: str,
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        for observation in (state, data.get("observation")):
            if isinstance(observation, dict) and _fresh_terminal_state(pending, status, observation):
                return observation
        return None

    def _verify_pending_method_condition(
        self,
        condition: dict[str, Any],
        state: dict[str, Any],
        pending: dict[str, Any],
        status: str,
        data: dict[str, Any],
    ) -> tuple[bool, str]:
        if condition.get("site") in {S4_SURFACE_SUPPLY_EXIT, S4_SURFACE_SUPPLY_ASCENT}:
            observation = _fresh_terminal_observation(pending, data) or {}
            access = observation.get("surface_access") or {}
            safe_footing = dry_overworld_surface(observation) or (condition["site"] == S4_SURFACE_SUPPLY_ASCENT
                and access.get("covered_footing") is True and not access.get("in_water"))
            if (status != "succeeded" or pending.get("receipt_confirmed") is not True
                    or not _fresh_terminal_state(pending, status, state) or not safe_footing
                    or dimension_id(observation.get("dimension")) != "minecraft:overworld"
                    or observation.get("overworld_search_hostiles") != []):
                return False, "返程后尚未确认计划高度上的安全干地"
            return self.verifier.check(condition, observation, data)
        if condition.get("site") == _S5_FLINT_SURFACE and condition.get("leg") != "gravel":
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
                if (not self._finite_position(feet) or not self._finite_position(landed)
                        or any(math.floor(float(feet[a])) != math.floor(float(landed[a])) for a in "xz")
                        or abs(float(feet["y"]) - float(landed["y"])) > 1
                        or not self._finite_number(extent) or float(extent) < 8
                        or access.get("connected_land") is not True):
                    return False, "短台阶后还没有确认通向新干地的实际落脚"
            if condition.get("type") in {"min_height", "position"}:
                return self._verify_method_condition(condition, observation)
        if condition.get("type") == COGNITIVE_OBSERVATION:
            observation = _fresh_terminal_observation(pending, data)
            measured = (status == "succeeded" and pending.get("receipt_confirmed") is True and observation is not None
                        and self._state_usable(observation)[0])
            return measured, "已收到 Bridge 同会话的新鲜观察" if measured else "缺少 Bridge 同会话的新鲜观察"
        if condition.get("type") == FORTRESS_RECOVERY_SURVEY:
            measured = status == "succeeded" and fortress_recovery_survey_verified(condition, pending, data)
            return measured, "已确认当前脚位的要塞观察" if measured else "原地侦察缺少同一脚位的新鲜干地回执"
        if condition.get("type") == "cognitive_fortress_move":
            reached = (status == "succeeded" and _fresh_terminal_state(pending, status, state)
                       and fortress_move_verified(pending, data))
            return reached, "已实际抵达选中的要塞干地" if reached else "缺少更新后的要塞落脚点或未到达所选走廊"
        if (self._method_stage, condition.get("type")) in {
            ("S4", "s4_water_bypass"), ("S4", "s4_ledge_bypass"),
            ("S5", "s5_shaft_displacement"), ("S5", "s5_nether_portal_detour"), ("S5", "s5_nether_short_retreat"),
        }:
            observation = _fresh_terminal_observation(pending, data)
            origin = pending.get("baseline_position")
            end = (observation or {}).get("position")
            if (not self._finite_position(origin) or not self._finite_position(end)
                    or pending.get("receipt_confirmed") is not True or not _fresh_terminal_state(pending, status, state)):
                return False, "改道缺少新鲜位置回执"
            distance = math.hypot(end["x"] - origin["x"], end["z"] - origin["z"])
            if condition.get("type") in {"s5_nether_portal_detour", "s5_nether_short_retreat"} and canonical_s5_portal_dimension(observation.get("dimension")) != "minecraft:the_nether":
                return False, "返门改道后未观察到角色仍在下界"
            if condition.get("type") == "s5_nether_short_retreat":
                arrived = observation.get("nether_footing")
                if (not isinstance(arrived, dict) or any(type(arrived.get(a)) is not int for a in "xyz")
                        or any(arrived[a] != math.floor(end[a]) for a in "xz")
                        or arrived["y"] not in {math.floor(end["y"]), math.ceil(end["y"])}):
                    return False, "未确认短撤后已踩到安全干地"
                moved = any(arrived[a] != math.floor(origin[a]) for a in "xz")
                return status == "succeeded" and moved, "已短撤到新的干地" if moved else "短撤后仍在原格"
            if self._method_stage == "S4":
                hazard = condition.get("hazard") or {}
                if (not self._finite_position(hazard) or math.hypot(end["x"] - hazard["x"], end["z"] - hazard["z"]) < 7
                        or (observation.get("surface_access") or {}).get("in_water")):
                    return False, "尚未在离进水点足够远的干地确认新矿道"
            if condition.get("site") == _S5_GRAVEL_RECOVERY:
                access = observation.get("surface_access") or {}
                if (str(observation.get("dimension")).removeprefix("minecraft:") != "overworld"
                        or access.get("covered_footing") is not True or access.get("in_water")):
                    return False, "横移后缺少有顶干地回执"
                target = condition.get("gravel_target")
                if (self._finite_position(target)
                        and math.hypot(end["x"] - target["x"] - 0.5, end["z"] - target["z"] - 0.5) > 1.5):
                    return False, "实际横移后尚未到已观察的砂砾旁"
            minimum = condition.get("min_distance", 4) if condition.get("site") == _S5_GRAVEL_RECOVERY else 4
            return status == "succeeded" and distance >= minimum, f"已观察到水平位移 {distance:.1f} 格"
        if condition.get("type") in {"surface_ascent_relocation", "cognitive_relocation", "autonomy_relocation"} or (self._method_stage, condition.get("type")) in {
            ("S3", "s3_mining_relocation"), ("S3", "s3_wood_relocation"), ("S2", "s2_wool_relocation"), ("S2", "s3_wood_relocation"),
            ("S4", "s3_wood_relocation"), ("S5", "s3_wood_relocation"), ("S6", "s3_wood_relocation"),
            ("S2", "s2_threat_relocation"), ("S4", "s4_water_relocation"), ("S4", "s4_surface_relocation"), ("S4", "s4_threat_relocation"),
            ("S4", "s4_iron_relocation"),
            ("S5", "s5_obsidian_relocation"), ("S5", "s5_portal_relocation"),
            ("S5", "late_threat_relocation"), ("S6", "late_threat_relocation"),
            ("S5", "late_material_relocation"), ("S6", "late_material_relocation"),
        }:
            observation = _fresh_terminal_observation(pending, data)
            if status != "succeeded" or pending.get("receipt_confirmed") is not True or observation is None or not _fresh_terminal_state(pending, status, state):
                return False, "换矿区缺少成功回执及同 session 新鲜观察"
            if (condition.get("site") in {SURFACE_IRON_RELOCATION, S5_DRY_SURFACE_RETREAT, S5_WOOD_NEW_GROUND, S5_FOOD_REARM}
                    and not dry_overworld_surface(observation)):
                return False, "未在主世界确认新的露天干地落点"
            if condition.get("site") == S4_SURFACE_WOOD_RELOCATION and not dry_overworld_surface(observation):
                return False, "未在主世界确认新的露天找木落脚点"
            if condition.get("mining_threat") and observation.get("overworld_mining_hostiles") != []:
                return False, "撤离后还未确认采矿警戒区清空"
            if condition.get("wool_search_threat") and observation.get("overworld_search_hostiles") != []:
                return False, "撤离后还未确认找羊警戒区清空"
            if condition.get("site") == S5_FURNACE_RETREAT:
                access = observation.get("surface_access") or {}
                if (dimension_id(observation.get("dimension")) != "minecraft:overworld"
                        or observation.get("overworld_search_hostiles") != [] or access.get("in_water")
                        or not (access.get("covered_footing") or access.get("dry_footing"))):
                    return False, "撤离后还未确认主世界干地及开炉警戒区清空"
            if condition.get("site") == "s5_supply_ascent_detour":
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
                avoid = (pending.get("arguments") or {}).get("avoid_positions") or []
                if distance < float(condition.get("min_distance", 16)) or baseline_error > 3 or endpoint_error > 3:
                    return False, "换矿区实际位置或位移未达要求"
                if any(math.hypot(actual["x"] - p["x"], actual["z"] - p["z"]) < 8 for p in avoid):
                    return False, "换矿区仍在已尝试区域"
            except (TypeError, ValueError, KeyError):
                return False, "换矿区坐标无效"
            if condition.get("site") == S5_FOOD_REARM and condition.get("wood_worksite"):
                target = (pending.get("arguments") or {}).get("toward")
                if (not self._finite_position(target)
                        or math.hypot(origin["x"] - target["x"], origin["z"] - target["z"])
                        - math.hypot(actual["x"] - target["x"], actual["z"] - target["z"]) < 12):
                    return False, "尚未实走到更靠近已知木材的干地"
            return True, "已在新鲜观察中确认换矿区"
        if self._method_stage == "S4" and condition.get("type") == "s4_depth_reached":
            if status not in {"succeeded", "blocked", "failed"}:
                return False, f"S4 下探只接受 confirmed terminal receipt，当前状态={status}"
            observation = self._s4_fresh_terminal_observation(pending, status, state, data)
            if observation is None:
                return False, "等待同一 Bridge session 中 revision 前进后的 S4 下探观察"
            return verify_s4_depth_reached(condition, observation)
        return self._verify_method_condition(condition, state)

    def _s5_portal_result(
        self,
        pending: dict[str, Any],
        status: str,
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
        if status != "succeeded" or pending.get("receipt_confirmed") is not True:
            return None, None, "nether_travel 缺少 succeeded 状态或明确动作回执"
        admission = data.get("admission")
        if not isinstance(admission, dict):
            admission = pending.get("admission")
        if isinstance(admission, dict) and admission.get("started") is False:
            return None, None, "动作在 Bridge admission 阶段未启动，不能保存 portal transition"
        observation = _fresh_terminal_observation(pending, data)
        if observation is None:
            return None, None, "nether_travel 回执缺少同 session 的 fresh observation"
        transition = normalize_s5_portal_transition(data.get("portal_transition"))
        if transition is None:
            return None, None, "portal_transition 缺少原版维度的实测源门或抵达锚点"
        expected_dimension = canonical_s5_portal_dimension(
            (pending.get("expected_condition") or {}).get("value")
        )
        target_dimension = transition["target"]["dimension"]
        source_dimension = transition["source"]["dimension"]
        if expected_dimension not in {"minecraft:overworld", "minecraft:the_nether"}:
            return None, None, "nether_travel 的验收条件不是精确原版维度"
        if target_dimension != expected_dimension or source_dimension == target_dimension:
            return None, None, "portal_transition 的来源/抵达维度与目标维度不吻合"
        observation_session = str(observation.get("session_id") or "")
        state_session = str(state.get("session_id") or "")
        baseline_session = str(pending.get("session_id") or "")
        observation_revision = self._maybe_int(observation.get("revision"))
        state_revision = self._maybe_int(state.get("revision"))
        baseline_revision = self._maybe_int(pending.get("revision"))
        if (
            not baseline_session
            or observation_session != baseline_session
            or observation_revision is None
            or baseline_revision is None
            or observation_revision <= baseline_revision
        ):
            return None, None, "portal transition receipt 与当前 session/revision 不匹配"
        if state_session == baseline_session:
            if state_revision is None or state_revision < observation_revision:
                return None, None, "portal transition 当前 observation 早于 terminal observation"
        else:
            usable, reason = self._state_usable(state)
            if not usable:
                return None, None, f"重连后的 portal observation 不可用：{reason}"
        if (
            canonical_s5_portal_dimension(observation.get("dimension")) != target_dimension
            or canonical_s5_portal_dimension(state.get("dimension")) != target_dimension
        ):
            return None, None, "portal transition 抵达维度与当前 fresh observation 不匹配"
        position = observation.get("position")
        if not isinstance(position, dict):
            return None, None, "portal transition observation 缺少抵达坐标"
        for axis in "xyz":
            coordinate = position.get(axis)
            if isinstance(coordinate, bool):
                return None, None, "portal transition observation 坐标无效"
            try:
                numeric = float(coordinate)
            except (TypeError, ValueError, OverflowError):
                return None, None, "portal transition observation 坐标无效"
            if not math.isfinite(numeric):
                return None, None, "portal transition observation 坐标无效"
            try:
                target_coordinate = int(transition["target"]["position"][axis])
            except (TypeError, ValueError, OverflowError):
                return None, None, "portal transition 抵达锚点坐标无效"
            if math.floor(numeric) != target_coordinate:
                return None, None, "portal transition 抵达锚点与 fresh observation 坐标不匹配"
        if canonical_s5_portal_dimension(state.get("dimension")) != expected_dimension:
            return None, None, "当前观察未满足过门目标维度"
        return transition, observation, "fresh portal transition 已由同 session terminal receipt 验证"

    def _record_s5_portal_transition(
        self,
        pending: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        if self.goal.stage != "S5" or pending.get("tool") != "nether_travel":
            return
        state = dict(self.state_provider() or {})
        transition, observation, _reason = self._s5_portal_result(
            pending, str(pending.get("status") or ""), state, data
        )
        if transition is None or observation is None:
            return
        revision = self._maybe_int(observation.get("revision"))
        if revision is None:
            return
        self.state["s5_portal_checkpoint"] = {
            "schema_version": 1,
            "transition": transition,
            "receipt": {
                "action_id": str(pending.get("action_id") or ""),
                "session_id": str(observation.get("session_id") or ""),
                "revision": revision,
            },
        }
        self.state.pop("s5_prior_portal_hint", None)
        self.state.pop("s5_fortress_footsteps", None)
        self.state.pop("s5_return_origins", None)

    def _restore_s5_portal_hint(self, task_id: int, state: dict[str, Any]) -> None:
        recorded = self.store.latest_s5_portal_checkpoint(task_id)
        if recorded is None:
            return
        previous_task, checkpoint = recorded
        transition = s5_portal_hint({"s5_portal_checkpoint": checkpoint}, state)
        if transition is None:
            return
        dimension = canonical_s5_portal_dimension(state.get("dimension"))
        anchor = next(side["position"] for side in transition.values() if side["dimension"] == dimension)
        distance = math.hypot(*(state["position"][axis] - anchor[axis] for axis in "xz"))
        if distance > 512:
            return
        self.state["s5_portal_checkpoint"] = checkpoint
        self.state["s5_prior_portal_hint"] = True
        self.store.log_event(task_id, "goal_prior_portal_hint", {"source_task_id": previous_task, "distance": round(distance, 1)})

    def _restore_s5_food_wood_worksite(self, task_id: int) -> None:
        succeeded = set()
        trunks = {}
        for event in reversed(self.store.events(task_id, limit=128)):
            entry = event["payload"]
            action = entry.get("action_id")
            if not action:
                continue
            if (event["kind"] == "goal_action_finished" and entry.get("tool") == "mine_collect"
                    and entry.get("status") == "succeeded"):
                succeeded.add(action)
            elif event["kind"] == "goal_action_progress" and action in succeeded:
                trunk = (entry.get("data") or {}).get("surface_trunk")
                if self._finite_position(trunk):
                    trunks.setdefault(action, trunk)
            elif event["kind"] == "goal_action_started" and action in trunks:
                if str(entry.get("method_key") or "").startswith(f"s5:{S5_FOOD_REARM}:wood:"):
                    self.state["s5_food_wood_worksite"] = {"position": trunks[action], "action_id": action}
                    return

    async def _wait_for_s4_depth_observation(
        self,
        pending: dict[str, Any],
        status: str,
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        observation = self._s4_fresh_terminal_observation(pending, status, state, data)
        if observation is not None:
            return observation
        baseline_session = str(pending.get("session_id") or "")
        baseline_revision = self._maybe_int(pending.get("revision"))
        if not baseline_session or baseline_revision is None:
            return None
        latest = await self._wait_for_usable_state(after=(baseline_session, baseline_revision))
        if latest is None:
            return None
        return self._s4_fresh_terminal_observation(pending, status, latest, data)

    def _defer_s4_depth_action(self, pending: dict[str, Any]) -> None:
        self.state["pending_action"] = pending
        self.state["status"] = "waiting"
        self.state["block_reason"] = "等待同一 Bridge session 中 revision 前进后的 S4 下探观察"
        self.state.setdefault("recovery", {}).update(
            {"needs_reconcile": True, "reason": "await_s4_terminal_observation"}
        )
        self._save()
        if self.task_id is not None:
            self._mark_reconciliation_active()

    def _record_s4_action_outcomes(
        self,
        pending: dict[str, Any],
        status: str,
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        if self._method_stage != "S4" or not str(pending.get("action_id") or ""):
            return
        pending = {**pending, "result_data": data}
        observation = self._s4_fresh_terminal_observation(pending, status, state, data)
        if observation is None:
            return
        recorders = (
            ("diamond_search", record_s4_diamond_outcome),
            ("wood_search", record_s4_wood_search_outcome),
            ("descent", record_s4_descent_success),
            ("horizontal_fallback", record_s4_horizontal_fallback_success),
        )
        for event, recorder in recorders:
            if self._s4_action_event_seen(pending, event):
                continue
            if recorder(self.state, pending, observation, status):
                self._mark_s4_action_event(pending, event)

    def _record_s4_safe_stop(
        self,
        pending: dict[str, Any],
        status: str,
        data: dict[str, Any],
    ) -> tuple[bool, bool]:
        if self._method_stage != "S4":
            return False, False
        if self._s4_action_event_seen(pending, "safe_stop"):
            return True, False
        if (not mark_s4_known_no_safe_stair(self.state, pending, status, data)
                and not self._recover_s4_surface_fallback(
                    {**pending, "status": status}, self.state_provider() or {})):
            return False, False
        self._mark_s4_action_event(pending, "safe_stop")
        return True, True

    def _completed_events(self) -> set[str]:
        assert self.task_id is not None
        return self.store.completed_goal_events(self.task_id)

    def _condition_context(self, state: dict[str, Any]) -> dict[str, Any]:
        day = _is_day(state)
        if day is False:
            self.state["night_required"] = True
        return {
            "night_required": bool(self.state.get("night_required")),
            "sleep_confirmed": bool(self.state.get("sleep_confirmed")),
            "guarded_night_confirmed": bool(self.state.get("guarded_night_confirmed")),
        }

    def _record_dragon_damage(self, before: dict) -> bool:
        history = self.state.get("action_history") or []
        if self.goal.stage != "S6" or not history:
            return False
        action = history[-1]
        after = (action.get("result_data") or {}).get("observation") or {}
        if (action.get("tool") != "fight_dragon" or action.get("status") != "preempted"
                or action.get("receipt_confirmed") is not True or not before.get("session_id")
                or before.get("session_id") != after.get("session_id") or not after.get("alive")
                or any(str(s.get("dimension")).removeprefix("minecraft:") != "the_end" for s in (before, after))):
            return False
        initial = (before.get("end_dragon") or {}).get("health")
        final = (after.get("end_dragon") or {}).get("health")
        if not self._finite_number(initial) or not self._finite_number(final):
            return False
        lowest = min(float(initial), self.state.get("s6_lowest_dragon_health", float(initial)))
        self.state["s6_lowest_dragon_health"] = min(lowest, float(final)) if final > 0 else lowest
        return 0 < final <= lowest - 1

    def _late_action_recovery(self, action: dict, current: dict) -> str:
        if (self.goal.stage == "S6" and action.get("tool") == "return_home" and action.get("receipt_confirmed") is True
                and action.get("status") in {"failed", "partial", "blocked"} and self.task_id is not None):
            terminal = action.get("terminal_observation") or (action.get("result_data") or {}).get("observation") or {}
            recovered = self.state.get("s6_return_recovery_ids") or []
            action_id = action.get("action_id")
            if (action_id and action_id not in recovered and len(recovered) < 2
                    and all(s.get("ready") and s.get("alive") and s.get("session_id")
                            and str(s.get("dimension")).removeprefix("minecraft:") == "the_end" for s in (current, terminal))
                    and "ender_dragon_killed" in self._completed_events()):
                self.state["s6_return_recovery_ids"] = [*recovered, action_id]
                return "dragon_killed_return_still_in_end"
        if (self.goal.stage == "S5" and action.get("tool") == "nether_travel"
                and action.get("status") == "preempted" and action.get("receipt_confirmed") is True):
            data = action.get("result_data") or {}
            terminal = _fresh_terminal_observation(action, data) or {}
            mode = (action.get("arguments") or {}).get("mode")
            origin = {"enter": "minecraft:overworld", "exit": "minecraft:the_nether"}.get(mode)
            transition = data.get("portal_transition")
            stopped_at_source = transition is None or (isinstance(transition, dict)
                                                       and "target" in transition and transition["target"] is None)
            if (origin and data.get("preempt_cause") == "safety_priority" and stopped_at_source
                    and (data.get("safety_interruption") or {}).get("safety_action_id")
                    and terminal.get("alive") and current.get("alive") and current.get("session_id") == terminal.get("session_id")
                    and canonical_s5_portal_dimension(terminal.get("dimension")) == origin
                    and canonical_s5_portal_dimension(current.get("dimension")) == origin):
                return "resume_nether_portal_approach"
        if (self.goal.stage == "S5" and action.get("tool") == "collect_blaze_rods"
                and action.get("receipt_confirmed") is True and action.get("status") in {"partial", "failed", "blocked"}
                and str(current.get("dimension")).removeprefix("minecraft:") == "the_nether" and current.get("alive")):
            data = action.get("result_data") or {}
            if (data.get("reason") == "fortress_approach_required"
                    or "动作超时" in str(action.get("result_detail") or "") or
                    (data.get("blaze_evidence") == [] and isinstance(data.get("patrol"), dict)
                     and type(data.get("missing")) is int and data["missing"] > 0)):
                self.state["s5_fortress_approach_required"] = True
                return "fortress_approach_required"
        if (self.goal.stage == "S5" and action.get("tool") == "make_nether_portal"
                and action.get("receipt_confirmed") is True and action.get("status") in {"preempted", "failed", "blocked"}
                and str(current.get("dimension")).removeprefix("minecraft:") == "overworld" and current.get("alive")):
            site = (action.get("result_data") or {}).get("portal_site") or {}
            origin = site.get("origin") if isinstance(site, dict) else None
            if (isinstance(origin, dict) and all(type(origin.get(axis)) is int for axis in "xyz")
                    and site.get("axis") in ("x", "z") and site.get("dimension") == "minecraft:overworld"):
                self.state["s5_portal_site"] = {"origin": dict(origin), "axis": site["axis"], "dimension": site["dimension"]}
                return "resume_observed_nether_portal_site"
            if action.get("status") in {"failed", "blocked"} and not site:
                search = (action.get("result_data") or {}).get("portal_search") or {}
                stop = search.get("position") if search.get("outcome") == "no_site_before_build" else None
                if not search and action.get("action_id") and str(action.get("result_detail") or "").endswith("附近没有足够大的空地放下下界门框"):
                    # 旧桥接首次选址失败发生在放置前。双门或续建指令不能据此推断未施工。
                    receipt = next((a for a in reversed(self.state.get("action_history", []))
                                    if a.get("action_id") == action["action_id"] and a.get("tool") == "make_nether_portal"
                                    and a.get("receipt_confirmed") is True), {})
                    if receipt.get("arguments") == {}:
                        stop = (receipt.get("terminal_observation") or {}).get("position")
                if self._finite_position(stop):
                    avoided = self.state.setdefault("s5_portal_search_stops", [])
                    if stop not in avoided:
                        avoided.append(dict(stop))
                        del avoided[:-24]
                    return "move_from_unsuitable_portal_site"
        if self._portal_preflight_stopped(action) or self._portal_insertion_reconciled(action, current):
            return "portal_room_approach"
        if self.goal.stage != "S6" or action.get("tool") != "fight_dragon" or action.get("receipt_confirmed") is not True:
            return ""
        dragon = current.get("end_dragon") or {}
        living_dragon = (
            self._finite_position(dragon.get("position")) and self._finite_number(dragon.get("health")) and float(dragon["health"]) > 0
            or dragon.get("source") == "dragon_boss_bar" and self._finite_number(dragon.get("health_fraction"))
            and 0 < float(dragon["health_fraction"]) <= 1
        )
        if not (current.get("ready") and current.get("alive") and str(current.get("dimension")).removeprefix("minecraft:") == "the_end" and living_dragon):
            return ""
        if action.get("status") == "preempted":
            return "dragon_alive_after_safety"
        damage = (action.get("result_data") or {}).get("dragon_progress") or {}
        if (action.get("status") == "partial" and self._finite_number(damage.get("started_health"))
                and self._finite_number(damage.get("remaining_health")) and self._finite_number(dragon.get("health"))
                and 0 < dragon["health"] <= damage["remaining_health"] <= damage["started_health"] - 1):
            return "dragon_damage_observed"
        progress = (action.get("result_data") or {}).get("crystal_progress") or {}
        if (action.get("status") == "partial" and type(progress.get("broken")) is int and 1 <= progress["broken"] <= 10
                and type(progress.get("remaining_visible")) is int and 1 <= progress["remaining_visible"] <= 10 - progress["broken"]):
            return "crystal_progress_observed"
        return ""

    def _recover_dragon_combat_window(self, action: dict, current: dict, recovery: str) -> str:
        terminal = confirmed_dragon_combat_window(action)
        if terminal is None:
            return recovery
        dragon = terminal["end_dragon"]
        current_dragon = (current.get("end_dragon") or {}).get("entity_id")
        if (terminal["session_id"] != current.get("session_id") or dimension_id(current.get("dimension")) != "minecraft:the_end"
                or current.get("alive") is not True or (type(current_dragon) is int and current_dragon != dragon["entity_id"])):
            return ""
        previous = self.state.get("s6_dragon_window") or {}
        health = dragon["health"]
        same_dragon = (previous.get("session_id") == terminal["session_id"]
                       and previous.get("entity_id") == dragon["entity_id"])
        if recovery == "dragon_damage_observed":
            if not previous:
                return recovery
            if not same_dragon or current_dragon != dragon["entity_id"]:
                return ""
            if health < previous["health"]:
                self.state.pop("s6_dragon_window")
                return recovery
            if previous["used"]:
                previous.update(waiting=False, exhausted=True)
                self._record_observation(current, save=False)
                return "dragon_window_no_progress"
            return recovery
        evidence = action["result_data"]["dragon_window"]
        if recovery or evidence["started_health"] != health:
            return recovery
        # 先把已确认终态的物资与位置入账，再等待或结束本地续战。
        latest = current if type(current.get("revision")) is int and current["revision"] >= terminal["revision"] else terminal
        self._record_observation(latest, save=False)
        if previous and (not same_dragon or previous["used"]):
            previous.update(waiting=False, exhausted=True)
            return "dragon_window_no_progress"

        phase = dragon["phase"]
        self.state["s6_dragon_window"] = {
            "action_id": action["action_id"], "session_id": terminal["session_id"], "entity_id": dragon["entity_id"],
            "revision": terminal["revision"], "health": health, "phase": phase, "footing": terminal["end_footing"],
            "saw_flight": phase not in range(5, 8), "waiting": True, "used": False,
            "expires_at": min(time.time() + evidence["duration_s"], self.state["deadline_at"], absolute_deadline(self.state)),
        }
        return "dragon_window_waiting"

    def _new_safe_dragon_opportunity(self, world: dict, window: dict) -> bool:
        dragon = world.get("end_dragon") or {}
        phase = dragon.get("phase")
        footing = world.get("end_footing")
        position = world.get("position") or {}
        if (time.time() >= min(window["expires_at"], absolute_deadline(self.state))
                or world.get("session_id") != window["session_id"]
                or dimension_id(world.get("dimension")) != "minecraft:the_end"
                or dragon.get("entity_id") != window["entity_id"] or type(phase) is not int or not 0 <= phase <= 8
                or type(world.get("revision")) is not int or world["revision"] <= window["revision"]
                or not self._state_usable(world)[0] or world.get("on_fire") is not False
                or world.get("end_dragon_hazard") is not False or _danger_now(world)
                or not self._finite_number(world.get("health")) or not 18 <= world["health"] <= 20
                or not self._finite_number(dragon.get("health")) or not 0 < dragon["health"] <= window["health"]
                or not isinstance(footing, dict) or any(type(footing.get(axis)) is not int for axis in "xyz")
                or not self._finite_position(position) or any(footing[axis] != math.floor(position[axis]) for axis in "xz")
                or abs(footing["y"] - position["y"]) >= 1 or not self._finite_position(dragon.get("position"))):
            return False

        perched = phase in range(5, 8)
        if not perched and not window["saw_flight"]:
            window["saw_flight"] = True
            self._save()
        moved = footing != window["footing"]
        inventory = world.get("inventory") or {}
        arrows = inventory.get("arrow", 0)
        ranged = arrows > 0 and any(inventory.get(item, 0) > 0 for item in ("bow", "crossbow"))
        distance = math.dist([position[axis] for axis in "xyz"], [dragon["position"][axis] for axis in "xyz"])
        if ranged and not perched:
            return 5 < distance <= 34 and (moved or phase != window["phase"])
        sword = any(str(item).endswith("_sword") and count > 0 for item, count in inventory.items())
        return (sword and perched and distance <= 16 and (moved or window["saw_flight"])
                and (not ranged or arrows < 4))

    def _portal_insertion_reconciled(self, action: dict, current: dict) -> bool:
        if (self.goal.stage != "S6" or action.get("tool") != "activate_end_portal"
                or action.get("status") != "preempted" or action.get("receipt_confirmed") is not True
                or not self._s6_is_overworld(current.get("dimension")) or not current.get("ready")
                or not current.get("alive") or not current.get("session_id")):
            return False
        search = self.state.get("stronghold_search") or {}
        frames = (current.get("end_portal_room") or {}).get("frames") or []
        if search.get("phase") != "frames_found" or len(frames) != 12 or not all(
            self._finite_position(f) and isinstance(f.get("filled"), bool) for f in frames
        ):
            return False
        positions = {tuple(f[a] for a in "xyz") for f in frames}
        x0, y0, z0 = min(f["x"] for f in frames), frames[0]["y"], min(f["z"] for f in frames)
        ring = {(x0 + i, y0, z0 + j) for i in range(5) for j in range(5)
                if (i in (0, 4)) != (j in (0, 4))}
        previous = (search.get("scan") or {}).get("frames") or []
        return (positions == ring and any(self._finite_position(f) and tuple(f[a] for a in "xyz") in ring for f in previous)
                and inventory_count(current.get("inventory") or {}, "ender_eye") >= sum(not f["filled"] for f in frames))

    def _portal_preflight_stopped(self, action: dict) -> bool:
        if (self.goal.stage != "S6" or action.get("tool") != "activate_end_portal"
                or action.get("status") != "partial" or action.get("receipt_confirmed") is not True
                or (self.state.get("stronghold_search") or {}).get("phase") != "frames_found"):
            return False
        result = action.get("result_data") or {}
        search = self.state["stronghold_search"]
        frames = (search.get("scan") or {}).get("frames") or []
        position = (result.get("observation") or {}).get("position") or search.get("position")
        if not self._finite_position(position) or not frames or not all(self._finite_position(frame) for frame in frames):
            return False
        coords = tuple(float(position[a]) for a in "xyz")
        if min(math.dist(coords, tuple(float(frame[a]) for a in "xyz")) for frame in frames) <= 8:
            return False
        if result.get("portal_phase") == "before_insertion":
            return True
        # 旧版本只在检查房间、尚未插眼时发出这一条完整终态。
        match = re.fullmatch(r"只找到 (\d+) 个末地门框架，还差 (\d+) 个，可能还没走到要塞的传送门房间",
                             str(action.get("result_detail") or ""))
        return bool(match and 0 < int(match[1]) < 12 and int(match[1]) + int(match[2]) == 12)

    def _migrate_known_s3_stripmine_terminal(self, unresolved: dict[str, Any]) -> bool:
        """只迁移旧 S3 计划中有明确终态账本记录的铁矿挖掘失败。"""
        if self.goal.stage != "S3":
            return False
        if unresolved.get("tool") != "strip_mine" or unresolved.get("status") not in {"blocked", "failed"}:
            return False
        action_id = str(unresolved.get("action_id") or "")
        if not action_id:
            return False
        history = self.state.get("action_history") or []
        terminal = next(
            (
                item
                for item in reversed(history)
                if isinstance(item, dict)
                and str(item.get("action_id") or "") == action_id
                and item.get("tool") == "strip_mine"
                and item.get("status") in {"blocked", "failed"}
                and item.get("method_id") == "plan:s3"
                and item.get("method_key") == "plan:s3:0"
                and item.get("step_index") == 0
                and (item.get("arguments") or {}).get("target") in {"iron_ore", "deepslate_iron_ore"}
            ),
            None,
        )
        if terminal is None:
            return False

        terminal_data = terminal.get("result_data") if isinstance(terminal.get("result_data"), dict) else {}
        unresolved_data = unresolved.get("result_data") if isinstance(unresolved.get("result_data"), dict) else {}
        for result_data in (terminal_data, unresolved_data):
            admission = result_data.get("admission")
            if isinstance(admission, dict) and admission.get("started") is False:
                return False
        terminal_observation = terminal_data.get("observation")
        if not isinstance(terminal_observation, dict):
            terminal_observation = terminal.get("terminal_observation")
        if not isinstance(terminal_observation, dict):
            return False
        receipt_confirmed = False
        for record in (terminal, unresolved):
            if "receipt_confirmed" in record:
                if record.get("receipt_confirmed") is not True:
                    return False
                receipt_confirmed = True
        if not receipt_confirmed:
            progress = terminal.get("progress")
            if not isinstance(progress, list) or not any(
                isinstance(entry, dict)
                and entry.get("phase") == "running"
                and entry.get("session_id")
                and entry.get("state_revision") is not None
                for entry in progress
            ):
                return False
        if isinstance(terminal_data.get("observation"), dict):
            terminal["terminal_observation"] = terminal_data["observation"]
        terminal["receipt_confirmed"] = True
        terminal["migrated_terminal_receipt"] = True
        terminal.setdefault(
            "result_detail",
            str(terminal_data.get("detail") or unresolved.get("result_detail") or unresolved.get("reason") or "旧 S3 挖矿动作已有终态失败记录"),
        )
        self.state.pop("unresolved_action", None)
        self.state["pending_action"] = None
        self.state["method_id"] = self.goal.method_id
        self.state["method_index"] = 0
        self.state["status"] = "active"
        self.state["block_reason"] = ""
        self.state["s3_ore_no_progress"] = 0
        self.state.pop("s3_resource_block_reason", None)
        self.state.setdefault("recovery", {}).update(
            {
                "needs_reconcile": False,
                "reason": "known_terminal_s3_stripmine_replanned_from_fresh_observation",
                "terminal_action_id": action_id,
                "terminal_status": terminal.get("status"),
                "terminal_detail": terminal.get("result_detail", ""),
            }
        )
        self.state.setdefault("migrated_terminal_actions", []).append(action_id)
        self._save(migrating_terminal_receipt=True)
        if self.task_id is not None and self.state["status"] == "active":
            self._mark_reconciliation_active()
            self.store.log_event(
                self.task_id,
                "known_terminal_s3_stripmine_migrated",
                {"action_id": action_id, "status": terminal.get("status"), "detail": terminal.get("result_detail", "")},
            )
        return True

    def _record_s3_ore_outcome(
        self,
        pending: dict[str, Any],
        status: str,
        current: dict[str, Any],
        detail: str = "",
    ) -> None:
        if self.goal.stage != "S3" or pending.get("tool") != "mine_collect":
            return
        block = (pending.get("arguments") or {}).get("block")
        if block not in {"iron_ore", "deepslate_iron_ore"}:
            return
        inventory = current.get("inventory") or {}
        observed = inventory_count(inventory, "raw_iron")
        baseline = int(pending.get("baseline_raw_iron", 0))
        if observed > baseline:
            self.state["s3_ore_no_progress"] = 0
            self.state.pop("s3_resource_block_reason", None)
            self.state.pop("last_s3_mining_failure", None)
        else:
            self.state["s3_ore_no_progress"] = int(self.state.get("s3_ore_no_progress", 0)) + 1
        self.state["s3_last_ore_outcome"] = {
            "action_id": pending.get("action_id"),
            "status": status,
            "baseline_raw_iron": baseline,
            "observed_raw_iron": observed,
            "detail": detail,
            "position": current.get("position"),
        }

    def _record_known_terminal_failure(
        self,
        pending: dict[str, Any],
        status: str,
        current: dict[str, Any],
        data: dict[str, Any],
        detail: str,
    ) -> None:
        item = {
            **pending,
            "status": status,
            "receipt_confirmed": bool(pending.get("receipt_confirmed")),
            "result_detail": detail,
            "result_data": data,
            "terminal_observation": data.get("observation") if isinstance(data.get("observation"), dict) else current,
            "resolved_at": time.time(),
        }
        history = self.state.setdefault("action_history", [])
        history.append(item)
        del history[:-128]
        if self.goal.stage == "S5":
            record_obsidian_trip(self.state, item, data)
            if item.get("tool") == "raid_fortress":
                record_fortress_routes(self.state, item, data)
        if self.task_id is not None and (self.interrupts_enabled or item.get("cognitive_recovery")):
            failure = terminal_failure(self.goal.stage, item)
            if failure:
                failures = self.state.setdefault("cognitive_failures", [])
                if not any(f["action_id"] == failure["action_id"] for f in failures):
                    failures.append(failure)
                    del failures[:-12]
                if not item.get("cognitive_recovery"):
                    self.store.record_experience(self.task_id, failure["action_id"], "failure", EXPERIENCE_VERSION,
                                                 failure["context"], failure["tool"], failure, EXPERIENCE_TTL_S)
            remember_outcome(self.store, self.task_id, item, data, success=False)
            if item.get("cognitive_recovery"):
                self.request_cognitive_interrupt(item["cognitive_recovery"]["facts"]["interrupt"])
        if item.get("cognitive_probe"):
            self._record_diagnosis_observation(item, data, verified=False)
        record_original_attempt(self.store, self.task_id, self.state, item, data)
        record_action_progress(self.state, item, data, item["resolved_at"])
        self._record_s3_ore_outcome(pending, status, current, detail)
        if (self.goal.stage == "S3" and str(pending.get("method_key") or "").startswith("s3:ore_return_surface:")
                and pending.get("receipt_confirmed") is True):
            self.state["s3_relocation_surface_return_used"] = True
        wood = (pending.get("expected_condition") or {}).get("type") == "s3_wood_relocation"
        if (pending.get("tool") == "explore_mining_site"
                and (pending.get("expected_condition") or {}).get("type") not in {"autonomy_relocation", "cognitive_relocation"}
                and (self.goal.stage == "S3" or (self._method_stage == "S4" and wood))):
            if not wood:
                self.state["s3_relocation_failed"] = True
            attempted = (data.get("relocation") or {}).get("attempted_positions") or data.get("attempted_positions") or []
            ledger = self.state.setdefault("s3_wood_avoid_positions" if wood else "s3_ore_avoid_positions", [])
            for position in attempted:
                if isinstance(position, dict) and all(isinstance(position.get(a), (int, float)) and math.isfinite(position[a]) for a in "xyz"):
                    ledger.append({a: float(position[a]) for a in "xyz"})
            del ledger[:-128]
        self._record_s4_action_outcomes(pending, status, current, data)

    def _replan_known_action_failure(
        self,
        pending: dict[str, Any],
        status: str,
        current: dict[str, Any],
        data: dict[str, Any],
        detail: str,
    ) -> bool:
        self._record_known_terminal_failure(pending, status, current, data, detail)
        self.state["pending_action"] = None
        self._mark_attempt(str(pending.get("method_key") or pending.get("tool") or "unknown"), pending=pending)
        self.state.setdefault("recovery", {}).update({"needs_reconcile": False, "reason": "known_terminal_failure_replanned"})
        self.state["status"] = "active"
        self.state["block_reason"] = ""
        self._save()
        if self.task_id is not None:
            self._mark_reconciliation_active()
            self.store.log_event(
                self.task_id,
                "goal_action_terminal_failure_replanned",
                {"action_id": pending.get("action_id"), "tool": pending.get("tool"), "status": status, "detail": detail[:240]},
            )
        return True

    def _record_observation(self, state: dict[str, Any], *, save: bool = True) -> None:
        self._cached_state = dict(state)
        observe_progress(self.state, state, time.time())
        self.state["last_observation"] = {
            key: state.get(key)
            for key in ("session_id", "revision", "ready", "alive", "health", "food", "dimension", "position", "inventory", "armor_slots", "is_day", "shelter", "nearby_beds", "executor")
            if key in state
        }
        recovery = self.state.setdefault("recovery", {})
        recovery["needs_reconcile"] = False
        recovery["reason"] = ""
        if save:
            self._save()

    def _state_usable(self, state: dict[str, Any], *, after: tuple[str, int | None] | None = None) -> tuple[bool, str]:
        if not state:
            return False, "缺少世界观察"
        strict = self.require_protocol or "session_id" in state or "ready" in state
        if strict and safety_holds_executor(state):
            return False, "等待本地安全反射确认脱险并交还执行权"
        if strict and state.get("ready") is not True:
            return False, "Bridge 尚未 ready"
        if state.get("alive") is not True:
            return False, "角色未确认存活"
        try:
            health = float(state.get("health"))
        except (TypeError, ValueError):
            return False, "血量观察无效"
        if not math.isfinite(health) or health <= 0:
            return False, "角色血量无效"
        position = state.get("position") or {}
        try:
            valid_position = all(math.isfinite(float(position[axis])) for axis in "xyz")
        except (KeyError, TypeError, ValueError):
            valid_position = False
        if strict and not valid_position:
            return False, "位置观察无效"
        executor = state.get("executor") or {}
        if strict and executor.get("safety_active") is not False:
            return False, "Bridge 安全执行器仍在工作"
        if strict and "active_action_id" not in executor:
            return False, "Bridge 未报告 active_action_id"
        if strict and executor.get("active_action_id"):
            return False, "Bridge 仍有动作在执行"
        if strict:
            try:
                revision = int(state.get("revision"))
            except (TypeError, ValueError):
                return False, "缺少单调状态 revision"
            if not str(state.get("session_id") or ""):
                return False, "缺少 Bridge session_id"
            death = self.state.get("pending_respawn") or {}
            death_revision = self._maybe_int(death.get("revision"))
            if state.get("session_id") == death.get("session_id") and death_revision is not None and revision <= death_revision:
                return False, "等待死亡事件后的存活观察"
            if after is not None:
                previous_session, previous_revision = after
                current_session = str(state.get("session_id") or "")
                if previous_session and current_session == previous_session and previous_revision is not None and revision <= previous_revision:
                    return False, "等待 revision 前进后的观察"
        if self.state_age_provider is not None:
            age = self.state_age_provider()
            if age is None or not math.isfinite(float(age)) or float(age) > 15.0:
                return False, "世界观察已过期"
        return True, "ready"

    def _fresh_reconciliation_observation(
        self, pending: dict[str, Any], state: dict[str, Any]
    ) -> tuple[bool, str]:
        fresh, reason = self._observation_after_pending_action(pending, state)
        if not fresh:
            return False, reason
        return self._state_usable(state)

    def _terminal_reconciliation_requires_fresh_observation(
        self,
        pending: dict[str, Any],
        state: dict[str, Any],
        result_data: dict[str, Any],
    ) -> bool:
        admission = result_data.get("admission") if isinstance(result_data, dict) else None
        if (
            isinstance(admission, dict)
            and admission.get("started") is False
            and admission.get("retryable") is True
            and admission.get("reason") in {"stale_observation", "safety_active", "mining_hostiles"}
        ):
            return False
        if self.require_protocol:
            return True
        # 保留非协议调用方的旧终态回执兼容路径；RunManager 始终启用协议校验。
        recovery = self.state.get("recovery") or {}
        last_observation = self.state.get("last_observation") or {}
        receipt_observation = result_data.get("observation") if isinstance(result_data, dict) else None
        sources = (pending, state, recovery, last_observation, receipt_observation)
        return any(
            isinstance(source, dict)
            and (
                bool(str(source.get("session_id") or ""))
                or source.get("revision") is not None
                or source.get("ready") is not None
            )
            for source in sources
        )

    def _fresh_terminal_receipt_observation(
        self,
        pending: dict[str, Any],
        result_data: dict[str, Any],
        current: dict[str, Any],
        *,
        status: str,
    ) -> tuple[bool, str]:
        terminal = result_data.get("observation") if isinstance(result_data, dict) else None
        if not isinstance(terminal, dict):
            return self._fresh_terminal_receipt_without_observation(
                pending, current, status=status, receipt_session=None
            )
        fresh, reason = self._observation_after_pending_action(pending, terminal)
        if not fresh:
            return False, f"终态 observation 无效：{reason}"
        terminal_executor = terminal.get("executor")
        if not isinstance(terminal_executor, dict) or "active_action_id" not in terminal_executor:
            return False, "终态 observation 缺少 executor.active_action_id"
        if str(terminal_executor.get("active_action_id") or "") == str(pending.get("action_id") or ""):
            terminal_session = str(terminal.get("session_id") or "")
            terminal_revision = self._maybe_int(terminal.get("revision"))
            if terminal_session and terminal_revision is not None:
                pending["terminal_receipt_baseline"] = {
                    "session_id": terminal_session,
                    "revision": terminal_revision,
                }
            return self._fresh_terminal_receipt_without_observation(
                pending,
                current,
                status=status,
                receipt_session=terminal_session or None,
            )

        usable, reason = self._state_usable(current)
        if not usable:
            terminal_session = str(terminal.get("session_id") or "")
            terminal_revision = self._maybe_int(terminal.get("revision"))
            if terminal_session and terminal_revision is not None:
                pending["terminal_receipt_baseline"] = {
                    "session_id": terminal_session,
                    "revision": terminal_revision,
                }
            return False, reason
        fresh, reason = self._observation_after_pending_action(pending, current)
        if not fresh:
            return False, f"当前 observation 无效：{reason}"
        terminal_session = str(terminal.get("session_id") or "")
        terminal_revision = self._maybe_int(terminal.get("revision"))
        current_session = str(current.get("session_id") or "")
        current_revision = self._maybe_int(current.get("revision"))
        if not terminal_session or terminal_revision is None or not current_session or current_revision is None:
            return False, "当前或终态 observation 缺少 session_id/revision"
        if current_session == terminal_session and current_revision < terminal_revision:
            pending["terminal_receipt_baseline"] = {
                "session_id": terminal_session,
                "revision": terminal_revision,
            }
            return False, "当前 observation 早于 Bridge terminal receipt 的终态 observation"
        if current_session != terminal_session:
            dispatch_baseline = self._dispatch_action_baseline(pending)
            dispatch_session = dispatch_baseline[0] if dispatch_baseline is not None else ""
            if terminal_session != dispatch_session:
                if current_session == dispatch_session:
                    return False, "当前 observation 仍是原动作 session；终态 receipt observation 属于其他 session"
                return False, "当前 session 与终态 receipt 不一致，且 receipt 不属于原动作 session"
        return True, "ready"

    def _fresh_terminal_receipt_without_observation(
        self,
        pending: dict[str, Any],
        current: dict[str, Any],
        *,
        status: str,
        receipt_session: str | None,
    ) -> tuple[bool, str]:
        fresh, reason = self._observation_after_pending_action(pending, current)
        if not fresh:
            return False, f"当前 observation 无效：{reason}"
        usable, reason = self._state_usable(current)
        if not usable:
            return False, reason

        baseline = pending.get("terminal_receipt_baseline")
        current_session = str(current.get("session_id") or "")
        dispatch_baseline = self._dispatch_action_baseline(pending)
        dispatch_session = dispatch_baseline[0] if dispatch_baseline is not None else ""
        if status in {"dead", "disconnected"} and current_session and current_session != dispatch_session:
            if receipt_session and receipt_session not in {dispatch_session, current_session}:
                return False, "dead/disconnected receipt 与当前 session 都不同于原动作 session"
            return True, "新 Bridge session 的 ready/alive/idle observation 已越过 dead/disconnected 回执"
        if not isinstance(baseline, dict):
            baseline_session = current_session
            baseline_revision = self._maybe_int(current.get("revision"))
            if baseline_session and baseline_revision is not None:
                pending["terminal_receipt_baseline"] = {
                    "session_id": baseline_session,
                    "revision": baseline_revision,
                }
            return False, "終态回执没有 observation；等待回执之后的新 revision 或新 session"

        baseline_session = str(baseline.get("session_id") or "")
        baseline_revision = self._maybe_int(baseline.get("revision"))
        current_revision = self._maybe_int(current.get("revision"))
        if not current_session or current_revision is None:
            return False, "当前 observation 缺少 session_id/revision"
        if current_session != baseline_session and baseline_session != dispatch_session:
            return False, "当前 session 与回执基线不一致，且回执 session 不属于原动作 session"
        if current_session == baseline_session and (
            baseline_revision is None or current_revision <= baseline_revision
        ):
            return False, "等待 Bridge terminal receipt 之后的 revision 前进"
        return True, "ready"

    def _pending_reconciliation_baseline(
        self, pending: dict[str, Any]
    ) -> tuple[str, int | None] | None:
        receipt_baseline = pending.get("terminal_receipt_baseline")
        if isinstance(receipt_baseline, dict):
            session_id = str(receipt_baseline.get("session_id") or "")
            revision = self._maybe_int(receipt_baseline.get("revision"))
            if session_id and revision is not None:
                return session_id, revision

        return self._dispatch_action_baseline(pending)

    def _dispatch_action_baseline(
        self, pending: dict[str, Any]
    ) -> tuple[str, int | None] | None:
        recovery = self.state.get("recovery") or {}
        last_observation = self.state.get("last_observation") or {}
        session_id = str(
            pending.get("session_id")
            or recovery.get("baseline_session_id")
            or last_observation.get("session_id")
            or ""
        )
        revision = self._maybe_int(pending.get("revision"))
        if revision is None:
            revision = self._maybe_int(recovery.get("baseline_revision"))
        if revision is None:
            revision = self._maybe_int(last_observation.get("revision"))
        if not session_id or revision is None:
            return None
        return session_id, revision

    def _observation_after_pending_action(
        self, pending: dict[str, Any], state: dict[str, Any]
    ) -> tuple[bool, str]:
        baseline = self._dispatch_action_baseline(pending)
        if baseline is None:
            return False, "原动作缺少 session_id/revision 基线，无法证明当前观察新鲜"
        baseline_session, baseline_revision = baseline
        observed_session = str(state.get("session_id") or "")
        observed_revision = self._maybe_int(state.get("revision"))
        if not observed_session or observed_revision is None:
            return False, "observation 缺少 session_id/revision，无法证明相对原动作的新鲜度"
        if observed_session == baseline_session and observed_revision <= baseline_revision:
            return False, "等待原 session revision 前进后的观察"
        return True, "ready"

    async def _wait_for_observation(self, *, timeout: float | None = None) -> None:
        # 正式 Bridge 推送时唤醒。独立调用者只提供快照时仍按原间隔轮询。
        if self._observation_event is None:
            await asyncio.sleep(0.5 if timeout is None else min(0.25, max(0.0, timeout)))
            return
        if timeout is None:
            timeout = float(self.state["deadline_at"]) - time.time()
        try:
            await asyncio.wait_for(self._observation_event.wait(), min(5.0, max(0.0, timeout)))
        except asyncio.TimeoutError:
            pass

    async def _wait_for_usable_state(self, *, after: tuple[str, int | None] | None = None) -> dict[str, Any] | None:
        wait_s = MAX_READY_WAIT_S
        adaptive_wait = (self.state.get("budget") or {}).get("mode") == "adaptive" and not self.state.get("pending_action")
        fortress_wait = bool(self.state.get("s5_fortress_safety_wait"))
        dragon_window = self.state.get("s6_dragon_window") or {}
        if self._stop_requested:
            return None
        if dragon_window.get("exhausted"):
            self._block("dragon_window_no_progress", "同一条龙在续战窗口未出现更低血线，保留原目标")
            return None
        dragon_wait = dragon_window.get("waiting") is True
        if dragon_wait:
            wait_s = max(0.0, dragon_window["expires_at"] - time.time())
        if adaptive_wait or fortress_wait or dragon_wait:
            wait_s = min(wait_s, max(0.0, absolute_deadline(self.state) - time.time()))
        original_retry = self.state.get("s5_original_blaze_admission_retry")
        if original_retry:
            wait_s = min(wait_s, max(0.0, original_retry["expires_at"] - time.time()))
        deadline = time.monotonic() + wait_s
        latest: dict[str, Any] = {}
        while time.monotonic() < deadline:
            if self._stop_requested:
                return None
            if self._observation_event is not None:
                self._observation_event.clear()
            latest = dict(self.state_provider() or {})
            usable, reason = self._state_usable(latest, after=after)
            if usable and fortress_safety_wait_ready(latest, self.state):
                if not dragon_wait or self._new_safe_dragon_opportunity(latest, dragon_window):
                    return latest
                entity = (latest.get("end_dragon") or {}).get("entity_id")
                if (latest.get("session_id") != dragon_window["session_id"]
                        or type(entity) is int and entity != dragon_window["entity_id"]):
                    self._block("dragon_window_context_changed", "末地会话或末影龙已变化，结束原战斗续接")
                    return None
            if latest.get("alive") is False:
                self.state.setdefault("pending_respawn", {key: latest.get(key) for key in ("session_id", "revision")})
                self.state["status"] = "dead"
                self.state["block_reason"] = "等待重生后新的 ready 观察"
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "death"})
                self._save(task_status="dead")
                return None
            if fortress_wait:
                reason = FORTRESS_SAFETY_WAIT_REASON
            elif dragon_wait and usable:
                reason = "等待同一条末影龙的新安全战斗窗口"
            if self.state.get("status") != "waiting" or self.state.get("block_reason") != reason:
                self.state.update(status="waiting", block_reason=reason)
                self._save()
            await self._wait_for_observation(timeout=deadline - time.monotonic())
        if self._stop_requested:
            return None
        if (adaptive_wait or fortress_wait or dragon_wait) and time.time() >= absolute_deadline(self.state):
            self._block_elapsed()
            return None
        if original_retry:
            self.state.pop("s5_original_blaze_admission_retry", None)
            self._block("budget_admission_retries", "未及时收到可重新准入原采棒动作的新观察")
            return None
        if dragon_wait:
            self._block("dragon_window_opportunity_unverified", "未在本次观察期限内确认新战斗机会")
            return None
        if fortress_wait:
            # 保持检查点等待，后续推送仍可恢复同一任务。
            self.state.update(status="waiting", block_reason=FORTRESS_SAFETY_WAIT_REASON)
            self._save()
            return None
        self.state["status"] = "disconnected" if not latest else ("waiting" if after is not None or safety_holds_executor(latest) else "blocked")
        self.state["block_reason"] = "等待 ready 新鲜观察超时"
        self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "bridge_unavailable"})
        self._save()
        if self.task_id is not None:
            self.store.set_status(self.task_id, self.state["status"])
        return None

    def _hold_blaze_preemption(self, action: dict, current: dict) -> bool:
        terminal = confirmed_blaze_safety_preemption(action)
        threats = current.get("nether_mining_hostiles")
        if (terminal is None or current.get("session_id") != terminal["session_id"]
                or canonical_s5_portal_dimension(current.get("dimension")) != "minecraft:the_nether"
                or not self._state_usable(current, after=(terminal["session_id"], terminal["revision"]))[0]
                or not isinstance(threats, list)
                or not any(isinstance(threat, dict) and threat.get("name") and self._finite_number(threat.get("distance"))
                           for threat in threats)):
            return False
        # 将已核对的物资与近敌时的安全等待一起保存。
        self._record_observation(current, save=False)
        self.state["s5_fortress_safety_wait"] = {
            "action_id": action["action_id"], "method_key": action["method_key"],
            "session_id": current["session_id"], "revision": current["revision"],
            "terminal_revision": terminal["revision"], "tool": action["tool"], "nether_mining_hostiles": threats,
            "safety_action_id": action["result_data"]["safety_interruption"]["safety_action_id"],
        }
        return True

    async def _wait_after_safety(self) -> dict[str, Any] | None:
        pending = self.state.get("pending_action") or {}
        terminal = confirmed_blaze_safety_preemption(pending)
        last = terminal or self.state.get("last_observation") or {}
        baseline = (
            str(last.get("session_id") or ""),
            self._maybe_int(last.get("revision")),
        )
        return await self._wait_for_usable_state(after=baseline)

    @staticmethod
    def _maybe_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    async def _query_status(self, action_id: str) -> ActionStatusResult:
        if self.action_status is None:
            return ActionStatusResult(action_id=action_id, status="unknown", detail="Core 没有 Bridge 对账接口")
        try:
            return await self.action_status(action_id)
        except Exception as error:
            return ActionStatusResult(action_id=action_id, status="unknown", detail=f"action_status 查询失败：{error}")

    def _persist_cognitive_terminal(self, pending: dict) -> None:
        data = pending.get("result_data") or {}
        if ((pending.get("cognitive_recovery") or pending.get("cognitive_followup"))
                and pending.get("status") in {"succeeded", "partial", "blocked", "failed"}
                and pending.get("receipt_confirmed") is True
                and (data.get("admission") or {}).get("started") is not False
                and _fresh_terminal_observation(pending, data)):
            # 学习写入前保留原回执；Core 或 Bridge 重启都无需把真实动作变回未知结果。
            pending["cognitive_terminal_saved"] = True
            self._save()

    async def _reconcile_pending(self, state: dict[str, Any]) -> bool:
        pending = self.state.get("pending_action")
        recovery = self.state.setdefault("recovery", {})
        if not pending:
            recovery["needs_reconcile"] = False
            self._save()
            return True
        action_id = str(pending.get("action_id") or "")
        if not action_id:
            self.state["status"] = "blocked"
            self.state["block_reason"] = "pending_action 缺少 action_id，不能安全续跑"
            self._save()
            return False
        deadline = time.monotonic() + MAX_ACTION_RECONCILE_S
        local_data = pending.get("result_data") or {}
        saved_blaze_preemption = confirmed_blaze_safety_preemption(pending)
        saved_dragon_window = confirmed_dragon_combat_window(pending)
        if saved_blaze_preemption is not None or saved_dragon_window is not None or (
                pending.get("cognitive_terminal_saved") is True and pending.get("receipt_confirmed") is True
                and pending.get("status") in {"succeeded", "partial", "blocked", "failed"}
                and _fresh_terminal_observation(pending, local_data)):
            result = ActionStatusResult(action_id, pending["status"], pending.get("result_detail", ""), local_data)
        else:
            result = await self._query_status(action_id)
        while result.status in {"queued", "running", "accepted", "cancelling", "preempting"} and time.monotonic() < deadline:
            if self._stop_requested:
                return False
            await asyncio.sleep(0.5)
            result = await self._query_status(action_id)
        if result.status in {"queued", "running", "accepted", "cancelling", "preempting"}:
            pending["status"] = result.status
            self.state["status"] = "waiting"
            self.state["block_reason"] = f"Bridge action_id {action_id} 仍为 {result.status}；保留原 action_id 等待 terminal receipt"
            recovery.update({"needs_reconcile": True, "reason": "bridge_action_still_active"})
            self._save()
            self._mark_reconciliation_active()
            return False
        if result.status in {"succeeded", "partial", "failed", "blocked", "cancelled", "preempted", "dead", "disconnected"}:
            if result.status in {"preempted", "partial"} and saved_blaze_preemption is None and saved_dragon_window is None:
                confirmed = {**pending, "status": result.status, "receipt_confirmed": True,
                             "result_detail": result.detail, "result_data": result.data}
                if (confirmed_blaze_safety_preemption(confirmed) is not None
                        or confirmed_dragon_combat_window(confirmed) is not None):
                    pending.update(confirmed)
                    self._save()
            current = dict(self.state_provider() or state)
            if self._terminal_reconciliation_requires_fresh_observation(
                pending, current, result.data
            ):
                fresh, fresh_reason = self._fresh_terminal_receipt_observation(
                    pending, result.data, current, status=result.status
                )
                if not fresh:
                    if fresh_reason == "当前 session 与终态 receipt 不一致，且 receipt 不属于原动作 session":
                        # 新 Bridge 的状态不与该终态 observation 对账；将其作为未知结果，
                        # 再由动作 effect class 决定按新观察重规划还是阻止续跑。
                        pending["untrusted_terminal_receipt"] = {
                            "status": result.status,
                            "detail": result.detail,
                            "data": result.data,
                        }
                        pending["status"] = "unknown"
                        pending["receipt_confirmed"] = False
                        pending["result_detail"] = "终态 receipt observation 属于其他 session；按未知动作处理"
                        pending["result_data"] = {}
                        return self._reconcile_unknown_pending(pending, current, recovery)
                    self.state["status"] = "waiting"
                    self.state["block_reason"] = (
                        f"终态动作回执已收到；等待其后的新鲜 observation：{fresh_reason}"
                    )
                    recovery.update(
                        {"needs_reconcile": True, "reason": "await_fresh_reconciliation_state"}
                    )
                    self._save()
                    self._mark_reconciliation_active()
                    return False
            state = current
            if result.status == "blocked":
                pending["receipt_confirmed"] = True
                admission_outcome = await self._handle_admission_rejection(
                    pending,
                    result.data,
                    str(pending.get("method_key") or "unknown"),
                )
                if admission_outcome is not None:
                    return admission_outcome == "retry"
            self._reset_admission_retry_streak(str(pending.get("method_key") or "unknown"))
            pending["status"] = result.status
            pending["receipt_confirmed"] = True
            pending["result_detail"] = result.detail
            pending["result_data"] = result.data
            self.store.log_event(self.task_id, "pending_action_reconciled", {"action_id": action_id, "status": result.status})
            if result.status in {"partial", "preempted"}:
                consumed = self._consume_s6_stronghold_partial(pending, result.status, result.data, result.detail)
                if consumed is not None:
                    return consumed == "continue"
            expected = pending.get("expected_condition") or {"type": "always"}
            if (
                self._method_stage == "S4"
                and result.status == "succeeded"
                and pending.get("tool") == "strip_mine"
                and expected.get("type") == "s4_depth_reached"
            ):
                current = dict(self.state_provider() or state)
                fresh = await self._wait_for_s4_depth_observation(
                    pending, result.status, current, result.data
                )
                if fresh is None:
                    self._defer_s4_depth_action(pending)
                    return False
            if result.status in {"dead", "disconnected"}:
                # 重新 ready/alive 后按当前观察重算；旧 terminal observation 仅作审计。
                return self._resolve_interrupted_action(pending, result.status, state, result.data)
            if result.status == "preempted":
                safe = await self._wait_after_safety()
                if safe is None:
                    self.state["status"] = "preempted"
                    self.state["block_reason"] = "抢占后等待 Bridge safety done 与新 observation"
                    self._save()
                    return False
                return self._resolve_interrupted_action(pending, "preempted", safe, result.data)
            if result.status == "cancelled":
                if recovery.get("reason") != "explicit_resume":
                    self.state["pending_action"] = pending
                    self.state["status"] = "cancelled"
                    self.state["block_reason"] = "Bridge 确认动作已取消；需显式恢复目标"
                    recovery.update({"needs_reconcile": False, "reason": "cancelled"})
                    self._save()
                    self.store.set_status(self.task_id, "cancelled")
                    return False
                if self._restore_s6_corridor_progress(pending, state, result.data):
                    return True
                return self._resolve_interrupted_action(pending, "cancelled", state, result.data)
            if result.status == "partial" and (
                    self._method_stage == "S4" and pending.get("tool") == "strip_mine"
                    or confirmed_dragon_combat_window(pending) is not None):
                current = dict(self.state_provider() or state)
                return self._resolve_interrupted_action(pending, "partial", current, result.data)
            if result.status in {"failed", "blocked"}:
                current = dict(self.state_provider() or state)
                if self._effect_class(str(pending.get("tool") or ""), str(pending.get("effect_class") or "")) != "replan":
                    return self._resolve_interrupted_action(pending, result.status, current, result.data)
                return self._replan_known_action_failure(
                    pending,
                    result.status,
                    current,
                    result.data,
                    result.detail,
                )
            current = dict(self.state_provider() or state)
            expected = pending.get("expected_condition") or {"type": "always"}
            if expected.get("type") == "always":
                if self.goal.stage == "S6" and pending.get("tool") == "throw_eye":
                    verified, reason = self._verify_s6_stronghold_frames(pending, result.data, current)
                else:
                    verified = result.status == "succeeded"
                    reason = f"Bridge action ledger status={result.status}"
            elif expected.get("type") == "result_event":
                verified, reason = self.verifier.check(expected, current, result.data)
            else:
                verified, reason = self._verify_pending_method_condition(
                    expected, current, pending, result.status, result.data
                )
            if verified:
                self._record_s4_action_outcomes(pending, result.status, current, result.data)
                self.state["pending_action"] = None
                if self.goal.stage == "S6" and pending.get("tool") == "throw_eye":
                    self._record_s6_stronghold_success(pending, result.data)
                self._advance_after_success(pending, result.data)
                recovery.update({"needs_reconcile": False, "reason": "verified_action_receipt"})
                self._save()
                return True
            tool = str(pending.get("tool") or "")
            self.state["pending_action"] = None
            record_original_attempt(self.store, self.task_id, self.state, pending, result.data)
            if self._effect_class(tool, str(pending.get("effect_class") or "")) == "replan":
                self._record_s4_action_outcomes(pending, result.status, current, result.data)
                record_action_progress(self.state, pending, result.data, time.time())
                self._mark_attempt(str(pending.get("method_key") or tool), pending=pending)
                recovery.update({"needs_reconcile": False, "reason": "known_action_replanned_from_observation"})
                self._save()
                return True
            self.state["status"] = "blocked"
            self.state["block_reason"] = f"known_action_without_goal_evidence:{tool}:{reason}"
            recovery.update({"needs_reconcile": False, "reason": "known_action_missing_evidence"})
            self._save()
            self.store.set_status(self.task_id, "blocked")
            return False

        current = dict(self.state_provider() or state)
        return self._reconcile_unknown_pending(pending, current, recovery)

    def _reconcile_unknown_pending(
        self,
        pending: dict[str, Any],
        current: dict[str, Any],
        recovery: dict[str, Any],
    ) -> bool:
        action_id = str(pending.get("action_id") or "")
        fresh, fresh_reason = self._fresh_reconciliation_observation(pending, current)
        if not fresh:
            self.state["status"] = "waiting"
            self.state["block_reason"] = f"动作结果未知；等待新鲜 observation：{fresh_reason}"
            recovery.update({"needs_reconcile": True, "reason": "await_fresh_reconciliation_state"})
            self._save()
            self._mark_reconciliation_active()
            return False
        accepted, _ = evaluate_condition(
            self.goal.acceptance,
            current,
            completed_events=self._completed_events(),
            context=self._condition_context(current),
        )
        if accepted:
            self._archive_untrusted_terminal_receipt(pending)
            self.state["pending_action"] = None
            recovery.update({"needs_reconcile": False, "reason": "goal_condition_observed"})
            self._save()
            return True
        if self._restore_s6_corridor_progress(pending, current):
            return True
        data = dict(pending.get("result_data") or {})
        if (self._method_stage == "S4" and pending.get("tool") == "strip_mine"
                and (pending.get("expected_condition") or {}).get("type") == "s4_depth_reached"
                and pending.get("status") == "cancelled" and pending.get("receipt_confirmed") is True):
            terminal = _fresh_terminal_observation(pending, data) or {}
            end, now = terminal.get("position"), current.get("position")
            if (all(self._finite_position(p) for p in (end, now))
                    and all(o.get("ready") and o.get("alive")
                            and str(o.get("dimension")).removeprefix("minecraft:") == "overworld"
                            and isinstance(o.get("executor"), dict)
                            and not o["executor"].get("active_action_id") and not o["executor"].get("safety_active")
                            for o in (terminal, current))
                    and math.dist([end[k] for k in "xyz"], [now[k] for k in "xyz"]) <= 2):
                # 取消且落脚点已重新确认。从现有高度另选动作，不把中断段记为完成。
                history = self.state.setdefault("action_history", [])
                if not any(row.get("action_id") == action_id for row in history):
                    history.append({**pending, "resolved_at": time.time()})
                    del history[:-128]
                self.state["pending_action"] = None
                recovery.update({"needs_reconcile": False, "reason": "cancelled_shaft_position_observed"})
                self._save()
                return True
        if (self._method_stage == "S4" and pending.get("status") == "cancelled"
                and pending.get("method_key") == "s4:ore_horizontal_fallback" and pending.get("tool") == "strip_mine"
                and pending.get("receipt_confirmed") is True and self.state.get("s4_safe_route_fallback_pending")):
            terminal = _fresh_terminal_observation(pending, data) or {}
            start = ((self.state.get("s4_last_descent_failure") or {}).get("data") or {}).get("position")
            end, now = terminal.get("position"), current.get("position")
            if (all(self._finite_position(p) for p in (start, end, now))
                    and all(o.get("ready") and o.get("alive") and str(o.get("dimension")).removeprefix("minecraft:") == "overworld"
                            for o in (terminal, current))
                    and math.dist([end[k] for k in "xyz"], [now[k] for k in "xyz"]) <= 2
                    and math.hypot(end["x"] - start["x"], end["z"] - start["z"]) >= S4_HORIZONTAL_LENGTH):
                # 原矿口与停机终点已相距一段横巷；保留取消回执，从实际落脚点重新下探。
                self.state["s4_safe_route_fallback_pending"] = False
                self.state["s4_safe_route_fallback_used"] = True
                self.state.setdefault("action_history", []).append({**pending, "resolved_at": time.time()})
                self.state["pending_action"] = None
                recovery.update({"needs_reconcile": False, "reason": "cancelled_tunnel_displacement_observed"})
                self._save()
                return True
        expected = pending.get("expected_condition")
        if isinstance(expected, dict) and expected.get("type") != "always":
            if pending.get("tool") in {"sleep_safe", "wait_for_day"}:
                verified = False
            else:
                verified, _ = self._verify_pending_method_condition(
                    expected, current, pending, "unknown", data
                )
            if verified:
                self._archive_untrusted_terminal_receipt(pending)
                self.state["pending_action"] = None
                self._advance_after_success(pending, {})
                recovery.update({"needs_reconcile": False, "reason": "method_condition_observed"})
                self._save()
                return True
        tool = str(pending.get("tool") or "")
        if self._effect_class(tool, str(pending.get("effect_class") or "")) == "replan":
            # Gather/craft 等只按当前缺口重选，继续保留旧 action_id 审计记录。
            if pending.get("status") in {"succeeded", "partial", "blocked", "failed"}:
                record_action_progress(self.state, pending, data, time.time())
            pending["status"] = "unknown_reconciled_for_replan"
            pending["resolved_at"] = time.time()
            action_history = self.state.setdefault("action_history", [])
            already_recorded = any(
                isinstance(entry, dict) and str(entry.get("action_id") or "") == action_id
                for entry in action_history
            )
            if pending.get("receipt_confirmed") is not True:
                pending["receipt_confirmed"] = False
            if not already_recorded:
                action_history.append(pending)
                del action_history[:-128]
            self.state["pending_action"] = None
            method_key = str(pending.get("method_key") or tool)
            if already_recorded:
                pass
            elif pending.get("receipt_confirmed") is True:
                # 已有动作回执时，条件缺失属于方法结果，不属于传输中断。
                self._mark_attempt(method_key, pending=pending)
            else:
                if self._record_transport_recovery(pending):
                    self._mark_attempt(method_key, method_failure=False)
            recovery.update({"needs_reconcile": False, "reason": "unknown_effect_replanned_from_observation"})
            if self._transport_recovery_budget_exhausted():
                self._block_transport_recovery_budget(
                    action_id=action_id,
                    method_key=method_key,
                )
                return False
            self._save()
            self.store.log_event(
                self.task_id,
                "unknown_action_replanned",
                {
                    "action_id": action_id,
                    "tool": tool,
                    "method_key": method_key,
                    "receipt_confirmed": pending.get("receipt_confirmed") is True,
                    "transport_recoveries": int((self.state.get("counters") or {}).get("transport_recoveries", 0)),
                    "transport_recovery_limit": self._transport_recovery_limit(),
                    "method_failures": self._method_failure_count(method_key),
                    "method_failure_limit": self.goal.budget.max_attempts_per_method,
                },
            )
            return True
        self.state["pending_action"] = None
        self.state.setdefault("action_history", []).append(
            {**pending, "status": "unknown", "resolved_at": time.time()}
        )
        self.state["unresolved_action"] = {
            "action_id": action_id,
            "tool": tool,
            "status": "unknown",
            "receipt_confirmed": pending.get("receipt_confirmed") is True,
            "effect_class": "non_replayable",
            "reason": "Bridge ledger has no terminal record and the postcondition is not observable",
        }
        self.state["status"] = "blocked"
        self.state["block_reason"] = f"unknown_action_outcome:{tool}:{action_id}"
        recovery.update({"needs_reconcile": False, "reason": "unknown_non_replayable_action"})
        self._save()
        self.store.set_status(self.task_id, "blocked")
        self.store.log_event(self.task_id, "unknown_action_blocked", {"action_id": action_id, "tool": tool})
        return False

    def _archive_untrusted_terminal_receipt(self, pending: dict[str, Any]) -> None:
        if not isinstance(pending.get("untrusted_terminal_receipt"), dict):
            return
        history = self.state.setdefault("action_history", [])
        if any(
            isinstance(entry, dict)
            and str(entry.get("action_id") or "") == str(pending.get("action_id") or "")
            for entry in history
        ):
            return
        history.append(
            {
                **pending,
                "status": "unknown_reconciled_from_observation",
                "receipt_confirmed": False,
                "resolved_at": time.time(),
            }
        )
        del history[:-128]

    def _save_recovered_wood(self, pending: dict[str, Any], data: dict[str, Any]) -> None:
        monitor = self.state.get("autonomy") or {}
        if not monitor.get("review_reason") and monitor.get("phase") not in {"ESCALATING", "RECOVERING", "STAGNATING"}:
            return
        if pending.get("status") != "succeeded" or pending.get("receipt_confirmed") is not True:
            return
        end = _fresh_terminal_observation(pending, data) or {}
        inventory = end.get("inventory")
        if end.get("alive") is not True or not isinstance(inventory, dict) or type(end.get("revision")) is not int:
            return
        gained = {item: inventory_count(inventory, item) for item, before in pending["s3_probe_wood_stock"].items()
                  if inventory_count(inventory, item) > before}
        if gained:
            self.state["s3_recovered_wood"] = {"action_id": pending["action_id"], "session": end["session_id"],
                                                "revision": end["revision"], "logs": gained}

    def _record_diagnosis_observation(self, pending: dict, data: dict, *, verified: bool) -> None:
        probe = pending.get("cognitive_probe")
        if not probe or self.task_id is None or pending.get("receipt_confirmed") is not True:
            return
        sample = _fresh_terminal_observation(pending, data) or {}
        attempt = (self.state.get("cognitive_checkpoint") or {}).get("diagnosis_attempt") or {}
        if attempt.get("method_key") == probe["method_key"]:
            attempt.update(observed_action_id=pending["action_id"], observed_revision=sample.get("revision"), verified=verified)
        self.store.log_event(self.task_id, "cognitive_diagnosis_observed", {
            "event_key": probe["event_key"], "request_id": probe.get("request_id"), "fault": probe["fault"],
            "candidate": probe["candidate"], "action_id": pending["action_id"], "session_id": pending.get("session_id"),
            "revision": sample.get("revision"), "status": pending.get("status"), "verified": verified,
        })

    def _advance_after_success(self, pending: dict[str, Any], data: dict[str, Any]) -> None:
        kind = (pending.get("expected_condition") or {}).get("type")
        if kind in {FORTRESS_RECOVERY_SURVEY, COGNITIVE_OBSERVATION}:
            if kind == FORTRESS_RECOVERY_SURVEY:
                record_fortress_routes(self.state, pending, data)
            self._record_diagnosis_observation(pending, data, verified=True)
            record_action_progress(self.state, pending, data, time.time(), verified=True)
            return
        if self.goal.stage == "S5":
            record_obsidian_trip(self.state, pending, data)
        if self.goal.stage == "S5" and pending.get("tool") == "raid_fortress":
            record_fortress_routes(self.state, pending, data)
        action_verified = remember_outcome(self.store, self.task_id, pending, data, success=True, ledger=self.state)
        record_original_attempt(self.store, self.task_id, self.state, pending, data)
        if (recovery := pending.get("cognitive_recovery")) and self.task_id is not None:
            self.store.log_event(self.task_id, "cognitive_resume_original", {"goal": self.goal.goal_id, "verified": action_verified,
                                 "scope": "action", "event_key": recovery.get("event_key"), "request_id": recovery.get("request_id"),
                                 "diagnosis_request_id": recovery.get("diagnosis_request_id"),
                                 "cursor": self.state.get("method_index", 0), "action_id": pending.get("action_id")})
            self.state.pop("cognitive_checkpoint", None)
        record_action_progress(self.state, pending, data, time.time(), verified=True)
        if (pending.get("method_key") in {S4_FURNACE_RESUME, "s4:recover_pickaxe:iron_pickaxe"}
                and pending.get("receipt_confirmed") is True):
            self._clear_s4_furnace_fault()
        if "s3_probe_wood_stock" in pending:
            self._save_recovered_wood(pending, data)
        self._record_s5_portal_transition(pending, data)
        condition = pending.get("expected_condition") or {}
        if (condition.get("site") in {"s5_supply_ascent_detour", S5_COVERED_EXIT_ASCENT, S5_FURNACE_RETREAT,
                                      _S5_GRAVEL_RECOVERY, _S5_FLINT_SURFACE}
                and pending.get("receipt_confirmed") is True):
            history = self.state.setdefault("action_history", [])
            if not any(row.get("action_id") == pending.get("action_id") for row in history):
                history.append({**pending, "resolved_at": time.time()})
                del history[:-128]
        if condition.get("site") == "s5_nether_portal_approach" and self._finite_position(pending.get("baseline_position")):
            origin = {a: math.floor(pending["baseline_position"][a]) for a in "xyz"}
            origins = self.state.setdefault("s5_return_origins", [])
            if origin not in origins:
                origins.append(origin)
                del origins[:-128]
        if condition.get("type") == "late_material_relocation" and condition.get("item"):
            history = self.state.get("action_history") or []
            if history and history[-1].get("action_id"):
                self.state.setdefault("late_material_relocation_after", {})[condition["item"]] = history[-1]["action_id"]
        if self._method_stage == "S4" and (pending.get("expected_condition") or {}).get("site") == "s4_short_wood_relocation":
            observed = _fresh_terminal_observation(pending, data) or {}
            if self._finite_position(observed.get("position")):
                self.state["s4_wood_rescan_site"] = {
                    "position": dict(observed["position"]), "session_id": observed["session_id"], "action_id": pending["action_id"],
                }
        if (pending.get("expected_condition") or {}).get("type") == "s4_threat_relocation":
            self.state.pop("s4_threat_position", None)
        if self._method_stage == "S4" and (pending.get("expected_condition") or {}).get("type") in {"s4_surface_relocation", "s4_ledge_bypass"}:
            sites = (pending.get("arguments") or {}).get("avoid_positions") or [
                *(self.state.get("s4_surface_stops") or []), pending["expected_condition"]["hazard"]]
            self.state["s4_surface_stops"] = sites[-12:]
            self.state["s4_safe_route_fallback_pending"] = False
            self.state.pop("s4_horizontal_stop", None)
            self.state["s4_diamond_no_progress"] = 0
        if self._method_stage == "S4" and (pending.get("expected_condition") or {}).get("type") in {"s4_water_relocation", "s4_water_bypass"}:
            self.state.pop("s4_flooded_shaft", None)
        if (pending.get("expected_condition") or {}).get("type") == "s5_obsidian_relocation":
            self.state["s5_obsidian_region"] = int(self.state.get("s5_obsidian_region", 0)) + 1
            self.state.pop("s5_water_ascent_anchor", None)
            self.state.pop("s5_water_lowered_position", None)
            self.state.pop("s5_lava_bypasses", None)
        method_key = str(pending.get("method_key") or "")
        if self._method_stage == "S5" and pending.get("tool") == "raid_fortress":
            self.state.pop("s5_fortress_approach_required", None)
        if self._method_stage == "S5" and method_key.startswith("s5:raid_fortress:"):
            rule = pending.get("expected_condition") or {}
            settled = _fresh_terminal_observation(pending, data) or {}
            feet = settled.get("position")
            nether_position = (canonical_s5_portal_dimension(settled.get("dimension")) == "minecraft:the_nether"
                               and self._finite_position(feet))
            if rule.get("type") == "min_height" and rule.get("dimension") == "the_nether":
                if nether_position and feet["y"] >= rule["y"]:
                    self.state["s5_upper_shelf"] = dict(feet)
            elif (nether_position and pending.get("tool") == "strip_mine" and ":passage:" in method_key
                  and self._finite_position(origin := pending.get("baseline_position"))):
                start, end = ([math.floor(p[a]) for a in "xyz"] for p in (origin, feet))
                if start[1] == end[1] and start != end and (start[0] == end[0] or start[2] == end[2]):
                    spans = self.state.setdefault("s5_passage_traversals", [])
                    leg = sorted([start, end])
                    if leg not in spans:
                        spans.append(leg)
                        del spans[:-96]
                        if math.dist(start, end) >= 6:
                            self.state["s5_scout_after_excavation"] = dict(feet)
        if self._method_stage == "S5" and method_key.startswith("s5:lava_bypass:"):
            bypasses = self.state.setdefault("s5_lava_bypasses", [])
            if method_key not in bypasses:
                bypasses.append(method_key)
                del bypasses[:-32]
        if self._method_stage == "S5" and method_key.startswith("s5:water_surface:"):
            position = (_fresh_terminal_observation(pending, data) or {}).get("position")
            if self._finite_position(position):
                if pending.get("tool") == "safe_descend":
                    self.state["s5_water_lowered_position"] = position
                if (pending.get("arguments") or {}).get("keep_roof") is True:
                    self.state["s5_water_ascent_anchor"] = position
                    self.state.pop("s5_water_lowered_position", None)
        if self.goal.stage == "S3" and pending.get("tool") == "mine_collect" and (pending.get("arguments") or {}).get("block") == "coal_ore":
            self.state["s3_coal_search_attempted"] = True
        if self.goal.stage == "S2" and method_key.startswith(("s2:wool_relocate:region", "s2:animal_surface:")):
            self.state["s2_wool_search_region"] = int(self.state.get("s2_wool_search_region", 0)) + 1
        if self.goal.stage == "S3" and str(pending.get("method_key") or "").startswith("s3:ore_return_surface:"):
            self.state["s3_relocation_surface_return_used"] = True
        if (self.goal.stage == "S3" and pending.get("tool") == "explore_mining_site"
                and (pending.get("expected_condition") or {}).get("type") not in {"s3_wood_relocation", "autonomy_relocation", "cognitive_relocation"}):
            start_s3_ore_region(self.state)
        if self.goal.stage == "S3" and str(pending.get("method_key") or "").startswith("s3:ore_expose:"):
            self.state["s3_ore_expose_used"] = max(int(self.state.get("s3_ore_expose_used", 0)), int(str(pending["method_key"]).rsplit(":", 1)[-1]))
            self.state["s3_ore_no_progress"] = 0
            self.state.pop("s3_resource_block_reason", None)
            self.state.pop("last_s3_mining_failure", None)
        if self.goal.stage == "S2" and pending.get("tool") == "sleep_safe":
            state = dict(self.state_provider() or {})
            if _is_day(state) is True and state.get("alive") is True:
                self.state["sleep_confirmed"] = True
        if self.goal.stage == "S2" and pending.get("tool") == "wait_for_day":
            state = dict(self.state_provider() or {})
            try:
                health = float(state.get("health", 0))
            except (TypeError, ValueError):
                health = 0.0
            if _is_day(state) is True and state.get("alive") is True and math.isfinite(health) and health > 0:
                self.state["guarded_night_confirmed"] = True
        index = pending.get("step_index")
        if index is not None and int(self.state.get("method_index", 0)) == int(index):
            self.state["method_index"] = int(index) + 1
        rule = pending.get("expected_condition") or {}
        if rule.get("type") == "result_event":
            events = data.get("events") or []
            event = str(rule.get("event") or "")
            if event and event in events:
                self.store.log_event(self.task_id, "goal_event", {"event": event, "action_id": pending.get("action_id"), "evidence": data.get("evidence")})

    def _initialize_recovery_budgets(self) -> None:
        """按可核对的历史回执拆分物理失败与传输恢复预算。"""
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        attempts = counters.setdefault("attempts", {})
        history = self.state.get("action_history") or []
        transport_ids = counters.get("transport_recovery_action_ids")
        if not isinstance(transport_ids, list):
            transport_ids = []
        normalized_ids = list(dict.fromkeys(str(action_id) for action_id in transport_ids if str(action_id or "")))
        seen_transport_ids = set(normalized_ids)
        transport_attempts_by_method: dict[str, set[str]] = {}
        terminal_failures_by_method: dict[str, set[str]] = {}

        for entry in history:
            if not isinstance(entry, dict):
                continue
            action_id = str(entry.get("action_id") or "")
            method_key = str(entry.get("method_key") or entry.get("tool") or "")
            status = str(entry.get("status") or "")
            receipt_value = entry.get("receipt_confirmed")
            receipt_confirmed = receipt_value is True
            # 迁移旧记录时只相信当时保存的明确 effect_class，不按工具名称推断。
            effect_class = str(entry.get("effect_class") or "")
            if not action_id or not method_key:
                continue

            proven_unknown_replan = (
                status == "unknown_reconciled_for_replan"
                and receipt_value is False
                and effect_class == "replan"
            )
            terminal_observation = entry.get("terminal_observation")
            if not isinstance(terminal_observation, dict):
                result_data = entry.get("result_data") or {}
                terminal_observation = result_data.get("observation") if isinstance(result_data, dict) else None
            proven_disconnected_replan = False
            if (
                status == "disconnected"
                and receipt_value is False
                and effect_class == "replan"
                and isinstance(terminal_observation, dict)
            ):
                baseline_session = str(entry.get("session_id") or "")
                observed_session = str(terminal_observation.get("session_id") or "")
                baseline_revision = self._maybe_int(entry.get("revision"))
                observed_revision = self._maybe_int(terminal_observation.get("revision"))
                proven_disconnected_replan = bool(
                    baseline_session
                    and observed_session
                    and baseline_revision is not None
                    and observed_revision is not None
                    and (
                        observed_session != baseline_session
                        or observed_revision > baseline_revision
                    )
                )
            if proven_unknown_replan or proven_disconnected_replan:
                if action_id not in seen_transport_ids:
                    normalized_ids.append(action_id)
                    seen_transport_ids.add(action_id)
                if proven_unknown_replan:
                    transport_attempts_by_method.setdefault(method_key, set()).add(action_id)

            if status in {"failed", "blocked"} and receipt_confirmed:
                terminal_failures_by_method.setdefault(method_key, set()).add(action_id)

        counters["transport_recovery_action_ids"] = normalized_ids
        counters["transport_recoveries"] = max(
            int(counters.get("transport_recoveries", 0) or 0),
            len(seen_transport_ids),
        )

        if int(counters.get("recovery_budget_version", 0) or 0) < RECOVERY_BUDGET_VERSION:
            method_failures: dict[str, int] = {}
            for method_key, raw_total in attempts.items():
                try:
                    total = max(0, int(raw_total or 0))
                except (TypeError, ValueError):
                    total = 0
                proven_transport = len(transport_attempts_by_method.get(str(method_key), set()))
                confirmed_failures = len(terminal_failures_by_method.get(str(method_key), set()))
                method_failures[str(method_key)] = max(
                    max(0, total - proven_transport),
                    confirmed_failures,
                )
            for method_key, failures in terminal_failures_by_method.items():
                method_failures[method_key] = max(method_failures.get(method_key, 0), len(failures))
            counters["method_failures"] = method_failures
            counters["recovery_budget_version"] = RECOVERY_BUDGET_VERSION
        else:
            method_failures = counters.get("method_failures")
            if not isinstance(method_failures, dict):
                counters["method_failures"] = {}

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
                self._save()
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

    def _recover_s4_known_stair_stop(self, entry: dict, current: dict) -> bool:
        if (self._method_stage != "S4" or entry.get("tool") != "strip_mine" or entry.get("receipt_confirmed") is not True
                or entry.get("status") not in {"failed", "blocked"} or current.get("alive") is not True
                or current.get("ready") is not True or str(current.get("dimension")).removeprefix("minecraft:") != "overworld"):
            return False
        row = next((r for r in reversed(self.state.get("action_history") or [])
                    if entry.get("action_id") and r.get("action_id") == entry["action_id"]), {})
        if row.get("status") != entry["status"] or (row.get("expected_condition") or {}).get("type") != "s4_depth_reached":
            return False
        if self._recover_s4_mining_threat(row):
            return True
        handled, new = self._record_s4_safe_stop(row, row["status"], row.get("result_data") or {})
        if new:
            self._mark_attempt(row["method_key"])
        return handled

    def _recover_s4_mining_threat(self, row: dict) -> bool:
        relocation = (row.get("expected_condition") or {}).get("type") if row.get("tool") == "explore_mining_site" else None
        retreat = relocation == "s4_threat_relocation"
        if (self._method_stage != "S4" or (row.get("tool") not in {"strip_mine", "mine_collect"} and relocation not in {"s4_threat_relocation", "s3_wood_relocation"})
                or row.get("status") not in {"blocked", "failed", "preempted"} or row.get("receipt_confirmed") is not True):
            return False
        data = row.get("result_data") or {}
        terminal = _fresh_terminal_observation(row, data)
        if not terminal or not self._finite_position(terminal.get("position")):
            return False
        if row.get("status") == "preempted":
            safety = data.get("safety_interruption") or {}
            if (row.get("tool") != "mine_collect" or (row.get("arguments") or {}).get("block") != "diamond_ore"
                    or data.get("preempt_cause") != "safety_priority" or safety.get("event") != "hostile_nearby"
                    or not safety.get("safety_action_id")):
                return False
            before_count = row.get("baseline_diamond_count")
            before_health, health = row.get("baseline_health"), terminal.get("health")
            no_gain = type(before_count) is int and inventory_count(terminal.get("inventory") or {}, "diamond") <= before_count
            injured = isinstance(before_health, (int, float)) and isinstance(health, (int, float)) and health < before_health
            if not (no_gain or injured):
                return False
        elif failure_reason(row) != "nearby_hostiles":
            return False
        if retreat:
            start = (data.get("relocation") or {}).get("origin")
            end = terminal["position"]
            if not self._finite_position(start) or math.hypot(end["x"] - start["x"], end["z"] - start["z"]) < 8:
                return False
        self.state["s4_threat_position"] = dict(terminal["position"])
        self.state["s4_last_threat_action"] = row.get("action_id")
        return True

    def _recover_s4_surface_fallback(self, entry: dict, current: dict) -> bool:
        if (self._method_stage != "S4" or entry.get("tool") != "strip_mine" or entry.get("status") != "failed"
                or entry.get("receipt_confirmed") is not True or not current.get("ready") or not current.get("alive")
                or not self.state.get("s4_safe_route_fallback_pending")):
            return False
        history = next((row for row in reversed(self.state.get("action_history") or [])
                        if entry.get("action_id") and row.get("action_id") == entry["action_id"]), {})
        data = history.get("result_data") or {}
        terminal = _fresh_terminal_observation(history, data) or {}
        if (history.get("method_key") != "s4:ore_horizontal_fallback" or history.get("status") != "failed"
                or history.get("receipt_confirmed") is not True or not terminal):
            return False
        if (failure_reason(history) == "hazard" and self._finite_position(terminal.get("position"))
                and str(current.get("dimension")).removeprefix("minecraft:") == "overworld"
                and str(terminal.get("dimension")).removeprefix("minecraft:") == "overworld"):
            self.state["s4_horizontal_stop"] = dict(terminal["position"])
            return True
        # 旧横巷已有失败终态。只放行有新地形证据的换矿区动作，不重放开挖。
        next_step = choose_s4_resource_action(current, self.state)
        return next_step is not None and next_step.verify.get("type") == "s4_surface_relocation"

    def _recover_s4_interrupted_mining(self, entry: dict, current: dict) -> bool:
        if (self._method_stage != "S4" or entry.get("tool") != "strip_mine" or entry.get("status") != "preempted"
                or entry.get("receipt_confirmed") is not True or current.get("alive") is not True
                or current.get("ready") is not True or str(current.get("dimension")).removeprefix("minecraft:") != "overworld"):
            return False
        action_id = entry.get("action_id")
        history = next((row for row in reversed(self.state.get("action_history") or [])
                        if action_id and row.get("action_id") == action_id), {})
        data = history.get("result_data") or {}
        safety = data.get("safety_interruption") or {}
        expected = (history.get("expected_condition") or {}).get("type")
        horizontal = expected == "always" and history.get("method_key") == "s4:ore_horizontal_fallback"
        terminal = _fresh_terminal_observation(history, data)
        if (history.get("receipt_confirmed") is not True or history.get("status") != "preempted"
                or (expected != "s4_depth_reached" and not horizontal) or not terminal):
            return False
        if data.get("preempt_cause") == "player_priority" and expected == "s4_depth_reached":
            end, now = terminal.get("position"), current.get("position")
            access = current.get("surface_access") or {}
            revision = self._maybe_int(current.get("revision"))
            # 玩家暂停时的终态只用于确认已到过的落脚点。按新高度规划下一条矿道。
            return (
                str(history.get("method_key") or "").startswith("s4:descend:")
                and current.get("session_id") == terminal.get("session_id")
                and revision is not None and revision >= int(terminal["revision"])
                and terminal.get("ready") is True and terminal.get("alive") is True
                and str(terminal.get("dimension")).removeprefix("minecraft:") == "overworld"
                and self._state_usable(current)[0]
                and (access.get("dry_footing") is True or access.get("covered_footing") is True)
                and self._finite_position(end) and self._finite_position(now)
                and math.dist([end[k] for k in "xyz"], [now[k] for k in "xyz"]) <= 2
            )
        if (data.get("preempt_cause") != "safety_priority"
                or not safety.get("safety_action_id")
                or not self._finite_position(safety.get("position"))):
            return False
        event = safety.get("event")
        if event == "low_oxygen" and not horizontal:
            self.state["s4_flooded_shaft"] = {"action_id": action_id, "position": dict(safety["position"])}
            return True
        position = current.get("position")
        if event not in {"hostile_nearby", "damage", "low_health"} or not self._finite_position(position):
            return False
        if horizontal and event == "hostile_nearby":
            hazard = safety["position"]
            if math.dist([hazard[a] for a in "xyz"], [position[a] for a in "xyz"]) < 12:
                self.state["s4_threat_position"] = dict(hazard)
        # 保留抢占回执。撤离或重新选矿点后另派动作。
        return True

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
            restore_obsidian_trip(self.state, lambda: self.store.events(self.task_id, 2048) if self.task_id is not None else [])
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

    def _transport_recovery_limit(self) -> int:
        budget = self.state.get("budget") or {}
        try:
            return max(0, int(budget.get("max_transport_recoveries", self.goal.budget.max_transport_recoveries)))
        except (TypeError, ValueError):
            return self.goal.budget.max_transport_recoveries

    def _transport_recovery_budget_exhausted(self) -> bool:
        counters = self.state.get("counters") or {}
        try:
            used = max(0, int(counters.get("transport_recoveries", 0) or 0))
        except (TypeError, ValueError):
            used = 0
        return used >= self._transport_recovery_limit()

    def _record_transport_recovery(self, pending: dict[str, Any]) -> bool:
        """按 action_id 只登记一次已用新鲜观察对账的传输中断。"""
        action_id = str(pending.get("action_id") or "")
        if not action_id:
            return False
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        action_ids = counters.setdefault("transport_recovery_action_ids", [])
        if not isinstance(action_ids, list):
            action_ids = []
            counters["transport_recovery_action_ids"] = action_ids
        if action_id in {str(value) for value in action_ids}:
            return False
        action_ids.append(action_id)
        counters["transport_recoveries"] = max(0, int(counters.get("transport_recoveries", 0) or 0)) + 1
        return True

    def _block_transport_recovery_budget(
        self,
        *,
        action_id: str = "",
        method_key: str = "",
    ) -> dict[str, Any]:
        counters = self.state.get("counters") or {}
        used = int(counters.get("transport_recoveries", 0) or 0)
        limit = self._transport_recovery_limit()
        detail = f"传输恢复预算耗尽：未知动作重规划 {used}/{limit} 次"
        if action_id:
            detail += f"；最后 action_id={action_id}"
        if method_key:
            detail += f"；方法={method_key}"
        result = self._block("budget_transport_recovery", detail)
        if self.task_id is not None:
            self.store.log_event(
                self.task_id,
                "transport_recovery_budget_exhausted",
                {
                    "action_id": action_id,
                    "method_key": method_key,
                    "used": used,
                    "limit": limit,
                },
            )
        return result

    def _mark_attempt(self, method_key: str, *, method_failure: bool = True, pending: dict | None = None) -> None:
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        monitor = self.state.get("autonomy")
        if (method_failure and monitor and self.goal.stage == "S5" and pending
                and pending.get("receipt_confirmed") is True and pending.get("action_id")
                and pending.get("tool") in {"collect_blaze_rods", "raid_fortress"}):
            entry = monitor.setdefault("method_receipts", {}).setdefault(pending["action_id"], {"method": method_key})
            if entry["method"] != method_key or entry.get("counted"):
                return
            entry["counted"] = True
            method_failure = not entry.get("progress")
        attempts = counters.setdefault("attempts", {})
        attempts[method_key] = int(attempts.get(method_key, 0)) + 1
        if method_failure:
            failures = counters.setdefault("method_failures", {})
            failures[method_key] = int(failures.get(method_key, 0)) + 1

    def _retry_or_block_method(self, method_key: str, detail: str, step: StepSpec | None = None) -> str:
        if step is not None and step.verify.get("mining_threat") and self.state.get("mining_threat_hold"):
            # 这条撤离路线已用过。下轮保留阶段目标，由当前敌情决定等待或恢复采矿。
            return "retry"
        failures = self._method_failure_count(method_key)
        latest = (self.state.get("action_history") or [{}])[-1]
        if latest.get("method_key") == method_key and self._recover_s4_mining_threat(latest):
            self._save()
            return "retry"
        if (latest.get("method_key") == method_key and latest.get("receipt_confirmed")
                and (latest.get("expected_condition") or {}).get("type") == "s3_wood_relocation"
                and (latest.get("result_data") or {}).get("relocation")):
            # 换位回执可能首次证明角色困在窄岸。先选脱险方法，原方法仍受派发前次数上限约束。
            self.state["status"] = "active"
            self.state["block_reason"] = detail
            self._save()
            return "retry"
        if self.goal.stage == "S5" and method_key.startswith("s5:raid_fortress:default:chunk:"):
            # 侦察可能在最后一次尝试中走进相邻区块。下一轮按实到区块在派发前检查预算。
            self.state["status"] = "active"
            self.state["block_reason"] = detail
            self._save()
            return "retry"
        if (self.goal.stage == "S5" and step is not None and step.verify.get("type") == "s5_obsidian_relocation"
                and latest.get("method_key") == method_key and latest.get("receipt_confirmed") is True
                and ((latest.get("result_data") or {}).get("relocation") or {}).get("attempted_positions") == []):
            self.state["status"] = "active"
            self.state["block_reason"] = detail
            self._save()
            return "retry"
        if (self.goal.stage in {"S5", "S6"} and step is not None and step.tool == "hunt_material"
                and latest.get("method_key") == method_key and latest.get("receipt_confirmed") is True):
            start = latest.get("baseline_position")
            terminal = _fresh_terminal_observation(latest, latest.get("result_data") or {}) or {}
            end = terminal.get("position")
            next_key = late_method_key(self.goal.stage, step, end)
            if (self._finite_position(start) and self._finite_position(end)
                    and math.hypot(end["x"] - start["x"], end["z"] - start["z"]) >= 32
                    and next_key != method_key and self._method_failure_count(next_key) < self.goal.budget.max_attempts_per_method):
                self.state["status"] = "active"
                self.state["block_reason"] = detail
                self._save()
                return "retry"
            if failures >= self.goal.budget.max_attempts_per_method:
                observation = self.state_provider() or {}
                alternative, _ = prepare_late_action(step, None, observation, self.state)
                if (alternative is not None and alternative.verify.get("type") == "late_material_relocation"
                        and self._method_failure_count(late_method_key(self.goal.stage, alternative, observation.get("position")))
                        < self.goal.budget.max_attempts_per_method):
                    self.state["status"] = "active"
                    self.state["block_reason"] = detail
                    self._save()
                    return "retry"
        if self.goal.stage == "S3" and method_key == "s3:mine_collect:coal_ore":
            self.state["s3_coal_search_attempted"] = True
            self.state["status"] = "active"
            self.state["block_reason"] = "本次煤矿搜索未完成，按现有燃料重规划"
            self._save()
            return "retry"
        if failures >= self.goal.budget.max_attempts_per_method:
            if (method_key.startswith("l2:") or (step is not None and self.interrupts_enabled and interrupt_plan(
                        self.goal.stage, self.state_provider() or {}, self.state, step, method_key) is not None)):
                return "retry"
            # 可选方法耗尽只淘汰该候选；下一轮仍对全阶段预算和每项方法的准入重新检查。
            fork = (major_fork(self.goal.stage, step, method_key, self.state_provider() or {}, self.state, include_resolved=True)
                    if step is not None else None)
            has_alternative = fork is not None and bool(fork.choices(self._method_failure_count, method_key,
                                                                     self.goal.budget.max_attempts_per_method))
            if method_key.rsplit(":", 1)[-1] in OPTIONAL_STRATEGIES or has_alternative:
                self.state["status"] = "active"
                self.state["block_reason"] = detail
                self._save()
                return "retry"
            if self.goal.stage == "S2" and method_key.startswith("s2:hunt_material:wool"):
                self.state["status"] = "active"
                self.state["block_reason"] = "当前区域找羊未成功，将换区继续搜索"
                self._save()
                return "retry"
            if monitor := self.state.get("autonomy"):
                monitor.update(review_reason="RETRY_EXHAUSTED", phase="STAGNATING")
                self._save()
                return "retry"
            self._block("budget_method_attempts",
                        f"方法 {method_key} 达到物理失败次数上限 {failures}/{self.goal.budget.max_attempts_per_method}：{detail}")
            return "blocked"
        self.state["status"] = "active"
        self.state["block_reason"] = detail
        self._save()
        return "retry"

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

    @staticmethod
    def _s6_is_overworld(value: Any) -> bool:
        return str(value or "").strip().lower() in {"overworld", "minecraft:overworld"}

    def _verify_s6_stronghold_frames(
        self,
        pending: dict[str, Any],
        data: dict[str, Any],
        state: dict[str, Any],
    ) -> tuple[bool, str]:
        search = data.get("stronghold_search")
        scan = search.get("scan") if isinstance(search, dict) else None
        if not isinstance(search, dict) or search.get("schema_version") != 1:
            return False, "Bridge 没有提供结构化要塞搜索回执"
        if search.get("phase") != "frames_found":
            return False, "Bridge 没有确认搜索阶段已发现门框"
        if not isinstance(scan, dict) or scan.get("fresh") is not True or scan.get("stable") is not True:
            return False, "门框证据不是稳定的 fresh frame scan"
        if not self._s6_is_overworld(scan.get("dimension")):
            return False, "fresh frame scan 维度不是主世界"
        observation = data.get("observation")
        if not isinstance(observation, dict) or not self._s6_is_overworld(observation.get("dimension")):
            return False, "终态 observation 没有确认当前仍在主世界"
        if not self._s6_is_overworld(state.get("dimension")):
            return False, "Core 当前 observation 没有确认主世界维度"
        if not self._finite_position(search.get("position")):
            return False, "搜索回执缺少实际当前位置"
        scan_position = observation.get("position")
        if not self._finite_position(scan_position):
            return False, "终态 observation 缺少实际坐标"
        if not self._finite_position(state.get("position")):
            return False, "Core 当前 observation 缺少实际坐标"
        radius = scan.get("radius")
        try:
            radius_value = float(radius)
        except (TypeError, ValueError):
            return False, "fresh frame scan 半径无效"
        if not math.isfinite(radius_value) or not 1 <= radius_value <= 64:
            return False, "fresh frame scan 半径超出 1-64 格"
        frames = scan.get("frames")
        if not isinstance(frames, list) or not frames:
            return False, "没有实际门框坐标，不能认定找到要塞"
        if scan.get("line_of_sight") is not True:
            return False, "门框坐标缺少视线确认"
        if any(not self._finite_position(frame) for frame in frames):
            return False, "门框坐标无效"
        resume = (pending.get("arguments") or {}).get("resume_search")
        expected_search_id = resume.get("search_id") if isinstance(resume, dict) else None
        if expected_search_id and search.get("search_id") != expected_search_id:
            return False, "Bridge 回执属于不同的单次要塞搜索"
        previous = self.state.get("stronghold_search")
        previous_id = previous.get("search_id") if isinstance(previous, dict) else None
        if previous_id and search.get("search_id") not in {None, previous_id}:
            return False, "Bridge 回执与 Core 持久化的 search_id 不一致"
        if "corridor" in search or isinstance(resume, dict) and "corridor" in resume:
            if not self._verify_s6_corridor_receipt(pending, data, search):
                return False, "门框所在走廊缺少同一次投眼后的落脚回执"
        return True, f"fresh frame scan 在主世界观察到 {len(frames)} 个末地门框架坐标"

    def _verify_s6_corridor_receipt(self, pending: dict, data: dict, search: dict) -> bool:
        previous = (pending.get("arguments") or {}).get("resume_search")
        observed = _fresh_terminal_observation(pending, data)
        return bool(observed and observed.get("alive") is True and self._s6_is_overworld(observed.get("dimension"))
                    and verify_corridor_search(previous, search, observed.get("position")))

    def _restore_s6_corridor_progress(self, pending: dict, current: dict, terminal: dict | None = None) -> bool:
        previous = (pending.get("arguments") or {}).get("resume_search")
        if (self.goal.stage != "S6" or pending.get("tool") != "throw_eye" or not isinstance(previous, dict)
                or current.get("ready") is not True or current.get("alive") is not True
                or not self._s6_is_overworld(current.get("dimension")) or safety_holds_executor(current)):
            return False
        eye_count = (previous.get("eye_accounting") or {}).get("inventory_after")
        if type(eye_count) is not int or inventory_count(current.get("inventory") or {}, "ender_eye") != eye_count:
            return False
        candidates = [(terminal or {}).get("stronghold_search")]
        candidates.extend((entry.get("data") or {}).get("stronghold_search") for entry in reversed(pending.get("progress") or [])
                          if isinstance(entry, dict) and entry.get("phase") == "corridor_observed"
                          and entry.get("session_id") == pending.get("session_id"))
        for search in candidates:
            if not isinstance(search, dict) or search.get("phase") != "descend":
                continue
            if not verify_corridor_search(previous, search, current.get("position")):
                continue
            self.state["stronghold_search"] = {**search, "last_action_id": pending["action_id"]}
            self.state["pending_action"] = None
            self.state["status"] = "active"
            self.state["block_reason"] = ""
            self.state.setdefault("recovery", {}).update(needs_reconcile=False, reason="s6_corridor_footing_reobserved")
            history = self.state.setdefault("action_history", [])
            history.append({**pending, "reconciled_checkpoint": "s6_corridor_footing_reobserved", "resolved_at": time.time()})
            del history[:-128]
            self._save(task_status="active")
            return True
        return False

    def _record_s6_stronghold_success(self, pending: dict[str, Any], data: dict[str, Any]) -> None:
        search = data.get("stronghold_search")
        if not isinstance(search, dict):
            return
        context = dict(search)
        previous = self.state.get("stronghold_search")
        previous_id = previous.get("search_id") if isinstance(previous, dict) else None
        context["search_id"] = context.get("search_id") or previous_id or str(pending.get("action_id") or "")
        context["last_action_id"] = str(pending.get("action_id") or "")
        self.state["stronghold_search"] = context

    def _consume_s6_stronghold_partial(
        self,
        pending: dict[str, Any],
        status: str,
        data: dict[str, Any],
        detail: str,
    ) -> str | None:
        if self.goal.stage != "S6" or str(pending.get("tool") or "") != "throw_eye" or status not in {"partial", "preempted"}:
            return None
        raw = data.get("stronghold_search") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return None

        previous = self.state.get("stronghold_search")
        previous_id = previous.get("search_id") if isinstance(previous, dict) else None
        raw_id = raw.get("search_id")
        search_id = str(previous_id or raw_id or pending.get("action_id") or "")
        accounting = raw.get("eye_accounting")
        descent = raw.get("descent")
        evidence = raw.get("evidence")
        try:
            throw_count = int(accounting.get("throws_completed")) if isinstance(accounting, dict) else 0
            layers = int((descent or {}).get("layers_completed", 0))
            max_layers = int((descent or {}).get("max_layers", 0) or 0)
            segment_layers = int((descent or {}).get("segment_layers", 1) or 1)
        except (TypeError, ValueError):
            throw_count = 0
            layers = -1
            max_layers = 0
            segment_layers = 0
        if not isinstance(evidence, dict):
            evidence = {}
        phase = str(raw.get("phase") or "")
        valid = (
            raw.get("schema_version") == 1
            and bool(search_id)
            and phase in {"descend", "blocked", "bearing"}
            and isinstance(descent, dict)
            and throw_count >= 1
            and 0 <= layers <= S6_STRONGHOLD_MAX_DESCENT_LAYERS
            and 0 <= max_layers <= S6_STRONGHOLD_MAX_DESCENT_LAYERS
            and 1 <= segment_layers <= S6_STRONGHOLD_SEGMENT_LAYERS
            and layers <= max_layers
            and self._finite_position(raw.get("position"))
            and isinstance(evidence, dict)
        )
        if previous_id and raw_id not in {None, previous_id}:
            valid = False
        if phase == "bearing":
            limit = raw.get("throw_limit")
            scan = raw.get("scan") or {}
            valid = (valid and isinstance(limit, int) and 1 <= throw_count < limit <= 12
                     and evidence.get("kind") == "eye_bearing"
                     and self._finite_position(evidence.get("throw_origin"))
                     and self._finite_position(evidence.get("eye_position"))
                     and isinstance(scan, dict) and scan.get("fresh") is True and scan.get("stable") is True
                     and self._s6_is_overworld(scan.get("dimension")))
        if phase == "descend":
            valid = valid and max_layers > 0
            try:
                overhead_distance = float(evidence.get("horizontal_distance"))
            except (TypeError, ValueError):
                overhead_distance = math.inf
            valid = valid and evidence.get("kind") == "eye_overhead"
            valid = valid and self._finite_position(evidence.get("throw_origin"))
            valid = valid and self._finite_position(evidence.get("eye_position"))
            valid = valid and math.isfinite(overhead_distance) and 0 <= overhead_distance < 20
            scan = raw.get("scan")
            valid = valid and isinstance(scan, dict)
            if isinstance(scan, dict):
                scan_frames = scan.get("frames")
                valid = valid and scan.get("fresh") is True and scan.get("stable") is True
                valid = valid and self._s6_is_overworld(scan.get("dimension"))
                valid = valid and isinstance(scan_frames, list) and not scan_frames
                try:
                    scan_radius = float(scan.get("radius"))
                except (TypeError, ValueError):
                    scan_radius = math.inf
                valid = valid and math.isfinite(scan_radius) and 1 <= scan_radius <= 64
            estimate = raw.get("estimate")
            if estimate is not None:
                valid = valid and isinstance(estimate, dict)
                if isinstance(estimate, dict):
                    valid = valid and all(
                        self._finite_number(estimate.get(axis))
                        for axis in ("x", "z")
                    )
        if phase == "blocked" and evidence.get("kind") == "eye_overhead":
            try:
                overhead_distance = float(evidence.get("horizontal_distance"))
            except (TypeError, ValueError):
                overhead_distance = math.inf
            valid = valid and self._finite_position(evidence.get("throw_origin"))
            valid = valid and self._finite_position(evidence.get("eye_position"))
            valid = valid and math.isfinite(overhead_distance) and 0 <= overhead_distance < 20
        if valid and phase in {"descend", "blocked"} and evidence.get("kind") == "eye_overhead":
            valid = float(evidence["eye_position"]["y"]) <= float(evidence["throw_origin"]["y"]) + 0.25
        if raw.get("resume_allowed") is True:
            valid = valid and phase == "blocked" and evidence.get("kind") == "eye_overhead"
            valid = valid and max_layers > 0 and (layers < max_layers or "corridor" in raw)
            valid = valid and self._finite_position(raw.get("position"))
            scan = raw.get("scan")
            valid = valid and isinstance(scan, dict) and self._s6_is_overworld(scan.get("dimension"))

        resume = (pending.get("arguments") or {}).get("resume_search")
        if "corridor" in raw or isinstance(resume, dict) and "corridor" in resume:
            valid = valid and self._verify_s6_corridor_receipt(pending, data, raw)

        if valid:
            context = dict(raw)
            context["search_id"] = search_id
            context["last_action_id"] = str(pending.get("action_id") or "")
            context["descent"] = {
                **dict(descent),
                "layers_completed": layers,
                "max_layers": max_layers,
                "segment_layers": segment_layers,
            }
        else:
            context = dict(previous) if isinstance(previous, dict) else dict(raw)
            context.update({
                "schema_version": 1,
                "search_id": search_id or None,
                "phase": "blocked",
                "resume_allowed": False,
                "last_action_id": str(pending.get("action_id") or ""),
                "stop_reason": "partial_receipt_invalid_or_mismatched; 不会重投末影之眼",
            })
            if not self._finite_position(context.get("position")):
                observed = dict(self.state_provider() or {})
                if self._finite_position(observed.get("position")):
                    context["position"] = dict(observed["position"])

        item = {
            **pending,
            "status": status,
            "receipt_confirmed": True,
            "result_detail": str(detail or ""),
            "result_data": data,
            "resolved_at": time.time(),
        }
        history = self.state.setdefault("action_history", [])
        history.append(item)
        del history[:-128]
        self.state.pop("unresolved_action", None)
        self.state["pending_action"] = None
        self.state["stronghold_search"] = context
        if valid and "corridor" in raw:
            record_action_progress(self.state, {**pending, "receipt_confirmed": True}, data, item["resolved_at"])
        index = pending.get("step_index")
        if index is not None:
            self.state["method_index"] = max(int(self.state.get("method_index", 0)), int(index) + 1)
        recovery = self.state.setdefault("recovery", {})
        recovery.update({
            "needs_reconcile": False,
            "reason": "s6_stronghold_partial_consumed",
            "s6_explicit_search_resume": False,
        })
        if context.get("phase") in {"descend", "bearing"}:
            self.state["status"] = "active"
            self.state["block_reason"] = ""
            outcome = "continue"
        else:
            self.state["status"] = "blocked"
            self.state["block_reason"] = str(context.get("stop_reason") or "partial 搜索没有安全下探证据；不会重投末影之眼")
            outcome = "blocked"
        self._save()
        if self.task_id is not None:
            self.store.set_status(self.task_id, str(self.state["status"]))
            self.store.log_event(
                self.task_id,
                "s6_stronghold_partial_consumed",
                {
                    "action_id": pending.get("action_id"),
                    "search_id": context.get("search_id"),
                    "phase": context.get("phase"),
                    "throws_completed": (context.get("eye_accounting") or {}).get("throws_completed"),
                    "layers_completed": (context.get("descent") or {}).get("layers_completed"),
                    "corridor_cells": len((context.get("corridor") or {}).get("visited") or []),
                },
            )
        return outcome

    @staticmethod
    def _effect_class(tool: str, declared: str = "") -> str:
        return action_effect_class(tool, declared)

    def _resolve_interrupted_action(
        self,
        pending: dict[str, Any],
        status: str,
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> bool:
        """以当前观察核对终态中断；无证据的不可重放动作转为持久 blocked。"""
        action_id = str(pending.get("action_id") or "")
        if action_id and self.task_id is not None and self.store.has_action_outcome(self.task_id, action_id):
            if (self.state.get("pending_action") or {}).get("action_id") == action_id:
                self.state["pending_action"] = None
                self.state.setdefault("recovery", {})["needs_reconcile"] = False
                self._save()
            return True
        tool = str(pending.get("tool") or "")
        expected = pending.get("expected_condition") or {"type": "always"}
        current = dict(self.state_provider() or state)
        if expected.get("type") == "result_event":
            event = str(expected.get("event") or "")
            verified = bool(event and self.task_id is not None and self.store.has_event(self.task_id, "goal_event", event))
            if not verified:
                verified, reason = self.verifier.check(expected, current, data)
            else:
                reason = f"事件已由目标日志确认：{event}"
        elif expected.get("type") == "always":
            if self.goal.stage == "S6" and tool == "throw_eye":
                verified, reason = self._verify_s6_stronghold_frames(pending, data, current)
            else:
                verified, reason = False, "方法只有动作完成条件，没有可观察后置证据"
        else:
            verified, reason = self._verify_pending_method_condition(
                expected, current, pending, status, data
            )

        safety = data.get("safety_interruption") or {}
        iron_work = (tool == "explore_mining_site"
                     or (tool == "mine_collect" and (pending.get("arguments") or {}).get("block") in {"iron_ore", "deepslate_iron_ore"})
                     or (tool == "strip_mine" and (pending.get("arguments") or {}).get("target") in {"iron_ore", "deepslate_iron_ore"}))
        s3_water = (self.goal.stage == "S3" and status == "preempted" and iron_work
                    and pending.get("receipt_confirmed") is True and isinstance(safety, dict)
                    and safety.get("event") == "low_oxygen" and bool(safety.get("safety_action_id")))
        if s3_water:
            location = safety.get("position") or {}
            baseline = self._dispatch_action_baseline(pending)
            usable, _ = self._state_usable(state, after=baseline) if baseline else (False, "")
            if (not usable or state.get("session_id") != pending.get("session_id")
                    or not all(isinstance(location.get(a), (int, float)) and math.isfinite(location[a]) for a in "xyz")):
                self.state["pending_action"] = pending
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "await_fresh_low_oxygen_observation"})
                self.state["status"] = "waiting"
                self.state["block_reason"] = "低氧抢占后等待同 session 新鲜安全观察"
                self._save()
                return False
            self._record_s3_ore_outcome(pending, status, state, "低氧安全抢占")
            self.state["s3_low_oxygen_relocation_required"] = True
            ledger = self.state.setdefault("s3_ore_avoid_positions", [])
            hazard = {a: float(location[a]) for a in "xyz"}
            ledger.append(hazard)
            hazards = self.state.setdefault("s3_mining_hazards", [])
            hazards.append(hazard)
            del hazards[:-128]
            for position in ((data.get("relocation") or {}).get("attempted_positions") or []):
                if isinstance(position, dict) and all(isinstance(position.get(a), (int, float)) and math.isfinite(position[a]) for a in "xyz"):
                    ledger.append({a: float(position[a]) for a in "xyz"})
            del ledger[:-128]
            self.state["s3_last_low_oxygen"] = {"action_id": action_id, "safety": dict(safety), "observation": dict(state)}
        if status == "preempted":
            self._count_preempted_action()
        terminal_observation = data.get("observation")
        if not isinstance(terminal_observation, dict):
            terminal_observation = current
        history_item = {
            **pending,
            "status": status,
            "result_detail": str(pending.get("result_detail") or data.get("detail") or ""),
            "resolved_at": time.time(),
            "result_data": data,
            "terminal_observation": terminal_observation,
        }
        action_history = self.state.setdefault("action_history", [])
        already_in_history = self._method_stage == "S4" and any(
            isinstance(entry, dict) and str(entry.get("action_id") or "") == action_id
            for entry in action_history
        )
        if not already_in_history:
            action_history.append(history_item)
            if self.goal.stage == "S5":
                record_obsidian_trip(self.state, history_item, data)
        self.state["pending_action"] = None
        recovery = self.state.setdefault("recovery", {})

        observed_recovery = self._late_action_recovery(history_item, current)
        if not verified:
            observed_recovery = self._recover_dragon_combat_window(history_item, current, observed_recovery)
        waiting_for_cover = self._hold_blaze_preemption(history_item, current)
        resolved_status = "waiting" if waiting_for_cover else "active"
        resolved_reason = FORTRESS_SAFETY_WAIT_REASON if waiting_for_cover else ""
        if verified or observed_recovery:
            evidence = {"action_id": action_id, "tool": tool, "status": status, "condition": reason,
                        "expected_condition": expected, "reconciled": True, "verified": verified,
                        "receipt_confirmed": pending.get("receipt_confirmed") is True,
                        "observation_session_id": current.get("session_id"), "observation_revision": current.get("revision"),
                        "terminal_revision": terminal_observation.get("revision") if isinstance(data.get("observation"), dict) else None}
            if expected.get("type") == "inventory" and isinstance(current.get("inventory"), dict):
                evidence["observed_items"] = {item: inventory_count(current["inventory"], item) for item in expected.get("items", {})}
            if verified:
                self._record_s4_action_outcomes(pending, status, current, data)
                if self.goal.stage == "S6" and tool == "throw_eye":
                    self._record_s6_stronghold_success(pending, data)
                self._advance_after_success(pending, data)
                recovery.update(needs_reconcile=False, reason=f"{status}_condition_observed")
                event = "goal_action_finished"
            else:
                evidence["recovery_reason"] = observed_recovery
                recovery.update(needs_reconcile=False, reason=observed_recovery)
                event = "goal_action_recovered"
            if observed_recovery == "dragon_window_waiting":
                resolved_status, resolved_reason = "waiting", "等待同一条末影龙的新安全战斗窗口"
            elif observed_recovery == "dragon_window_no_progress":
                self._save(action_outcome=(event, evidence))
                self._block("dragon_window_no_progress", "同一条龙在续战窗口未出现更低血线，保留原目标")
                return False
            self.state.update(status=resolved_status, block_reason=resolved_reason)
            self._save(action_outcome=(event, evidence))
            if verified and self.task_id is not None:
                self._mark_reconciliation_active()
            return True

        if s3_water or self._recover_s4_interrupted_mining(history_item, state) or self._recover_s4_mining_threat(history_item) or self._effect_class(tool, str(pending.get("effect_class") or "")) == "replan":
            recovery.update({"needs_reconcile": False, "reason": f"{status}_replanned_from_observation"})
            self.state.update(status=resolved_status, block_reason=resolved_reason)
            self._save()
            if self.task_id is not None:
                self._mark_reconciliation_active()
                self.store.log_event(
                    self.task_id,
                    "interrupted_action_replanned",
                    {"action_id": action_id, "tool": tool, "status": status, "condition": reason},
                )
            return True

        safe_stop_handled, is_new_safe_stop = self._record_s4_safe_stop(
            pending, status, data
        )
        if safe_stop_handled:
            if is_new_safe_stop:
                self._mark_attempt(str(pending.get("method_key") or tool))
            recovery.update({"needs_reconcile": False, "reason": "known_terminal_s4_safe_stop_replanned"})
            self.state["status"] = "active"
            self.state["block_reason"] = ""
            self._save()
            if self.task_id is not None:
                self._mark_reconciliation_active()
                self.store.log_event(
                    self.task_id,
                    "goal_action_terminal_s4_safe_stop_replanned",
                    {"action_id": action_id, "tool": tool, "status": status},
                )
            return True

        s3_iron_route = (
            self.goal.stage == "S3"
            and tool == "strip_mine"
            and (pending.get("arguments") or {}).get("target") in {"iron_ore", "deepslate_iron_ore"}
            and (pending.get("method_key") == "plan:s3:0" or str(pending.get("method_key") or "").startswith("s3:ore_expose:"))
        )
        if s3_iron_route and status in {"blocked", "failed"} and pending.get("receipt_confirmed") is True:
            detail = str(pending.get("result_detail") or data.get("detail") or data.get("reason") or reason)
            self.state["last_s3_mining_failure"] = {
                "action_id": action_id,
                "status": status,
                "detail": detail,
                "data": data,
                "terminal_observation": terminal_observation,
            }
            if str(pending.get("method_key") or "").startswith("s3:ore_expose:"):
                self.state["s3_ore_expose_used"] = max(int(self.state.get("s3_ore_expose_used", 0)), int(str(pending["method_key"]).rsplit(":", 1)[-1]))
                self.state["s3_ore_no_progress"] = max(1, int(self.state.get("s3_ore_no_progress", 0)))
            recovery.update({"needs_reconcile": False, "reason": "known_terminal_s3_stripmine_replanned_from_observation"})
            self.state["status"] = "active"
            self.state["block_reason"] = ""
            self._save()
            if self.task_id is not None:
                self._mark_reconciliation_active()
                self.store.log_event(
                    self.task_id,
                    "goal_action_terminal_failure_replanned",
                    {"action_id": action_id, "tool": tool, "status": status, "detail": detail[:240], "reason": data.get("reason", "")},
                )
            return True

        self.state["unresolved_action"] = {
            "action_id": action_id,
            "tool": tool,
            "status": status,
            "effect_class": "non_replayable",
            "reason": reason,
            "result_detail": str(pending.get("result_detail") or ""),
            "result_data": data,
            "terminal_observation": terminal_observation,
            "receipt_confirmed": bool(pending.get("receipt_confirmed")),
        }
        self.state["status"] = "blocked"
        self.state["block_reason"] = f"interrupted_non_replayable_action:{tool}:{action_id}:{reason}"
        recovery.update({"needs_reconcile": False, "reason": "interrupted_non_replayable_action"})
        self._save()
        if self.task_id is not None:
            self.store.set_status(self.task_id, "blocked")
            self.store.log_event(
                self.task_id,
                "interrupted_action_blocked",
                {"action_id": action_id, "tool": tool, "status": status, "condition": reason},
            )
        return False

    async def _execute_step(self, step: StepSpec, method_key: str, step_index: int | None) -> str:
        strategy, self._strategy_selection = self._strategy_selection, None
        self._strategy_admission_retry = None
        counters = self.state.get("counters") or {}
        if int(counters.get("recovery_budget_version", 0) or 0) < RECOVERY_BUDGET_VERSION:
            self._initialize_recovery_budgets()
        if self._transport_recovery_budget_exhausted():
            self._block_transport_recovery_budget(method_key=method_key)
            return "blocked"
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        counters.setdefault("attempts", {})
        counters.setdefault("method_failures", {})
        if self._method_failure_count(method_key) >= self.goal.budget.max_attempts_per_method:
            self._block(
                "budget_method_attempts",
                f"方法 {method_key} 已达到物理失败次数上限 {self._method_failure_count(method_key)}/{self.goal.budget.max_attempts_per_method}",
            )
            return "blocked"
        action_id = uuid.uuid4().hex[:12]
        state_before = dict(self.state_provider() or {})
        if strategy and (method_key != f"{strategy.original_method}:{strategy.candidate}" or step != strategy.step
                         or not self._strategy_admission_matches(strategy, state_before)):
            if strategy.retry_of_action_id:
                return "retry"
            strategy = None
        dragon_window = self.state.get("s6_dragon_window") or {}
        dragon_retry = step.tool == "fight_dragon" and dragon_window.get("waiting") is True
        if dragon_retry and not self._new_safe_dragon_opportunity(state_before, dragon_window):
            return "retry"
        recovery = self.state.get("cognitive_checkpoint") or {}
        diagnosis = recovery.get("diagnosis_attempt") or {}
        is_probe = (method_key == diagnosis.get("method_key")
                    and step.verify.get("type") in {COGNITIVE_OBSERVATION, FORTRESS_RECOVERY_SURVEY})
        if is_probe and (state_before.get("session_id") != diagnosis["session_id"]
                         or not diagnosis_ready(state_before, self.state)):
            return "retry"
        s6_admission_baseline = ((state_before, self._s6_reflex_generation)
                                 if self.goal.stage == "S6" and step.tool == "fight_dragon" else None)
        survey_site = None
        if step.verify.get("type") == FORTRESS_RECOVERY_SURVEY:
            survey_site = fortress_survey_site(state_before)
            if not survey_site or state_before["nether_footing"] != step.verify["origin"]:
                return "retry"
        if self.state.get("pending_respawn") is not None:
            usable, reason = self._state_usable(state_before)
            if not usable or state_before.get("ready") is not True:
                self.state.update(status="dead", block_reason=reason)
                self._save(task_status="dead")
                return "dead"
        pending = {
            "action_id": action_id,
            "goal_id": self.goal.goal_id,
            "method_id": self.goal.method_id,
            "method_key": method_key,
            "step_index": step_index,
            "tool": step.tool,
            "arguments": dict(step.arguments),
            "timeout_s": float(step.timeout_s),
            "expected_condition": dict(step.verify),
            "effect_class": self._effect_class(step.tool, step.effect_class),
            "session_id": state_before.get("session_id", ""),
            "revision": state_before.get("revision"),
            "started_at": time.time(),
            "status": "running",
            "method_key": method_key,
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
        bind_original_attempt(self.state, pending, state_before)
        followup = (pending.get("cognitive_followup") or {}).get("evidence") or {}
        epoch = (state_before.get("executor") or {}).get("epoch")
        if (self.goal.stage == "S5" and self.state.get("autonomy") and step.tool == "collect_blaze_rods"
                and method_key == followup.get("original_method")
                and (followup.get("accepted_condition") or {}).get("type") == "cognitive_fortress_move"
                and type(epoch) is int and isinstance(state_before.get("inventory"), dict)
                and (site := fortress_survey_site(state_before))):
            pending["blaze_followup_admission"] = {
                "site": site, "inventory": dict(state_before["inventory"]), "epoch": epoch,
                "health": state_before["health"], "step": asdict(step),
            }
        if self.goal.stage == "S5" and step.tool == "collect_obsidian":
            pending["baseline_obsidian"] = inventory_count(state_before.get("inventory") or {}, "obsidian")
        if self.goal.stage == "S5" and method_key.startswith("s5:water_surface:"):
            pending["baseline_position"] = dict(state_before.get("position") or {})
        if (step.verify.get("type") in {"cognitive_relocation", "cognitive_fortress_move"} or (self.goal.stage in {"S2", "S3", "S4", "S5", "S6"} and step.tool == "explore_mining_site")
                or step.verify.get("type") in {"s4_water_bypass", "s4_ledge_bypass", "s5_shaft_displacement", "s4_depth_reached"}
                or step.verify.get("site") == "s5_nether_portal_approach"
                or (self.goal.stage == "S5" and step.tool == "strip_mine" and step.verify.get("dimension") == "the_nether")):
            pending["baseline_position"] = dict(state_before.get("position") or {})
        if step.verify.get("type") == "s4_depth_reached":
            pending["baseline_connected_land"] = (state_before.get("surface_access") or {}).get("connected_land") is True
        if self.goal.stage in {"S5", "S6"} and step.tool == "hunt_material":
            pending["baseline_position"] = dict(state_before.get("position") or {})
        if self.goal.stage == "S3" and step.tool == "mine_collect" and (step.arguments.get("block") in {"iron_ore", "deepslate_iron_ore"}):
            pending["baseline_raw_iron"] = inventory_count(state_before.get("inventory") or {}, "raw_iron")
        if self.goal.stage == "S3" and step.tool == "mine_collect" and step.arguments.get("block") in {*S3_OVERWORLD_WOOD_LOGS, "wood_log"}:
            pending["wood_search_context"] = _s3_wood_search_context(state_before)
        if self._method_stage == "S4" and step.tool == "mine_collect":
            block = str(step.arguments.get("block") or "")
            if block == "diamond_ore":
                pending["baseline_health"] = state_before.get("health")
                pending["baseline_diamond_count"] = inventory_count(
                    state_before.get("inventory") or {}, "diamond"
                )
            elif block in {*S3_OVERWORLD_WOOD_LOGS, "wood_log"}:
                pending["baseline_wood_count"] = inventory_count(
                    state_before.get("inventory") or {}, block
                )
                pending["wood_search_context"] = _s3_wood_search_context(state_before)
        self.state["pending_action"] = pending
        self.state["status"] = "active"
        self.state["block_reason"] = ""
        if dragon_retry:
            dragon_window.update(waiting=False, used=True)
        if monitor := self.state.get("autonomy"):
            remaining = monitor["hard_deadline_at"] - time.time()
            if remaining < 5 or max(counters["actions"], monitor["dispatches"]) >= self.state["budget"]["hard_actions"]:
                self.state["pending_action"] = None
                self._block("budget_hard_limit", "已到达动作总数上限或剩余时间不足以准入 Bridge 动作")
                return "blocked"
            if step.tool == "hunt_material" and step.arguments.get("item"):
                monitor["objective"] = step.arguments["item"]
            pending.update(budget_phase=monitor["phase"], progress_before=monitor["verified_progress"],
                           baseline_position=dict(state_before.get("position") or {}))
            step = replace(step, timeout_s=min(step.timeout_s, remaining))
            pending["timeout_s"] = step.timeout_s
            monitor["dispatches"] += 1
        if survey_site:
            surveyed = self.state.setdefault("s5_recovery_survey_sites", [])
            if survey_site not in surveyed:
                pending["fortress_survey_reservation"] = survey_site
                surveyed.append(survey_site)
                pending["fortress_survey_trimmed"] = surveyed[:-32]
                del surveyed[:-32]
        if method_key.startswith("s3:wood_after_relocation:"):
            probed = self.state.setdefault("s3_wood_probed_moves", [])
            probed.append(method_key.rsplit(":", 1)[-1])
            del probed[:-32]
            stock = state_before.get("inventory") or {}
            pending["s3_probe_wood_stock"] = {name: inventory_count(stock, name) for name in S3_OVERWORLD_WOOD_LOGS}
        if method_key.startswith("s3:craft_recovered_wood:"):
            self.state.pop("s3_recovered_wood", None)
        self.state["counters"]["actions"] = int(counters.get("actions", 0)) + 1
        if step.verify.get("mining_threat") and self.state.get("mining_threat_hold"):
            self.state["mining_threat_hold"]["retreat_action_id"] = action_id
        if step.verify.get("wool_search_threat") and self.state.get("s2_wool_threat_hold"):
            self.state["s2_wool_threat_hold"]["retreat_action_id"] = action_id
        respawn = self.state.pop("pending_respawn", None)
        if respawn is not None:
            # 首个经过准入的新动作和任务总表一起提交；普通观察与后续派发不写任务总表。
            if respawn.get("lifecycle_id"):
                self.state["last_respawn_lifecycle_id"] = respawn["lifecycle_id"]
            self._save(task_status="active")
        else:
            self._save()
        if goal_state_blocks_automatic_transition(self.state["status"]):
            return "cancelled" if self.state["status"] == "paused_by_user" else self.state["status"]
        action_event = {key: pending[key] for key in ("action_id", "goal_id", "method_id", "method_key", "tool", "arguments", "session_id", "revision")}
        cognitive = pending.get("cognitive_recovery") or pending.get("cognitive_probe")
        if cognitive:
            action_event.update(event_key=cognitive.get("event_key"), request_id=cognitive.get("request_id"),
                                diagnosis_request_id=cognitive.get("diagnosis_request_id"))
        action_event.update(pending.get("strategy_selection") or {})
        self.store.log_event(self.task_id, "goal_action_started", action_event)
        try:
            outcome = await self._dispatch_step(step, action_id)
        except asyncio.CancelledError:
            pending["status"] = "unknown"
            self.state["status"] = "recovering"
            self.state["block_reason"] = "Core 等待动作中断，保留 action_id 待 Bridge 对账"
            self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "await_cancelled"})
            self._save()
            raise
        except Exception as error:
            status = str(getattr(error, "status", "failed"))
            action_id = str(getattr(error, "action_id", "") or action_id)
            data = dict(getattr(error, "data", {}) or {})
            pending["action_id"] = action_id
            pending["status"] = status
            pending["receipt_confirmed"] = bool(getattr(error, "receipt_confirmed", False))
            pending["result_data"] = data
            pending["result_detail"] = str(error)
            self._persist_cognitive_terminal(pending)
            if status in {"partial", "preempted"} and pending["receipt_confirmed"] is True:
                consumed = self._consume_s6_stronghold_partial(pending, status, data, str(error))
                if consumed is not None:
                    return "done" if consumed == "continue" else "blocked"
            if status == "blocked":
                admission_outcome = await self._handle_admission_rejection(
                    pending, data, method_key, s6_admission_baseline=s6_admission_baseline, strategy_selection=strategy,
                )
                if admission_outcome is not None:
                    return admission_outcome
            if getattr(error, "receipt_confirmed", False) and status != "unknown":
                self._reset_admission_retry_streak(method_key)
            if status == "preempted":
                pending["status"] = "preempted"
                pending["result_data"] = data
                pending["result_detail"] = str(error)
                self.state["pending_action"] = pending
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "preempted"})
                self._save()
                return "preempted"
            if status in {"dead", "disconnected", "unknown"}:
                pending["action_id"] = action_id
                pending["status"] = status
                pending["result_data"] = data
                self.state["status"] = status if status != "unknown" else "unknown"
                self.state["block_reason"] = f"{status}:{step.tool}:{action_id}"
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": status})
                self._save(task_status=status)
                return status
            if status == "cancelled":
                pending["status"] = "cancelled"
                pending["result_data"] = data
                pending["result_detail"] = str(error)
                if self._stop_requested:
                    self.state["pending_action"] = pending
                    self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "user_stop"})
                    self.stop("user_stop")
                    return "cancelled"
                self.state["pending_action"] = pending
                self.state["status"] = "active"
                self.state["block_reason"] = "Bridge 确认动作取消，等待新观察后重评"
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "cancelled"})
                self._save()
                return "preempted"
            self.state["pending_action"] = None
            if self._effect_class(step.tool, step.effect_class) != "replan":
                current = dict(self.state_provider() or {})
                if self._resolve_interrupted_action(pending, status, current, data):
                    return "done"
                return "blocked"
            current = dict(self.state_provider() or {})
            if pending.get("receipt_confirmed") is True:
                self._record_known_terminal_failure(pending, status, current, data, str(error))
            else:
                self._record_s3_ore_outcome(pending, status, current, str(error))
            self._mark_attempt(method_key, pending=pending)
            self.state["status"] = "active"
            self.state["block_reason"] = str(error)
            self._save()
            self.store.log_event(self.task_id, "goal_action_failed", {"action_id": action_id, "tool": step.tool, "status": status, "detail": str(error)[:240]})
            return self._retry_or_block_method(method_key, str(error), step)

        if isinstance(outcome, ActionResult):
            status = outcome.status or ("succeeded" if outcome.ok else "failed")
            data = outcome.data
            action_id = outcome.action_id or action_id
            detail = outcome.detail
            pending["action_id"] = action_id
            pending["status"] = status
            pending["receipt_confirmed"] = status != "unknown"
            pending["result_data"] = data
            pending["result_detail"] = detail
            self._persist_cognitive_terminal(pending)
        else:
            status = "succeeded"
            data = {}
            detail = str(outcome)
            pending["receipt_confirmed"] = True
            pending["result_data"] = data
            pending["result_detail"] = detail
        if status == "blocked":
            admission_outcome = await self._handle_admission_rejection(
                pending, data, method_key, s6_admission_baseline=s6_admission_baseline, strategy_selection=strategy,
            )
            if admission_outcome is not None:
                return admission_outcome
        if status != "unknown":
            # ActionResult 是 Bridge 的真实回执；它打断 stale admission 连续计数。
            self._reset_admission_retry_streak(method_key)
        if status == "preempted":
            consumed = self._consume_s6_stronghold_partial(pending, status, data, detail)
            if consumed is not None:
                return "done" if consumed == "continue" else "blocked"
            pending["status"] = "preempted"
            pending["result_data"] = data
            pending["result_detail"] = detail
            self.state["pending_action"] = pending
            self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "preempted"})
            self._save()
            return "preempted"
        if status in {"dead", "disconnected", "unknown"}:
            pending["action_id"] = action_id
            pending["status"] = status
            self.state["status"] = status
            self.state["block_reason"] = f"{status}:{step.tool}:{action_id}"
            self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": status})
            self._save(task_status=status)
            return status
        if status == "partial":
            consumed = self._consume_s6_stronghold_partial(pending, status, data, detail)
            if consumed is not None:
                return "done" if consumed == "continue" else "blocked"
        if status in {"failed", "blocked", "cancelled"} or not getattr(outcome, "ok", True):
            if status == "cancelled":
                pending["status"] = "cancelled"
                pending["result_data"] = data
                pending["result_detail"] = detail
                if self._stop_requested:
                    self.state["pending_action"] = pending
                    self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "user_stop"})
                    self.stop("user_stop")
                    return "cancelled"
                self.state["pending_action"] = pending
                self.state["status"] = "active"
                self.state["block_reason"] = "Bridge 确认动作取消，等待新观察后重评"
                self.state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "cancelled"})
                self._save()
                return "preempted"
            self.state["pending_action"] = None
            if self._effect_class(step.tool, step.effect_class) != "replan":
                current = dict(self.state_provider() or {})
                if self._resolve_interrupted_action(pending, status, current, data):
                    return "done"
                return "blocked"
            current = dict(self.state_provider() or {})
            self._record_known_terminal_failure(pending, status, current, data, detail)
            self.state["pending_action"] = None
            self._mark_attempt(method_key, pending=pending)
            self.state["block_reason"] = f"{step.tool}:{status}:{detail[:180]}"
            self._save()
            self.store.log_event(self.task_id, "goal_action_failed", {"action_id": action_id, "tool": step.tool, "status": status})
            return self._retry_or_block_method(method_key, self.state["block_reason"], step)

        if (
            self._method_stage == "S4"
            and status == "succeeded"
            and step.tool == "strip_mine"
            and step.verify.get("type") == "s4_depth_reached"
        ):
            latest_state = dict(self.state_provider() or {})
            fresh = await self._wait_for_s4_depth_observation(
                pending, status, latest_state, data
            )
            if fresh is None:
                self._defer_s4_depth_action(pending)
                return "waiting"

        latest = dict(self.state_provider() or {})
        pending["status"] = status
        pending["result_data"] = data
        pending["result_detail"] = detail
        if step.verify.get("type") == "result_event":
            verified, reason = self.verifier.check(step.verify, latest, data)
        elif step.verify.get("type") == "always":
            if self.goal.stage == "S6" and step.tool == "throw_eye":
                verified, reason = self._verify_s6_stronghold_frames(pending, data, latest)
            else:
                verified, reason = status == "succeeded", f"Bridge status={status}"
        else:
            verified, reason = self._verify_pending_method_condition(
                step.verify, latest, pending, status, data
            )
        if not verified:
            self.state["pending_action"] = None
            record_original_attempt(self.store, self.task_id, self.state, pending, data)
            record_action_progress(self.state, pending, data, time.time())
            if step.verify.get("site") in {_S5_FLINT_SURFACE, S5_FURNACE_RETREAT} and pending.get("receipt_confirmed") is True:
                # 寻路可能只确认水平接近。保留未达站位的实测回执，下一轮选阶梯或其它路径。
                history = self.state.setdefault("action_history", [])
                if not any(row.get("action_id") == action_id for row in history):
                    history.append({**pending, "status": "failed", "reported_status": status,
                                    "verification_error": reason, "resolved_at": time.time()})
                    del history[:-128]
            if (
                self.goal.stage == "S6"
                and step.tool == "throw_eye"
                and self._effect_class(step.tool, step.effect_class) != "replan"
            ) or (status == "partial" and self._effect_class(step.tool, step.effect_class) != "replan"):
                self._resolve_interrupted_action(pending, status, latest, data)
                return "blocked"
            self._record_s3_ore_outcome(pending, status, latest, reason)
            self._record_s4_action_outcomes(pending, status, latest, data)
            self._mark_attempt(method_key, pending=pending)
            self.state["block_reason"] = f"动作完成但观察条件未满足：{reason}"
            self._save()
            self.store.log_event(self.task_id, "goal_method_condition_missing", {"action_id": action_id, "tool": step.tool, "reason": reason})
            return self._retry_or_block_method(method_key, self.state["block_reason"], step)

        self._record_s4_action_outcomes(pending, status, latest, data)
        self.state["pending_action"] = None
        if self.goal.stage == "S6" and step.tool == "throw_eye":
            self._record_s6_stronghold_success(pending, data)
        self._advance_after_success(pending, data)
        if step_index is not None and self.goal.stage != "S2":
            self.state["method_index"] = max(int(self.state.get("method_index", 0)), step_index + 1)
        if self.goal.stage == "S2" and step.tool == "sleep_safe":
            now = dict(self.state_provider() or {})
            if _is_day(now) is True and now.get("alive") is True:
                self.state["sleep_confirmed"] = True
        if self.goal.stage == "S2" and step.tool == "wait_for_day":
            now = dict(self.state_provider() or {})
            try:
                health = float(now.get("health", 0))
            except (TypeError, ValueError):
                health = 0.0
            if _is_day(now) is True and now.get("alive") is True and math.isfinite(health) and health > 0:
                self.state["guarded_night_confirmed"] = True
        self.state["block_reason"] = ""
        finished = {"action_id": action_id, "tool": step.tool, "status": status, "condition": reason}
        if cognitive:
            finished.update(event_key=cognitive.get("event_key"), request_id=cognitive.get("request_id"),
                            diagnosis_request_id=cognitive.get("diagnosis_request_id"))
        self._save(action_outcome=("goal_action_finished", finished))
        return "done"

    def _verify_method_condition(
        self, condition: dict[str, Any], state: dict[str, Any]
    ) -> tuple[bool, str]:
        kind = condition.get("type")
        if kind == "inside_shelter":
            ok = (state.get("shelter") or {}).get("inside") is True
            return ok, "角色已进入庇护所" if ok else "角色尚未进入庇护所"
        if kind == "sealed_camp":
            shelter = state.get("shelter") or {}
            ok = shelter.get("sealed") is True and shelter.get("inside") is True
            return ok, "已在封闭营地内" if ok else "尚未确认角色在封闭营地内"
        if kind == "outside_shelter":
            ok = (state.get("shelter") or {}).get("inside") is not True
            return ok, "角色已离开庇护所" if ok else "角色仍在庇护所内"
        if self._method_stage == "S4" and kind == "s4_depth_reached":
            return verify_s4_depth_reached(condition, state)
        if self.goal.stage == "S2":
            if kind == "shelter":
                ok = _shelter_structurally_ready(state)
                return ok, "庇护所结构已逐格封闭" if ok else "庇护所尚未逐格封闭"
            if kind == "bed_inside":
                ok = _bed_inside(state)
                return ok, "庇护所内床位已观察到" if ok else "庇护所内未观察到床位"
        return self.verifier.check(condition, state)

    def _count_preempted_action(self) -> None:
        counters = self.state.setdefault("counters", {"actions": 0, "attempts": {}})
        counters["actions"] = max(0, int(counters.get("actions", 0)) - 1)

    async def _dispatch_step(self, step: StepSpec, action_id: str) -> Any:
        try:
            parameters = inspect.signature(self.dispatch).parameters
        except (TypeError, ValueError):
            parameters = {}
        kwargs = {
            "action_id": action_id,
            "goal_id": self.goal.goal_id,
            "intent_id": f"{self.goal.goal_id}:{self.state.get('method_index', 0)}:{step.tool}",
            "origin": "goal",
        }
        accepts_kwargs = any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values())
        supported = {key: value for key, value in kwargs.items() if accepts_kwargs or key in parameters}
        positional = len(parameters)
        if positional >= 3 or accepts_kwargs:
            return await self.dispatch(step.tool, dict(step.arguments), step.timeout_s, **supported)
        return await self.dispatch(step.tool, dict(step.arguments), **supported)
