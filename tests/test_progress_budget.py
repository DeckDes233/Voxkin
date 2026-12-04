import asyncio
from dataclasses import asdict, replace
import time

import pytest

from voxkin.agent.cognitive_recovery import FORTRESS_PASSAGE
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.actions import ActionError
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.progress_budget import observe_progress, observe_s5_rebuild_baseline, record_action_progress, reopen_s2_survival_window, s2_wool_recovery_ready
from voxkin.agent.progress_monitor import initialize_monitor, record_terminal, restore_s4_retreat_window, review
from voxkin.agent.runner import StepSpec
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def world(revision=1, *, x=0, inventory=None):
    return {
        "session_id": "dev", "revision": revision, "ready": True, "alive": True, "health": 20, "food": 20,
        "dimension": "overworld", "position": {"x": x, "y": 64, "z": 0},
        "is_day": True, "surface_access": {"connected_land": True},
        "inventory": inventory or {}, "executor": {"active_action_id": None, "safety_active": False},
    }


def adaptive_state(stage="S3"):
    budget = goal_for_stage(stage, budget_mode="adaptive").budget
    return {"stage": stage, "budget": asdict(budget), "counters": {"actions": 0}, "deadline_at": 1800.0}


def test_only_explicit_adaptive_mode_changes_stage_budget():
    for stage, fixed in GOALS.items():
        assert goal_for_stage(stage) is fixed
        assert goal_for_stage(stage, budget_mode="acceptance") is fixed
        assert fixed.budget.max_actions == (48 if stage == "S2" else 120)
        assert fixed.budget.max_elapsed_s == (1800 if stage == "S2" else 14400)
        adaptive = goal_for_stage(stage, budget_mode="adaptive")
        assert adaptive.acceptance == fixed.acceptance
        assert adaptive.budget.max_actions == 24
        assert adaptive.budget.max_attempts_per_method == fixed.budget.max_attempts_per_method
    with pytest.raises(ValueError):
        goal_for_stage("S0", budget_mode="unknown")


def test_only_fresh_material_highs_extend_the_idle_window():
    state = adaptive_state()
    observe_progress(state, world(inventory={"raw_iron": 2}), 10)
    timer = state["progress_watchdog"]
    state["counters"]["actions"] = 21
    observe_progress(state, world(2, inventory={"raw_iron": 3}), 100)
    assert timer["action_limit"] == 45
    assert state["deadline_at"] == 1900
    for report in (
        world(2, inventory={"raw_iron": 4}), world(3), world(4, inventory={"raw_iron": 3}),
        dict(world(5, inventory={"raw_iron": 4}), alive=False),
        world(6, inventory={"feather": 64}),
    ):
        observe_progress(state, report, 110)
    assert timer["action_limit"] == 45
    assert state["deadline_at"] == 1900
    state["counters"]["actions"] = 40
    observe_progress(state, world(7, inventory={"raw_iron": 100}), 120)
    observe_progress(state, world(8, inventory={"raw_iron": 101}), 140)
    assert timer["action_limit"] == 64
    assert state["deadline_at"] == 1920


def test_region_jitter_revisits_and_endless_wandering_are_bounded():
    state = adaptive_state()
    observe_progress(state, world(x=31), 1)
    timer = state["progress_watchdog"]
    for revision, x in enumerate((32, 70, 31, 70, 110, 160, 220, 260), 2):
        state["counters"]["actions"] = revision
        observe_progress(state, world(revision, x=x), revision)
    assert timer["exploration_credits"] == 3
    assert len(timer["regions"]) == 4
    assert timer["action_limit"] == 7 + 24
    observe_progress(state, world(10, x=260, inventory={"raw_iron": 1}), 20)
    assert timer["exploration_credits"] == 0
    assert timer["last_progress"] == "milestone:raw_iron"


def test_late_game_search_evidence_keeps_total_even_beyond_120_actions():
    state = adaptive_state("S6")
    observe_progress(state, world(), 1)
    for revision, layers in enumerate(range(8, 57, 8), 2):
        state["counters"]["actions"] += 20
        state["stronghold_search"] = {"phase": "descend", "descent": {"layers_completed": layers}}
        observe_progress(state, world(revision), revision)
    timer = state["progress_watchdog"]
    assert state["counters"]["actions"] == 140
    assert timer["action_limit"] == 164
    state["stronghold_search"]["descent"]["layers_completed"] = 8
    observe_progress(state, world(10), 100)
    assert state["deadline_at"] == 1808


def test_method_credit_requires_a_confirmed_fresh_physical_search():
    state = adaptive_state()
    observe_progress(state, world(), 1)
    state["counters"]["actions"] = 20
    pending = {"tool": "explore_mining_site", "session_id": "dev", "revision": 3,
               "expected_condition": {"type": "s3_wood_relocation"}}
    data = {"observation": world(4), "attempted_positions": [{"x": 4, "y": 64, "z": 0}]}
    timer = state["progress_watchdog"]
    record_action_progress(state, pending, data, 10)
    pending["receipt_confirmed"] = True
    for invalid in (dict(data, observation=world(3)), dict(data, attempted_positions=[{}]),
                    dict(data, observation=dict(world(4), session_id="other"))):
        record_action_progress(state, pending, invalid, 10)
    assert timer["action_limit"] == 24
    record_action_progress(state, pending, data, 11)
    record_action_progress(state, dict(pending, method_key="same:site:999"), data, 12)
    assert timer["exploration_credits"] == 1
    assert timer["action_limit"] == 44
    assert state["deadline_at"] == 1811


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [("acceptance", "blocked"), ("adaptive", "done")])
async def test_supervisor_renews_only_the_adaptive_window(tmp_path, mode, expected):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    observed = world(inventory={"oak_log": 3, "stick": 2})
    called = []

    async def dispatch(tool, arguments, timeout_s=0, *, action_id, **kwargs):
        assert tool == "craft"
        item = arguments["item"]
        called.append(item)
        inv = observed["inventory"]
        if item == "oak_planks":
            inv["oak_log"] -= 1
            inv["oak_planks"] = inv.get("oak_planks", 0) + 4
        else:
            inv["oak_planks"] -= 4 if item == "crafting_table" else 3
            inv[item] = 1
        observed["revision"] += 1
        return ActionResult(action_id, True, status="succeeded", data={"observation": observed.copy()})

    goal = goal_for_stage("S0", budget_mode=mode)
    goal = replace(goal, budget=replace(goal.budget, max_actions=2))
    supervisor = GoalSupervisor(goal, store, dispatch, lambda: observed)
    result = await supervisor.run(task.id)
    saved = store.load_goal_state(task.id)
    assert result["status"] == expected, result
    if mode == "adaptive":
        assert called == ["oak_planks", "crafting_table", "oak_planks", "wooden_pickaxe"]
        assert saved["counters"]["actions"] == 4
    else:
        assert saved["block_reason"] == "budget_actions"
        assert "progress_watchdog" not in saved
    store.close()


def monitored(stage="S5"):
    state = adaptive_state(stage)
    state["created_at"] = 0
    initialize_monitor(state)
    observe_progress(state, world(), 0)
    return state


