import asyncio
import time
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.s4_stair_evidence import S4StairEvidence, classify_s4_stair_evidence
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


@pytest.fixture
def interrupted_descent():
    # Paper 1.21.1 的任务 5，动作 9238bf174a02。保留 SQLite 回执中的坐标和版本。
    identity = {"goal_id": "stage:s4", "intent_id": "stage:s4:0:strip_mine", "session_id": "bridge-session"}
    initial = {"x": 83.3, "y": 11, "z": 18.498394253477404}
    stop = {"x": 71, "y": 0, "z": 18}
    terminal = {
        "session_id": identity["session_id"],
        "world_id": "paper:world-id",
        "revision": 721,
        "ready": True,
        "alive": True,
        "dimension": "overworld",
        "position": {"x": 71.67309344761313, "y": 0, "z": 18.500460251880458},
        "health": 18,
        "inventory": {"cobblestone": 358, "cobbled_deepslate": 9, "andesite": 13},
        "surface_access": {"sky_light": 0, "exit": None},
        "executor": {"active_action_id": None, "epoch": 222, "safety_active": False, "safety_handoff_pending": False},
    }
    return {
        **identity,
        "action_id": "9238bf174a02",
        "method_key": "s4:descend:5:-1",
        "tool": "strip_mine",
        "arguments": {"shaft": 12, "length": 0, "branches": 0, "branchLength": 1, "torchInterval": 0},
        "expected_condition": {"type": "s4_depth_reached", "target_y": -1},
        "status": "partial",
        "receipt_confirmed": True,
        "baseline_world_id": terminal["world_id"],
        "baseline_position": initial,
        "dimension": "overworld",
        "revision": 709,
        "result_data": {
            **identity,
            "started": True,
            "phase": "safe_stop",
            "progress": 0,
            "reason": "stair_landing_unconfirmed",
            "position": stop,
            "state_revision": 709,
            "observation": terminal,
            "effects": {"inventory_net": {"cobblestone": 20, "cobbled_deepslate": 9, "andesite": 6}, "tunnel_steps": 0},
        },
    }


@pytest.fixture
def settled_world(interrupted_descent):
    # 后来从 HTTP 状态读取的现场观察，脚位低一格，两个水平方向的坐标都没变。
    world = deepcopy(interrupted_descent["result_data"]["observation"])
    world["revision"] = 1311
    world["position"]["y"] = -1
    world["surface_access"].update(settled_dry_footing=True, covered_footing=True)
    return world


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", ["continue", "pause", "cancel", "water", "timeout"])
@pytest.mark.parametrize("status", ["partial", "failed", "blocked"])
async def test_live_and_saved_landings_are_consumed_once(
    tmp_path, interrupted_descent, settled_world, interrupt, status, monkeypatch,
):
    row = interrupted_descent
    terminal = row["result_data"]["observation"]
    if interrupt in {"water", "timeout"}:
        row["result_data"]["position"]["y"] = -1
        terminal["position"]["y"] = -1
    world = dict(terminal, position=row["baseline_position"], revision=row["revision"])
    arrived = asyncio.Event()
    sent = []
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        store.initialize()
        goal = goal_for_stage("S4", budget_mode="adaptive")
        task_id = store.create_task("下探", "S4").id

        async def dispatch(tool, arguments, timeout, *, action_id, **kwargs):
            durable = store.load_goal_state(task_id)
            assert durable["pending_action"]["action_id"] == action_id
            assert any(e["kind"] == "goal_action_started" and e["payload"]["action_id"] == action_id
                       for e in store.events(task_id))
            sent.append(action_id)
            world.update(deepcopy(terminal))
            return ActionResult(action_id, False, status=status, data=deepcopy(row["result_data"]))

        runtime = GoalRuntime(goal, store, dispatch, lambda: world, observation_event=arrived)
        runtime.task_id = task_id
        runtime.state = runtime._new_state()
        runtime._progress.initialize(runtime.state)
        runtime.state["s4_descent_segments"] = 5
        runtime._save()
        deadline = runtime.state["autonomy"]["hard_deadline_at"]
        step = StepSpec("下探", row["tool"], row["arguments"], row["expected_condition"], effect_class="non_replayable")
        task = asyncio.create_task(runtime._execute_step(step, row["method_key"], None))
        await asyncio.sleep(0)
        if task.done():
            pytest.fail(f"未等待独立观察就结束了动作 {await task}")
        saved = store.load_goal_state(task_id)["pending_action"]
        assert saved["terminal_saved"] and saved["status"] == status
        if interrupt == "pause":
            runtime.stop()
        elif interrupt == "cancel":
            runtime.cancel()
        if interrupt == "water":
            settled_world["surface_access"].update(in_water=True, settled_dry_footing=False)
        if interrupt == "timeout":
            settled_world["surface_access"]["settled_dry_footing"] = False
            # 缩短本次等待，不改变任务的绝对截止时间。
            from voxkin.agent import goal_runtime

            clock = goal_runtime.time.monotonic
            monkeypatch.setattr(goal_runtime, "time", SimpleNamespace(monotonic=lambda: clock() + 10, time=time.time))
        world.update(settled_world)
        arrived.set()
        result = await asyncio.wait_for(task, 2)
        assert sent == [saved["action_id"]]
        if interrupt in {"water", "timeout"}:
            assert result == "blocked"
            blocked = store.load_goal_state(task_id)
            assert blocked["unresolved_action"]["action_id"] == saved["action_id"]
            assert blocked["s4_descent_segments"] == 5
            assert not store.has_action_outcome(task_id, saved["action_id"])
            return
        if interrupt != "continue":
            assert result == "cancelled"
            paused = store.load_goal_state(task_id)
            assert paused["status"] == ("cancelled" if interrupt == "cancel" else "paused_by_user")
            assert paused["s4_descent_segments"] == 5
            assert "s4_last_resolved_footing" not in paused
            if interrupt == "cancel":
                assert paused["cancel_final"] is True
                return
            runtime = GoalRuntime(goal, store, dispatch, lambda: world)
            runtime.task_id = task_id
            runtime.state = paused
            runtime.state["recovery"]["reason"] = "explicit_resume"
            runtime.state["status"] = "active"
            assert await runtime._reconcile_pending(world)
        else:
            assert result == "done"

        consumed = store.load_goal_state(task_id)
        assert consumed["pending_action"] is None
        assert consumed["s4_last_resolved_footing"]["position"] == {"x": 71, "y": -1, "z": 18}
        assert consumed["s4_descent_segments"] == 5
        assert consumed["autonomy"]["hard_deadline_at"] == deadline
        assert runtime._resolve_interrupted_action(saved, status, world, saved["result_data"])
        assert store.load_goal_state(task_id) == consumed
        events = [e["payload"] for e in store.events(task_id) if e["kind"] == "goal_action_recovered"]
        assert len(events) == 1 and events[0]["action_id"] == saved["action_id"]
        assert events[0]["verified"] is False and events[0]["status"] == status
        assert len(sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["partial", "failed", "blocked"])
