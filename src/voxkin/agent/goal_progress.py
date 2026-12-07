from __future__ import annotations

from voxkin.agent.progress_budget import observe_progress, record_action_progress
from voxkin.agent.progress_monitor import absolute_deadline, initialize_monitor, review

MAX_SAVED_SUBTASKS = 32


class ProgressTracker:
    initialize = staticmethod(initialize_monitor)
    observe = staticmethod(observe_progress)
    review = staticmethod(review)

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
        subtask.update(action_id=pending["action_id"], status="running")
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
    def settle_subtask(state: dict, pending: dict, data: dict) -> None:
        subtask = (state.get("subtasks") or {}).get(pending.get("method_key"))
        if not subtask or subtask.get("action_id") != pending.get("action_id"):
            return
        subtask.update(status=pending.get("status"), receipt_confirmed=pending.get("receipt_confirmed") is True)
        reason = data.get("reason")
        if isinstance(reason, str) and reason:
            subtask["reason"] = reason
        else:
            subtask.pop("reason", None)
        if (state.get("subtask") or {}).get("id") == subtask["id"]:
            state["subtask"] = subtask

    @staticmethod
    def record(state: dict, pending: dict, data: dict, now: float, *, verified: bool = False) -> None:
        ProgressTracker.settle_subtask(state, pending, data)
        record_action_progress(state, pending, data, now, verified=verified)
