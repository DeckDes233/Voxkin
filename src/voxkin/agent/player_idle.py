from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from voxkin.agent.actions import ActionError
from voxkin.agent.arbiter import ActionArbiter
from voxkin.agent.cognitive_recovery import FORTRESS_SAFETY_WAIT_REASON
from voxkin.agent.goal_methods import choose_s3_preflight_action
from voxkin.agent.goals import HARD_GOAL_BUDGET_REASONS, inventory_count
from voxkin.agent.progress import STAGES, stage_by_id
from voxkin.agent.progress_budget import SURVIVAL_SHELTER_READY
from voxkin.agent.run_manager import RunManager
from voxkin.bridge.protocol import safety_holds_executor
from voxkin.intent import is_speech_stop, is_stop


logger = logging.getLogger(__name__)

SURVIVAL_AFTER_S = 600
RESUME_AFTER_S = 300
TAKEOVER_OFFER_S = 45
TAKEOVER_YES = frozenset({"好", "好的", "好啊", "好呀", "好来吧", "好过来吧", "可以", "行", "来吧", "过来", "过来吧",
                          "现在过来", "是", "是的", "对", "对的", "确认", "yes", "ok", "okay", "come here"})
TAKEOVER_NO = frozenset({"不用", "不用了", "不要", "不用过来", "不要过来", "不", "不来", "继续", "你继续", "no"})
SURVIVAL_ACTIVITY = {
    "S0": "备木头和工具", "S1": "做石制工具", "S2": "准备过夜", "S3": "准备铁装",
    "S4": "找钻石", "S5": "准备下界和末影珍珠", "S6": "推进末地通关",
}
ACTION_ACTIVITY = {
    "collect_flint": "找砂砾做打火石", "smelt": "烧东西", "smelt_batch": "烧东西",
    "deep_mine": "挖矿", "strip_mine": "挖矿道", "sleep_safe": "准备睡觉",
}


