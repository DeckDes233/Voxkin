from copy import deepcopy
import time

import pytest

from voxkin.agent.actions import ActionResult
from voxkin.agent.late_game_methods import choose_s5_action, choose_s6_action, ingot_dependency, late_method_key, prepare_late_action
from voxkin.agent.cognitive_recovery import interrupt_plan
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS
from voxkin.agent.progress_budget import observe_progress, record_action_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.runner import StepSpec, Verifier
from voxkin.agent.tasks import TaskStore


def test_s5_reconnects_a_single_confirmed_hunt_in_new_ground_after_respawn():
    from types import SimpleNamespace

    from voxkin.agent.goal_dispatch import ActionPlan
    from voxkin.agent.goal_policy import StageGoalPolicy
    from voxkin.agent.goal_runtime import GoalRuntime

    state = world()
    state.update(world_id="world", time=447, day=6, on_fire=False, health=9, food=16, inventory={},
                 position={"x": 30, "y": 73, "z": 86}, overworld_mining_hostiles=[], overworld_search_hostiles=[],
                 nearby_food_animal=True, surface_access={"sky_light": 15, "dry_footing": True})
    seen = {**state, "session_id": "old", "revision": 9}
    row = {"goal_id": "stage:s5", "session_id": "old", "revision": 6, "action_id": "search",
           "tool": "hunt_animal", "status": "partial", "receipt_confirmed": True, "baseline_world_id": "world",
           "baseline_position": {"x": 2, "y": 76, "z": 86},
           "arguments": {"count": 1, "short_dry_search": True, "nearby_only": True, "walk_only": True},
           "result_data": {"started": True, "observation": seen,
                           "effects": {"target_deaths": [], "inventory_gained": {}},
                           "observed": {"combat": {"targets": [{"name": "cow", "damage_attributed": 1}]}}}}
    monitor = {"reason": "budget_recovery_exhausted", "review_reason": "RETRY_EXHAUSTED",
               "failed_tool": "hunt_animal", "failed_action_id": "search", "dispatches": 39,
               "hard_deadline_at": time.time() + 1200}
    ledger = {"stage": "S5", "goal_id": "stage:s5", "action_history": [row], "s5_rebuilding_field_gear": True,
              "counters": {"actions": 23}, "budget": {"hard_actions": 384, "hard_elapsed_s": 21600},
              "autonomy": monitor}
    before = deepcopy(ledger)
    policy = StageGoalPolicy(GOALS["S5"], ledger)
    step, key = policy.next_repair(state, monitor, None)
    assert key == "s5:food_contact:search" and step.tool == "hunt_animal"
    assert step.arguments == {"count": 1, "radius": 24, "nearby_only": True, "walk_only": True, "min_health": 8}
    assert step.verify["type"] == "inventory_any" and "beef" in step.verify["items"]
    assert ledger == before
    support = {"x": 29, "y": 73, "z": 85}
    access = {"sky_light": 15, "food_support_step": support}
    edge = {**state, "position": {"x": 30.247818, "y": 73, "z": 86.273938}, "surface_access": access}
    proposal, edge_key = policy._s5_food_contact_before_review(edge, monitor)
    assert edge_key == key and proposal.arguments["food_support_step"] == support
    for altered in ({"x": 28}, {"y": 71}, {"x": 30, "z": 86}, {"z": 84}, {"x": True}):
        changed = {**edge, "surface_access": {**access, "food_support_step": {**support, **altered}}}
        assert policy._s5_food_contact_before_review(changed, monitor) is None
    for altered in ({"in_water": True}, {"sky_light": 10}, {"food_support_step": None}):
        assert policy._s5_food_contact_before_review({**edge, "surface_access": {**access, **altered}}, monitor) is None
    runtime = SimpleNamespace(_strategy_selection=None, _stop_requested=False, state=ledger, _stage_policy=policy,
                              state_provider=lambda: {**edge, "surface_access": {"sky_light": 15}})
    assert GoalRuntime._admit_step(runtime, ActionPlan(proposal, key, None)) == "retry"
    plan = ActionPlan(step, key, None)
    for change in ({"session_id": "old", "revision": 8}, {"session_id": "old", "revision": 9},
                   {"session_id": ""}, {"revision": 1.5}, {"revision": 0}, {"executor": {"safety_handoff_pending": True}},
                   {"nearby_food_animal": False}, {"world_id": "other"}, {"day": 7},
                   {"position": {"x": 23, "y": 73, "z": 86}}, {"health": 8}, {"food": 18}, {"inventory": {"beef": 1}},
                   {"overworld_search_hostiles": [{"name": "creeper"}]}, {"time": 11500}, {"on_fire": True},
                   {"executor": {"safety_active": True}}, {"executor": {"active_action_id": "work"}},
                   {"surface_access": {"sky_light": 15}}, {"is_day": False}):
        fresh = {**state, "revision": 119, **change}
        assert policy._s5_food_contact_before_review(fresh, monitor) is None, change
        runtime = SimpleNamespace(_strategy_selection=None, _stop_requested=False, state=ledger, _stage_policy=policy,
                                  state_provider=lambda: fresh)
        assert GoalRuntime._admit_step(runtime, plan) == "retry"
        assert ledger == before
    for change in ({"action_id": "other"}, {"receipt_confirmed": False}, {"status": "failed"},
                   {"revision": 9}, {"session_id": "mismatch"}, {"baseline_position": state["position"]},
                   {"arguments": step.arguments}, {"result_data": {**row["result_data"], "observed": {}}}):
        ledger["action_history"] = [{**row, **change}]
        assert policy._s5_food_contact_before_review(state, monitor) is None, change
    ledger["action_history"] = [row, {"action_id": "follow", "tool": step.tool, "arguments": step.arguments}]
    assert policy._s5_food_contact_before_review(state, monitor) is None
    seen_again = {**seen, "nearby_food_animal": False}
    follow = {**row, "action_id": "follow", "method_key": key, "arguments": step.arguments,
              "result_data": {**row["result_data"], "observation": seen_again}}
    ledger["action_history"] = [row, follow]
    more = {**monitor, "failed_action_id": "follow"}
    retry, retry_key = policy._s5_food_contact_before_review(state, more)
    assert retry_key == "s5:food_contact:reacquire:follow" and retry.arguments["radius"] == 16
    assert "short_dry_search" not in retry.arguments
    assert policy._s5_food_contact_before_review({**state, "nearby_food_animal": False}, more) is None
    ledger["action_history"] = [row, {**follow, "method_key": "s5:food_contact:mismatch"}]
    assert policy._s5_food_contact_before_review(state, more) is None
    ledger["action_history"] = [row, follow, {**follow, "method_key": retry_key, "action_id": "last"}]
    assert policy._s5_food_contact_before_review(state, {**monitor, "failed_action_id": "last"}) is None
    ledger["action_history"] = [row]
    monitor["dispatches"] = 384
    assert policy._s5_food_contact_before_review(state, monitor) is None
    monitor.update(dispatches=39, hard_deadline_at=time.time() - 1)
    assert policy._s5_food_contact_before_review(state, monitor) is None


def test_s5_one_wider_search_after_confirmed_short_ground_failure():
    from types import SimpleNamespace

    from voxkin.agent.goal_dispatch import ActionPlan
    from voxkin.agent.goal_policy import StageGoalPolicy
    from voxkin.agent.goal_runtime import GoalRuntime

    state = world(dirt=6)
    state.update(day=7, time=10651, food=12, world_id="world", on_fire=False,
                 surface_access={"sky_light": 15, "dry_footing": True}, overworld_search_hostiles=[],
                 overworld_mining_hostiles=[], position={"x": -43.56, "y": 63, "z": 4.67})
    key = "s5:night_wood:make_shelter:7:-6:7:0"
    row = {"action_id": "short", "goal_id": "stage:s5", "method_key": key, "tool": "make_shelter",
           "baseline_position": dict(state["position"]),
           "revision": 6, "session_id": "old", "baseline_world_id": "world", "status": "blocked",
           "receipt_confirmed": True, "arguments": {"size": 3, "use_ground": True, "ground_only": True},
           "expected_condition": {"type": "sealed_camp", "night_wood_day": 7, "cell": [-6, 7, 0], "site": "s5_food_rearm"},
           "result_detail": "脚下和短干路都没有满足逐格检查的地下庇护所位置",
           "result_data": {"started": True, "reason": "blocked",
                           "observation": dict(deepcopy(state), session_id="old", revision=10)}}
    monitor = {"failed_action_id": "short", "reason": "budget_recovery_exhausted", "last_method": key,
               "failed_tool": "make_shelter", "dispatches": 81, "hard_deadline_at": time.time() + 300}
    ledger = {"stage": "S5", "action_history": [row], "autonomy": monitor,
              "budget": {"hard_actions": 384, "hard_elapsed_s": 21600},
              "counters": {"actions": 57, "method_failures": {key: 1}}}
    retry = StageGoalPolicy(GOALS["S5"], ledger)._s5_food_rearm_before_review
    before = deepcopy(ledger)
    camp, extended = retry(state, monitor)
    assert ledger == before and extended != key
    assert camp.arguments == {**row["arguments"], "wider_search": True}
    assert camp.verify["type"] == "sealed_camp" and camp.verify["site"] == "s5_food_rearm"
    plan = ActionPlan(camp, extended, None)
    for change in ({"session_id": "old", "revision": 9}, {"session_id": ""}, {"revision": 0},
                   {"day": 8}, {"time": 99}, {"world_id": "other"}, {"health": 13}, {"food": 11},
                   {"overworld_mining_hostiles": ["creeper"]}, {"on_fire": True}, {"inventory": {}},
                   {"position": dict(state["position"], x=-42)}, {"executor": {"safety_handoff_pending": True}},
                   {"surface_access": dict(state["surface_access"], in_water=True)}):
        frame = dict(state, **change)
        assert retry(frame, monitor) is None, change
        runtime = SimpleNamespace(_strategy_selection=None, _stop_requested=False, state=ledger, state_provider=lambda: frame)
        assert GoalRuntime._admit_step(runtime, plan) == "retry"
    for change in ({"dispatches": 384}, {"hard_deadline_at": time.time() - 1}, {"failed_action_id": "other"}):
        earlier = dict(monitor)
        monitor.update(change)
        assert retry(state, monitor) is None, change
        monitor.update(earlier)
    for change in ({"receipt_confirmed": False}, {"revision": 10}, {"status": "preempted"}, {"result_detail": "附近有怪"},
                   {"baseline_position": dict(state["position"], x=-43.9)}, {"result_detail": "无法沿干路抵达已选庇护所"},
                   {"arguments": camp.arguments}, {"result_data": dict(row["result_data"], started=False)}):
        ledger["action_history"] = [dict(row, **change)]
        assert retry(state, monitor) is None, change
    row["result_data"]["reason"] = "shelter_route_failed"
    ledger["action_history"] = [row]
    assert retry(state, monitor) is None
    row["result_data"]["reason"] = "shelter_no_site"
    row["result_detail"] = "逐格核验后没有可封顶的地下选址"
    assert retry(state, monitor) == (camp, extended)
    ledger["counters"]["method_failures"][extended] = 1
    assert retry(state, monitor) is None


@pytest.mark.parametrize("tick", [10001, 10882, 12182, 12999, 13001])
@pytest.mark.parametrize("blocks", [1, 5, 24])
def test_s5_hunt_closing_uses_roof_stock_before_exposure(tick, blocks):
    from voxkin.agent.goal_policy import StageGoalPolicy

    state = world(oak_planks=blocks, stick=2, wooden_pickaxe=1, crafting_table=1)
    state.update(day=6, time=tick, is_day=tick < 13000, health=20, food=17, on_fire=False,
                 position={"x": 8.69, "y": 77, "z": 90.52},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_mining_hostiles=[], overworld_search_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True, "counters": {"method_failures": {}}}
    policy = StageGoalPolicy(GOALS["S5"], ledger)
    decision = policy.choose(state, set())
    assert decision.step and decision.step.tool == "make_shelter"
    assert decision.step.arguments == {"size": 3, "use_ground": True, "ground_only": True}
    assert decision.step.verify["type"] == "sealed_camp"
    assert not decision.wait_reason
    for change in ({"overworld_search_hostiles": [{"name": "zombie"}]}, {"overworld_mining_hostiles": None},
                   {"on_fire": True}, {"executor": {"safety_active": True}},
                   {"executor": {"active_action_id": "unresolved"}},
                   {"surface_access": {"dry_footing": False, "sky_light": 15, "in_water": True}}):
        action = policy.choose({**state, **change}, set())
        assert not action.step or action.step.tool != "make_shelter"
        assert "等天亮" not in (action.wait_reason or "")
    ledger["counters"]["method_failures"][decision.method_key] = 1
    route = policy.choose(state, set())
    assert route.step and route.step.tool == "explore_mining_site" and route.step.arguments["connected_route"]
    state["shelter"] = {"inside": True, "sealed": True}
    rest = policy.choose(state, set())
    assert not rest.step and "封闭庇护所" in rest.wait_reason
    state.update(day=7, is_day=True, time=123)
    assert policy.choose(state, set()).step.tool == "leave_shelter"


def test_s5_failed_surface_camp_uses_a_distinct_dry_shelter_before_night():
    state = world(cobblestone=211)
    state.update(day=5, time=10196, position={"x": 53.48, "y": 65, "z": 139.48},
                 overworld_mining_hostiles=[], overworld_search_hostiles=[], on_fire=False,
                 shelter={"inside": False, "sealed": False},
                 surface_access={"sky_light": 15, "dry_footing": True, "connected_land": True, "in_water": False})
    hunt = StepSpec("寻找食物", "hunt_animal", {}, {"type": "inventory"})
    failed = {}
    ledger = {"stage": "S5", "counters": {"method_failures": failed}}
    first, _ = prepare_late_action(hunt, 2, state, ledger)
    assert first.tool == "make_shelter" and first.arguments == {"size": 3}
    failed[late_method_key("S5", first)] = 1

    second, index = prepare_late_action(hunt, 2, state, ledger)
    assert second and second.tool == "make_shelter" and index is None
    assert second.arguments == {"size": 3, "use_ground": True, "ground_only": True}
    depleted = {**state, "is_day": False, "inventory": {"cobblestone": 1}}
    assert prepare_late_action(hunt, 2, depleted, ledger)[0].arguments == second.arguments
    assert late_method_key("S5", second) not in failed
    assert "late_game_wait_reason" not in ledger
    for unsafe in ({"overworld_search_hostiles": [{"name": "phantom"}]}, {"on_fire": True},
                   {"executor": {"safety_active": True}}, {"shelter": {"inside": True, "sealed": True}}):
        assert prepare_late_action(hunt, 2, {**state, **unsafe}, ledger)[0] is None

    failed[late_method_key("S5", second)] = 1
    third, _ = prepare_late_action(hunt, 2, state, ledger)
    assert third and third.tool == "explore_mining_site" and third.arguments["connected_route"]
    assert prepare_late_action(hunt, 2, {**state, "day": 6}, ledger)[0].verify["camp_day"] == 6


def test_s5_burning_delays_combat_until_a_fresh_world_observation_clears_it():
    world = {"dimension": "the_nether", "health": 16.53, "food": 20, "on_fire": True}
    ledger = {"stage": "S5"}
    combat = StepSpec("收棒", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})
    assert prepare_late_action(combat, 8, world, ledger) == (None, None)
    assert "燃烧" in ledger["late_game_wait_reason"]
    world["on_fire"] = False
    assert prepare_late_action(combat, 8, world, ledger) == (combat, 8)
    assert "late_game_wait_reason" not in ledger


def test_s6_material_hunt_keys_keep_separate_area_budgets():
    hunt = StepSpec("找线", "hunt_material", {"item": "string"}, {"type": "inventory"})
    assert late_method_key("S6", hunt, {"x": -35, "z": 130}) == "s6:hunt_material:string:area:-1:2"
    assert late_method_key("S6", hunt, {"x": -87, "z": 171}) == "s6:hunt_material:string:area:-2:2"
    assert late_method_key("S6", hunt, {"x": -76, "z": 248}) == "s6:hunt_material:string:area:-2:3"


def test_s5_feather_hunt_budget_distinguishes_the_two_observed_banks():
    hunt = StepSpec("找鸡", "hunt_material", {"item": "feather"}, {"type": "inventory"})
    assert late_method_key("S5", hunt, {"x": -60.5, "z": 23.48}) == "s5:hunt_material:feather:cell:-2:0"
    assert late_method_key("S5", hunt, {"x": -2.48, "z": 62.34}) == "s5:hunt_material:feather:cell:-1:1"


def test_s5_material_search_continues_a_verified_search_into_new_ground():
    hunt = StepSpec("找鸡", "hunt_material", {"item": "feather"}, {"type": "inventory"})
    end = {"x": 50, "y": 66, "z": 0}
    ledger = {"stage": "S5", "action_history": [{
        "tool": "hunt_material", "arguments": {"item": "feather"}, "status": "partial", "receipt_confirmed": True,
        "baseline_position": {"x": 1, "y": 64, "z": 0}, "session_id": "old", "revision": 3,
        "result_data": {"observation": {"position": end, "session_id": "old", "revision": 4}},
    }]}
    state = world()
    state.update(position=end, surface_access={"sky_light": 15})

    retry, _ = prepare_late_action(hunt, None, state, ledger)
    assert retry.arguments == {"item": "feather", "search_heading": 0}
    state["position"] = {"x": 1, "y": 64, "z": 0}
    assert prepare_late_action(hunt, None, state, ledger)[0] == hunt


