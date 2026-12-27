from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goals import GOALS
from voxkin.agent.late_game_methods import late_method_key, prepare_late_action, s5_rearm_for_food
from voxkin.agent.method_verifier import MethodVerifier


def island():
    world = dict(position=dict(x=0.5, y=64, z=0.5), session_id="current", world_id="world", revision=11,
                 health=20, food=4, ready=True, alive=True, on_fire=False, is_day=True, time=3200, day=2,
                 inventory={"wooden_sword": 1, "oak_log": 2, "dirt": 4, "gravel": 8},
                 surface_access=dict(dry_footing=True, settled_dry_footing=True, sky_light=15),
                 dimension="overworld", nearby_food_animal=False, overworld_mining_hostiles=[],
                 overworld_search_hostiles=[], executor={"active_action_id": None, "safety_active": False})
    rows = [dict(action_id=str(i), tool="hunt_animal", goal_id="stage:s5", receipt_confirmed=True, method_key="s5:hunt_animal:walking:1",
                 status="failed", terminal_saved=True, baseline_world_id="world", session_id="old",
                 revision=i, result_data=dict(started=True, observation=dict(deepcopy(world), session_id="old",
                                                                             revision=i+1))) for i in (1, 2)]
    ledger = dict(stage="S5", s5_rebuilding_field_gear=True, action_history=rows, counters=dict(actions=90),
                  budget=dict(hard_actions=384), autonomy=dict(dispatches=122, failed_tool="hunt_animal",
                  failed_action_id="2", reason="budget_recovery_exhausted", hard_deadline_at=4_000_000_000))
    return world, ledger


def test_after_two_empty_hunts_plan_boards_and_bridge_without_resetting_budget():
    w, ledger = island()
    before = deepcopy(ledger)
    policy = StageGoalPolicy(GOALS["S5"], ledger)
    prep, key = policy._s5_food_rearm_before_review(w, ledger["autonomy"])
    assert prep.tool == "craft" and prep.arguments == {"item": "oak_planks", "count": 8}
    assert key.endswith(":bridge:craft:2")
    del w["inventory"]["oak_log"]
    w["inventory"]["oak_planks"] = 8
    bridge, key = policy._s5_food_rearm_before_review(w, ledger["autonomy"])
    assert bridge.arguments["food_bridge"] and bridge.arguments["search_surface_bank"] is False
    assert key.endswith(":bridge:explore_mining_site:2")
    assert prepare_late_action(bridge, None, w, ledger)[0] == bridge
    assert ledger == before
    craft = dict(action_id="prepare", tool="craft", status="succeeded", receipt_confirmed=True, terminal_saved=True,
                 goal_id="stage:s5", method_key=late_method_key("S5", prep),
                 baseline_world_id="world", session_id="current", revision=9, expected_condition=prep.verify,
                 arguments=prep.arguments, result_data={"started": True, "observation": w})
    ledger["action_history"].append(craft)
    assert policy._s5_food_rearm_before_review(w, ledger["autonomy"]) == (bridge, key)
    for change in ({"goal_id": "stage:s4"}, {"terminal_saved": False}, {"method_key": "s5:craft:other"},
                   {"result_data": dict(craft["result_data"], admission={"started": False})},
                   {"result_data": dict(craft["result_data"], observation=dict(w, revision=21))}):
        ledger["action_history"][-1] = dict(craft, **change)
        assert s5_rearm_for_food(w, ledger) is None
    ledger["action_history"].pop()
    ledger["autonomy"]["dispatches"] = 384
    assert policy._s5_food_rearm_before_review(w, ledger["autonomy"]) is None
    ledger["autonomy"].update(dispatches=122, hard_deadline_at=1)
    assert policy._s5_food_rearm_before_review(w, ledger["autonomy"]) is None
    ledger["late_material_relocation_after"] = {"food": "2"}
    assert s5_rearm_for_food(w, ledger) is None


