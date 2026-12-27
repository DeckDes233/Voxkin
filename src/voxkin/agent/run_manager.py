from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Any, Awaitable, Callable

from voxkin.agent.cognitive_recovery import fortress_safety_wait_ready
from voxkin.agent.plans import AUX_PLANS, PLANS
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.exploration_intent import (
    EXPLORE_FINAL,
    EXPLORE_STAGE,
    EXPLORE_TITLE,
    ExploreConflict,
    ExploreIntent,
    ExploreTurnExpired,
    explore_goal,
    explore_view,
    normalize_direction,
    redirect_explore,
    world_identity,
)
from voxkin.agent.exploration_policy import ExplorePolicy
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import (
    GOAL_AUTO_TERMINAL_STATES,
    goal_for_stage,
    goal_state_blocks_automatic_transition,
    hard_goal_budget_exhausted,
    inventory_count,
    is_goal_budget_paused,
)
from voxkin.agent.progress import is_complete, stage_by_id
from voxkin.agent.progress_budget import SURVIVAL_SHELTER_READY, reopen_s2_survival_window, s2_wool_recovery_ready
from voxkin.agent.progress_monitor import absolute_deadline
from voxkin.agent.recovery_evidence import confirmed_blaze_safety_preemption, confirmed_dragon_combat_window
from voxkin.agent.runlog import RunLogger
from voxkin.agent.runner import StepSpec, TaskRunner, Verifier
from voxkin.agent.tasks import Task, TaskStore
from voxkin.bridge.protocol import ActionResult, safety_holds_executor
from voxkin.studio_dashboard import task_dashboard

Dispatch = Callable[..., Awaitable[Any]]
Announce = Callable[[str], Awaitable[None]]
StateProvider = Callable[[], dict[str, Any]]


def _display_fields(record: dict | None, *fields: str) -> dict | None:
    if record is None:
        return None
    return {field: record[field] for field in fields if field in record}