def test_s5_retries_flint_at_the_observed_surface_exit_after_a_failed_gravel_site():
    flint = StepSpec("挖燧石", "collect_flint", {"count": 1, "range": 64}, {"type": "inventory"})
    state = world(gravel=0, diamond_pickaxe=1)
    state.update(is_day=True, position={"x": -10.3, "y": 61, "z": 89}, overworld_mining_hostiles=[],
                 surface_access={"sky_light": 0, "exit": {"x": -11, "y": 78, "z": 88}})
    ledger = {"stage": "S5", "action_history": [{
        "tool": "collect_flint", "status": "partial", "receipt_confirmed": True,
        "revision": 7, "session_id": "old-session", "result_detail": "已挖 0 块砂砾，只获得 0 个燧石，还差 1 个",
        "result_data": {"observation": {"position": state["position"], "revision": 8, "session_id": "old-session"}},
    }]}
    step, _ = prepare_late_action(flint, 1, state, ledger)
    assert step.tool == "goto" and step.arguments == {**state["surface_access"]["exit"], "exact_surface": True}
    previous_key = late_method_key("S5", flint, state["position"])
    state["inventory"]["gravel"] = 8
    state["is_day"] = False
    assert prepare_late_action(flint, 1, state, ledger) == (None, None)
    state["is_day"] = True
    assert prepare_late_action(flint, 1, state, ledger)[0].tool == "goto"
    state.update(position={"x": -11, "y": 78, "z": 88}, surface_access={"sky_light": 15, "connected_land": True})
    assert prepare_late_action(flint, 1, state, ledger) == (flint, 1)
    assert late_method_key("S5", flint, state["position"]) != previous_key


def test_s5_flint_reaches_for_an_observed_crossing_after_an_empty_dry_relocation():
    flint = StepSpec("找燧石", "collect_flint", {"count": 1}, {"type": "inventory", "items": {"flint": 1}})
    feet = {"x": 102.30482696036462, "y": 61, "z": 27.53693976861544}
    state = world(iron_pickaxe=1, cobblestone=65)
    state.update(
        ready=True, alive=True, position=feet, revision=362, session_id="natural-run",
        is_day=True, health=20, food=19, overworld_mining_hostiles=[],
        surface_access={"sky_light": 15, "exit": None, "dry_footing": True},
    )
    row = {
        "tool": "explore_mining_site", "status": "blocked", "receipt_confirmed": True,
        "session_id": "natural-run", "revision": 359,
        "arguments": {"min_distance": 20, "surface_route": True, "connected_route": True},
        "expected_condition": {"type": "late_material_relocation", "item": "flint", "min_distance": 20},
        "result_data": {
            "relocation": {"origin": feet, "attempted_positions": [], "dry_ground_extent": 1.1957437606680752},
            "observation": deepcopy(state),
        },
    }
    ledger = {"stage": "S5", "action_history": [row]}
    crossing, index = prepare_late_action(flint, 1, state, ledger)
    assert (crossing.tool, index) == ("explore_mining_site", None)
    assert crossing.arguments["search_surface_bank"] is True
    assert crossing.verify["min_distance"] == 8
    assert late_method_key("S5", crossing).startswith("s5:flint_surface:crossing")

    # 准入拒绝不能耗掉渡水尝试。
    attempted = deepcopy(row)
    attempted.update(arguments=crossing.arguments, expected_condition=crossing.verify, status="rejected_before_start")
    ledger["action_history"].append(attempted)
    assert prepare_late_action(flint, 1, state, ledger)[0] == crossing

    # 确实找不到可见对岸后，改查实际可挖、可支撑的上行路线。
    attempted["status"] = "blocked"
    ascent, _ = prepare_late_action(flint, 1, state, ledger)
    assert ascent.tool == "strip_mine" and ascent.arguments == {"rise": 1, "fill_gaps": True, "prefer_connected_surface": True}
    assert ascent.verify["type"] == "min_height" and ascent.verify["y"] == 62

    # 两条物理方法都证实未位移，保留目标并等待新地形。
    ledger["action_history"].append({
        **attempted, "tool": "strip_mine", "arguments": ascent.arguments, "expected_condition": ascent.verify,
        "baseline_position": feet,
        "result_data": {"reason": "no_safe_ascent", "observation": deepcopy(state)},
    })
    assert prepare_late_action(flint, 1, state, ledger) == (None, None)
    assert "上行" in ledger["late_game_wait_reason"]

    # 真实地形接通后可以正常采集，旧失败不永久封锁。
    state["surface_access"]["connected_land"] = True
    next_step, _ = prepare_late_action(flint, 1, state, ledger)
    assert next_step.tool == "collect_flint"
    assert "late_game_wait_reason" not in ledger


def test_s5_follows_its_ascent_until_it_observes_a_new_gravel_worksite():
    flint = StepSpec("采燧石", "collect_flint", {"count": 1}, {"type": "inventory", "items": {"flint": 1}})
    state = world(gravel=3)
    state.update(position={"x": 92.7, "y": -8, "z": 38.5}, surface_access={"sky_light": 0},
                 shelter={"position": {"x": 10, "y": 68, "z": 128}, "size": 4}, overworld_mining_hostiles=[])
    state["revision"] = 346
    failure = {"tool": flint.tool, "receipt_confirmed": True, "status": "partial",
               "session_id": state["session_id"], "revision": 342, "expected_condition": flint.verify,
               "result_data": {"reason": "gravel_no_dry_worksite", "gravel_search": {"broken": 0},
                               "observation": deepcopy(state)}}
    ledger = {"stage": "S5", "action_history": [failure]}
    state["resource_sites"] = {"gravel_worksite": None}
    for x, y, z in [(89.5, -2, 42.5), (82.5, 13.2, 51.5), (68.5, 39.2, 69.5)]:
        state.update(position={"x": x, "y": y, "z": z}, revision=state["revision"] + 1)
        move, cursor = prepare_late_action(flint, 2, state, ledger)
        assert move.tool == "goto" and move.arguments["y"] > y and cursor is None
    # 相同的高度网格内，新看到的手边石架可以立即使用。
    site = {"x": 69, "y": 40, "z": 69, "kind": "shelf"}
    state["resource_sites"]["gravel_worksite"] = site
    action, cursor = prepare_late_action(flint, 2, state, ledger)
    assert action.tool == "collect_flint" and cursor == 2 and action.verify["gravel_worksite"] == site
    key = late_method_key("S5", action, state["position"])
    rejected = deepcopy(failure)
    rejected.update(method_key=key, revision=state["revision"] - 1)
    rejected["result_data"]["observation"] = deepcopy(state)
    ledger["action_history"].append(rejected)
    assert prepare_late_action(flint, 2, state, ledger)[0].tool == "goto"
    rejected["result_data"]["observation"]["resource_sites"]["gravel_worksite"] = None
    state["revision"] += 1
    reopened, cursor = prepare_late_action(flint, 2, state, ledger)
    assert cursor == 2 and late_method_key("S5", reopened, state["position"]) == key
    site["x"] -= 2
    new_action, cursor = prepare_late_action(flint, 2, state, ledger)
    assert cursor == 2 and late_method_key("S5", new_action, state["position"]) != key
    # 桥接已经复核过空手位时，在连通地表也要继续换地，而非再派同一个采集。
    state.update(surface_access={"sky_light": 15, "connected_land": True},
                 resource_sites={"gravel_worksite": None})
    relocation, cursor = prepare_late_action(flint, 2, state, ledger)
    assert relocation.tool == "explore_mining_site" and cursor is None
    assert relocation.arguments["avoid_positions"][0] == state["position"]
    state["session_id"] = "another-world"
    assert prepare_late_action(flint, 2, state, ledger) == (flint, 2)


def test_s5_flint_surface_route_rechecks_ascent_and_searches_another_dry_bank(tmp_path):
    state = world(iron_ingot=1, diamond_pickaxe=1, cooked_mutton=3)
    state.update(is_day=False, revision=8, position={"x": 82.62, "y": 1, "z": 84.5},
                 overworld_mining_hostiles=[], surface_access={"sky_light": 0, "covered_footing": True})
    state["executor"]["safety_handoff_pending"] = False
    task_store = TaskStore(tmp_path / "gravel.db")
    task_store.initialize()
    try:
        supervisor = GoalSupervisor(GOALS["S5"], task_store, None, lambda: state)
        supervisor.task_id = task_store.create_task("准备燧石", "S5").id
        supervisor.state = supervisor._new_state()
        supervisor.state["budget"].update(mode="adaptive", policy_version=2)
        initialize_monitor(supervisor.state)
        monitor = supervisor.state["autonomy"]
        monitor.update(phase="SUSPENDED", review_reason="STAGNATION", escalations=2)

        ascent, key = supervisor._flint_surface_before_review(state, monitor)
        assert ascent.tool == "strip_mine" and ascent.arguments == {"rise": 6} and ascent.verify["y"] == 7
        hard = monitor["hard_deadline_at"]
        monitor["hard_deadline_at"] = 1
        assert supervisor._flint_surface_before_review(state, monitor) is None
        monitor["hard_deadline_at"] = hard
        state["on_fire"] = True
        assert supervisor._flint_surface_before_review(state, monitor) is None
        state.pop("on_fire")
        state["overworld_mining_hostiles"] = [{"name": "creeper"}]
        assert supervisor._flint_surface_before_review(state, monitor) is None
        state["overworld_mining_hostiles"] = []
        old = state["position"]
        state.update(position={"x": 82.5, "y": 7, "z": 90.5}, revision=9)
        receipt = {"observation": deepcopy(state)}
        pending = {"tool": "strip_mine", "action_id": "verified-ascent", "status": "succeeded", "receipt_confirmed": True,
                   "expected_condition": ascent.verify, "session_id": state["session_id"], "revision": 8,
                   "baseline_position": old, "result_data": receipt}
        assert supervisor._verify_pending_method_condition(ascent.verify, state, pending, "succeeded", receipt)[0]
        wet = {**state, "surface_access": {"in_water": True}}
        assert not supervisor._verify_pending_method_condition(ascent.verify, wet, pending, "succeeded", {"observation": wet})[0]
        supervisor._advance_after_success(pending, receipt)
        history = supervisor.state["action_history"]
        assert history[-1]["action_id"] == "verified-ascent"
        next_ascent, _ = supervisor._flint_surface_before_review(state, monitor)
        assert next_ascent.verify["y"] == 13
        far_exit = {"x": 83, "y": 24, "z": 90}
        state["surface_access"]["exit"] = far_exit
        assert supervisor._flint_surface_before_review(state, monitor)[0].tool == "strip_mine"
        exit_pos = {"x": 86, "y": 14, "z": 91}
        state["surface_access"]["exit"] = exit_pos
        exit_step, _ = supervisor._flint_surface_before_review(state, monitor)
        assert exit_step.tool == "goto" and exit_step.arguments == {**exit_pos, "dry_only": True}
        state.update(position=exit_pos, revision=10, surface_access={"sky_light": 13, "connected_land": True})
        collect, _ = supervisor._flint_surface_before_review(state, monitor)
        assert collect.tool == "collect_flint" and collect.arguments["riverbank_only"] is True
        assert collect.verify["items"] == {"flint": 1}
        history.append({"action_id": "empty-bank", "tool": "collect_flint", "status": "partial", "receipt_confirmed": True,
                        "expected_condition": collect.verify, "session_id": state["session_id"], "revision": 9,
                        "result_data": {"reason": "gravel_no_reachable_bank", "observation": deepcopy(state)}})
        walk, _ = supervisor._flint_surface_before_review(state, monitor)
        assert walk.tool == "explore_mining_site" and walk.arguments["avoid_positions"] == [exit_pos]
        assert walk.arguments["connected_route"] and walk.arguments["surface_route"] and walk.arguments["prefer_riverbank"]
        assert monitor["escalations"] == 2 and monitor["hard_deadline_at"] == hard
    finally:
        task_store.close()


@pytest.mark.asyncio
async def test_s5_false_exit_arrival_replans_to_stairs_after_one_receipt(tmp_path):
    feet = {"x": 126.33, "y": 55, "z": 93.5}
    exit_pos = {"x": 126, "y": 61, "z": 93}
    state = world(iron_ingot=1, diamond_pickaxe=1, cooked_mutton=3)
    state.update(position=feet, overworld_mining_hostiles=[],
                 surface_access={"sky_light": 0, "covered_footing": True, "exit": exit_pos})
    state["executor"]["safety_handoff_pending"] = False
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    calls = []

    async def dispatch(tool, args, timeout_s, *, action_id, **kwargs):
        calls.append(tool)
        state["revision"] += 1
        return ActionResult(action_id, True, status="succeeded", detail="水平接近，垂直目标未到达",
                            data={"observation": deepcopy(state)})

    try:
        task = store.create_task("沿旧矿道补砂砾", "S5")
        supervisor = GoalSupervisor(GOALS["S5"], store, dispatch, lambda: state)
        supervisor.task_id = task.id
        supervisor.state = supervisor._new_state()
        supervisor.state["budget"].update(mode="adaptive", policy_version=2)
        initialize_monitor(supervisor.state)
        monitor = supervisor.state["autonomy"]
        monitor.update(phase="SUSPENDED", review_reason="STAGNATION", escalations=2)
        direct, key = supervisor._flint_surface_before_review(state, monitor)
        assert direct.tool == "goto"
        assert await supervisor._execute_step(direct, key, None) == "retry"
        record = store.load_goal_state(task.id)["action_history"][-1]
        assert record["receipt_confirmed"] is True and record["status"] == "failed" and record["reported_status"] == "succeeded"
        assert record["result_data"]["observation"]["position"] == feet
        stairs, _ = supervisor._flint_surface_before_review(state, monitor)
        assert calls == ["goto"] and stairs.tool == "strip_mine" and stairs.verify["y"] == 61
        assert supervisor.state["counters"]["method_failures"][key] == 1
        other = {**state, "position": exit_pos, "session_id": "different", "surface_access": {"sky_light": 15, "dry_footing": True}}
        assert not supervisor._verify_pending_method_condition(direct.verify, other, record, "succeeded", {"observation": other})[0]
    finally:
        store.close()


def test_s5_local_material_search_failures_choose_a_connected_surface_relocation():
    hunt = StepSpec("找鸡", "hunt_material", {"item": "feather"}, {"type": "inventory"})
    state = world()
    state.update(position={"x": 25, "y": 100, "z": 209}, overworld_mining_hostiles=[],
                 surface_access={"sky_light": 15, "connected_land": True})
    ledger = {"stage": "S5", "action_history": [
        {"tool": "hunt_material", "arguments": {"item": "feather"}, "status": "partial", "receipt_confirmed": True,
         "action_id": str(i), "session_id": "same", "revision": i,
         "result_data": {"observation": {"position": {"x": 20 + i, "y": 100, "z": 210},
                                         "session_id": "same", "revision": i + 1}}}
        for i in (1, 3)
    ]}
    move, index = prepare_late_action(hunt, None, state, ledger)
    assert (move.tool, index) == ("explore_mining_site", None)
    assert move.arguments["surface_route"]
    assert len(move.arguments["avoid_positions"]) == 1
    assert move.verify["min_distance"] == 20
    state["position"] = {"x": 45, "y": 100, "z": 209}
    assert prepare_late_action(hunt, None, state, ledger)[0].tool == "hunt_material"
    state["position"] = {"x": 25, "y": 100, "z": 209}
    ledger["late_material_relocation_after"] = {"feather": "3"}
    assert prepare_late_action(hunt, None, state, ledger)[0].tool == "hunt_material"
    ledger.pop("late_material_relocation_after")
    for x in (10, 38, 51):
        old = deepcopy(ledger["action_history"][0])
        old["result_data"]["observation"]["position"]["x"] = x
        ledger["action_history"].insert(0, old)
    move, _ = prepare_late_action(hunt, None, state, ledger)
    assert move.arguments["search_surface_bank"] is True
    assert move.verify["min_distance"] == 32
    state["surface_access"] = {"sky_light": 15, "dry_footing": True}
    move, _ = prepare_late_action(hunt, None, state, ledger)
    assert move.arguments["search_surface_bank"] is True
    ledger["action_history"].append({
        "tool": "explore_mining_site", "status": "blocked", "receipt_confirmed": True,
        "session_id": "same", "revision": 5, "expected_condition": move.verify,
        "result_data": {"observation": {"position": state["position"], "session_id": "same", "revision": 6},
                        "relocation": {"min_distance": 32, "dry_ground_extent": 0}},
    })
    recovery, _ = prepare_late_action(hunt, None, state, ledger)
    assert recovery.arguments["min_distance"] == 8
    assert late_method_key("S5", recovery).endswith(":shore")


