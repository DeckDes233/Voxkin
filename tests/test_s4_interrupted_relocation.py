from __future__ import annotations

from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.s4_horizontal_recovery import (
    S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RELOCATION, choose_s4_interrupted_relocation, verified_s4_relocation_swim_handoff,
)
from voxkin.agent.s4_surface_renewal import S4_RENEWAL_ASCENT


WORLD = "paper:relocation-fixture"
DRY_CHECKPOINT = {"x": 50, "y": 53, "z": 234}
ORIGINAL_STOP = {"x": 50, "y": 51, "z": 236}
LANDED = {"x": 54, "y": 56, "z": 219}
UP_STEP = {"x": 54, "y": 57, "z": 220}
BLOCKED_CANDIDATE = {"x": 53, "y": 57, "z": 221}


def saved_trace():
    # 复用 N08 的相对位置、高度和回执先后；无需打开原存档或启动服务器。
    live = {"ready": True, "alive": True, "world_id": WORLD, "session_id": "bridge", "revision": 92,
            "position": dict(LANDED), "dimension": "overworld", "health": 20, "food": 14, "is_day": True,
            "surface_access": {"sky_light": 0, "covered_footing": True, "exit": {"x": 54, "y": 73, "z": 219}},
            "executor": {"active_action_id": None, "safety_active": False}, "overworld_mining_hostiles": [],
            "inventory": {"iron_pickaxe": 1}, "overworld_mining_exits": {"origin": dict(LANDED), "candidates": [{
                "direction": "north", "position": {"x": 54, "y": 56, "z": 218}, "loaded": True,
                "feasible": True, "requires_dig": False,
            }], "retreat": {"position": dict(UP_STEP), "path": [dict(LANDED), dict(UP_STEP)]}}}
    baseline = {"session_id": "bridge", "baseline_world_id": WORLD, "dimension": "overworld", "goal_id": "stage:s4",
                "receipt_confirmed": True}
    route = {**baseline, "action_id": "dry-route", "tool": "explore_mining_site", "status": "failed",
             "method_key": "s4:fixture:from_dry_checkpoint", "baseline_position": dict(DRY_CHECKPOINT), "revision": 11,
             "expected_condition": {"type": "s4_surface_relocation", "site": S4_HORIZONTAL_RELOCATION,
                                    "world_id": WORLD, "origin": dict(DRY_CHECKPOINT), "min_distance": 12},
             "arguments": {"min_distance": 12, "avoid_positions": [], "connected_route": True, "covered_escape": True,
                           "search_surface_bank": False, "avoid_mining_landings": [dict(ORIGINAL_STOP)]},
             "result_data": {"started": True, "reason": "nearby_hostiles", "relocation": {
                 "origin": dict(DRY_CHECKPOINT), "min_distance": 12, "dry_ground_extent": 16.61,
                 "attempted_positions": [dict(BLOCKED_CANDIDATE)]},
                 "observation": {**live, "revision": 19, "position": {"x": 51.43, "y": 56, "z": 221.92}}}}
    swim = {**baseline, "action_id": "swim", "tool": "swim_out", "status": "preempted", "revision": 71,
            "result_data": {"preempt_cause": "safety_priority", "safety_interruption": {"safety_action_id": "oxygen"},
                            "observation": {**live, "revision": 78, "position": {"x": 52.5, "y": 53.16, "z": 219.5},
                                            "surface_access": {"in_water": True}}}}
    events = [{"kind": "goal_action_finished", "payload": {"action_id": "swim", "tool": "swim_out",
                "status": "preempted", "expected_condition": {"type": "result_event", "event": "dry_bank_reached"},
                "reconciled": True, "verified": True, "receipt_confirmed": True,
                "observation_session_id": "bridge", "observation_revision": 84, "terminal_revision": 78}}]
    state = {"goal_id": "stage:s4", "action_history": [route, swim], "autonomy": {"s4_horizontal_recovery_incident": "hazard"},
             "progress_watchdog": {"action_limit": 33}, "counters": {"actions": 32, "method_failures": {}},
             S4_HORIZONTAL_HAZARD: {"world_id": WORLD, "dimension": "minecraft:overworld", "incident_action_id": "hazard",
                                    "position": dict(ORIGINAL_STOP), "anchor": dict(ORIGINAL_STOP),
                                    "retreated_to": dict(DRY_CHECKPOINT)}}
    return live, state, events


def propose(live, state):
    return choose_s4_interrupted_relocation(live, state, state["counters"]["method_failures"].get)


