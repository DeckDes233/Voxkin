from __future__ import annotations

from dataclasses import asdict

from voxkin.agent.goal_progress import ProgressTracker
from voxkin.agent.goals import GoalSpec

GOAL_STATE_VERSION = 3


def migrate_goal_checkpoint(state: dict, goal: GoalSpec, *, now: float, resume: bool) -> None:
    # 迁移只补缺失字段。已花费的时间、动作和观察上下文沿用原账本。
    state["schema_version"] = GOAL_STATE_VERSION
    state["goal_id"] = goal.goal_id
    state["stage"] = goal.stage
    state["title"] = goal.title
    state.setdefault("method_id", goal.method_id)
    state.setdefault("created_at", now)
    budget = state.setdefault("budget", asdict(goal.budget))
    if resume:
        budget.setdefault("policy_version", 1)
    for key, default in asdict(goal.budget).items():
        budget.setdefault(key, default)
    state.setdefault("deadline_at", state["created_at"] + budget["max_elapsed_s"])
    state.setdefault("method_index", 0)
    state.setdefault("night_required", False)
    state.setdefault("sleep_confirmed", False)
    state.setdefault("recovery", {
        "reason": "", "needs_reconcile": resume, "baseline_session_id": "", "baseline_revision": None,
    })
    pending = state.get("pending_action")
    if isinstance(pending, dict) and pending.get("method_key") and not state.get("subtask"):
        state["subtask"] = {
            "id": pending["method_key"], "tool": pending.get("tool"), "dispatches": 1,
            "action_id": pending.get("action_id"), "status": pending.get("status"),
        }
    if isinstance(state.get("subtask"), dict) and state["subtask"].get("id"):
        state.setdefault("subtasks", {}).setdefault(state["subtask"]["id"], state["subtask"])
    ProgressTracker.sync_subtasks(state)
