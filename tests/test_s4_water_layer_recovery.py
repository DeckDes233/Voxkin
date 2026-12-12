import time
from copy import deepcopy

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.s4_water_layer_recovery import (
    S4_WATER_LAYER,
    S4_WATER_LAYER_DESCENT,
    S4_WATER_LAYER_PROBE,
    S4_WATER_LAYER_ROUTE_STOPPED,
    S4_WATER_LAYER_STEPS,
    choose_s4_water_layer_recovery,
    record_s4_water_layer_recovery,
    s4_water_layer_dispatch_eligible,
    verify_s4_water_layer_probe,
)
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


GOAL = goal_for_stage("S4", budget_mode="adaptive")
WORLD = "paper:aquifer-fixture"
START = {"x": -3, "y": 50, "z": 20}
DELTA = {"east": (1, 0), "south": (0, 1), "west": (-1, 0), "north": (0, -1)}


def offset(feet, direction, dy=0):
    x, z = DELTA[direction]
    return {"x": feet["x"] + x, "y": feet["y"] + dy, "z": feet["z"] + z}


def snapshot(feet, revision, *, direction="east", solid=None):
    return {
        "position": {**feet, "x": feet["x"] + 0.4, "z": feet["z"] + 0.6},
        "world_id": WORLD, "session_id": "bridge-session", "dimension": "overworld", "revision": revision,
        "executor": {"active_action_id": None, "safety_active": False}, "ready": True, "alive": True,
        "inventory": {"iron_pickaxe": 1, "cooked_porkchop": 5, "stick": 2, "crafting_table": 1},
        "health": 20, "food": 20, "shelter": {"inside": False}, "is_day": True,
        "overworld_mining_hostiles": [], "on_fire": False,
        "surface_access": {"settled_dry_footing": True, "covered_footing": True, "sky_light": 0},
        "overworld_mining_exits": {"origin": feet, "candidates": [
            {"direction": heading, "position": offset(feet, heading), "loaded": True,
             "feasible": heading == direction, "requires_dig": True,
             "descent_support": {"position": offset(feet, heading, -2), "loaded": True,
                                 "solid": heading == solid, "name": "gravel" if heading == solid else "water"}}
            for heading in DELTA
        ]},
    }


def stopped(direction="east"):
    origin = {**START, "y": 51}
    at_stop = snapshot(START, 12, direction=direction)
    action = {"action_id": "water-stop", "tool": "strip_mine", "method_key": "s4:descend:4:39",
              "receipt_confirmed": True, "revision": 10, "session_id": at_stop["session_id"],
              "baseline_world_id": WORLD, "baseline_position": origin,
              "expected_condition": {"type": "s4_depth_reached"}, "arguments": {"length": 0, "shaft": 12}}
    data = {"started": True, "position": START, "phase": "safe_stop", "reason": "no_safe_stair",
            "observation": deepcopy(at_stop), "observed": {"origin": origin, "position": START, "dimension": "overworld"},
            "candidates": [{"direction": heading, "ground_position": offset(START, heading, -2), "loaded": True,
                            "name": "water", "bounding_box": "empty", "reason": "hazard"} for heading in DELTA]}
    return at_stop, action, data


def action_reply(step, before, after, *, steps=8, started=True):
    rule = step.verify
    action = {"action_id": f"probe-{before['revision']}", "tool": "strip_mine", "receipt_confirmed": True,
              "baseline_world_id": WORLD, "baseline_position": before["position"],
              "session_id": before["session_id"], "revision": before["revision"],
              "expected_condition": rule, "arguments": step.arguments}
    data = {"started": started, "observation": deepcopy(after), "effects": {"tunnel_steps": steps},
            "observed": {"origin": rule["origin"], "position": after["overworld_mining_exits"]["origin"],
                         "dimension": "minecraft:overworld"}}
    return action, data