class RunManager:
    """把 TaskRunner 接到 Core：启动、查询、取消一次阶段演练。"""

    def __init__(
        self,
        dispatch: Dispatch,
        state_provider: StateProvider,
        announce: Announce,
        store: TaskStore,
        runs_dir: Path | str = "runs",
        action_status: Callable[..., Awaitable[Any]] | None = None,
        state_age_provider: Callable[[], float] | None = None,
        cancel_actions: Callable[[str], Awaitable[list[str]]] | None = None,
        brain_factory: Callable[[], DecisionBrain] | None = None,
        interrupts_enabled: bool | None = None,
        cancel_action: Callable[..., Awaitable[bool]] | None = None,
    ) -> None:
        self._dispatch = dispatch
        self._action_status = action_status
        self._state_age_provider = state_age_provider
        self._cancel_actions = cancel_actions
        self._cancel_action = cancel_action
        self._brain_factory = brain_factory
        self._interrupts_enabled = interrupts_enabled
        self._state_provider = state_provider
        self._announce = announce
        self._store = store
        self._runs_dir = Path(runs_dir)
        self._runner: TaskRunner | None = None
        self._goal_supervisor: GoalRuntime | None = None
        self._explore_control = asyncio.Lock()
        self._stop_generation = 0
        self._observation_event = asyncio.Event()
        self._goal_starting = False
        self._goal_launch_task: asyncio.Task | None = None
        self._auto_resume_key: tuple[int, str, int | None] | None = None
        self._task: asyncio.Task | None = None
        self._stage = ""
        self._task_id: int | None = None
        self._started_at: float = 0.0
        self._result: dict[str, Any] | None = None
        self._death_task: asyncio.Task | None = None
        self._death_context: dict[str, Any] | None = None
        self._pending_death_task_id: int | None = None
        self._last_death_lifecycle_id = ""
        self._recent_lifecycles: deque[tuple[str, str]] = deque(maxlen=64)
        self._queue_waiting = store.has_queued_runs()
        self._closed = False

    @property
    def running(self) -> bool:
        return self._goal_starting or (self._task is not None and not self._task.done())

    @property
    def current_task_id(self) -> int | None:
        return self._task_id

    def goal_outcome(self, task_id: int) -> tuple[str, str]:
        checkpoint = self._store.load_goal_state(task_id) or {}
        return checkpoint.get("status") or "", checkpoint.get("block_reason") or ""

    def _explore_checkpoint(self, goal_id: int) -> dict[str, Any]:
        task = self._store.get_task(goal_id)
        checkpoint = self._store.load_goal_state(goal_id)
        if task.stage != EXPLORE_STAGE or checkpoint is None or "explore" not in checkpoint:
            raise KeyError(f"探索目标不存在: {goal_id}")
        return checkpoint

    def current_explore_id(self) -> int | None:
        task = self._store.latest_task(stage=EXPLORE_STAGE)
        return task.id if task else None

    def get_explore(self, goal_id: int) -> dict[str, Any]:
        checkpoint = self._explore_checkpoint(goal_id)
        world = self._state_provider() if self._task_id == goal_id else None
        return explore_view(goal_id, checkpoint, world)

    def _require_explore_owner(self, goal_id: int | None = None) -> None:
        if self._closed:
            raise ExploreConflict("运行器已关闭")
        if self.running and self._task_id != goal_id:
            raise ExploreConflict("另一个 Minecraft 目标正在运行")
        latest = self._store.latest_task(dispatched_only=True)
        if (latest is not None and latest.id != goal_id
                and latest.status in {"active", "disconnected", "dead", "unknown", "preempted", "waiting"}):
            raise ExploreConflict("另一个 Minecraft 目标正在等待恢复")

    @staticmethod
    def _require_explore_turn(is_live: Callable[[], bool] | None) -> None:
        if is_live is not None and not is_live():
            raise ExploreTurnExpired()

    async def create_explore(self, payload: dict[str, Any], *, takeover: bool = False,
                             is_live: Callable[[], bool] | None = None) -> dict[str, Any]:
        intent = ExploreIntent.from_request(payload)
        async with self._explore_control:
            self._require_explore_turn(is_live)
            prior = self._store.find_requested_task(intent.request_id, scope=EXPLORE_STAGE)
            if prior is not None:
                checkpoint = self._explore_checkpoint(prior.id)
                if checkpoint.get("request") != asdict(intent):
                    raise ExploreConflict("request_id 已绑定另一项探索请求")
                return self.get_explore(prior.id)
            current_id = self.current_explore_id()
            if current_id is not None and self._explore_checkpoint(current_id)["status"] not in EXPLORE_FINAL:
                raise ExploreConflict("已有可恢复的探索目标")
            if takeover:
                await self._handoff_survival_to_explore()
            self._require_explore_turn(is_live)
            self._require_explore_owner()
            world = self._state_provider() or {}
            checkpoint = intent.initial_checkpoint(world)
            if not self._queue_world_ready(world):
                checkpoint.update(status="waiting", block_reason="await_world_observation")
            task = self._store.create_task(EXPLORE_TITLE, EXPLORE_STAGE, initial_goal_state=checkpoint,
                                           request_id=intent.request_id)
            await self._launch_explore(task.id, checkpoint)
            return self.get_explore(task.id)

    async def _handoff_survival_to_explore(self) -> None:
        if self._closed:
            raise ExploreConflict("运行器已关闭")
        task = (self._store.get_task(self._task_id) if self.running and self._task_id is not None
                else self._store.latest_task(dispatched_only=True))
        if task is None or stage_by_id(task.stage) is None:
            return
        checkpoint = self._store.load_goal_state(task.id)
        if checkpoint is None or goal_state_blocks_automatic_transition(checkpoint.get("status")):
            return
        pending_id = str((checkpoint.get("pending_action") or {}).get("action_id") or "")
        epoch = self._stop_generation
        goal_runtime = self._goal_supervisor
        if self.running and goal_runtime is not None and goal_runtime.task_id == task.id:
            pending_id = self.pause_for_player(task.id)
        else:
            if pending_id and not self._queue_world_ready(self._state_provider() or {}):
                raise ExploreConflict("正在等待原生存动作交还执行权")
            now = time.time()
            checkpoint.setdefault("paused_at", now)
            checkpoint.update(status="paused_by_user", block_reason="player_interaction", updated_at=now)
            self._store.save_goal_state(task.id, checkpoint, task_status="cancelled")
        await self._drain_owned_run(task.id, pending_id, "player_interaction")
        if epoch != self._stop_generation:
            raise ExploreConflict("玩家已要求停止，探索未启动")

    async def _launch_explore(self, goal_id: int, checkpoint: dict) -> None:
        self._stage = EXPLORE_STAGE
        await self._launch_goal(explore_goal(goal_id, checkpoint), goal_id, resume=True, policy=ExplorePolicy())

    def _suspend_explore(self, goal_id: int, *, reason: str, cancel: bool = False,
                         changes: dict[str, Any] | None = None) -> str:
        checkpoint = self._explore_checkpoint(goal_id)
        if checkpoint["status"] in EXPLORE_FINAL:
            return ""
        pending_id = str((checkpoint.get("pending_action") or {}).get("action_id") or "")
        runtime = self._goal_supervisor
        if self._task_id == goal_id and runtime is not None and runtime.task_id == goal_id and self.running:
            if cancel:
                runtime.cancel(reason, changes=changes)
            else:
                runtime.pause(reason, changes=changes)
        else:
            checkpoint.update(changes or {})
            now = time.time()
            checkpoint.update(status="cancelled" if cancel else "paused_by_user",
                              block_reason=reason, updated_at=now)
            if cancel:
                checkpoint["cancel_final"] = True
            else:
                checkpoint.setdefault("paused_at", now)
            self._store.save_goal_state(goal_id, checkpoint, task_status="cancelled")
        return pending_id

    async def _drain_owned_run(self, goal_id: int, action_id: str, reason: str) -> None:
        current = self._task if self._task_id == goal_id else None
        if self._task_id == goal_id and self._goal_starting and self._goal_launch_task is not None:
            self._goal_launch_task.cancel()
            self._goal_launch_task = None
            self._goal_starting = False
        if action_id and self._cancel_action is not None:
            try:
                await asyncio.wait_for(self._cancel_action(action_id, reason), timeout=2)
            except asyncio.TimeoutError:
                # 截止后继续等已在途回执，保留原 action_id 供对账。
                pass
        if current is None or current.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(current), timeout=5)
        except asyncio.TimeoutError:
            current.cancel()
            await asyncio.gather(current, return_exceptions=True)

    async def pause_explore(self, goal_id: int, *, is_live: Callable[[], bool] | None = None) -> dict[str, Any]:
        async with self._explore_control:
            self._require_explore_turn(is_live)
            checkpoint = self._explore_checkpoint(goal_id)
            status = checkpoint["status"]
            if status == "paused_by_user" and checkpoint.get("block_reason") != "direction_change":
                return self.get_explore(goal_id)
            if status in EXPLORE_FINAL:
                raise ExploreConflict("已结束的探索目标无法暂停")
            action_id = self._suspend_explore(goal_id, reason="user_pause")
            await self._drain_owned_run(goal_id, action_id, "user_pause")
            return self.get_explore(goal_id)

    def _check_explore_world(self, checkpoint: dict) -> None:
        world = self._state_provider() or {}
        expected = checkpoint["explore"]["world"]
        current = world_identity(world) if world.get("ready") is True else None
        if expected and current and expected != current:
            raise ExploreConflict("需要回到已确认的世界与维度才能恢复探索")

    async def _resume_explore_checkpoint(self, goal_id: int, checkpoint: dict) -> None:
        paused_at = checkpoint.pop("paused_at", None)
        # 暂停不消耗运行时间，累计动作和暂停前已用时间保持原值。
        if type(paused_at) in (int, float) and checkpoint.get("block_reason") != "direction_change":
            checkpoint["deadline_at"] += max(0, time.time() - paused_at)
        checkpoint.update(status="recovering", block_reason="", detail="")
        checkpoint.setdefault("recovery", {}).update(reason="explicit_resume", needs_reconcile=True)
        self._store.save_goal_state(goal_id, checkpoint, task_status="active")
        await self._launch_explore(goal_id, checkpoint)

    async def resume_explore(self, goal_id: int, *, is_live: Callable[[], bool] | None = None) -> dict[str, Any]:
        async with self._explore_control:
            self._require_explore_turn(is_live)
            checkpoint = self._explore_checkpoint(goal_id)
            if checkpoint["status"] in EXPLORE_FINAL:
                raise ExploreConflict("已结束的探索目标无法恢复")
            self._require_explore_owner(goal_id)
            self._check_explore_world(checkpoint)
            if not self.running:
                await self._resume_explore_checkpoint(goal_id, checkpoint)
            return self.get_explore(goal_id)

    async def cancel_explore(self, goal_id: int, *, is_live: Callable[[], bool] | None = None) -> dict[str, Any]:
        async with self._explore_control:
            self._require_explore_turn(is_live)
            status = self._explore_checkpoint(goal_id)["status"]
            if status == "cancelled":
                return self.get_explore(goal_id)
            if status in EXPLORE_FINAL:
                raise ExploreConflict("探索目标已结束")
            action_id = self._suspend_explore(goal_id, reason="user_cancel", cancel=True)
            await self._drain_owned_run(goal_id, action_id, "user_cancel")
            return self.get_explore(goal_id)

    async def change_explore_direction(self, goal_id: int, direction: dict[str, Any], *,
                                       is_live: Callable[[], bool] | None = None) -> dict[str, Any]:
        direction = normalize_direction(direction)
        async with self._explore_control:
            self._require_explore_turn(is_live)
            checkpoint = self._explore_checkpoint(goal_id)
            if checkpoint["status"] in EXPLORE_FINAL:
                raise ExploreConflict("已结束的探索目标无法改向")
            if checkpoint["explore"]["direction"] == direction:
                return self.get_explore(goal_id)
            if self._task_id == goal_id and self.running and checkpoint["status"] != "paused_by_user":
                action_id = self._suspend_explore(goal_id, reason="direction_change")
                await self._drain_owned_run(goal_id, action_id, "direction_change")
                self._require_explore_turn(is_live)
                checkpoint = self._explore_checkpoint(goal_id)
                # WebSocket 显式停止能在取消回执到达前同步终止此目标。
                if checkpoint["status"] == "paused_by_user" and checkpoint["block_reason"] == "direction_change":
                    checkpoint["explore"] = redirect_explore(checkpoint["explore"], direction)
                    await self._resume_explore_checkpoint(goal_id, checkpoint)
            else:
                checkpoint["explore"] = redirect_explore(checkpoint["explore"], direction)
                self._store.save_goal_state(goal_id, checkpoint)
            return self.get_explore(goal_id)

    def survival_checkpoint(self, task_id: int) -> dict[str, Any]:
        task = self._store.get_task(task_id)
        goal = self._store.load_goal_state(task_id)
        if goal is None or stage_by_id(task.stage) is None:
            raise ValueError(f"任务 {task_id} 不是可恢复的生存目标")
        latest = self._store.latest_task(dispatched_only=True)
        if latest is not None and latest.id != task.id:
            recent_goal = self._store.load_goal_state(latest.id) or {}
            plan = recent_goal.get("survival_plan") or {}
            if (plan.get("tasks") or {}).get(task.stage) == task.id:
                goal["survival_plan"] = {**plan, "tasks": {**plan["tasks"], latest.stage: latest.id}}
        return {"task_id": task.id, "stage": task.stage, "goal_status": goal.get("status"),
                "blocked_reason": goal.get("block_reason"), "goal": goal}

    def survival_goal_progress(self, task_id: int) -> dict[str, Any]:
        task = self._store.get_task(task_id)
        goal = self._store.load_goal_state(task_id) or {}
        status = goal.get("status") or task.status
        started = goal.get("created_at") or task.created_at
        updated = goal.get("updated_at") or task.updated_at
        return {"task_id": task_id, "status": status, "stage_complete": status == "done",
                "block_reason": goal.get("block_reason") or "", "detail": goal.get("detail") or "",
                "actions": (goal.get("counters") or {}).get("actions", 0),
                "started_at": started, "finished_at": updated if status in GOAL_AUTO_TERMINAL_STATES else None,
                "elapsed_s": max(0, updated - started)}

    def s2_wool_recovery_ready(self, task_id: int, world: dict[str, Any]) -> bool | None:
        state = self._store.load_goal_state(task_id) or {}
        ready = s2_wool_recovery_ready(state, world)
        return ready if ready is None or time.time() < absolute_deadline(state) else False

    def pause_for_player(self, task_id: int | None, *, explicit: bool = False) -> str:
        if task_id != self._task_id or self._goal_supervisor is None or not self.running:
            return ""
        if hard_goal_budget_exhausted(self._store.load_goal_state(task_id) or {}):
            return ""
        pending = self._goal_supervisor.snapshot().get("pending_action") or {}
        self._goal_supervisor.stop("user_stop" if explicit else "player_interaction")
        return str(pending.get("action_id") or "")

    def shelter_restore_hint(self) -> dict[str, Any] | None:
        """返回最近持久化的庇护所锚点，只用于 Bridge 重新观察结构。"""
        return self._store.latest_shelter_hint()

    def status(self, *, studio: bool = False, dashboard: bool = False) -> dict[str, Any]:
        if self._task_id is None and self._runner is None:
            latest_task = self._store.latest_task(dispatched_only=True)
            if latest_task is not None:
                self._task_id = latest_task.id
                self._stage = latest_task.stage
                checkpoint = self._store.load_checkpoint(latest_task.id)
                checkpoint_payload = checkpoint["payload"] if checkpoint else {}
                self._result = {
                    "ok": latest_task.status == "done",
                    "status": latest_task.status,
                    "cursor": checkpoint["cursor"] if checkpoint else 0,
                    "detail": checkpoint_payload.get("detail")
                    or checkpoint_payload.get("reason")
                    or "",
                }
        task_id = self._task_id or (self._runner.task_id if self._runner is not None else None)
        stage = stage_by_id(self._stage)
        stage_complete = None
        state = self._state_provider() if stage is not None else {}
        goal_state = self._store.load_goal_state(task_id) if task_id is not None else None
        if stage is not None and not (studio and goal_state and (goal_state.get("title") or goal_state.get("goal_id"))):
            completed_events = (
                {stage.event}
                if task_id is not None
                and stage.event
                and self._store.has_event(task_id, "goal_event", stage.event)
                else set()
            )
            stage_complete = is_complete(
                stage,
                state.get("inventory") or {},
                completed_events,
                state=state,
                context={
                    "night_required": bool((goal_state or {}).get("night_required")),
                    "sleep_confirmed": bool((goal_state or {}).get("sleep_confirmed")),
                    "guarded_night_confirmed": bool((goal_state or {}).get("guarded_night_confirmed")),
                },
            )
        goal_counters = (goal_state or {}).get("counters") or {}
        goal_budget = (goal_state or {}).get("budget") or {}
        watchdog = (goal_state or {}).get("progress_watchdog") or {}
        pending_action = (goal_state or {}).get("pending_action")
        common = {
            "running": self.running,
            "stage": self._stage,
            "task_id": task_id,
            "cursor": self._runner.cursor if self._runner is not None else 0,
            "action_budget": {
                "mode": goal_budget.get("mode", "acceptance"),
                "used": int(goal_counters.get("actions", 0)),
                "limit": int(watchdog.get("action_limit", goal_budget.get("max_actions", 0))),
            },
        }
        monitor = (goal_state or {}).get("autonomy")
        if monitor:
            common["autonomy"] = _display_fields(monitor, "phase", "reason", "objective", "local_recoveries",
                                                  "verified_local_recoveries", "escalations", "repeated_routes",
                                                  "ineffective_actions", "verified_progress", "first_livelock_s",
                                                  "hard_deadline_at", "dispatches", "action_reviews", "last_window",
                                                  "repeated_sequences")
            common["autonomy"]["hard_actions"] = goal_budget.get("hard_actions")
            if goal_state.get("status") in {"paused_by_user", "cancelled"}:
                common["autonomy"].update(phase="SUSPENDED", reason=goal_state.get("block_reason") or "user_stop")
        if self._stage == EXPLORE_STAGE and task_id is not None and goal_state and "explore" in goal_state:
            common["exploration"] = self.get_explore(task_id)
        if studio:
            if dashboard:
                common["dashboard"] = task_dashboard(self._store, task_id, goal_state)
            # Studio 只展示当前目标和动作，回执、观察和历史留给完整接口。
            goal = _display_fields(goal_state, "goal_id", "title", "status", "block_reason", "detail")
            if goal is not None:
                goal["recovery"] = _display_fields(goal_state.get("recovery"), "reason", "needs_reconcile")
            if stage_complete is not None:
                common["stage_complete"] = stage_complete
            return {
                **common,
                "goal": goal,
                "result": _display_fields(self._result, "ok", "status", "detail"),
                "pending_action": _display_fields(pending_action, "tool", "status"),
                "budget": _display_fields(goal_budget, "max_attempts_per_method", "max_elapsed_s"),
            }
        common["action_budget"]["deadline_at"] = (goal_state or {}).get("deadline_at")
        if task_id is not None:
            common["cognitive_usage"] = self._store.cognitive_usage(task_id)
        return {
            **common,
            "stage_complete": stage_complete,
            "started_at": self._started_at,
            "result": self._result,
            "death": self._death_context,
            "goal": goal_state,
            "current_goal": (goal_state or {}).get("goal_id"),
            "goal_status": (goal_state or {}).get("status"),
            "pending_action": pending_action,
            "budget": goal_budget,
            "counters": goal_counters,
            "blocked_reason": (goal_state or {}).get("block_reason") or "",
            "recovery_reason": ((goal_state or {}).get("recovery") or {}).get("reason", ""),
            "waiting_reason": (goal_state or {}).get("block_reason", "") if (goal_state or {}).get("status") == "waiting" else "",
            "in_flight_action": pending_action,
        }

    def on_reflex_event(self, event: dict[str, Any]) -> bool:
        kind = str(event.get("event") or "")
        if kind not in {"damage", "low_health", "low_oxygen", "end_knockback", "critical_hunger", "hostile_nearby", "safety_action"}:
            return False
        payload = event.get("data")
        if not isinstance(payload, dict):
            return False
        if self._goal_supervisor is not None:
            self._goal_supervisor.interrupt_decision(payload)
        if self.running and self._task_id is not None:
            self._store.log_event(
                self._task_id,
                "bridge_safety_event",
                {
                    "event": kind,
                    "data": payload,
                    "action_id": payload.get("action_id"),
                    "action": payload.get("action"),
                    "phase": payload.get("phase"),
                    "executor_epoch": payload.get("executor_epoch"),
                },
            )
        # Bridge 是本地避险唯一执行方；Core 只记录该动作并交由目标层重评。
        state = self._state_provider()
        self.on_state_update(state)
        return True

    def on_action_progress(self, progress: dict[str, Any]) -> bool:
        if not self.running or self._goal_supervisor is None:
            return False
        return self._goal_supervisor.on_progress(progress)

    def on_action_result(self, result: ActionResult) -> bool:
        current = self._goal_supervisor
        if current is not None and current.on_action_result(result):
            return True
        task_id = self._store.task_with_pending_action(result.action_id)
        if task_id is None or (current is not None and current.task_id == task_id and self.running):
            return False
        task = self._store.get_task(task_id)
        return GoalRuntime.reconcile_stopped_task(
            self._store, task_id, result, self._state_provider() or {},
            policy=ExplorePolicy() if task.stage == EXPLORE_STAGE else None,
        )

    async def wait(self) -> dict[str, Any]:
        while self.running or (self._queue_waiting and self._schedule_queued(self._state_provider() or {})):
            current = self._goal_launch_task or self._task
            if current is None:
                break
            try:
                await asyncio.shield(current)
            except asyncio.CancelledError:
                if not current.cancelled():
                    raise
        return self.status()

    def queue_status(self) -> dict:
        return self._store.run_queue()

    def enqueue(self, stage: str, *, budget_mode: str = "acceptance", request_id: str | None = None) -> dict:
        goal = goal_for_stage(stage, budget_mode=budget_mode)
        if goal is None and (stage not in AUX_PLANS or budget_mode != "acceptance"):
            raise ValueError("队列需要有效的阶段或辅助任务及相应预算模式")
        if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id.strip()) <= 128):
            raise ValueError("request_id 必须是长度不超过 128 的非空字符串")
        state = ({"goal_id": goal.goal_id, "stage": stage, "title": goal.title, "status": "queued",
                  "budget": asdict(goal.budget)} if goal else None)
        task = self._store.create_task(goal.title if goal else stage, stage, initial_goal_state=state,
                                       queued=True, request_id=request_id)
        self._queue_waiting = self._store.has_queued_runs()
        self._schedule_queued(self._state_provider() or {})
        return {"task_id": task.id, "status": self._store.get_task(task.id).status, **self.queue_status()}

    def cancel_queued(self, task_id: int) -> dict:
        self._store.cancel_queued_run(task_id)
        self._queue_waiting = self._store.has_queued_runs()
        return self.queue_status()

    def resume_queue(self) -> dict:
        self._store.pause_run_queue(False)
        self._queue_waiting = self._store.has_queued_runs()
        self._schedule_queued(self._state_provider() or {})
        return self.queue_status()

    def _queue_world_ready(self, world: dict) -> bool:
        ex = world.get("executor") or {}
        position = world.get("position") or {}
        if (world.get("ready") is not True or world.get("alive") is not True or not world.get("session_id")
                or type(world.get("revision")) is not int or ex.get("safety_active") is not False or safety_holds_executor(world)
                or "active_action_id" not in ex or ex["active_action_id"]
                or type(world.get("health")) not in (int, float) or not 0 < world["health"] <= 20
                or not all(type(position.get(a)) in (int, float) and math.isfinite(position[a]) for a in "xyz")):
            return False
        age = self._state_age_provider() if self._state_age_provider else 0
        return type(age) in (int, float) and 0 <= age <= 15

    def _released_queue_predecessor(self, task: Task | None) -> bool:
        if task is None:
            return True
        if task.status not in {"done", "blocked", "failed", "cancelled"}:
            return False
        checkpoint = self._store.load_goal_state(task.id) or {}
        if task.stage == EXPLORE_STAGE and checkpoint.get("block_reason") == "direction_change":
            return False
        step_checkpoint = self._store.load_checkpoint(task.id)
        if step_checkpoint and step_checkpoint["payload"].get("pending_action"):
            return False
        pending = checkpoint.get("pending_action")
        return not pending or (pending.get("receipt_confirmed") is True
                               and pending.get("status") in {"succeeded", "partial", "failed", "blocked", "cancelled", "preempted"})

    def _schedule_queued(self, world: dict) -> bool:
        if (self._closed or self.running or self._explore_control.locked()
                or not self._queue_waiting or not self._queue_world_ready(world)):
            return False
        previous = self._store.get_task(self._task_id) if self._task_id is not None else self._store.latest_task(dispatched_only=True)
        if not self._released_queue_predecessor(previous):
            return False
        task = self._store.claim_queued_run()
        self._queue_waiting = self._store.has_queued_runs()
        if task is None:
            return False
        self._task_id, self._stage = task.id, task.stage
        self._result = None
        self._started_at = time.time()
        self._goal_supervisor = self._runner = None
        self._goal_starting = True
        self._goal_launch_task = asyncio.create_task(self._launch_queued(task), name=f"queued-{task.id}")
        return True

    async def _launch_queued(self, task, *, resume: bool = False) -> None:
        self._goal_starting = False
        self._goal_launch_task = None
        state = self._store.load_goal_state(task.id) or {}
        if self._closed or self._store.get_task(task.id).status not in {"active", "disconnected"}:
            return
        mode = (state.get("budget") or {}).get("mode", "acceptance")
        goal = goal_for_stage(task.stage, budget_mode=mode)
        if goal:
            await self._launch_goal(goal, task.id, resume=resume)
        else:
            if resume and self._store.load_checkpoint(task.id) is None:
                self._store.save_checkpoint(task.id, 0, {"reason": "queued_aux_restart"})
            await self._launch(AUX_PLANS[task.stage], task.id, from_checkpoint=resume)

    def _on_run_ended(self, finished: asyncio.Task) -> None:
        if self._queue_waiting and not self._closed and not finished.cancelled() and finished is self._task:
            self._schedule_queued(self._state_provider() or {})

    async def start(self, stage: str = "S0", *, budget_mode: str = "acceptance",
                    survival_plan: dict[str, Any] | None = None) -> dict[str, Any]:
        goal = goal_for_stage(stage, budget_mode=budget_mode)
        if self.running or self._explore_control.locked():
            return self.status()
        if goal is not None:
            self._stage = stage
            task = self._store.create_task(goal.title, stage=stage, initial_goal_state={
                "goal_id": goal.goal_id, "stage": stage, "title": goal.title,
                "status": "active", "budget": asdict(goal.budget),
                **({"survival_plan": survival_plan} if survival_plan is not None else {}),
            })
            return await self._launch_goal(goal, task.id, resume=False)
        steps = PLANS.get(stage) or AUX_PLANS.get(stage)
        if steps is None:
            raise KeyError(f"未知阶段 {stage}")
        if budget_mode != "acceptance":
            raise ValueError("自主预算适用于 S0–S6 的阶段目标")
        self._stage = stage
        task = self._store.create_task(stage, stage=stage)
        return await self._launch(steps, task.id, from_checkpoint=False)

    async def resume(self, task_id: int | None = None, *,
                     survival_plan: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.running or self._explore_control.locked():
            return self.status()
        task = self._store.get_task(task_id) if task_id is not None else self._store.latest_resumable()
        if task is None:
            raise KeyError("没有可恢复的活动任务")
        if task.stage == EXPLORE_STAGE:
            await self.resume_explore(task.id)
            return self.status()
        if task.status == "done":
            raise ValueError(f"任务 {task.id} 已完成，不能恢复")
        if task.status in {"queued", "queue_cancelled"}:
            raise ValueError("等待中的任务由队列调度，已退出队列的任务需要重新入队")
        goal_state = self._store.load_goal_state(task.id) or {}
        if hard_goal_budget_exhausted(goal_state):
            raise ValueError(f"任务 {task.id} 的累计动作或时限预算已用完")
        if goal_state.get("status") == "done":
            self._store.set_status(task.id, "done")
            self._task_id = task.id
            self._stage = task.stage
            self._result = {
                "ok": True,
                "status": "done",
                "goal_id": goal_state.get("goal_id"),
                "detail": goal_state.get("detail") or "持久化目标已完成",
            }
            return self.status()
        steps = PLANS.get(task.stage) or AUX_PLANS.get(task.stage)
        goal = goal_for_stage(task.stage)
        if goal is not None:
            # 手动 resume 是唯一清除显式 stop 的入口；仍先查 action_id 与当前世界状态。
            if goal_state.get("status") == "paused_by_user":
                stopped = goal_state.pop("paused_at", goal_state.get("updated_at"))
                deadline = goal_state.get("deadline_at")
                monitor = goal_state.get("autonomy") or {}
                budget_paused = is_goal_budget_paused(
                    goal_state.get("status"), monitor.get("reason"), monitor.get("phase"),
                    unresolved_action=goal_state.get("unresolved_action"),
                )
                if budget_paused and all(type(v) in (int, float) and math.isfinite(v) for v in (stopped, deadline)):
                    paused_s = max(0.0, time.time() - stopped)
                    goal_state["deadline_at"] = deadline + paused_s
                    if type(monitor.get("hard_deadline_at")) in (float, int):
                        monitor["hard_deadline_at"] += paused_s
            if survival_plan is not None:
                goal_state["survival_plan"] = survival_plan
                reopen_s2_survival_window(goal_state, self._state_provider() or {}, time.time())
            goal_state["status"] = "recovering"
            if not goal_state.get("unresolved_action"):
                goal_state["block_reason"] = ""
            goal_state.setdefault("recovery", {})["needs_reconcile"] = True
            goal_state["recovery"]["reason"] = "explicit_resume"
            # 旧任务的 dead 状态供监督器重建死亡观察，由首次存活派发更新该行。
            task_status = None if task.status == "dead" else "active"
            self._store.save_goal_state(task.id, goal_state, task_status=task_status)
            self._stage = task.stage
            return await self._launch_goal(goal, task.id, resume=True)
        if steps is None:
            raise KeyError(f"任务 {task.id} 的阶段 {task.stage} 当前没有计划")
        if self._store.load_checkpoint(task.id) is None:
            self._store.save_checkpoint(
                task.id, 0, {"reason": "resume_without_checkpoint"}
            )
        self._stage = task.stage
        return await self._launch(steps, task.id, from_checkpoint=True)

    def accepts_lifecycle(self, kind: str, lifecycle_id: str) -> bool:
        if not lifecycle_id:
            return True
        if (kind, lifecycle_id) in self._recent_lifecycles or ("respawn", lifecycle_id) in self._recent_lifecycles:
            return False
        death_id = self._last_death_lifecycle_id
        if not death_id and self._task_id is not None:
            saved = self._store.load_goal_state(self._task_id) or {}
            if saved.get("last_respawn_lifecycle_id") == lifecycle_id:
                return False
            death_id = (saved.get("pending_respawn") or {}).get("lifecycle_id")
        if kind == "respawn":
            return not death_id or lifecycle_id == death_id
        return death_id != lifecycle_id

    @staticmethod
    def _death_matches_goal_observation(goal_state: dict, payload: dict, linked: bool) -> bool:
        observed = goal_state.get("last_observation") or {}
        recovery = goal_state.get("recovery") or {}
        session, revision = payload.get("session_id"), payload.get("revision")
        if linked:
            previous = payload.get("previous_session_id")
            health = payload.get("health")
            if (not isinstance(session, str) or not session or session == previous or type(revision) is not int or revision < 0
                    or type(health) not in (int, float) or health != 0 or payload.get("alive") is not False):
                return False
            session, revision = previous, payload.get("previous_revision")
        baseline = recovery.get("baseline_revision") if recovery.get("baseline_session_id") == session else None
        last_revision = observed.get("revision") if observed.get("session_id") == session else None
        if linked and (type(last_revision) is not int or observed.get("ready") is not True or observed.get("alive") is not True):
            prior = goal_state.get("pending_respawn") or {}
            prior_revision = prior.get("revision")
            # 上一次重生的 ready 帧可能已通过自动恢复准入，但尚未产生新的目标观察或派发。
            if (not prior.get("lifecycle_id") or prior.get("session_id") != session
                    or type(prior_revision) is not int or type(baseline) is not int or baseline <= prior_revision):
                return False
            last_revision = baseline
        return (isinstance(session, str) and bool(session)
                and type(revision) is int and type(last_revision) is int and revision >= last_revision
                and (type(baseline) is not int or revision >= baseline))

    def on_death(self, payload: dict[str, Any]) -> None:
        lifecycle_id = str(payload.get("lifecycle_id") or "")
        if not self.accepts_lifecycle("death", lifecycle_id):
            return
        if lifecycle_id:
            self._recent_lifecycles.append(("death", lifecycle_id))
            self._last_death_lifecycle_id = lifecycle_id
        if self._goal_supervisor is not None:
            self._goal_supervisor.interrupt_decision(payload)
        self._death_context = dict(payload)
        task_id = self._task_id if self.running else None
        goal_state = self._store.load_goal_state(self._task_id) if self._task_id is not None else None
        if self._task_id is not None and self._stage == "S5" and goal_state:
            linked = "previous_session_id" in payload or "previous_revision" in payload
            belongs = bool(lifecycle_id) and self._death_matches_goal_observation(goal_state, payload, linked)
            if linked and not belongs:
                task_id = None
            # 死亡已换 session 时，用 Bridge 保留的前一会话核对等待中的目标。
            elif task_id is None and belongs:
                goal_status = goal_state.get("status")
                task_status = self._store.get_task(self._task_id).status
                if ((goal_status == "waiting" and task_status == "active") or
                        (linked and goal_status in {"waiting", "dead"} and task_status in {"active", "waiting", "dead"})):
                    task_id = self._task_id
        self._pending_death_task_id = task_id
        if task_id is not None:
            self._store.log_event(task_id, "player_death", payload)
            goal_status = str((goal_state or {}).get("status") or "")
            if goal_status == "done":
                task = self._store.get_task(task_id)
                if task.status != "done":
                    self._store.complete_goal(task_id, goal_state)
            elif goal_state is not None and not goal_state_blocks_automatic_transition(goal_status):
                task_status = self._store.get_task(task_id).status
                if task_status == "paused" or goal_state_blocks_automatic_transition(task_status):
                    return
                goal_state["last_death_at_action"] = (goal_state.get("counters") or {}).get("actions", 0)
                goal_state["pending_respawn"] = {key: payload.get(key) for key in ("lifecycle_id", "session_id", "revision")}
                recovery = goal_state.setdefault("recovery", {})
                recovery.update(
                    {
                        "needs_reconcile": True,
                        "reason": "death",
                        "baseline_session_id": str(payload.get("session_id") or ""),
                        "baseline_revision": payload.get("revision"),
                    }
                )
                if not goal_state.get("pending_action"):
                    goal_state["method_index"] = 0
                goal_state["status"] = "dead"
                goal_state["block_reason"] = "角色死亡；等待重生后用新鲜观察重算目标依赖"
                self._store.save_goal_state(task_id, goal_state, task_status="dead")
                if self._goal_supervisor is not None and self._goal_supervisor.task_id == task_id:
                    for key in ("last_death_at_action", "pending_respawn", "recovery", "status", "block_reason"):
                        self._goal_supervisor.state[key] = goal_state[key]
        if task_id is not None and self._runner is not None:
            self._runner.interrupt("dead", "玩家角色死亡，任务在当前步骤暂停")

    def on_respawn(self, payload: dict[str, Any]) -> None:
        lifecycle_id = str(payload.get("lifecycle_id") or "")
        if not self.accepts_lifecycle("respawn", lifecycle_id):
            return
        if lifecycle_id:
            self._recent_lifecycles.append(("respawn", lifecycle_id))
        self._death_context = None
        task_id = self._pending_death_task_id
        self._pending_death_task_id = None
        if self._task_id is not None and self._store.load_goal_state(self._task_id) is not None:
            self.on_state_update(payload)
            return
        if task_id is None:
            return
        checkpoint = self._store.load_checkpoint(task_id)
        task = self._store.get_task(task_id)
        steps = PLANS.get(task.stage) or AUX_PLANS.get(task.stage)
        cursor = int(checkpoint["cursor"]) if checkpoint is not None else 0
        if steps is None or cursor >= len(steps):
            return
        self._death_task = asyncio.create_task(
            self._resume_after_respawn(task_id), name=f"death-resume-{task_id}"
        )

    async def _resume_after_respawn(self, task_id: int) -> None:
        if self._task is not None and not self._task.done():
            await self._task
        state: dict[str, Any] = {}
        for _ in range(80):
            state = self._state_provider()
            position = state.get("position") or {}
            has_position = all(isinstance(position.get(axis), (int, float)) for axis in "xyz")
            try:
                health = float(state.get("health", 0))
            except (TypeError, ValueError):
                health = 0
            if state.get("alive") is True and health > 0 and has_position:
                break
            await asyncio.sleep(0.25)
        else:
            self._store.log_event(task_id, "death_recovery_wait_timeout", {"state": state})
            return
        task = self._store.get_task(task_id)
        if task.status != "dead":
            return
        checkpoint = self._store.load_checkpoint(task_id)
        cursor = int(checkpoint["cursor"]) if checkpoint is not None else 0
        steps = PLANS.get(task.stage) or AUX_PLANS.get(task.stage)
        if steps is None or cursor >= len(steps):
            return
        step = steps[cursor]
        if step.verify.get("type") not in ("inventory", "dimension", "position"):
            self._store.log_event(
                task_id,
                "death_recovery_manual_review",
                {"index": cursor, "step": step.description, "reason": "验收条件不足以证明步骤已完成"},
            )
            self._death_task = asyncio.create_task(
                self._announce(
                    f"我已重生，但当前步骤「{step.description}」没有足够的世界状态证据判断是否完成；为避免重复动作，我先暂停，请在 Studio 检查后续跑。"
                ),
                name=f"death-review-{task_id}",
            )
            return
        completed, reason = Verifier().check(step.verify, state)
        if not completed:
            self._store.log_event(
                task_id,
                "death_recovery_manual_review",
                {"index": cursor, "step": step.description, "reason": reason},
            )
            await self._announce(
                f"我已重生，但当前步骤「{step.description}」还无法确认完成（{reason}）；为避免重复消耗材料，我没有重放。请检查后在 Studio 手动续跑。"
            )
            return
        self._store.log_event(task_id, "death_recovery_started", {"state": state})
        await self.resume(task_id)

    async def _launch(
        self,
        steps: tuple[StepSpec, ...],
        task_id: int,
        from_checkpoint: bool,
    ) -> dict[str, Any]:
        self._goal_supervisor = None
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        logger = RunLogger(self._runs_dir / f"{self._stage}-{int(time.time())}-{task_id}.jsonl")
        self._runner = TaskRunner(
            executor=self._dispatch,
            state_provider=self._state_provider,
            store=self._store,
            logger=logger,
            announce=self._announce,
            action_status=self._action_status,
        )
        self._started_at = time.time()
        self._result = None
        self._task_id = task_id
        self._task = asyncio.create_task(
            self._run(steps, task_id, from_checkpoint), name=f"run-{self._stage}"
        )
        self._task.add_done_callback(self._on_run_ended)
        return self.status()

    async def _launch_goal(self, goal, task_id: int, *, resume: bool, policy: ExplorePolicy | None = None) -> dict[str, Any]:
        self._runner = None
        self._goal_starting = False
        self._goal_launch_task = None
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        goal_state = self._store.load_goal_state(task_id) or {}
        plan = goal_state.get("survival_plan") or {}
        shelter_task = (plan.get("tasks") or {}).get("S2") if goal.stage == "S3" else None
        self._goal_supervisor = GoalRuntime(
            goal,
            self._store,
            self._dispatch,
            self._state_provider,
            action_status=self._action_status,
            announce=self._announce,
            state_age_provider=self._state_age_provider,
            observation_event=self._observation_event,
            require_protocol=True,
            policy=policy,
            decision_brain=self._brain_factory() if policy is None and self._brain_factory else None,
            interrupts_enabled=self._interrupts_enabled,
            yield_for_shelter=(lambda world: self.s2_wool_recovery_ready(shelter_task, world) is True)
            if shelter_task is not None else None,
        )
        self._started_at = time.time()
        self._result = None
        self._task_id = task_id
        self._task = asyncio.create_task(
            self._run_goal(task_id, resume), name=f"goal-{goal.stage}"
        )
        self._task.add_done_callback(self._on_run_ended)
        return self.status()

    async def _run_goal(self, task_id: int, resume: bool) -> None:
        supervisor = self._goal_supervisor
        assert supervisor is not None
        try:
            result = await supervisor.run(task_id, resume=resume)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            goal_state = self._store.load_goal_state(task_id)
            goal_status = str((goal_state or {}).get("status") or "")
            if goal_status in GOAL_AUTO_TERMINAL_STATES:
                if goal_status == "done" and goal_state is not None:
                    self._store.complete_goal(task_id, goal_state)
                else:
                    task_status = {
                        "paused_by_user": "cancelled",
                        "cancelled": "cancelled",
                        "blocked": "blocked",
                        "failed": "failed",
                    }.get(goal_status, goal_status)
                    self._store.set_status(task_id, task_status)
                self._result = {
                    "ok": goal_status == "done",
                    "status": goal_status,
                    "goal_id": (goal_state or {}).get("goal_id"),
                    "detail": (goal_state or {}).get("detail") or str(error),
                    "block_reason": (goal_state or {}).get("block_reason") or "",
                }
                return
            if goal_state is not None:
                goal_state["status"] = "failed"
                if monitor := goal_state.get("autonomy"):
                    monitor.update(phase="FAILED", reason="goal_supervisor_failed")
                goal_state["block_reason"] = f"goal_supervisor_failed:{error}"
                goal_state.setdefault("recovery", {}).update(
                    {"needs_reconcile": False, "reason": "supervisor_failure"}
                )
                self._store.save_goal_state(task_id, goal_state)
            self._result = {"ok": False, "status": "failed", "detail": str(error)}
            self._store.set_status(task_id, "failed")
            self._store.log_event(task_id, "goal_supervisor_failed", {"error": str(error)})
            return
        finally:
            if supervisor.decision_brain is not None:
                await supervisor.decision_brain.close()
        steps_done = int(result.get("method_index", 0))
        steps_total = len(PLANS.get(self._stage, ()))
        if self._stage in {"S0", "S1"}:
            targets = goal_for_stage(self._stage).acceptance["items"]
            inventory = (self._state_provider() or {}).get("inventory") or {}
            steps_total = len(targets)
            steps_done = steps_total if result.get("status") == "done" else sum(
                inventory_count(inventory, item) >= count for item, count in targets.items()
            )
        self._result = {
            **result,
            "steps_done": steps_done,
            "steps_total": steps_total,
            "cursor": int(result.get("method_index", 0)),
        }

    def on_bridge_unavailable(self, reason: str = "bridge disconnected") -> None:
        if self._goal_supervisor is not None:
            self._goal_supervisor.interrupt_decision({})
        self._observation_event.set()
        task_id = self._task_id if self._task_id is not None else None
        if task_id is None:
            task = self._store.latest_task(dispatched_only=True)
            task_id = task.id if task else None
        if task_id is None:
            return
        task = self._store.get_task(task_id)
        goal_state = self._store.load_goal_state(task_id)
        if goal_state is None or goal_state_blocks_automatic_transition(goal_state.get("status")):
            return
        recoverable = {"active", "recovering", "dead", "disconnected", "unknown"}
        if goal_state.get("status") not in recoverable:
            return
        if task.status not in {"active", "dead", "disconnected", "unknown"}:
            return
        goal_state.setdefault("recovery", {}).update({"needs_reconcile": True, "reason": "bridge_disconnected"})
        pending = goal_state.get("pending_action")
        if (isinstance(pending, dict) and confirmed_blaze_safety_preemption(pending) is None
                and confirmed_dragon_combat_window(pending) is None):
            pending["status"] = "unknown"
        goal_state["status"] = "disconnected"
        goal_state["block_reason"] = "Bridge 断开；保留目标和在途 action_id，等待重连对账"
        self._store.save_goal_state(task_id, goal_state, task_status="disconnected")
        if task.stage == EXPLORE_STAGE and self._goal_supervisor is not None and self._goal_supervisor.task_id == task_id:
            self._goal_supervisor.state.update(goal_state)

    def on_state_update(self, state: dict[str, Any]) -> bool:
        """只在 ready、alive、安全动作结束且观察前进后自动恢复持久化目标。"""
        if self.running:
            if self._goal_supervisor is not None:
                self._goal_supervisor.observe_decision_safety(state)
                self._goal_supervisor.observe_fortress_footing(state)
            self._observation_event.set()
            return False
        if self._schedule_queued(state):
            return True
        if self._closed or self._explore_control.locked():
            return False
        task = self._store.get_task(self._task_id) if self._task_id is not None else self._store.latest_task(dispatched_only=True)
        if (owner_id := self._store.running_queue_owner()) is not None and self._released_queue_predecessor(task):
            owner = self._store.get_task(owner_id)
            if owner.status in {"active", "disconnected", "dead", "unknown", "preempted"}:
                task = owner
        if task is None:
            return False
        if task.stage == EXPLORE_STAGE:
            checkpoint = self._explore_checkpoint(task.id)
            resuming_direction = (checkpoint["status"] == "paused_by_user"
                                  and checkpoint.get("block_reason") == "direction_change")
            if (not self._closed and self._queue_world_ready(state)
                    and (resuming_direction or checkpoint["status"] not in EXPLORE_FINAL | {"paused_by_user"})):
                key = (task.id, state["session_id"], state["revision"])
                if self._auto_resume_key == key:
                    return False
                self._auto_resume_key = key
                self._task_id, self._stage, self._goal_starting = task.id, task.stage, True
                launch = (self._resume_explore_checkpoint(task.id, checkpoint) if resuming_direction
                          else self._launch_explore(task.id, checkpoint))
                self._goal_launch_task = asyncio.create_task(launch, name=f"recover-explore-{task.id}")
                return True
            return False
        if (task.stage in AUX_PLANS and task.status in {"active", "disconnected"}
                and self._store.running_queue_owner() == task.id and self._queue_world_ready(state) and not self._closed):
            self._stage, self._task_id, self._goal_starting = task.stage, task.id, True
            self._goal_launch_task = asyncio.create_task(self._launch_queued(task, resume=True), name=f"recover-queued-{task.id}")
            return True
        goal = goal_for_stage(task.stage)
        goal_state = self._store.load_goal_state(task.id)
        if goal is None or goal_state is None or goal_state_blocks_automatic_transition(goal_state.get("status")):
            return False
        if task.status == "paused" or goal_state_blocks_automatic_transition(task.status):
            return False
        recoverable_goal_states = {"active", "dead", "disconnected", "unknown", "recovering", "preempted", "waiting"}
        if (goal_state.get("status") not in recoverable_goal_states
                or goal_state.get("block_reason") == SURVIVAL_SHELTER_READY):
            return False
        if task.status not in {"active", "dead", "disconnected", "unknown", "preempted"} and goal_state.get("status") not in {"recovering", "dead", "disconnected", "unknown", "preempted", "waiting"}:
            return False
        if goal_state.get("s5_fortress_safety_wait") and time.time() >= absolute_deadline(goal_state):
            # 绝对截止只需结算原目标，即使 Bridge 仍处于安全反射。
            self._task_id, self._stage, self._goal_starting = task.id, task.stage, True
            self._goal_launch_task = asyncio.create_task(
                self._launch_goal(goal, task.id, resume=True), name=f"finish-fortress-wait-{task.id}",
            )
            return True
        if not fortress_safety_wait_ready(state, goal_state):
            return False
        executor = state.get("executor") or {}
        if (
            state.get("ready") is not True
            or state.get("alive") is not True
            or executor.get("safety_active") is not False
            or safety_holds_executor(state)
            or "active_action_id" not in executor
            or executor.get("active_action_id")
        ):
            return False
        session = str(state.get("session_id") or "")
        if not session:
            return False
        try:
            revision = int(state.get("revision"))
        except (TypeError, ValueError):
            return False
        recovery = goal_state.get("recovery") or {}
        baseline_revision = recovery.get("baseline_revision")
        baseline_session = str(recovery.get("baseline_session_id") or "")
        if baseline_revision is not None:
            try:
                if session == baseline_session and revision <= int(baseline_revision):
                    return False
            except (TypeError, ValueError):
                return False
        key = (task.id, session, revision)
        if key == self._auto_resume_key:
            return False
        self._auto_resume_key = key
        self._task_id = task.id
        self._stage = task.stage
        goal_state["status"] = "recovering"
        goal_state["block_reason"] = ""
        recovery = goal_state.setdefault("recovery", {})
        recovery["needs_reconcile"] = True
        recovery["baseline_session_id"] = session
        recovery["baseline_revision"] = revision
        self._store.save_goal_state(task.id, goal_state)
        self._goal_starting = True
        self._goal_launch_task = asyncio.create_task(
            self._launch_goal(goal, task.id, resume=True),
            name=f"auto-resume-{task.id}",
        )
        return True

    async def _run(
        self, steps: tuple[StepSpec, ...], task_id: int, from_checkpoint: bool
    ) -> None:
        assert self._runner is not None
        try:
            result = await self._runner.run(
                self._stage,
                list(steps),
                task_id=task_id,
                from_checkpoint=from_checkpoint,
            )
        except asyncio.CancelledError:
            cursor = self._runner.cursor
            checkpoint = self._store.load_checkpoint(task_id)
            payload = checkpoint["payload"] if checkpoint else {}
            self._store.save_checkpoint(
                task_id, cursor, {**payload, "reason": "run_manager_cancelled"}
            )
            self._store.set_status(task_id, "cancelled")
            self._store.log_event(
                task_id, "run_cancelled", {"cursor": cursor, "reason": "manager_cancelled"}
            )
            self._result = {
                "ok": False,
                "cursor": cursor,
                "detail": "任务已取消",
                "steps_done": cursor,
                "steps_total": len(steps),
                "status": "cancelled",
            }
            return
        self._task_id = result.task_id
        self._result = {
            "ok": result.ok,
            "cursor": result.cursor,
            "detail": result.detail,
            "steps_done": result.steps_done,
            "steps_total": result.steps_total,
            "status": result.status,
        }

    async def stop(self) -> dict[str, Any]:
        self.request_stop()
        if self._goal_supervisor is not None and self._cancel_actions is not None:
            await self._cancel_actions("玩家要求停止目标")
        if self._runner is not None:
            self._runner.cancel()
        if self._task is not None and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except asyncio.TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
        return self.status()

    def request_stop(self) -> dict[str, Any]:
        """同步持久化显式停止意图，供 WebSocket 读循环立即继续消费回执。"""
        self._stop_generation += 1
        self._store.pause_run_queue(True)
        if self._task_id is None:
            self.status()
        if self._goal_starting and self._goal_launch_task is not None:
            self._goal_launch_task.cancel()
            self._goal_launch_task = None
            self._goal_starting = False
            if self._task_id and self._store.load_goal_state(self._task_id) is None:
                self._store.set_status(self._task_id, "cancelled")
        if self._task_id is not None and self._stage == EXPLORE_STAGE:
            self._suspend_explore(self._task_id, reason="user_stop", cancel=True)
            return self.status()
        goal_state = self._store.load_goal_state(self._task_id) if self._task_id is not None else None
        if goal_state and hard_goal_budget_exhausted(goal_state):
            return self.status()
        if self._goal_supervisor is not None and self._task is not None and not self._task.done():
            self._goal_supervisor.stop("user_stop")
        if self._task_id is not None:
            goal_state = self._store.load_goal_state(self._task_id)
            stoppable = {"active", "waiting", "recovering", "dead", "disconnected", "unknown", "preempted", "blocked"}
            if goal_state is not None and (goal_state.get("status") in stoppable or
                    (goal_state.get("status") == "paused_by_user" and goal_state.get("block_reason") == "player_interaction")):
                if self._goal_supervisor is not None and not (self._task is not None and not self._task.done()):
                    self._goal_supervisor.stop("user_stop")
                goal_state = self._store.load_goal_state(self._task_id) or goal_state
                goal_state.setdefault("paused_at", time.time())
                goal_state["status"] = "paused_by_user"
                goal_state["block_reason"] = "目标由用户停止"
                self._store.save_goal_state(self._task_id, goal_state, task_status="cancelled")
        if self._runner is not None:
            self._runner.cancel()
        return self.status()

    async def close(self) -> None:
        self._closed = True
        if self._goal_launch_task is not None and not self._goal_launch_task.done():
            self._goal_launch_task.cancel()
            try:
                await self._goal_launch_task
            except asyncio.CancelledError:
                pass
            self._goal_launch_task = None
            self._goal_starting = False
        if self._goal_supervisor is not None and self._task is not None and not self._task.done():
            # Core shutdown is a recoverable interruption, not an explicit user stop.
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        elif self._runner is not None and self._task is not None and not self._task.done():
            self._runner.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            if self._task_id == self._store.running_queue_owner() and self._store.get_task(self._task_id).status == "cancelled":
                self._store.set_status(self._task_id, "disconnected")
        if self._death_task is not None and not self._death_task.done():
            self._death_task.cancel()
            try:
                await self._death_task
            except asyncio.CancelledError:
                pass
