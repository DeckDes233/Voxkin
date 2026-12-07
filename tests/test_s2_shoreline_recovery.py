import asyncio
from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goal_runtime import GoalRuntime, MAX_PREEMPTIONS
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.runner import StepSpec
from voxkin.agent.s2_shoreline_recovery import (
    S2_DRY_BANK_RELOCATION,
    confirmed_s2_shoreline_preemption,
    plan_s2_dirt_shoreline,
)
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


DIRT = StepSpec("补齐最终庇护所方块", "mine_collect", {"block": "dirt", "count": 35, "range": 64},
                {"type": "inventory", "items": {"dirt": 35}}, retries=2, effect_class="replan")
DIRT_METHOD = "s2:mine_collect:dirt"
SESSION = "honor-water-replay"


def point(x, y, z):
    return dict(x=x, y=y, z=z)


def water_receipt(action_id, *, start, terminal, position, collected):
    # 保留 run_04 的相对派发／回执 revision、湿地脚位、掉落数和安全事件。
    return {
        "goal_id": GOALS["S2"].goal_id, "action_id": action_id, "tool": "mine_collect", "arguments": {"block": "dirt"},
        "method_key": DIRT_METHOD, "status": "preempted", "receipt_confirmed": True,
        "session_id": SESSION, "revision": start,
        "result_data": {
            "preempt_cause": "safety_priority", "collected": collected,
            "safety_interruption": {"event": "low_oxygen", "oxygen": 8, "safety_action_id": f"reflex-{action_id}"},
            "observation": {"session_id": SESSION, "revision": terminal, "dimension": "overworld", "position": position,
                            "surface_access": {"in_water": True, "open_water": True},
                            "executor": {"safety_active": True, "safety_handoff_pending": True, "active_action_id": None}},
        },
    }


def state_and_world():
    state = {
        "stage": "S2", "status": "active", "goal_id": GOALS["S2"].goal_id,
        "budget": {"mode": "adaptive", "hard_actions": 384}, "counters": {"actions": 5},
        "autonomy": {"dispatches": 9, "phase": "PROGRESSING", "hard_deadline_at": 50_000},
        "action_history": [
            water_receipt("5d9e955ad2f2", start=127, terminal=138, position=point(-88.3324, 61, 143.5), collected=4),
            water_receipt("52890fb5006a", start=142, terminal=150, position=point(-88.5, 61, 142.7), collected=2),
            water_receipt("9a1d0a5445af", start=158, terminal=171, position=point(-88.5326, 60, 142.5), collected=9),
        ],
    }
    world = {
        "ready": True, "alive": True, "session_id": SESSION, "revision": 173, "dimension": "overworld",
        "health": 20, "food": 20, "is_day": True, "inventory": {"dirt": 15, "white_bed": 1},
        "position": point(-88.5597, 63, 143.2584), "overworld_mining_hostiles": [],
        "executor": {"safety_active": False, "safety_handoff_pending": False, "active_action_id": None},
        "surface_access": {"sky_light": 14, "dry_footing": True, "connected_land": True},
    }
    return state, world


def plan(state, world, step=DIRT):
    return plan_s2_dirt_shoreline(state, world, step, DIRT_METHOD)


def test_observed_dirt_water_preemptions_change_site_without_changing_target_or_budget():
    state, world = state_and_world()
    before = deepcopy((state, world, DIRT))
    step, method = plan(state, world)
    assert (step.tool, method) == ("explore_mining_site", "s2:shoreline:relocate:-12:17")
    assert step.arguments == {
        "min_distance": 12, "avoid_positions": [point(-88.3324, 61, 143.5), point(-88.5, 61, 142.7), point(-88.5326, 60, 142.5)],
        "connected_route": True, "surface_route": True, "search_surface_bank": False,
    }
    assert step.verify == {"type": "s2_threat_relocation", "min_distance": 12, "site": S2_DRY_BANK_RELOCATION,
                           "shoreline_terrain": {"foot_cell": point(-89, 63, 143), "connected_land": True}}
    assert (state, world, DIRT) == before