@pytest.mark.parametrize("direction", ["east", "north"])
def test_two_confirmed_same_direction_probes_unlock_ordinary_descent_only_on_new_support(direction):
    state = {"s4_descent_segments": 4, "autonomy": {"local_recoveries": 1, "hard_deadline_at": 123}}
    at_stop, action, data = stopped(direction)
    assert record_s4_water_layer_recovery(state, action, "partial", data, at_stop) == S4_WATER_LAYER
    current = at_stop
    for attempt in range(2):
        probe, key = choose_s4_water_layer_recovery(current, state, lambda _: 0)
        assert probe.verify["site"] == S4_WATER_LAYER_PROBE and probe.arguments["direction"] == direction
        assert probe.arguments["length"] == 8 and probe.arguments["keep_roof"] and probe.arguments["covered_only"]
        assert probe.retries == 0
        assert s4_water_layer_dispatch_eligible(probe.verify, current)
        assert choose_s4_water_layer_recovery(current, state, lambda attempt_key: attempt_key == key) is None
        after = snapshot(probe.verify["target"], current["revision"] + 2, direction=direction)
        call, receipt = action_reply(probe, current, after)
        assert verify_s4_water_layer_probe(call, "succeeded", receipt, after)
        assert record_s4_water_layer_recovery(state, call, "succeeded", receipt, after) == S4_WATER_LAYER_PROBE
        assert record_s4_water_layer_recovery(state, call, "succeeded", receipt, after) is None
        current = after
    assert choose_s4_water_layer_recovery(current, state, lambda _: 0) is None
    boundary = snapshot(probe.verify["target"], current["revision"] + 1, direction=direction, solid="south")
    resume, key = choose_s4_water_layer_recovery(boundary, state, lambda _: 0)
    assert resume.verify["site"] == S4_WATER_LAYER_DESCENT and resume.verify["target_y"] == 38
    assert resume.arguments["direction"] == "south" and resume.arguments["shaft"] == 12
    assert key.startswith("s4:descend:4:38:") and s4_water_layer_dispatch_eligible(resume.verify, boundary)
    assert not s4_water_layer_dispatch_eligible(resume.verify, current)
    assert state["autonomy"] == {"local_recoveries": 1, "hard_deadline_at": 123}


def test_unknown_wrong_layer_or_changed_boundary_never_authorizes_probe():
    state = {}
    current, action, receipt = stopped()
    falsified = deepcopy(receipt)
    falsified["candidates"][0]["ground_position"]["y"] -= 1
    assert record_s4_water_layer_recovery(state, action, "partial", falsified, current) is None
    unstarted = deepcopy(receipt)
    unstarted["started"] = False
    assert record_s4_water_layer_recovery(state, action, "partial", unstarted, current) is None
    assert record_s4_water_layer_recovery(state, action, "partial", receipt, current)
    for changed in ({"world_id": "paper:other"}, {"overworld_mining_hostiles": [{"name": "zombie"}]},
                    {"surface_access": {"covered_footing": True}}, {"inventory": {}}):
        assert choose_s4_water_layer_recovery({**current, **changed}, state, lambda _: 0) is None
    front = current["overworld_mining_exits"]["candidates"][0]
    front["descent_support"]["loaded"] = False
    assert choose_s4_water_layer_recovery(current, state, lambda _: 0) is None


@pytest.mark.parametrize("changed", ["world", "feet", "progress", "partial", "session"])
def test_partial_or_unverified_probe_cannot_start_the_second_probe(changed):
    state = {}
    before, initial, data = stopped()
    assert record_s4_water_layer_recovery(state, initial, "partial", data, before)
    probe, _ = choose_s4_water_layer_recovery(before, state, lambda _: 0)
    target = probe.verify["target"]
    after = snapshot(offset(target, "south") if changed == "feet" else target, 14)
    call, receipt = action_reply(probe, before, after, steps=7 if changed == "progress" else 8)
    if changed == "world":
        after["world_id"] = "changed"
    if changed == "session":
        receipt["observation"]["session_id"] = "different-from-action"
    status = "partial" if changed == "partial" else "succeeded"
    assert not verify_s4_water_layer_probe(call, status, receipt, after)
    consumed = record_s4_water_layer_recovery(state, call, status, receipt, after)
    if changed in {"world", "session"}:
        assert consumed is None and state[S4_WATER_LAYER]["probes"] == 0
    else:
        assert consumed == S4_WATER_LAYER_ROUTE_STOPPED and S4_WATER_LAYER not in state
    assert choose_s4_water_layer_recovery(after, state, lambda _: 0) is None