def test_s5_returns_to_scouting_when_no_blaze_was_reachable(tmp_path):
    state = world("the_nether", blaze_rod=1)
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    supervisor.state = {"method_index": 8}
    assert choose_s5_action(state, supervisor.state)[0].tool == "collect_blaze_rods"
    receipt = {"tool": "collect_blaze_rods", "status": "partial", "receipt_confirmed": True,
               "result_data": {"blaze_evidence": [], "patrol": {"attempted": 0}, "missing": 11}}
    assert supervisor._late_action_recovery(receipt, state) == "fortress_approach_required"
    assert choose_s5_action(state, supervisor.state)[0].tool == "raid_fortress"
    supervisor._advance_after_success({"tool": "raid_fortress"}, {})
    assert choose_s5_action(state, supervisor.state)[0].tool == "collect_blaze_rods"


def test_s5_cooks_existing_food_in_safe_nether_and_collects_rods_in_batches():
    state = world("the_nether", porkchop=3, coal=12, furnace=1, blaze_rod=9)
    state["nether_mining_hostiles"] = []
    ledger = {"method_index": 8}
    cook, _ = choose_s5_action(state, ledger)
    assert cook.tool == "smelt_batch" and cook.verify["items"] == {"cooked_porkchop": 3}
    state["inventory"].update(porkchop=0, cooked_porkchop=3)
    collect, _ = choose_s5_action(state, ledger)
    assert collect.arguments["count"] == 11 and collect.verify["items"] == {"blaze_rod": 11}
    assert late_method_key("S5", collect) == "s5:collect_blaze_rods:stock:11"
    assert late_method_key("S5", collect, {"x": 233.5, "z": 341.5}) == "s5:collect_blaze_rods:stock:11:area:7:10"
    assert late_method_key("S5", collect, {"x": 249.5, "z": 258.5}) == "s5:collect_blaze_rods:stock:11:area:7:8"


def test_s5_tops_up_at_observed_animals_and_cooks_beyond_existing_stock():
    state = world(iron_sword=1, shield=1, diamond_pickaxe=1, cobblestone=32, stick=2,
                  flint_and_steel=1, cooked_mutton=3, apple=1, furnace=1, coal=1)
    state.update(nearby_food_animal=True, overworld_mining_hostiles=[], surface_access={"connected_land": True},
                 resource_sites={"nether_portal": {"name": "nether_portal", **state["position"]}})
    ledger = {"stage": "S5", "method_index": 6}
    hunt, _ = choose_s5_action(state, ledger)
    assert hunt.tool == "hunt_animal" and hunt.arguments["nearby_only"] and hunt.arguments["count"] == 3
    ledger["counters"] = {"method_failures": {late_method_key("S5", hunt, state["position"]): 1}}
    assert choose_s5_action(state, ledger)[0].tool == "nether_travel"
    state["inventory"]["mutton"] = 3
    cook, _ = choose_s5_action(state, ledger)
    assert cook.tool == "smelt_batch" and cook.arguments["count"] == 3
    assert cook.verify["items"] == {"cooked_mutton": 6}


def test_s5_exhausted_required_food_search_changes_location():
    state = world(cooked_mutton=1)
    state.update(overworld_mining_hostiles=[], surface_access={"connected_land": True})
    receipt = {"tool": "hunt_animal", "status": "failed", "receipt_confirmed": True,
               "session_id": state["session_id"], "revision": state["revision"] - 1,
               "result_data": {"observation": state}}
    ledger = {"stage": "S5", "method_index": 6, "s5_returned_for_food": True,
              "action_history": [receipt, receipt]}
    hunt, _ = choose_s5_action(state, ledger)
    assert hunt.tool == "hunt_animal"
    relocation, _ = prepare_late_action(hunt, None, state, ledger)
    assert relocation.tool == "explore_mining_site"
    assert relocation.verify["item"] == "food"
    assert relocation.arguments["avoid_positions"] == [state["position"]]


def test_s5_no_food_and_hungry_during_blaze_encounter_commits_to_resupply():
    state = world("the_nether", iron_sword=1, shield=1, stone_pickaxe=1, cobblestone=32)
    state.update(health=13.27, food=17, nether_mining_hostiles=[{"name": "blaze", "distance": 7.1}])
    transition = {"source": {"dimension": "overworld", "position": state["position"], "observed": "nether_portal_block"},
                  "target": {"dimension": "the_nether", "position": state["position"], "observed": "arrival_checkpoint"}}
    ledger = {"stage": "S5", "method_index": 8, "s5_portal_checkpoint": {"transition": transition}}
    exit_step, index = choose_s5_action(state, ledger)
    assert exit_step.tool == "nether_travel" and exit_step.arguments["mode"] == "exit" and index == 10
    assert ledger["s5_supply_retreat_pending"] and ledger["s5_returned_for_food"]
    state.update(health=20, food=18, nether_mining_hostiles=[])
    assert choose_s5_action(state, ledger) == (exit_step, 10)
    state["dimension"] = "overworld"
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"
    assert "s5_supply_retreat_pending" not in ledger


def test_s5_replaces_broken_pick_after_finding_fortress():
    state = world("the_nether", blaze_rod=1, crafting_table=1, stick=1, oak_planks=2, cobblestone=16)
    ledger = {"method_index": 8}
    sticks, _ = choose_s5_action(state, ledger)
    assert sticks.tool == "craft" and sticks.arguments["item"] == "stick"
    state["inventory"]["stick"] = 5
    pick, _ = choose_s5_action(state, ledger)
    assert pick.tool == "craft" and pick.arguments["item"] == "stone_pickaxe"
    state["inventory"]["stone_pickaxe"] = 1
    assert choose_s5_action(state, ledger)[0].tool == "collect_blaze_rods"


def test_s5_restocks_for_a_broken_pick_before_reentering_the_nether():
    inventory = {"diamond": 3, "crafting_table": 1, "oak_planks": 1, "cooked_beef": 8}
    state = world("the_nether", **inventory)
    state["resource_sites"] = {}
    transition = {
        "source": {"dimension": "minecraft:overworld", "position": {"x": 3, "y": 64, "z": 2},
                   "observed": "nether_portal_block"},
        "target": {"dimension": "minecraft:the_nether", "position": {"x": 0, "y": 64, "z": 0},
                   "observed": "arrival_checkpoint"},
    }
    ledger = {"method_index": 7, "s5_portal_checkpoint": {"transition": transition}}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "nether_travel" and step.arguments["mode"] == "exit"
    state.update(food=17, health=19, nether_mining_hostiles=[{"name": "magma_cube", "distance": 5.3}])
    assert choose_s5_action(state, ledger)[0].tool == "nether_travel"
    state.update(food=20, health=20, nether_mining_hostiles=[])
    state["dimension"] = "overworld"
    assert choose_s5_action(state, ledger)[0].arguments["block"] == "wood_log"
    state["inventory"]["stick"] = 2
    assert choose_s5_action(state, ledger)[0].arguments["item"] == "diamond_pickaxe"


def test_s5_can_gather_confirmed_nether_food_when_too_hungry_to_regenerate():
    state = world("the_nether", bowl=1, stone_pickaxe=1)
    ledger = {"stage": "S5", "method_index": 8}
    state.update(health=5, food=17, nether_mining_hostiles=[], resource_sites={"nether_food": {
        "red_mushroom": {"x": 22, "y": 70, "z": 16}, "brown_mushroom": {"x": 24, "y": 69, "z": 18},
    }})
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "mine_collect" and step.arguments["block"] == "red_mushroom"
    assert prepare_late_action(step, None, state, ledger)[0] == step
    state["inventory"].update(red_mushroom=1, brown_mushroom=1)
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "craft" and step.arguments["item"] == "mushroom_stew"


def test_s6_material_safety_waits_for_observation_or_relocates_for_hostiles():
    hunt = StepSpec("找线", "hunt_material", {"item": "string"}, {"type": "inventory"})
    observation = {"position": {"x": -55.64, "y": 72, "z": 215.5}, "session_id": "test", "revision": 10}
    state = {**observation, "revision": 11}
    result = {"observation": observation, "reason": "combat_safety_unobserved"}
    receipt = {"tool": "hunt_material", "status": "failed", "receipt_confirmed": True,
               "session_id": "test", "revision": 8, "result_data": result}
    ledger = {"stage": "S6", "action_history": [receipt]}
    assert prepare_late_action(hunt, 0, state, ledger) == (None, None)
    assert ledger["late_game_wait_reason"]

    result.update(reason="nearby_hostiles", hostiles=[{"name": "僵尸", "distance": 10.5}], radius=12)
    retreat, index = prepare_late_action(hunt, 0, state, ledger)
    assert retreat.tool == "explore_mining_site" and index is None
    assert retreat.arguments["avoid_positions"] == [observation["position"]]
    assert prepare_late_action(hunt, 0, {**state, "session_id": "new"}, ledger) == (hunt, 0)


def test_s5_continues_up_to_find_water_after_underground_collection_failed(tmp_path):
    state = world(bucket=1, diamond_pickaxe=1)
    position = {"x": 68.5, "y": 16, "z": 40.5}
    state.update(position=position, surface_access={"sky_light": 0, "exit": None})
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    supervisor.state = {"counters": {"method_failures": {"s5:obsidian_relocate:0": 9}}, "action_history": [
        {"tool": "collect_obsidian", "status": "blocked", "receipt_confirmed": True,
         "result_detail": "没有装到水：没有可安全接触取水的干燥岸边",
         "terminal_observation": {"position": position}},
    ]}
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})
    for height in (16, 22, 28):
        state["position"] = {**position, "y": height}
        climb, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
        assert climb.tool == "strip_mine" and climb.verify["y"] == height + 6
        assert key == f"s5:water_surface:0:ascent:{height}"
    state.update(position={"x": 63.5, "y": 52, "z": -0.6}, surface_access={"sky_light": 5, "exit": None})
    climb, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert climb.tool == "strip_mine" and key == "s5:water_surface:0:ascent:52"
    exit_point = {**position, "x": 80, "y": 65}
    state["surface_access"]["exit"] = exit_point
    step, _ = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "goto" and step.arguments == exit_point
    state["surface_access"]["sky_light"] = 15
    assert supervisor._s5_obsidian_site(request, state, "s5:obsidian")[0] == request
    state.update(position=position, surface_access={"sky_light": 15})
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "explore_mining_site" and key == "s5:obsidian_relocate:0:surface_water"


def test_s5_changes_direction_after_water_ascent_and_dry_path_fail(tmp_path):
    position = {"x": 63.5, "y": 52, "z": 0.5}
    state = world(bucket=1, diamond_pickaxe=1, cobblestone=3)
    state.update(position=position, surface_access={"sky_light": 5}, revision=10)
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    climb = "s5:water_surface:0:ascent:52"
    supervisor.state = {"counters": {"method_failures": {climb: 1, climb + ":fill_gaps": 1, climb + ":dry_route": 1}},
                        "action_history": [
        {"tool": "collect_obsidian", "status": "blocked", "receipt_confirmed": True,
         "result_detail": "附近 64 格内没有已加载的静止水源", "terminal_observation": {"position": position}},
        {"tool": "strip_mine", "status": "failed", "method_key": climb, "receipt_confirmed": True,
         "session_id": state["session_id"], "revision": 2,
         "result_data": {"reason": "no_safe_ascent", "observation": state}},
    ]}
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.verify == {"type": "s5_shaft_displacement"} and step.arguments["direction"] == "north"
    assert step.arguments["keep_roof"] is True
    supervisor._mark_attempt(key)
    supervisor.state["action_history"].append({"tool": "strip_mine", "method_key": key, "status": "failed",
                                                "receipt_confirmed": True, "baseline_position": position})
    step, _ = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.arguments["direction"] == "east"
    step, _ = supervisor._s5_obsidian_site(request, {**state, "session_id": "reconnected"}, "s5:obsidian")
    assert step.arguments["direction"] == "east"
    next_state = {**state, "position": {**position, "z": -0.5}}
    for direction in ("north", "east"):
        step, key = supervisor._s5_obsidian_site(request, next_state, "s5:obsidian")
        assert step.arguments["direction"] == direction
        supervisor._mark_attempt(key)
    step, _ = supervisor._s5_obsidian_site(request, next_state, "s5:obsidian")
    assert step.arguments["direction"] == "west"
    for direction in ("west", "south"):
        step, key = supervisor._s5_obsidian_site(request, next_state, "s5:obsidian")
        assert step.arguments["direction"] == direction
        supervisor._mark_attempt(key)
    step, lower_key = supervisor._s5_obsidian_site(request, next_state, "s5:obsidian")
    assert step.tool == "safe_descend" and step.arguments == {"targetY": 51, "maxLayers": 1, "fill": False, "detour": False}
    lower_state = {**next_state, "position": {**next_state["position"], "y": 51}}
    supervisor._advance_after_success({"tool": "safe_descend", "method_key": lower_key,
                                       "session_id": state["session_id"], "revision": 9}, {"observation": lower_state})
    step, key = supervisor._s5_obsidian_site(request, lower_state, "s5:obsidian")
    assert step.arguments["keep_roof"] and ":under_roof:cell:63:51:-1:" in key
    end = {**position, "x": 71.5}
    receipt = {"arguments": {"keep_roof": True}, "method_key": key, "session_id": state["session_id"], "revision": 9}
    state["position"] = end
    supervisor._advance_after_success(receipt, {"observation": state})
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.arguments == {"rise": 6} and key == "s5:water_surface:0:71:52:0:ascent:52"


def test_s5_uses_safe_ascent_when_underground_relocation_found_no_candidates(tmp_path):
    position = {"x": -80.5, "y": 11, "z": 162.3}
    state = {"position": position, "health": 20, "food": 20, "is_day": True,
             "dimension": "overworld", "inventory": {"diamond_pickaxe": 1},
             "surface_access": {"sky_light": 0, "exit": None}, "session_id": "obsidian", "revision": 50}
    store = TaskStore(tmp_path / "tasks.db")
    supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: state)
    supervisor.state = {"s5_obsidian_avoid_positions": [position], "action_history": [
        {"tool": "explore_mining_site", "method_key": "s5:obsidian_relocate:0", "status": "blocked",
         "receipt_confirmed": True, "session_id": "obsidian", "revision": 40,
         "result_data": {"relocation": {"origin": position, "attempted_positions": []}, "observation": state}},
    ]}
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})

    climb, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")

    assert key == "s5:obsidian_relocate:0:ascent:11"
    assert climb.tool == "strip_mine" and climb.arguments["rise"] == 6 and climb.verify["y"] == 17

    night = {**state, "is_day": False, "overworld_mining_hostiles": []}
    wait, key = supervisor._s5_obsidian_site(request, night, "s5:obsidian")
    assert wait.tool == "wait_for_day" and wait.verify["type"] == "daylight"
    assert key == "s5:obsidian_relocate:0:ascent:11:daybreak"
    unsafe_night = {**night, "overworld_mining_hostiles": [{"name": "僵尸", "distance": 2}]}
    assert supervisor._s5_obsidian_site(request, unsafe_night, "s5:obsidian")[0].tool != "wait_for_day"
    store.close()


def test_s5_obsidian_retreats_after_a_confirmed_hostile_stop(tmp_path):
    state = world("overworld", diamond_pickaxe=1)
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    receipt = {"tool": "collect_obsidian", "status": "failed", "receipt_confirmed": True,
               "session_id": state["session_id"], "revision": state["revision"] - 1,
               "result_data": {"reason": "nearby_hostiles", "observation": state}}
    supervisor.state = {"action_history": [receipt]}
    first, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert first.tool == "explore_mining_site" and first.verify["type"] == "late_threat_relocation"
    assert first.arguments["covered_escape"] and first.arguments["connected_route"]
    assert first.arguments["avoid_positions"] == [state["position"]]
    supervisor._mark_attempt(key)
    second, covered_key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert covered_key == key + ":covered" and not second.arguments["connected_route"]
    assert supervisor._s5_obsidian_site(request, {**state, "session_id": "new"}, "s5:obsidian")[0] == request
    supervisor.state["action_history"].append({"status": "succeeded", "method_key": covered_key})
    assert supervisor._s5_obsidian_site(request, state, "s5:obsidian")[0] == request


def test_s5_can_search_loaded_lava_without_entering_a_roaming_threat_area(tmp_path):
    state = world(water_bucket=1, diamond_pickaxe=1)
    state.update(surface_access={"sky_light": 0}, overworld_mining_hostiles=[])
    request = StepSpec("找黑曜石", "collect_obsidian", {"count": 2}, {"type": "inventory"})
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    data = {"reason": "nearby_hostiles", "observation": state, "hostiles": [{"name": "骷髅", "distance": 9.2}]}
    supervisor.state = {"action_history": [
        {"tool": "collect_obsidian", "status": "failed", "receipt_confirmed": True,
         "session_id": state["session_id"], "revision": state["revision"] - 1, "result_data": data},
    ]}
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "collect_obsidian" and step.arguments["loaded_lava_only"] and ":loaded_lava:" in key
    state["overworld_mining_hostiles"] = [{"name": "骷髅", "distance": 7}]
    assert supervisor._s5_obsidian_site(request, state, "s5:obsidian")[0].tool == "explore_mining_site"


