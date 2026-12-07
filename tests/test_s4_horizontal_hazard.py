from __future__ import annotations

import asyncio
import time

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.progress_budget import observe_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.s4_horizontal_recovery import S4_HORIZONTAL_FALLBACK, S4_HORIZONTAL_HAZARD
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


WORLD_ID = "paper:fixture"
STOP = {"x": 50, "y": 51, "z": 236}
FEET = {"x": 50.4998, "y": 51, "z": 236.7}
START_METHOD = {"length": 12, "branches": 0, "branchLength": 1, "shaft": False, "torchInterval": 0}
OFFSETS = {"east": (1, 0), "west": (-1, 0), "north": (0, -1), "south": (0, 1)}


def world(session="old-bridge", revision=14, andesite=22):
    return {
        "world_id": WORLD_ID, "session_id": session, "revision": revision, "dimension": "overworld",
        "ready": True, "alive": True, "health": 20, "food": 19, "is_day": False, "position": dict(FEET),
        "on_fire": False, "overworld_mining_hostiles": [], "shelter": {"inside": False},
        "surface_access": {"sky_light": 0, "covered_footing": True, "exit": {"x": 50, "y": 69, "z": 236}},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "stick": 9, "water_bucket": 1,
                      "mutton": 7, "cobblestone": 330, "andesite": andesite, "oak_planks": 1, "crafting_table": 1},
    }


def hazard(session="old-bridge", revision=18, heading="south", length=12, gained=1):
    dx, dz = OFFSETS[heading]
    obstruction = {"x": STOP["x"] + dx, "y": STOP["y"], "z": STOP["z"] + dz}
    before = {"andesite": 22} if gained else {}
    after = {"andesite": 23} if gained else {}
    inventory_net = {"andesite": 1} if gained else {}
    return {
        "phase": "safe_stop", "reason": "hazard", "progress": 0, "started": True,
        "position": obstruction, "observation": world(session, revision, 22 + gained),
        "observed": {"origin": dict(STOP), "position": dict(STOP), "dimension": "overworld",
                     "attempted_blocks": 2 if gained else 0, "inventory_start": before, "inventory": after,
                     "inventory_current": True, "processed": [
                         {"position": {**obstruction, "y": 52}, "stand": dict(STOP),
                          "attempted": True, "observed": True, "confirmed": True},
                         {"position": {**obstruction, "y": 53}, "stand": dict(STOP),
                          "attempted": True, "observed": True, "confirmed": False},
                     ] if gained else []},
        "effects": {"inventory_net": inventory_net, "tunnel_steps": 0, "collected_near_mined_blocks": {}},
        "continuation": {"world_id": WORLD_ID, "dimension": "overworld", "position": dict(STOP),
                         "requirement": {"names": [], "count": length, "mode": "tunnel_steps"},
                         "failed": [{"position": dict(STOP), "direction": heading, "reason": "hazard",
                                     "conditions": '{"terrain":[0,6,6,6,0,0,80,80,6],"tools":["iron_pickaxe"]}'}]},
    }


def archived():
    return {
        "action_id": "recorded-fallback", "tool": "strip_mine", "goal_id": "stage:s4",
        "method_key": S4_HORIZONTAL_FALLBACK, "status": "partial", "effect_class": "non_replayable",
        "expected_condition": {"type": "always"}, "arguments": START_METHOD, "receipt_confirmed": True,
        "session_id": "old-bridge", "revision": 14, "baseline_world_id": WORLD_ID, "dimension": "overworld",
        "baseline_position": dict(FEET), "result_data": hazard(), "terminal_saved": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_as", ["live", "pending_action", "unresolved_action"])
async def test_partial_horizontal_hazard_replans_without_awarding_a_tunnel(tmp_path, saved_as):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    snapshot = world() if saved_as == "live" else world(session="new-bridge", revision=2, andesite=23)
    calls = []
    initial_action = "recorded-fallback"

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        nonlocal initial_action
        calls.append((tool, args, action_id))
        if saved_as == "live" and len(calls) == 1:
            assert tool == "strip_mine" and args == START_METHOD
            initial_action = action_id
            data = hazard()
            snapshot.update(data["observation"])
            return ActionResult(action_id, True, status="partial", data=data)
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(GOALS["S4"], store, dispatch, lambda: snapshot)
    checkpoint = runtime._new_state()
    checkpoint.update(s4_safe_route_fallback_pending=True, s4_descent_segments=4)
    if saved_as != "live":
        receipt = archived()
        checkpoint.update({saved_as: receipt, "status": "blocked"})
        checkpoint["counters"]["actions"] = 26
        if saved_as == "unresolved_action":
            checkpoint["action_history"] = [receipt]
    store.save_goal_state(task.id, checkpoint, task_status="blocked" if saved_as != "live" else "active")
    result = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)

    assert result["status"] == "unknown"
    assert len(calls) == (2 if saved_as == "live" else 1)
    tool, args, new_id = calls[-1]
    assert tool == "strip_mine" and args["direction"] == "east"
    assert args["keep_roof"] and args["covered_only"]
    assert new_id != initial_action
    saved = store.load_goal_state(task.id)
    fact = saved[S4_HORIZONTAL_HAZARD]
    assert fact["inventory_net"] == {"andesite": 1} and fact["tunnel_steps"] == 0
    assert fact["position"] == STOP and fact["danger"] == {"x": 50, "y": 51, "z": 237}
    assert fact["tried_directions"] == ["south"]
    assert saved["s4_descent_segments"] == 4 and not saved.get("s4_safe_route_fallback_used")
    assert not saved.get("unresolved_action")
    assert saved["deadline_at"] == checkpoint["deadline_at"]
    assert saved["counters"]["method_failures"][S4_HORIZONTAL_FALLBACK] == 1
    assert len([row for row in saved["action_history"] if row["action_id"] == initial_action]) == 1
    events = [event["payload"] for event in store.events(task.id, limit=80)
              if event["kind"] == "goal_action_recovered" and event["payload"].get("action_id") == initial_action]
    assert len(events) == 1 and events[0]["inventory_net"] == {"andesite": 1}
    assert not events[0]["verified"]
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["foreign_world", "foreign_dimension", "unknown_receipt",
                                  "mismatched_feet", "invalid_opening", "unconfirmed_stock"])
