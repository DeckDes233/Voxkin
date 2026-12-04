import asyncio
import json
import time
from copy import deepcopy
from dataclasses import replace

import pytest

from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.progress_budget import observe_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.runner import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult
from voxkin.config import BrainConfig
from voxkin.llm.base import LLMDelta


class WaitingLLM:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def stream_chat(self, messages, tools=None):
        request = json.loads(messages[-1]["content"])
        self.calls.append(request)
        self.started.set()
        await self.release.wait()
        yield LLMDelta(kind="text", text=json.dumps({
            "decision_id": request["decision_id"], "candidate_id": "eat_before_travel",
        }))


@pytest.fixture
def expedition(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    world = {
        "session_id": "live", "revision": 4, "ready": True, "alive": True, "is_day": True,
        "dimension": "overworld", "food": 12, "health": 19, "position": {"x": 4, "y": 64, "z": 8},
        "surface_access": {"connected_land": True}, "inventory": {"bread": 2},
        "executor": {"active_action_id": None, "safety_active": False},
    }
    llm = WaitingLLM()
    controller = GoalSupervisor(GOALS["S3"], store, None, lambda: world,
                                decision_brain=DecisionBrain(llm, BrainConfig()))
    controller.task_id = store.create_task("S3", "S3").id
    controller.state = controller._new_state()
    step = StepSpec("另找矿区", "explore_mining_site", {"min_distance": 16},
                    {"type": "s3_mining_relocation", "min_distance": 16})
    yield controller, llm, world, step
    store.close()


@pytest.mark.asyncio
async def test_expedition_chooses_local_skill_and_consumes_decision_once(expedition):
    controller, llm, world, step = expedition
    llm.release.set()
    selected, key, cursor = await controller._select_strategy(step, "ore", 2, world)
    assert selected.tool == "eat_if_hungry" and selected.verify == {"type": "food", "min": 13}
    assert (key, cursor) == ("ore:eat_before_travel", None)
    assert await controller._select_strategy(step, "ore", 2, world) == (step, "ore", 2)
    assert len(llm.calls) == 1
    assert controller.state["counters"]["actions"] == 0


@pytest.mark.asyncio
async def test_reflex_invalidates_request_before_new_snapshot(expedition):
    controller, llm, world, step = expedition
    task = asyncio.create_task(controller._select_strategy(step, "ore", None, world))
    await asyncio.wait_for(llm.started.wait(), 1)
    controller.interrupt_decision({"session_id": "live", "state_revision": 5})
    assert await asyncio.wait_for(task, 1) is None
    assert controller._decision_after == ("live", 5)
    assert not controller._state_usable(world, after=controller._decision_after)[0]
    world["revision"] = 6
    assert controller._state_usable(world, after=controller._decision_after)[0]
    assert not controller.state.get("resolved_strategy_forks")
    await controller.decision_brain.close()


@pytest.mark.asyncio
async def test_stage_deadline_ends_pending_request(expedition):
    controller, llm, world, step = expedition
    controller.state["deadline_at"] = time.time() + 0.08
    assert await asyncio.wait_for(controller._select_strategy(step, "ore", None, world), 1) is None
    assert len(llm.calls) == 1
    assert not controller.state.get("resolved_strategy_forks")
    await controller.decision_brain.close()


@pytest.mark.asyncio
async def test_verified_empty_wood_scan_widens_first_and_coalesces_overlapping_wide_forks(expedition):
    controller, llm, world, _ = expedition
    llm.release.set()
    world.update(day=1)

    def empty_scan(action_id, x, radius):
        world["position"] = {**world["position"], "x": x}
        world["revision"] += 2
        history = controller.state.setdefault("action_history", [])
        history.append({
            "action_id": action_id, "revision": world["revision"] - 1, "session_id": "live",
            "tool": "mine_collect", "status": "blocked", "receipt_confirmed": True,
            "arguments": {"block": "wood_log", "surface_wood": True, "range": radius},
            "result_data": {"observation": deepcopy(world), "reason": "resource_not_found",
                            "resource_search": {"resource": "wood_log", "origin": dict(world["position"]),
                                                "range": radius, "attempted": 0, "inventory_count": 0}},
        })

    empty_scan("narrow", 4, 64)
    wide = StepSpec("实查远处", "mine_collect", {"surface_wood": True, "block": "wood_log", "range": 128}, {})
    assert await controller._select_strategy(wide, "wood:wide", None, world) == (wide, "wood:wide", None)
    assert llm.calls == []

    relocate = StepSpec("换地区", "explore_mining_site", {"min_distance": 16},
                        {"type": "s3_wood_relocation", "min_distance": 16})
    empty_scan("wide1", 4, 128)
    assert (await controller._select_strategy(relocate, "wood:relocate", None, world))[0].tool == "eat_if_hungry"
    controller.state = controller.store.load_goal_state(controller.task_id)
    empty_scan("wide2", 32, 128)
    assert await controller._select_strategy(relocate, "wood:second", None, world) == (relocate, "wood:second", None)
    assert len(llm.calls) == 1
    # 后续走到此前锚点附近搜索圈外，允许重新询问，避免小步移动把去重范围无限延长。
    empty_scan("wide3", 105, 128)
    await controller._select_strategy(relocate, "wood:new", None, world)
    assert len(llm.calls) == 2
    empty_scan("wide4", 108, 128)
    world["inventory"]["spruce_planks"] = 3
    await controller._select_strategy(relocate, "wood:new-stock", None, world)
    assert len(llm.calls) == 3
    await controller.decision_brain.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change, eat_revisions", [
    ("none", [28, 30]),
    ("second_stale", [28, 30]),
    ("inventory", [28]),
    ("position", [28]),
    ("safety_epoch", [28]),
    ("new_session", [28]),
    ("hard_limit", [28]),
    ("started", [28]),
])
async def test_s4_rechecks_one_unstarted_model_choice(tmp_path, change, eat_revisions):
    store = TaskStore(tmp_path / "l3.db")
    store.initialize()
    task = store.create_task("S4", "S4").id
    world = {
        "session_id": "bridge-s4", "revision": 28, "ready": True, "alive": True, "dimension": "overworld",
        "position": {"x": -16.512019280862305, "y": 59, "z": 76.5}, "health": 20, "food": 17,
        "day": 1, "is_day": True, "on_fire": False, "overworld_mining_hostiles": [],
        "surface_access": {"sky_light": 12, "dry_footing": True, "connected_land": True,
                           "exit": {"x": -17, "y": 68, "z": 76}},
        "shelter": {"inside": False, "position": {"x": 35, "y": 65, "z": 121}},
        "inventory": {"apple": 1, "mutton": 2, "crafting_table": 1, "furnace": 1, "cobblestone": 254, "raw_iron": 1},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False, "epoch": 20},
    }
    dispatcher = ActionDispatcher(require_protocol=True)
    llm = WaitingLLM()
    llm.release.set()
    goal = goal_for_stage("S4", budget_mode="adaptive")
    if change == "hard_limit":
        goal = replace(goal, budget=replace(goal.budget, hard_actions=1))
    supervisor = GoalSupervisor(goal, store, dispatcher.dispatch_result, dispatcher.state_snapshot,
                                require_protocol=True, decision_brain=DecisionBrain(llm, BrainConfig()))
    supervisor.task_id, supervisor.state = task, supervisor._new_state()
    initial = supervisor.state
    initial["s4_food_reserve_ready"] = True
    initial["action_history"] = [{
        "action_id": "wood-wide", "session_id": world["session_id"], "revision": 24,
        "tool": "mine_collect", "status": "blocked", "receipt_confirmed": True,
        "method_key": "s4:wood_search:overworld:-1:7:2:land:wood_log:wide",
        "arguments": {"block": "wood_log", "surface_wood": True, "range": 128},
        "result_data": {
            "observation": deepcopy(world), "reason": "resource_not_found",
            "resource_search": {"resource": "wood_log", "origin": dict(world["position"]),
                                "attempted": 0, "range": 128, "inventory_count": 0},
        },
    }]
    store.save_goal_state(task, initial)
    dispatched = []
    eats = []

    async def send(request):
        dispatched.append(request)
        aid = request["action_id"]
        revision = request["state_revision"]
        if request["tool"] != "eat_if_hungry":
            supervisor.stop()
            dispatcher.resolve(ActionResult(action_id=aid, ok=False, status="cancelled"))
            return

        eats.append(request)
        observation = deepcopy(dispatcher.state_snapshot())
        observation["revision"] = revision + 2
        if len(eats) == 1 or change == "second_stale":
            data = {"requested_revision": revision, "expected_revision": revision + 1, "observation": observation,
                    "admission": {"started": change == "started", "retryable": True, "reason": "stale_observation"}}
            if change == "inventory":
                observation["inventory"]["mutton"] = 1
            dispatcher.resolve(ActionResult(action_id=aid, ok=False, status="blocked", data=data))
            if change == "position":
                dispatcher.update_state({**observation, "revision": revision + 3,
                                         "position": {**observation["position"], "z": 77.5}})
            if change == "safety_epoch":
                dispatcher.update_state({**observation, "revision": revision + 3,
                                         "executor": {**observation["executor"], "epoch": 21}})
            if change == "new_session":
                dispatcher.update_state({**observation, "revision": 1, "session_id": "new-bridge"})
        else:
            observation["food"] = 19
            observation["inventory"]["mutton"] -= 1
            dispatcher.resolve(ActionResult(action_id=aid, ok=True, status="succeeded", data={"observation": observation}))

    dispatcher.attach(send)
    dispatcher.update_state(deepcopy(world))
    try:
        result = await asyncio.wait_for(supervisor.run(task, resume=True), 3)
        assert [request["state_revision"] for request in eats] == eat_revisions
        assert all(request["arguments"] == {"threshold": 18, "count": 0} for request in eats)
        followup = {"hard_limit": [], "new_session": ["mine_collect"]}.get(change, ["explore_mining_site"])
        assert [request["tool"] for request in dispatched] == ["eat_if_hungry"] * len(eat_revisions) + followup
        if change == "hard_limit":
            assert result["status"] == "blocked" and supervisor.state["block_reason"] == "budget_hard_limit"
        assert len(llm.calls) == store.cognitive_usage(task)["calls"] == 1
        request_id = llm.calls[0]["decision_id"]
        events = store.events(task)
        selected, = [e["payload"] for e in events if e["kind"] == "goal_strategy_selected"]
        assert selected["event_key"] == "S4:bridge-s4:wood:wood-wide"
        assert selected["request_id"] == request_id and selected["source"] == "llm"
        started = [e["payload"] for e in events if e["kind"] == "goal_action_started" and e["payload"]["tool"] == "eat_if_hungry"]
        assert all(e["event_key"] == selected["event_key"] and e["request_id"] == request_id for e in started)
        if len(eats) == 2:
            assert started[1]["retry_of_action_id"] == eats[0]["action_id"] != eats[1]["action_id"]
        rejected = [e["payload"] for e in events if e["kind"] == "action_rejected_before_start"]
        if change == "started":
            assert rejected == []
        else:
            assert [e["action_id"] for e in rejected] == [eats[0]["action_id"]] + (
                [eats[1]["action_id"]] if change == "second_stale" else [])
        assert dispatcher.state_snapshot()["food"] == (19 if change == "none" else 17)
        assert "wood_log" not in dispatcher.state_snapshot()["inventory"]
        assert supervisor.state["autonomy"]["dispatches"] == len(dispatched)
    finally:
        await supervisor.decision_brain.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("find_wood", [False, True])