@pytest.mark.parametrize(("evidence", "milestone"), [
    ({"inventory": {"white_wool": 3}}, "wool"),
    ({"inventory": {"blue_bed": 1}}, "bed"),
    ({"shelter": {"position": {"x": 0, "y": 64, "z": 0}, "size": 4, "sealed": True},
      "nearby_beds": [{"x": 0, "y": 65, "z": 0}]}, "shelter_bed"),
])
def test_new_wool_recovery_evidence_renews_only_the_local_window(evidence, milestone):
    state = monitored("S2")
    blocked_world = world(201)
    if milestone == "shelter_bed":
        blocked_world["shelter"] = evidence["shelter"]
    observe_progress(state, blocked_world, 1)
    state.update(status="blocked", block_reason="budget_recovery_exhausted", last_observation=blocked_world,
                 deadline_at=10)
    state["counters"].update(actions=20, attempts={"hunt_material": 15})
    monitor = state["autonomy"]
    monitor.update(objective="wool", phase="SUSPENDED", reason="budget_recovery_exhausted",
                   review_reason="STAGNATION", escalations=2, dispatches=20, local_recoveries=1,
                   ineffective_actions=15)
    watchdog = state["progress_watchdog"]
    watchdog["action_limit"] = 20
    hard_deadline = monitor["hard_deadline_at"]
    hard_actions = state["budget"]["hard_actions"]
    verified_progress = monitor["verified_progress"]
    original_counts = ("dispatches", "escalations", "local_recoveries", "ineffective_actions")

    assert s2_wool_recovery_ready(state, {**world(201), **evidence}) is False
    observation = {**world(202), **evidence}
    assert s2_wool_recovery_ready(state, observation) is True
    state["status"] = "active"
    monitor["phase"] = "STAGNATING"
    observe_progress(state, observation, 11)
    assert review(state, observation, 11) == ("", None)
    assert watchdog["last_progress"] == f"milestone:{milestone}"
    assert 20 < watchdog["action_limit"] <= hard_actions
    assert 10 < state["deadline_at"] <= hard_deadline
    assert monitor["verified_progress"] == verified_progress + 1 and monitor["review_reason"] == ""
    assert tuple(monitor[key] for key in original_counts) == (20, 2, 1, 15)
    assert state["counters"] == {"actions": 20, "attempts": {"hunt_material": 15}}
    assert monitor["hard_deadline_at"] == hard_deadline
    assert state["budget"]["hard_actions"] == hard_actions
    assert review(state, observation, hard_deadline) == ("budget_hard_limit", None)

    state["status"] = "blocked"
    assert s2_wool_recovery_ready(state, {**world(203), **evidence}) is False


def test_an_unsealed_or_outside_bed_does_not_resume_wool_recovery():
    state = monitored("S2")
    state.update(status="blocked", block_reason="budget_recovery_exhausted", last_observation=world())
    state["autonomy"]["failed_tool"] = "shear_sheep"
    shelter = {"position": {"x": 0, "y": 64, "z": 0}, "size": 4, "sealed": False}
    observation = {**world(2), "shelter": shelter, "nearby_beds": [{"x": 0, "y": 65, "z": 0}]}
    assert s2_wool_recovery_ready(state, observation) is False
    shelter["sealed"] = True
    observation["nearby_beds"] = [{"x": 3, "y": 65, "z": 0}]
    assert s2_wool_recovery_ready(state, observation) is False


@pytest.mark.parametrize("reason", ["budget_recovery_exhausted", "budget_method_attempts", "preemption_budget"])
def test_wool_revisit_uses_fresh_safe_ground_without_granting_hard_budget(reason):
    state = monitored("S2")
    origin = {**world(201), "position": {"x": 9, "y": 65, "z": 3}}
    observe_progress(state, origin, 1)
    state.update(status="blocked", block_reason=reason, last_observation=origin, deadline_at=10)
    monitor = state["autonomy"]
    monitor.update(objective="wool", phase="SUSPENDED", review_reason="NAV_LIVELOCK",
                   ineffective_actions=24, dispatches=20, escalations=2)
    state["counters"]["actions"] = 20
    hard_deadline, hard_actions = monitor["hard_deadline_at"], state["budget"]["hard_actions"]
    observation = {**world(202), "position": {"x": 48, "y": 70, "z": 3}, "is_day": True,
                   "overworld_search_hostiles": [],
                   "surface_access": {"dry_footing": True, "connected_land": True}}
    assert s2_wool_recovery_ready(state, {**observation, "is_day": False}) is False
    assert s2_wool_recovery_ready(state, {**observation, "overworld_search_hostiles": [{}]}) is False
    assert s2_wool_recovery_ready(state, {**observation, "position": origin["position"]}) is False
    assert s2_wool_recovery_ready(state, observation) is True

    reopen_s2_survival_window(state, observation, 11)
    assert state["s2_wool_search_region"] == 1
    assert review(state, observation, 11) == ("", None)
    assert state["progress_watchdog"]["action_limit"] == 24
    assert (monitor["verified_progress"], monitor["ineffective_actions"], monitor["escalations"]) == (0, 24, 2)
    assert (monitor["hard_deadline_at"], state["budget"]["hard_actions"]) == (hard_deadline, hard_actions)
    reopen_s2_survival_window(state, observation, hard_deadline)
    assert state["s2_wool_search_region"] == 1
    assert review(state, observation, hard_deadline) == ("budget_hard_limit", None)


def test_s5_verified_rebuild_can_reach_predeath_stock_only_once():
    state = monitored("S5")
    observe_progress(state, {**world(2), "inventory": {"iron_pickaxe": 1}}, 2)
    observe_s5_rebuild_baseline(state, {**world(3), "inventory": {}})
    monitor = state["autonomy"]
    verified = monitor["verified_progress"]
    state["counters"]["actions"] = 25
    observe_progress(state, {**world(4), "inventory": {"iron_pickaxe": 1}}, 4)
    assert state["progress_watchdog"]["last_progress"] == "rebuild:iron_pickaxe"
    assert monitor["verified_progress"] == verified + 1
    observe_progress(state, {**world(5), "inventory": {}}, 5)
    observe_progress(state, {**world(6), "inventory": {"iron_pickaxe": 1}}, 6)
    assert monitor["verified_progress"] == verified + 1


def test_wool_search_progress_requires_a_truly_new_scanned_chunk():
    # _02 实机的找羊接续坐标，Bridge 回执在本测试中为替身。
    start = {"x": -43.450, "y": 64, "z": -28.5}
    frontier = {"x": -61.270, "y": 69, "z": -28.508}
    state = monitored("S2")
    watchdog, monitor = state["progress_watchdog"], state["autonomy"]
    watchdog.update(action_limit=20, exploration_credits=3)
    monitor.update(objective="wool", dispatches=20, escalations=2, review_reason="STAGNATION")
    state["counters"].update(actions=20, method_failures={"wool": 7})
    hard_deadline, hard_actions = monitor["hard_deadline_at"], state["budget"]["hard_actions"]

    def scout(revision, points, *, started=True):
        receipt = {
            **world(revision), "position": points[-1],
            "surface_access": {"connected_land": True, "sky_light": 15},
        }
        pending = {
            "action_id": str(revision), "tool": "hunt_material", "arguments": {"item": "wool"},
            "method_key": "wool", "receipt_confirmed": True, "session_id": "dev",
            "revision": revision - 1, "status": "partial", "baseline_position": start,
            "progress_before": monitor["verified_progress"],
        }
        data = {
            "observation": receipt, "admission": {"started": started},
            "resource_search": {"resource": "wool", "no_eligible_sheep": True,
                                "inventory_count": 0, "surveyed_positions": points},
        }
        record_action_progress(state, pending, data, revision)
        return receipt

    scout(2, [start])
    assert watchdog["action_limit"] == 20 and monitor["verified_progress"] == 0
    scout(3, [start, frontier], started=False)
    assert watchdog["wool_search_chunks"] == ["-3,-2"]
    receipt = scout(4, [start, frontier])
    assert monitor["verified_progress"] == 1 and watchdog["last_progress"] == "wool_search_coverage"
    assert watchdog["wool_search_chunks"] == ["-3,-2", "-4,-2"]
    assert review(state, receipt, 4) == ("", None)
    assert 20 < watchdog["action_limit"] <= hard_actions
    deadline = state["deadline_at"]
    scout(5, [start, {**frontier, "x": -62}])
    assert monitor["verified_progress"] == 1 and state["deadline_at"] == deadline
    assert state["counters"] == {"actions": 20, "method_failures": {"wool": 7}}
    assert monitor["dispatches"] == 20 and monitor["escalations"] == 2
    assert review(state, receipt, hard_deadline) == ("budget_hard_limit", None)


