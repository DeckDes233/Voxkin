from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from voxkin.agent.goal_methods import choose_s2_action
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.recovery_evidence import s2_wool_survey_positions
from voxkin.agent.s2_wool_recovery import choose_stalled_wool_recovery
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def scene(*, in_pit=False, inventory=None):
    # 保留 HONOR 05/06 的同脚位、同库存、可见出口或地面条件。
    surface = {"dry_footing": True, "sky_light": 15, "connected_land": not in_pit}
    if in_pit:
        surface["exit"] = {"x": -5, "y": 70, "z": 0}
    return {
        "ready": True, "alive": True, "session_id": "saved-session", "world_id": "saved-world",
        "revision": 40, "dimension": "overworld", "health": 20, "food": 20, "is_day": True,
        "time": 100, "position": {"x": 0.5, "y": 65, "z": 0.5}, "surface_access": surface,
        "overworld_search_hostiles": [], "inventory": inventory or {},
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }


def wool_receipt(world, index, *, surveyed=(), already_checked=()):
    observation = deepcopy(world)
    observation["revision"] = index * 2 + 1
    return {
        "action_id": f"hunt-{index}", "session_id": world["session_id"], "revision": index * 2,
        "baseline_position": deepcopy(world["position"]), "tool": "hunt_material",
        "arguments": {"item": "wool", "surveyed_positions": list(already_checked)},
        "status": "partial", "receipt_confirmed": True,
        "result_data": {
            "observation": observation,
            "resource_search": {"resource": "wool", "no_eligible_sheep": True,
                                "inventory_count": world["inventory"].get("white_wool", 0),
                                "surveyed_positions": list(surveyed)},
        },
    }


def choose(world, checkpoint):
    return choose_stalled_wool_recovery(world, checkpoint, choose_s2_action(world, checkpoint))


def attempted(plan, status="blocked"):
    return {"tool": plan.step.tool, "method_key": plan.method_key, "status": status,
            "expected_condition": deepcopy(plan.step.verify)}


def test_same_cell_misses_select_observed_exit_and_use_each_live_target_once():
    world = scene(in_pit=True)
    checkpoint = {"action_history": [wool_receipt(world, index) for index in range(1, 6)],
                  "counters": {"actions": 34, "method_failures": {"s2:hunt_material:wool": 5}}}
    # 旧 run_05 使用会话识别世界并能从历史行恢复单独持久化的终态观察。
    world.pop("world_id")
    for row in checkpoint["action_history"]:
        observation = row["result_data"].pop("observation")
        observation.pop("world_id")
        row["terminal_observation"] = observation
    before = deepcopy(checkpoint)
    plan = choose(world, checkpoint)
    assert plan.step.tool == "goto" and plan.step.arguments == {"x": -5, "y": 70, "z": 0, "dry_only": True}
    assert plan.step.retries == 0 and plan.step.verify["type"] == "position"
    assert checkpoint == before

    checkpoint["action_history"].append(attempted(plan))
    world["revision"] += 1
    assert choose(world, checkpoint).step.tool == "explore_mining_site"
    world["surface_access"]["exit"] = {"x": 3, "y": 69, "z": 0}
    assert choose(world, checkpoint).step.tool == "goto"
    assert choose(world, checkpoint).method_key != plan.method_key


