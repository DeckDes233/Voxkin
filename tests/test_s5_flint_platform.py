from copy import deepcopy

import pytest

from voxkin.agent.late_game_methods import prepare_late_action
from voxkin.agent.runner import StepSpec


FLINT = StepSpec("找燧石", "collect_flint", {"count": 1, "range": 64},
                 {"type": "inventory", "items": {"flint": 1}})


def scene():
    feet = {"x": 88.51, "y": 71, "z": 53.74}
    state = dict(ready=True, alive=True, on_fire=False, position=feet, revision=410, session_id="current",
                 world_id="paper:local", dimension="overworld", is_day=True, health=20, food=20,
                 overworld_mining_hostiles=[], overworld_search_hostiles=[],
                 executor={"safety_active": False, "safety_handoff_pending": False},
                 surface_access={"dry_footing": True, "sky_light": 15, "settled_dry_footing": True},
                 inventory={"diamond_pickaxe": 1, "cobblestone": 48, "iron_ingot": 1})
    row = dict(tool="explore_mining_site", status="blocked", receipt_confirmed=True,
               session_id="current", revision=405, baseline_position=feet,
               arguments={"min_distance": 20, "surface_route": True, "connected_route": True},
               expected_condition={"type": "late_material_relocation", "item": "flint", "min_distance": 20},
               result_data=dict(reason="blocked", started=True, observation=deepcopy(dict(state, revision=409)),
                                relocation=dict(origin=feet, attempted_positions=[], dry_ground_extent=3.236)))
    return state, row


def plan(state, *rows, stage="S5"):
    return prepare_late_action(FLINT, 1, state, {"stage": stage, "action_history": list(rows)})[0]


def test_bridge_status_reason_preserves_observed_bank_fallback():
    state, row = scene()
    step = plan(state, row)
    assert step.tool == "explore_mining_site" and step.verify["leg"] == "crossing"
    assert step.arguments["min_distance"] == 8 and step.arguments["search_surface_bank"]
    assert step.arguments["allow_supported_drop"]
    tried = dict(row, arguments=step.arguments, expected_condition=step.verify)
    second = plan(state, row, tried)
    assert second.tool == "strip_mine" and second.arguments["rise"] == 1


@pytest.mark.parametrize("patch", [
    {"reason": "nearby_hostiles"}, {"reason": "low_health"}, {"reason": "safety_active"},
    {"started": False}, {"started": None}, {"admission": {"started": False}},
    {"relocation": {}},
])
def test_unconfirmed_or_unsafe_attempts_do_not_authorize_crossing(patch):
    state, row = scene()
    row["result_data"].update(patch)
    step = plan(state, row)
    assert not step or step.verify.get("leg") not in {"crossing", "bank_rise"}


@pytest.mark.parametrize("change", [
    {"world_id": "paper:other"}, {"session_id": "other"}, {"revision": 404},
    {"health": 9}, {"is_day": False}, {"overworld_mining_hostiles": [{"name":"creeper"}]},
])
def test_no_stale_or_unsafe_terrain_reuse(change):
    state, row = scene()
    state.update(change)
    step = plan(state, row)
    assert not step or step.verify.get("leg") not in {"crossing", "bank_rise"}


def test_rejected_shore_route_does_not_count_as_a_walk():
    state, row = scene()
    collect = plan(state)
    assert collect.arguments["riverbank_only"]
    miss = dict(row, tool="collect_flint", expected_condition=collect.verify, status="partial",
                result_data=dict(row["result_data"], reason="gravel_no_reachable_bank"))
    first = plan(state, miss)
    assert first.arguments["min_distance"] == 16
    rejected = dict(row, expected_condition=first.verify, arguments=first.arguments, status="rejected_before_start",
                    result_data=dict(row["result_data"], started=False, reason="stale_observation"))
    assert plan(state, miss, rejected) == first
    failed = dict(row, expected_condition=first.verify, arguments=first.arguments, status="failed")
    assert plan(state, miss, rejected, failed).arguments["min_distance"] == 8


def test_allow_only_guarded_surface_drop_for_flint_relocation():
    state, row = scene()
    miss = dict(row, tool="collect_flint", expected_condition=FLINT.verify, status="partial",
                result_data=dict(row["result_data"], reason="gravel_no_reachable_face"))
    state["surface_access"].pop("sky_light")
    step = plan(state, miss, dict(miss, action_id="another"))
    assert step.tool == "explore_mining_site" and step.verify["item"] == "flint"
    assert step.arguments["connected_route"] and step.arguments["surface_route"]
    assert step.arguments["allow_supported_drop"]
    assert "allow_supported_drop" not in plan(state, miss, miss, stage="S6").arguments


@pytest.mark.parametrize("status,reason", [("failed", "failed"), ("partial", "failed"), ("partial", "partial")])
def test_no_return_to_an_earlier_empty_crossing_after_a_real_miss(status, reason):
    state, row = scene()
    move = plan(state, row)
    attempted = dict(row, status=status, arguments=move.arguments, expected_condition=move.verify,
                     result_data=dict(row["result_data"], reason=reason))
    next_step = plan(state, row, attempted)
    assert next_step.tool == "strip_mine" and next_step.verify["leg"] == "bank_rise"


@pytest.mark.parametrize("reason", ["nearby_hostiles", "low_health", "safety_active"])
def test_later_safety_interruption_cannot_reopen_old_crossing(reason):
    state, row = scene()
    move = plan(state, row)
    stopped = dict(row, status="failed", arguments=move.arguments, expected_condition=move.verify,
                   result_data=dict(row["result_data"], reason=reason))
    step = plan(state, row, stopped)
    assert not step or step.verify.get("leg") not in {"crossing", "bank_rise"}


@pytest.mark.parametrize("change", [{"health": 11}, {"health": 15}, {"food": 9}, {"on_fire": True},
                                   {"executor": {"safety_active": True}}, {"alive": False}])
def test_regular_search_does_not_unlock_drop_when_unsafe(change):
    state, row = scene()
    miss = dict(row, tool="collect_flint", expected_condition=FLINT.verify, status="partial",
                result_data=dict(row["result_data"], reason="gravel_no_reachable_face"))
    state["surface_access"].pop("sky_light")
    state.update(change)
    step = plan(state, miss, dict(miss, action_id="another"))
    assert not step or not step.arguments.get("allow_supported_drop")