def terminal(state, revision, x, tool, args, *, verified, inventory=None):
    before = state["autonomy"]["verified_progress"]
    state["counters"]["actions"] += 1
    action = {"action_id": str(revision), "method_key": tool, "session_id": "dev", "revision": revision - 1,
              "tool": tool, "arguments": args, "receipt_confirmed": True, "started_at": revision - 1,
              "budget_phase": state["autonomy"]["phase"], "progress_before": before, "timeout_s": 60}
    record_action_progress(state, action, {"observation": world(revision, x=x, inventory=inventory)}, revision,
                           verified=verified)


def test_s5_only_new_confirmed_bridge_landings_renew_a_bounded_window():
    state = monitored()
    observe_progress(state, {**world(2), "dimension": "the_nether"}, 2)
    monitor = state["autonomy"]
    baseline = monitor["verified_progress"]
    hard = state["budget"]["hard_actions"]
    state["counters"]["method_failures"] = {"scout": 3, "collect_rods": 4}

    def cross(revision, x, direction=1, *, supports=True, visited=True):
        dest = x + 2 * direction
        position = lambda n: {"x": n, "y": 64, "z": 0}
        row = {"landed": position(dest), "departure": [[x, 64, 0], [x, 64, 1]],
               "arrival": [[dest, 64, 0], [dest, 64, 1]],
               "supports": [[x + direction, 63, 0, "cobblestone"]] if supports else []}
        route = {"dimension": "minecraft:the_nether", "origin": position(x), "crossings": [row],
                 "visited": [position(dest)] if visited else []}
        obs = {**world(revision, x=dest), "dimension": "the_nether"}
        pending = {"action_id": str(revision), "method_key": "scout", "tool": "raid_fortress", "arguments": {"scout_only": True},
                   "receipt_confirmed": True, "session_id": "dev", "revision": revision - 1,
                   "progress_before": monitor["verified_progress"], "baseline_position": position(x)}
        state["counters"]["actions"] += 1
        record_action_progress(state, pending, {"observation": obs, "fortress_evidence": {
            "dimension": "minecraft:the_nether", "route": route}}, revision)

    cross(3, 0, supports=False)
    cross(4, 0, visited=False)
    assert state["counters"]["method_failures"] == {"scout": 3, "collect_rods": 4}
    cross(5, 0)
    assert state["counters"]["method_failures"] == {"scout": 0, "collect_rods": 4}
    cross(6, 2, -1)
    cross(7, 0)
    assert monitor["verified_progress"] == baseline + 1
    assert monitor["ineffective_actions"] == 4
    assert state["progress_watchdog"]["last_progress"] == "fortress_new_bank"
    for revision, x in enumerate((2, 4, 6, 8, 10), 8):
        cross(revision, x)
    assert monitor["fortress_banks"]["credits"] == 3
    assert monitor["verified_progress"] == baseline + 3
    assert state["budget"]["hard_actions"] == hard


def test_s5_respawn_closes_only_the_old_nether_navigation_incident():
    state = monitored()
    state.update(last_death_at_action=4, cognitive_signal="REPEATED_SEQUENCE")
    monitor = state["autonomy"]
    monitor.update(phase="ESCALATING", review_reason="REPEATED_SEQUENCE", reason="REPEATED_SEQUENCE",
                   escalations=1, local_recoveries=1, recent_routes=[
                       {"route": ["minecraft:the_nether", "raid_fortress", "", [128, 28, 125], []]}])
    assert review(state, world(5), 5) == ("", None)
    assert monitor["escalations"] == 1 and monitor["local_recoveries"] == 1
    assert monitor["verified_progress"] == 0 and "cognitive_signal" not in state
    assert review(state, world(6), monitor["hard_deadline_at"]) == ("budget_hard_limit", None)


def test_repeated_routes_trigger_recovery_then_escalation():
    state = monitored()
    house = {"x": 50, "y": 64, "z": 0}
    for revision, x in enumerate((0, 8, 0, 8), 2):
        terminal(state, revision, x, "goto", house, verified=False)
    monitor = state["autonomy"]
    assert monitor["repeated_routes"] == 1 and monitor["first_livelock_s"] == 4
    assert monitor["target_distance"] == 42
    disposition, step = review(state, world(5, x=8), 5)
    assert disposition == "" and step.tool == "explore_mining_site"
    terminal(state, 6, 8, step.tool, step.arguments, verified=False)
    assert review(state, world(6, x=8), 6) == ("interrupt", None)
    assert monitor["phase"] == "ESCALATING" and monitor["local_recoveries"] == 1
    for revision in (7, 8):
        terminal(state, revision, 8, "goto", house, verified=False)
        code, _ = review(state, world(revision), revision)
    assert code == "budget_recovery_exhausted"
    assert monitor["escalations"] == 2


def test_stationary_mining_and_resource_specific_progress():
    state = monitored()
    for revision in range(2, 8):
        terminal(state, revision, 0, "strip_mine", {}, verified=True)
    monitor = state["autonomy"]
    assert monitor["repeated_routes"] == monitor["ineffective_actions"] == 0
    terminal(state, 8, 0, "hunt_material", {"item": "feather"}, verified=False)
    observe_progress(state, world(9, inventory={"bread": 4, "oak_log": 8}), 9)
    assert monitor["verified_progress"] == 0
    terminal(state, 10, 0, "hunt_material", {"item": "feather"}, verified=True, inventory={"feather": 1})
    assert monitor["verified_progress"] == 1 and monitor["phase"] == "PROGRESSING"


def test_stationary_route_failures_and_full_inventory_choose_storage():
    state = monitored()
    for revision in (2, 3, 4):
        terminal(state, revision, 0, "goto", {"x": 50, "y": 64, "z": 0}, verified=False)
    full = dict(world(4, inventory={"cobblestone": 640, "crafting_table": 1, "oak_log": 4}),
                resource_sites={}, inventory_free_slots=0)
    code, step = review(state, full, 4)
    assert state["autonomy"]["repeated_routes"] == 1
    assert code == "" and step.tool == "store_items"
    assert step.verify == {"type": "inventory_free_slots", "min": 2}

    no_storage = monitored()
    for revision in (2, 3, 4):
        terminal(no_storage, revision, 0, "goto", {"x": 50, "y": 64, "z": 0}, verified=False)
    code, step = review(no_storage, dict(world(4), inventory_free_slots=1), 4)
    assert code == "" and step.tool == "explore_mining_site"