@pytest.mark.parametrize("changes", [
    {"health": 15}, {"ready": False}, {"on_fire": True}, {"is_day": False}, {"time": 9200},
    {"nearby_food_animal": True}, {"food": 0}, {"food": 10}, {"world_id": "other"}, {"revision": None},
    {"overworld_search_hostiles": ["zombie"]}, {"executor": {"safety_active": True}},
    {"inventory": {"wooden_sword": 1, "dirt": 4, "gravel": 64}},
    {"inventory": {"wooden_sword": 1, "bread": 1, "oak_planks": 20}},
])
def test_unsafe_or_unnecessary_crossing_is_not_proposed(changes):
    w, ledger = island()
    assert s5_rearm_for_food(dict(w, **changes), ledger) is None


def test_same_action_does_not_count_twice_and_missing_evidence_does_not_start_recovery():
    w, ledger = island()
    for changes in (dict(receipt_confirmed=False), dict(action_id="2"), dict(revision=2),
                    dict(status="succeeded"), dict(result_data={"started": False})):
        invalid = deepcopy(ledger)
        invalid["action_history"][0].update(changes)
        assert s5_rearm_for_food(w, invalid) is None
    planned = s5_rearm_for_food(w, ledger)
    ledger["counters"]["method_failures"] = {late_method_key("S5", planned): 1}
    assert s5_rearm_for_food(w, ledger) is None


def test_relocation_requires_actual_landing_at_verified_end_with_fresh_observation():
    w, ledger = island()
    w["inventory"] = {"wooden_sword": 1, "dirt": 4, "oak_planks": 8}
    bridge = s5_rearm_for_food(w, ledger)
    end = dict(w, revision=12, position=dict(x=9.5, y=64, z=.5))
    pending = dict(tool="explore_mining_site", goal_id="stage:s5", revision=11, session_id="current",
                   baseline_world_id="world", baseline_position=w["position"], arguments=bridge.arguments,
                   receipt_confirmed=True)
    evidence = dict(departure=dict(x=1, y=64, z=0), bank=dict(x=9, y=64, z=0), blocks=7)
    data = dict(observation=end, started=True, food_bridge=evidence,
                relocation=dict(origin=w["position"], destination=end["position"]))
    verifier = MethodVerifier(goal_stage="S5", method_stage="S5", verifier=None, observation=None)
    def ok(receipt):
        return verifier.verify_pending(bridge.verify, end, pending, "succeeded", receipt)[0]
    assert ok(data)
    for bad in [dict(data, started=False), dict(data, food_bridge=None),
                dict(data, food_bridge=dict(evidence, blocks=6)), dict(data, observation=dict(end, world_id="other")),
                dict(data, observation=dict(end, position=dict(x=8.5, y=64, z=.5))),
                dict(data, observation=dict(end, revision=11)), dict(data, observation=dict(end, surface_access={}))]:
        assert not ok(bad)


def test_cannot_reuse_same_island_after_failed_route_or_repeat_earlier_frame():
    w, ledger = island()
    w["inventory"] = {"wooden_sword": 1, "dirt": 4, "oak_planks": 8}
    assert s5_rearm_for_food(dict(w, session_id="old", revision=2), ledger) is None
    bank = dict(x=16, y=64, z=1)
    ledger["action_history"].insert(0, dict(tool="explore_mining_site", baseline_world_id=w["world_id"],
        baseline_position=w["position"], status="failed", arguments={"food_bridge": True},
        result_data={"food_bridge": {"bank": bank}}))
    assert s5_rearm_for_food(w, ledger) is None
    other = dict(w, position=dict(x=10.5, y=64, z=2))
    assert bank in s5_rearm_for_food(other, ledger).arguments["avoid_positions"]


