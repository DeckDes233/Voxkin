from __future__ import annotations

import asyncio
import time
from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


ORIGINAL = "s1:craft:stone_pickaxe"
RECOVERY = ORIGINAL + ":station_reposition"
ORIGIN = {"x": 1, "y": 65, "z": 102}
TARGET = {**ORIGIN, "z": 101}
POSITION = {"x": 1.5316, "y": 65, "z": 102.1456}


def ready_world(**changes):
    return {
        "world_id": "paper:world-a", "session_id": "ready-session", "revision": 3,
        "ready": True, "alive": True, "health": 20, "food": 20, "dimension": "overworld",
        "position": dict(POSITION), "is_day": True, "overworld_mining_hostiles": [],
        "executor": {"active_action_id": None, "safety_active": False},
        "inventory": {"crafting_table": 1, "stone_sword": 1, "furnace": 1, "cobblestone": 6, "stick": 2},
        "surface_access": {"dry_footing": True},
        "station_reposition": {"origin": dict(ORIGIN), "target": dict(TARGET)},
        **changes,
    }


def exhausted_checkpoint(runtime, world):
    state = runtime._new_state()
    initialize_monitor(state)
    terminal = {**world, "session_id": "previous-session", "revision": 124}
    terminal.pop("station_reposition")
    failed = {
        "tool": "craft", "status": "blocked", "receipt_confirmed": True,
        "goal_id": state["goal_id"], "method_key": ORIGINAL, "action_id": "original-craft",
        "arguments": {"item": "stone_pickaxe", "count": 1},
        "expected_condition": {"type": "inventory", "items": {"stone_pickaxe": 1}},
        "baseline_world_id": world["world_id"], "session_id": terminal["session_id"], "revision": 120,
        "result_data": {
            "phase": "placement_no_target", "started": True, "observation": terminal,
            "placement_diagnostics": {"unknown_count": 0, "supported_targets": 1, "placement_attempts": 1},
        },
    }
    state.update(status="recovering", deadline_at=time.time() - 30, action_history=[failed],
                 last_observation=terminal, cognitive_signal="RETRY_EXHAUSTED",
                 cognitive_checkpoint={"original_method": ORIGINAL, "facts": {
                     "interrupt": "RETRY_EXHAUSTED", "failed_action_id": failed["action_id"],
                 }})
    state["recovery"].update(reason="explicit_resume", needs_reconcile=True)
    state["autonomy"].update(dispatches=18, verified_progress=1, escalations=1, incident_open=True,
                             reason="budget_recovery_exhausted", review_reason="RETRY_EXHAUSTED", phase="SUSPENDED",
                             failed_tool="craft", failed_action_id=failed["action_id"], last_method=ORIGINAL)
    state["counters"].update(actions=11, attempts={ORIGINAL: 9}, method_failures={ORIGINAL: 9})
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge_outcome", ["succeeded", "blocked", "missing_inventory", "stale_then_succeeded", "stale_limit"])
async def test_selective_station_craft_restores_suspended_goal_once(tmp_path, bridge_outcome):
    store = TaskStore(tmp_path / "station-craft.db")
    store.initialize()
    task = store.create_task("石制装备", "S1")
    world = ready_world()
    dispatched = []

    async def dispatch(tool, arguments, timeout, *, action_id, **metadata):
        pending = store.load_goal_state(task.id)["pending_action"]
        assert pending["action_id"] == action_id and pending["method_key"] == RECOVERY
        assert pending["station_craft_recovery"]["failed_action_id"] == "original-craft"
        assert metadata["goal_id"] == "stage:s1" and 0 < timeout <= 60
        assert tool == "craft" and arguments == {"item": "stone_pickaxe", "count": 1}
        dispatched.append(action_id)
        world["revision"] += 1
        if bridge_outcome == "stale_limit" or bridge_outcome == "stale_then_succeeded" and len(dispatched) == 1:
            return ActionResult(action_id, False, status="blocked", data={
                "observation": deepcopy(world), "admission": {"reason": "stale_observation", "started": False, "retryable": True},
            })
        success = bridge_outcome != "blocked"
        if success and bridge_outcome != "missing_inventory":
            world["inventory"].update(stone_pickaxe=1, stick=0)
            world.pop("station_reposition", None)
        else:
            # 回中的位置变动和增加的 revision 本身不能算通关进度。
            world["position"] = {**POSITION, "z": 102.40}
        return ActionResult(action_id, success, status="succeeded" if success else "blocked", data={
            "started": True, "observation": deepcopy(world),
            **({} if success else {
                "phase": "placement_no_target", "placement_diagnostics": {"station_reposition_attempted": True},
            }),
        })

    goal = goal_for_stage("S1", budget_mode="adaptive")
    runtime = GoalRuntime(goal, store, dispatch, lambda: deepcopy(world))
    checkpoint = exhausted_checkpoint(runtime, world)
    store.save_goal_state(task.id, checkpoint)
    try:
        result = await asyncio.wait_for(runtime.run(task.id, resume=True), 2)
        saved = store.load_goal_state(task.id)
        succeeded = bridge_outcome in {"succeeded", "stale_then_succeeded"}
        rejected = 1 if bridge_outcome == "stale_then_succeeded" else 3 if bridge_outcome == "stale_limit" else 0
        assert result["ok"] is succeeded
        assert len(dispatched) == (3 if bridge_outcome == "stale_limit" else 1 + rejected)
        assert saved["station_craft_attempts"] == {RECOVERY: dispatched[-1]}
        assert saved["counters"]["actions"] == (11 if bridge_outcome == "stale_limit" else 12)
        assert saved["autonomy"]["dispatches"] == 18 + len(dispatched)
        assert saved["counters"]["attempts"][ORIGINAL] == saved["counters"]["method_failures"][ORIGINAL] == 9
        assert saved["counters"]["admission_rejections_total"].get(RECOVERY, 0) == rejected
        assert saved["autonomy"]["escalations"] == 1 and saved["autonomy"]["local_recoveries"] == 0
        assert saved["autonomy"]["hard_deadline_at"] == checkpoint["autonomy"]["hard_deadline_at"]
        assert stage_proposal(goal, saved, world) is None
        if succeeded:
            assert "cognitive_signal" not in saved and "cognitive_checkpoint" not in saved
            assert saved["autonomy"]["verified_progress"] == 2
        else:
            assert saved["deadline_at"] == checkpoint["deadline_at"]
            assert saved["autonomy"]["verified_progress"] == 1
            assert saved["block_reason"] == ("budget_admission_retries" if bridge_outcome == "stale_limit"
                                             else "budget_recovery_exhausted")
    finally:
        store.close()