class PlayerIdle:
    """按真实前置依赖推进生存目标，收到玩家肯定答复后才交回执行权。"""

    def __init__(
        self,
        arbiter: ActionArbiter,
        runs: RunManager,
        world: Callable[[], dict[str, Any]],
        state_age: Callable[[], float],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._arbiter = arbiter
        self._runs = runs
        self._world = world
        self._state_age = state_age
        self._clock = clock
        self._last_interaction = clock()
        self._seen_world = False
        self._idle_delay_s = SURVIVAL_AFTER_S
        self._takeover_offers: dict[str, float] = {}
        self._start_stage = self._stage = STAGES[0].id
        self._task_id: int | None = None
        self._tasks: dict[str, int] = {}
        self._pursuit_stopped = False
        saved = self._runs.status()
        if (saved.get("goal") or {}).get("survival_plan") or saved.get("goal_status") == "paused_by_user":
            self._load_checkpoint(saved)
        if saved.get("goal_status") == "paused_by_user":
            if saved.get("blocked_reason") == "player_interaction":
                self._idle_delay_s = RESUME_AFTER_S
            else:
                self._pursuit_stopped = True
        self._survival_requested = False
        self._resume_requested = False
        self._blocked_at: tuple[Any, ...] | None = None
        self._phase = "survival_paused" if self._pursuit_stopped else "waiting"
        self._stop_on_hard_budget(saved.get("goal_status"), saved.get("blocked_reason"))

    @property
    def owns_run(self) -> bool:
        return self._task_id is not None and self._runs.current_task_id == self._task_id

    @property
    def driving_survival(self) -> bool:
        return not self._pursuit_stopped and (self._survival_requested or (self.owns_run and self._runs.running))

    def _required_stages(self) -> list[str]:
        stages = [stage.id for stage in STAGES]
        return stages[stages.index(self._start_stage):]

    def status(self) -> dict[str, Any]:
        goals = {stage: self._runs.survival_goal_progress(task_id) for stage, task_id in self._tasks.items()}
        shelter = goals.get("S2")
        if (shelter and shelter.get("block_reason") not in HARD_GOAL_BUDGET_REASONS
                and self._runs.s2_wool_recovery_ready(shelter["task_id"], self._world() or {}) is False):
            shelter["status"] = "deferred"
        return {
            "enabled": True,
            "phase": self._phase,
            "elapsed_s": round(self._clock() - self._last_interaction, 1) if self._seen_world else 0,
            "idle_delay_s": self._idle_delay_s,
            "survival_requested": self._survival_requested,
            "survival_stage": self._stage if self._task_id is not None else None,
            "survival_task_id": self._task_id,
            "required_stages": self._required_stages(),
            "goals": goals,
        }

    async def start_survival(self, *, task_id: int | None = None) -> dict[str, Any]:
        if self._runs.running:
            if not self.owns_run or (task_id is not None and task_id not in self._tasks.values()):
                raise ValueError("另一个 Minecraft 任务正在运行")
        elif task_id is not None:
            self._load_checkpoint(self._runs.survival_checkpoint(task_id))
        elif not self._stage:
            return self.status()
        else:
            self._restore_checkpoint()
        if self._task_id is not None and self._stop_on_hard_budget(*self._runs.goal_outcome(self._task_id)):
            return self.status()
        self._takeover_offers.clear()
        self._survival_requested = True
        self._resume_requested = not self._runs.running
        self._pursuit_stopped = False
        self._blocked_at = None
        self._phase = "survival" if self._runs.running else "survival_requested"
        return self.status()

    def stop_survival(self) -> None:
        self._takeover_offers.clear()
        self._survival_requested = False
        self._resume_requested = False
        self._blocked_at = None
        self._pursuit_stopped = True
        self._phase = "survival_paused"

    def _stop_on_hard_budget(self, status: str | None, reason: str | None) -> bool:
        if status != "blocked" or reason not in HARD_GOAL_BUDGET_REASONS:
            return False
        self._takeover_offers.clear()
        self._survival_requested = False
        self._resume_requested = False
        self._blocked_at = None
        self._pursuit_stopped = True
        self._phase = "survival_blocked"
        return True

    def _load_checkpoint(self, saved: dict[str, Any]) -> None:
        task_id, stage = saved.get("task_id"), saved.get("stage", "")
        if not saved.get("goal_status") or task_id is None or stage_by_id(stage) is None:
            return
        plan = (saved.get("goal") or {}).get("survival_plan") or {}
        start_stage = plan.get("start_stage")
        self._start_stage = start_stage if stage_by_id(start_stage) else stage
        self._stage, self._task_id = stage, task_id
        self._tasks = {key: value for key, value in (plan.get("tasks") or {}).items()
                       if stage_by_id(key) is not None and type(value) is int and value > 0}
        self._tasks[stage] = task_id

    def _restore_checkpoint(self) -> None:
        if not self._tasks and self._stage:
            self._load_checkpoint(self._runs.status())

    async def player_turn(self, text: str, player: str) -> tuple[str, dict[str, Any] | None]:
        if is_speech_stop(text):
            return "", None
        if is_stop(text):
            await self.player_interaction(stop=True)
            return "", None
        answer = text.casefold().replace("，", "").replace(",", "").strip(" \t\r\n。！？、!?.")
        now = self._clock()
        self._takeover_offers = {name: expires for name, expires in self._takeover_offers.items() if now <= expires}
        if player in self._takeover_offers and answer in TAKEOVER_YES:
            await self.player_interaction(takeover=True)
            return "好，我现在过来。", {"name": "come_to_player", "arguments": {"player": player} if player else {}}
        if player in self._takeover_offers and answer in TAKEOVER_NO:
            self._takeover_offers.pop(player)
            return "好，我继续。", None
        if self.driving_survival:
            self._takeover_offers[player] = now + TAKEOVER_OFFER_S
            activity = self._current_activity()
            return f"我在{activity}，要我现在过来吗？", None
        await self.player_interaction()
        return "", None

    def _current_activity(self) -> str:
        pending = (self._runs.status().get("pending_action") or {}) if self.owns_run else {}
        tool = pending.get("tool")
        args = pending.get("arguments") or {}
        if args.get("prefer_riverbank") or args.get("riverbank_only"):
            return "沿河岸找砂砾"
        if tool == "strip_mine" and args.get("rise"):
            return "沿台阶往上走"
        return ACTION_ACTIVITY.get(tool) or SURVIVAL_ACTIVITY.get(self._stage, "继续生存")

    async def player_interaction(self, *, stop: bool = False, takeover: bool = False) -> None:
        self._last_interaction = self._clock()
        self._takeover_offers.clear()
        if takeover:
            self._idle_delay_s = RESUME_AFTER_S
        if stop:
            self.stop_survival()
        self._survival_requested = False
        self._resume_requested = False
        self._blocked_at = None
        self._phase = "survival_paused" if self._pursuit_stopped else "waiting"
        if self.owns_run and self._runs.running:
            action_id = self._runs.pause_for_player(self._task_id, explicit=stop)
            if action_id:
                await self._arbiter.cancel(action_id, "玩家接手，保留通关检查点", "preempted")

    def _ready(self, world: dict[str, Any]) -> bool:
        executor = world.get("executor") or {}
        action = str(executor.get("active_action_id") or "")
        return bool(
            world.get("ready") is True and world.get("alive") is True and world.get("session_id")
            and 0 <= self._state_age() <= 15 and (not action or action.startswith("wander-"))
            and not safety_holds_executor(world)
        )

    @staticmethod
    def _evidence(world: dict[str, Any]) -> tuple[Any, ...]:
        position = world.get("position") or {}
        region = tuple(int(position.get(axis, 0)) // 8 for axis in "xyz")
        inventory = tuple(sorted((world.get("inventory") or {}).items()))
        return (world.get("session_id"), world.get("dimension"), region, inventory,
                world.get("health"), world.get("is_day"))

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except (ActionError, KeyError, ValueError) as error:
                logger.warning("玩家空闲任务暂缓：%s", error)
            await asyncio.sleep(1)

    async def tick(self) -> None:
        world = self._world() or {}
        if not self._seen_world:
            if not world.get("ready") or not world.get("session_id"):
                return
            self._seen_world = True
            self._last_interaction = self._clock()
        elapsed = self._clock() - self._last_interaction
        if self._pursuit_stopped or not self._stage or self._runs.running or not self._ready(world):
            return
        if not self._survival_requested and elapsed < self._idle_delay_s:
            return
        after_idle = not self._survival_requested
        if after_idle:
            self._restore_checkpoint()
            self._survival_requested = True
        await self._advance_survival(world, after_idle=after_idle)

    def _next_work(self, world: dict[str, Any]) -> tuple[str, int | None]:
        shelter_pending = False
        for stage in self._required_stages():
            task_id = self._tasks.get(stage)
            if task_id is None:
                if stage == "S3" and shelter_pending:
                    inventory = world.get("inventory") or {}
                    has_mining_supplies = any(inventory_count(inventory, item)
                                              for item in ("stone_pickaxe", "iron_pickaxe", "raw_iron", "iron_ingot"))
                    if not has_mining_supplies:
                        ready, preparation = choose_s3_preflight_action(world, {})
                        if not ready and preparation is None:
                            return "", None
                return stage, None
            outcome, reason = self._runs.goal_outcome(task_id)
            if outcome == "done":
                continue
            # S2 是保留的过夜目标，S3 的真实前置只有 S1 的工具。
            if (stage == "S2" and reason not in HARD_GOAL_BUDGET_REASONS
                    and self._runs.s2_wool_recovery_ready(task_id, world) is False):
                shelter_pending = True
                continue
            return stage, task_id
        return "", None

    async def _advance_survival(self, world: dict[str, Any], *, after_idle: bool = False) -> None:
        resume_requested = self._resume_requested
        self._resume_requested = False
        stage, task_id = self._next_work(world)
        if not stage:
            if all(s in self._tasks and self._runs.goal_outcome(self._tasks[s])[0] == "done"
                   for s in self._required_stages()):
                self._stage, self._task_id = "", None
                self._survival_requested = False
                self._phase = "complete"
            else:
                self._phase = "survival_blocked"
            return
        if (stage, task_id) != (self._stage, self._task_id):
            self._stage, self._task_id = stage, task_id
            self._blocked_at = None
        plan = {"start_stage": self._start_stage, "tasks": dict(self._tasks)}
        if task_id is None:
            saved = await self._runs.start(stage, budget_mode="adaptive", survival_plan=plan)
            self._task_id = saved.get("task_id")
            if self._task_id is not None:
                self._tasks[stage] = self._task_id
            self._phase = "survival"
            return

        outcome, reason = self._runs.goal_outcome(task_id)
        if self._stop_on_hard_budget(outcome, reason):
            return
        wool_ready = stage == "S2" and self._runs.s2_wool_recovery_ready(task_id, world) is True
        resume_requested = (
            resume_requested or wool_ready or (outcome == "waiting" and reason == SURVIVAL_SHELTER_READY)
        )
        resume_requested = resume_requested or (after_idle and outcome in {
            "active", "waiting", "recovering", "blocked", "failed", "disconnected", "preempted", "dead", "unknown",
        })
        if outcome == "waiting" and reason == FORTRESS_SAFETY_WAIT_REASON and not resume_requested:
            self._phase = "survival" if self._runs.on_state_update(world) else "survival_blocked"
            return
        if not resume_requested and outcome in {"blocked", "failed", "disconnected", "preempted", "recovering", "waiting"}:
            evidence = self._evidence(world)
            resume_requested = self._blocked_at is not None and self._blocked_at != evidence
            self._blocked_at = None if resume_requested else evidence
            if not resume_requested:
                self._phase = "survival_blocked"
                return
        if resume_requested or (outcome == "paused_by_user" and reason == "player_interaction"):
            self._phase = "survival"
            await self._runs.resume(task_id, survival_plan=plan)
            return
        self._survival_requested = False
        self._pursuit_stopped = outcome in {"paused_by_user", "cancelled"}
        self._phase = "survival_paused"
