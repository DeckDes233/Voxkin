from __future__ import annotations

import asyncio
import time

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


def _world(session: str, revision: int, *, inventory: dict | None = None) -> dict:
    return {
        "session_id": session, "revision": revision, "ready": True, "alive": True,
        "health": 20, "food": 20, "dimension": "overworld", "position": {"x": 0, "y": 64, "z": 0},
        "is_day": True, "inventory": inventory or {},
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }


async def _announce(_message: str) -> None:
    pass


@pytest.mark.asyncio
async def test_late_receipt_preserves_effect_without_advancing_new_goal(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    old_task = store.create_task("old stage", "S0", initial_goal_state={
        "schema_version": 2, "goal_id": "stage:s0", "stage": "S0", "status": "paused_by_user",
        "block_reason": "user_stop", "method_index": 0, "deadline_at": time.time() + 300,
        "counters": {"actions": 1, "attempts": {}},
        "pending_action": {
            "action_id": "old-craft", "tool": "craft", "session_id": "first", "revision": 7,
            "goal_id": "stage:s0", "method_key": "s0:craft:wooden_pickaxe",
        },
    })
    store.set_status(old_task.id, "cancelled")
    dispatch_started = asyncio.Event()
    allow_receipt = asyncio.Event()
    world = _world("second", 3)
    dispatch_calls = []

    async def dispatch(tool, arguments, timeout, *, action_id, **_):
        dispatch_calls.append(action_id)
        dispatch_started.set()
        await allow_receipt.wait()
        world.update(_world("second", 4, inventory={"wooden_pickaxe": 1, "crafting_table": 1}))
        return ActionResult(action_id, True, status="succeeded", data={"observation": dict(world)})

    manager = RunManager(dispatch, lambda: world, _announce, store, tmp_path / "runs")
    await manager.start("S0")
    await asyncio.wait_for(dispatch_started.wait(), timeout=1)
    new_task_id = manager.current_task_id
    old_deadline = store.load_goal_state(old_task.id)["deadline_at"]

    forged = ActionResult("old-craft", True, status="succeeded",
                          data={"session_id": "second", "state_revision": 9})
    assert manager.on_action_result(forged) is False
    stale = ActionResult("old-craft", True, status="succeeded",
                         data={"session_id": "first", "state_revision": 6})
    assert manager.on_action_result(stale) is False

    late = ActionResult.from_message({
        "type": "action_result", "action_id": "old-craft", "status": "succeeded",
        "session_id": "first", "state_revision": 8, "started": True,
        "effects": {"inventory_delta": {"wooden_pickaxe": 1}},
        "data": {"observation": _world("first", 8, inventory={"wooden_pickaxe": 1})},
    })
    assert manager.on_action_result(late) is True
    assert manager.on_action_result(late) is False
    prior = store.load_goal_state(old_task.id)
    assert prior["status"] == "paused_by_user" and prior["method_index"] == 0
    assert prior["deadline_at"] == old_deadline
    assert prior["counters"]["actions"] == 1
    assert prior["pending_action"] is None
    assert prior["action_history"][-1]["result_data"]["effects"] == late.data["effects"]
    assert len([row for row in store.events(old_task.id) if row["kind"] == "goal_action_recovered"]) == 1
    current = store.load_goal_state(new_task_id)
    assert current["status"] == "active"
    assert current["pending_action"]["action_id"] == dispatch_calls[0]
    assert current["method_index"] == 0

    allow_receipt.set()
    await asyncio.wait_for(manager.wait(), timeout=2)
    assert store.load_goal_state(new_task_id)["status"] == "done"
    assert len(dispatch_calls) == 1
    await manager.close()


@pytest.mark.asyncio
async def test_cancel_during_dispatch_keeps_goal_terminal_and_receipt_durable(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("wood", "S0")
    world = _world("world", 2)
    calls = 0
    entered, returned = asyncio.Event(), asyncio.Event()

    async def dispatch(tool, arguments, timeout, *, action_id, **_):
        nonlocal calls
        calls += 1
        entered.set()
        await returned.wait()
        world.update(_world("world", 3, inventory={"wooden_pickaxe": 1, "crafting_table": 1}))
        return ActionResult(action_id, True, status="succeeded", data={
            "session_id": "world", "state_revision": 3, "observation": dict(world),
        })

    runtime = GoalRuntime(GOALS["S0"], store, dispatch, lambda: world)
    running = asyncio.create_task(runtime.run(task.id))
    await asyncio.wait_for(entered.wait(), timeout=1)
    original = store.load_goal_state(task.id)
    runtime.cancel()
    returned.set()
    assert (await asyncio.wait_for(running, timeout=2))["status"] == "cancelled"
    settled = store.load_goal_state(task.id)
    assert settled["cancel_final"] is True and settled["status"] == "cancelled"
    assert settled["method_index"] == original["method_index"]
    assert settled["deadline_at"] == original["deadline_at"]
    assert settled["counters"]["actions"] == 1
    assert settled["subtask"]["dispatches"] == 1
    assert settled["pending_action"] is None
    assert settled["action_history"][-1]["receipt_confirmed"]
    assert store.get_task(task.id).status == "cancelled"
    restarted = GoalRuntime(GOALS["S0"], store, dispatch, lambda: world)
    assert (await restarted.run(task.id, resume=True))["status"] == "cancelled"
    assert calls == 1


def test_duplicate_receipt_does_not_overwrite_committed_checkpoint(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("wood", "S0")
    evidence = ("goal_action_finished", {"action_id": "already-accounted", "status": "succeeded"})
    finished = {
        "status": "done", "method_index": 1,
        "verified_goal_events": {"event-confirmed": {"action_id": "already-accounted", "evidence": {}}},
    }
    assert store.save_goal_state(task.id, finished, task_status="done", action_outcome=evidence)
    duplicate = {
        "status": "active", "method_index": 2,
        "verified_goal_events": {"event-not-confirmed": {"action_id": "already-accounted", "evidence": {}}},
    }
    assert not store.save_goal_state(task.id, duplicate, task_status="active", action_outcome=evidence)
    assert store.load_goal_state(task.id) == finished
    assert store.get_task(task.id).status == "done"
    assert store.completed_goal_events(task.id) == {"event-confirmed"}


@pytest.mark.asyncio
async def test_restart_uses_saved_terminal_result_after_bridge_ledger_is_lost(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("wood", "S0")
    world = _world("run", 11)
    queries = 0

    async def query(action_id):
        nonlocal queries
        queries += 1
        return ActionStatusResult(action_id, "succeeded", data={
            "session_id": "run", "state_revision": 12, "started": True,
            "observation": _world("run", 12, inventory={"wooden_pickaxe": 1, "crafting_table": 1}),
        })

    async def no_dispatch(*args, **kwargs):
        pytest.fail("原回执的实际库存尚未核验，不能派发新动作")

    first = GoalRuntime(GOALS["S0"], store, no_dispatch, lambda: world, action_status=query)
    original = first._new_state()
    original.update(schema_version=2, counters={**original["counters"], "actions": 1}, pending_action={
        "action_id": "saved-terminal", "tool": "craft", "session_id": "run", "revision": 10,
        "method_key": "s0:craft:wooden_pickaxe", "status": "unknown", "expected_condition": {
            "type": "inventory", "items": {"wooden_pickaxe": 1},
        },
    })
    store.save_goal_state(task.id, original)

    assert (await first.run(task.id, resume=True))["status"] == "waiting"
    checkpoint = store.load_goal_state(task.id)
    assert checkpoint["pending_action"]["status"] == "succeeded"
    assert checkpoint["pending_action"]["terminal_receipt_baseline"]["revision"] == 12
    assert not store.has_action_outcome(task.id, "saved-terminal")

    world.update(_world("run", 13, inventory={"wooden_pickaxe": 1, "crafting_table": 1}))
    restarted = GoalRuntime(GOALS["S0"], store, no_dispatch, lambda: world)
    assert (await restarted.run(task.id, resume=True))["status"] == "done"
    assert queries == 1
    assert store.has_action_outcome(task.id, "saved-terminal")
    final = store.load_goal_state(task.id)
    assert final["deadline_at"] == original["deadline_at"]
    assert final["counters"]["actions"] == 1


@pytest.mark.asyncio
async def test_stage_waits_when_checkpoint_world_id_is_no_longer_current(tmp_path, monkeypatch):
    monkeypatch.setattr("voxkin.agent.goal_runtime.MAX_READY_WAIT_S", 0.02)
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("wood", "S0")
    world = {"world_id": "different-paper-world", **_world("current", 3)}

    async def no_dispatch(*args, **kwargs):
        pytest.fail("不能从一个世界的坐标账本继续规划另一个世界")

    runtime = GoalRuntime(GOALS["S0"], store, no_dispatch, lambda: world)
    original = runtime._new_state()
    original.update(last_observation={"world_id": "original-paper-world", **_world("previous", 9)})
    store.save_goal_state(task.id, original)

    result = await runtime.run(task.id, resume=True)
    assert result["status"] == "waiting" and result["block_reason"] == "goal_world_changed"
    saved = store.load_goal_state(task.id)
    assert saved["deadline_at"] == original["deadline_at"]
    assert saved["last_observation"]["world_id"] == "original-paper-world"
    assert saved["counters"]["actions"] == 0

def test_goal_event_from_stopped_action_is_durable_without_cursor_advance(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("dragon", "S6")
    world = _world("end-session", 20)
    runtime = GoalRuntime(GOALS["S6"], store, None, lambda: world)
    runtime.task_id = task.id
    runtime.state = runtime._new_state()
    runtime.state.update(method_index=10, pending_action={
        "action_id": "stopped-fight", "tool": "fight_dragon", "session_id": "end-session", "revision": 19,
        "method_key": "s6:fight_dragon", "status": "running",
        "expected_condition": {"type": "result_event", "event": "ender_dragon_killed"},
    })
    runtime.pause()
    late = ActionResult("stopped-fight", True, status="succeeded", data={
        "session_id": "end-session", "state_revision": 20,
        "events": ["ender_dragon_killed"], "evidence": {"entity_id": 9},
    })

    assert runtime.on_action_result(late)
    assert not runtime.on_action_result(late)
    state = store.load_goal_state(task.id)
    assert state["status"] == "paused_by_user" and state["method_index"] == 10
    assert store.get_task(task.id).status == "cancelled"
    assert store.completed_goal_events(task.id) == {"ender_dragon_killed"}
    assert len([row for row in store.events(task.id) if row["kind"] == "goal_event"]) == 1