@pytest.mark.parametrize("changes", [
    {"safety_active": True}, {"safety_handoff_pending": True}, {"active_action_id": "reflex-low_oxygen"},
    {"safety_handoff_pending": None},
])
def test_wait_for_explicit_safety_handoff(changes):
    state, world = state_and_world()
    world["executor"].update(changes)
    action, reason = plan(state, world)
    assert action is None and "安全交还" in reason


def test_wait_for_valid_observation_after_terminal_and_pending_reconciliation():
    state, world = state_and_world()
    state["pending_action"] = water_receipt("eb84ccba10e5", start=173, terminal=189,
                                           position=point(-93.5, 60, 143.5), collected=19)
    assert plan(state, world)[0] is None
    terminal = state.pop("pending_action")
    state["action_history"].append(terminal)
    world["revision"] = 189
    assert plan(state, world)[0] is None
    world.update(revision=190, surface_access={"in_water": True, "open_water": True})
    action, _ = plan(state, world)
    assert action.tool == "swim_out" and action.verify["event"] == "connected_bank_reached"


def test_exit_remains_in_same_wet_hazard_before_starting_dry_relocation():
    state, world = state_and_world()
    world["surface_access"] = {"in_water": True, "open_water": True}
    bank, method = plan(state, world)
    assert bank.tool == "swim_out"
    state["action_history"].append({"session_id": SESSION, "baseline_position": deepcopy(world["position"]),
                                    "method_key": method, "status": "failed", "result_data": {}})
    world["position"] = point(-88.1, 62, 144.1)
    assert plan(state, world)[0] is None
    world["surface_access"] = {"dry_footing": True, "connected_land": True, "sky_light": 12}
    relocation, _ = plan(state, world)
    assert relocation.tool == "explore_mining_site"


def test_same_shoreline_relocation_is_not_renewed_by_tile_crossing_or_new_receipt():
    state, world = state_and_world()
    _, method = plan(state, world)
    state["action_history"].append({"session_id": SESSION, "baseline_position": deepcopy(world["position"]),
                                    "method_key": method, "status": "partial", "result_data": {}})
    world["position"] = point(-87.8, 63, 144.1)
    state["action_history"].append(water_receipt("new-site-key", start=174, terminal=178,
                                                position=point(-87.9, 61, 144.2), collected=1))
    world["revision"] = 182
    assert plan(state, world)[0] is None


def note_recovery_attempt(state, world, action, method):
    state["action_history"].append({
        "session_id": world["session_id"], "baseline_world_id": world.get("world_id"), "revision": world["revision"],
        "method_key": method, "status": "blocked", "result_data": {}, "expected_condition": deepcopy(action.verify),
    })


@pytest.mark.parametrize(("terrain", "improvement", "tool"), [
    ({"dry_footing": True, "sky_light": 14}, {"connected_land": True}, "explore_mining_site"),
    ({"dry_footing": True, "sky_light": 14, "exit": None}, {"exit": point(-84, 65, 143)}, "explore_mining_site"),
    ({"in_water": True, "open_water": False}, {"open_water": True}, "swim_out"),
    ({"in_water": True, "open_water": False, "exit": point(-86, 66, 143)}, {"exit": point(-85, 66, 143)}, "swim_out"),
])
def test_new_connected_land_open_water_or_checked_exit_permits_one_bounded_recheck(terrain, improvement, tool):
    state, world = state_and_world()
    world["surface_access"] = dict(terrain)
    attempted, method = plan(state, world)
    assert attempted.tool == tool
    note_recovery_attempt(state, world, attempted, method)

    world["surface_access"].update(improvement)
    assert plan(state, world)[0] is None  # 同 revision 不能宣布地形变化。
    world["revision"] += 1
    recovery, key = plan(state, world)
    assert recovery.tool == tool and key == method and recovery.retries == 0
    note_recovery_attempt(state, world, recovery, key)

    world["revision"] += 1
    world["surface_access"]["exit"] = point(-83, 66, 143)
    assert plan(state, world)[0] is None  # 不能换一条出口描述就刷新同岸次数。
    assert state["autonomy"]["dispatches"] == 9
    assert state["budget"]["hard_actions"] == 384


