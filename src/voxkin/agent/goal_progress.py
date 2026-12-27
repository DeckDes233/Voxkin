from __future__ import annotations

from voxkin.agent.terrain_policy import failed_attempts
from voxkin.agent.outcome_reconciler import ACTIVE_RECEIPTS, TERMINAL_RECEIPTS
from voxkin.agent.progress_budget import observe_progress, record_action_progress
from voxkin.agent.progress_monitor import absolute_deadline, initialize_monitor, review

MAX_SAVED_SUBTASKS = 32


class ProgressTracker:
    initialize = staticmethod(initialize_monitor)
    observe = staticmethod(observe_progress)
    review = staticmethod(review)

    @staticmethod
    def method_failures(state: dict, method_key: str) -> int:
        counters = state.get("counters") or {}
        failed = counters.get("method_failures")
        return failed_attempts(failed if isinstance(failed, dict) else counters.get("attempts") or {}, method_key)

    @staticmethod
    def action_limit(state: dict) -> int:
        budget = state["budget"]
        if budget["mode"] == "adaptive" and state.get("autonomy") is None:
            return (state.get("progress_watchdog") or {}).get("action_limit", budget["max_actions"])
        return budget["max_actions"]

    @staticmethod
    def can_dispatch(state: dict, now: float) -> bool:
        budget = state.get("budget") or {}
        monitor = state.get("autonomy")
        counters = state.get("counters") or {}
        actions = int(counters.get("actions", 0))
        if monitor:
            return (monitor["hard_deadline_at"] - now >= 5
                    and max(actions, monitor["dispatches"]) < budget["hard_actions"])
        if not budget or not state.get("deadline_at"):
            return True
        return now < absolute_deadline(state) and actions < ProgressTracker.action_limit(state)

    @staticmethod
    def reserve(state: dict, pending: dict, now: float) -> None:
        counters = state["counters"]
        counters["actions"] = int(counters.get("actions", 0)) + 1
        subtask_id = pending["method_key"]
        subtasks = state.setdefault("subtasks", {})
        previous = state.get("subtask")
        subtask = subtasks.pop(subtask_id, None)
        if subtask is None and isinstance(previous, dict) and previous.get("id") == subtask_id:
            subtask = previous
        if subtask is None:
            subtask = {"id": subtask_id, "tool": pending["tool"], "dispatches": 0}
        subtask["dispatches"] += 1
        subtask.update(action_id=pending["action_id"], status="running", receipt_confirmed=False)
        subtask.pop("reason", None)
        subtask.pop("needs_reconcile", None)
        subtask.pop("verification_error", None)
        subtasks[subtask_id] = subtask
        while len(subtasks) > MAX_SAVED_SUBTASKS:
            del subtasks[next(iter(subtasks))]
        state["subtask"] = subtask
        monitor = state.get("autonomy")
        if monitor:
            if pending["tool"] == "hunt_material" and pending["arguments"].get("item"):
                monitor["objective"] = pending["arguments"]["item"]
            pending.update(budget_phase=monitor["phase"], progress_before=monitor["verified_progress"])
            monitor["dispatches"] += 1


    @staticmethod
    def settle_subtask(state: dict, pending: dict, data: dict, *, needs_reconcile: bool = False) -> bool:
        subtask = (state.get("subtasks") or {}).get(pending.get("method_key"))
        action_id = pending.get("action_id")
        status = pending.get("status")
        if not isinstance(subtask, dict) or not action_id or subtask.get("action_id") != action_id or not status:
            return False
        updated = {**subtask, "status": status, "receipt_confirmed": pending.get("receipt_confirmed") is True}
        # 保留 Bridge 终态，同时让目标索引反映独立验收的结果。
        verification_error = pending.get("verification_error") or subtask.get("verification_error")
        if status in {"succeeded", "failed"} and verification_error:
            updated.update(status="failed", verification_error=verification_error)
            reason = "method_condition_missing"
        else:
            reason = data.get("reason")
        if isinstance(reason, str) and reason:
            updated["reason"] = reason
        else:
            updated.pop("reason", None)
        if needs_reconcile:
            updated["needs_reconcile"] = True
        else:
            updated.pop("needs_reconcile", None)

        current = state.get("subtask") or {}
        is_current = current.get("id") == subtask.get("id") and current.get("action_id") == action_id
        changed = updated != subtask or (is_current and current != updated)
        if changed:
            state["subtasks"][pending["method_key"]] = updated
            if is_current:
                state["subtask"] = updated
        return changed

    @staticmethod
    def sync_subtasks(state: dict) -> bool:
        subtasks = state.get("subtasks") or {}
        if not subtasks:
            return False
        # 以方法键和动作 ID 一起匹配；同一方法的续作可能已经占据索引。
        # 尚在对账的动作优先于历史记录，状态和是否待对账分别保存。
        actions = {}
        needs_reconcile = bool((state.get("recovery") or {}).get("needs_reconcile"))
        for key in ("pending_action", "unresolved_action"):
            action = state.get(key)
            if isinstance(action, dict) and action.get("action_id"):
                state_pending = key == "unresolved_action" or needs_reconcile or action.get("status") not in ACTIVE_RECEIPTS
                actions.setdefault((action.get("method_key"), action["action_id"]), (action, state_pending))
        for item in reversed(state.get("action_history") or []):
            if not isinstance(item, dict) or not item.get("action_id"):
                continue
            status = item.get("status")
            if (status in TERMINAL_RECEIPTS and item.get("receipt_confirmed") is True
                    or status in {"rejected_before_start", "unknown", "unknown_reconciled_for_replan"}):
                actions.setdefault((item.get("method_key"), item["action_id"]), (item, False))

        changed = False
        for method, subtask in tuple(subtasks.items()):
            if not isinstance(subtask, dict):
                continue
            evidence = actions.get((method, subtask.get("action_id")))
            if evidence is None:
                # 无可靠回执的旧索引不能被判成成功，离开在途账本后仅保留未知。
                status = subtask.get("status")
                if subtask.get("needs_reconcile") or (subtask.get("action_id") and status in ACTIVE_RECEIPTS):
                    changed |= ProgressTracker.settle_subtask(state, {
                        "method_key": method, "action_id": subtask.get("action_id"),
                        "status": "unknown" if status in ACTIVE_RECEIPTS else status,
                        "receipt_confirmed": subtask.get("receipt_confirmed") if status not in ACTIVE_RECEIPTS else False,
                    }, subtask)
                continue
            action, unsettled = evidence
            data = action.get("result_data") or {}
            changed |= ProgressTracker.settle_subtask(state, action, data, needs_reconcile=unsettled)
        return changed

    @staticmethod
    def record(state: dict, pending: dict, data: dict, now: float, *, verified: bool = False) -> None:
        ProgressTracker.settle_subtask(state, pending, data)
        record_action_progress(state, pending, data, now, verified=verified)
