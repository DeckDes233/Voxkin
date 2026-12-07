from __future__ import annotations

import asyncio
import time
from copy import deepcopy

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_monitor import initialize_monitor, record_terminal, restore_s4_ledge_bypass_window
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


WORLD = "paper:natural-04-fixture"
OLD = "old-bridge"
STOP = {"x": 50.4998, "y": 53, "z": 234.397}
FAILED_FEET = {"x": 50.685, "y": 53, "z": 226.501}
FAILED = "3745051bf404"
SUCCESS = "13ed1879cce8"
ROUTE = "s4:explore_mining_site:default:tunnel:"
GOAL = goal_for_stage("S4", budget_mode="adaptive")


def world(position=STOP, *, session="new-bridge", revision=2) -> dict:
    return {
        "world_id": WORLD, "session_id": session, "revision": revision, "ready": True, "alive": True,
        "health": 20, "food": 15, "position": dict(position), "dimension": "overworld", "is_day": False,
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1,
                      "mutton": 7, "cobblestone": 330, "stick": 9, "oak_planks": 1, "crafting_table": 1},
        "inventory_free_slots": 13, "on_fire": False, "overworld_mining_hostiles": [],
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
        "surface_access": {"sky_light": 0, "covered_footing": True, "in_water": False},
        "nearby_crafting_table": True, "shelter": {"inside": False},
    }


def checkpoint(runtime, now) -> dict:
    state = runtime._new_state()
    initialize_monitor(state)
    state.update(status="blocked", block_reason="budget_recovery_exhausted", deadline_at=now - 5,
                 cognitive_signal="REPEATED_FAILURE", cognitive_checkpoint={"original_method": "s4:descend:4:41"},
                 s4_food_reserve_ready=True, s4_descent_segments=4, s4_safe_route_fallback_pending=False,
                 last_observation=world(session=OLD, revision=191))
    state["counters"].update(actions=24, attempts={ROUTE + "north:56:226": 1},
                             method_failures={ROUTE + "north:56:226": 1})
    state["autonomy"].update(phase="SUSPENDED", reason="budget_recovery_exhausted", review_reason="REPEATED_FAILURE",
                             dispatches=27, window_end=32, window_progress=6, window_failures=4, verified_progress=6,
                             ineffective_actions=4, escalations=1, failed_streak=0, incident_open=True,
                             failed_tool="strip_mine", failed_action_id=FAILED, receipt_ids=[FAILED, SUCCESS])
    state["progress_watchdog"] = {
        "milestone_peaks": dict.fromkeys(("diamond_pickaxe", "diamond"), 0)
        | {"cobblestone": 32, "iron_pickaxe": 1, "iron_sword": 1, "food_stock": 7, "shield": 1, "bucket": 1,
           "crafting_table": 1, "planks": 1, "stick": 4, "mining_depth": 256},
        "action_limit": 28, "last_progress": "survey:explore_mining_site:surface_ascent_relocation",
        "last_site": ["minecraft:overworld", 43.64, 218.50], "regions": ["minecraft:overworld:1:7"],
        "session_id": OLD, "revision": 191, "methods": [], "exploration_credits": 1,
    }
    state["action_history"] = [{
        "action_id": FAILED, "tool": "strip_mine", "method_key": ROUTE + "north:56:226",
        "goal_id": GOAL.goal_id, "receipt_confirmed": True, "status": "partial", "session_id": OLD, "revision": 174,
        "result_data": {"reason": "harvest_interrupted",
                        "observation": world(FAILED_FEET, session=OLD, revision=179)},
    }]
    return state


def bypass_events():
    return [
        {"kind": "goal_action_started", "payload": {
            "action_id": SUCCESS, "goal_id": GOAL.goal_id, "method_key": ROUTE + "south:56:226",
            "tool": "strip_mine", "session_id": OLD, "revision": 179,
            "arguments": {"direction": "south", "length": 8, "branches": 0, "torchInterval": 0},
        }},
        {"kind": "goal_action_finished", "payload": {
            "action_id": SUCCESS, "tool": "strip_mine", "status": "succeeded", "condition": "已观察到水平位移 7.9 格",
        }},
    ]