def unstarted_crossing_then_new_hunt():
    w, ledger = island()
    w["inventory"] = {"wooden_sword": 1, "dirt": 4, "oak_planks": 8}
    plan = s5_rearm_for_food(w, ledger)
    start = dict(w["position"])
    survey = dict(tool=plan.tool, status="blocked", goal_id="stage:s5", session_id="current", action_id="look",
                  expected_condition=plan.verify, method_key=late_method_key("S5", plan), arguments=plan.arguments,
                  receipt_confirmed=True, terminal_saved=True, revision=4, baseline_world_id="world", baseline_position=start,
                  result_detail="动作 explore_mining_site 执行失败: 眼前没有材料足够、能连到新岸的浅水干路",
                  result_data=dict(started=True, reason="blocked", observation=dict(w, revision=5),
                                   relocation=dict(origin=start, min_distance=8, dry_ground_extent=42, attempted_positions=[])))
    hunt = dict(ledger["action_history"][-1], session_id="current", revision=7, baseline_position=start, action_id="3",
                arguments=dict(radius=64), expected_condition=dict(type="inventory_any", items=["beef"], count=1))
    stale = dict(hunt, revision=5, action_id="stale", status="rejected_before_start",
                 result_data=dict(started=False, requested_revision=5, expected_revision=6, reason="stale_observation",
                                  admission=dict(started=False, retryable=True, reason="stale_observation"),
                                  observation=dict(w, revision=7)))
    w = dict(w, position=dict(x=23.5, y=65, z=11.5))
    hunt["result_data"] = dict(started=True, observation=dict(w, revision=10))
    ledger["action_history"].extend([survey, stale, hunt])
    ledger["autonomy"]["failed_action_id"] = "3"
    return w, ledger


def test_look_again_only_after_real_empty_hunt_reaches_another_vantage():
    w, ledger = unstarted_crossing_then_new_hunt()
    policy = StageGoalPolicy(GOALS["S5"], ledger)
    step, key = policy._s5_food_rearm_before_review(dict(w, session_id="next", revision=2), ledger["autonomy"])
    assert step.arguments["food_bridge"] and key.endswith(":explore_mining_site:3")
    nearby = s5_rearm_for_food(dict(w, position=dict(w["position"], x=23.501)), ledger)
    assert nearby and nearby.verify == step.verify
    assert s5_rearm_for_food(dict(w, position=dict(x=21, y=66, z=9)), ledger) is None
    ledger["counters"]["method_failures"] = {key: 1}
    assert s5_rearm_for_food(w, ledger) is None


@pytest.mark.parametrize("change", (
    lambda survey, stale, hunt: survey["result_data"]["relocation"].update(attempted_positions=[dict(x=2,y=64,z=9)]),
    lambda survey, stale, hunt: survey["result_data"].update(food_bridge={"blocks": 2}),
    lambda survey, stale, hunt: survey["result_data"].update(reason="resources_required"),
    lambda survey, stale, hunt: survey.update(result_detail="unknown"),
    lambda survey, stale, hunt: survey["result_data"]["relocation"].update(bridge_scans=[{"approach": {}}]),
    lambda survey, stale, hunt: survey["result_data"]["observation"].update(inventory={"dirt": 3}),
    lambda survey, stale, hunt: survey["expected_condition"].update(origin="other"),
    lambda survey, stale, hunt: survey.update(receipt_confirmed=False),
    lambda survey, stale, hunt: survey.update(status="succeeded"),
    lambda survey, stale, hunt: stale["result_data"]["admission"].update(started=True),
    lambda survey, stale, hunt: stale.update(method_key="s5:hunt_animal:other"),
    lambda survey, stale, hunt: stale.update(arguments=dict(radius=1)),
    lambda survey, stale, hunt: stale.update(expected_condition=dict(type="inventory_any", items=["diamond"], count=9)),
    lambda survey, stale, hunt: stale["result_data"].update(expected_revision=8),
    lambda survey, stale, hunt: stale["result_data"].update(requested_revision=6),
    lambda survey, stale, hunt: hunt.update(baseline_position=dict(x=20,y=64,z=2)),
    lambda survey, stale, hunt: hunt["result_data"]["observation"].update(nearby_food_animal=True),
))
def test_survey_cannot_consume_old_or_conflicting_evidence(change):
    w, ledger = unstarted_crossing_then_new_hunt()
    change(*ledger["action_history"][-3:])
    assert s5_rearm_for_food(w, ledger) is None