def test_inventory_recovery_keeps_the_discard_site_failure_key():
    state = monitored()
    for revision in (2, 3, 4):
        terminal(state, revision, 0, "goto", {"x": 50, "y": 64, "z": 0}, verified=False)
    full = dict(world(4, inventory={"rotten_flesh": 4}), resource_sites={"discardable_junk": ["rotten_flesh"]},
                inventory_free_slots=0, overworld_mining_hostiles=[])

    code, step = review(state, full, 4)
    assert code == "" and step.tool == "discard_junk"
    key = state["autonomy"].pop("local_stage_method")
    assert key == "supply:discard_junk:overworld:0:0:rotten_flesh"

    state["counters"]["method_failures"] = {key: 1}
    code, step = review(state, full, 5)
    assert code == "" and step.tool == "explore_mining_site"


def test_unreachable_nether_survey_uses_the_stage_detour_before_escalating():
    state = monitored("S5")
    foot = {"x": 0, "y": 88, "z": 0}
    pos = {"x": 0.5, "y": 88, "z": 0.5}
    obs = dict(world(9, inventory={"diamond_pickaxe": 1, "cobblestone": 64, "cooked_chicken": 8,
                                  "bow": 1, "arrow": 32}), dimension="the_nether", nether_footing=foot,
               nether_mining_hostiles=[], position=pos, inventory_free_slots=1)
    supervisor = GoalSupervisor(GOALS["S5"], None, None, lambda: obs)
    supervisor.state = state
    base = "s5:raid_fortress:default:chunk:0:0"
    gallery = f"{base}:gallery:0:22:0"
    state["action_history"] = []
    for i, key in enumerate((base, gallery, gallery + ":branch"), 1):
        end = dict(obs, revision=i + 1)
        data = {"observation": end, "fortress_evidence": {"observed_blocks": [], "route": {
            "origin": foot, "dimension": "the_nether", "attempted_waypoints": 0, "terrain_exhausted": True}}}
        state["action_history"].append({"tool": "raid_fortress", "status": "blocked", "receipt_confirmed": True,
                                        "action_id": str(i), "session_id": "dev", "revision": i, "method_key": key,
                                        "result_data": data, "baseline_position": pos, "terminal_observation": end})
    monitor = state["autonomy"]
    monitor.update(review_reason="NAV_LIVELOCK", failed_tool="raid_fortress")
    code, step = review(state, obs, 10, terrain_detour=lambda: supervisor._s5_terrain_detour(obs))
    assert code == "" and step.tool == "strip_mine"
    assert step.verify["type"] == "position" and step.verify["dimension"] == "the_nether"
    assert step.verify["site"] == FORTRESS_PASSAGE
    assert monitor["local_stage_method"].startswith(base + ":passage:")
    assert monitor["local_recoveries"] == 1 and monitor["escalations"] == 0
    for changed in ({"session_id": "another"}, {"on_fire": True}, {"health": 6}, {"nether_mining_hostiles": [{}]},
                    {"nether_footing": dict(foot, x=1)}, {"revision": 2}):
        assert supervisor._s5_terrain_detour(dict(obs, **changed)) is None
    state["action_history"][-1]["receipt_confirmed"] = False
    assert supervisor._s5_terrain_detour(obs) is None


def test_s5_empty_patrol_and_repeated_scout_at_one_footing_select_local_recovery():
    state = monitored()
    monitor = state["autonomy"]
    feet = {"x": 270, "y": 57, "z": 249}
    pos = {"x": 270.39, "y": 57, "z": 249.52}
    for revision, tool in enumerate(("raid_fortress", "collect_blaze_rods", "collect_blaze_rods", "raid_fortress",
                                     "collect_blaze_rods", "raid_fortress", "collect_blaze_rods", "raid_fortress"), 2):
        state["counters"]["actions"] += 1
        obs = dict(world(revision), dimension="the_nether", position=pos, nether_footing=feet,
                   nether_mining_hostiles=[], inventory_free_slots=9)
        data = {"observation": obs}
        if tool == "collect_blaze_rods" and revision > 3:
            data.update(reason="fortress_approach_required", blaze_evidence=[], patrol={"attempted": 0, "visited": []})
        action = {"action_id": str(revision), "tool": tool, "receipt_confirmed": True,
                  "session_id": "dev", "revision": revision - 1, "progress_before": monitor["verified_progress"]}
        record_action_progress(state, action, data, revision, verified=tool == "raid_fortress")
        code, step = review(state, obs, revision)
        if step:
            break
    assert code == "" and step.tool == "explore_mining_site"
    assert monitor["local_recoveries"] == 1 and monitor["escalations"] == 0
    assert monitor["empty_patrol_count"] >= 2 and monitor["objective"] == "blaze_rod"
    assert step.arguments["connected_route"] and step.arguments["avoid_positions"] == [pos]
    assert step.verify == {"type": "autonomy_relocation", "min_distance": 16, "dimension": "the_nether"}
    code, step = review(state, dict(obs, health=4), revision)
    assert code == "interrupt" and step is None


@pytest.mark.parametrize("same_session", [True, False])
def test_verified_fortress_recovery_consumes_only_paid_failures_in_its_session(same_session):
    state = adaptive_state("S5")
    state.update(goal_id="stage:s5", created_at=0)
    initialize_monitor(state)
    monitor = state["autonomy"]
    entry = {"x": 271, "y": 57, "z": 247}
    west = {"x": 266, "y": 56, "z": 250}

    def nether(revision, foot):
        return dict(world(revision), dimension="the_nether", nether_footing=foot, nether_mining_hostiles=[],
                    position=dict(foot, x=foot["x"] + 0.5, z=foot["z"] + 0.5))

    def finish(action_id, tool, observation, *, verified, **extra):
        state["counters"]["actions"] += 1
        pending = dict(action_id=action_id, goal_id=state["goal_id"], tool=tool, status="succeeded" if verified else "failed",
                       receipt_confirmed=True, session_id=observation["session_id"], revision=observation["revision"] - 1,
                       budget_phase=monitor["phase"], **extra)
        record_action_progress(state, pending, {"observation": observation}, observation["revision"], verified=verified)

    observe_progress(state, nether(4, {"x": 266, "y": 56, "z": 259}), 4)
    # _10 的四次旧物理失败已触发第一次升级。真实侦察、换位和下一次普通侦察都通过。
    for action_id, tool, revision in [("4fc7d30c505f", "raid_fortress", 10), ("48ea719fa8d8", "collect_blaze_rods", 14),
                                      ("e0044d9e743b", "raid_fortress", 18), ("f8d18578112e", "raid_fortress", 24),
                                      ("420f4316a80e", "raid_fortress", 28)]:
        finish(action_id, tool, nether(revision, entry), verified=revision == 10)
    assert monitor["ineffective_actions"] == 4 and monitor["review_reason"] == "NAV_LIVELOCK"
    code, scout = review(state, nether(28, entry), 28)
    assert not code and scout.arguments == {"recovery_survey_only": True}
    finish("d74acc2db57b", scout.tool, nether(32, entry), verified=True, expected_condition=scout.verify)
    state["s5_recovery_survey_sites"] = [["dev", entry["x"], entry["y"], entry["z"]]]
    assert review(state, nether(32, entry), 32) == ("interrupt", None)
    assert monitor["escalations"] == 1
    assert "reviewed_failures" not in monitor
    expected_limit = state["progress_watchdog"]["action_limit"]
    expected_deadline = state["deadline_at"]

    finish("84631e6bdcd4", "goto", nether(39, west), verified=True, baseline_position=nether(35, entry)["position"],
           arguments=west, expected_condition={"type": "cognitive_fortress_move", "target": west},
           cognitive_recovery={"facts": {"original_goal": state["goal_id"], "session_id": "dev", "ineffective_actions": 4}})
    observation = nether(43, west)
    finish("4e4918eb1ebc", "raid_fortress", observation, verified=True)
    assert state["counters"]["actions"] == 8

    if not same_session:
        code, scout = review(state, dict(observation, session_id="new-session"), 43)
        assert not code and scout.arguments == {"recovery_survey_only": True}
        return

    assert review(state, observation, 43) == ("", None)
    assert monitor["last_window"] == {"progress": 0, "ineffective": 4, "ended_at_action": 8}
    assert monitor["ineffective_actions"] == 4 and monitor["escalations"] == 1
    assert state["progress_watchdog"]["action_limit"] == expected_limit and state["deadline_at"] == expected_deadline
    assert monitor["verified_progress"] == 0 and state["progress_watchdog"]["milestone_peaks"]["blaze_rod"] == 0

    finish("new-failure-1", "raid_fortress", nether(47, west), verified=False)
    assert review(state, nether(47, west), 47) == ("", None)
    finish("new-failure-2", "raid_fortress", nether(51, west), verified=False)
    code, scout = review(state, nether(51, west), 51)
    assert not code and scout.arguments == {"recovery_survey_only": True}
    assert monitor["ineffective_actions"] == 6 and monitor["review_reason"] == "NAV_LIVELOCK"