@pytest.mark.asyncio
async def test_explicit_resume_spends_only_remaining_budget_after_verified_ledge_bypass(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    dispatches = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        dispatches.append((tool, args))
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(GOAL, store, dispatch, world)
    now = time.time()
    saved = checkpoint(runtime, now)
    store.save_goal_state(task.id, saved, task_status="blocked")
    for event in bypass_events():
        store.log_event(task.id, event["kind"], event["payload"])


    outcome = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)

    assert outcome["status"] == "unknown"
    assert len(dispatches) == 1 and dispatches[0][0] == "strip_mine"
    assert dispatches[0][1]["shaft"] == 12 and dispatches[0][1]["length"] == 0
    current = store.load_goal_state(task.id)
    monitor = current["autonomy"]
    assert monitor["s4_reviewed_ledge_bypass"] == SUCCESS
    assert monitor["hard_deadline_at"] == saved["autonomy"]["hard_deadline_at"]
    assert monitor["escalations"] == 1 and monitor["ineffective_actions"] == 4
    assert current["counters"]["actions"] == 25 and monitor["dispatches"] == 28
    assert current["counters"]["method_failures"][ROUTE + "north:56:226"] == 1
    assert current["s4_descent_segments"] == 4


@pytest.mark.parametrize("fault", [
    "different_world", "stale", "different_feet", "unready", "wet", "presumed_unloaded",
    "active_safety", "missing_finish", "unknown_receipt", "different_hazard", "later_start",
    "hard_actions", "hard_time",
])
def test_ledge_resume_requires_live_footing_verified_outcome_and_remaining_hard_budget(fault):
    runtime = GoalRuntime(GOAL, None, None, world)
    now = time.time()
    state = checkpoint(runtime, now)
    current = world()
    events = bypass_events()
    if fault == "different_world":
        current["world_id"] = "paper:other"
    elif fault == "stale":
        current.update(session_id=OLD, revision=191)
    elif fault == "different_feet":
        current["position"]["z"] += 1
    elif fault == "unready":
        current["ready"] = False
    elif fault == "wet":
        current["surface_access"]["in_water"] = True
    elif fault == "presumed_unloaded":
        current["surface_access"].pop("covered_footing")
    elif fault == "active_safety":
        current["executor"]["safety_handoff_pending"] = True
    elif fault == "missing_finish":
        events.pop()
    elif fault == "unknown_receipt":
        state["autonomy"]["receipt_ids"].remove(SUCCESS)
    elif fault == "different_hazard":
        events[0]["payload"]["method_key"] = ROUTE + "south:56:230"
    elif fault == "later_start":
        events.append({"kind": "goal_action_started", "payload": {"action_id": "later"}})
    elif fault == "hard_actions":
        state["autonomy"]["dispatches"] = state["budget"]["hard_actions"]
    elif fault == "hard_time":
        state["autonomy"]["hard_deadline_at"] = now
    before = deepcopy(state)

    restore_s4_ledge_bypass_window(state, current, events, now)

    assert state == before


def test_single_ledge_evidence_consumes_only_one_repeated_failure_incident():
    runtime = GoalRuntime(GOAL, None, None, world)
    now = time.time()
    state = checkpoint(runtime, now)
    fresh = world()
    events = bypass_events()

    restore_s4_ledge_bypass_window(state, fresh, events, now)
    assert state["progress_watchdog"]["action_limit"] == 28
    assert state["progress_watchdog"]["last_progress"] == "survey:explore_mining_site:surface_ascent_relocation"
    assert state["deadline_at"] > now
    monitor = state["autonomy"]
    assert monitor["s4_reviewed_ledge_bypass"] == SUCCESS

    monitor.update(phase="SUSPENDED", reason="budget_recovery_exhausted", review_reason="REPEATED_FAILURE",
                   failed_action_id=FAILED, ineffective_actions=5)
    again = deepcopy(state)
    fresh["revision"] += 1
    restore_s4_ledge_bypass_window(state, fresh, events, now + 400)
    assert state == again


def test_current_verified_ledge_bypass_does_not_leave_old_failure_for_the_next_tick():
    runtime = GoalRuntime(GOAL, None, None, world)
    now = time.time()
    state = checkpoint(runtime, now)
    monitor = state["autonomy"]
    monitor.update(phase="STAGNATING", reason="REPEATED_FAILURE")
    monitor["receipt_ids"].remove(SUCCESS)
    action = bypass_events()[0]["payload"]
    action.update(receipt_confirmed=True, baseline_world_id=WORLD,
                  expected_condition={"type": "s4_ledge_bypass", "hazard": {"x": 56, "y": 53, "z": 226}})

    record_terminal(state, action, world(session=OLD, revision=191), {}, verified=True, now=now)

    assert monitor["s4_reviewed_ledge_bypass"] == SUCCESS
    assert monitor["failed_action_id"] == "" and monitor["ineffective_actions"] == 4
    assert monitor["dispatches"] == 27 and monitor["escalations"] == 1