async def test_relocated_s3_verifies_untested_arrival_before_suspending_again(tmp_path, find_wood):
    store = TaskStore(tmp_path / "woods.db")
    store.initialize()
    task = store.create_task("S3", "S3").id
    origin, destination = {"x": 10, "y": 70, "z": 20}, {"x": 10, "y": 66, "z": 38}
    world = {"session_id": "new", "revision": 9, "ready": True, "alive": True, "is_day": True, "dimension": "overworld",
             "food": 18, "health": 20, "position": destination, "surface_access": {"connected_land": True, "dry_footing": True},
             "overworld_mining_hostiles": [], "shelter": {"inside": False}, "resource_sites": {},
             "inventory": {"oak_planks": 4, "stick": 5, "crafting_table": 1, "furnace": 1, "coal": 3, "mutton": 3,
                           "raw_iron": 3, "stone_pickaxe": 1}, "executor": {"safety_active": False}}
    actions = []

    async def dispatch(tool, args, timeout, **request):
        actions.append((tool, args))
        world["revision"] += 1
        if tool == "mine_collect" and not find_wood:
            return ActionResult(action_id=request["action_id"], ok=False, status="blocked",
                                data={"observation": deepcopy(world), "reason": "resource_not_found"})
        if tool == "mine_collect":
            world["inventory"]["oak_log"] = 1
        else:
            assert tool == "craft" and args["item"] == "oak_planks"
            del world["inventory"]["oak_log"]
            world["inventory"]["oak_planks"] += 4
        return ActionResult(action_id=request["action_id"], ok=True, status="succeeded", data={"observation": deepcopy(world)})

    goal = goal_for_stage("S3", budget_mode="adaptive")
    supervisor = GoalSupervisor(goal, store, dispatch, lambda: deepcopy(world))
    supervisor.task_id, supervisor.state = task, supervisor._new_state()
    initialize_monitor(supervisor.state)
    observe_progress(supervisor.state, {**world, "revision": 8, "inventory": {**world["inventory"], "oak_log": 1, "oak_planks": 6}},
                     time.time())
    monitor = supervisor.state["autonomy"]
    monitor.update(phase="STAGNATING", review_reason="STAGNATION", escalations=goal.budget.max_escalations)
    hard_deadline = monitor["hard_deadline_at"]
    store.log_event(task, "goal_action_started", {"tool": "explore_mining_site", "session_id": "old",
                    "method_key": "s3:wood_search:wide:relocate_wood", "action_id": "move", "arguments": {"connected_route": True}})
    store.log_event(task, "goal_action_progress", {"phase": "relocating", "action_id": "move",
                    "data": {"relocation": {"origin": origin, "attempted_positions": [destination]}}})
    try:
        assert supervisor._wood_probe_after_relocation(world, monitor) is None
        store.log_event(task, "goal_action_finished", {"tool": "explore_mining_site", "action_id": "move",
                        "status": "succeeded", "condition": "已在新鲜观察中确认换矿区"})
        assert supervisor._wood_probe_after_relocation({**world, "position": origin}, monitor) is None
        assert supervisor._wood_probe_after_relocation({**world, "overworld_mining_hostiles": ["creeper"]}, monitor) is None
        assert supervisor._wood_probe_after_relocation({**world, "surface_access": {}}, monitor) is None
        monitor["dispatches"] = goal.budget.hard_actions
        assert supervisor._wood_probe_after_relocation(world, monitor) is None
        monitor["dispatches"] = 0

        step, key = supervisor._wood_probe_after_relocation(world, monitor)
        await supervisor._execute_step(step, key, None)
        assert actions == [("mine_collect", {"count": 15, "minimum_count": 1, "block": "wood_log", "range": 128, "surface_wood": True})]
        assert store.load_goal_state(task)["s3_wood_probed_moves"] == ["move"]
        if find_wood:
            assert monitor["review_reason"] == "STAGNATION" and monitor["verified_progress"] == 0
            step, key = supervisor._wood_probe_after_relocation(world, monitor)
            await supervisor._execute_step(step, key, None)
            assert monitor["phase"] == "PROGRESSING" and world["inventory"]["oak_planks"] == 8
        assert monitor["hard_deadline_at"] == hard_deadline and monitor["escalations"] == goal.budget.max_escalations
        assert store.cognitive_usage(task)["calls"] == 0
        assert supervisor._wood_probe_after_relocation(world, monitor) is None
    finally:
        store.close()