def test_hard_limits_survive_progress_and_refunded_actions():
    state = monitored()
    monitor = state["autonomy"]
    state["budget"]["hard_actions"] = 30
    monitor["dispatches"] = 30
    state["counters"]["actions"] = 20
    observe_progress(state, world(2, inventory={"blaze_rod": 2}), 300)
    assert review(state, world(2), 300) == ("budget_hard_limit", None)
    assert state["progress_watchdog"]["action_limit"] == 30
    monitor["dispatches"] = 20
    assert review(state, world(2), monitor["hard_deadline_at"]) == ("budget_hard_limit", None)


def s4_covered_retreat_checkpoint(now):
    state = adaptive_state("S4")
    state.update(goal_id="stage:s4", created_at=now, deadline_at=now + 300, s4_food_reserve_ready=True)
    initialize_monitor(state)
    hazard = {"x": -16.5034, "y": -8, "z": 8.3}
    origin = {"x": -16.4996, "y": 17, "z": 34.5}
    endpoint = {"x": -16.4996, "y": 30, "z": 47.5}
    inventory = {"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "crafting_table": 1, "bucket": 1,
                 "coal": 7, "mutton": 3, "cobblestone": 251, "dirt": 30, "furnace": 1}
    end = dict(world(513, inventory=inventory), position=endpoint, session_id="before-stop", food=17,
               surface_access={"covered_footing": True, "sky_light": 0}, overworld_mining_hostiles=[],
               shelter={"inside": False}, on_fire=False,
               executor={"active_action_id": None, "safety_active": False, "safety_handoff_pending": False})
    observe_progress(state, end, now)
    state["counters"]["actions"] = 16
    state["autonomy"].update(phase="STAGNATING", dispatches=23, window_end=16, window_progress=5,
                             window_failures=2, verified_progress=5, ineffective_actions=6,
                             failed_action_id="8b30c06ee398", failed_tool="explore_mining_site", route_session="before-stop")
    failed = {"action_id": "8b30c06ee398", "goal_id": "stage:s4", "tool": "explore_mining_site",
              "session_id": "before-stop", "revision": 479, "receipt_confirmed": True, "status": "blocked",
              "expected_condition": {"type": "s4_threat_relocation", "min_distance": 12},
              "arguments": {"min_distance": 12, "avoid_positions": [hazard]},
              "result_data": {"observation": dict(end, revision=490, position=origin)}}
    state["action_history"] = [failed]
    start = {"action_id": "12de89113fca", "goal_id": "stage:s4", "tool": "explore_mining_site",
             "session_id": "before-stop", "revision": 492, "method_key": "s4:retreat:-2:-1:0:connected_retreat",
             "arguments": {**failed["arguments"], "connected_route": True, "covered_escape": True}}
    return state, end, start, origin


@pytest.mark.parametrize("safe", [True, False])
def test_s4_verified_connected_retreat_consumes_old_window_and_keeps_new_failures(safe):
    state, end, start, _ = s4_covered_retreat_checkpoint(0)
    monitor = state["autonomy"]
    landing = dict(end, revision=500, overworld_mining_hostiles=[] if safe else [{"name": "creeper"}])
    record_action_progress(state, dict(start, receipt_confirmed=True, status="succeeded",
                           expected_condition={"type": "s4_threat_relocation", "min_distance": 12}),
                           {"observation": landing}, 89, verified=True)
    hard_deadline = monitor["hard_deadline_at"]
    if not safe:
        assert "reviewed_failures" not in monitor
        assert review(state, end, 90) == ("interrupt", None)
        return
    assert monitor["reviewed_failures"] == {"session_id": "before-stop", "through": 6}
    assert review(state, end, 90) == ("", None)
    assert monitor["last_window"] == {"progress": 0, "ineffective": 4, "ended_at_action": 16}
    assert (monitor["dispatches"], monitor["escalations"], monitor["ineffective_actions"]) == (23, 0, 6)
    assert monitor["hard_deadline_at"] == hard_deadline
    assert state["progress_watchdog"]["milestone_peaks"]["diamond"] == 0

    for i in range(4):
        record_terminal(state, {"action_id": f"new-failure-{i}", "tool": "strip_mine"}, end, {}, verified=False, now=95 + i)
    state["counters"]["actions"] = 24
    assert review(state, end, 100) == ("interrupt", None)
    assert monitor["last_window"]["ineffective"] == 4


def s4_old_budget_stop(now):
    state, old, start, origin = s4_covered_retreat_checkpoint(now)
    state["autonomy"].update(phase="SUSPENDED", reason="budget_recovery_exhausted", review_reason="REPEATED_FAILURE",
                             escalations=1, incident_open=True, window_end=24, window_failures=6, last_review_action=16)
    state["progress_watchdog"]["action_limit"] = 20
    state.update(status="recovering", last_observation=old, cognitive_signal="REPEATED_FAILURE")
    state["cognitive_checkpoint"] = {"fault": "archived-fault", "facts": {
        "interrupt": "REPEATED_FAILURE", "original_goal": "stage:s4", "failed_actions": [],
        "session_id": "before-stop", "revision": 513, "failed_action_id": "8b30c06ee398",
        "position": {"x": -17, "y": 30, "z": 47}, "observations": {"surface_access": old["surface_access"]},
    }}
    action = start["action_id"]
    events = [
        ("goal_action_started", start),
        ("goal_action_progress", {"action_id": action, "data": {"relocation": {
            "origin": origin, "min_distance": 12, "attempted_positions": [{"x": -17, "y": 30, "z": 47}],
        }}}),
        ("goal_action_finished", {"action_id": action, "status": "succeeded", "condition": "已在新鲜观察中确认换矿区"}),
        ("goal_action_started", {"action_id": "e27ce5e3c590", "goal_id": "stage:s4", "tool": "eat_if_hungry",
                                 "session_id": "before-stop", "revision": 500, "arguments": {"threshold": 16, "count": 0}}),
        ("goal_action_finished", {"action_id": "e27ce5e3c590", "tool": "eat_if_hungry", "status": "succeeded", "condition": "饥饿 17"}),
        ("cognitive_call_skipped", {"reason": "missing_brain", "fault": "archived-fault", "session_id": "before-stop",
                                   "revision": 513, "action_id": "8b30c06ee398"}),
    ]
    return state, dict(old, session_id="reconnected", revision=6, inventory={**old["inventory"], "mutton": 2}), events


