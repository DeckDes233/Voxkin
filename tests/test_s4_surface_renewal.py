from __future__ import annotations

import asyncio
import time

import pytest

from test_s4_horizontal_hazard import STOP, WORLD_ID, world
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import observe_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.s4_horizontal_recovery import S4_HORIZONTAL_HAZARD
from voxkin.agent.s4_surface_renewal import S4_SURFACE_RENEWAL, choose_s4_surface_renewal
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


RETIRED = {"x": 50, "y": 53, "z": 234}
DRY_COVER = {"sky_light": 0, "covered_footing": True, "settled_dry_footing": True}
SURFACE = {"sky_light": 15, "dry_footing": True, "connected_land": True, "settled_dry_footing": True}


@pytest.mark.asyncio
async def test_verified_underground_relocation_renews_a_continuous_surface_route(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    go = goal_for_stage("S4", budget_mode="adaptive")
    snapshot = world("reconnected", revision=2)
    snapshot.update(position={**RETIRED, "x": 50.5, "z": 234.5}, is_day=True)
    calls = []
    aim = {"x": 55, "y": 73, "z": 212}

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args))
        step = len(calls)
        origin = snapshot["position"]
        if step == 1:
            assert tool == "explore_mining_site"
            position = {"x": 52.4776, "y": 56, "z": 221.3524}
            access = {**DRY_COVER, "exit": {"x": 52, "y": 73, "z": 221}}
        elif step == 2:
            assert tool == "strip_mine" and args == {"rise": 8, "direction": "north"}
            position = {"x": 51.486, "y": 64, "z": 220.674}
            access = {**DRY_COVER, "exit": {"x": 51, "y": 73, "z": 220}}
        elif step == 3:
            assert tool == "strip_mine" and args == {"rise": 8, "direction": "north"}
            position = {"x": 51.507, "y": 72, "z": 212.646}
            access = {"sky_light": 0, "settled_dry_footing": True, "exit": aim}
        elif step == 4:
            assert tool == "goto" and args == {**aim, "dry_only": True, "exact_surface": True}
            position = {"x": 55.5, "y": 73, "z": 212.5}
            access = dict(SURFACE)
        elif step == 5:
            assert tool == "explore_mining_site" and args["surface_route"]
            assert args["connected_route"] and not args["search_surface_bank"]
            assert args["avoid_mining_landings"] == [STOP]
            position = {"x": 68.4919, "y": 64, "z": 232.6582}
            access = dict(SURFACE)
        else:
            assert tool == "strip_mine" and args["shaft"] > 0
            return ActionResult(action_id, False, status="unknown")
        snapshot.update(position=position, surface_access=access, revision=snapshot["revision"] + 2)
        data = {"observation": dict(snapshot)}
        if tool == "explore_mining_site":
            data["relocation"] = {"origin": origin, "destination": position, "attempted_positions": [position]}
        return ActionResult(action_id, True, status="succeeded", data=data)

    runtime = GoalRuntime(go, store, dispatch, lambda: snapshot)
    checkpoint = runtime._new_state()
    initialize_monitor(checkpoint)
    observe_progress(checkpoint, snapshot, time.time())
    checkpoint.update(s4_safe_route_fallback_pending=True, s4_food_reserve_ready=True, s4_descent_segments=4,
                      s4_horizontal_stop=STOP)
    checkpoint[S4_HORIZONTAL_HAZARD] = {
        "action_id": "east-attempt", "incident_action_id": "south-incident", "world_id": WORLD_ID,
        "dimension": "minecraft:overworld", "position": STOP, "anchor": STOP,
        "tried_directions": ["south", "east"], "retreated_to": RETIRED,
    }
    checkpoint["counters"]["actions"] = 29
    checkpoint["progress_watchdog"]["action_limit"] = 31
    monitor = checkpoint["autonomy"]
    monitor.update(dispatches=33, verified_progress=6, escalations=2, local_recoveries=1, window_end=40)
    store.save_goal_state(task.id, checkpoint)

    result = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=4)

    assert result["status"] == "unknown" and len(calls) == 6
    saved = store.load_goal_state(task.id)
    assert S4_SURFACE_RENEWAL not in saved
    assert saved["s4_descent_segments"] == 4 and STOP in saved["s4_surface_stops"]
    assert saved["autonomy"]["hard_deadline_at"] == monitor["hard_deadline_at"]
    assert saved["autonomy"]["local_recoveries"] == 1 and saved["autonomy"]["escalations"] == 2
    assert saved["counters"]["actions"] == 35 and saved["autonomy"]["dispatches"] == 39
    store.close()


@pytest.mark.parametrize("obstacle", ["unsupported", "foreign", "no_exit", "dark_exit", "dark_without_cover", "already_tried", "tool_missing"])
def test_surface_renewal_waits_for_fresh_ground_and_never_retries_an_unchanged_ascent(obstacle):
    snapshot = world()
    snapshot.update(position={"x": 52, "y": 64, "z": 221}, is_day=True)
    snapshot["surface_access"] = {**DRY_COVER, "exit": {"x": 52, "y": 73, "z": 221}}
    state = {S4_SURFACE_RENEWAL: {"world_id": WORLD_ID, "action_id": "relocation", "start_y": 56,
                                 "highest_y": 64, "heading": "north", "avoid_positions": [],
                                 "avoid_mining_landings": [STOP]}}
    if obstacle == "unsupported":
        snapshot["surface_access"] = {"sky_light": 0, "exit": {"x": 52, "y": 73, "z": 221}}
    elif obstacle == "foreign":
        snapshot["world_id"] = "paper:other"
    elif obstacle == "no_exit":
        snapshot["surface_access"]["exit"] = None
    elif obstacle in {"dark_exit", "dark_without_cover"}:
        snapshot["surface_access"]["exit"]["y"] = 65
        snapshot["is_day"] = False
        if obstacle == "dark_without_cover":
            snapshot["surface_access"].pop("covered_footing")
    elif obstacle == "tool_missing":
        snapshot["inventory"].pop("iron_pickaxe")

    decision = choose_s4_surface_renewal(snapshot, state, lambda _key: int(obstacle == "already_tried"))
    if obstacle == "dark_exit":
        assert decision[0] is None and "矿道遮挡" in decision[1]
    else:
        assert decision is None and state[S4_SURFACE_RENEWAL]["block_reason"]
