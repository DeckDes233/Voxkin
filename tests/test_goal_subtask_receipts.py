from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from voxkin.agent.actions import ActionError
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


WORLD = "paper:s4-test"
SESSION = "s4-test-session"


def _world(y: int = 83, revision: int = 75, *, safety: bool = False) -> dict:
    return {
        "world_id": WORLD, "session_id": SESSION, "revision": revision,
        "ready": True, "alive": True, "health": 20, "food": 19, "dimension": "overworld",
        "position": {"x": 24.5, "y": y, "z": 218.5}, "is_day": True,
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1,
                      "mutton": 8, "cobblestone": 225, "stick": 9},
        "executor": {"active_action_id": None, "safety_active": safety, "safety_handoff_pending": safety},
        "surface_access": {"sky_light": 0, "dry_footing": True, "covered_footing": True},
        "shelter": {"inside": False}, "overworld_mining_hostiles": [], "on_fire": False,
        "nearby_crafting_table": True,
    }


@pytest.mark.asyncio
async def test_confirmed_s4_safety_preemption_settles_index_and_preserves_pending_until_clear(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    world = _world()
    observation_event = asyncio.Event()
    receipts = asyncio.Event()
    calls = []

    async def dispatch(tool, arguments, timeout, *, action_id, **kwargs):
        calls.append(action_id)
        assert tool == "strip_mine"
        if len(calls) > 1:
            return ActionResult(action_id, False, status="unknown")
        assert arguments["shaft"] == 12
        world.update(_world(75, 76, safety=True))
        observed = deepcopy(world)
        receipts.set()
        result = ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "preempted",
            "session_id": SESSION, "state_revision": 76, "started": True, "reason": "harvest_interrupted",
            "data": {"observation": observed, "preempt_cause": "safety_priority",
                     "safety_interruption": {"event": "hostile_nearby", "safety_action_id": "skeleton-reflex",
                                             "position": observed["position"]}},
        })
        raise ActionError("Bridge 安全抢占", action_id=result.action_id, status=result.status,
                          data=result.data, receipt_confirmed=True)

    runtime = GoalRuntime(GOALS["S4"], store, dispatch, lambda: world, observation_event=observation_event)
    checkpoint = runtime._new_state()
    checkpoint["s4_descent_segments"] = 3
    store.save_goal_state(task.id, checkpoint)
    running = asyncio.create_task(runtime.run(task.id, resume=True))
    try:
        await asyncio.wait_for(receipts.wait(), 2)
        waiting = store.load_goal_state(task.id)
        pending = waiting["pending_action"]
        method = pending["method_key"]
        assert pending["action_id"] == calls[0]
        assert waiting["subtasks"][method]["status"] == "preempted"
        assert waiting["subtasks"][method]["receipt_confirmed"] is True
        assert waiting["subtasks"][method]["needs_reconcile"] is True

        world.update(_world(76, 91))
        observation_event.set()
        assert (await asyncio.wait_for(running, 3))["status"] == "unknown"
        saved = store.load_goal_state(task.id)
        old = saved["subtasks"][method]
        assert old["action_id"] == calls[0] and old["status"] == "preempted"
        assert old["receipt_confirmed"] is True and "needs_reconcile" not in old
        assert old["reason"] == "harvest_interrupted" and old["dispatches"] == 1
        assert saved["action_history"][-1]["action_id"] == calls[0]
        assert saved["pending_action"]["action_id"] == calls[1]
        assert saved["subtask"]["action_id"] == calls[1]
        assert saved["subtask"]["status"] == "unknown"
        assert saved["subtask"]["receipt_confirmed"] is False and saved["subtask"]["needs_reconcile"] is True
        assert saved["deadline_at"] == checkpoint["deadline_at"]
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        store.close()


@pytest.mark.asyncio
async def test_v3_repair_matches_action_id_and_preserves_unknown_and_original_budget(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    async def no_dispatch(*args, **kwargs):
        pytest.fail("暂停检查点迁移不能派发")
    runtime = GoalRuntime(GOALS["S4"], store, no_dispatch, _world)
    checkpoint = runtime._new_state()
    old = {"id": "s4:descend:3:71", "tool": "strip_mine", "dispatches": 1, "action_id": "old", "status": "running"}
    current = {**old, "id": "same-method", "dispatches": 2, "action_id": "current", "status": "running"}
    uncertain = {**old, "id": "uncertain-method", "action_id": "unknown", "status": "running"}
    checkpoint.update(schema_version=3, status="paused_by_user", block_reason="user_stop",
                      subtask=current, subtasks={old["id"]: old, current["id"]: current, uncertain["id"]: uncertain},
                      pending_action={"action_id": "current", "method_key": current["id"], "status": "running"},
                      unresolved_action={"action_id": "unknown", "method_key": uncertain["id"], "status": "unknown"},
                      action_history=[
                          {"action_id": "old", "method_key": old["id"], "status": "preempted",
                           "receipt_confirmed": True, "result_data": {"reason": "harvest_interrupted"}},
                          {"action_id": "previous", "method_key": current["id"], "status": "partial",
                           "receipt_confirmed": True},
                      ])
    checkpoint["counters"]["actions"] = 24
    store.save_goal_state(task.id, checkpoint, task_status="cancelled")
    assert (await runtime.run(task.id, resume=True))["status"] == "cancelled"
    result = store.load_goal_state(task.id)
    assert result["subtasks"][old["id"]]["status"] == "preempted"
    assert result["subtasks"][current["id"]]["action_id"] == "current"
    assert result["subtasks"][current["id"]]["status"] == "running"
    assert result["subtask"]["dispatches"] == 2
    assert result["subtasks"][uncertain["id"]]["status"] == "unknown"
    assert result["subtasks"][uncertain["id"]]["receipt_confirmed"] is False
    assert result["subtasks"][uncertain["id"]]["needs_reconcile"] is True
    for key in ("pending_action", "unresolved_action", "deadline_at", "budget", "counters", "action_history"):
        assert result[key] == checkpoint[key]
    assert (await runtime.run(task.id, resume=True))["status"] == "cancelled"
    assert store.load_goal_state(task.id) == result
    store.close()