def test_verified_dry_footing_after_water_prefers_the_observed_up_step():
    live, state, events = saved_trace()
    original = deepcopy(state)
    step, key = propose(live, state)
    assert step.tool == "strip_mine" and step.arguments == {"rise": 8, "direction": "south"}
    assert step.verify["site"] == S4_RENEWAL_ASCENT and step.verify["y"] == 64
    assert step.verify["origin"] == LANDED and step.verify["continuation_of"] == "dry-route"
    assert step.verify["renewal_avoid_mining_landings"] == [ORIGINAL_STOP, BLOCKED_CANDIDATE]
    assert key.endswith(":after_safety:dry-route") and step.retries == 0
    assert verified_s4_relocation_swim_handoff(step.verify, events)
    assert state == original


def test_world_revision_must_reach_the_archived_dry_handoff_in_the_same_session():
    live, state, events = saved_trace()
    step, _ = propose(live, state)
    live["revision"] = 83
    assert not verified_s4_relocation_swim_handoff(step.verify, events, live)
    live["revision"] = 84
    assert verified_s4_relocation_swim_handoff(step.verify, events, live)


def test_preferred_ascent_can_give_way_to_an_observed_no_dig_connected_route():
    live, state, _ = saved_trace()
    live["overworld_mining_exits"].pop("retreat")
    step, _ = propose(live, state)
    assert step.tool == "explore_mining_site" and step.arguments == {
        "min_distance": 12, "avoid_positions": [], "connected_route": True, "covered_escape": True,
        "search_surface_bank": False, "avoid_mining_landings": [ORIGINAL_STOP, BLOCKED_CANDIDATE],
    }


@pytest.mark.parametrize("missing", ["same_cell", "water", "hostile", "unknown_footing", "stale_revision", "foreign_relocation",
                                     "foreign_water", "missing_start", "no_live_route", "consumed", "tried"])
def test_same_incident_needs_confirmed_relocation_water_and_a_different_new_dry_foothold(missing):
    live, state, _ = saved_trace()
    route, swim = state["action_history"]
    if missing == "same_cell":
        live["position"] = dict(DRY_CHECKPOINT)
    elif missing == "water":
        live["surface_access"]["in_water"] = True
    elif missing == "hostile":
        live["overworld_mining_hostiles"] = [{"name": "creeper", "distance": 4}]
    elif missing == "unknown_footing":
        live["surface_access"].pop("covered_footing")
    elif missing == "stale_revision":
        live["revision"] = 78
    elif missing == "foreign_relocation":
        route["result_data"]["observation"]["world_id"] = "foreign"
    elif missing == "foreign_water":
        swim["result_data"]["observation"]["world_id"] = "foreign"
    elif missing == "missing_start":
        route["result_data"]["started"] = False
    elif missing == "no_live_route":
        live["overworld_mining_exits"] = {"origin": dict(LANDED), "candidates": []}
    elif missing == "consumed":
        state["autonomy"]["s4_interrupted_relocation_proofs"] = ["dry-route"]
    elif missing == "tried":
        proposed, key = propose(live, state)
        state["action_history"].append({"method_key": key, "expected_condition": proposed.verify, "status": "unknown"})
    assert propose(live, state) is None


@pytest.mark.parametrize("changed", [{"verified": False}, {"terminal_revision": 77}, {"observation_revision": 78},
                                    {"observation_session_id": "foreign"}, {"action_id": "another-action"}])
def test_soft_budget_exception_needs_the_committed_water_handoff_event(changed):
    live, state, events = saved_trace()
    step, _ = propose(live, state)
    events[0]["payload"].update(changed)
    assert not verified_s4_relocation_swim_handoff(step.verify, events)


def test_standard_s4_policy_uses_verified_route_and_keeps_same_route_on_hold_without_handoff():
    live, state, events = saved_trace()
    state.update(s4_safe_route_fallback_pending=True, s4_horizontal_stop=ORIGINAL_STOP, s4_food_reserve_ready=True)
    live["inventory"].update(iron_sword=1, shield=1, mutton=7, stick=9, oak_planks=8, water_bucket=1,
                             crafting_table=1, furnace=1, cobblestone=64)
    live["shelter"] = {"inside": False}
    stage = StageGoalPolicy(goal_for_stage("S4", budget_mode="adaptive"), state, events=lambda _limit: events)
    route = stage.choose(live, set())
    assert route.step and route.step.arguments == {"rise": 8, "direction": "south"}
    events.clear()
    waiting = stage.choose(live, set())
    assert waiting.step is None and waiting.wait_reason and waiting.wait_timeout == 10
