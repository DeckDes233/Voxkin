import json
import time
from copy import deepcopy

import pytest

from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_monitor import review
from voxkin.agent.strategy_choices import major_fork
from voxkin.agent.tasks import TaskStore
from voxkin.config import BrainConfig
from voxkin.llm.base import LLMDelta


@pytest.fixture
def mine(tmp_path):
    feet = {"x": -12, "y": -5, "z": 40}
    exits = []
    for direction, dx, dz in [("north", 0, -1), ("south", 0, 1), ("east", 1, 0), ("west", -1, 0)]:
        side = {"x": feet["x"] + dx, "y": feet["y"], "z": feet["z"] + dz}
        exits.append({"direction": direction, "loaded": True, "position": side, "feasible": direction != "west",
                      "requires_dig": direction != "south", "reason": "unsafe_support" if direction == "west" else None,
                      "descent_support": {"position": {**side, "y": -7}, "loaded": True, "solid": True, "name": "deepslate"}})
    world = {"ready": True, "alive": True, "on_fire": False, "health": 18, "food": 16, "is_day": False,
             "session_id": "old", "world_id": "paper:ore", "dimension": "overworld", "revision": 21,
             "position": {**feet, "x": -11.5}, "inventory": {"diamond": 2, "iron_pickaxe": 1, "apple": 1},
             "inventory_free_slots": 10, "overworld_mining_hostiles": [], "overworld_search_hostiles": [],
             "executor": {"safety_active": False, "active_action_id": None},
             "surface_access": {"settled_dry_footing": True, "covered_footing": True, "sky_light": 0},
             "overworld_mining_exits": {"origin": feet, "candidates": exits}}
    data = {"started": True, "item": "diamond", "collected": 0, "reason": "harvest_interrupted",
            "observation": deepcopy(world), "observed": {"inventory_current": True, "drops": [
                {"item": "diamond", "block_change_confirmed": True, "block": {"x": -14, "y": -7, "z": 40}}]}}
    entry = {"goal_id": "stage:s4", "action_id": "ore", "tool": "mine_collect", "status": "partial",
             "arguments": {"block": "diamond_ore", "dry_ore_approach": True, "count": 6, "minimum_count": 3},
             "baseline_diamond_count": 2, "baseline_world_id": world["world_id"], "session_id": "old",
             "revision": 19, "receipt_confirmed": True, "result_data": data, "method_key": "s4:diamond_search:old"}
    world.update(session_id="reconnected", revision=5)
    store = TaskStore(tmp_path / "ore.db")
    store.initialize()
    try:
        runtime = GoalRuntime(goal_for_stage("S4", budget_mode="adaptive"), store, None, lambda: world)
        runtime.task_id = store.create_task("S4", "S4").id
        runtime.state = runtime._new_state()
        runtime._progress.initialize(runtime.state)
        runtime._progress.observe(runtime.state, world, time.time())
        runtime.state.update(action_history=[entry], cognitive_signal="STAGNATION", s4_descent_segments=4,
                             s4_food_reserve_ready=True, s4_last_diamond_search={"action_id": "older"})
        runtime.state["autonomy"].update(incident_open=True, phase="STAGNATING", reason="budget_recovery_exhausted",
                                         review_reason="STAGNATION", escalations=2, failed_tool="mine_collect",
                                         failed_action_id="ore", receipt_ids=["ore"], dispatches=12)
        runtime.state["counters"]["actions"] = 9
        yield runtime, world, entry
    finally:
        store.close()


def test_partial_is_counted_once_from_its_own_observation(mine):
    runtime, world, entry = mine
    world["inventory"]["diamond"] = 3
    for _ in range(2):
        runtime._record_s4_action_outcomes(entry, "partial", world, entry["result_data"])
    assert runtime.state["s4_last_diamond_search"]["observed"] == 2
    assert runtime.state["s4_diamond_no_progress"] == 1
    assert runtime.state["s4_terminal_action_events"]["ore"] == ["diamond_search"]


@pytest.mark.asyncio
async def test_resume_uses_one_local_window_with_two_checked_choices(mine):
    runtime, world, entry = mine
    state = runtime.state
    monitor = state["autonomy"]
    deadline = monitor["hard_deadline_at"]
    plan = await runtime._plan_stage_action(world, set(), "", None)
    assert plan.step.tool == "strip_mine" and plan.method_key.startswith("s4:descend:")
    assert plan.step.arguments["shaft"] == 1 and plan.step.arguments["direction"] == "south"
    assert plan.step.verify["target_y"] == -6 and plan.needs_fresh_footing
    assert state["s4_last_diamond_search"]["action_id"] == "ore"
    assert (monitor["escalations"], monitor["local_recoveries"], monitor["dispatches"]) == (2, 1, 12)
    assert monitor["hard_deadline_at"] == deadline and state["counters"]["actions"] == 9
    assert not state.get("cognitive_signal")
    fork = major_fork("S4", plan.step, plan.method_key, world, state, include_resolved=True)
    assert set(fork.options) == {"continue_task", "new_branch"}
    assert fork.options["new_branch"].arguments["direction"] in {"north", "east"}
    assert plan.stale_reason(state, world) is None
    for key, value in (("session_id", "new"), ("revision", 4), ("health", 9),
                       ("position", {"x": 99, "y": -5, "z": 40}), ("overworld_mining_hostiles", ["zombie"])):
        assert plan.stale_reason(state, {**world, key: value})
    world["overworld_mining_exits"]["candidates"][1]["descent_support"]["solid"] = False
    assert plan.stale_reason(state, world)
    monitor.update(review_reason="STAGNATION")
    assert review(state, world, time.time()) == ("budget_recovery_exhausted", None)
    assert monitor["local_recoveries"] == 1