def test_after_dry_shore_approach_camp_before_night_only_on_confirmed_observation():
    from voxkin.agent.late_game_methods import s5_hungry_ground_camp

    w, ledger = unstarted_crossing_then_new_hunt()
    survey = ledger["action_history"][-3]
    ledger["action_history"] = [survey]
    survey["result_data"].update(state_revision=survey["revision"], observation=dict(w,revision=6))
    survey["result_data"]["relocation"]["bridge_scans"] = [
        {"settled":True}, {"settled":True, "approach":dict(x=23,y=65,z=11)}, {"settled":True}]
    w = dict(w,time=9000,session_id="next",revision=3)
    assert s5_hungry_ground_camp(w,ledger).arguments["ground_only"] is True
    from types import SimpleNamespace
    from voxkin.agent.goal_dispatch import ActionPlan
    from voxkin.agent.goal_runtime import GoalRuntime

    ledger["autonomy"].update(failed_tool=survey["tool"], last_method=survey["method_key"],
                               failed_action_id=survey["action_id"])
    policy = StageGoalPolicy(GOALS["S5"],ledger)
    step,key = policy._s5_food_rearm_before_review(w,ledger["autonomy"])
    assert step.tool == "make_shelter" and step.verify["site"] == "s5_food_rearm"
    from voxkin.agent.late_game_methods import choose_s5_action
    hunt, index = choose_s5_action(w,ledger)
    assert hunt.tool == "hunt_animal"
    ample = dict(w,inventory=dict(w["inventory"],oak_planks=30))
    exhausted = deepcopy(ledger)
    exhausted["counters"]["method_failures"] = {key: 1}
    for fresh, history in ((ample,exhausted),(dict(ample,inventory=dict(ample["inventory"],bread=1)),ledger)):
        proposed,_ = prepare_late_action(hunt,index,fresh,history)
        assert not proposed or proposed.tool != "make_shelter"
    location = dict(x=23,y=61,z=11)
    inside = dict(w,position=dict(x=23.5,y=62,z=11.5),
                  shelter=dict(inside=True,sealed=True,position=location,size=3))
    assert prepare_late_action(hunt,index,inside,ledger)[0] is None
    assert prepare_late_action(hunt,index,inside,dict(ledger,action_history=[]))[0].tool == "leave_shelter"
    assert prepare_late_action(hunt,index,dict(inside,day=3,time=160),ledger)[0].tool == "leave_shelter"
    plan = ActionPlan(step,key,None,planned_scope=("world","overworld"))
    for change in [dict(day=3),dict(health=9),dict(inventory=dict(w["inventory"],bread=1)),
                   dict(surface_access=dict(w["surface_access"],in_water=True))]:
        fresh = dict(w,revision=4,**change)
        runtime = SimpleNamespace(state_provider=lambda:fresh, _stage_policy=policy, _stop_requested=False,
                                  state=ledger, _strategy_selection=None, _state_usable=lambda obs:(True,None))
        assert GoalRuntime._admit_step(runtime,plan) == "retry"
    for change in [dict(time=8999),dict(overworld_mining_hostiles=["spider"]),dict(revision=0),
                   dict(world_id="other"),dict(day=3),dict(nearby_food_animal=True),
                   dict(position=dict(x=24,y=65,z=11)),dict(inventory={"bread":1,"dirt":6})]:
        assert s5_hungry_ground_camp(dict(w,**change),ledger) is None
    for changes in [dict(terminal_saved=False),dict(receipt_confirmed=False),dict(goal_id="stage:s4"),
                    dict(result_data=dict(survey["result_data"],state_revision=9)),
                    dict(result_data=dict(survey["result_data"],started=False)),dict(method_key="other")]:
        assert s5_hungry_ground_camp(w,dict(ledger,action_history=[dict(survey,**changes)])) is None