@pytest.mark.parametrize("method_key", ["s5:surface_exit:6:16:12", "s5:goto:default"])
def test_s5_relocates_after_confirmed_hostile_interrupt_on_surface_exit(method_key):
    position = {"x": 52.5, "y": 44, "z": 100.65}
    terminal = {"position": position, "dimension": "overworld", "session_id": "old", "revision": 21}
    receipt = {
        "tool": "goto", "method_key": method_key, "status": "preempted", "arguments": {**position, "y": 50},
        "receipt_confirmed": True, "session_id": "old", "revision": 20,
        "result_data": {
            "observation": terminal, "preempt_cause": "safety_priority",
            "safety_interruption": {"event": "hostile_nearby", "safety_action_id": "bridge-reflex", "position": position},
        },
    }
    food = StepSpec("进食", "eat_if_hungry", {"threshold": 18}, {"type": "food", "min": 18})
    hunt = StepSpec("补粮", "hunt_animal", {"count": 1}, {"type": "inventory_any"})
    ledger = {"stage": "S5", "action_history": [receipt]}
    state = {**terminal, "session_id": "after-reconnect", "health": 12,
             "overworld_mining_hostiles": [{"name": "苦力怕", "distance": 1.5}]}
    step, _ = prepare_late_action(food, None, state, ledger)
    assert step.tool == "explore_mining_site" and step.arguments["avoid_positions"] == [position]
    assert step.verify["type"] == "late_threat_relocation"
    assert prepare_late_action(hunt, None, state, ledger)[0] == step
    assert prepare_late_action(food, None, {**state, "overworld_mining_hostiles": []}, ledger) == (food, None)
    assert prepare_late_action(food, None, {**state, "health": 9}, ledger) == (food, None)


from voxkin.bridge.protocol import ActionResult


def test_s6_approaches_distant_frames_before_using_eyes():
    state = world()
    search = {"stronghold_search": {"phase": "frames_found", "scan": {"frames": [{"x": 15, "y": -6, "z": 2}]}}}
    step, index = choose_s6_action(state, search, set())
    assert index is None and step.tool == "goto"
    state["position"] = {"x": 11, "y": 64, "z": 2}
    step, index = choose_s6_action(state, search, set())
    assert index is None and step.tool == "safe_descend" and step.arguments["targetY"] == 58
    state["position"]["y"] = -3
    assert choose_s6_action(state, search, set())[0].tool == "activate_end_portal"


def world(dimension="overworld", **inventory):
    return {"dimension": dimension, "inventory": inventory, "food": 20, "health": 20,
            "alive": True, "ready": True, "session_id": "late", "revision": 1,
            "position": {"x": 0, "y": 64, "z": 0}, "is_day": True,
            "executor": {"safety_active": False, "active_action_id": None}}


def test_s5_respawn_rebuilds_from_current_inventory_keeps_fortress_cursor_and_budget():
    ledger = {"stage": "S5", "method_index": 8, "last_death_at_action": 4,
              "budget": {"max_actions": 240}, "counters": {"actions": 4}}
    state = world()
    state.update(overworld_mining_hostiles=[], resource_sites={"nether_portal": {"name": "nether_portal", "x": 0, "y": 64, "z": 0}})

    def expect(tool, item, **inventory):
        state["inventory"] = inventory
        step, index = choose_s5_action(state, ledger)
        assert index is None and step.tool == tool
        if item:
            assert (step.arguments.get("block") or step.arguments.get("item")) == item
        assert ledger["method_index"] == 8 and ledger["budget"] == {"max_actions": 240} and ledger["counters"] == {"actions": 4}
        return step

    expect("hunt_animal", None)
    expect("mine_collect", "wood_log", porkchop=3)
    expect("craft", "oak_planks", porkchop=3, oak_log=1)
    expect("craft", "crafting_table", porkchop=3, oak_planks=4)
    base = dict(porkchop=3, crafting_table=1, oak_planks=6, stick=4)
    expect("craft", "wooden_pickaxe", **base)
    expect("mine_collect", "stone", **base, wooden_pickaxe=1)
    expect("craft", "stone_pickaxe", **base, wooden_pickaxe=1, cobblestone=3)
    base.update(stone_pickaxe=1)
    assert expect("mine_collect", "iron_ore", **base).arguments["count"] == 3
    expect("mine_collect", "stone", **base, raw_iron=3)
    expect("craft", "furnace", **base, raw_iron=3, cobblestone=8)
    assert expect("smelt_batch", "raw_iron", **{**base, "porkchop": 0, "bread": 3}, raw_iron=3, coal=1, furnace=1).arguments["count"] == 3
    expect("craft", "iron_sword", **base, iron_ingot=3)
    expect("craft", "shield", **base, iron_ingot=1, iron_sword=1)
    state["inventory"] = dict(iron_sword=1, shield=1, diamond_pickaxe=1, stick=2, cooked_beef=8, cobblestone=32, flint_and_steel=1)
    step, index = choose_s5_action(state, ledger)
    assert (step.tool, index) == ("nether_travel", 6)
    assert "s5_rebuilding_field_gear" not in ledger


def old_s5_equipment_checkpoint():
    observed = world(diamond_pickaxe=1, iron_sword=1, shield=1)
    observed.update(session_id="before-respawn", revision=62)
    return {
        "stage": "S5", "method_index": 0, "counters": {"actions": 16, "method_failures": {}},
        "budget": {"mode": "adaptive", "hard_actions": 384},
        "action_history": [{"action_id": "46db33442c5b", "tool": "strip_mine", "status": "succeeded",
                            "receipt_confirmed": True, "session_id": "before-respawn", "revision": 56,
                            "result_data": {"observation": observed}}],
    }


def test_s5_old_checkpoint_rebuilds_lost_tools_before_hunting_at_safe_dry_daylight():
    ledger = old_s5_equipment_checkpoint()
    original = deepcopy(ledger)
    state = world(string=1)
    state.update(revision=22, food=17, health=19, time=4000, overworld_mining_hostiles=[],
                 surface_access={"dry_footing": True, "connected_land": True, "sky_light": 15})
    step, index = choose_s5_action(state, ledger)
    assert index is None and step.tool == "mine_collect"
    assert step.arguments == {"block": "wood_log", "count": 1, "range": 8, "surface_wood": True, "within_reach": True}
    assert prepare_late_action(step, index, state, ledger) == (step, index)
    assert ledger == {**original, "s5_rebuilding_field_gear": True}

    ledger["counters"]["method_failures"][late_method_key("S5", step, state["position"])] = 1
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"
    state["inventory"] = {"oak_log": 1}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "craft" and step.arguments["item"] == "oak_planks"
    state["inventory"] = {"crafting_table": 1, "oak_planks": 3, "stick": 2}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "craft" and step.arguments["item"] == "wooden_pickaxe"
    state["inventory"] = {"wooden_pickaxe": 1}
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"


@pytest.mark.asyncio
async def test_s5_legacy_checkpoint_local_wood_failure_returns_to_food_through_supervisor(tmp_path):
    ledger = old_s5_equipment_checkpoint()
    state = world()
    state.update(revision=22, time=4000, overworld_mining_hostiles=[],
                 surface_access={"dry_footing": True, "connected_land": True, "sky_light": 15})
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("补回 S5 装备", "S5", initial_goal_state=ledger)
    actions = []

    async def dispatch(tool, args, timeout_s, *, action_id, **kwargs):
        actions.append((tool, args))
        state["revision"] += 1
        if tool == "mine_collect":
            return ActionResult(action_id, False, detail="手边没有可采原木", status="blocked",
                                data={"reason": "resource_not_found", "observation": dict(state)})
        return ActionResult(action_id, False, detail="Bridge 断开", status="disconnected")

    try:
        result = await GoalSupervisor(GOALS["S5"], store, dispatch, lambda: state).run(task.id, resume=True)
        assert result["status"] == "disconnected"
        assert [tool for tool, _ in actions] == ["mine_collect", "hunt_animal"]
        assert actions[0][1]["within_reach"] is True and actions[0][1]["range"] == 8
        persisted = store.load_goal_state(task.id)
        assert persisted["s5_rebuilding_field_gear"] is True
        assert "last_death_at_action" not in persisted and "pending_respawn" not in persisted
        assert persisted["counters"]["method_failures"]["s5:mine_collect:wood_log"] == 1
        assert not any(event["kind"] == "player_death" for event in store.events(task.id))
    finally:
        store.close()


@pytest.mark.parametrize("missing_proof", ["no_receipt", "same_session", "old_revision", "no_shield", "unready",
                                           "armed", "observed_portal", "portal_material"])
def test_s5_old_checkpoint_only_adopts_rebuild_with_confirmed_lost_loadout(missing_proof):
    ledger = old_s5_equipment_checkpoint()
    state = world()
    old = ledger["action_history"][0]
    observed = old["result_data"]["observation"]
    if missing_proof == "no_receipt":
        old["receipt_confirmed"] = False
    elif missing_proof == "same_session":
        state["session_id"] = old["session_id"]
    elif missing_proof == "old_revision":
        observed["revision"] = old["revision"]
    elif missing_proof == "no_shield":
        observed["inventory"].pop("shield")
    elif missing_proof == "unready":
        state["ready"] = False
    elif missing_proof == "armed":
        state["inventory"] = {"stone_sword": 1}
    elif missing_proof == "observed_portal":
        state["resource_sites"] = {"nether_portal": {"name": "nether_portal", "x": 0, "y": 64, "z": 1}}
    elif missing_proof == "portal_material":
        state["inventory"] = {"obsidian": 10}
    choose_s5_action(state, ledger)
    assert "s5_rebuilding_field_gear" not in ledger


@pytest.mark.parametrize("priority", ["eat", "low_food", "threat", "night", "handoff", "wet"])
def test_s5_old_checkpoint_keeps_survival_ahead_of_tool_bootstrap(priority):
    ledger = old_s5_equipment_checkpoint()
    state = world()
    state.update(overworld_mining_hostiles=[], surface_access={"dry_footing": True, "sky_light": 15})
    if priority == "eat":
        state.update(food=17, inventory={"cooked_beef": 1})
    elif priority == "low_food":
        state["food"] = 12
    elif priority == "threat":
        state["overworld_mining_hostiles"] = [{"name": "skeleton", "distance": 6}]
    elif priority == "night":
        state["is_day"] = False
    elif priority == "handoff":
        state["executor"]["safety_handoff_pending"] = True
    elif priority == "wet":
        state["surface_access"]["in_water"] = True
    step, index = choose_s5_action(state, ledger)
    assert ledger["s5_rebuilding_field_gear"] is True
    assert step.tool == ("eat_if_hungry" if priority == "eat" else "hunt_animal")
    if priority == "night":
        assert prepare_late_action(step, index, state, ledger) == (None, None)


def test_s5_recovers_visible_gear_only_at_a_safe_site_and_reuses_better_tools():
    state = world(porkchop=3, diamond_pickaxe=1, crafting_table=1, oak_planks=6, iron_ingot=1)
    state.update(resource_sites={"gear_drops": ["diamond_sword", "shield"]}, overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "method_index": 8, "last_death_at_action": 0}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "pickup_items" and step.arguments["item"] == "diamond_sword"
    state["overworld_mining_hostiles"] = [{"name": "skeleton", "distance": 6}]
    step, _ = choose_s5_action(state, ledger)
    assert step.tool != "pickup_items"
    state.update(overworld_mining_hostiles=[], off_hand="shield")
    state["resource_sites"] = {}
    assert choose_s5_action(state, ledger)[0].arguments == {"block": "iron_ore", "count": 1, "range": 64}


def test_s5_legacy_nether_cursor_recovers_bare_player_without_restarting_equipped_archer():
    resumed = {"method_index": 8}
    state = world(porkchop=3)
    state.update(resource_sites={}, overworld_mining_hostiles=[])
    assert choose_s5_action(state, resumed)[0].arguments["block"] == "wood_log"
    state["inventory"].update(crafting_table=1, stick=2, oak_planks=3)
    assert choose_s5_action(state, resumed)[0].arguments["item"] == "wooden_pickaxe"
    archer = world(bow=1, arrow=32, stick=2, cooked_beef=8)
    archer.update(resource_sites={}, overworld_mining_hostiles=[])
    assert choose_s5_action(archer, {"method_index": 8})[0].tool == "nether_travel"

