from __future__ import annotations

from copy import deepcopy

import pytest

from voxkin.agent.goal_methods import choose_s4_resource_action, mark_s4_known_no_safe_stair
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


WORLD = "paper:fixture"
LANDING = {"x": 47, "y": 59, "z": 217}
APPROACH = {"x": 39.64, "y": 68, "z": 218.50}


def world(position=APPROACH, *, session="new-bridge", revision=2, world_id=WORLD) -> dict:
    return {
        "world_id": world_id, "session_id": session, "revision": revision, "ready": True, "alive": True,
        "health": 20, "food": 19, "position": dict(position), "dimension": "overworld", "is_day": True,
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1, "mutton": 7,
                      "cobblestone": 225, "stick": 9},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
        "surface_access": {"sky_light": 0, "dry_footing": True, "covered_footing": True},
        "shelter": {"inside": False}, "overworld_mining_hostiles": [], "on_fire": False,
        "nearby_crafting_table": True,
    }


def recorded_stop(action_id, revision, origin, effects, landing=LANDING) -> dict:
    observed_feet = {"x": landing["x"] + 0.4, "y": landing["y"], "z": landing["z"] + 0.3}
    return {
        "action_id": action_id, "tool": "strip_mine", "method_key": "s4:descend:4:56",
        "status": "partial", "receipt_confirmed": True, "session_id": "old-bridge", "revision": revision,
        "baseline_world_id": WORLD, "baseline_position": origin,
        "expected_condition": {"type": "s4_depth_reached", "target_y": 56},
        "result_data": {
            "phase": "safe_stop", "reason": "no_safe_stair", "started": True, "position": dict(landing),
            "observation": world(observed_feet, session="old-bridge", revision=revision + 5),
            "candidates": [
                {"direction": head, "ground_position": {"x": landing["x"] + dx, "y": landing["y"] - 2,
                                                       "z": landing["z"] + dz},
                 "loaded": True, "name": "air", "bounding_box": "empty", "reason": "unsupported"}
                for head, dx, dz in (("north", 0, -1), ("east", 1, 0), ("south", 0, 1), ("west", -1, 0))
            ],
            "effects": {"inventory_net": effects},
        },
    }


@pytest.mark.asyncio
async def test_production_descent_exports_one_landing_from_two_confirmed_entrances(tmp_path):
    # Natural-04 先从 Y64、再从 Y68 到相同井底，两次均先在上层拿到材料。
    first = recorded_stop("a57858430f9d", 59, {"x": 43.64, "y": 64, "z": 218.50}, {"cobblestone": 15})
    second = recorded_stop("b484f9daff06", 101, APPROACH, {"dirt": 1})
    history = [first, second]
    stairs = [{"top": {"x": 27, "y": 80, "z": 218}, "bottom": {"x": 39, "y": 68, "z": 218}, "outdoors": True}]
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args))
        return ActionResult(action_id, False, status="unknown")

    calls = []
    runtime = GoalRuntime(GOALS["S4"], store, dispatch, world)
    checkpoint = runtime._new_state()
    checkpoint.update(action_history=history, s4_descent_segments=4, s4_mining_stairs=stairs,
                      s4_surface_stops=[LANDING, LANDING])
    store.save_goal_state(task.id, checkpoint)
    assert (await runtime.run(task.id, resume=True))["status"] == "unknown"

    [(tool, arguments)] = calls
    assert tool == "strip_mine"
    assert arguments["shaft"] == 12 and arguments["known_unsupported_landings"] == [LANDING]
    saved = store.load_goal_state(task.id)
    assert saved["s4_unsupported_landings"] == [{
        "world_id": WORLD, "dimension": "minecraft:overworld", "position": LANDING, "action_id": second["action_id"],
    }]
    assert saved["action_history"][:2] == history
    assert saved["s4_descent_segments"] == 4 and saved["s4_mining_stairs"] == stairs
    assert saved["deadline_at"] == checkpoint["deadline_at"] and saved["counters"]["actions"] == 1

    saved.pop("action_history")
    step = choose_s4_resource_action(world(), saved)
    assert step.arguments["known_unsupported_landings"] == [LANDING]
    other_world = choose_s4_resource_action(world(world_id="paper:other"), saved)
    assert "known_unsupported_landings" not in other_world.arguments


@pytest.mark.parametrize("fault", [
    "unconfirmed", "stale", "another_world", "session_fallback", "dimension", "feet", "support_cell",
    "not_loaded", "different_reason", "not_started",
])
def test_legacy_surface_marks_and_unverified_support_do_not_become_landing_facts(fault):
    action = recorded_stop("archived", 59, APPROACH, {})
    data = action["result_data"]
    obs = data["observation"]
    bad_sample = data["candidates"][0]
    if fault == "unconfirmed":
        action["receipt_confirmed"] = False
    elif fault == "stale":
        obs["revision"] = action["revision"]
    elif fault == "another_world":
        obs["world_id"] = "paper:other"
    elif fault == "session_fallback":
        action["baseline_world_id"] = obs["world_id"] = obs["session_id"]
    elif fault == "dimension":
        obs["dimension"] = "the_nether"
    elif fault == "feet":
        obs["position"]["y"] += 1
    elif fault == "support_cell":
        bad_sample["ground_position"]["y"] += 1
    elif fault == "not_loaded":
        bad_sample["loaded"] = False
    elif fault == "different_reason":
        bad_sample["reason"] = "up_stair_support"
    elif fault == "not_started":
        data["admission"] = {"started": False}
    goal_state = {"action_history": [action], "s4_surface_stops": [LANDING]}

    action = choose_s4_resource_action(world(), goal_state)

    assert "known_unsupported_landings" not in action.arguments
    assert goal_state["s4_unsupported_landings"] == []


def test_predictive_safe_stop_relocates_without_creating_a_new_landing_fact():
    checkpoint = {"s4_surface_stops": [LANDING, LANDING]}
    known = recorded_stop("old", 59, APPROACH, {})
    assert mark_s4_known_no_safe_stair(checkpoint, known, "partial", known["result_data"])
    current_feet = {"x": 47, "y": 60, "z": 218}
    avoided = recorded_stop("new", 101, APPROACH, {}, current_feet)
    candidate = avoided["result_data"]["candidates"][0]
    candidate.update(reason="known_unsupported_landing", landing_position=LANDING)
    assert mark_s4_known_no_safe_stair(checkpoint, avoided, "partial", avoided["result_data"])

    new_step = choose_s4_resource_action(world(current_feet), checkpoint)

    assert new_step.tool == "explore_mining_site"
    assert new_step.arguments["avoid_positions"] == [LANDING, current_feet]
    assert [fact["position"] for fact in checkpoint["s4_unsupported_landings"]] == [LANDING]


def test_descent_keeps_at_most_twelve_distinct_facts_in_recency_order():
    history = [recorded_stop(str(x), x, APPROACH, {}, {**LANDING, "x": x}) for x in range(15)]
    duplicate = deepcopy(history[4])
    duplicate["action_id"] = "revisited"
    goal_state = {"action_history": [*history, duplicate]}

    action = choose_s4_resource_action(world(), goal_state)

    assert [p["x"] for p in action.arguments["known_unsupported_landings"]] == [3, *range(5, 15), 4]
    assert goal_state["s4_unsupported_landings"][-1]["action_id"] == "revisited"