def test_second_probe_will_not_switch_heading_or_repeat_without_forward_support():
    state = {}
    before, initial, data = stopped()
    assert record_s4_water_layer_recovery(state, initial, "partial", data, before)
    probe, _ = choose_s4_water_layer_recovery(before, state, lambda _: 0)
    target = probe.verify["target"]
    turned = snapshot(target, 14, direction="north")
    call, receipt = action_reply(probe, before, turned)
    assert record_s4_water_layer_recovery(state, call, "succeeded", receipt, turned)
    assert choose_s4_water_layer_recovery(turned, state, lambda _: 0) is None


@pytest.mark.parametrize("status", ["blocked", "failed"])
def test_zero_step_water_stop_can_omit_harvest_receipt(status):
    at_stop, action, receipt = stopped()
    receipt.pop("observed")
    state = {}
    assert record_s4_water_layer_recovery(state, action, status, receipt, at_stop) is None
    action["baseline_position"] = at_stop["position"]
    assert record_s4_water_layer_recovery(state, action, status, receipt, at_stop) == S4_WATER_LAYER
    replay = {**action, "action_id": "new-id-same-footing"}
    assert record_s4_water_layer_recovery(state, replay, status, receipt, at_stop) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("find_support", [True, False])
async def test_runtime_spends_two_probes_and_credits_only_verified_descent(tmp_path, find_support):
    at_stop, original, stopped_data = stopped()
    current = snapshot(original["baseline_position"], original["revision"])
    calls = []

    async def dispatch(tool, args, timeout_s, action_id, **kwargs):
        nonlocal current
        calls.append((tool, args))
        pending = runtime.state["pending_action"]
        rule = pending["expected_condition"]
        if len(calls) == 1:
            current = at_stop
            return ActionResult(action_id, False, status="partial", data=stopped_data)
        if rule["site"] == S4_WATER_LAYER_PROBE:
            support = "south" if find_support and len(calls) == 3 else None
            arrived = snapshot(rule["target"], current["revision"] + 2, solid=support)
            _, data = action_reply(runtime._stage_policy.choose(current, set()).step, current, arrived)
        else:
            assert rule["site"] == S4_WATER_LAYER_DESCENT
            arrival = {**offset(rule["origin"], "south"), "y": rule["target_y"]}
            arrived = snapshot(arrival, current["revision"] + 2)
            _, data = action_reply(runtime._stage_policy.choose(current, set()).step, current, arrived, steps=0)
        current = arrived
        return ActionResult(action_id, True, status="succeeded", data=data)

    store = TaskStore(tmp_path / "water.db")
    store.initialize()
    try:
        task = store.create_task("S4", "S4")
        runtime = GoalRuntime(GOAL, store, dispatch, lambda: current)
        runtime.task_id = task.id
        runtime.state = runtime._new_state()
        runtime.state.update(s4_food_reserve_ready=True, s4_descent_segments=4)
        runtime._progress.initialize(runtime.state)
        runtime._progress.observe(runtime.state, current, time.time())
        monitor = runtime.state["autonomy"]
        watchdog = runtime.state["progress_watchdog"]
        watchdog["last_site"] = ["minecraft:overworld", -24, 20]
        hard_deadline = monitor["hard_deadline_at"]
        soft_deadline = runtime.state["deadline_at"]
        limit = watchdog["action_limit"]

        descent = runtime._stage_policy.choose(current, set())
        assert descent.step.verify["type"] == "s4_depth_reached"
        assert await runtime._execute_step(descent.step, descent.method_key, None) == "done"
        assert runtime.state[S4_WATER_LAYER]["probes"] == 0
        assert runtime._method_failure_count(descent.method_key) == 1

        for number in (1, 2):
            decision = runtime._stage_policy.choose(current, set())
            assert decision.step.verify["site"] == S4_WATER_LAYER_PROBE
            assert decision.step.arguments["fixed_direction"] is True
            assert await runtime._execute_step(decision.step, decision.method_key, None) == "done"
            current = {**current, "revision": current["revision"] + 1}
            runtime._record_observation(current)
            saved = store.load_goal_state(task.id)
            assert saved[S4_WATER_LAYER]["probes"] == number
            assert saved["s4_descent_segments"] == 4
            assert saved["deadline_at"] == soft_deadline
            assert saved["autonomy"]["verified_progress"] == 0
            assert saved["progress_watchdog"]["action_limit"] == limit

        next_action = runtime._stage_policy.choose(current, set())
        if find_support:
            assert next_action.step.verify["site"] == S4_WATER_LAYER_DESCENT
            assert await runtime._execute_step(next_action.step, next_action.method_key, None) == "done"
            assert runtime.state["s4_descent_segments"] == 5
            assert runtime.state["s4_mining_stairs"][-1]["bottom"]["y"] == 38
            assert runtime.state["progress_watchdog"]["last_progress"] == "milestone:mining_depth"
            assert monitor["verified_progress"] == 1 and S4_WATER_LAYER not in runtime.state
            assert runtime.state["s4_safe_route_fallback_pending"] is False
        else:
            assert next_action.step.verify.get("site") not in S4_WATER_LAYER_STEPS
            assert runtime.state["s4_safe_route_fallback_pending"] is True
        assert runtime.state["counters"]["actions"] == monitor["dispatches"] == len(calls)
        assert monitor["hard_deadline_at"] == hard_deadline and monitor["local_recoveries"] == monitor["escalations"] == 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_runtime_reads_inflight_probe_after_restart_without_dispatching_it_again(tmp_path):
    before, initial, stopped_data = stopped()
    store = TaskStore(tmp_path / "restart.db")
    store.initialize()
    try:
        task = store.create_task("S4", "S4")
        current = before
        returned = None

        async def lookup(action_id):
            assert action_id == returned.action_id
            return returned

        async def dispatch(*args, **kwargs):
            pytest.fail("restored probe must be reconciled via its original action ID")

        runtime = GoalRuntime(GOAL, store, dispatch, lambda: current, action_status=lookup)
        runtime.task_id = task.id
        runtime.state = runtime._new_state()
        runtime.state.update(s4_food_reserve_ready=True, s4_descent_segments=4)
        runtime._progress.initialize(runtime.state)
        runtime._progress.observe(runtime.state, before, time.time())
        runtime._record_s4_safe_stop(initial, "partial", stopped_data, before)
        decision = runtime._stage_policy.choose(before, set())
        arriving = snapshot(decision.step.verify["target"], 14)
        pending, data = action_reply(decision.step, before, arriving)
        returned = ActionStatusResult(pending["action_id"], "succeeded", data=data)
        pending.update(status="running", method_key=decision.method_key, effect_class="non_replayable")
        pending.pop("receipt_confirmed")
        runtime._progress.reserve(runtime.state, pending, time.time())
        runtime.state["pending_action"] = pending
        runtime._save()
        current = {**arriving, "session_id": "new-bridge-session", "revision": 2}
        runtime = GoalRuntime(GOAL, store, dispatch, lambda: current, action_status=lookup)
        runtime.task_id = task.id
        runtime.state = store.load_goal_state(task.id)
        assert await runtime._reconcile_pending(current)
        saved = store.load_goal_state(task.id)
        assert saved["pending_action"] is None
        assert saved[S4_WATER_LAYER]["probes"] == 1
        assert saved["counters"]["actions"] == saved["autonomy"]["dispatches"] == 1
        assert saved["autonomy"]["verified_progress"] == 0
        assert store.has_action_outcome(task.id, pending["action_id"])
        decision = runtime._stage_policy.choose(current, set())
        assert decision.step.verify["site"] == S4_WATER_LAYER_PROBE and decision.step.verify["probes"] == 1
    finally:
        store.close()