@pytest.mark.parametrize("fault", ["water", "contradiction", "new_session", None])
async def test_resume_archived_stop_preserves_depth_and_only_replans_with_proof(
    tmp_path, interrupted_descent, settled_world, status, fault,
):
    row = interrupted_descent
    row.update(status=status, effect_class="non_replayable")
    world = settled_world
    world.update(food=16, is_day=False, nearby_crafting_table=False, on_fire=False,
                 overworld_mining_hostiles=[], shelter={"inside": False, "sealed": False})
    world["surface_access"]["stationary_work"] = ["placement"]
    world["inventory"].update(stick=2, oak_log=1, crafting_table=1, mutton=5, apple=1, furnace=1,
                              iron_sword=1, bucket=1, shield=1)
    if fault == "water":
        world["surface_access"].update(in_water=True, settled_dry_footing=False)
    elif fault == "new_session":
        world.update(session_id="reconnected", revision=2)
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, action_id))
        return ActionResult(action_id, False, status="unknown")

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        store.initialize()
        task_id = store.create_task("钻石镐", "S4").id
        goal = goal_for_stage("S4", budget_mode="adaptive")
        runtime = GoalRuntime(goal, store, dispatch, lambda: world, state_age_provider=lambda: 0.3)
        original = runtime._new_state()
        original.update(status="blocked", unresolved_action=deepcopy(row), action_history=[row],
                        last_observation=row["result_data"]["observation"], s4_descent_segments=5)
        if fault == "contradiction":
            row["revision"] -= 1
        runtime._progress.initialize(original)
        store.save_goal_state(task_id, original, task_status="blocked")
        await asyncio.wait_for(runtime.run(task_id, resume=True), 3)
        after = store.load_goal_state(task_id)
        assert after["s4_descent_segments"] == 5
        assert after["autonomy"]["hard_deadline_at"] == original["autonomy"]["hard_deadline_at"]
        if fault in {"water", "contradiction"}:
            assert not calls and after["unresolved_action"]["action_id"] == row["action_id"]
            assert not store.has_action_outcome(task_id, row["action_id"])
        else:
            assert len(calls) == 1 and calls[0][0] == "craft" and calls[0][1] != row["action_id"]
            events = [e["payload"] for e in store.events(task_id) if e["kind"] == "goal_action_recovered"]
            assert len(events) == 1 and events[0]["verified"] is False and events[0]["status"] == status
            assert events[0]["settled_footing"]["session_id"] == world["session_id"]


def test_real_receipt_records_movement_until_a_later_observation_confirms_footing(interrupted_descent, settled_world):
    assert classify_s4_stair_evidence(interrupted_descent) == S4StairEvidence("9238bf174a02", 721, moved_down=True)
    assert classify_s4_stair_evidence(interrupted_descent, settled_world) == S4StairEvidence(
        "9238bf174a02", 721, moved_down=True, disposition="replan", observed_revision=1311,
        settled_position={"x": 71, "y": -1, "z": 18},
    )


