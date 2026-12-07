from __future__ import annotations

from copy import deepcopy

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


WORLD = "paper:fixture"
STOP = {"x": -74, "y": 71, "z": 217}
FEET = {"x": -73.7, "y": 71, "z": 217.5}
ORIGIN = {"x": -72.5, "y": 72, "z": 217.5}


def _world(session: str, revision: int, position: dict | None = None) -> dict:
    return {
        "world_id": WORLD, "session_id": session, "revision": revision, "ready": True, "alive": True,
        "health": 20, "food": 19, "position": dict(position or FEET), "dimension": "overworld", "is_day": True,
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1, "mutton": 7,
                      "cobblestone": 108, "stick": 8, "dirt": 52},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
        "surface_access": {"sky_light": 13, "exit": None, "dry_footing": True, "connected_land": True},
        "shelter": {"inside": False}, "overworld_mining_hostiles": [], "on_fire": False, "nearby_crafting_table": True,
    }


def _terminal() -> dict:
    # 脱敏的 natural-03 部分下探回执，保留位置、方向、时序和实际到账。
    return {
        "phase": "safe_stop", "reason": "no_safe_stair", "started": True,
        "position": dict(STOP), "session_id": "old-bridge", "state_revision": 193, "target_y": None,
        "observation": _world("old-bridge", 198),
        "candidates": [
            {"direction": heading, "ground_position": {"x": STOP["x"] + dx, "y": 69, "z": STOP["z"] + dz},
             "loaded": True, "name": name, "reason": "up_stair_support"}
            for heading, dx, dz, name in (
                ("west", -1, 0, "dirt"), ("south", 0, 1, "dirt"), ("north", 0, -1, "stone"), ("east", 1, 0, "stone"),
            )
        ],
        "observed": {"origin": {"x": -73, "y": 72, "z": 217}, "position": dict(STOP),
                     "dimension": "overworld", "attempted_blocks": 1},
        "effects": {"inventory_net": {"dirt": 1}, "tunnel_steps": 0},
        "continuation": {"world_id": WORLD, "dimension": "overworld", "position": dict(STOP)},
    }


def _archived() -> dict:
    return {
        "action_id": "recorded-stair-stop", "tool": "strip_mine", "method_key": "s4:descend:0:60",
        "status": "partial", "receipt_confirmed": True, "session_id": "old-bridge", "revision": 193,
        "baseline_world_id": WORLD, "baseline_position": dict(ORIGIN),
        "arguments": {"shaft": 12, "length": 0, "branches": 0, "branchLength": 1, "torchInterval": 0},
        "expected_condition": {"type": "s4_depth_reached", "target_y": 60}, "effect_class": "non_replayable",
        "result_data": _terminal(), "reason": "S4 下探只接受 confirmed terminal receipt，当前状态=partial",
    }


@pytest.mark.asyncio
async def test_confirmed_partial_descent_moves_to_new_ground_without_awarding_target_depth(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    world = _world("old-bridge", 193, ORIGIN)
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args, action_id))
        if tool == "strip_mine":
            assert args["length"] == 0 and args["shaft"] == 12
            world.update(_world("old-bridge", 198))
            return ActionResult(action_id, True, status="partial", data=_terminal())
        assert tool == "explore_mining_site"
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(GOALS["S4"], store, dispatch, lambda: world)
    first = runtime._new_state()
    store.save_goal_state(task.id, first)
    assert (await runtime.run(task.id, resume=True))["status"] == "unknown"
    assert [tool for tool, _, _ in calls] == ["strip_mine", "explore_mining_site"]
    assert calls[1][1]["avoid_positions"] == [STOP]
    assert calls[1][1]["prefer_higher_ground"] and calls[1][1]["connected_route"]
    saved = store.load_goal_state(task.id)
    assert saved["deadline_at"] == first["deadline_at"] and saved["counters"]["actions"] == 2
    assert saved["counters"]["method_failures"]["s4:descend:0:60"] == 1
    assert saved.get("s4_descent_segments", 0) == 0 and not saved.get("s4_mining_stairs")
    assert saved["s4_last_descent_failure"]["data"]["effects"]["inventory_net"] == {"dirt": 1}
    assert not saved.get("unresolved_action")
    assert store.has_action_outcome(task.id, calls[0][2])


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "different_world", "bad_footing", "unknown", "candidate_location"])
async def test_archived_partial_only_recovers_on_fresh_same_world_footing(tmp_path, fault):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    goal = goal_for_stage("S4", budget_mode="adaptive")
    current = _world("new-bridge", 2)
    receipt = _archived()
    if fault == "different_world":
        current["world_id"] = "paper:different"
    elif fault == "bad_footing":
        current["surface_access"]["dry_footing"] = False
    elif fault == "unknown":
        receipt.update(status="unknown", receipt_confirmed=False)
    elif fault == "candidate_location":
        receipt["result_data"]["candidates"][0]["ground_position"]["y"] = 10
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args))
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(goal, store, dispatch, lambda: current)
    original = runtime._new_state()
    original.update({
        "status": "blocked", "block_reason": "", "last_observation": _world("old-bridge", 193, ORIGIN),
        "unresolved_action": deepcopy(receipt), "action_history": [receipt],
    })
    original["counters"]["actions"] = 3
    initialize_monitor(original)
    store.save_goal_state(task.id, original, task_status="blocked")
    runs = RunManager(dispatch, lambda: current, None, store, tmp_path / "runs")
    await runs.resume(task.id)
    await runs.wait()

    saved = store.load_goal_state(task.id)
    assert saved["deadline_at"] == original["deadline_at"]
    assert saved["autonomy"]["hard_deadline_at"] == original["autonomy"]["hard_deadline_at"]
    assert saved.get("s4_descent_segments", 0) == 0
    if fault is None:
        assert len(calls) == 1 and calls[0][0] == "explore_mining_site"
        assert calls[0][1]["avoid_positions"] == [STOP]
        assert saved["counters"]["actions"] == 4
        assert saved["counters"]["method_failures"]["s4:descend:0:60"] == 1
        assert not saved.get("unresolved_action")
        assert store.has_action_outcome(task.id, receipt["action_id"])
    else:
        assert calls == [] and saved["counters"]["actions"] == 3
        assert saved["status"] == "blocked" and saved["unresolved_action"]["action_id"] == receipt["action_id"]
        assert receipt["action_id"] in saved["block_reason"]
        assert not store.has_action_outcome(task.id, receipt["action_id"])
    await runs.close()
