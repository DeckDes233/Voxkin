from __future__ import annotations

from copy import deepcopy

import pytest

from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goals import goal_for_stage


def wounded_scene():
    # 脱敏自 HONOR run_07 的终态回执，保留相对敌距、生命与可通行地形。
    return {
        "session_id": "fixture", "revision": 9, "alive": True, "ready": True,
        "dimension": "overworld", "is_day": False, "health": 4, "food": 13,
        "position": {"x": 0.5, "y": 70, "z": 0.5},
        "overworld_search_hostiles": [{"name": "骷髅", "distance": 1.56}, {"name": "骷髅", "distance": 2.05}],
        "surface_access": {"dry_footing": True, "connected_land": True, "sky_light": 15},
        "shelter": {"position": {"x": 0, "y": 70, "z": 0}, "inside": False, "size": 3, "sealed": False},
        "executor": {"safety_active": False, "safety_handoff_pending": False},
        "inventory": {"white_wool": 3, "mutton": 3},
    }


def policy(checkpoint):
    return StageGoalPolicy(goal_for_stage("S2", budget_mode="adaptive"), checkpoint)


def retreat_receipt(action, *, covered=False, revision=10, point=None):
    return {
        "session_id": "fixture", "revision": 9, "receipt_confirmed": True,
        "status": "succeeded" if covered else "blocked", "expected_condition": action.verify,
        "result_data": {
            "effects": {"cover_reached": covered},
            "observation": {
                "session_id": "fixture", "revision": revision,
                "dimension": "overworld",
                "position": point or {"x": 0.5, "y": 70, "z": 0.5},
            },
        },
    }


@pytest.mark.parametrize("enemy", [None, "zombie"])
def test_wounded_s2_in_fireline_or_melee_seeks_cover_without_eating(enemy):
    world = wounded_scene()
    if enemy:
        world["overworld_search_hostiles"] = [{"name": enemy, "distance": 2.0}]
        world["overworld_archer_exposed"] = False
    checkpoint = {"task_id": 3, "counters": {"actions": 97, "method_failures": {"s2:eat_if_hungry:default": 8}}}
    original_budget = deepcopy(checkpoint["counters"])
    choice = policy(checkpoint).choose(world, set())
    assert choice.step.tool == "flee_low_health"
    assert choice.step.verify["s2_meal_route"] == "cover"
    assert checkpoint["task_id"] == 3 and checkpoint["counters"] == original_budget


def test_s2_switches_to_newly_observed_shelter_after_same_spot_cover_fails():
    world = wounded_scene()
    checkpoint = {}
    agent = policy(checkpoint)
    escape = agent.choose(world, set()).step
    checkpoint["action_history"] = [retreat_receipt(escape)]
    world["revision"] = 10
    wait = agent.choose(world, set())
    assert wait.step is None and "安全掩护" in wait.wait_reason

    world["shelter"] = {"position": {"x": 4, "y": 69, "z": 0}, "inside": False, "size": 4, "sealed": True}
    shelter = agent.choose(world, set())
    assert shelter.step.tool == "goto"
    assert shelter.step.arguments == {"x": 3, "y": 70, "z": -1, "dry_only": True}
    assert shelter.step.verify["type"] == "inside_shelter"

    world["shelter"]["inside"] = True
    world["revision"] = 11
    world["position"] = {"x": 3.5, "y": 70, "z": -0.5}
    world["overworld_archer_exposed"] = False
    meal = agent.choose(world, set()).step
    assert meal.tool == "eat_if_hungry" and meal.arguments["threshold"] == 18
    world["overworld_archer_exposed"] = True
    assert agent.choose(world, set()).step.tool == "flee_low_health"


def test_s2_requires_new_clear_observation_after_retreat_and_checks_even_one_exposed_archer():
    world = wounded_scene()
    world.update(overworld_search_hostiles=[], overworld_archer_exposed=True)
    checkpoint = {}
    agent = policy(checkpoint)
    retreat = agent.choose(world, set()).step
    assert retreat.tool == "flee_low_health"
    checkpoint["action_history"] = [retreat_receipt(retreat)]

    world["overworld_archer_exposed"] = False
    assert agent.choose(world, set()).step is None
    world["revision"] = 10
    assert agent.choose(world, set()).step.tool == "eat_if_hungry"


def test_s2_eats_at_confirmed_dry_cover_only_while_all_archer_rays_are_clear():
    world = wounded_scene()
    checkpoint = {}
    agent = policy(checkpoint)
    retreat = agent.choose(world, set()).step
    cover = {"x": 4.5, "y": 70, "z": 2.5}
    checkpoint["action_history"] = [retreat_receipt(retreat, covered=True, point=cover)]
    world.update(revision=10, position=cover, overworld_archer_exposed=False,
                 overworld_search_hostiles=[{"name": "骷髅", "distance": 9.0}])
    assert agent.choose(world, set()).step.tool == "eat_if_hungry"
    world["overworld_archer_exposed"] = True
    assert agent.choose(world, set()).step.tool == "flee_low_health"


def test_s2_prioritizes_safety_owner_and_swimming_then_eats_in_safe_daylight():
    world = wounded_scene()
    agent = policy({})
    world["surface_access"].update(in_water=True, open_water=True)
    world["executor"]["safety_handoff_pending"] = True
    assert agent.choose(world, set()).step is None
    world["executor"]["safety_handoff_pending"] = False
    assert agent.choose(world, set()).step.tool == "swim_out"
    world["surface_access"]["in_water"] = False
    world.update(is_day=True, overworld_search_hostiles=[], overworld_archer_exposed=False)
    assert agent.choose(world, set()).step.tool == "eat_if_hungry"


def test_full_health_hungry_s2_checks_cover_without_faking_a_retreat():
    world = wounded_scene()
    world.update(health=20, food=7, overworld_archer_exposed=True, overworld_search_hostiles=[])
    checkpoint = {}
    agent = policy(checkpoint)
    escape = agent.choose(world, set()).step
    assert escape.tool == "flee_low_health"
    assert escape.arguments == {"threshold": 20, "for_meal": True}

    world.update(revision=10, overworld_archer_exposed=False,
                 overworld_search_hostiles=[{"name": "zombie", "distance": 10.0}])
    receipt = retreat_receipt(escape)
    receipt.update(status="succeeded")
    receipt["result_data"].update(reason="retreat_verified", effects={"retreated": False, "cover_reached": False})
    checkpoint["action_history"] = [receipt]
    assert agent.choose(world, set()).step is None

    receipt["result_data"].update(reason="meal_site_clear", observed={"meal_site_safe": True})
    assert agent.choose(world, set()).step.tool == "eat_if_hungry"