def test_same_world_reconnect_and_sky_changes_do_not_refresh_unchanged_route():
    state, world = state_and_world()
    world["world_id"] = "same-save"
    for row in state["action_history"]:
        row["result_data"]["observation"]["world_id"] = world["world_id"]
    original, method = plan(state, world)
    note_recovery_attempt(state, world, original, method)

    world.update(session_id="reconnected-with-new-revision", revision=1, position=point(-88.25, 63, 143.45))
    world["surface_access"]["sky_light"] = 15
    assert plan(state, world)[0] is None
    world["revision"] += 1
    assert plan(state, world)[0] is None


def test_legacy_swim_attempt_without_foot_or_terrain_snapshot_blocks_recheck():
    state, world = state_and_world()
    world["surface_access"] = {"in_water": True, "open_water": True, "exit": point(-86, 65, 143)}
    state["action_history"].append({
        "method_key": "s2:shoreline:bank:-12:17", "session_id": SESSION, "status": "blocked", "result_data": {},
    })
    assert plan(state, world)[0] is None


def test_legacy_terminal_observation_can_supply_comparable_terrain_evidence():
    state, world = state_and_world()
    original_world = {**world, "surface_access": {"dry_footing": True, "sky_light": 14}}
    state["action_history"].append({
        "method_key": "s2:shoreline:relocate:-12:17", "session_id": SESSION, "revision": 172,
        "status": "blocked", "receipt_confirmed": True, "baseline_position": deepcopy(world["position"]),
        "result_data": {"observation": original_world},
    })
    assert plan(state, world)[0] is None  # revision 173 仍然是上次动作的结束观察。
    world["revision"] = 174
    assert plan(state, world)[0].tool == "explore_mining_site"


def test_unstarted_relocation_does_not_spend_the_actual_site_attempt():
    state, world = state_and_world()
    _, method = plan(state, world)
    state["action_history"].append({"session_id": SESSION, "baseline_position": deepcopy(world["position"]),
                                    "method_key": method, "status": "blocked",
                                    "result_data": {"admission": {"started": False, "reason": "stale_observation"}}})
    assert plan(state, world)[0].tool == "explore_mining_site"


def test_relocation_observation_away_from_old_shore_resumes_dirt_with_original_avoidance():
    state, world = state_and_world()
    world["position"] = point(-102.2, 65, 143.6)
    step = StepSpec("补齐最终庇护所方块", "mine_collect", {**DIRT.arguments, "avoid_positions": [point(12, 70, 30)]},
                    DIRT.verify, retries=DIRT.retries, effect_class="replan")
    replanned, method = plan(state, world, step)
    assert replanned.tool == "mine_collect" and method == DIRT_METHOD
    assert replanned.arguments["count"] == 35 and replanned.verify == step.verify and replanned.retries == step.retries
    assert replanned.arguments["avoid_positions"][0] == point(12, 70, 30)
    assert len(replanned.arguments["avoid_positions"]) == 4


@pytest.mark.parametrize("kind", ["other_session", "other_world", "unconfirmed", "nostart", "hard_actions", "hard_phase"])
def test_stale_or_unstarted_claims_and_hard_budget_do_not_create_recovery_work(kind):
    state, world = state_and_world()
    if kind == "other_session":
        world["session_id"] = "unverified-reconnect"
    elif kind == "other_world":
        world["world_id"] = "new-world"
        for row in state["action_history"]:
            row["result_data"]["observation"]["world_id"] = "archived-world"
    elif kind == "unconfirmed":
        for row in state["action_history"]:
            row["receipt_confirmed"] = False
    elif kind == "nostart":
        for row in state["action_history"]:
            row["result_data"]["admission"] = {"started": False}
    elif kind == "hard_actions":
        state["autonomy"]["dispatches"] = 384
    elif kind == "hard_phase":
        state["autonomy"]["phase"] = "EXHAUSTED"
    assert plan(state, world) is None


def test_missing_bed_or_nonwater_preemption_leaves_existing_wool_policy_alone():
    state, world = state_and_world()
    del world["inventory"]["white_bed"]
    assert plan(state, world) is None
    receipt = state["action_history"][0]
    receipt["result_data"]["safety_interruption"]["event"] = "hostile_nearby"
    assert confirmed_s2_shoreline_preemption(receipt) is None