def test_s6_reconciles_interrupted_insertion_from_the_same_complete_ring(tmp_path):
    state = world(ender_eye=3)
    room = [{"x": x, "y": -6, "z": z, "filled": True} for x in range(5) for z in range(5)
            if (x in (0, 4)) != (z in (0, 4))]
    for frame in room[-3:]:
        frame["filled"] = False
    state["end_portal_room"] = {"frames": room}
    supervisor = GoalSupervisor(GOALS["S6"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    supervisor.state = {"stronghold_search": {"phase": "frames_found", "scan": {"frames": room[:1]}}}
    receipt = {"tool": "activate_end_portal", "status": "preempted", "receipt_confirmed": True}
    assert supervisor._portal_insertion_reconciled(receipt, state)
    state["inventory"]["ender_eye"] = 2
    assert not supervisor._portal_insertion_reconciled(receipt, state)
    state["inventory"]["ender_eye"] = 3
    state["end_portal_room"]["frames"] = room[:11]
    assert not supervisor._portal_insertion_reconciled(receipt, state)


def test_s5_in_nether_does_not_repeat_overworld_preparation():
    step, index = choose_s5_action(world("the_nether", cooked_beef=4), {})
    assert (step.tool, index) == ("raid_fortress", 7)
    assert step.effect_class == "replan" and step.arguments["scout_only"]
    assert step.verify == {"type": "result_event", "event": "fortress_route_found"}
    step, index = choose_s5_action(world("the_nether", blaze_rod=12, cooked_beef=4), {})
    assert (step.tool, index) == ("hunt_enderman", 9)
    assert step.arguments["count"] == 2
    assert step.verify == {"type": "inventory", "items": {"ender_pearl": 2}}
    step, index = choose_s5_action(world("the_nether", blaze_rod=12, ender_pearl=23, cooked_beef=4), {})
    assert (step.tool, step.arguments["count"], index) == ("hunt_enderman", 24, 9)
    step, index = choose_s5_action(world("the_nether", blaze_rod=12, ender_pearl=24), {})
    assert (step.tool, step.arguments["mode"]) == ("nether_travel", "exit")


@pytest.mark.asyncio
async def test_fortress_scout_replans_from_the_chunk_reached_on_its_last_attempt(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S5", "S5")
    state = world("the_nether", cooked_beef=4)
    state["position"].update(x=37, z=2)
    departures = []

    async def dispatch(tool, args, timeout_s=0, **kwargs):
        assert tool == "raid_fortress" and args["scout_only"]
        departures.append(state["position"]["z"])
        state["position"]["z"] = -4
        state["revision"] += 1
        return ActionResult(kwargs["action_id"], False, status="blocked", detail="当前视野无堡垒",
                            data={"observation": deepcopy(state)})

    supervisor = GoalSupervisor(GOALS["S5"], store, dispatch, lambda: state)
    saved = supervisor._new_state()
    limit = supervisor.goal.budget.max_attempts_per_method
    saved["counters"]["method_failures"]["s5:raid_fortress:default:chunk:2:0"] = limit - 1
    store.save_goal_state(task.id, saved)
    result = await supervisor.run(task.id, resume=True)
    assert result["block_reason"] == "budget_method_attempts"
    assert departures == [2] + [-4] * limit
    store.close()


def test_s5_scout_reuses_failed_approaches_without_marking_their_targets_visited():
    state = world("the_nether", cooked_beef=4)
    miss = {"from": state["position"], "to": {"x": 24, "y": 64, "z": 0}}
    history = [{"tool": "raid_fortress", "receipt_confirmed": True, "terminal_observation": state,
                "result_data": {"fortress_evidence": {"route": {"walk_misses": [miss]}}}}]
    step, _ = choose_s5_action(state, {"action_history": history})
    assert step.arguments["walk_misses"] == [miss]
    assert step.arguments["surveyed"] == [{"x": 0, "y": 64, "z": 0}]
    checked_ground = {"origin": state["position"], "attempted_waypoints": 3, "terrain_exhausted": True}
    observed_limit = {**history[0], "result_data": {"fortress_evidence": {"route": checked_ground}}}
    step, _ = choose_s5_action(state, {"action_history": [*history, observed_limit]})
    assert "allow_branch_change" not in step.arguments
    step, _ = choose_s5_action(state, {"action_history": [*history, observed_limit, deepcopy(observed_limit)]})
    assert step.arguments["allow_branch_change"] is True


def test_s5_passes_each_visited_shelf_and_keeps_an_observed_empty_frontier_local():
    state = world("the_nether", cooked_beef=4)
    state["position"] = {"x": -25.4, "y": 90, "z": -62.5}
    high, low = ({"x": -18, "y": y, "z": -65} for y in (90, 82))
    origin = {"x": -31, "y": 90, "z": -63}
    route = {"origin": origin, "visited": [low, high], "attempted_waypoints": 2}
    row = {"tool": "raid_fortress", "receipt_confirmed": True, "terminal_observation": {**state, "position": origin},
           "result_data": {"fortress_evidence": {"route": route}}}
    empty = {**row, "result_data": {"fortress_evidence": {"route": {
        "origin": origin, "attempted_waypoints": 0, "terrain_exhausted": True}}}}
    history = {"action_history": [row, empty], "s5_fortress_footsteps": [{"x": -32, "y": 81, "z": -50}]}
    action, _ = choose_s5_action(state, history)
    assert high in action.arguments["surveyed"] and low in action.arguments["surveyed"]
    assert history["s5_fortress_footsteps"][0] in action.arguments["surveyed"]
    assert action.arguments["allow_branch_change"]
    state["position"] = {**origin, "y": 82}
    assert "allow_branch_change" not in choose_s5_action(state, history)[0].arguments
    state["position"] = {**origin, "x": 32}
    assert "allow_branch_change" not in choose_s5_action(state, history)[0].arguments


def test_s6_requires_live_dragon_evidence_to_resume_interrupted_combat(tmp_path):
    state = world("the_end", bow=1, arrow=63)
    supervisor = GoalSupervisor(GOALS["S6"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    receipt = {"tool": "fight_dragon", "status": "preempted", "receipt_confirmed": True}
    assert not supervisor._late_action_recovery(receipt, state)
    state["end_dragon"] = {"source": "dragon_boss_bar", "health_fraction": 1.0}
    assert supervisor._late_action_recovery(receipt, state) == "dragon_alive_after_safety"
    assert not supervisor._late_action_recovery({**receipt, "receipt_confirmed": False}, state)
    state["end_dragon"]["health_fraction"] = 0.0
    assert not supervisor._late_action_recovery(receipt, state)


def test_s6_failed_return_replans_only_after_recorded_kill_and_fresh_end_observation(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S6", stage="S6")
    state = {**world("the_end"), "session_id": "new-session"}
    supervisor = GoalSupervisor(GOALS["S6"], store, None, lambda: state)
    supervisor.task_id = task.id
    receipt = {"action_id": "return-1", "tool": "return_home", "status": "failed", "receipt_confirmed": True,
               "terminal_observation": {**state, "session_id": "old-session"}}
    assert not supervisor._late_action_recovery(receipt, state)
    store.log_event(task.id, "goal_event", {"event": "ender_dragon_killed"})
    assert not supervisor._late_action_recovery(receipt, {**state, "alive": False})
    assert supervisor._late_action_recovery(receipt, state) == "dragon_killed_return_still_in_end"
    assert not supervisor._late_action_recovery(receipt, state)
    store.close()


def test_s6_partial_crystal_receipt_requires_measured_progress_and_a_live_boss(tmp_path):
    state = world("the_end")
    state["end_dragon"] = {"source": "dragon_boss_bar", "health_fraction": 1.0}
    supervisor = GoalSupervisor(GOALS["S6"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    receipt = {"tool": "fight_dragon", "status": "partial", "receipt_confirmed": True,
               "result_data": {"crystal_progress": {"broken": 3, "remaining_visible": 7}}}
    assert supervisor._late_action_recovery(receipt, state) == "crystal_progress_observed"
    for invalid in ({"broken": 0, "remaining_visible": 7}, {"broken": True, "remaining_visible": 7},
                    {"broken": 3, "remaining_visible": 8}):
        assert not supervisor._late_action_recovery({**receipt, "result_data": {"crystal_progress": invalid}}, state)
    assert not supervisor._late_action_recovery(receipt, {**state, "dimension": "overworld"})


def test_s6_preemption_budget_only_credits_new_damage_in_the_same_end_session(tmp_path):
    before = {**world("the_end"), "end_dragon": {"health": 200}}
    after = {**before, "end_dragon": {"health": 192}}
    action = {"tool": "fight_dragon", "status": "preempted", "receipt_confirmed": True,
              "result_data": {"observation": after}}
    supervisor = GoalSupervisor(GOALS["S6"], TaskStore(tmp_path / "tasks.db"), None, lambda: after)
    supervisor.state = {"action_history": [action]}
    assert supervisor._record_dragon_damage(before)
    assert not supervisor._record_dragon_damage(before)
    after.update(session_id="another", end_dragon={"health": 160})
    assert not supervisor._record_dragon_damage(before)


def test_s6_timed_fight_replans_when_the_observed_dragon_is_still_damaged(tmp_path):
    state = {**world("the_end"), "end_dragon": {"position": {"x": 1, "y": 66, "z": 0}, "health": 91}}
    action = {"tool": "fight_dragon", "status": "partial", "receipt_confirmed": True,
              "result_data": {"dragon_progress": {"started_health": 120, "remaining_health": 91}}}
    supervisor = GoalSupervisor(GOALS["S6"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    assert supervisor._late_action_recovery(action, state) == "dragon_damage_observed"
    state["end_dragon"]["health"] = 120
    assert not supervisor._late_action_recovery(action, state)


def test_s5_uses_the_shaft_lip_and_reconsiders_routes_from_the_surface(tmp_path):
    state = world(water_bucket=1, diamond_pickaxe=1)
    state["position"] = {"x": 0.5, "y": 71, "z": 0.5}
    lip = {"x": 4, "y": 72, "z": 0}
    state["surface_access"] = {"sky_light": 15, "exit": lip}
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    old_target = {"x": 32, "y": 75, "z": 0}
    supervisor.state = {"s5_obsidian_region": 1, "s5_wet_region": 1, "action_history": [
        {"method_key": "s5:obsidian_relocate:1", "status": "blocked", "result_data": {
            "relocation": {"origin": {"x": 0, "y": 54, "z": 0}, "attempted_positions": [old_target]}}}]}
    request = StepSpec("采集黑曜石", "collect_obsidian", {}, {})
    step, _ = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "goto" and step.arguments == lip
    state["position"] = lip
    step, surface_key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "explore_mining_site" and old_target not in step.arguments["avoid_positions"]
    assert step.arguments["connected_route"] and step.arguments["prefer_higher_ground"]
    supervisor._mark_attempt(surface_key)
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "strip_mine" and key.endswith(":shaft_lip:ascent:72")
    state["surface_access"]["connected_land"] = True
    step, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert step.tool == "explore_mining_site" and key.endswith(":connected")
    for region in (0, 2):
        supervisor.state = {"s5_obsidian_region": region}
        state["position"] = lip
        _, upper = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
        state["position"] = {**lip, "y": lip["y"] - 8}
        _, lower = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
        assert upper != lower
    state["inventory"] = {"bucket": 1}
    _, water = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert water != lower
    state["position"]["z"] += 128
    assert supervisor._s5_obsidian_site(request, state, "s5:obsidian")[1] != water
    state["inventory"] = {"water_bucket": 1}
    stop = state["position"]
    supervisor.state = {"action_history": [
        {"tool": "safe_descend", "method_key": "s5:lava_descent:0:71", "status": "failed",
         "receipt_confirmed": True, "result_detail": "下方竖井连通水层", "terminal_observation": {"position": stop}},
        {"tool": "collect_obsidian", "status": "partial", "receipt_confirmed": True,
         "result_detail": "静止岩浆源耗尽", "terminal_observation": {"position": stop}},
    ]}
    bypass, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert bypass.tool == "strip_mine" and key.startswith("s5:lava_bypass:0:")
    supervisor._advance_after_success({"tool": "strip_mine", "method_key": key}, {})
    other, other_key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert other_key != key and other.arguments["direction"] != bypass.arguments["direction"]
    state["position"] = {**stop, "y": -54}
    supervisor.state["action_history"][-1]["terminal_observation"]["position"] = state["position"]
    supervisor.state["s5_wet_region"] = 0
    bottom, key = supervisor._s5_obsidian_site(request, state, "s5:obsidian")
    assert bottom.tool == "strip_mine" and bottom.arguments["keep_roof"] and ":cell:" in key
    state["position"] = {**state["position"], "x": state["position"]["x"] + 16}
    assert supervisor._s5_obsidian_site(request, state, "s5:obsidian")[0].tool == "collect_obsidian"


def test_s5_uses_hearty_rations_to_depart_with_a_ready_portal():
    state = world(obsidian=11, flint_and_steel=1, cooked_beef=2, porkchop=1)
    assert choose_s5_action(state, {})[0].tool == "make_nether_portal"
    state["inventory"].pop("porkchop")
    assert choose_s5_action(state, {})[0].tool == "hunt_animal"
    state["inventory"].update(cooked_beef=0, porkchop=3)
    assert choose_s5_action(state, {})[0].tool == "hunt_animal"


def test_s5_existing_igniter_skips_all_of_its_consumed_ingredients():
    state = world(cooked_beef=4, flint_and_steel=1, obsidian=10)
    step, index = choose_s5_action(state, {})
    assert (step.tool, index) == ("make_nether_portal", 5)
    state["inventory"].pop("obsidian")
    step, index = choose_s5_action(state, {"method_index": 6})
    assert (step.tool, index) == ("nether_travel", 6)


def test_s5_prepares_available_arrows_when_local_flint_searches_are_exhausted():
    state = world(bow=1, flint=7, feather=7, stick=9, cooked_beef=4, flint_and_steel=1)
    state["resource_sites"] = {"nether_portal": {"name": "nether_portal", "x": -2, "y": 66, "z": 3}}
    ledger = {"action_history": [{
        "tool": "collect_flint", "status": "partial", "receipt_confirmed": True,
        "result_detail": "已挖 0 块砂砾，只获得 0 个燧石，还差 1 个",
    } for _ in range(2)]}

    ordinary, _ = choose_s5_action(state, {})
    assert ordinary.tool == "hunt_material" and ordinary.arguments["item"] == "feather"
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "prepare_bow_arrows" and step.arguments["count"] == 28
    assert ledger["s5_arrow_target"] == 28
    state["inventory"].update(arrow=28, flint=0, feather=0)
    assert choose_s5_action(state, ledger)[0].tool == "nether_travel"


def test_s5_scouts_with_actual_sword_shield_and_cover_when_arrows_cannot_be_made():
    state = world(iron_sword=1, shield=1, diamond_pickaxe=1, cobblestone=256,
                  cooked_mutton=4, flint=7, string=1, stick=2, flint_and_steel=1)
    state["resource_sites"] = {"nether_portal": {"name": "nether_portal", "x": -2, "y": 66, "z": 3},
                               "combat_materials": {"feather": False, "string": False}}
    step, index = choose_s5_action(state, {})
    assert (step.tool, index) == ("nether_travel", 6)
    assert step.arguments["mode"] == "enter"
    state["inventory"].update(feather=2, string=3)
    step, _ = choose_s5_action(state, {})
    assert step.tool == "prepare_bow_arrows" and step.arguments["count"] == 8
    state["inventory"].update(bow=1, arrow=8, feather=0, string=0)
    assert choose_s5_action(state, {})[0].tool == "nether_travel"
    del state["inventory"]["shield"]
    assert choose_s5_action(state, {})[0].tool == "hunt_material"


def test_s5_resumed_nether_scout_does_not_go_back_to_fetch_optional_arrows():
    state = world("the_nether", iron_sword=1, shield=1, stone_pickaxe=1, cobblestone=32, cooked_beef=5)
    transition = {"source": {"dimension": "minecraft:overworld", "position": {"x": 8, "y": 64, "z": 0}, "observed": "nether_portal_block"},
                  "target": {"dimension": "minecraft:the_nether", "position": state["position"], "observed": "arrival_checkpoint"}}
    ledger = {"s5_portal_checkpoint": {"transition": transition}, "s5_prior_portal_hint": True}
    assert choose_s5_action(state, ledger)[0].tool == "raid_fortress"
    del state["inventory"]["shield"]
    assert choose_s5_action(state, ledger)[0].arguments["mode"] == "exit"


def test_s5_prepares_ranged_gear_before_using_observed_portal():
    state = world(cooked_beef=4)
    state["resource_sites"] = {"nether_portal": {"name": "nether_portal", "x": -2, "y": 66, "z": 3}}
    step, _ = choose_s5_action(state, {})
    assert step.tool == "hunt_material" and step.arguments["item"] == "string"
    state["inventory"].update(bow=1, arrow=12, feather=5, flint=5)
    step, _ = choose_s5_action(state, {})
    assert step.tool == "prepare_bow_arrows" and step.arguments["count"] == 32
    state["inventory"]["arrow"] = 32
    assert choose_s5_action(state, {})[0].arguments["block"] == "wood_log"
    state["inventory"]["stick"] = 2
    assert choose_s5_action(state, {})[0].tool == "nether_travel"
    ledger = {}
    assert choose_s5_action(state, ledger)[0].tool == "nether_travel"
    state["resource_sites"] = {}
    state["position"]["x"] = 64
    assert choose_s5_action(state, ledger)[0].arguments == {"x": -2, "y": 66, "z": 3}


def test_s5_uses_local_wood_or_moves_to_safety_when_night_falls_in_the_open():
    state = world(crafting_table=1, oak_planks=2, stick=4, porkchop=1)
    state.update(is_day=False, day=9, food=18, health=20, on_fire=False,
                 position={"x": 258.5, "y": 64, "z": -67.5},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True, "counters": {"method_failures": {}}}
    wood, index = choose_s5_action(state, ledger)
    local, _ = prepare_late_action(wood, index, state, ledger)
    assert local.tool == "mine_collect" and local.arguments["within_reach"] and local.arguments["count"] == 1
    assert "late_game_wait_reason" not in ledger
    assert prepare_late_action(wood, index, {**state, "overworld_search_hostiles": [{"name": "zombie"}]}, ledger)[0] is None
    assert "威胁" in ledger["late_game_wait_reason"]
    assert prepare_late_action(wood, index, {**state, "shelter": {"inside": True, "sealed": True}}, ledger)[0] is None
    assert "封闭的庇护所" in ledger["late_game_wait_reason"]

    failures = ledger["counters"]["method_failures"]
    failures[late_method_key("S5", local)] = 1
    camp, _ = prepare_late_action(wood, index, state, ledger)
    assert camp.tool == "make_shelter" and camp.arguments["use_ground"]
    failures[late_method_key("S5", camp)] = 1
    route, _ = prepare_late_action(wood, index, state, ledger)
    assert route.tool == "explore_mining_site" and route.arguments["connected_route"]
    assert route.arguments["min_distance"] == 8


def test_s5_can_bootstrap_tools_outdoors_at_night_before_retrying_food_reserve():
    state = world(crafting_table=1, oak_planks=2, stick=4)
    state.update(is_day=False, day=9, food=20, health=18, on_fire=False,
                 position={"x": 259.5, "y": 63, "z": -41.5},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True}
    hunt, index = choose_s5_action(state, ledger)
    assert hunt.tool == "hunt_animal"
    local, _ = prepare_late_action(hunt, index, state, ledger)
    assert local.tool == "mine_collect" and local.arguments["block"] == "wood_log" and local.arguments["within_reach"]
    ready = {**state, "inventory": {**state["inventory"], "oak_planks": 4}}
    craft, _ = prepare_late_action(hunt, index, ready, ledger)
    assert craft.tool == "craft" and craft.arguments["item"] == "wooden_pickaxe"
    sheltered = {**ready, "shelter": {"inside": True, "sealed": True}}
    assert prepare_late_action(hunt, index, sheltered, ledger)[0] is None
    assert "庇护所内" in ledger["late_game_wait_reason"]


def test_s5_wounded_after_eating_seals_cover_before_foraging_or_work():
    state = world(dirt=9, pink_wool=1)
    state.update(is_day=False, day=11, time=13165, health=11.3333, food=17, on_fire=False,
                 position={"x": -9.47, "y": 79, "z": 96.45},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True}
    hunt, index = choose_s5_action(state, ledger)
    assert hunt.tool == "hunt_animal"
    camp, _ = prepare_late_action(hunt, index, state, ledger)
    assert camp.tool == "make_shelter" and camp.arguments["ground_only"]
    starved_camp, _ = prepare_late_action(hunt, index, {**state, "food": 7}, ledger)
    assert starved_camp == camp

    fed = {**state, "food": 20, "inventory": {"dirt": 9, "cooked_porkchop": 3}}
    work, index = choose_s5_action(fed, ledger)
    assert work.tool == "mine_collect"
    assert prepare_late_action(work, index, fed, ledger) == (camp, None)
    sheltered = {**state, "shelter": {"inside": True, "sealed": True}}
    assert prepare_late_action(hunt, None, sheltered, ledger)[0] is None
    assert "庇护所内" in ledger["late_game_wait_reason"]


def test_s5_healthy_hunter_uses_carried_materials_only_after_two_real_empty_hunts():
    from voxkin.agent.late_game_methods import s5_rearm_for_food

    state = world(oak_planks=2, stick=5, crafting_table=1, wooden_pickaxe=1)
    state.update(world_id="same-world", day=7, time=9222, food=12, on_fire=False, nearby_food_animal=False,
                 surface_access={"sky_light": 15, "dry_footing": True, "settled_dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True, "action_history": [
        {"tool": "hunt_animal", "action_id": aid, "goal_id": "stage:s5", "status": "failed",
         "receipt_confirmed": True, "session_id": "previous", "revision": rev, "baseline_world_id": "same-world",
         "result_data": {"started": True, "observation": dict(deepcopy(state), revision=rev + 1, session_id="previous")}}
        for aid, rev in [("first", 431), ("last", 448)]
    ]}
    sword = s5_rearm_for_food(state, ledger)
    assert sword.tool == "craft" and sword.arguments == {"item": "wooden_sword", "count": 1}
    assert sword.verify["site"] == "s5_food_rearm" and sword.retries == 1
    for change in ({"time": 10001}, {"day": 8}, {"nearby_food_animal": True}, {"food": 18}, {"on_fire": True},
                   {"overworld_search_hostiles": ["skeleton"]}, {"executor": {"safety_active": True}},
                   {"inventory": {"oak_log": 1, "stick": 5}}, {"inventory": dict(state["inventory"], wooden_sword=1)},
                   {"inventory": dict(state["inventory"], apple=1)}, {"inventory": dict(state["inventory"], stick=0)}):
        assert s5_rearm_for_food(dict(state, **change), ledger) is None, change
    for change in ({"action_id": "last"}, {"receipt_confirmed": False}, {"status": "rejected_before_start"},
                   {"revision": 432}, {"session_id": "other"}, {"baseline_world_id": "elsewhere"}, {"goal_id": "stage:s4"}):
        bad = deepcopy(ledger)
        bad["action_history"][0].update(change)
        assert s5_rearm_for_food(state, bad) is None, change
    for change in ({"world_id": "other"}, {"inventory": {"beef": 1}}, {"nearby_food_animal": True}, {"day": 6}):
        bad = deepcopy(ledger)
        bad["action_history"][-1]["result_data"]["observation"].update(change)
        assert s5_rearm_for_food(state, bad) is None, change
    from types import SimpleNamespace

    from voxkin.agent.goal_dispatch import ActionPlan
    from voxkin.agent.goal_runtime import GoalRuntime

    plan = ActionPlan(sword, late_method_key("S5", sword, state["position"]), None)
    for change in ({"overworld_search_hostiles": [{"name": "skeleton", "distance": 11}]}, {"on_fire": True},
                   {"surface_access": dict(state["surface_access"], in_water=True)},
                   {"executor": {"safety_handoff_pending": True}}, {"nearby_food_animal": True}, {"time": 10200}):
        runtime = SimpleNamespace(_strategy_selection=None, _stop_requested=False, state=ledger,
                                  state_provider=lambda: dict(state, revision=3, **change))
        assert GoalRuntime._admit_step(runtime, plan) == "retry", change
    for change in ({"admission": {"started": False}}, {"effects": {"inventory_gained": {"beef": 1}}}):
        bad = deepcopy(ledger)
        bad["action_history"][-1]["result_data"].update(change)
        assert s5_rearm_for_food(state, bad) is None, change
    ledger["action_history"][-1]["result_data"]["started"] = False
    assert s5_rearm_for_food(state, ledger) is None


def test_s5_empty_hunt_history_survives_only_a_matching_unstarted_wooden_sword():
    from voxkin.agent.late_game_methods import s5_rearm_for_food

    state = world(oak_planks=2, stick=5, crafting_table=1, wooden_pickaxe=1)
    state.update(world_id="paper:w", session_id="live", revision=62, day=9, time=6241, food=10,
                 on_fire=False, nearby_food_animal=False, overworld_search_hostiles=[], overworld_mining_hostiles=[],
                 surface_access={"sky_light": 15, "dry_footing": True, "settled_dry_footing": True})
    hunts = [dict(tool="hunt_animal", action_id=name, goal_id="stage:s5", status="failed",
                  receipt_confirmed=True, session_id="live", revision=rev, baseline_world_id="paper:w",
                  result_data=dict(started=True, observation=dict(deepcopy(state), revision=rev+1)))
             for name, rev in [("hunt1", 44), ("hunt2", 53)]]
    ledger = dict(stage="S5", s5_rebuilding_field_gear=True, action_history=hunts)
    sword = s5_rearm_for_food(state, ledger)
    key = late_method_key("S5", sword, state["position"])
    admission = dict(started=False, retryable=True, reason="stale_observation")
    data = dict(admission=admission, started=False, requested_revision=60, expected_revision=61,
                goal_id="stage:s5", session_id="live", observation=deepcopy(state))
    reject = dict(action_id="craft1", goal_id="stage:s5", tool="craft", method_key=key,
                  expected_condition=sword.verify, arguments=sword.arguments, receipt_confirmed=True, terminal_saved=True,
                  session_id="live", revision=60, status="rejected_before_start", result_data=data,
                  baseline_world_id="paper:w")
    def choose(row, **delta):
        return s5_rearm_for_food(dict(state, **delta), dict(ledger, action_history=hunts+[row]))

    assert choose(reject) == sword
    assert choose(reject, revision=60) is None
    assert choose(reject, revision=61) is None
    for change in ({"world_id":"paper:q"}, {"session_id":"other"}, {"revision":59}, {"day":8},
                   {"dimension":"the_nether"}, {"alive":False}):
        assert choose(dict(reject, result_data=dict(data, observation=dict(state, **change)))) is None
    for change in ({"session_id": "different"}, {"world_id": "paper:q"}, {"on_fire": True},
                   {"executor":{"safety_active":True}}, {"day": 10}, {"nearby_food_animal": True},
                   {"inventory":dict(state["inventory"], porkchop=1)}):
        assert choose(reject, **change) is None
    for change in ({"terminal_saved": False}, {"receipt_confirmed": False}, {"status":"failed"},
                   {"tool":"hunt_animal"}, {"method_key":"another"}, {"baseline_world_id":"paper:q"},
                   {"expected_condition":{}}, {"arguments":{"item":"stick","count":1}}):
        assert choose(dict(reject, **change)) is None
    for change in ({"started": True}, {"requested_revision": 54}, {"session_id":"other"},
                   {"admission":dict(admission, retryable=False)}, {"admission":dict(admission, started=True)},
                   {"admission":dict(admission, source="core")}, {"admission":dict(admission, reason="safety_active")}):
        assert choose(dict(reject, result_data=dict(data, **change))) is None
    ledger["counters"] = {"admission_rejections_total": {key: 3}}
    assert choose(reject) is None


def test_s5_changes_from_repeated_empty_hunts_to_building_a_hunting_weapon():
    state = world(dirt=23)
    state.update(is_day=True, time=4832, health=11.3333, food=15, on_fire=False, nearby_food_animal=False,
                 position={"x": 30.59, "y": 71, "z": 146.50},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True, "action_history": [
        {"tool": "hunt_animal", "status": "failed", "receipt_confirmed": True},
        {"tool": "hunt_animal", "status": "partial", "receipt_confirmed": True},
    ]}
    wood, _ = choose_s5_action(state, ledger)
    assert wood.tool == "mine_collect" and wood.arguments["range"] == 24 and wood.arguments["surface_wood"]
    empty = {"tool": "mine_collect", "status": "blocked", "receipt_confirmed": True,
             "expected_condition": wood.verify, "arguments": wood.arguments,
             "result_data": {"reason": "resource_not_found", "resource_search": {"origin": state["position"]}}}
    ledger["action_history"].append(empty)
    wider, _ = choose_s5_action(state, ledger)
    assert wider.arguments["range"] == 64
    ledger["action_history"].append({**empty, "arguments": wider.arguments})
    relocate, _ = choose_s5_action(state, ledger)
    assert relocate.tool == "explore_mining_site" and relocate.arguments["connected_route"]
    assert relocate.verify["min_distance"] == 20
    for x in (61.0, 92.0):
        ledger["action_history"].append({**empty, "arguments": wider.arguments,
                                         "result_data": {"reason": "resource_not_found", "resource_search": {
                                             "origin": {**state["position"], "x": x}}}})
    frontier, _ = choose_s5_action(state, ledger)
    assert frontier.tool == "mine_collect" and frontier.arguments["range"] == 128
    assert choose_s5_action({**state, "nearby_food_animal": True}, ledger)[0].tool == "hunt_animal"
    assert choose_s5_action({**state, "overworld_search_hostiles": [{"name": "creeper"}]}, ledger)[0].tool == "hunt_animal"
    state["inventory"].update(crafting_table=1, stick=2, oak_planks=2)
    sword, _ = choose_s5_action(state, ledger)
    assert sword.tool == "craft" and sword.arguments["item"] == "wooden_sword"
    state["inventory"]["wooden_sword"] = 1
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"


def test_s5_uses_bag_materials_in_safe_cover_before_another_hungry_search():
    state = world(oak_log=1)
    state.update(is_day=True, time=1298, health=11.3333, food=10, on_fire=False, nearby_food_animal=False,
                 position={"x": 108.5, "y": 64, "z": 19.5},
                 surface_access={"sky_light": 0, "covered_footing": True, "exit": {"x": 108, "y": 67, "z": 19}},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True, "action_history": [
        {"tool": "hunt_animal", "status": "failed", "receipt_confirmed": True},
        {"tool": "hunt_animal", "status": "partial", "receipt_confirmed": True},
    ]}
    boards, _ = choose_s5_action(state, ledger)
    assert boards.tool == "craft" and boards.arguments["item"] == "oak_planks"
    state["inventory"] = {"crafting_table": 1}
    wood, index = choose_s5_action(state, ledger)
    assert wood.tool == "mine_collect" and wood.arguments["within_reach"]
    assert prepare_late_action(wood, index, state, ledger)[0] == wood
    assert choose_s5_action({**state, "food": 7}, ledger)[0] == wood
    assert choose_s5_action({**state, "food": 7, "nearby_food_animal": True}, ledger)[0].tool == "hunt_animal"


def test_s5_reuses_only_a_worksite_from_an_actual_successful_wood_receipt(tmp_path):
    state = world(crafting_table=1)
    state.update(is_day=True, time=5100, health=11.3333, food=7, on_fire=False, nearby_food_animal=False,
                 position={"x": 43.5, "y": 72, "z": 80.5},
                 surface_access={"sky_light": 15, "connected_land": True, "dry_footing": True},
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S5", stage="S5")
    supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: state)
    ledger = supervisor.state
    ledger.update(stage="S5", s5_rebuilding_field_gear=True, action_history=[
        {"tool": "hunt_animal", "status": "failed", "receipt_confirmed": True},
        {"tool": "hunt_animal", "status": "failed", "receipt_confirmed": True},
    ])
    local, _ = choose_s5_action(state, ledger)
    ledger["counters"] = {"method_failures": {late_method_key("S5", local, state["position"]): 1}}
    trunk = {"x": 108, "y": 72, "z": 24}
    store.log_event(task.id, "goal_action_started", {"action_id": "wood", "method_key": "s5:s5_food_rearm:wood:1:5:128"})
    store.log_event(task.id, "goal_action_progress", {"action_id": "wood", "data": {"surface_trunk": trunk}})
    supervisor._restore_s5_food_wood_worksite(task.id)
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"
    store.log_event(task.id, "goal_action_finished", {"action_id": "wood", "tool": "mine_collect", "status": "succeeded"})
    supervisor._restore_s5_food_wood_worksite(task.id)
    known, _ = choose_s5_action(state, ledger)
    assert known.tool == "mine_collect" and known.arguments["range"] == 90 and known.arguments["surface_wood"]
    state["position"] = {"x": 25.9, "y": 71, "z": 142.0}
    local, _ = choose_s5_action(state, ledger)
    ledger["counters"]["method_failures"][late_method_key("S5", local, state["position"])] = 1
    approach, _ = choose_s5_action(state, ledger)
    assert approach.tool == "explore_mining_site" and approach.arguments["toward"] == trunk
    assert approach.arguments["search_surface_bank"] is False


def test_s5_can_make_the_bow_without_searching_for_wood_at_night():
    state = world(cooked_porkchop=4, feather=9, flint=8, arrow=2, string=3, stick=3, oak_planks=2,
                  crafting_table=1)
    state.update(is_day=False, overworld_mining_hostiles=[], resource_sites={})
    ledger = {"stage": "S5", "method_index": 6}
    prepare, _ = choose_s5_action(state, ledger)
    assert prepare.effect_class == "replan"
    bow, _ = prepare_late_action(prepare, None, state, ledger)
    assert bow.arguments == {"item": "bow", "count": 1}
    state["inventory"].update(bow=1, stick=0, string=0)
    prepare, _ = choose_s5_action(state, ledger)
    assert prepare_late_action(prepare, None, state, ledger) == (None, None)
    state["inventory"]["oak_log"] = 1
    assert prepare_late_action(prepare, None, state, ledger)[0] == prepare
    state["inventory"]["cobblestone"] = 64
    state["surface_access"] = {"sky_light": 15, "connected_land": True}
    camp, _ = prepare_late_action(prepare, None, state, ledger)
    assert camp.tool == "make_shelter" and camp.arguments["use_ground"] is True
    state["shelter"] = {"inside": True, "sealed": True}
    assert prepare_late_action(prepare, None, state, ledger) == (None, None)
    state["is_day"] = True
    leave, _ = prepare_late_action(prepare, None, state, ledger)
    assert leave.tool == "leave_shelter"


def test_s5_preserves_a_one_cell_shelter_instead_of_opening_a_furnace_alcove():
    state = world(chicken=8, furnace=1, coal=8)
    state.update(is_day=False, resource_sites={}, shelter={"inside": True, "sealed": True, "size": 3})
    ledger = {"stage": "S5", "method_index": 6}
    assert choose_s5_action(state, ledger)[0].tool != "smelt_batch"
    state["shelter"]["size"] = 4
    assert choose_s5_action(state, ledger)[0].tool == "smelt_batch"


def test_s5_waits_for_daylight_before_hunting_ranged_materials():
    state = world(cooked_beef=4)
    state.update(is_day=False, resource_sites={"nether_portal": {"name": "nether_portal", "x": -2, "y": 66, "z": 3}})
    ledger = {"stage": "S5"}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "hunt_material"
    assert prepare_late_action(step, None, state, ledger) == (None, None)
    assert ledger["late_game_wait_reason"] == "等天亮后沿干地寻找弓箭材料"
    state["resource_sites"]["combat_materials"] = {"local_spider": True}
    state["overworld_mining_hostiles"] = [{"name": "spider"}]
    state["surface_access"] = {"sky_light": 0}
    close, _ = prepare_late_action(step, None, state, ledger)
    assert close.arguments["nearby_only"] and close.arguments["radius"] == 26
    state["overworld_mining_hostiles"].append({"name": "skeleton"})
    assert prepare_late_action(step, None, state, ledger) == (None, None)
    state.update(is_day=True, time=11522, day=3, overworld_mining_hostiles=[],
                 surface_access={"sky_light": 15, "connected_land": True})
    state["resource_sites"]["combat_materials"]["local_spider"] = False
    state["inventory"]["cobblestone"] = 64
    camp, _ = prepare_late_action(step, None, state, ledger)
    assert camp.tool == "make_shelter" and camp.verify["camp_day"] == 3
    state["shelter"] = {"inside": True, "sealed": True}
    assert prepare_late_action(step, None, state, ledger) == (None, None)
    state.update(time=500, day=4)
    assert prepare_late_action(step, None, state, ledger)[0].tool == "leave_shelter"


def test_s5_uses_observed_chickens_and_carried_gravel_while_spiders_are_absent():
    state = world(cooked_beef=4, string=2, gravel=12, flint=1)
    state["resource_sites"] = {"combat_materials": {"string": False, "feather": True}}
    ledger = {"method_index": 6}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "hunt_material" and step.arguments["item"] == "feather"
    state["resource_sites"]["combat_materials"]["feather"] = False
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "collect_flint" and step.arguments["count"] == 8


def test_s5_searches_for_feathers_by_day_and_follows_observed_surface_spiders():
    state = world(cooked_beef=4, string=2, flint=8)
    state.update(is_day=True, resource_sites={"combat_materials": {"string": False, "feather": False}})
    ledger = {"method_index": 6}

    step, _ = choose_s5_action(state, ledger)
    assert step.arguments == {"item": "feather", "count": 8, "radius": 48, "min_health": 12}

    state["resource_sites"]["combat_materials"]["local_spider"] = True
    step, _ = choose_s5_action(state, ledger)
    assert step.arguments["item"] == "string"


def test_s5_picks_up_an_observed_bow_when_the_drop_is_safe():
    state = world(cooked_beef=4, string=2, flint=8)
    state.update(overworld_mining_hostiles=[], resource_sites={"ranged_drops": ["bow", "string"]})
    ledger = {"method_index": 6}

    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "pickup_items"
    assert step.arguments == {"item": "bow", "range": 5}
    assert step.verify == {"type": "inventory", "items": {"bow": 1}}

    state["overworld_mining_hostiles"] = [{"name": "skeleton", "distance": 3}]
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "hunt_material"


def test_s5_recovers_previous_task_portal_hint_without_treating_it_as_current_observation(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    older = store.create_task("先前测试", "S5")
    current = store.create_task("再次测试", "S5")
    checkpoint = {"schema_version": 1, "receipt": {"action_id": "verified-portal", "session_id": "old", "revision": 42},
                  "transition": {"source": {"dimension": "minecraft:overworld", "position": {"x": 8, "y": 64, "z": 24},
                                            "observed": "nether_portal_block"},
                                 "target": {"dimension": "minecraft:the_nether", "position": {"x": 1, "y": 64, "z": 3},
                                            "observed": "arrival_checkpoint"}}}
    store.save_goal_state(older.id, {"s5_portal_checkpoint": checkpoint})
    state = world("the_nether", cooked_beef=1)
    supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: state)
    supervisor.state = {"stage": "S5"}
    supervisor._restore_s5_portal_hint(current.id, state)
    assert supervisor.state["s5_portal_checkpoint"] == checkpoint
    assert choose_s5_action(state, supervisor.state)[0].arguments["mode"] == "exit"
    assert not supervisor.state.get("completed_events")


def test_low_health_without_ordinary_food_uses_emergency_meat_below_regeneration_threshold():
    state = {"dimension": "overworld", "health": 9, "food": 15, "inventory": {"rotten_flesh": 2}}
    hunt = StepSpec("补粮", "hunt_animal", {}, {})
    chosen, _ = prepare_late_action(hunt, None, state, {})
    assert chosen.tool == "eat" and chosen.arguments == {"item": "rotten_flesh", "count": 1}
    state["food"] = 18
    assert prepare_late_action(hunt, None, state, {})[0] is None
    state.update(food=15, inventory={"beef": 1, "rotten_flesh": 2})
    assert prepare_late_action(hunt, None, state, {})[0].tool == "eat_if_hungry"


def test_daylight_emergency_hunt_only_uses_nearby_prey_on_dry_land():
    state = world()
    state.update(health=3.2, food=16, is_day=True, time=600, surface_access={"sky_light": 0}, nearby_food_animal=True)
    ledger = {}
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.arguments["nearby_only"] and step.arguments["walk_only"] and step.arguments["radius"] == 24
    for key, value in [("executor", {"safety_active": True}), ("health", 2), ("food", 18),
                       ("nearby_food_animal", False), ("surface_access", {"sky_light": 15, "in_water": True}), ("time", 12000)]:
        unsafe = {**state, key: value}
        assert prepare_late_action(*choose_s5_action(unsafe, ledger), unsafe, ledger)[0] is None


def test_s5_short_dry_food_survey_when_low_health_blocks_regeneration():
    state = world()
    state.update(health=3.666, food=17, time=900, on_fire=False, nearby_food_animal=False,
                 overworld_search_hostiles=[], surface_access={"sky_light": 15, "dry_footing": True, "connected_land": True})
    ledger = {"stage": "S5", "counters": {"method_failures": {}}}
    hunt, index = choose_s5_action(state, ledger)
    survey, _ = prepare_late_action(hunt, index, state, ledger)
    assert survey.arguments["nearby_only"] and survey.arguments["short_dry_search"]
    assert not prepare_late_action(hunt, index,
                                   {**state, "overworld_search_hostiles": [{"name": "skeleton"}]}, ledger)[0]
    ledger["counters"]["method_failures"][late_method_key("S5", survey, state["position"])] = 1
    assert not prepare_late_action(hunt, index, state, ledger)[0]


def test_late_hunt_builds_cover_before_dark_and_leaves_in_daylight():
    state = world(cobblestone=25)
    state.update(time=11300, day=3, food=16, health=18, surface_access={"connected_land": True})
    ledger = {"stage": "S5"}
    def next_step():
        return prepare_late_action(*choose_s5_action(state, ledger), state, ledger)[0]
    camp = next_step()
    assert camp.tool == "make_shelter" and camp.verify["type"] == "sealed_camp"
    ledger["counters"] = {"method_failures": {late_method_key("S5", camp): 1}}
    assert next_step() is None
    state.update(day=4)
    assert next_step().tool == "make_shelter"
    state.update(shelter={"sealed": True, "inside": True}, time=14000, is_day=False)
    assert next_step() is None and "封闭庇护所" in ledger["late_game_wait_reason"]
    state["resource_sites"] = {"sleep_bed": {"x": 1, "y": 64, "z": 1}}
    assert next_step().tool == "sleep_safe"
    state.update(time=200, is_day=True)
    assert next_step().tool == "leave_shelter"


def test_expedition_cooks_a_batch_with_surplus_fuel_but_eats_immediately_when_weak():
    state = world(mutton=3, coal=2, furnace=1)
    state.update(health=19, food=15, is_day=True, time=1000)
    step, _ = choose_s5_action(state, {})
    assert step.arguments == {"item": "mutton", "count": 3, "output": "cooked_mutton", "fuel": "coal"}
    assert step.verify["items"] == {"cooked_mutton": 3}
    state["health"] = 9
    assert choose_s5_action(state, {})[0].tool == "eat_if_hungry"
    state.update(health=19, time=12000)
    assert choose_s5_action(state, {})[0].tool == "eat_if_hungry"
    state.update(nearby_owned_crafting_table=True, surface_access={"sky_light": 0}, is_day=False)
    state["position"]["y"] = -7
    assert choose_s5_action(state, {})[0].tool == "smelt_batch"
    state["surface_access"]["in_water"] = True
    assert choose_s5_action(state, {})[0].tool == "eat_if_hungry"


def test_s5_smelt_can_spend_a_replaced_wooden_pickaxe():
    inventory = {"raw_iron": 1, "furnace": 1, "wooden_pickaxe": 1, "diamond_pickaxe": 1}
    assert ingot_dependency(inventory, 1).arguments["fuel"] == "wooden_pickaxe"
    del inventory["diamond_pickaxe"]
    assert ingot_dependency(inventory, 1).tool == "mine_collect"


def test_s5_rebuilds_missing_pickaxe_under_its_own_goal(tmp_path):
    state = world(flint_and_steel=1, cooked_beef=6)
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    assert choose_s5_action(state, supervisor.state) == (None, None)
    assert supervisor._method_stage == "S4"
    assert supervisor.goal.stage == "S5"


def test_s5_igniter_needs_one_iron_and_uses_non_oak_fuel():
    step = ingot_dependency({"raw_iron": 1, "furnace": 1, "spruce_planks": 1}, 1)
    assert step.arguments == {"item": "raw_iron", "count": 1, "output": "iron_ingot", "fuel": "spruce_planks"}
    assert ingot_dependency({"iron_ingot": 1}, 1) is None


def test_s5_uses_confirmed_station_for_igniter_and_leaves_inventory_unchanged():
    state = world(raw_iron=1, cobbled_deepslate=8, crafting_table=1, coal=2, bread=1)
    state["nearby_owned_furnace"] = True
    step, _ = choose_s5_action(state, {})
    assert step.tool == "smelt_batch" and step.verify["items"] == {"iron_ingot": 1}
    assert "furnace" not in state["inventory"]
    state["nearby_owned_furnace"] = "true"
    assert choose_s5_action(state, {})[0].arguments["item"] == "furnace"


def test_s5_uses_the_night_underground_for_stationary_preparation_before_hunting():
    state = world(raw_iron=3, furnace=1, coal=2)
    state.update(position={"y": -10}, is_day=False, food=17, health=17)
    step, _ = choose_s5_action(state, {})
    assert step.tool == "smelt_batch"
    state["inventory"].update(iron_ingot=1, flint=1)
    step, _ = choose_s5_action(state, {})
    assert step.arguments == {"item": "flint_and_steel", "count": 1}
    state["inventory"]["flint_and_steel"] = 1
    assert choose_s5_action(state, {})[0].tool == "hunt_animal"


def test_s5_furnace_and_provisioning_use_the_full_combat_search_radius():
    state = world(raw_iron=5, furnace=1, oak_planks=1, diamond_pickaxe=1, water_bucket=1)
    state.update(position={"x": 75.676, "y": -7, "z": 75.563}, is_day=False, food=18, health=20,
                 surface_access={"sky_light": 0, "exit": None, "covered_footing": True},
                 overworld_mining_hostiles=[], overworld_search_hostiles=[{"name": "skeleton", "distance": 11.735}])
    ledger = {"stage": "S5"}
    step, index = choose_s5_action(state, ledger)
    assert step.tool == "hunt_animal"
    smelt = ingot_dependency(state["inventory"], 1)
    assert smelt.tool == "smelt_batch"
    assert prepare_late_action(smelt, None, state, ledger) == (None, None)
    assert ledger["late_game_wait_reason"] == "等开炉警戒区清空，再继续熔炼"
    next_step, _ = prepare_late_action(step, index, state, ledger)
    assert next_step is None or next_step.tool != "smelt_batch"

    state["overworld_search_hostiles"] = []
    assert choose_s5_action(state, ledger)[0] == smelt
    assert prepare_late_action(smelt, None, state, ledger) == (smelt, None)


def test_s5_cooks_carried_kelp_after_exhausting_the_hunt_budget(tmp_path):
    state = world(kelp=5, oak_log=4, oak_planks=1, crafting_table=1, cobblestone=24)
    state.update(position={"x": -44.5, "y": 64, "z": 34.5}, revision=10, session_id="fresh", food=16,
                 on_fire=False, is_day=True, surface_access={"dry_footing": True}, overworld_search_hostiles=[])
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "kelp.db"), None, lambda: state)
    supervisor.state = ledger = supervisor._new_state()
    ledger["budget"].update(mode="adaptive", policy_version=2)
    initialize_monitor(ledger)
    now = time.time()
    observe_progress(ledger, state, now)
    ledger["progress_watchdog"]["milestone_peaks"]["food_stock"] = 8
    monitor = ledger["autonomy"]
    monitor.update(reason="budget_recovery_exhausted", phase="SUSPENDED", failed_tool="explore_mining_site",
                   last_method="s5:relocate_material:food:-2:1", review_reason="NAV_LIVELOCK")
    ledger["cognitive_signal"] = "NAV_LIVELOCK"
    ledger["cognitive_checkpoint"] = {"original_method": monitor["last_method"]}
    first, _ = supervisor._carried_kelp_before_review(state, monitor)
    assert first == choose_s5_action(state, ledger)[0]
    assert first.arguments == {"item": "oak_planks", "count": 3}
    state["inventory"]["oak_planks"] = 4
    furnace, _ = supervisor._carried_kelp_before_review(state, monitor)
    assert furnace.arguments == {"item": "furnace", "count": 1}
    state["inventory"]["furnace"] = 1
    assert supervisor._carried_kelp_before_review({**state, "overworld_search_hostiles": [{"name": "zombie"}]}, monitor) is None
    hard = ledger["budget"]["hard_actions"]
    monitor["dispatches"] = hard
    assert supervisor._carried_kelp_before_review(state, monitor) is None
    monitor["dispatches"] = 15
    meal, key = supervisor._carried_kelp_before_review(state, monitor)
    assert meal.arguments == {"item": "kelp", "count": 5, "output": "dried_kelp", "fuel": "oak_planks"}

    end = {**state, "revision": 11, "inventory": {"dried_kelp": 5}}
    pending = {"action_id": "meal", "session_id": "fresh", "revision": 10, "status": "succeeded", "receipt_confirmed": True,
               "tool": meal.tool, "method_key": key, "expected_condition": meal.verify, "arguments": meal.arguments}
    record_action_progress(ledger, pending, {"observation": end}, now, verified=True)
    assert ledger["progress_watchdog"]["last_progress"] == "s5_carried_kelp"
    assert ledger["budget"]["hard_actions"] == hard and monitor["dispatches"] == 15
    assert "cognitive_signal" not in ledger and not monitor["reason"]


def test_s5_furnace_recovery_charges_once_and_reopens_only_after_dry_clearance(tmp_path):
    state = world(raw_iron=5, furnace=1, oak_planks=1, diamond_pickaxe=1, water_bucket=1, apple=1)
    state.update(position={"x": 75.676, "y": -7, "z": 75.563}, revision=4, session_id="fresh", food=18,
                 surface_access={"covered_footing": True, "sky_light": 0}, overworld_mining_hostiles=[],
                 overworld_search_hostiles=[{"name": "skeleton", "distance": 11.735}])
    now = time.time()
    store = TaskStore(tmp_path / "furnace.db")
    store.initialize()
    try:
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: state)
        supervisor.state = supervisor._new_state()
        ledger = supervisor.state
        ledger["budget"].update(mode="adaptive", policy_version=2)
        ledger["counters"]["actions"] = 8
        initialize_monitor(ledger)
        observe_progress(ledger, state, now)
        ledger["deadline_at"] = now - 10
        monitor = ledger["autonomy"]
        monitor.update(reason="budget_recovery_exhausted", phase="STAGNATING", failed_tool="smelt_batch",
                       failed_action_id="old-smelt", escalations=1, dispatches=9, review_reason="REPEATED_FAILURE")
        ledger["cognitive_signal"] = "REPEATED_FAILURE"
        ledger["action_history"] = [{
            "action_id": "old-smelt", "goal_id": GOALS["S5"].goal_id, "tool": "smelt_batch",
            "status": "failed", "receipt_confirmed": True, "session_id": "old", "revision": 14,
            "arguments": {"item": "raw_iron"}, "result_detail": "当前脚位或附近威胁不适合开炉",
            "result_data": {"phase": "running", "progress": 0, "observation": {**state, "session_id": "old", "revision": 18}},
        }]
        step, key = supervisor._furnace_before_review(state, monitor)
        assert step.tool == "explore_mining_site" and step.arguments["furnace_threat_recovery"]
        assert monitor["local_recoveries"] == 0 and ledger["deadline_at"] < now
        assert supervisor._furnace_before_review({**state, "is_day": False}, monitor)[0] is None
        assert supervisor._furnace_before_review({**state, "overworld_search_hostiles": None}, monitor) is None
        old_hard = monitor["hard_deadline_at"]
        monitor["hard_deadline_at"] = now - 1
        assert supervisor._furnace_before_review(state, monitor) is None
        monitor["hard_deadline_at"] = old_hard

        end = {**state, "revision": 5, "position": {"x": 66.5, "y": -6, "z": 75.5}}
        pending = {"action_id": "relocated", "session_id": "fresh", "revision": 4, "baseline_position": state["position"],
                   "status": "succeeded", "receipt_confirmed": True, "tool": step.tool, "method_key": key,
                   "expected_condition": step.verify, "arguments": step.arguments}
        receipt = {"observation": end, "relocation": {"origin": state["position"], "destination": end["position"]}}
        assert not supervisor._verify_pending_method_condition(step.verify, end, pending, "succeeded", receipt)[0]
        end["overworld_search_hostiles"] = []
        assert supervisor._verify_pending_method_condition(step.verify, end, pending, "succeeded", receipt)[0]
        record_action_progress(ledger, pending, receipt, now, verified=True)
        record_action_progress(ledger, pending, receipt, now, verified=True)
        assert monitor["local_recoveries"] == monitor["verified_local_recoveries"] == 1
        assert ledger["progress_watchdog"]["last_progress"] == "furnace_worksite"
        assert ledger["deadline_at"] > now and monitor["hard_deadline_at"] == old_hard
        assert (ledger["counters"]["actions"], monitor["dispatches"], monitor["escalations"]) == (8, 9, 1)
        assert "cognitive_signal" not in ledger
        assert supervisor._furnace_before_review(state, monitor) is None
    finally:
        store.close()


def test_s5_replaces_worn_nether_pickaxe_with_carried_supplies():
    state = world("the_nether", cooked_beef=4, diamond=3, stick=3, crafting_table=1)
    step, index = choose_s5_action(state, {})
    assert step.arguments == {"item": "diamond_pickaxe", "count": 1} and index is None
    state["inventory"].update(diamond=0, blackstone=3, stick=0, oak_planks=2)
    assert choose_s5_action(state, {})[0].arguments["item"] == "stick"
    state["inventory"]["stick"] = 4
    assert choose_s5_action(state, {})[0].arguments["item"] == "stone_pickaxe"
    state["inventory"].update(stick=0, oak_planks=0)
    assert choose_s5_action(state, {})[0].tool == "raid_fortress"


def test_s5_finishes_batched_obsidian_with_food_on_hand_then_restocks_before_portal():
    state = world(diamond_pickaxe=1, flint_and_steel=1, water_bucket=1, apple=1, cooked_mutton=2)
    state.update(food=20, time=6400)
    ledger = {"method_index": 0}
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "collect_obsidian" and step.arguments["count"] == 2
    state["inventory"]["obsidian"] = 2
    ledger["method_index"] = 5
    step, _ = choose_s5_action(state, ledger)
    assert step.tool == "collect_obsidian" and step.arguments["count"] == 4
    state["inventory"]["obsidian"] = 10
    assert choose_s5_action(state, ledger)[0].tool == "hunt_animal"


def test_s5_saves_the_last_cooked_meal_only_on_confirmed_sheltered_ground():
    state = world(obsidian=7, water_bucket=1, flint_and_steel=1, diamond_pickaxe=1, cooked_porkchop=1)
    state.update(position={"x": 192.5356, "y": -54, "z": 87.5}, food=17, health=18, on_fire=False,
                 surface_access={"sky_light": 0, "covered_footing": True}, overworld_mining_hostiles=[])
    step, index = choose_s5_action(state, {})
    assert index == 4 and step.tool == "collect_obsidian" and step.arguments["count"] == 9
    for hazard in ({"food": 16}, {"health": 17}, {"on_fire": True}, {"overworld_mining_hostiles": [{"name": "creeper"}]},
                   {"surface_access": {"sky_light": 0}}, {"executor": {"safety_active": True}}):
        assert choose_s5_action({**state, **hazard}, {})[0].tool == "eat_if_hungry"
    state["inventory"]["obsidian"] = 10
    assert choose_s5_action(state, {})[0].tool == "eat_if_hungry"


def test_s5_supply_ascent_does_one_verified_route_attempt_after_wet_ceiling_stops():
    position = {"x": 115.5084, "y": 56, "z": 112.3810}
    state = world(obsidian=7, flint_and_steel=1, diamond_pickaxe=1, water_bucket=1)
    state.update(position=position, surface_access={"sky_light": 0, "covered_footing": True},
                 overworld_mining_hostiles=[], on_fire=False, revision=1, session_id="new-client")
    old_stop = {"x": 116.68, "y": 56, "z": 109.40}
    past = {"session_id": "old-client", "revision": 19, "position": old_stop, "dimension": "overworld"}
    row = {"tool": "strip_mine", "method_key": "s5:ascent:56:fill", "receipt_confirmed": True,
           "status": "failed", "arguments": {"rise": 6, "fill_gaps": True}, "session_id": "old-client", "revision": 12,
           "result_data": {"reason": "no_safe_ascent", "observation": past}}
    ledger = {"stage": "S5", "cognitive_signal": "REPEATED_FAILURE", "action_history": [row]}
    step, index = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert index is None and step.verify["site"] == "s5_supply_ascent_detour"
    assert step.arguments["connected_route"] and step.arguments["avoid_positions"] == [{"x": 116, "y": 56, "z": 109}]
    key = late_method_key("S5", step)
    assert interrupt_plan("S5", state, ledger, step, key).options == {"detour_wet_ceiling": step}
    ledger["action_history"].append({"tool": step.tool, "expected_condition": step.verify, "receipt_confirmed": True,
                                     "status": "failed", "baseline_position": position, "method_key": key})
    original = choose_s5_action(state, ledger)
    assert prepare_late_action(*original, state, ledger)[0] != step


def test_s5_supply_ascent_archives_verified_dry_displacement(tmp_path):
    origin = {"x": 115.5, "y": 56, "z": 112.5}
    destination = {"x": 126.5, "y": 52, "z": 107.5}
    state = {**world(obsidian=7), "position": destination, "revision": 5, "session_id": "bridge",
             "surface_access": {"covered_footing": True}}
    store = TaskStore(tmp_path / "ascent.db")
    store.initialize()
    try:
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: state)
        supervisor.task_id = store.create_task("继续找黑曜石", "S5").id
        supervisor.state = supervisor._new_state()
        condition = {"type": "surface_ascent_relocation", "min_distance": 8, "site": "s5_supply_ascent_detour"}
        pending = {"action_id": "away-from-wet-ceiling", "status": "succeeded", "tool": "explore_mining_site",
                   "session_id": "bridge", "revision": 4, "receipt_confirmed": True,
                   "arguments": {"avoid_positions": [origin]}, "baseline_position": origin, "expected_condition": condition}
        data = {"observation": state, "relocation": {"origin": origin, "destination": destination}}
        wet = {**state, "surface_access": {"in_water": True}}
        assert not supervisor._verify_pending_method_condition(condition, wet, pending, "succeeded", {**data, "observation": wet})[0]
        assert supervisor._verify_pending_method_condition(condition, state, pending, "succeeded", data)[0]
        pending["result_data"] = data
        supervisor._advance_after_success(pending, data)
        supervisor._advance_after_success(pending, data)
        assert [item["action_id"] for item in supervisor.state["action_history"]] == [pending["action_id"]]
    finally:
        store.close()


@pytest.mark.parametrize("status", ["preempted", "blocked", "failed"])
def test_s5_resumes_unfinished_build_only_at_receipted_site(tmp_path, status):
    state = world(obsidian=4, flint_and_steel=1, mutton=4)
    state.update(position={"x": 1, "y": 64, "z": 1}, alive=True)
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    supervisor.state = {"method_index": 5}
    entry = {"tool": "make_nether_portal", "status": status, "receipt_confirmed": True}
    assert not supervisor._late_action_recovery(entry, state)
    site = {"dimension": "minecraft:overworld", "axis": "x", "origin": {"x": 2, "y": 64, "z": 1}}
    entry["result_data"] = {"portal_site": site}
    assert supervisor._late_action_recovery(entry, state)
    step, index = choose_s5_action(state, supervisor.state)
    assert index == 5 and step.arguments == {"resume_site": site}


def test_s5_relocates_only_after_receipted_prebuild_failure(tmp_path):
    state = world(obsidian=10, flint_and_steel=1, diamond_pickaxe=1, cooked_beef=4)
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    supervisor.state = {"method_index": 5}
    entry = {"tool": "make_nether_portal", "action_id": "portal", "status": "blocked", "receipt_confirmed": True}
    pos = dict(state["position"])
    legacy = {**entry, "result_detail": "附近没有足够大的空地放下下界门框"}
    assert not supervisor._late_action_recovery(legacy, state)
    receipt = {**entry, "arguments": {"resume_site": {}}, "terminal_observation": {"position": pos}}
    supervisor.state["action_history"] = [receipt]
    assert not supervisor._late_action_recovery(legacy, state)
    receipt["arguments"] = {}
    assert supervisor._late_action_recovery(legacy, state)
    entry["result_data"] = {"portal_search": {"outcome": "no_site_before_build", "position": pos}}
    assert not supervisor._late_action_recovery({**entry, "status": "unknown"}, state)
    assert supervisor._late_action_recovery(entry, state)
    assert supervisor.state["s5_portal_search_stops"] == [pos]
    step, _ = choose_s5_action(state, supervisor.state)
    assert step.verify["type"] == "s5_portal_relocation"
    state["surface_access"] = {"exit": {**pos, "y": pos["y"] + 8}}
    step, _ = choose_s5_action(state, supervisor.state)
    assert step.tool == "goto"
    state["position"] = step.arguments
    assert choose_s5_action(state, supervisor.state)[0].tool == "make_nether_portal"


def test_late_supply_climbs_in_short_verified_segments_before_dawn():
    state = world()
    state.update(position={"x": 0, "y": -10, "z": 0}, is_day=False,
                 shelter={"position": {"x": 40, "y": 67, "z": 0}, "size": 4})
    ledger = {}
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "goto" and step.arguments == {"x": 6, "z": 0, "y": -2}
    assert step.verify["target"] == step.arguments
    state["position"]["y"] = 53
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step is None and ledger["late_game_wait_reason"]


def test_daytime_hunt_uses_observed_surface_above_a_cave_at_normal_surface_elevation():
    state = world()
    state.update(position={"x": -33, "y": 62, "z": 105},
                 surface_access={"sky_light": 0, "exit": {"x": -33, "y": 79, "z": 105}})
    ledger = {"stage": "S5", "counters": {"method_failures": {"s5:goto:default": 3}}}
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "goto" and step.arguments["y"] == 79
    key = late_method_key("S5", step)
    assert key == "s5:surface_exit:-5:19:13"
    ledger["counters"]["method_failures"][key] = 1
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "strip_mine" and step.verify["y"] == 68
    ledger["counters"]["method_failures"][late_method_key("S5", step)] = 1
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.arguments["clear_by_hand"] and step.verify["y"] == 64
    assert late_method_key("S5", step) == "s5:ascent:62:hand"
    state["surface_access"] = {"sky_light": 15, "exit": None}
    assert prepare_late_action(*choose_s5_action(state, {}), state, {})[0].tool == "hunt_animal"


def test_s5_shelter_exit_does_not_accept_feet_below_the_surface():
    state = world()
    state.update(position={"x": -8.7, "y": 77.001, "z": 96.49},
                 surface_access={"sky_light": 15, "exit": {"x": -9, "y": 79, "z": 96}})
    ledger = {"stage": "S5", "s5_rebuilding_field_gear": True}
    route, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert route.tool == "goto" and route.arguments["exact_surface"] is True
    assert not Verifier().check(route.verify, state)[0]
    state["position"]["y"] = 79
    assert Verifier().check(route.verify, state)[0]


def test_s5_can_start_a_verified_ascent_when_the_shelter_is_far_from_the_mine():
    state = world(iron_ingot=1)
    state.update(position={"x": 119.5, "y": -12, "z": -16.5}, is_day=False, food=16,
                 shelter={"position": {"x": 1, "y": 63, "z": 97}, "size": 4})
    ledger = {}
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "goto" and step.arguments == {"x": 115, "y": -4, "z": -12}
    assert step.verify["target"] == step.arguments
    assert not ledger.get("late_game_block_reason")
    ledger.update(stage="S5", counters={"method_failures": {"s5:goto:default": 3}})
    step, _ = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "strip_mine" and step.arguments["rise"] == 6
    assert step.verify == {"type": "min_height", "y": -6}
    assert late_method_key("S5", step) == "s5:ascent:-12"


def test_hunt_progress_counts_raw_meat_in_the_bridge_and_total_food_in_the_goal():
    state = world(obsidian=10, beef=1, bread=2)
    step, _ = choose_s5_action(state, {})
    assert step.arguments["count"] == 2
    assert step.verify["count"] == 4
    state.update(food=7, inventory={})
    step, _ = choose_s5_action(state, {})
    assert step.arguments["walk_only"] and step.arguments["radius"] == 24
    assert late_method_key("S5", step) == "s5:hunt_animal:walking:1"
    ledger = {"stage": "S5", "counters": {"method_failures": {"s5:hunt_animal:walking:1": 1}}}
    step, _ = prepare_late_action(step, None, state, ledger)
    assert step.arguments["walk_only"] and step.arguments["radius"] == 64
    assert late_method_key("S5", step) == "s5:hunt_animal:walking_wide:1"
    state.update(food=9)
    step, _ = choose_s5_action(state, {})
    assert late_method_key("S5", step, {"x": 148, "z": 162}) == "s5:hunt_animal:stock:1:area:2:2"
    assert late_method_key("S5", step, {"x": 97, "z": 60}) == "s5:hunt_animal:stock:1:area:1:0"


def test_s6_respects_existing_equipment_eyes_and_recipe_yields():
    state = world(cooked_beef=4, bow=1, arrow=60, feather=1, flint=1)
    step, index = choose_s6_action(state, {}, set())
    assert (step.tool, index) == ("prepare_bow_arrows", 3)
    state["inventory"].update(arrow=64, ender_eye=20, ender_pearl=4, blaze_powder=1, blaze_rod=2)
    step, index = choose_s6_action(state, {}, set())
    assert step.arguments == {"item": "blaze_powder", "count": 3}
    state["inventory"]["blaze_powder"] = 5
    step, index = choose_s6_action(state, {}, set())
    assert step.arguments == {"item": "ender_eye", "count": 4}


def test_s6_end_dimension_does_not_hunt_overworld_resources_after_arrows_are_spent():
    state = world("the_end", bow=1, arrow=7)
    assert choose_s6_action(state, {}, set())[0].tool == "fight_dragon"
    assert choose_s6_action(state, {}, {"ender_dragon_killed"})[0].tool == "return_home"


def test_s5_mining_waits_for_recovery_without_spending_another_mining_attempt():
    state = world(porkchop=1, diamond_pickaxe=1, water_bucket=1)
    state.update(health=8, food=18)
    step = StepSpec("采集黑曜石", "collect_obsidian", {"count": 2}, {})
    ledger = {}
    meal, _ = prepare_late_action(step, 4, state, ledger)
    assert meal.tool == "eat_if_hungry"
    state["food"] = 20
    assert prepare_late_action(step, 4, state, ledger) == (None, None)
    state["health"] = 14
    assert prepare_late_action(step, 4, state, ledger) == (step, 4)


def test_late_combat_eats_and_waits_for_health_before_reengaging():
    state = world("the_nether", cooked_beef=4)
    state.update(health=8, food=15)
    ledger = {}
    step, index = choose_s5_action(state, ledger)
    assert step.tool == "eat_if_hungry"
    assert step.verify == {"type": "food", "min": 16}
    state["food"] = 20
    step, index = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step is None and ledger["late_game_wait_reason"]
    state["health"] = 18
    step, index = prepare_late_action(*choose_s5_action(state, ledger), state, ledger)
    assert step.tool == "raid_fortress" and "late_game_wait_reason" not in ledger


def test_late_iron_repair_uses_deepslate_without_changing_real_inventory():
    state = world(raw_iron=1, cobbled_deepslate=8, crafting_table=1)
    step = ingot_dependency(state["inventory"], 1)
    assert step.tool == "craft" and step.arguments["item"] == "furnace"
    assert "cobblestone" not in state["inventory"]
    state["inventory"].pop("cobbled_deepslate")
    state["inventory"]["wooden_pickaxe"] = 1
    state["position"]["y"] = -20
    step, _ = prepare_late_action(ingot_dependency(state["inventory"], 1), None, state, {})
    assert step.arguments["block"] == "deepslate"
    assert step.verify["items"] == {"cobbled_deepslate": 8}


@pytest.mark.asyncio
async def test_s6_frames_found_continues_to_end_dragon_and_return(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S6", "S6")
    state = world(cooked_beef=4, bow=1, arrow=64, ender_eye=12)
    calls = []

    async def dispatch(tool, args, timeout_s=0, **kwargs):
        calls.append(tool)
        events = []
        if tool == "activate_end_portal":
            state["dimension"] = "the_end"
            state["inventory"]["ender_eye"] = 0
        elif tool == "fight_dragon":
            state["inventory"]["arrow"] = 7
            events = ["ender_dragon_killed"]
        elif tool == "return_home":
            state["dimension"] = "overworld"
        else:
            raise AssertionError(tool)
        state["revision"] += 1
        return ActionResult(kwargs["action_id"], True, status="succeeded", detail="确定性世界替身",
                            data={"observation": deepcopy(state), "events": events})

    supervisor = GoalSupervisor(GOALS["S6"], store, dispatch, lambda: state)
    saved = supervisor._new_state()
    saved.update(method_index=7, stronghold_search={"schema_version": 1, "phase": "frames_found", "search_id": "located"})
    store.save_goal_state(task.id, saved)
    result = await supervisor.run(task.id, resume=True)
    assert result["status"] == "done", result
    assert calls == ["activate_end_portal", "fight_dragon", "return_home"]
    store.close()


def test_s5_unfed_dusk_hunter_may_only_seek_a_short_ground_camp():
    from types import SimpleNamespace

    from voxkin.agent.goal_dispatch import ActionPlan
    from voxkin.agent.goal_runtime import GoalRuntime
    from voxkin.agent.late_game_methods import s5_hungry_ground_camp

    state = world(wooden_sword=1, dirt=4, oak_log=2, stick=4, crafting_table=1)
    state.update(session_id="live", revision=75, world_id="paper:camp", day=9, time=11821, food=8, health=20,
                 on_fire=False, is_day=True, nearby_food_animal=False, shelter_position_inside=False,
                 surface_access=dict(sky_light=15, dry_footing=True, settled_dry_footing=True),
                 overworld_search_hostiles=[], overworld_mining_hostiles=[])
    ledger = dict(stage="S5", s5_rebuilding_field_gear=True, counters={"method_failures": {}})
    hunt, index = choose_s5_action(state, ledger)
    camp, _ = prepare_late_action(hunt, index, state, ledger)
    assert camp == s5_hungry_ground_camp(state, ledger) and camp.tool == "make_shelter"
    assert camp.arguments == {"size": 3, "ground_only": True, "use_ground": True}
    assert camp.verify["type"] == "sealed_camp"
    key = late_method_key("S5", camp)
    plan = ActionPlan(camp, key, None)
    assert s5_hungry_ground_camp(dict(state, food=11), ledger) == camp
    for change in ({"overworld_search_hostiles":["zombie"]}, {"overworld_mining_hostiles":["zombie"]},
                   {"executor":{"safety_active":True}}, {"health":13}, {"food":0}, {"food":12},
                   {"inventory":{"dirt":3}}, {"inventory":{"bamboo_planks":4}}, {"inventory":{"granite":4}},
                   {"inventory":dict(state["inventory"],apple=1)},
                   {"surface_access":dict(state["surface_access"],in_water=True)}, {"time":9000},
                   {"is_day":False,"resource_sites":{"sleep_bed":{"x":1}}}, {"on_fire":True},
                   {"dimension":"the_nether"}, {"shelter_position_inside":True}):
        fresh = dict(state, **change)
        assert s5_hungry_ground_camp(fresh, ledger) is None, change
        runtime = SimpleNamespace(_strategy_selection=None, _stop_requested=False, state=ledger,
                                  state_provider=lambda: fresh)
        assert GoalRuntime._admit_step(runtime, plan) == "retry", change
    ledger["counters"]["method_failures"][key] = 1
    assert s5_hungry_ground_camp(state, ledger) is None
