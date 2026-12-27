import time
from copy import deepcopy

import pytest

from voxkin.agent.goal_methods import choose_s4_preflight_action
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import record_action_progress
from voxkin.agent.progress_monitor import review
from voxkin.agent.tasks import TaskStore


@pytest.fixture
def supply(tmp_path):
    world = {"session_id": "current", "revision": 42, "world_id": "paper:supply", "dimension": "overworld",
             "position": {"x": 51.5, "y": 30, "z": 49.4}, "alive": True, "ready": True, "on_fire": False,
             "is_day": True, "health": 10.5, "food": 17, "inventory_free_slots": 9,
             "inventory": {"crafting_table": 1, "diamond": 3, "mutton": 4, "cobblestone": 60},
             "surface_access": {"sky_light": 0, "covered_footing": True, "settled_dry_footing": True},
             "overworld_mining_hostiles": [], "overworld_search_hostiles": [],
             "executor": {"active_action_id": None, "safety_active": False},
             "shelter": {"inside": False, "size": 4, "position": {"x": 30, "y": 67, "z": 41}}}
    terminal = {**deepcopy(world), "session_id": "previous", "revision": 10}
    last = {"goal_id": "stage:s4", "action_id": "missing", "receipt_confirmed": True, "tool": "craft",
            "arguments": {"item": "diamond_pickaxe", "count": 1}, "method_key": "s4:craft:diamond_pickaxe:portable_table",
            "baseline_world_id": world["world_id"], "session_id": "previous", "revision": 8, "status": "blocked",
            "result_data": {"reason": "blocked", "started": True, "observation": terminal}}
    store = TaskStore(tmp_path / "supply.db")
    store.initialize()
    try:
        runtime = GoalRuntime(goal_for_stage("S4", budget_mode="adaptive"), store, None, lambda: world)
        runtime.task_id = store.create_task("S4", "S4").id
        state = runtime.state = runtime._new_state()
        runtime._progress.initialize(state)
        runtime._progress.observe(state, world, time.time())
        state.update(s4_threat_position={"x": 51, "y": 31, "z": 49}, action_history=[last], s4_descent_segments=5)
        state["autonomy"].update(reason="budget_recovery_exhausted", phase="STAGNATING", local_recoveries=1,
                                  escalations=2, failed_tool="craft", failed_action_id="missing", receipt_ids=["missing"],
                                  review_reason="REPEATED_FAILURE", dispatches=31, incident_open=False)
        state["counters"].update(actions=24, method_failures={"s4:surface_route:shelter_anchor": 1})
        state["progress_watchdog"]["action_limit"] = 41
        yield runtime, world, state
    finally:
        store.close()


def test_old_threat_cannot_skip_diamond_handle_or_safety_checks(supply):
    runtime, world, state = supply
    world.update(health=19, food=20)
    ready, step = choose_s4_preflight_action(world, state)
    assert not ready and step.tool == "goto" and step.verify["site"] == "supply_ascent"
    world["overworld_mining_hostiles"] = [{"name": "zombie"}]
    assert choose_s4_preflight_action(world, state) == (False, None)
    world["overworld_mining_hostiles"] = []
    world["inventory"]["oak_planks"] = 2
    assert runtime._stage_policy._choose_s4(world).step.arguments["item"] == "stick"
    world["inventory"]["stick"] = 2
    assert runtime._stage_policy._choose_s4(world).step.arguments["item"] == "diamond_pickaxe"


@pytest.mark.asyncio
async def test_resumed_blocked_craft_spends_one_local_recovery_and_returns_for_supplies(supply):
    runtime, world, state = supply
    monitor = state["autonomy"]
    deadline = monitor["hard_deadline_at"]
    plan = await runtime._plan_stage_action(world, set(), "", None)
    assert plan.step.tool == "eat_if_hungry" and plan.step.arguments["threshold"] >= 18
    assert (monitor["local_recoveries"], monitor["escalations"], monitor["dispatches"]) == (2, 2, 31)
    world.update(health=15, food=19, revision=44)
    monitor.update(phase="STAGNATING")
    ascent = await runtime._plan_stage_action(world, set(), "", None)
    assert ascent.step.tool == "strip_mine" and ascent.step.arguments["rise"] == 2
    assert ascent.step.arguments["clear_by_hand"] is True
    assert monitor["hard_deadline_at"] == deadline and state["counters"]["actions"] == 24


@pytest.mark.parametrize("fault", ["threat", "other", "stale", "paid", "water", "moved", "already_have", "unconfirmed"])
def test_no_recovery_for_forged_or_outdated_supply_incident(supply, fault):
    runtime, world, state = supply
    last = state["action_history"][-1]
    if fault == "threat":
        world["overworld_mining_hostiles"] = [{"name": "spider"}]
    elif fault == "other":
        last["arguments"]["item"] = "shield"
    elif fault == "stale":
        last["revision"] = 10
    elif fault == "paid":
        state["autonomy"]["local_recoveries"] = 4
    elif fault == "water":
        world["surface_access"]["in_water"] = True
    elif fault == "moved":
        world["position"]["x"] += 3
    elif fault == "already_have":
        world["inventory"]["stick"] = 2
    elif fault == "unconfirmed":
        last["receipt_confirmed"] = False
    used = state["autonomy"]["local_recoveries"]
    assert review(state, world, time.time()) == ("budget_recovery_exhausted", None)
    assert state["autonomy"]["local_recoveries"] == used


@pytest.mark.parametrize("fault", ["none", "wet", "failed", "stale", "different_world", "no_gain", "short"])
def test_only_new_verified_supply_height_extends_local_review_window(supply, fault):
    runtime, world, state = supply
    monitor = state["autonomy"]
    deadline = monitor["hard_deadline_at"]
    state["progress_watchdog"]["action_limit"] = 28
    before = monitor["verified_progress"]
    end = deepcopy(world)
    end["position"]["y"] = 32
    end["revision"] += 1
    if fault == "wet":
        end["surface_access"]["in_water"] = True
    elif fault == "stale":
        end["revision"] -= 1
    elif fault == "different_world":
        end["world_id"] = "other"
    elif fault == "no_gain":
        end["position"]["y"] = 30
    elif fault == "short":
        end["position"]["y"] = 31
    row = {"tool": "strip_mine", "method_key": "s4:surface_route:shelter_anchor:ascent:30:hand",
           "goal_id": "stage:s4", "session_id": world["session_id"], "revision": 42, "baseline_position": world["position"],
           "baseline_world_id": world["world_id"], "status": "failed" if fault == "failed" else "succeeded",
           "receipt_confirmed": True, "arguments": {"rise": 2, "clear_by_hand": True},
           "expected_condition": {"type": "min_height", "y": 32}}
    for aid in ("first", "same_height"):
        record_action_progress(state, {**row, "action_id": aid}, {"started": True, "observation": end},
                               time.time(), verified=fault != "failed")
    assert monitor["verified_progress"] == before + int(fault == "none")
    assert (state["progress_watchdog"]["action_limit"] > 28) == (fault == "none")
    assert monitor["hard_deadline_at"] == deadline
