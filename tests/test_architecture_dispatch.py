import sqlite3
from contextlib import closing
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from voxkin.agent.goal_dispatch import ActionPlan, prepare_action, reserve_action
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.outcome_reconciler import OutcomeReconciler
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def test_planning_is_repeatable_and_reservation_is_exclusive():
    goal = goal_for_stage("S4", budget_mode="adaptive")
    checkpoint = {"method_index": 2, "autonomy": {"hard_deadline_at": 113}}
    world = {"session_id": "bridge", "revision": 10, "position": {"x": 7, "y": 10, "z": 0}}
    step = StepSpec("寻找矿点", "explore_mining_site", {"direction": {"x": 1, "z": 0}}, {"type": "always"})
    plan = ActionPlan(step, "s4:relocate", None)
    original = deepcopy((checkpoint, world, step))
    first = prepare_action(goal, "S4", plan, checkpoint, world, action_id="a", now=100)
    assert first == prepare_action(goal, "S4", plan, checkpoint, world, action_id="a", now=100)
    assert prepare_action(goal, "S4", plan, checkpoint, world, action_id="late", now=113) is None
    assert (checkpoint, world, step) == original
    assert first.step.timeout_s == first.pending["timeout_s"] == 13
    first.started_event["arguments"]["direction"]["x"] = 0
    assert first.pending["arguments"]["direction"]["x"] == step.arguments["direction"]["x"] == 1
    reserve_action(checkpoint, first)
    state = deepcopy(checkpoint)
    with pytest.raises(RuntimeError):
        reserve_action(checkpoint, first)
    assert checkpoint == state


@pytest.mark.asyncio
async def test_failed_dispatch_transaction_sends_no_packet(tmp_path):
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        store.initialize()
        dispatch = AsyncMock()
        runtime = GoalRuntime(goal_for_stage("S1"), store, dispatch, lambda: {"session_id": "bridge", "revision": 12})
        runtime.task_id = store.create_task("石镐", "S1").id
        runtime.state = runtime._new_state()
        runtime._progress.initialize(runtime.state)
        runtime._save()
        initial = store.load_goal_state(runtime.task_id)
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("create trigger reject_start before insert on events when new.kind='goal_action_started' "
                       "begin select raise(abort, 'reject_start'); end")
        step = StepSpec("石镐", "craft", {"item": "stone_pickaxe", "count": 1}, {"type": "always"})
        with pytest.raises(sqlite3.IntegrityError, match="reject_start"):
            await runtime._execute_step(step, "s1:craft:stone_pickaxe", None)
        dispatch.assert_not_awaited()
        assert runtime.state == store.load_goal_state(runtime.task_id) == initial
        runtime.stop()
        stopped = store.load_goal_state(runtime.task_id)
        assert stopped["pending_action"] is None
        assert stopped["counters"] == initial["counters"]
        assert not store.events(runtime.task_id)


@pytest.mark.asyncio
async def test_stop_saved_after_planning_discards_uncommitted_reservation(tmp_path):
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        store.initialize()
        dispatch = AsyncMock()
        runtime = GoalRuntime(goal_for_stage("S1"), store, dispatch, lambda: {"session_id": "bridge", "revision": 12})
        runtime.task_id = store.create_task("石镐", "S1").id
        runtime.state = runtime._new_state()
        runtime._progress.initialize(runtime.state)
        stopped = dict(runtime.state, status="paused_by_user", block_reason="stop")
        store.save_goal_state(runtime.task_id, stopped)
        initial = store.load_goal_state(runtime.task_id)
        step = StepSpec("石镐", "craft", {"item": "stone_pickaxe", "count": 1}, {"type": "always"})
        assert await runtime._execute_step(step, "s1:craft:stone_pickaxe", None) == "cancelled"
        dispatch.assert_not_awaited()
        assert runtime.state == initial == store.load_goal_state(runtime.task_id)
        assert not store.events(runtime.task_id)


@pytest.mark.parametrize("action_id,data", [
    ("wrong-id", {}),
    ("a", {"state_revision": 9}),
    ("a", {"observation": {"session_id": "unrelated"}}),
    ("a", {"session_id": "unrelated"}),
    ("a", {"intent_id": "unrelated"}),
])
def test_unrelated_delivery_cannot_confirm_a_non_replayable_step(action_id, data):
    pending = {"action_id": "a", "revision": 10, "intent_id": "i", "session_id": "s", "effect_class": "non_replayable"}
    outcome = ActionResult(action_id, True, status="succeeded", data=data)
    delivery = OutcomeReconciler(None, None).classify_delivery(pending, outcome)
    assert (delivery.status, delivery.data, delivery.confirmed) == ("unknown", {}, False)