@pytest.mark.parametrize("change", ["moved", "enemy", "burning", "unknown_fire", "inventory", "missing_receipt",
                                    "late_progress", "unproven_dry", "missing_meal", "large_food_change", "food_gain", "no_matching_meal"])
def test_s4_old_stop_keeps_review_when_resume_evidence_changes(change):
    state, fresh, events = s4_old_budget_stop(0)
    if change == "moved":
        fresh["position"] = {**fresh["position"], "z": 49.5}
    elif change == "enemy":
        fresh["overworld_mining_hostiles"] = [{"name": "creeper"}]
    elif change == "burning":
        fresh["on_fire"] = True
    elif change == "unknown_fire":
        fresh.pop("on_fire")
    elif change == "inventory":
        fresh["inventory"].pop("iron_pickaxe")
    elif change == "missing_receipt":
        events.pop(2)
    elif change == "late_progress":
        events[1], events[2] = events[2], events[1]
    elif change == "unproven_dry":
        fresh["surface_access"] = {}
    elif change == "missing_meal":
        events.pop(4)
    elif change == "large_food_change":
        fresh["inventory"]["mutton"] = 1
    elif change == "food_gain":
        fresh["inventory"]["mutton"] = 4
    elif change == "no_matching_meal":
        events[3][1]["arguments"]["item"] = "bread"
    restore_s4_retreat_window(state, fresh, [{"kind": kind, "payload": payload} for kind, payload in events])
    assert "reviewed_failures" not in state["autonomy"]
    assert state["cognitive_signal"] == "REPEATED_FAILURE"


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_limit", [False, True])
async def test_explicit_s4_resume_replans_from_old_verified_retreat_in_new_session(tmp_path, hard_limit):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    saved, fresh, events = s4_old_budget_stop(time.time())
    task = store.create_task("S4", "S4", initial_goal_state=saved)
    store.set_status(task.id, "cancelled")
    for kind, payload in events:
        store.log_event(task.id, kind, payload)
    if hard_limit:
        saved["autonomy"]["dispatches"] = saved["budget"]["hard_actions"]
        store.save_goal_state(task.id, saved)
    calls = []
    dispatched = asyncio.Event()

    async def dispatch(tool, args, timeout_s, **kwargs):
        calls.append((tool, args))
        dispatched.set()
        await asyncio.Event().wait()

    manager = RunManager(dispatch, lambda: fresh, lambda text: asyncio.sleep(0), store, runs_dir=tmp_path / "runs")
    try:
        await manager.resume(task.id)
        if hard_limit:
            await asyncio.wait_for(manager.wait(), timeout=2)
        else:
            await asyncio.wait_for(dispatched.wait(), timeout=2)
        checkpoint = store.load_goal_state(task.id)
        monitor = checkpoint["autonomy"]
        assert monitor["escalations"] == 1 and monitor["hard_deadline_at"] == saved["autonomy"]["hard_deadline_at"]
        assert monitor["ineffective_actions"] == 6 and monitor["verified_progress"] == 5
        assert checkpoint["progress_watchdog"]["milestone_peaks"]["diamond"] == 0
        if hard_limit:
            assert calls == [] and checkpoint["block_reason"] == "budget_hard_limit"
        else:
            assert len(calls) == 1 and calls[0][0] == "strip_mine" and calls[0][1]["shaft"] == 12
            assert monitor["reviewed_failures"] == {"session_id": "reconnected", "through": 6}
            assert checkpoint["progress_watchdog"]["action_limit"] == 20
            assert checkpoint["deadline_at"] == saved["deadline_at"]
    finally:
        await manager.close()
        store.close()


def test_s4_verified_return_stair_can_reach_nearby_safe_exit_at_soft_limit(tmp_path):
    store = TaskStore(tmp_path / "exit.db")
    store.initialize()
    try:
        target = {"x": -17, "y": 68, "z": 74}
        current = world(29, inventory={"shield": 1, "mutton": 2})
        current.update(position={"x": -16.5, "y": 57, "z": 74.5}, on_fire=False, food=17,
                       surface_access={"covered_footing": True, "sky_light": 10, "exit": target},
                       overworld_search_hostiles=[])
        supervisor = GoalSupervisor(goal_for_stage("S4", budget_mode="adaptive"), store, None, lambda: current)
        supervisor.task_id = store.create_task("钻石", "S4").id
        supervisor.state = ledger = supervisor._new_state()
        initialize_monitor(ledger)
        observe_progress(ledger, current, ledger["created_at"])
        monitor = ledger["autonomy"]
        monitor.update(review_reason="STAGNATION", escalations=2)
        ledger["deadline_at"] = time.time() - 1
        assert supervisor._s4_supply_exit_before_review(current, monitor) is None
        store.log_event(supervisor.task_id, "goal_action_started", {"action_id": "last-climb", "tool": "goto",
                         "method_key": "s4:return_stair:-17:58:75", "arguments": {"x": -17, "y": 58, "z": 75, "dry_only": True}})
        store.log_event(supervisor.task_id, "goal_action_finished", {"action_id": "last-climb", "tool": "goto", "status": "succeeded"})
        exit_step, method = supervisor._s4_supply_exit_before_review(current, monitor)
        assert exit_step.arguments == {**target, "dry_only": True}
        assert supervisor._s4_supply_exit_before_review({**current, "overworld_search_hostiles": [{"name": "skeleton"}]}, monitor) is None
        hard_limit = monitor["hard_deadline_at"]
        monitor["hard_deadline_at"] = time.time() - 1
        assert supervisor._s4_supply_exit_before_review(current, monitor) is None
        monitor["hard_deadline_at"] = hard_limit

        observed = {**current, "revision": 30, "position": target}
        pending = {"tool": "goto", "action_id": "exit", "expected_condition": exit_step.verify,
                   "session_id": current["session_id"], "revision": 29, "receipt_confirmed": True}
        data = {"observation": observed}
        assert not supervisor._verify_pending_method_condition(exit_step.verify, observed, pending, "succeeded", data)[0]
        observed["surface_access"] = {"sky_light": 15, "dry_footing": True}
        assert supervisor._verify_pending_method_condition(exit_step.verify, observed, pending, "succeeded", data)[0]
        record_action_progress(ledger, pending, data, time.time(), verified=True)
        assert ledger["progress_watchdog"]["last_progress"] == "s4_surface_supply"
        assert monitor["escalations"] == 2 and monitor["hard_deadline_at"] == hard_limit
        store.log_event(supervisor.task_id, "goal_action_started", {"action_id": "exit", "method_key": method})
        monitor["review_reason"] = "STAGNATION"
        assert supervisor._s4_supply_exit_before_review(current, monitor) is None
        ledger["action_history"] = [{"action_id": "exit", "method_key": method, "status": "failed", "receipt_confirmed": True,
                                     "result_data": {"reason": "coordinate_unreachable"}}]
        ascent, ascent_key = supervisor._s4_supply_exit_before_review(current, monitor)
        assert ascent.tool == "strip_mine" and ascent.arguments["clear_by_hand"] is True and ascent.arguments["rise"] == 2
        store.log_event(supervisor.task_id, "goal_action_started", {"action_id": "ascent", "method_key": ascent_key})
        assert supervisor._s4_supply_exit_before_review(current, monitor) is None
    finally:
        store.close()


