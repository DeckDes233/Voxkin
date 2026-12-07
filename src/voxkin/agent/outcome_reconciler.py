from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionStatusResult

ACTIVE_RECEIPTS = frozenset({"queued", "accepted", "running", "cancelling", "preempting"})
TERMINAL_RECEIPTS = frozenset({"succeeded", "partial", "failed", "blocked", "cancelled", "preempted", "dead", "disconnected"})


class OutcomeReconciler:
    def __init__(self, store: TaskStore, query: Callable[[str], Awaitable[ActionStatusResult]] | None) -> None:
        self.store = store
        self.query = query

    def consumed(self, task_id: int | None, action_id: str) -> bool:
        return task_id is not None and bool(action_id) and self.store.has_action_outcome(task_id, action_id)

    @staticmethod
    def receipt_matches(pending: dict, action_id: str, data: dict, *, check_observation: bool = False) -> bool:
        if action_id != pending.get("action_id"):
            return False
        for field in ("goal_id", "intent_id", "session_id"):
            if pending.get(field) and data.get(field) and pending[field] != data[field]:
                return False
        sample = data.get("observation")
        if check_observation and isinstance(sample, dict):
            if pending.get("session_id") and sample.get("session_id") and pending["session_id"] != sample["session_id"]:
                return False
        revision = data.get("state_revision")
        baseline = pending.get("revision")
        return not (type(revision) is int and type(baseline) is int and revision < baseline)

    def validate_delivery(
        self, pending: dict, action_id: str, status: str, data: dict, *, confirmed: bool,
    ) -> tuple[str, dict, bool]:
        if not self.receipt_matches(pending, action_id, data):
            return "unknown", {}, False
        if self.receipt_matches(pending, action_id, data, check_observation=True):
            return status, data, confirmed
        if (pending.get("effect_class") == "replan" and not data.get("session_id")
                and status in {"failed", "blocked", "partial"}):
            # 旧桥可能把另一会话的图像嵌入原动作失败回执。丢弃效果，只允许按当前缺口重选。
            return status, {}, False
        return "unknown", {}, False

    @staticmethod
    def history_entry(pending: dict, data: dict, detail: str) -> dict:
        return {
            **pending, "result_data": data, "result_detail": detail, "resolved_at": time.time(),
            "terminal_observation": data.get("observation"),
        }

    async def _query(self, pending: dict) -> ActionStatusResult:
        action_id = pending["action_id"]
        if self.query is None:
            return ActionStatusResult(action_id, "unknown", "Core 没有 Bridge 对账接口")
        try:
            result = await self.query(action_id)
        except Exception as error:
            return ActionStatusResult(action_id, "unknown", f"action_status 查询失败：{error}")
        if not self.receipt_matches(pending, result.action_id, result.data):
            return ActionStatusResult(action_id, "unknown", "动作查询回执身份或版本不符")
        return result

    async def resolve(
        self, pending: dict, timeout: float, stopped: Callable[[], bool], *,
        saved_result: ActionStatusResult | None = None, refresh_legacy: bool = False,
    ) -> ActionStatusResult:
        deadline = time.monotonic() + timeout
        if saved_result is None:
            result = await self._query(pending)
        else:
            result = saved_result
            if refresh_legacy and self.query is not None:
                # 旧回执缺少会话与观察时允许补查，Bridge 忘记结果也仍保留已确认的终态。
                fresh = await self._query(pending)
                if fresh.status == saved_result.status and self.receipt_matches(
                    pending, fresh.action_id, fresh.data, check_observation=True,
                ):
                    result = fresh
        while result.status in ACTIVE_RECEIPTS and time.monotonic() < deadline and not stopped():
            await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
            if stopped():
                break
            result = await self._query(pending)
        return result