def test_two_wool_and_55_surveyed_sites_keep_the_goal_and_enable_independent_bed_prep():
    world = scene(inventory={"white_wool": 2, "mutton": 4, "spruce_log": 2, "dirt": 7})
    points = [{"x": i, "y": 65, "z": 4} for i in range(3, 58)]
    old = [wool_receipt(world, i // 9 + 1, surveyed=points[i:i + 9]) for i in range(0, len(points), 9)]
    recent = [wool_receipt(world, i, surveyed=[points[0]], already_checked=points) for i in range(9, 12)]
    checkpoint = {"action_history": [*old, *recent], "s2_wool_search_region": 5,
                  "counters": {"actions": 45, "method_failures": {"s2:hunt_material:wool:region5": 3}}}
    before = deepcopy(checkpoint)

    plan = choose(world, checkpoint)
    assert plan.step.tool == "craft" and plan.step.arguments == {"item": "spruce_planks", "count": 3}
    assert plan.step.verify["items"] == {"spruce_planks": 3}
    assert checkpoint == before and world["inventory"]["white_wool"] == 2
    assert len(s2_wool_survey_positions(checkpoint["action_history"], world)) == 55

    checkpoint["action_history"].append(attempted(plan, "succeeded"))
    world["inventory"]["spruce_planks"] = 4
    plan = choose(world, checkpoint)
    assert plan.step.tool == "explore_mining_site" and plan.method_key.startswith("s2:wool_relocate:region5:")
    assert plan.step.arguments["connected_route"] and plan.step.arguments["surface_route"]
    assert plan.step.arguments["min_distance"] == 12 and plan.step.timeout_s == 50
    assert 1 < len(plan.step.arguments["avoid_positions"]) <= 13
    checkpoint["action_history"].append(attempted(plan))
    for revision in (41, 80, 95):
        world["revision"] = revision
        idle = choose(world, checkpoint)
        assert idle.step is None and idle.wait_reason
    assert checkpoint["s2_wool_search_region"] == 5


@pytest.mark.parametrize("new_fact", ["new_wool", "new_dry_survey", "new_feet", "new_world", "new_dimension",
                                      "unknown", "duplicated", "missing_inventory", "before_start",
                                      "different_baseline_dimension", "different_baseline_world"])
def test_misses_require_distinct_started_confirmed_snapshots_with_same_local_scope_and_stock(new_fact):
    world = scene()
    history = [wool_receipt(world, i) for i in range(1, 4)]
    if new_fact == "new_wool":
        world["inventory"]["white_wool"] = 1
    elif new_fact == "new_dry_survey":
        history[-1]["result_data"]["resource_search"]["surveyed_positions"] = [{"x": 12, "y": 65, "z": 0}]
    elif new_fact == "new_feet":
        world["position"]["x"] += 4
    elif new_fact == "new_world":
        world["world_id"] = "another-world"
    elif new_fact == "new_dimension":
        world["dimension"] = "the_nether"
    elif new_fact == "unknown":
        history[-1].update(status="unknown", receipt_confirmed=False)
    elif new_fact == "duplicated":
        history[-1] = history[-2]
    elif new_fact == "missing_inventory":
        del history[-1]["result_data"]["observation"]["inventory"]
    elif new_fact == "before_start":
        history[-1]["result_data"]["admission"] = {"started": False}
    elif new_fact == "different_baseline_dimension":
        history[-1]["dimension"] = "the_nether"
    elif new_fact == "different_baseline_world":
        history[-1]["baseline_world_id"] = "another-world"
    assert choose(world, {"action_history": history}) is None


def test_stalled_hunt_uses_observed_food_opportunity_without_becoming_unbounded():
    world = scene()
    world.update(food=15, nearby_food_animal=True, inventory_free_slots=10)
    history = [wool_receipt(world, i) for i in range(1, 4)]
    checkpoint = {"action_history": history}
    plan = choose(world, checkpoint)
    assert plan.step.tool == "hunt_animal"
    assert plan.step.arguments["count"] == 1 and plan.step.arguments["nearby_only"] and plan.step.arguments["walk_only"]
    history.append(attempted(plan))
    assert choose(world, checkpoint).step.tool == "explore_mining_site"
    world["surface_access"]["in_water"] = True
    assert choose(world, checkpoint) is None


@pytest.mark.asyncio
async def test_normal_s2_dispatch_records_hunt_origin_and_stops_after_unproductive_route(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S2", stage="S2")
    world = scene(inventory={"white_wool": 2, "mutton": 4, "spruce_log": 2})
    calls = []

    async def dispatch(tool, arguments, _timeout, *, action_id, **_kwargs):
        calls.append(tool)
        world["revision"] += 1
        if tool == "craft":
            assert arguments == {"item": "spruce_planks", "count": 3}
            world["inventory"].update(spruce_log=1, spruce_planks=4)
            return ActionResult(action_id, True, status="succeeded", data={"observation": deepcopy(world)})
        if tool == "hunt_material":
            assert arguments["item"] == "wool" and arguments["count"] == 3
            return ActionResult(action_id, False, status="partial", data={
                "observation": deepcopy(world), "reason": "resource_not_found",
                "resource_search": {"resource": "wool", "no_eligible_sheep": True, "inventory_count": 2,
                                    "surveyed_positions": [deepcopy(world["position"])]},
            })
        assert tool == "explore_mining_site" and arguments["min_distance"] == 12
        return ActionResult(action_id, False, status="blocked", data={"observation": deepcopy(world), "reason": "no_dry_route"})

    runtime = GoalRuntime(goal_for_stage("S2"), store, dispatch, lambda: world)
    waits = []

    async def revision_without_environment_change(*, timeout=None):
        waits.append(timeout)
        world["revision"] += 1
        if len(waits) == 3:
            runtime.stop("fixture_stop")

    monkeypatch.setattr(runtime, "_wait_for_observation", revision_without_environment_change)
    try:
        result = await asyncio.wait_for(runtime.run(task.id), timeout=3)
        checkpoint = store.load_goal_state(task.id)
    finally:
        store.close()
    assert result["status"] == "cancelled" and len(waits) == 3
    assert calls == ["hunt_material", "hunt_material", "hunt_material", "craft", "explore_mining_site"]
    assert checkpoint["counters"]["actions"] == 5 and world["inventory"]["white_wool"] == 2
    hunts = [row for row in checkpoint["action_history"] if row["tool"] == "hunt_material"]
    assert len(hunts) == 3 and all(row["receipt_confirmed"] and row["baseline_position"] == world["position"] for row in hunts)
    assert [row for row in checkpoint["action_history"] if row["tool"] == "explore_mining_site"][0]["expected_condition"]["s2_wool_recovery"]["kind"] == "dry_relocation"


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_state", ["fresh_exit", "tried_exit", "foreign_exit", "unconfirmed_exit", "hard_exhausted"])
async def test_verified_alternatives_use_original_dispatch_budget_and_recovery_window(tmp_path, recovery_state):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S2", stage="S2")
    prior_exit = recovery_state in {"tried_exit", "foreign_exit", "unconfirmed_exit"}
    dispatch_expected = recovery_state in {"fresh_exit", "tried_exit"}
    world = scene(in_pit=True, inventory={"spruce_log": 2} if prior_exit else {})
    world["time"] = 11_000
    at_dispatch = []

    async def dispatch(tool, arguments, _timeout, *, action_id, **_kwargs):
        assert dispatch_expected
        if prior_exit:
            assert tool == "craft" and arguments == {"item": "spruce_planks", "count": 3}
        else:
            assert tool == "goto" and arguments["dry_only"] is True
        at_dispatch.append(store.load_goal_state(task.id))
        world["revision"] += 1
        return ActionResult(action_id, False, status="blocked", data={"observation": deepcopy(world), "reason": "no_dry_route"})

    runtime = GoalRuntime(goal_for_stage("S2", budget_mode="adaptive"), store, dispatch, lambda: world)
    original = runtime._new_state()
    budget = original["budget"]
    original["counters"]["actions"] = budget["hard_actions"] if recovery_state == "hard_exhausted" else 8
    original["action_history"] = [wool_receipt(world, i) for i in range(1, 4)]
    initialize_monitor(original)
    original["autonomy"].update(review_reason="NAV_LIVELOCK", phase="STAGNATING", failed_tool="hunt_material",
                                local_recoveries=budget["max_local_recoveries"], escalations=budget["max_escalations"])
    if prior_exit:
        exit_plan = choose(world, original)
        failed_exit = {**attempted(exit_plan), "action_id": "blocked-exit", "receipt_confirmed": recovery_state != "unconfirmed_exit",
                       "goal_id": original["goal_id"],
                       "session_id": world["session_id"], "revision": world["revision"] - 1,
                       "result_data": {"observation": deepcopy(world), "reason": "no_dry_route"}}
        if recovery_state == "foreign_exit":
            failed_exit["result_data"]["observation"]["world_id"] = "other-world"
        original["action_history"].append(failed_exit)
        original["autonomy"].update(failed_tool="goto", failed_action_id="blocked-exit")
        original["counters"]["method_failures"][exit_plan.method_key] = 1
    store.save_goal_state(task.id, original, task_status="active")
    try:
        result = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)
        checkpoint = store.load_goal_state(task.id)
    finally:
        store.close()
    assert result["status"] == "blocked"
    assert checkpoint["autonomy"]["hard_deadline_at"] == original["autonomy"]["hard_deadline_at"]
    assert checkpoint["autonomy"]["local_recoveries"] == budget["max_local_recoveries"]
    assert checkpoint["autonomy"]["escalations"] == budget["max_escalations"]
    assert checkpoint["counters"]["actions"] == original["counters"]["actions"] + dispatch_expected
    assert len(at_dispatch) == int(dispatch_expected)
    if at_dispatch:
        saved = at_dispatch[0]
        assert saved["deadline_at"] == original["deadline_at"]
        assert saved["autonomy"]["window_end"] == original["autonomy"]["window_end"]
        assert saved["autonomy"]["action_reviews"] == original["autonomy"]["action_reviews"]