def stage_proposal(goal, checkpoint, world):
    return StageGoalPolicy(goal, checkpoint).station_craft_repair(world, set())


@pytest.mark.parametrize("case", ["no_plan", "no_supply", "already_has_output", "table_available", "unsafe",
                                  "different_world", "changed_footing", "not_adjacent", "no_receipt",
                                  "wrong_recipe", "already_recentered", "not_started", "newer_failure"])
def test_station_reposition_needs_current_world_site_recipe_and_confirmed_failure(case):
    goal = goal_for_stage("S1", budget_mode="adaptive")
    world = ready_world()
    saved = exhausted_checkpoint(GoalRuntime(goal, None, None, None), world)
    assert stage_proposal(goal, saved, world)[1] == RECOVERY
    prior = saved["action_history"][0]
    if case == "no_plan":
        world.pop("station_reposition")
    elif case == "no_supply":
        world["inventory"]["stick"] = 1
    elif case == "already_has_output":
        world["inventory"]["stone_pickaxe"] = 1
    elif case == "table_available":
        world["nearby_owned_crafting_table"] = True
    elif case == "unsafe":
        world["overworld_mining_hostiles"] = [{"name": "creeper"}]
    elif case == "different_world":
        world["world_id"] = "paper:world-b"
    elif case == "changed_footing":
        world["position"]["x"] += 1
    elif case == "not_adjacent":
        world["station_reposition"]["target"]["z"] -= 1
    elif case == "no_receipt":
        prior["receipt_confirmed"] = False
    elif case == "wrong_recipe":
        prior["arguments"]["count"] = 2
    elif case == "already_recentered":
        prior["result_data"]["placement_diagnostics"]["station_reposition_attempted"] = True
    elif case == "not_started":
        prior["result_data"]["started"] = False
    elif case == "newer_failure":
        saved["autonomy"]["failed_action_id"] = "other-failure"
    assert stage_proposal(goal, saved, world) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["actions", "deadline"])
async def test_station_recovery_cannot_use_exhausted_hard_budget(tmp_path, limit):
    store = TaskStore(tmp_path / "hard-budget.db")
    store.initialize()
    task = store.create_task("石制装备", "S1")
    world = ready_world()

    async def dispatch(*args, **kwargs):
        pytest.fail("硬预算耗尽后仍派发了动作")

    runtime = GoalRuntime(goal_for_stage("S1", budget_mode="adaptive"), store, dispatch, lambda: world)
    checkpoint = exhausted_checkpoint(runtime, world)
    if limit == "actions":
        checkpoint["autonomy"]["dispatches"] = checkpoint["budget"]["hard_actions"]
    else:
        checkpoint["autonomy"]["hard_deadline_at"] = time.time() - 1
    store.save_goal_state(task.id, checkpoint)
    try:
        result = await asyncio.wait_for(runtime.run(task.id, resume=True), 2)
        saved = store.load_goal_state(task.id)
        assert not result["ok"] and saved["block_reason"] == "budget_hard_limit"
        assert "station_craft_attempts" not in saved
    finally:
        store.close()
