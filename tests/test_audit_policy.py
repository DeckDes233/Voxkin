from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest

from voxkin.agent.goal_observation import GoalObservation
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.late_game_methods import late_method_key, prepare_late_action
from voxkin.agent.outcome_reconciler import OutcomeReconciler
from voxkin.agent.plans import S5_STEPS
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.strategy_choices import safe_to_deliberate
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


def _position(x=3, y=64, z=5):
    return {"x": x, "y": y, "z": z}


def _world(revision=10, **changes):
    return {
        "ready": True, "alive": True, "health": 20, "food": 20, "is_day": True,
        "world_id": "world-a", "session_id": "session-a", "revision": revision,
        "dimension": "overworld", "position": _position(), "inventory": {},
        "executor": {"active_action_id": None, "safety_active": False},
        "surface_access": {"connected_land": True, "dry_footing": True, "in_water": False, "sky_light": 15},
        **changes,
    }


@pytest.fixture
def store(tmp_path):
    tasks = TaskStore(tmp_path / "policy.db")
    tasks.initialize()
    yield tasks
    tasks.close()


@pytest.mark.asyncio
async def test_audit_active_action_delivery_keeps_original_reservation(store):
    task = store.create_task("wood", "S0")
    world = _world()
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append(action_id)
        return ActionResult(action_id, False, status="running")

    runtime = GoalRuntime(GOALS["S0"], store, dispatch, lambda: world)
    result = await asyncio.wait_for(runtime.run(task.id), timeout=1)
    saved = store.load_goal_state(task.id)

    assert result["status"] == "waiting"
    assert calls == [saved["pending_action"]["action_id"]]
    assert saved["pending_action"]["status"] == "running"
    assert saved["recovery"]["needs_reconcile"] is True


@pytest.mark.asyncio
async def test_audit_status_query_respects_reconciliation_timeout(store):
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def query(action_id):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    reconciler = OutcomeReconciler(store, query)
    result = await asyncio.wait_for(
        reconciler.resolve({"action_id": "pending"}, 0.03, lambda: False), timeout=0.4,
    )

    assert result.status == "unknown"
    assert entered.is_set() and cancelled.is_set()


@pytest.mark.asyncio
async def test_audit_reconnect_observation_cannot_confirm_another_sessions_action(store):
    task = store.create_task("nether return", "S5")
    world = _world(12, session_id="session-b")

    async def query(action_id):
        return ActionStatusResult(action_id, "succeeded", data={"observation": world.copy()})

    runtime = GoalRuntime(GOALS["S5"], store, None, lambda: world, action_status=query)
    runtime.task_id = task.id
    runtime.state = runtime._new_state()
    runtime.state["pending_action"] = {
        "action_id": "prior-transfer", "session_id": "session-a", "revision": 10,
        "tool": "nether_travel", "method_key": "s5:portal", "effect_class": "non_replayable",
        "expected_condition": {"type": "always"},
    }

    assert not await runtime._reconcile_pending(world)
    saved = store.load_goal_state(task.id)
    assert saved["unresolved_action"]["receipt_confirmed"] is False


def test_audit_same_session_older_world_snapshot_cannot_be_reused():
    old = _world(14, inventory={"wooden_pickaxe": 1})
    latest = _world(16)
    checks = GoalObservation(last_observation=latest)

    assert checks.state_usable(latest)[0]
    assert not checks.state_usable(old)[0]
    assert checks.state_usable(_world(1, session_id="session-b"))[0]


@pytest.mark.asyncio
async def test_audit_acceptance_action_uses_remaining_stage_time(store):
    task = store.create_task("wood", "S0")
    world = _world()
    dispatched = []
    goal = replace(GOALS["S0"], budget=replace(GOALS["S0"].budget, max_elapsed_s=10))

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        dispatched.append(timeout)
        world.update(_world(11, inventory={"wooden_pickaxe": 1, "crafting_table": 1}))
        return ActionResult(action_id, True, status="succeeded", data={"observation": world.copy()})

    runtime = GoalRuntime(goal, store, dispatch, lambda: world)
    assert (await asyncio.wait_for(runtime.run(task.id), 1))["ok"]
    assert len(dispatched) == 1 and 5 < dispatched[0] <= 10

    short_task = store.create_task("wood, last seconds", "S0")
    short_goal = replace(goal, budget=replace(goal.budget, max_elapsed_s=3))
    world.update(_world(12))
    runtime = GoalRuntime(short_goal, store, dispatch, lambda: world)
    result = await asyncio.wait_for(runtime.run(short_task.id), 1)
    assert result["block_reason"] == "budget_elapsed"
    assert len(dispatched) == 1


def test_audit_shelter_exit_requires_confirmed_outside_state(store):
    runtime = GoalRuntime(GOALS["S2"], store, None, _world)
    rule = {"type": "outside_shelter"}

    assert not runtime._verify_method_condition(rule, _world())[0]
    assert not runtime._verify_method_condition(rule, _world(shelter={"inside": None}))[0]
    assert runtime._verify_method_condition(rule, _world(shelter={"inside": False}))[0]


def test_audit_early_stone_tool_uses_carried_cobbled_deepslate(store):
    world = _world(inventory={"cobbled_deepslate": 3, "stick": 2, "crafting_table": 1})
    runtime = GoalRuntime(GOALS["S1"], store, None, lambda: world)
    decision = runtime._stage_policy.choose(world, set())

    assert decision.step.tool == "craft"
    assert decision.step.arguments == {"item": "stone_pickaxe", "count": 1}