async def test_horizontal_recovery_cannot_use_unconfirmed_or_foreign_evidence(tmp_path, fault):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    receipt = archived()
    current = world(session="reconnected", revision=2, andesite=23)
    data = receipt["result_data"]
    if fault == "foreign_world":
        current["world_id"] = "paper:other"
    elif fault == "foreign_dimension":
        current["dimension"] = "the_nether"
    elif fault == "unknown_receipt":
        receipt.update(status="unknown", receipt_confirmed=False)
    elif fault == "mismatched_feet":
        data["continuation"]["position"]["x"] += 2
    elif fault == "invalid_opening":
        data["position"]["x"] += 12
    elif fault == "unconfirmed_stock":
        data["observed"]["inventory_current"] = False
    runtime = GoalRuntime(GOALS["S4"], store, lambda *_a, **_kw: pytest.fail("不能重放未核验的动作"), lambda: current)
    checkpoint = runtime._new_state()
    checkpoint.update(status="blocked", unresolved_action=receipt, action_history=[receipt],
                      s4_safe_route_fallback_pending=True, s4_descent_segments=4)
    store.save_goal_state(task.id, checkpoint, task_status="blocked")

    assert (await runtime.run(task.id, resume=True))["status"] == "blocked"
    saved = store.load_goal_state(task.id)
    assert saved["unresolved_action"]["action_id"] == receipt["action_id"]
    assert saved.get(S4_HORIZONTAL_HAZARD) is None and saved["s4_descent_segments"] == 4
    assert not store.has_action_outcome(task.id, receipt["action_id"])
    store.close()


@pytest.mark.asyncio
async def test_covered_side_hazards_try_each_new_direction_once_then_relocate(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    snapshot = world()
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        if tool == "explore_mining_site":
            calls.append((tool, None))
            assert STOP in args["avoid_positions"]
            return ActionResult(action_id, False, status="unknown")
        heading = args.get("direction") or "south"
        calls.append((tool, heading))
        data = hazard(revision=snapshot["revision"] + 4, heading=heading, length=args["length"], gained=0)
        snapshot.update(data["observation"])
        return ActionResult(action_id, True, status="partial", data=data)

    runtime = GoalRuntime(GOALS["S4"], store, dispatch, lambda: snapshot)
    checkpoint = runtime._new_state()
    checkpoint["s4_safe_route_fallback_pending"] = True
    store.save_goal_state(task.id, checkpoint)

    assert (await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3))["status"] == "unknown"
    assert calls == [("strip_mine", direction) for direction in ("south", "east", "west", "north")] + [
        ("explore_mining_site", None),
    ]
    saved = store.load_goal_state(task.id)
    assert not saved.get("s4_safe_route_fallback_used") and not saved.get("unresolved_action")
    assert saved[S4_HORIZONTAL_HAZARD]["tried_directions"] == ["south", "east", "west", "north"]
    assert all(store.has_action_outcome(task.id, row["action_id"]) for row in saved["action_history"])
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("spent", [False, True])
async def test_expired_soft_window_uses_remaining_local_recovery_once_for_the_same_hazard(tmp_path, spent):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    goal = goal_for_stage("S4", budget_mode="adaptive")
    snapshot = world(session="reconnected", revision=2, andesite=23)
    receipt = archived()
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args.get("direction")))
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(goal, store, dispatch, lambda: snapshot)
    checkpoint = runtime._new_state()
    initialize_monitor(checkpoint)
    observe_progress(checkpoint, world(), time.time())
    monitor = checkpoint["autonomy"]
    checkpoint.update(status="blocked", s4_safe_route_fallback_pending=True, s4_food_reserve_ready=True,
                      unresolved_action=receipt, action_history=[receipt], deadline_at=time.time() - 30)
    checkpoint["counters"]["actions"] = 26
    monitor.update(escalations=checkpoint["budget"]["max_escalations"], dispatches=30,
                   window_end=32, failed_tool="strip_mine", failed_action_id=receipt["action_id"])
    if spent:
        monitor["s4_horizontal_recovery_incident"] = receipt["action_id"]
        monitor["local_recoveries"] = 1
    store.save_goal_state(task.id, checkpoint, task_status="blocked")

    result = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)

    saved = store.load_goal_state(task.id)
    progress = saved["autonomy"]
    assert progress["hard_deadline_at"] == monitor["hard_deadline_at"] and progress["escalations"] == monitor["escalations"]
    assert progress["s4_horizontal_recovery_incident"] == receipt["action_id"]
    assert progress["local_recoveries"] == 1 and saved[S4_HORIZONTAL_HAZARD]["tried_directions"] == ["south"]
    assert store.has_action_outcome(task.id, receipt["action_id"])
    if spent:
        assert result["block_reason"] == "budget_recovery_exhausted" and calls == []
        assert progress["dispatches"] == 30 and saved["counters"]["actions"] == 26
    else:
        assert result["status"] == "unknown" and calls == [("strip_mine", "east")]
        assert progress["dispatches"] == 31 and saved["counters"]["actions"] == 27
    store.close()
