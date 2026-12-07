from __future__ import annotations

import asyncio

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


LANDING = {"x": 47, "y": 59, "z": 217}
ORIGINAL_WORLD = "paper:stable-origin"


def _observation() -> dict:
    return {
        "world_id": ORIGINAL_WORLD, "session_id": "old-bridge", "revision": 2,
        "ready": True, "alive": True, "health": 20, "food": 19, "dimension": "overworld",
        "position": {"x": 39.6, "y": 68, "z": 218.5}, "is_day": True,
        "inventory": {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1,
                      "mutton": 8, "cobblestone": 225, "stick": 9},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False},
        "surface_access": {"sky_light": 0, "dry_footing": True, "covered_footing": True},
        "shelter": {"inside": False}, "overworld_mining_hostiles": [], "on_fire": False,
        "nearby_crafting_table": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["same_world", "different_world", "unknown_world", "fallback_session", "other_dimension"])
@pytest.mark.parametrize("argument", ["known_unsupported_landings", "avoid_mining_landings"])
async def test_waiting_for_strategy_does_not_dispatch_landings_from_another_scope(tmp_path, monkeypatch, scope, argument):
    monkeypatch.setattr("voxkin.agent.goal_runtime.MAX_READY_WAIT_S", 0.05)
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("钻石镐", "S4")
    world = _observation()
    entered, answer = asyncio.Event(), asyncio.Event()
    choices, sent = [], []

    async def dispatch(tool, arguments, timeout, *, action_id, **kwargs):
        sent.append((tool, arguments))
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(GOALS["S4"], store, dispatch, lambda: world)
    checkpoint = runtime._new_state()
    checkpoint.update(s4_descent_segments=4, cognitive_signal="TEST_WAIT_FOR_DECISION", s4_unsupported_landings=[{
        "world_id": ORIGINAL_WORLD, "dimension": "minecraft:overworld",
        "position": LANDING, "action_id": "observed-stair-stop",
    }])
    if argument == "avoid_mining_landings":
        checkpoint.update(
            s4_safe_route_fallback_pending=True, s4_horizontal_stop=LANDING,
            s4_horizontal_hazard={"position": LANDING, "anchor": LANDING, "world_id": ORIGINAL_WORLD,
                                  "dimension": "minecraft:overworld", "retreated_to": {"x": 39, "y": 68, "z": 218}},
        )
    store.save_goal_state(task.id, checkpoint)

    async def wait_for_strategy(step, method_key, index, observation):
        choices.append(dict(step.arguments))
        if len(choices) == 1:
            entered.set()
            await answer.wait()
        return step, method_key, index
    monkeypatch.setattr(runtime, "_select_strategy", wait_for_strategy)

    running = asyncio.create_task(runtime.run(task.id, resume=True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert choices[0][argument] == [LANDING]
        world.update(session_id="new-bridge", revision=3)
        if scope == "different_world":
            world["world_id"] = "paper:other-world"
        elif scope == "unknown_world":
            world.pop("world_id")
        elif scope == "fallback_session":
            world["world_id"] = world["session_id"]
        elif scope == "other_dimension":
            world["dimension"] = "minecraft:the_nether"
        else:
            world["dimension"] = "minecraft:overworld"
        answer.set()
        result = await asyncio.wait_for(running, 2)
        saved = store.load_goal_state(task.id)
        discarded = [row for row in store.events(task.id) if row["kind"] == "goal_coordinate_plan_discarded"]
        assert saved["deadline_at"] == checkpoint["deadline_at"]
        assert saved["s4_unsupported_landings"] == checkpoint["s4_unsupported_landings"]

        if scope == "same_world":
            assert not discarded and len(sent) == 1
            assert sent[0][1][argument] == [LANDING]
        else:
            assert len(discarded) == 1
            assert all(argument not in args for _, args in sent)
        if scope == "different_world":
            assert result["block_reason"] == "goal_world_changed"
            assert not sent
        elif scope in {"unknown_world", "fallback_session"}:
            assert len(choices) == 2 and len(sent) == 1
            assert sent[0][0] == ("strip_mine" if argument == "known_unsupported_landings" else "explore_mining_site")
        assert saved["counters"]["actions"] == len(sent)
        assert saved["counters"]["attempts"] == {}
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        store.close()