def test_audit_deliberation_respects_unfinished_safety_handoff():
    world = _world()
    assert safe_to_deliberate(world)
    world["executor"]["safety_handoff_pending"] = True
    assert not safe_to_deliberate(world)


def test_audit_shelter_goal_waits_when_daylight_is_unknown(store):
    world = _world(shelter={
        "sealed": True, "inside": True, "size": 4, "position": _position(),
    }, nearby_beds=[_position(y=65)])
    del world["is_day"]
    runtime = GoalRuntime(GOALS["S2"], store, None, lambda: world)

    assert not runtime._stage_policy.complete(world, set(), {})[0]
    assert runtime._stage_policy.complete({**world, "is_day": True}, set(), {})[0]


def test_audit_s5_return_detour_needs_safe_nether_footing(store):
    origin = _position(x=61, y=80)
    end = _position(x=65, y=80)
    nether = _world(position=origin, dimension="the_nether", nether_mining_hostiles=[])
    base = _position(x=0, y=80)
    ledger = {"stage": "S5", "s5_portal_checkpoint": {"transition": {
        "source": {"dimension": "minecraft:overworld", "position": base, "observed": "nether_portal_block"},
        "target": {"dimension": "minecraft:the_nether", "position": base, "observed": "arrival_checkpoint"},
    }}}
    direct, _ = prepare_late_action(S5_STEPS[10], 10, nether, ledger)
    ledger["action_history"] = [{"status": "failed", "method_key": late_method_key("S5", direct, origin)}]
    detour, _ = prepare_late_action(S5_STEPS[10], 10, nether, ledger)
    runtime = GoalRuntime(GOALS["S5"], store, None, lambda: nether)
    pending = {"session_id": nether["session_id"], "revision": 10, "baseline_position": origin, "receipt_confirmed": True}
    assert detour.verify["type"] == "s5_nether_portal_detour"
    arrival = {**nether, "position": end, "revision": 11}

    assert not runtime._verify_pending_method_condition(detour.verify, arrival, pending, "succeeded", {"observation": arrival})[0]
    arrival["nether_footing"] = end
    assert runtime._verify_pending_method_condition(detour.verify, arrival, pending, "succeeded", {"observation": arrival})[0]
    arrival["nether_mining_hostiles"] = [{"name": "blaze", "distance": 5}]
    assert not runtime._verify_pending_method_condition(detour.verify, arrival, pending, "succeeded", {"observation": arrival})[0]


def test_audit_obsidian_recovery_does_not_use_water_failure_from_another_world(store):
    old = _world(11, position=_position(y=16))
    now = _world(2, session_id="session-b", world_id="world-b", position=old["position"],
                 inventory={"bucket": 1, "diamond_pickaxe": 1}, surface_access={"sky_light": 0})
    runtime = GoalRuntime(GOALS["S5"], store, None, lambda: now)
    runtime.state = {"action_history": [{
        "tool": "collect_obsidian", "status": "blocked", "receipt_confirmed": True,
        "session_id": old["session_id"], "revision": 10,
        "result_detail": "附近 64 格内没有已加载的静止水源",
        "result_data": {"observation": old}, "terminal_observation": old,
    }]}
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})

    step, _ = runtime._s5_obsidian_site(request, now, "s5:obsidian")
    assert step.tool == "collect_obsidian"


@pytest.mark.asyncio
async def test_audit_unverified_action_is_not_persisted_as_successful_subtask(store):
    task = store.create_task("wood", "S0")
    world = _world()

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        world["revision"] += 1
        return ActionResult(action_id, True, status="succeeded", data={"observation": world.copy()})

    runtime = GoalRuntime(GOALS["S0"], store, dispatch, lambda: world)
    runtime.task_id = task.id
    runtime.state = runtime._new_state()
    step = StepSpec("采木", "mine_collect", {"block": "oak_log", "count": 1},
                    {"type": "inventory", "items": {"oak_log": 1}}, effect_class="replan")

    assert await runtime._execute_step(step, "s0:oak", None) == "retry"
    saved = store.load_goal_state(task.id)
    assert saved["subtask"]["status"] == "failed"
    assert saved["subtask"]["receipt_confirmed"] is True
    assert saved["subtask"]["reason"] == "method_condition_missing"


def test_audit_exhausted_autonomy_cannot_renew_its_own_window(store):
    world = _world()
    runtime = GoalRuntime(goal_for_stage("S0", budget_mode="adaptive"), store, None, lambda: world)
    checkpoint = runtime._new_state()
    now = time.time()
    checkpoint["deadline_at"] = now - 1
    runtime._progress.initialize(checkpoint)
    monitor = checkpoint["autonomy"]
    monitor.update(local_recoveries=checkpoint["budget"]["max_local_recoveries"],
                   escalations=checkpoint["budget"]["max_escalations"])
    runtime._progress.observe(checkpoint, world, now)
    deadline = checkpoint["deadline_at"]
    action_limit = checkpoint["progress_watchdog"]["action_limit"]

    result, step = runtime._progress.review(checkpoint, world, now)

    assert (result, step) == ("budget_recovery_exhausted", None)
    assert checkpoint["deadline_at"] == deadline
    assert checkpoint["progress_watchdog"]["action_limit"] == action_limit