def test_s4_grade_recovery_reuses_one_confirmed_dry_survey_without_refunding_budget(tmp_path):
    store = TaskStore(tmp_path / "grade-retry.db")
    store.initialize()
    try:
        current = world(6)
        current.update(surface_access={"dry_footing": True, "sky_light": 15}, on_fire=False, overworld_search_hostiles=[])
        supervisor = GoalSupervisor(goal_for_stage("S4", budget_mode="adaptive"), store, None, lambda: current)
        supervisor.state = ledger = supervisor._new_state()
        initialize_monitor(ledger)
        monitor = ledger["autonomy"]
        monitor.update(reason="budget_recovery_exhausted", review_reason="RECOVERY_FAILED", failed_action_id="old-walk",
                       dispatches=45, escalations=2)
        ledger["counters"]["actions"] = 37
        row = {"action_id": "old-walk", "tool": "explore_mining_site", "method_key": "autonomy:recovery:explore_mining_site",
               "receipt_confirmed": True, "status": "failed", "session_id": "old", "revision": 23,
               "arguments": {"min_distance": 16, "connected_route": True, "avoid_positions": [current["position"]]},
               "expected_condition": {"type": "autonomy_relocation", "min_distance": 16, "dimension": "overworld"},
               "result_data": {"relocation": {"origin": current["position"], "dry_ground_extent": 48},
                               "observation": {**current, "session_id": "old", "revision": 29}}}
        ledger["action_history"] = [row]
        move, key = supervisor._s4_wood_relocation_before_review(current, monitor)
        assert move.tool == "explore_mining_site" and move.arguments == row["arguments"]
        assert (ledger["counters"]["actions"], monitor["dispatches"], monitor["escalations"]) == (37, 45, 2)
        assert supervisor._s4_wood_relocation_before_review({**current, "overworld_search_hostiles": [{"name": "skeleton"}]}, monitor) is None
        ledger["action_history"].append({"method_key": key})
        assert supervisor._s4_wood_relocation_before_review(current, monitor) is None
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("paid", [False, True])
async def test_fortress_escalation_accepts_only_fresh_footing_and_preserves_budget(tmp_path, paid):
    store = TaskStore(tmp_path / "fortress.db")
    store.initialize()
    try:
        task = store.create_task("找烈焰棒", "S5")
        goal = goal_for_stage("S5", budget_mode="adaptive")
        feet = {"x": 266, "y": 56, "z": 259}
        destination = {**feet, "z": 253}
        obs = dict(world(3), dimension="the_nether", nether_footing=feet, nether_mining_hostiles=[],
                   position={"x": 266.5, "y": 56, "z": 259.39})
        commands = []

        async def dispatch(tool, args, timeout_s, **kwargs):
            commands.append((tool, args))
            obs["revision"] += 1
            return ActionResult(kwargs["action_id"], True, "已原地观察", "succeeded", tool, {
                "observation": dict(obs),
                "fortress_recovery": {"origin": feet, "targets": [{"position": destination, "fortress_floor": True}]},
            })

        supervisor = GoalSupervisor(goal, store, dispatch, lambda: obs)
        supervisor.task_id = task.id
        state = supervisor.state = supervisor._new_state()
        state["counters"]["actions"] = 24
        initialize_monitor(state)
        now = time.time()
        observe_progress(state, obs, now)
        monitor = state["autonomy"]
        monitor.update(review_reason="STAGNATION" if paid else "", failed_tool="collect_blaze_rods",
                       phase="STAGNATING" if paid else "PROGRESSING", escalations=2 if paid else 0,
                       incident_open=paid, window_end=32 if paid else 24,
                       ineffective_actions=0 if paid else state["budget"]["batch_actions"])
        state["s5_fortress_approach_required"] = True
        if paid:
            state["cognitive_signal"] = "STAGNATION"
            state["cognitive_checkpoint"] = {"event": "archive-32", "original_goal": goal.goal_id,
                "facts": {"interrupt": "STAGNATION", "fortress_recovery_status": "no_current_survey",
                          "position": feet, "stage": "S5", "dimension": "the_nether"}}
        state["s5_cognitive_survey"] = {"origin": feet, "session": "expired", "recorded": now,
                                        "revision": 1, "targets": [{"position": {**feet, "z": 260}}]}
        hard_deadline = monitor["hard_deadline_at"]
        disposition, step = review(state, obs, now)
        assert disposition == "" and step.arguments == {"recovery_survey_only": True}
        assert monitor["review_reason"] == ("STAGNATION" if paid else "REPEATED_FAILURE")
        assert monitor["escalations"] == (2 if paid else 0) and monitor["dispatches"] == 24
        assert await supervisor._execute_step(step, monitor.pop("local_stage_method"), None) == "done"
        assert commands == [("raid_fortress", {"recovery_survey_only": True})]
        assert monitor["dispatches"] == state["counters"]["actions"] == 25
        assert state["s5_fortress_approach_required"] and monitor["verified_progress"] == 0
        assert state["s5_cognitive_survey"]["session"] == obs["session_id"]
        assert review(state, obs, now + 1) == ("interrupt", None)
        assert monitor["escalations"] == (2 if paid else 1)
        assert monitor["hard_deadline_at"] == hard_deadline
        supervisor.request_cognitive_interrupt(monitor["reason"])
        collect = StepSpec("采棒", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})
        selected, _, _ = await supervisor._select_strategy(collect, "rods", None, obs)
        assert selected.tool == "goto" and selected.verify["target"] == destination
        assert store.cognitive_usage(task.id)["calls"] == 0
        # 同一会话、同一脚位的新 revision 不能让已经派出的诊断重发。
        state.pop("s5_cognitive_survey")
        obs["revision"] += 1
        monitor.update(review_reason="STAGNATION", phase="STAGNATING")
        decision, step = review(state, obs, now + 2)
        assert step is None and decision in {"interrupt", "budget_recovery_exhausted"}
        monitor["dispatches"] = state["budget"]["hard_actions"]
        assert review(state, obs, now + 3) == ("budget_hard_limit", None)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_supervisor_recovers_after_blocked_wood_then_finishes_same_goal(tmp_path):
    store = TaskStore(tmp_path / "recover.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    state = world(inventory={"stick": 2})
    called = []

    async def dispatch(tool, arguments, timeout_s=0, *, action_id, **kwargs):
        called.append(tool)
        state["revision"] += 1
        data = {}
        if tool == "mine_collect" and "explore_mining_site" not in called:
            return ActionResult(action_id, False, status="blocked", data={"reason": "resource_not_found",
                                                                         "observation": dict(state)})
        if tool == "explore_mining_site":
            origin = dict(state["position"])
            state["position"] = {**origin, "x": 20}
            data["relocation"] = {"origin": origin, "destination": dict(state["position"])}
        elif tool == "mine_collect":
            state["inventory"]["oak_log"] = 3
        elif tool == "craft":
            item = arguments["item"]
            state["inventory"][item] = state["inventory"].get(item, 0) + arguments["count"]
        data["observation"] = dict(state)
        return ActionResult(action_id, True, status="succeeded", data=data)

    goal = goal_for_stage("S0", budget_mode="adaptive")
    supervisor = GoalSupervisor(replace(goal, budget=replace(goal.budget, max_actions=2)), store, dispatch, lambda: state)
    result = await supervisor.run(task.id)
    saved = store.load_goal_state(task.id)
    assert result["status"] == "done", (result, called)
    assert called[:4] == ["mine_collect", "mine_collect", "explore_mining_site", "mine_collect"]
    assert saved["autonomy"]["phase"] == "COMPLETED"
    assert saved["autonomy"]["local_recoveries"] == saved["autonomy"]["verified_local_recoveries"] == 1
    assert saved["autonomy"]["dispatches"] == len(called)
    store.close()


@pytest.mark.asyncio
async def test_local_safety_admission_never_charges_a_wire_dispatch(tmp_path):
    store = TaskStore(tmp_path / "safety-admission.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    state = world(inventory={"crafting_table": 1, "oak_planks": 3, "stick": 2})

    async def dispatch(tool, args, timeout_s, *, action_id, **kwargs):
        state.update(ready=False, revision=state["revision"] + 1,
                     executor={"active_action_id": None, "safety_active": False, "safety_handoff_pending": True})
        raise ActionError("反射已接管", status="blocked", action_id=action_id, data={
            "admission": {"started": False, "retryable": True, "reason": "safety_active", "source": "core"},
            "observation": dict(state)})

    supervisor = GoalSupervisor(goal_for_stage("S0", budget_mode="adaptive"), store, dispatch, lambda: state)
    assert (await supervisor.run(task.id))["status"] == "waiting"
    saved = store.load_goal_state(task.id)
    assert saved["autonomy"]["dispatches"] == saved["counters"]["actions"] == 0
    assert saved["autonomy"]["local_recoveries"] == 0 and not saved["counters"]["admission_retries"]
    store.close()


def test_successful_scout_preserves_actual_failed_rod_action_and_repairs_saved_attribution():
    state = adaptive_state("S5")
    state["created_at"] = 0
    initialize_monitor(state)
    m = state["autonomy"]
    st = world(114)
    st.update(session_id="trial26", dimension="the_nether", position={"x": 259.357, "y": 56, "z": 253.5},
              nether_mining_hostiles=[])
    failure = {"action_id": "6cec8cdd5f90", "tool": "collect_blaze_rods", "method_key": "rods",
               "status": "partial", "receipt_confirmed": True}
    record_terminal(state, failure, st, {"reason": "fortress_approach_required", "patrol": {"attempted": 1}},
                    verified=False, now=10)
    record_terminal(state, {"action_id": "18c0de60b2c2", "tool": "raid_fortress", "method_key": "gallery"},
                    dict(st, revision=118), {"events": ["fortress_route_found"]}, verified=True, now=11)
    assert (m["failed_tool"], m["failed_action_id"], m["last_method"]) == ("collect_blaze_rods", "6cec8cdd5f90", "rods")
    assert m["last_search_tool"] == "raid_fortress"
    m.update(phase="SUSPENDED", failed_tool="raid_fortress", last_method="gallery", escalations=1)
    del m["failed_action_id"]
    state.update(action_history=[failure], cognitive_checkpoint={"facts": {"failed_actions": ["6cec8cdd5f90"]}})
    initialize_monitor(state)
    assert (m["failed_tool"], m["last_method"], m["escalations"]) == ("collect_blaze_rods", "rods", 1)


@pytest.mark.asyncio
async def test_repeated_admission_rejection_resamples_without_charging_physical_actions(tmp_path):
    store = TaskStore(tmp_path / "admission.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    state = world(inventory={"crafting_table": 1, "oak_planks": 3, "stick": 2})
    calls = []

    async def dispatch(tool, args, timeout_s, *, action_id, **kwargs):
        calls.append(tool)
        state["revision"] += 1
        if len(calls) <= 3:
            raise ActionError("过期的世界观察", status="blocked", action_id=action_id, receipt_confirmed=True,
                              data={"admission": {"started": False, "retryable": True, "reason": "stale_observation"}})
        state["inventory"]["wooden_pickaxe"] = 1
        return ActionResult(action_id, True, status="succeeded", data={"observation": dict(state)})

    supervisor = GoalSupervisor(goal_for_stage("S0", budget_mode="adaptive"), store, dispatch, lambda: state)
    result = await supervisor.run(task.id)
    saved = store.load_goal_state(task.id)
    assert result["status"] == "done"
    assert saved["counters"]["actions"] == 1 and saved["autonomy"]["dispatches"] == 4
    assert saved["autonomy"]["verified_local_recoveries"] == 1
    assert not saved["autonomy"]["ineffective_actions"]
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_resume_uses_persisted_budget_without_refilling(tmp_path, legacy):
    store = TaskStore(tmp_path / "resume.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    mode, other = ("acceptance", "adaptive") if legacy else ("adaptive", "acceptance")
    goal = goal_for_stage("S0", budget_mode=mode)
    seed = GoalSupervisor(goal, store, None, world)._new_state()
    seed["budget"].pop("policy_version")
    seed["counters"]["actions"] = goal.budget.max_actions
    if legacy:
        seed["budget"].pop("mode")
    else:
        observe_progress(seed, world(), 1)
    store.save_goal_state(task.id, seed)
    supervisor = GoalSupervisor(goal_for_stage("S0", budget_mode=other), store, None, world)
    result = await supervisor.run(task.id, resume=True)
    assert result["block_reason"] == ("budget_actions" if legacy else "budget_no_progress")
    assert store.load_goal_state(task.id)["budget"]["mode"] == mode
    store.close()


@pytest.mark.asyncio
async def test_waiting_for_ready_honors_idle_deadline_without_dispatch(tmp_path):
    goal = goal_for_stage("S0", budget_mode="adaptive")
    supervisor = GoalSupervisor(goal, TaskStore(tmp_path / "unused.db"), None, lambda: dict(world(), ready=False),
                                observation_event=asyncio.Event())
    supervisor.state = supervisor._new_state()
    supervisor.state["deadline_at"] = time.time() + 0.05
    assert await asyncio.wait_for(supervisor._wait_for_usable_state(), timeout=2) is None
    assert supervisor.state["block_reason"] == "budget_no_progress"
    assert supervisor.state["counters"]["actions"] == 0
    assert "progress_watchdog" not in supervisor.state


@pytest.mark.asyncio
async def test_reconnect_neither_renews_idle_watchdog_nor_resumes_paused_goal(tmp_path):
    store = TaskStore(tmp_path / "resume.db")
    store.initialize()
    task = store.create_task("S0", "S0")
    goal = goal_for_stage("S0", budget_mode="adaptive")
    supervisor = GoalSupervisor(goal, store, None, lambda: dict(world(), session_id="reconnected"))
    seed = supervisor._new_state()
    seed["budget"].pop("policy_version")
    observe_progress(seed, world(100), time.time())
    seed["counters"]["actions"] = seed["progress_watchdog"]["action_limit"]
    seed["status"] = "paused_by_user"
    store.save_goal_state(task.id, seed)
    result = await supervisor.run(task.id, resume=True)
    assert result["status"] == "cancelled"
    assert store.load_goal_state(task.id) == seed
    seed["status"] = "disconnected"
    store.save_goal_state(task.id, seed)
    result = await supervisor.run(task.id, resume=True)
    assert result["block_reason"] == "budget_no_progress"
    saved = store.load_goal_state(task.id)
    assert saved["progress_watchdog"]["session_id"] == "reconnected"
    assert saved["progress_watchdog"]["action_limit"] == seed["progress_watchdog"]["action_limit"]
    assert saved["deadline_at"] == seed["deadline_at"]
    store.close()