def test_s2_stage_entry_selects_the_shoreline_plan_before_retrying_dirt():
    state, world = state_and_world()
    decision = StageGoalPolicy(GOALS["S2"], state).choose(world, set())
    assert decision.step.tool == "explore_mining_site"
    assert decision.step.verify["site"] == S2_DRY_BANK_RELOCATION


@pytest.mark.asyncio
async def test_fourth_preemption_reconciles_materials_before_blocking_without_a_fifth_dispatch(tmp_path):
    _, world = state_and_world()
    world["overworld_search_hostiles"] = []
    store = TaskStore(tmp_path / "s2-water-preemption.db")
    store.initialize()
    task = store.create_task("准备过夜", "S2")
    goal = goal_for_stage("S2", budget_mode="adaptive")
    assert goal is not None and MAX_PREEMPTIONS == 3
    arrivals = asyncio.Queue()
    new_observation = asyncio.Event()
    dispatch_count = 0

    async def dispatch(tool, parameters, timeout, *, action_id, **kwargs):
        nonlocal dispatch_count
        assert tool == "mine_collect" and parameters["block"] == "dirt"
        dispatch_count += 1
        final = dispatch_count == 4
        dirt = parameters["count"] if final else world["inventory"]["dirt"] + 1
        terminal = {
            **world, "revision": world["revision"] + 1, "ready": False,
            "inventory": {**world["inventory"], "dirt": dirt},
            "position": point(-88.5, 61, 143.5),
            "surface_access": {"in_water": True, "open_water": True} if final else world["surface_access"],
            "executor": {"safety_active": True, "safety_handoff_pending": True, "active_action_id": None},
        }
        world.update(terminal)
        arrivals.put_nowait((action_id, dirt, terminal["revision"]))
        return ActionResult(action_id, False, status="preempted", data={
            "preempt_cause": "safety_priority",
            "safety_interruption": {"event": "low_oxygen" if final else "hostile_nearby",
                                    "safety_action_id": f"reflex-{dispatch_count}"},
            "observation": terminal,
        })

    runtime = GoalRuntime(goal, store, dispatch, lambda: deepcopy(world), observation_event=new_observation)
    running = asyncio.create_task(runtime.run(task.id))
    try:
        for i in range(4):
            action_id, dirt, terminal_revision = await asyncio.wait_for(arrivals.get(), 2)
            assert dispatch_count == i + 1
            ledger = store.load_goal_state(task.id)
            assert ledger["pending_action"]["action_id"] == action_id
            assert ledger["recovery"]["needs_reconcile"] is True
            assert ledger["block_reason"] != "preemption_budget"
            assert not running.done()
            world.update(revision=terminal_revision + 1, ready=True, position=point(-88.5, 63, 143.5),
                         surface_access={"dry_footing": True, "connected_land": True, "sky_light": 14},
                         executor={"safety_active": False, "safety_handoff_pending": False, "active_action_id": None})
            new_observation.set()

        result = await asyncio.wait_for(running, 2)
        saved = store.load_goal_state(task.id)
        assert result["block_reason"] == "preemption_budget" and dispatch_count == 4
        assert saved["pending_action"] is None and saved["recovery"]["needs_reconcile"] is False
        assert saved["autonomy"]["dispatches"] == 4 and saved["budget"]["hard_actions"] == goal.budget.hard_actions
        terminal = next(event["payload"] for event in store.events(task.id)
                        if event["kind"] == "goal_action_finished" and event["payload"].get("action_id") == action_id)
        assert terminal["receipt_confirmed"] is True and terminal["verified"] is True
        assert terminal["observed_items"] == {"dirt": dirt}
        assert terminal["observation_revision"] > terminal_revision
        assert saved["last_observation"]["inventory"] == {"dirt": dirt, "white_bed": 1}
        assert saved["last_observation"]["revision"] == terminal["observation_revision"]
    finally:
        if not running.done():
            runtime.stop()
            await asyncio.wait_for(running, 2)
        store.close()