def test_late_footing_above_target_still_allows_replanning(interrupted_descent, settled_world):
    settled_world["position"]["y"] = 0
    result = classify_s4_stair_evidence(interrupted_descent, settled_world)
    assert result.disposition == "replan"
    assert result.settled_position == {"x": 71, "y": 0, "z": 18}


def test_same_target_depth_at_terminal_does_not_confirm_an_unsettled_landing(interrupted_descent):
    data = interrupted_descent["result_data"]
    data["position"]["y"] = -1
    data["observation"]["position"]["y"] = -1
    result = classify_s4_stair_evidence(interrupted_descent, data["observation"])
    assert result.moved_down
    assert result.disposition == "awaiting_footing"
    assert result.settled_position is None


@pytest.mark.parametrize(("container", "field", "value"), [
    ("action", "receipt_confirmed", False),
    ("action", "status", "succeeded"),
    ("action", "goal_id", "stage:s3"),
    ("action", "tool", "go_to"),
    ("action", "started", False),
    ("action", "admission", {"started": False}),
    ("data", "admission", {"started": False}),
    ("data", "started", False),
    ("data", "started", None),
    ("data", "action_id", "another-action"),
    ("data", "goal_id", "stage:s3"),
    ("data", "intent_id", "another-intent"),
    ("data", "session_id", "another-session"),
    ("data", "reason", "no_safe_stair"),
    ("data", "state_revision", 708),
    ("data", "state_revision", 722),
    ("data", "position", {"x": 72, "y": 0, "z": 18}),
    ("data", "position", {"x": 71, "y": False, "z": 18}),
    ("terminal", "revision", 709),
    ("terminal", "revision", "721"),
    ("terminal", "session_id", "another-session"),
    ("terminal", "world_id", "paper:different"),
    ("terminal", "dimension", "the_nether"),
    ("terminal", "position", {"x": 71, "y": float("nan"), "z": 18}),
])
def test_rejects_unrelated_unstarted_or_falsely_corroborated_receipts(
    interrupted_descent, settled_world, container, field, value,
):
    data = interrupted_descent["result_data"]
    records = {"action": interrupted_descent, "data": data, "terminal": data["observation"]}
    records[container][field] = value
    assert classify_s4_stair_evidence(interrupted_descent, settled_world) is None


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("revision", 721, "awaiting_footing"),
    ("revision", 720, "awaiting_footing"),
    ("revision", "1311", "awaiting_footing"),
    ("surface_access", {"dry_footing": True, "covered_footing": True}, "awaiting_footing"),
    ("surface_access", {"settled_dry_footing": True, "in_water": True}, "blocked"),
    ("world_id", "paper:unrelated", "blocked"),
    ("dimension", "the_nether", "blocked"),
    ("position", {"x": 72, "y": -1, "z": 18}, "blocked"),
    ("position", {"x": 71, "y": -2, "z": 18}, "blocked"),
    ("alive", False, "blocked"),
    ("on_fire", True, "blocked"),
    ("executor", {"active_action_id": "safety-action", "safety_active": False, "safety_handoff_pending": False},
     "awaiting_footing"),
    ("executor", {"active_action_id": None, "safety_active": False, "safety_handoff_pending": True},
     "awaiting_footing"),
])
def test_independent_observation_must_show_idle_dry_landing(interrupted_descent, settled_world, field, value, expected):
    settled_world[field] = value
    result = classify_s4_stair_evidence(interrupted_descent, settled_world)
    assert result.disposition == expected
    assert result.settled_position is None


def test_restarted_bridge_can_use_a_fresh_observation_in_the_stable_world(interrupted_descent, settled_world):
    settled_world.update(session_id="restarted-bridge", revision=2)
    assert classify_s4_stair_evidence(interrupted_descent, settled_world).disposition == "awaiting_footing"
    result = classify_s4_stair_evidence(interrupted_descent, settled_world, current_is_fresh=True)
    assert result.disposition == "replan"
    assert result.terminal_revision == 721
    assert result.observed_revision == 2


def test_session_fallback_world_id_cannot_reconcile_across_sessions(interrupted_descent, settled_world):
    previous_session = interrupted_descent["session_id"]
    interrupted_descent["baseline_world_id"] = previous_session
    interrupted_descent["result_data"]["observation"]["world_id"] = previous_session
    settled_world.update(session_id="restarted-bridge", revision=2, world_id=previous_session)
    assert classify_s4_stair_evidence(interrupted_descent, settled_world, current_is_fresh=True).disposition == "awaiting_footing"


def test_repeated_evaluation_keeps_original_evidence_and_does_not_mutate_inputs(interrupted_descent, settled_world):
    original_action, original_world = deepcopy((interrupted_descent, settled_world))
    first = classify_s4_stair_evidence(interrupted_descent, settled_world)
    assert classify_s4_stair_evidence(interrupted_descent, settled_world) == first
    assert (interrupted_descent, settled_world) == (original_action, original_world)
