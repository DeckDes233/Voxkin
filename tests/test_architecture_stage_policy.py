from copy import deepcopy

import pytest

from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.goals import GOALS
from voxkin.agent.runner import StepSpec as LegacyStepSpec
from voxkin.agent.s5_fortress_policy import FortressSurveyProgress, plan_fortress_scout
from voxkin.agent.s5_obsidian_policy import ObsidianRouteProgress, inspect_obsidian_site, plan_obsidian_route
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.tasks import TaskStore


@pytest.fixture(autouse=True)
def prohibit_execution_and_storage(monkeypatch):
    def unexpected_io(*args, **kwargs):
        pytest.fail("阶段路线规划期间调用了动作派发或任务存储")

    monkeypatch.setattr(ActionDispatcher, "dispatch", unexpected_io)
    monkeypatch.setattr(ActionDispatcher, "dispatch_result", unexpected_io)
    monkeypatch.setattr(TaskStore, "__init__", unexpected_io)
    monkeypatch.setattr(TaskStore, "events", unexpected_io)


def test_fortress_scout_returns_a_scoped_route_from_supplied_evidence():
    origin = {"x": 8, "y": 81, "z": 21}
    key = "s5:raid_fortress:default"
    chunk_key = f"{key}:chunk:0:1"
    history = ({
        "method_key": chunk_key,
        "status": "blocked",
        "result_data": {"fortress_evidence": {"route": {"origin": origin, "attempted_waypoints": 0}}},
    },)
    progress = FortressSurveyProgress(history, {chunk_key: 3}, None, (), 3)
    world = {
        "position": origin, "dimension": "the_nether", "nether_portal_bank": "north",
        "health": 20, "food": 20, "inventory": {"iron_pickaxe": 1},
    }
    scout = StepSpec("侦察", "raid_fortress", {"scout_only": True}, {})
    original = deepcopy((world, progress, scout))

    step, method_key = plan_fortress_scout(scout, world, key, progress)

    assert step.tool == "strip_mine"
    assert step.arguments == {"rise": 4, "direction": "north"}
    assert method_key == f"{chunk_key}:bank:north:81"
    assert (world, progress, scout) == original
    assert LegacyStepSpec is StepSpec


def test_obsidian_reports_the_avoided_site_and_region_change():
    position = {"x": 0, "y": -54, "z": 0}
    history = ({
        "tool": "collect_obsidian", "status": "partial", "receipt_confirmed": True,
        "result_detail": "静止岩浆源耗尽", "terminal_observation": {"position": position},
    },)
    completed = tuple(f"s5:lava_bypass:0:-7:cell:0:0:{direction}" for direction in ("east", "north", "west", "south"))
    failures = {"s5:lava_bypass:0:-54:cell:0:0:over_ledge": 1}
    progress = ObsidianRouteProgress(history, failures, 0, None, None, None, None, completed)
    world = {"position": position, "inventory": {"water_bucket": 1}, "surface_access": {"sky_light": 0}}
    sites = []
    original = deepcopy((world, progress))
    request = StepSpec("收集黑曜石", "collect_obsidian", {}, {})

    evidence = inspect_obsidian_site(world, history, sites, failures)
    plan = plan_obsidian_route(request, world, "s5:obsidian", evidence, progress)

    assert evidence.avoid_positions == [position]
    assert plan.wet_region == 0
    assert plan.step.tool == "explore_mining_site"
    assert plan.step.arguments["avoid_positions"] == [position]
    assert plan.method_key == "s5:obsidian_relocate:0:-7"
    assert sites == [] and (world, progress) == original


def test_obsidian_route_cursor_changes_only_when_stage_applies_the_plan():
    near = {"x": 0, "y": 30, "z": 0}
    high = {"x": 1, "y": 36, "z": 6}
    trip = {"source_id": "cast", "closed": False, "departed": True, "outward": [near, high]}
    world = {
        "dimension": "overworld", "ready": True, "alive": True, "is_day": True,
        "position": high, "health": 20, "food": 20, "overworld_mining_hostiles": [],
        "surface_access": {"sky_light": 15},
        "inventory": {"water_bucket": 1, "diamond_pickaxe": 1, "flint_and_steel": 1, "cooked_beef": 8},
    }
    progress = ObsidianRouteProgress((), {}, 0, trip, None, None, None, ())
    request = StepSpec("收集黑曜石", "collect_obsidian", {}, {})
    evidence = inspect_obsidian_site(world, (), (), {})

    plan = plan_obsidian_route(request, world, "s5:obsidian", evidence, progress)

    assert plan.step.arguments == {**near, "obsidian_return": True}
    assert plan.method_key == "s5:obsidian_return:cast:0:30:0"
    assert plan.return_index == 0 and "return_index" not in trip

    checkpoint = {"stage": "S5", "s5_obsidian_trip_restored": True, "s5_obsidian_trip": trip}
    decision = StageGoalPolicy(GOALS["S5"], checkpoint).choose(world, set())

    assert decision.step == plan.step and decision.method_key == plan.method_key
    assert decision.step_index is None
    assert checkpoint["s5_obsidian_trip"]["return_index"] == 0
