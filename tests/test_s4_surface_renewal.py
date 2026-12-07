from __future__ import annotations

import asyncio
import time

import pytest

from test_s4_horizontal_hazard import STOP, WORLD_ID, world
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import observe_progress, record_action_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.s4_horizontal_recovery import S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RELOCATION
from voxkin.agent.s4_surface_renewal import (
    S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT, S4_RENEWAL_GROUND, S4_SURFACE_RENEWAL,
    choose_s4_surface_renewal,
)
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


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same", "night_after_choice", "new_exit", "moved_in_cell", "missing_exit", "stale_observation"])
async def test_exit_admission_rechecks_live_light_and_target_after_strategy_wait(tmp_path, monkeypatch, change):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    go = goal_for_stage("S4", budget_mode="adaptive")
    snapshot = world(revision=20)
    exit_cell = {"x": 55, "y": 73, "z": 212}
    snapshot.update(position={"x": 51.5, "y": 72, "z": 212.5}, is_day=True)
    snapshot["surface_access"] = {**DRY_COVER, "exit": exit_cell}
    age = 0.0
    entered, resume = asyncio.Event(), asyncio.Event()
    sent, outcomes = [], []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        sent.append((tool, args))
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(go, store, dispatch, lambda: snapshot, state_age_provider=lambda: age)
    checkpoint = runtime._new_state()
    checkpoint.update(s4_food_reserve_ready=True, cognitive_signal="TEST_WAIT_FOR_DECISION")
    checkpoint[S4_SURFACE_RENEWAL] = {
        "world_id": WORLD_ID, "action_id": "previous-relocation", "start_y": 56, "highest_y": 72,
        "heading": "north", "avoid_positions": [], "avoid_mining_landings": [STOP],
    }
    store.save_goal_state(task.id, checkpoint)

    async def wait_for_strategy(step, method_key, index, observation):
        assert step.verify["site"] == S4_RENEWAL_EXIT
        entered.set()
        await resume.wait()
        return step, method_key, index

    original = runtime._execute_step

    async def execute_once(*args, **kwargs):
        outcome = await original(*args, **kwargs)
        outcomes.append(outcome)
        if outcome == "retry":
            runtime.stop("user_stop")
        return outcome

    monkeypatch.setattr(runtime, "_select_strategy", wait_for_strategy)
    monkeypatch.setattr(runtime, "_execute_step", execute_once)
    running = asyncio.create_task(runtime.run(task.id, resume=True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        snapshot["revision"] += 1
        if change == "night_after_choice":
            snapshot["is_day"] = False
        elif change == "new_exit":
            snapshot["surface_access"]["exit"] = {**exit_cell, "z": 211}
        elif change == "moved_in_cell":
            snapshot["surface_access"]["exit"] = {**exit_cell, "x": 55.3}
        elif change == "missing_exit":
            snapshot["surface_access"].pop("exit")
        elif change == "stale_observation":
            age = 16.0
        resume.set()
        await asyncio.wait_for(running, 2)
        saved = store.load_goal_state(task.id)
        if change == "same":
            assert sent == [("goto", {**exit_cell, "dry_only": True, "exact_surface": True})]
            assert saved["counters"]["actions"] == 1
        else:
            assert outcomes == ["retry"] and not sent
            assert saved["counters"]["actions"] == 0 and saved["autonomy"]["dispatches"] == 0
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        store.close()


@pytest.mark.parametrize("site", [S4_RENEWAL_ASCENT, S4_RENEWAL_EXIT, S4_RENEWAL_GROUND, S4_HORIZONTAL_RELOCATION])
@pytest.mark.parametrize("change", [
    "match", "newer_same_footing", "new_session", "outdated_current", "different_feet", "wet",
    "hostile", "safety_handoff", "stale_age", "other_dimension", "not_connected", "not_started",
])
def test_surface_progress_receipts_require_live_safe_same_cell(tmp_path, site, change):
    initial = {"x": 51, "y": 72, "z": 212}
    end = {"x": 55, "y": 73, "z": 212}
    kind, tool = "position", "goto"
    access = dict(SURFACE)
    if site == S4_RENEWAL_ASCENT:
        initial, end = {"x": 51, "y": 64, "z": 220}, {"x": 51, "y": 72, "z": 212}
        kind, tool, access = "min_height", "strip_mine", dict(DRY_COVER)
    elif site in {S4_RENEWAL_GROUND, S4_HORIZONTAL_RELOCATION}:
        end = {"x": 68, "y": 64, "z": 230}
        kind, tool = "s4_surface_relocation", "explore_mining_site"
        if site == S4_HORIZONTAL_RELOCATION:
            access = dict(DRY_COVER)
    rule = {"type": kind, "site": site, "world_id": WORLD_ID, "origin": initial,
            "y": end["y"], "target": end, "min_distance": 12}
    action = {"action_id": "old-request", "tool": tool, "expected_condition": rule, "receipt_confirmed": True,
              "session_id": "old-bridge", "revision": 17, "baseline_position": initial, "baseline_world_id": WORLD_ID}
    terminal = world(revision=22)
    terminal.update(position=end, surface_access=access)
    current = {**terminal, "position": dict(end), "surface_access": dict(access), "executor": dict(terminal["executor"])}
    data = {"observation": terminal, "relocation": {"origin": initial, "destination": end}}
    expected = change in {"match", "newer_same_footing"}
    if change == "newer_same_footing":
        current.update(revision=23, position={**end, "x": end["x"] + 0.25})
    elif change == "new_session":
        current.update(session_id="reconnected", revision=99)
    elif change == "outdated_current":
        current["revision"] = 21
    elif change == "different_feet":
        current["position"]["z"] += 1
    elif change == "wet":
        current["surface_access"]["in_water"] = True
    elif change == "hostile":
        current["overworld_mining_hostiles"] = ["zombie"]
    elif change == "safety_handoff":
        current["executor"]["safety_handoff_pending"] = True
    elif change == "other_dimension":
        current["dimension"] = "minecraft:the_nether"
    elif change == "not_started":
        data["started"] = False
    elif change == "not_connected":
        current["surface_access"].pop("connected_land", None)
        expected = site in {S4_RENEWAL_ASCENT, S4_HORIZONTAL_RELOCATION}
    runtime = GoalRuntime(goal_for_stage("S4"), TaskStore(tmp_path / "unused.db"), None, lambda: current,
                          state_age_provider=lambda: 17 if change == "stale_age" else 0)
    assert runtime._verify_pending_method_condition(rule, current, action, "succeeded", data)[0] is expected


def test_unverified_renewal_receipt_cannot_refresh_milestones_or_the_soft_window(tmp_path):
    goal = goal_for_stage("S4", budget_mode="adaptive")
    runtime = GoalRuntime(goal, TaskStore(tmp_path / "unused.db"), None, world)
    checkpoint = runtime._new_state()
    initialize_monitor(checkpoint)
    now = time.time()
    observe_progress(checkpoint, world(), now)
    before_deadline = checkpoint["deadline_at"]
    watchdog = checkpoint["progress_watchdog"]
    old_site = watchdog["last_site"]
    returned = world(revision=22)
    returned["inventory"] = {"diamond": 3}
    returned["position"] = {"x": 80, "y": 73, "z": 260}
    action = {"action_id": "old-cell", "tool": "explore_mining_site", "status": "succeeded", "receipt_confirmed": True,
              "session_id": "old-bridge", "revision": 18, "expected_condition": {"site": S4_RENEWAL_GROUND}}

    record_action_progress(checkpoint, action, {"observation": returned}, now + 30, verified=False)

    assert checkpoint["deadline_at"] == before_deadline
    assert watchdog["last_site"] == old_site and watchdog["milestone_peaks"]["diamond"] == 0
    assert checkpoint["autonomy"]["ineffective_actions"] == 1