@pytest.mark.parametrize("change", ["receipt", "world", "revision", "unsafe", "wounded", "tool", "goal", "budget",
                                    "hostiles", "same_session_old", "lost", "unconfirmed", "hard", "not_started"])
def test_cannot_spend_window_without_current_evidence(mine, change):
    runtime, world, row = mine
    state = runtime.state
    monitor = state["autonomy"]
    if change == "receipt":
        row["receipt_confirmed"] = False
    elif change == "world":
        world["world_id"] = "elsewhere"
    elif change == "revision":
        row["result_data"]["observation"]["revision"] = row["revision"]
    elif change == "unsafe":
        world["surface_access"]["in_water"] = True
    elif change == "wounded":
        world["health"] = 7
    elif change == "tool":
        world["inventory"]["iron_pickaxe"] = 0
    elif change == "goal":
        world["inventory"]["diamond"] = 3
    elif change == "budget":
        monitor["local_recoveries"] = 4
    elif change == "hostiles":
        world["overworld_mining_hostiles"] = ["zombie"]
    elif change == "same_session_old":
        world.update(session_id="old", revision=20)
    elif change == "lost":
        monitor["failed_action_id"] = "other"
    elif change == "unconfirmed":
        monitor["receipt_ids"] = []
    elif change == "hard":
        monitor["hard_deadline_at"] = time.time() - 1
    elif change == "not_started":
        row["result_data"]["started"] = False
    before = monitor["local_recoveries"]
    assert review(state, world, time.time()) == ("budget_hard_limit" if change == "hard" else "budget_recovery_exhausted", None)
    assert monitor["local_recoveries"] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["continue_task", "new_branch", "threat", "moved"])
async def test_live_ore_choice_survives_only_equivalent_heartbeats(mine, choice):
    runtime, world, _ = mine
    world["executor"]["epoch"] = 9

    class RefreshingLLM:
        async def stream_chat(self, messages, tools=None):
            request = json.loads(messages[-1]["content"])
            assert set(request["candidates"]) == {"continue_task", "new_branch"}
            world["revision"] += 1
            if choice == "threat":
                world["overworld_mining_hostiles"] = ["zombie"]
            if choice == "moved":
                world["position"] = {**world["position"], "x": 19}
            runtime.observe_decision_safety(world)
            yield LLMDelta(kind="text", text=json.dumps({
                "decision_id": request["decision_id"], "candidate_id": choice,
            }))

    brain = DecisionBrain(RefreshingLLM(), BrainConfig())
    brain.bind_accounting(runtime._admit_model, runtime.store.finish_cognitive_call)
    runtime.decision_brain = brain
    runtime.interrupts_enabled = True
    plan = await runtime._plan_stage_action(deepcopy(world), set(), "", None)
    if choice in {"threat", "moved"}:
        assert plan is None and runtime._strategy_selection is None
        return
    assert plan is not None
    assert plan.step.arguments["shaft"] == (1 if choice == "continue_task" else 4)
    action, selection, _ = runtime._admit_step(plan)
    assert selection is not None and selection.candidate == choice
    assert action.started_event["request_id"] == selection.request_id
    assert action.started_event["strategy_candidate"] == choice
    assert runtime.state["autonomy"]["local_recoveries"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none", "fall", "wet", "jump", "other_session", "unverified", "failed", "stale"])
async def test_verified_descent_needs_return_route_and_dry_landing(mine, fault):
    runtime, world, _ = mine
    plan = await runtime._plan_stage_action(world, set(), "", None)
    prepared, _, _ = runtime._admit_step(plan)
    pending = prepared.pending
    pending["receipt_confirmed"] = fault != "unverified"
    origin = plan.step.verify["origin"]
    landing = {**origin, "z": origin["z"] + 1, "y": origin["y"] - 1}
    current = deepcopy(world)
    current.update(position=landing, revision=world["revision"] + 2)
    data = {"started": True, "stair_route": [origin, landing]}
    status = "succeeded"
    if fault == "failed":
        status = "failed"
    if fault == "fall":
        status = "failed"
        current["position"] = {**landing, "x": -16, "y": -8}
        current["surface_access"].update(in_water=True, settled_dry_footing=False)
        data["reason"] = "return_route_changed"
    elif fault == "wet":
        current["surface_access"].update(in_water=True, settled_dry_footing=False)
    elif fault == "jump":
        landing["x"] += 4
    elif fault == "other_session":
        current["session_id"] = "changed"
    elif fault == "stale":
        current["revision"] = world["revision"]
    data["observation"] = deepcopy(current)
    pending.update(result_data=data, status=status)
    verified, _ = runtime._verify_pending_method_condition(plan.step.verify, current, pending, status, data)
    runtime._record_s4_action_outcomes(pending, status, current, data)
    assert verified is (fault == "none")
    assert runtime.state["s4_descent_segments"] == (5 if verified else 4)
    assert runtime.state["s4_diamond_no_progress"] == (0 if verified else 1)
