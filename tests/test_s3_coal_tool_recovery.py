from __future__ import annotations

from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def _shaft_world() -> dict:
    return {
        "world_id": "paper:test-shaft", "session_id": "bridge", "revision": 98, "dimension": "overworld",
        "position": {"x": -42.54, "y": 44, "z": 172.5}, "is_day": False,
        "ready": True, "alive": True, "on_fire": False, "health": 20, "food": 20,
        "inventory": {"wooden_pickaxe": 1, "raw_iron": 9, "oak_planks": 1, "stick": 5,
                      "cobblestone": 77, "stone_sword": 1, "mutton": 7, "furnace": 1},
        "resource_sites": {"sleep_bed": {"x": -62, "y": 67, "z": 168}},
        "collection_within_reach": True, "nearby_crafting_table": True, "nearby_owned_furnace": False,
        "shelter": {"inside": False, "sealed": False, "size": 4, "position": {"x": -61, "y": 66, "z": 169}},
        "surface_access": {"sky_light": 0, "covered_footing": True, "exit": None,
                           "stationary_work": ["crafting_table", "placement"]},
        "overworld_mining_hostiles": [],
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
    }


def _coal_history(world: dict) -> list[dict]:
    end = deepcopy(world)
    end["position"]["x"] = -42.77
    end["revision"] = 89
    end["inventory"].pop("wooden_pickaxe")
    return [{
        "tool": "mine_collect", "method_key": "s3:mine_collect:coal_ore", "status": "partial",
        "arguments": {"block": "coal_ore", "range": 48}, "receipt_confirmed": True,
        "action_id": "wooden-pick-broke", "session_id": world["session_id"], "revision": 40,
        "result_data": {"reason": "coal_pickaxe_missing", "observation": end,
                        "effects": {"inventory_net": {"coal": 0, "cobblestone": 14}}},
    }]


@pytest.mark.asyncio
async def test_replaced_wooden_pickaxe_retries_reachable_coal_then_smelts_in_s3(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S3", "S3")
    world = _shaft_world()
    calls = []

    async def dispatch(tool, arguments, timeout, *, action_id, **metadata):
        calls.append((tool, dict(arguments), timeout))
        world["revision"] += 1
        if len(calls) == 1:
            assert tool == "mine_collect"
            assert arguments["block"] == "coal_ore"
            assert arguments["range"] == 8 and arguments["within_reach"] is True
            assert arguments["local_vein"] is True and timeout <= 45
            assert arguments.get("minimum_count", arguments["count"]) == 1
            world["inventory"]["coal"] = 1
            return ActionResult(action_id, True, status="succeeded", data={"observation": deepcopy(world)})
        assert tool == "smelt_batch" and arguments["fuel"] == "coal" and arguments["count"] == 8
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(GOALS["S3"], store, dispatch, lambda: world)
    saved = runtime._new_state()
    saved["action_history"] = _coal_history(world)
    saved["s3_coal_search_attempted"] = True
    saved["counters"]["actions"] = 7
    saved["counters"]["attempts"]["s3:mine_collect:coal_ore"] = 1
    store.save_goal_state(task.id, saved)

    result = await runtime.run(task.id, resume=True)
    checkpoint = store.load_goal_state(task.id)
    assert len(calls) == 2 and result["status"] == "unknown"
    assert checkpoint["deadline_at"] == saved["deadline_at"] and checkpoint["counters"]["actions"] == 9
    assert checkpoint["s3_coal_search_attempted"] is True
    assert checkpoint["counters"]["attempts"]["s3:mine_collect:coal_ore"] == 1


@pytest.mark.parametrize("changed", [
    "no_pick", "same_pick", "repeat", "settled_repeat", "no_ore_result", "not_started",
    "world", "position", "exposed", "hostile", "safety",
])
def test_capability_flag_alone_does_not_reopen_the_broad_coal_search(changed):
    world = _shaft_world()
    history = _coal_history(world)
    checkpoint = {"stage": "S3", "s3_coal_search_attempted": True,
                  "counters": {"attempts": {}}, "action_history": history}
    if changed == "no_pick":
        world["inventory"].pop("wooden_pickaxe")
        world["inventory"]["stone_pickaxe"] = 0
    elif changed == "same_pick":
        history[0]["result_data"]["observation"]["inventory"]["wooden_pickaxe"] = 1
    elif changed == "repeat":
        checkpoint["counters"]["attempts"]["s3:nearby_coal"] = 1
        world["revision"] += 10
    elif changed == "settled_repeat":
        checkpoint["subtasks"] = {"s3:nearby_coal": {"status": "succeeded", "dispatches": 1}}
    elif changed == "no_ore_result":
        history[0]["result_data"]["reason"] = "resource_not_found"
    elif changed == "not_started":
        history[0]["result_data"]["started"] = False
    elif changed == "world":
        world["world_id"] = "paper:another-world"
    elif changed == "position":
        world["position"]["x"] += 12
    elif changed == "exposed":
        world["surface_access"]["covered_footing"] = False
    elif changed == "hostile":
        world["overworld_mining_hostiles"] = [{"name": "zombie"}]
    elif changed == "safety":
        world["executor"]["safety_handoff_pending"] = True

    decision = StageGoalPolicy(GOALS["S3"], checkpoint).choose(world, set())
    assert decision.step is None or decision.step.arguments.get("block") != "coal_ore"
