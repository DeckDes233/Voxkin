import asyncio
import json
import sqlite3
import time
from copy import deepcopy
from dataclasses import replace

import pytest
from aiohttp import web

from voxkin.agent.actions import ActionDispatcher, ActionError
from voxkin.agent.cognitive_recovery import (
    EXPERIENCE_VERSION, FORTRESS_PASSAGE, diagnosis_ready, fortress_move_verified, interrupt_plan, next_fortress_recovery_survey,
    record_fortress_routes, record_original_attempt, remember_outcome, terminal_failure,
)
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS, goal_for_stage
from voxkin.agent.progress_budget import observe_progress
from voxkin.agent.progress_monitor import initialize_monitor, review
from voxkin.agent.runner import StepSpec
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult
from voxkin.config import BrainConfig, LLMConfig
from voxkin.llm.openai_compat import OpenAICompatLLM


def world():
    return {"ready": True, "alive": True, "session_id": "paper", "revision": 10, "dimension": "overworld",
            "position": {"x": 8, "y": 70, "z": 8}, "surface_access": {"connected_land": True},
            "is_day": True, "food": 15, "health": 20, "inventory": {"bread": 2},
            "executor": {"active_action_id": None, "safety_active": False}}


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh_foot,has_survey,expected", [(False, False, "awaiting_footing"),
                         (True, False, "no_current_survey"), (True, True, "routes_observed")])
async def test_fortress_escalation_waits_once_for_real_footing_before_assessing_measured_routes(tmp_path, fresh_foot, has_survey, expected):
    store = TaskStore(tmp_path / "footing.db")
    store.initialize()
    task = store.create_task("找烈焰棒", "S5")
    foot = {"x": 259, "y": 56, "z": 253}
    st = world()
    st.update(session_id="trial26", revision=118, dimension="the_nether", nether_mining_hostiles=[], food=20,
              position={"x": 259.357, "y": 55.766, "z": 253.5})
    event = asyncio.Event()
    supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: st, observation_event=event)
    supervisor.task_id, supervisor.state = task.id, supervisor._new_state()
    supervisor.request_cognitive_interrupt("NAV_LIVELOCK")
    step = StepSpec("收集", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})
    if has_survey:
        record_fortress_routes(supervisor.state, {"tool": "raid_fortress", "status": "succeeded", "receipt_confirmed": True,
                               "session_id": "trial26", "revision": 114, "action_id": "measured-scout"},
                               {"observation": st, "fortress_recovery": {"origin": foot, "targets": [
                                   {"position": {**foot, "z": 259}, "fortress_floor": True}]}})
    pending = asyncio.create_task(supervisor._select_strategy(step, "rods", None, st))
    await asyncio.sleep(0)
    assert not pending.done()
    assert store.load_goal_state(task.id)["cognitive_checkpoint"]["footing_check"]["revision"] == 118
    assert not supervisor.state.get("pending_action") and store.cognitive_usage(task.id)["calls"] == 0
    if fresh_foot:
        st["nether_footing"] = foot
    st["revision"] = 119
    event.set()
    assert await asyncio.wait_for(pending, 1) is None
    choice = await asyncio.wait_for(supervisor._select_strategy(step, "rods", None, st), 1)
    assert supervisor.state["cognitive_checkpoint"]["facts"]["fortress_recovery_status"] == expected
    if has_survey:
        assert choice[0].tool == "goto" and choice[0].verify["target"] == {**foot, "z": 259}
    else:
        assert choice is None and supervisor.state["block_reason"] == "budget_recovery_exhausted"
    assert supervisor.state["counters"]["actions"] == 0 and store.cognitive_usage(task.id)["calls"] == 0
    store.close()


@pytest.mark.parametrize("changed", ["exposed", "enemy", "different_origin", "missing_survey"])
def test_new_scout_invalidates_prior_routes_and_a_late_old_receipt_cannot_restore_them(changed):
    foot = {"x": 259, "y": 56, "z": 253}
    world26 = dict(world(), dimension="the_nether", nether_mining_hostiles=[], nether_footing=foot,
                   position=foot, revision=118)
    record = {"tool": "raid_fortress", "status": "succeeded", "receipt_confirmed": True,
              "session_id": "paper", "action_id": "first", "revision": 114}
    survey = {"origin": foot, "targets": [{"position": {**foot, "z": 259}, "fortress_floor": True}]}
    original = {"observation": world26, "fortress_recovery": survey}
    ledger = {}
    record_fortress_routes(ledger, record, original)
    assert ledger["s5_cognitive_survey"]["action_id"] == "first"
    updated = dict(original, observation=dict(world26, revision=120))
    if changed == "exposed":
        updated["fortress_recovery"] = dict(survey, exposed=True, targets=[])
    elif changed == "enemy":
        updated["blaze_evidence"] = [{"position": {**foot, "z": 260}}]
    elif changed == "different_origin":
        updated["fortress_recovery"] = dict(survey, origin={**foot, "x": 260})
    else:
        del updated["fortress_recovery"]
    record_fortress_routes(ledger, dict(record, revision=118, action_id="next"), updated)
    record_fortress_routes(ledger, record, original)
    assert "s5_cognitive_survey" not in ledger and ledger["s5_last_scout"]["action_id"] == "next"
    assert ledger["s5_last_scout"]["measured_targets"] == {"exposed": 0, "missing_survey": None}.get(changed, 1)


@pytest.mark.parametrize("shape,visible", [("object", True), ("list", True), ("empty", False),
                                           ("invalid_position", None), ("wrong_dimension", None), ("unconfirmed_foot", None)])
def test_fortress_scout_records_confirmed_blaze_object_at_its_footing(shape, visible):
    # _10 的普通侦察在近敌简表为空时实际看见了约 10 格外的烈焰人。
    foot = {"x": 266, "y": 56, "z": 250}
    sample = dict(world(), dimension="the_nether", nether_mining_hostiles=[], nether_footing=foot, revision=43,
                  position={"x": 266.494, "y": 56, "z": 250.695})
    enemy = {"dimension": "minecraft:the_nether", "position": {"x": 256, "y": 59, "z": 251}}
    evidence = {"object": enemy, "list": [{"position": enemy["position"]}], "empty": [],
                "invalid_position": {**enemy, "position": {"x": float("nan"), "y": 59, "z": 251}},
                "wrong_dimension": {**enemy, "dimension": "minecraft:overworld"}, "unconfirmed_foot": enemy}[shape]
    if shape == "unconfirmed_foot":
        sample["nether_footing"] = {**foot, "x": 267}
    pending = {"tool": "raid_fortress", "status": "succeeded", "receipt_confirmed": True,
               "session_id": "paper", "action_id": "4e4918eb1ebc", "revision": 39}
    data = {"observation": sample, "blaze_evidence": evidence}
    ledger = {}
    record_fortress_routes(ledger, pending, data)
    assert ledger["s5_last_scout"]["visible_blaze"] is visible
    assert ledger["s5_last_scout"]["exposed"] is None
    if visible is not True:
        return

    assert not diagnosis_ready(sample, ledger)
    assert diagnosis_ready(dict(sample, session_id="next-session"), ledger)
    next_foot = {**foot, "x": 268}
    assert diagnosis_ready(dict(sample, position=next_foot, nether_footing=next_foot), ledger)
    fireline = dict(sample, revision=49)
    record_fortress_routes(ledger, dict(pending, action_id="362d466f2a05", status="failed", revision=45),
                           {"observation": fireline, "reason": "fortress_fireline_blocked",
                            "fortress_recovery": {"origin": foot, "exposed": True, "targets": []}})
    record_fortress_routes(ledger, pending, data)
    assert ledger["s5_last_scout"]["action_id"] == "362d466f2a05"
    assert ledger["s5_last_scout"]["visible_blaze"] is None and ledger["s5_last_scout"]["exposed"] is True
    assert not diagnosis_ready(fireline, ledger)


def test_confirmed_exposure_clears_old_survey_with_optional_model_interrupts_disabled(tmp_path):
    store = TaskStore(tmp_path / "no-model.db")
    store.initialize()
    try:
        foot = {"x": 259, "y": 56, "z": 253}
        st = dict(world(), dimension="the_nether", position=foot, nether_footing=foot, nether_mining_hostiles=[])
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: st, interrupts_enabled=False)
        supervisor.task_id = store.create_task("找烈焰棒", "S5").id
        supervisor.state = supervisor._new_state()
        supervisor.state["s5_cognitive_survey"] = {"action_id": "older"}
        pending = {"tool": "raid_fortress", "action_id": "exposed", "revision": 9, "session_id": "paper", "receipt_confirmed": True}
        data = {"observation": st, "reason": "fortress_fireline_blocked",
                "fortress_recovery": {"origin": foot, "exposed": True, "targets": []}}
        supervisor._record_known_terminal_failure(pending, "failed", st, data, "当前处于火线")
        assert "s5_cognitive_survey" not in supervisor.state
        assert supervisor.state["s5_last_scout"]["exposed"] is True
    finally:
        store.close()


@pytest.mark.asyncio
async def test_physical_search_failures_recover_and_next_task_uses_verified_experience(tmp_path):
    requests = []
    async def chat(req):
        request = json.loads((await req.json())["messages"][-1]["content"])
        requests.append(request)
        return web.json_response({"choices": [{"message": {"content": json.dumps(
            {"decision_id": request["decision_id"], "candidate_id": "change_site"})}}],
            "usage": {"total_tokens": 114}})
    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    server = web.AppRunner(app)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 0).start()
    adapter = OpenAICompatLLM(LLMConfig(base_url=f"http://127.0.0.1:{server.addresses[0][1]}/v1", api_key="fixture", stream=False))
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        for run, source in enumerate(("llm", "experience")):
            state = world()
            dispatched = []
            async def dispatch(tool, args, timeout, **kwargs):
                state["revision"] += 1
                dispatched.append(tool)
                data = {}
                if dispatched.count("explore_mining_site"):
                    if tool == "explore_mining_site":
                        origin = dict(state["position"])
                        state["position"]["x"] += 18
                        data["relocation"] = {"origin": origin, "destination": dict(state["position"])}
                    else:
                        state["inventory"].update(wooden_pickaxe=1, crafting_table=1, oak_log=1)
                    status = "succeeded"
                else:
                    data["reason"] = "resource_not_found"
                    status = "blocked"
                return ActionResult(action_id=kwargs["action_id"], ok=status == "succeeded", status=status,
                                    detail=status, data={**data, "observation": deepcopy(state)})
            brain = DecisionBrain(adapter, BrainConfig())
            s = GoalSupervisor(GOALS["S0"], store, dispatch, lambda: deepcopy(state), decision_brain=brain)
            task_id = store.create_task("恢复原采木任务", "S0").id
            result = await asyncio.wait_for(s.run(task_id), 5)
            assert result["ok"], result
            assert dispatched == ["mine_collect", "mine_collect", "explore_mining_site", "mine_collect"]
            assert len(requests) == 1 and requests[0]["facts"]["layer"] == "L2"
            event = next(e for e in store.events(task_id) if e["kind"] == "cognitive_recovery_selected")
            assert event["payload"]["source"] == source
            usage = store.cognitive_usage(task_id)
            assert usage["calls"] == (1 if run == 0 else 0)
            if run == 0:
                assert usage["reported_tokens"] == 114 and usage["unknown_cost"] == 1
            failed = s.state["cognitive_failures"][-1]
            rows = store.recovery_experiences(failed["context"], EXPERIENCE_VERSION)
            assert any(r["outcome"] == "success" and r["candidate"] == "change_site" for r in rows)
            verified = next(r for r in rows if r["outcome"] == "success" and r["task_id"] == task_id)
            assert verified["evidence"]["scope"] == "original_resource"
            assert verified["evidence"]["stock_before"] == 0 and verified["evidence"]["stock_after"] == 1
            assert any(r["outcome"] == "action_verified" and r["action_id"] == verified["action_id"] for r in rows)
            assert any(r["outcome"] == "failure" and r["task_id"] == task_id for r in rows)
            assert store.recovery_experiences(failed["context"], EXPERIENCE_VERSION + 1) == []
            await brain.close()
    finally:
        await adapter.close()
        await server.cleanup()
        store.close()


@pytest.mark.asyncio
async def test_recovery_keeps_real_terminal_across_restarts_but_waits_for_original_resource(tmp_path, monkeypatch):
    path = tmp_path / "tasks.db"
    state = world()
    store = TaskStore(path)
    store.initialize()
    task = store.create_task("木料", "S0").id

    async def dispatch(tool, args, timeout, **kwargs):
        state["revision"] += 1
        if tool == "explore_mining_site":
            start = dict(state["position"])
            state["position"]["x"] += 18
            data = {"observation": deepcopy(state), "relocation": {"origin": start, "destination": dict(state["position"])}}
            return ActionResult(action_id=kwargs["action_id"], ok=True, status="succeeded", data=data)
        return ActionResult(action_id=kwargs["action_id"], ok=False, status="blocked",
                            data={"observation": deepcopy(state), "reason": "resource_not_found"})

    step = StepSpec("查木", "mine_collect", {"block": "wood_log"},
                    {"type": "inventory", "items": {"wood_log": 1}}, effect_class="replan")
    supervisor = GoalSupervisor(GOALS["S0"], store, dispatch, lambda: deepcopy(state))
    supervisor.task_id, supervisor.state = task, supervisor._new_state()
    supervisor.request_cognitive_interrupt("NAV_LIVELOCK")
    chosen, method, cursor = await supervisor._select_strategy(step, "wood", None, state)
    context = supervisor.state["cognitive_checkpoint"]["context"]

    def crash(*args, **kwargs):
        raise RuntimeError("Core stopped during experience accounting")

    monkeypatch.setattr(supervisor, "_advance_after_success", crash)
    try:
        with pytest.raises(RuntimeError, match="Core stopped"):
            await supervisor._execute_step(chosen, method, cursor)
        pending = store.load_goal_state(task)["pending_action"]
        assert pending["status"] == "succeeded" and pending["cognitive_terminal_saved"] is True
        assert pending["result_data"]["observation"]["position"]["x"] == 26
    finally:
        store.close()

    store = TaskStore(path)
    store.initialize()
    supervisor = GoalSupervisor(GOALS["S0"], store, dispatch, lambda: deepcopy(state))
    supervisor.task_id, supervisor.state = task, store.load_goal_state(task)
    try:
        assert await supervisor._reconcile_pending(state)
        rows = store.recovery_experiences(context, EXPERIENCE_VERSION)
        assert [(r["outcome"], r["action_id"]) for r in rows] == [("action_verified", pending["action_id"])]
        # 旧版的换位成功仍在审计，不能掩盖新版的原任务未进展。
        store.record_experience(task, "legacy", "success", 1, context, "change_site", {}, 600)
        assert supervisor.state.get("cognitive_followup")
        await supervisor._execute_step(step, "wood", None)
        failed = supervisor.state["action_history"][-1]
        terminal = next(r for r in store.recovery_experiences(context, EXPERIENCE_VERSION) if r["outcome"] == "failure")
        assert terminal["evidence"]["original_action_id"] == failed["action_id"]
        assert terminal["evidence"]["stock_before"] == terminal["evidence"]["stock_after"] == 0
        assert supervisor.state.get("cognitive_followup") is None

        # 迟到或重复的报文不能把同一恢复重新写成成功。
        later = deepcopy(failed["result_data"])
        later["observation"]["inventory"]["oak_log"] = 1
        record_original_attempt(store, task, supervisor.state, failed, later)
        assert {r["outcome"] for r in store.recovery_experiences(context, EXPERIENCE_VERSION)} == {"action_verified", "failure"}
        assert [r["action_id"] for r in store.recovery_experiences(context, 1)] == ["legacy"]
    finally:
        store.close()


def test_sqlite_call_gate_survives_restart_and_unknown_limits_fail_closed(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    cfg = BrainConfig(max_calls_per_task=3, max_calls_per_fault=2, interrupt_cooldown_s=30)
    def admit(ident, fault, event):
        return store.admit_cognitive_call(3, ident, "L2", fault, event, cfg)
    assert admit("a", "nav", "e1") == "admitted"
    store.finish_cognitive_call("a", "timed_out", {})
    store.close()
    store = TaskStore(path)
    assert admit("b", "nav", "e1") == "duplicate"
    assert admit("b", "nav", "e2") == "cooldown"
    cfg.max_reported_tokens = 100
    assert admit("b", "different", "e2") == "token_limit_or_unknown"
    cfg.max_reported_tokens = None
    cfg.interrupt_cooldown_s = 0
    assert admit("b", "nav", "e2") == "admitted"
    assert admit("c", "nav", "e3") == "circuit_open"
    assert admit("c", "other", "e4") == "admitted"
    assert admit("d", "other", "e5") == "call_limit"
    store.record_experience(3, "test", "success", 1, "env", "move", {}, -1)
    assert store.recovery_experiences("env", 1) == []
    store.close()


@pytest.mark.asyncio
async def test_new_revision_discards_provider_answer_and_no_route_suspends_checkpoint(tmp_path):
    from voxkin.llm.base import LLMDelta

    started = asyncio.Event()
    release = asyncio.Event()
    class Slow:
        async def stream_chat(self, messages):
            prompt = json.loads(messages[-1]["content"])
            started.set()
            await release.wait()
            yield LLMDelta("text", json.dumps({"decision_id": prompt["decision_id"], "candidate_id": "change_site"}))

    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = world()
    brain = DecisionBrain(Slow(), BrainConfig())
    s = GoalSupervisor(GOALS["S0"], store, None, lambda: deepcopy(state), decision_brain=brain)
    s.task_id = store.create_task("停滞", "S0").id
    s.state = s._new_state()
    s.request_cognitive_interrupt("NAV_LIVELOCK")
    step = StepSpec("取原木", "mine_collect", {"block": "wood_log"}, {})
    task = asyncio.create_task(s._select_strategy(step, "wood", 2, deepcopy(state)))
    await asyncio.wait_for(started.wait(), 1)
    checkpoint = store.load_goal_state(s.task_id)["cognitive_checkpoint"]
    assert checkpoint["original_method"] == "wood" and "candidate" not in checkpoint
    state["revision"] += 1
    release.set()
    assert await task is None and "candidate" not in s.state["cognitive_checkpoint"]
    state["surface_access"]["connected_land"] = False
    assert await s._select_strategy(step, "wood", 2, deepcopy(state)) is None
    assert store.load_goal_state(s.task_id)["block_reason"] == "budget_recovery_exhausted"
    assert not s.state.get("pending_action")
    await brain.close()
    store.close()


def test_failed_connected_route_excluded_and_first_level_recovery_keeps_control():
    state = world()
    row = {"revision": 9, "session_id": "paper", "tool": "explore_mining_site",
           "receipt_confirmed": True, "status": "blocked", "arguments": {"connected_route": True},
           "result_data": {"observation": deepcopy(state)}, "baseline_position": dict(state["position"])}
    ledger = {"cognitive_signal": "NAV_LIVELOCK", "action_history": [row]}
    original = StepSpec("取原木", "mine_collect", {"block": "wood_log"}, {})
    assert set(interrupt_plan("S0", state, ledger, original, "wood").options) == {"take_meal"}
    approved = StepSpec("局部恢复", "explore_mining_site", {}, {"type": "autonomy_relocation"})
    assert interrupt_plan("S0", state, ledger, approved, "local_recovery") is None
    row["receipt_confirmed"] = False
    assert set(interrupt_plan("S0", state, ledger, original, "wood").options) == {"change_site", "take_meal"}


@pytest.mark.parametrize("case", ["no_movement", "old_observation", "new_session", "unconfirmed", "not_started", "canceled"])
def test_unverified_recovery_never_creates_success_experience(tmp_path, case):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        state = world()
        start = dict(state["position"])
        state["position"]["x"] += 17 if case != "no_movement" else 0
        data = {"observation": state}
        row = {"action_id": "move", "status": "succeeded", "receipt_confirmed": case != "unconfirmed",
               "session_id": "paper", "revision": 9,
               "cognitive_recovery": {"position": start, "dimension": "overworld", "candidate": "change_site",
                                      "goal": "S0", "event": "nav1", "fault": "nav", "source": "llm", "context": "env"}}
        if case == "new_session":
            state["session_id"] = "other"
        if case == "old_observation":
            row["revision"] = state["revision"]
        if case == "not_started":
            data["admission"] = {"started": False}
        if case == "canceled":
            row["status"] = "cancelled"
        assert not remember_outcome(store, 1, row, data, success=True)
        assert store.recovery_experiences("env", EXPERIENCE_VERSION) == []
    finally:
        store.close()


def test_provider_budget_keeps_partial_usage_and_only_uses_named_usd_cost(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        cfg = BrainConfig(max_reported_cost_usd=0.01)
        assert store.admit_cognitive_call(1, "a", "L3", "fork", "1", cfg) == "admitted"
        store.finish_cognitive_call("a", "completed", {"prompt_tokens": 8, "completion_tokens": 3, "cost_usd": .01})
        assert store.cognitive_usage(1) == {"calls": 1, "reported_tokens": 11, "unknown_tokens": 0,
                                             "reported_cost_usd": .01, "unknown_cost": 0}
        assert store.admit_cognitive_call(1, "b", "L2", "nav", "2", cfg) == "cost_limit_or_unknown"
        assert store.admit_cognitive_call(2, "c", "L3", "fork", "3", cfg) == "admitted"
        store.finish_cognitive_call("c", "timed_out", {"prompt_tokens": 8, "total_cost": .005, "cost_usd": 10**500})
        assert store.cognitive_usage(2)["unknown_cost"] == 1
        assert store.cognitive_usage(2)["unknown_tokens"] == 1
    finally:
        store.close()


@pytest.mark.asyncio
async def test_busy_accounting_falls_back_before_contacting_model(tmp_path):
    from voxkin.llm.base import LLMDelta

    class UnexpectedModel:
        called = False

        async def stream_chat(self, messages):
            self.called = True
            yield LLMDelta("text", "{}")

    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    provider = UnexpectedModel()
    brain = DecisionBrain(provider, BrainConfig())
    other = sqlite3.connect(str(path))
    try:
        other.execute("begin immediate")
        brain.bind_accounting(lambda ident, key: store.admit_cognitive_call(1, ident, "L2", "nav", key, brain.config),
                              store.finish_cognitive_call)
        brain.select("event", {"move": "移步", "eat": "吃饭"}, {})
        assert await brain.wait_ready("event") is None and not provider.called
        assert brain.describe()["accounting_unavailable"] == 1
        assert store.cognitive_usage(1)["calls"] == 0
    finally:
        await brain.close()
        other.close()
        store.close()


@pytest.mark.asyncio
async def test_s5_covered_corridor_and_spawner_camp_need_verified_world_progress(tmp_path):
    from voxkin.llm.base import LLMDelta

    # 使用 _13 存档的砖面、最近掩体、刷怪笼和遮挡走廊坐标。此处的 Bridge 和模型为测试替身。
    st = world()
    foot = {"x": 270, "y": 56, "z": 250}
    spawner = {"x": 276, "y": 59, "z": 264}
    st.update(dimension="the_nether", nether_footing=foot, nether_mining_hostiles=[], food=20, off_hand="shield",
              position={"x": 270.5, "y": 56, "z": 250.5}, inventory={"iron_sword": 1, "shield": 1})
    route = {"origin": foot, "spawner": spawner, "targets": [
        {"position": {**foot, "x": x}, "fortress_floor": True} for x in (278, 276)]}

    class ChooseCamp:
        async def stream_chat(self, messages):
            ask = json.loads(messages[-1]["content"])
            assert set(ask["candidates"]) == {"survey_corridor", "camp_spawner"}
            assert ask["facts"]["survey_receipt"] == "scout"
            st["revision"] += 1
            supervisor.observe_decision_safety(st)
            yield LLMDelta("text", json.dumps({"decision_id": ask["decision_id"], "candidate_id": "camp_spawner"}))

    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    brain = DecisionBrain(ChooseCamp(), BrainConfig())
    try:
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: deepcopy(st), decision_brain=brain)
        supervisor.task_id = store.create_task("烈焰棒", "S5").id
        supervisor.state = supervisor._new_state()
        record_fortress_routes(supervisor.state, {"tool": "raid_fortress", "status": "succeeded", "revision": 9,
                               "session_id": "paper", "action_id": "scout", "receipt_confirmed": True},
                               {"observation": deepcopy(st), "fortress_recovery": route})
        supervisor.request_cognitive_interrupt("REPEATED_FAILURE")
        step = StepSpec("收棒", "collect_blaze_rods", {"count": 2}, {})
        selected, _, _ = await supervisor._select_strategy(step, "s5:collect", None, deepcopy(st))
        assert selected.arguments["camp_spawner"] == spawner
        checkpoint = supervisor.state["cognitive_checkpoint"]
        assert checkpoint["source"] == "llm" and store.cognitive_usage(supervisor.task_id)["calls"] == 1
        pending = {"tool": selected.tool, "status": "succeeded", "receipt_confirmed": True, "action_id": "camp",
                   "session_id": st["session_id"], "revision": st["revision"], "cognitive_recovery": checkpoint,
                   "expected_condition": selected.verify}
        st["revision"] += 1
        assert not remember_outcome(store, supervisor.task_id, pending, {"observation": deepcopy(st)}, success=True)
        st["inventory"]["blaze_rod"] = 1
        assert remember_outcome(store, supervisor.task_id, pending, {"observation": deepcopy(st)}, success=True)
        target = route["targets"][0]["position"]
        move = {**pending, "baseline_position": dict(st["position"]), "expected_condition": {"target": target}}
        assert not fortress_move_verified(move, {"observation": st})
        st.update(position=target, nether_footing=target)
        assert fortress_move_verified(move, {"observation": st})
        st["nether_footing"] = foot
        assert not fortress_move_verified(move, {"observation": st})
    finally:
        await brain.close()
        store.close()


@pytest.mark.asyncio
async def test_empty_fortress_recovery_asks_for_real_receipt_before_replanning(tmp_path):
    requests = []
    state = world()
    foot = {"x": 270, "y": 56, "z": 250}
    destination = {**foot, "x": 278}
    state.update(dimension="the_nether", position=foot, nether_footing=foot, nether_mining_hostiles=[], food=20)
    dispatched = []

    async def chat(req):
        prompt = json.loads((await req.json())["messages"][-1]["content"])
        requests.append(prompt)
        state["revision"] += 1  # Bridge 在模型响应前发送同脚位心跳。
        candidate = {"decision_id": prompt["decision_id"], "candidate_id": "survey_routes"}
        frames = [{"model": "fixture-reported", "choices": [{"delta": {"content": json.dumps(candidate)}}]},
                  {"choices": [], "usage": {"prompt_tokens": 128, "completion_tokens": 18, "total_tokens": 146}}]
        body = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
        return web.Response(text=body, content_type="text/event-stream")

    async def dispatch(tool, args, timeout, **kwargs):
        dispatched.append(tool)
        state["revision"] += 1
        data = {}
        if tool == "raid_fortress":
            assert args == {"recovery_survey_only": True}
            data["fortress_recovery"] = {"origin": foot, "targets": [{"position": destination, "fortress_floor": True}]}
        elif tool == "goto":
            state.update(position=destination, nether_footing=destination)
        elif tool == "collect_blaze_rods":
            state["inventory"]["blaze_rod"] = 2
        return ActionResult(action_id=kwargs["action_id"], ok=True, status="succeeded",
                            data={**data, "observation": deepcopy(state)})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    adapter = OpenAICompatLLM(LLMConfig(base_url=f"http://127.0.0.1:{runner.addresses[0][1]}/v1", api_key="fixture",
                                       model="fixture-requested", stream=True))
    brain = DecisionBrain(adapter, BrainConfig())
    store = TaskStore(tmp_path / "diagnosis.db")
    store.initialize()
    try:
        task_id = store.create_task("收集烈焰棒", "S5").id
        supervisor = GoalSupervisor(GOALS["S5"], store, dispatch, lambda: deepcopy(state), decision_brain=brain)
        supervisor.task_id, supervisor.state = task_id, supervisor._new_state()
        supervisor.request_cognitive_interrupt("NAV_LIVELOCK")
        original = StepSpec("收棒", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})

        diagnosis, key, cursor = await supervisor._select_strategy(original, "rods", None, deepcopy(state))
        assert diagnosis.tool == "raid_fortress" and len(requests) == 1 and not dispatched
        facts = requests[0]["facts"]
        assert facts["decision_mode"] == "diagnosis" and facts["inferences"]["recovery_gate"] == "NO_VALID_RECOVERY"
        assert facts["observations"]["nether_footing"] == list(foot.values())
        assert "accessible_covered_fortress_routes" in facts["unknowns"]
        assert facts["original_goal"] == GOALS["S5"].goal_id and facts["method"] == "rods"
        assert await supervisor._execute_step(diagnosis, key, cursor) == "done"
        assert supervisor.state["cognitive_signal"] == "NAV_LIVELOCK"
        recomputed = interrupt_plan("S5", state, supervisor.state, original, "rods")
        assert recomputed and not store.recovery_experiences(recomputed.context, EXPERIENCE_VERSION)

        recovery, key, cursor = await supervisor._select_strategy(original, "rods", None, deepcopy(state))
        assert recovery.tool == "goto" and recovery.verify["target"] == destination
        context = supervisor.state["cognitive_checkpoint"]["context"]
        assert await supervisor._execute_step(recovery, key, cursor) == "done"
        assert await supervisor._execute_step(original, "rods", None) == "done"
        assert dispatched == ["raid_fortress", "goto", "collect_blaze_rods"] and len(requests) == 1
        rows = store.recovery_experiences(context, EXPERIENCE_VERSION)
        recovered = next(row for row in rows if row["outcome"] == "success")
        assert recovered["evidence"]["stock_after"] == 2
        assert recovered["evidence"]["diagnosis_request_id"] == requests[0]["decision_id"]
        events = {event["kind"]: event["payload"] for event in reversed(store.events(task_id, limit=50))}
        assert events["cognitive_diagnosis_observed"]["verified"] is True
        assert events["cognitive_diagnosis_selected"]["candidate"] == "survey_routes"
        assert events["cognitive_recovery_selected"]["diagnosis_action_id"] == events["cognitive_diagnosis_observed"]["action_id"]
        assert events["cognitive_resume_original"]["verified"] is True
    finally:
        await brain.close()
        await adapter.close()
        await runner.cleanup()
        store.close()

    with sqlite3.connect(tmp_path / "diagnosis.db") as connection:
        row = connection.execute("select event_key,provider,requested_model,model,http_status,ttft_ms,elapsed_ms,"
                                 "input_tokens,output_tokens,tokens,candidate_id from cognitive_calls").fetchone()
    assert row[0] == events["cognitive_diagnosis_observed"]["event_key"]
    assert row[1:5] == ("openai_compat", "fixture-requested", "fixture-reported", 200)
    assert 0 <= row[5] <= row[6]
    assert row[7:] == (128, 18, 146, "survey_routes")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_outcome", ["completed", "timed_out"])
async def test_empty_local_routes_probe_once_and_keep_checkpoint(tmp_path, provider_outcome):
    from voxkin.llm.base import LLMDelta

    state = world()
    state.update(surface_access={"covered_footing": True}, overworld_mining_hostiles=[], food=19)
    calls = 0
    dispatched = []

    class Diagnose:
        async def stream_chat(self, messages):
            nonlocal calls
            calls += 1
            prompt = json.loads(messages[-1]["content"])
            if provider_outcome == "timed_out":
                await asyncio.Event().wait()
            yield LLMDelta("text", json.dumps({"decision_id": prompt["decision_id"], "candidate_id": "observe_here"}))

    async def dispatch(tool, args, timeout, **kwargs):
        dispatched.append(tool)
        state["revision"] += 1
        return ActionResult(action_id=kwargs["action_id"], ok=True, status="succeeded", data={"observation": deepcopy(state)})

    path = tmp_path / "cave.db"
    # 只有超时分支缩短时限；成功分支不把机器调度耗时当模型失败。
    config = BrainConfig(timeout_s=.05) if provider_outcome == "timed_out" else BrainConfig()
    brain = DecisionBrain(Diagnose(), config)
    store = TaskStore(path)
    store.initialize()
    task_id = store.create_task("继续找铁", "S5").id
    original = StepSpec("旧路线", "goto", {"x": 20, "y": 70, "z": 8}, {})
    supervisor = GoalSupervisor(GOALS["S5"], store, dispatch, lambda: deepcopy(state), decision_brain=brain)
    supervisor.task_id, supervisor.state = task_id, supervisor._new_state()
    supervisor.request_cognitive_interrupt("PATH_UNREACHABLE")
    try:
        probe, key, cursor = await supervisor._select_strategy(original, "old_route", None, deepcopy(state))
        assert probe.tool == "observe"
        assert await supervisor._execute_step(probe, key, cursor) == "done"
        assert dispatched == ["observe"]
        await brain.close()
    finally:
        store.close()

    reopened = TaskStore(path)
    reopened.initialize()
    next_brain = DecisionBrain(Diagnose(), BrainConfig())
    try:
        supervisor = GoalSupervisor(GOALS["S5"], reopened, dispatch, lambda: deepcopy(state), decision_brain=next_brain)
        supervisor.task_id, supervisor.state = task_id, reopened.load_goal_state(task_id)
        assert await supervisor._select_strategy(original, "old_route", None, deepcopy(state)) is None
        assert supervisor.state["block_reason"] == "budget_recovery_exhausted"
        assert supervisor.state["cognitive_checkpoint"]["original_method"] == "old_route"
        assert supervisor.state["counters"]["actions"] == 1 and calls == 1
        events = {event["kind"]: event["payload"] for event in reopened.events(task_id)}
        assert events["cognitive_call_skipped"]["reason"] == "diagnosis_already_tried"
        expected_source = "llm" if provider_outcome == "completed" else "local"
        assert events["cognitive_diagnosis_selected"]["source"] == expected_source
    finally:
        await next_brain.close()
        reopened.close()


@pytest.mark.asyncio
async def test_diagnosis_preserves_safety_when_scout_confirms_current_fire_line(tmp_path):
    from voxkin.llm.base import LLMDelta

    class Unexpected:
        called = False

        async def stream_chat(self, messages):
            self.called = True
            yield LLMDelta("text", "{}")

    state = world()
    position = {"x": 270, "y": 57, "z": 249}
    state.update(dimension="the_nether", position=position, nether_footing=position, nether_mining_hostiles=[], food=20)
    provider = Unexpected()
    brain = DecisionBrain(provider, BrainConfig())
    store = TaskStore(tmp_path / "exposed.db")
    store.initialize()
    try:
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: deepcopy(state), decision_brain=brain)
        supervisor.task_id, supervisor.state = store.create_task("等待脱离火线", "S5").id, supervisor._new_state()
        record_fortress_routes(supervisor.state, {"tool": "raid_fortress", "status": "succeeded", "revision": 9,
                               "session_id": "paper", "action_id": "exposure", "receipt_confirmed": True},
                               {"observation": deepcopy(state), "fortress_recovery": {"origin": position, "exposed": True, "targets": []}})
        supervisor.request_cognitive_interrupt("REPEATED_FAILURE")
        original = StepSpec("收棒", "collect_blaze_rods", {"count": 2}, {})
        assert await supervisor._select_strategy(original, "rods", None, deepcopy(state)) is None
        skipped = next(event for event in store.events(supervisor.task_id) if event["kind"] == "cognitive_call_skipped")
        assert skipped["payload"]["reason"] == "unsafe_context"
        assert not provider.called and store.cognitive_usage(supervisor.task_id)["calls"] == 0
        assert supervisor.state["cognitive_checkpoint"]["original_goal"] == GOALS["S5"].goal_id
    finally:
        await brain.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("worker", ["live", "timeout", "restart", "stop", "expired", "reflex"])
async def test_fortress_scout_rejection_waits_until_fresh_and_safe(tmp_path, monkeypatch, worker):
    # 独立实机 _12 的 rev36→44 由替身复现。后续安全帧用于检查恢复合同。
    if worker == "timeout":
        monkeypatch.setattr("voxkin.agent.goal_supervisor.MAX_READY_WAIT_S", 0.08)
    foot = {"x": 254, "y": 59, "z": 250}
    requested_rev, rejected_rev = (4, 7) if worker == "reflex" else (36, 44)
    observed = {**world(), "revision": requested_rev, "dimension": "the_nether", "position": foot,
                "nether_footing": foot, "food": 20, "nether_mining_hostiles": [], "on_fire": False,
                "inventory": {"diamond_pickaxe": 1, "iron_sword": 1, "shield": 1, "bread": 8}}
    distances = (3.898,) if worker == "reflex" else (0.50, 1.40, 3.36, 3.61)
    threats = [{"name": "blaze", "distance": dist} for dist in distances]
    rejected, continued = asyncio.Event(), asyncio.Event()
    requests = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "raid_fortress" and args["scout_only"] is True
        requests.append((action_id, observed["revision"]))
        if len(requests) == 1:
            observed.update(revision=rejected_rev, health=18.33, nether_mining_hostiles=threats)
            if worker == "reflex":
                # 受控 Paper 先拒绝本地安全占用，再检查版本。
                observed.update(ready=False, executor={"active_action_id": None, "safety_active": True})
            rejected.set()
            return ActionResult(action_id, False, status="blocked", data={
                "admission": {"started": False, "retryable": True,
                              "reason": "safety_active" if worker == "reflex" else "stale_observation"},
                "observation": deepcopy(observed),
            })
        continued.set()
        return ActionResult(action_id, False, status="unknown")

    async def announce(_):
        pass

    path = tmp_path / "fortress-safety.db"
    store = TaskStore(path)
    store.initialize()
    manager = RunManager(dispatch, lambda: deepcopy(observed), announce, store,
                         runs_dir=tmp_path / "runs", interrupts_enabled=False)
    try:
        start = await manager.start("S5", budget_mode="adaptive")
        task_id = start["task_id"]
        await asyncio.wait_for(rejected.wait(), 1)
        ledger = store.load_goal_state(task_id)
        hard_deadline = ledger["autonomy"]["hard_deadline_at"]
        assert ledger["status"] == "waiting" and ledger["pending_action"] is None
        assert ledger["s5_fortress_safety_wait"]["revision"] == rejected_rev
        assert ledger["counters"]["actions"] == ledger["autonomy"]["escalations"] == 0
        if worker == "timeout":
            assert (await asyncio.wait_for(manager.wait(), 2))["result"]["status"] == "waiting"
        elif worker in {"restart", "stop", "expired"}:
            await manager.close()
            store.close()
            store = TaskStore(path)
            store.initialize()
            manager = RunManager(dispatch, lambda: deepcopy(observed), announce, store,
                                 runs_dir=tmp_path / "runs", interrupts_enabled=False)
            assert not manager.on_state_update(observed) and manager.current_task_id is None
            if worker == "stop":
                manager.request_stop()
                assert store.load_goal_state(task_id)["status"] == "paused_by_user"
                assert store.get_task(task_id).status == "cancelled"
                observed.update(revision=47, nether_mining_hostiles=[])
                assert not manager.on_state_update(observed) and len(requests) == 1
                return
            if worker == "expired":
                parked = store.load_goal_state(task_id)
                parked["autonomy"]["hard_deadline_at"] = time.time() - 1
                store.save_goal_state(task_id, parked)
                observed.update(ready=False, executor={"safety_active": True, "active_action_id": None})
                assert manager.on_state_update(observed)
                final = await asyncio.wait_for(manager.wait(), 2)
                assert final["result"]["block_reason"] == "budget_hard_limit"
                assert store.get_task(task_id).status == "blocked" and len(requests) == 1
                return
        # 拒绝回执同一帧即使看起来安全也不能恢复。下一帧仍近敌时亦须等。
        observed.update(ready=True, executor=world()["executor"], nether_mining_hostiles=[])
        assert not manager.on_state_update(observed)
        await asyncio.sleep(0)
        observed.update(revision=rejected_rev + 1, nether_mining_hostiles=threats)
        assert not manager.on_state_update(observed)
        await asyncio.sleep(0)
        observed.update(revision=rejected_rev + 2, nether_mining_hostiles=[], nether_footing=None)
        assert not manager.on_state_update(observed)
        await asyncio.sleep(0)
        assert len(requests) == 1 and store.cognitive_usage(task_id)["calls"] == 0

        safe_rev = rejected_rev + 3
        observed.update(revision=safe_rev, nether_footing=foot)
        manager.on_state_update(observed)
        await asyncio.wait_for(continued.wait(), 2)
        assert manager.current_task_id == task_id and [rev for _, rev in requests] == [requested_rev, safe_rev]
        ledger = store.load_goal_state(task_id)
        assert "s5_fortress_safety_wait" not in ledger
        assert ledger["autonomy"]["hard_deadline_at"] == hard_deadline and ledger["autonomy"]["escalations"] == 0
        assert [event["payload"]["safe_revision"] for event in store.events(task_id)
                if event["kind"] == "fortress_safety_wait_resolved"] == [safe_rev]
    finally:
        await manager.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["live", "saved_receipt", "queried_receipt", "disconnected_receipt",
                                  "restart_wait", "hard_limit", "stop",
                                  "cleared", "ordinary", "player", "unconfirmed", "not_started", "other_session"])
async def test_blaze_collection_waits_only_after_real_same_session_safety_preemption(tmp_path, monkeypatch, case):
    # 重演 B2 的 rev62、实际抢占回执 rev71、近敌仍在的 rev81→93。Bridge 与最后的清险帧为替身。
    foot = {"x": 262, "y": 56, "z": 266}
    feet = {"x": 262.4533651568371, "y": 56, "z": 266.7}
    threats = [{"name": "blaze", "distance": 3.2894721043791915}]
    inventory = {"diamond_pickaxe": 1, "iron_sword": 1, "shield": 1, "blaze_rod": 1}
    observed = {**world(), "revision": 62, "dimension": "the_nether", "food": 20,
                "position": {"x": 262.6219835183914, "y": 56, "z": 266.7}, "nether_footing": foot,
                "nether_mining_hostiles": threats if case == "ordinary" else [], "inventory": inventory}
    observed["executor"].update(epoch=49, safety_handoff_pending=False)
    terminal = {**observed, "revision": 71, "ready": False, "health": 14, "nether_footing": None,
                "position": {"x": 262.49772050453186, "y": 56.42527412219723, "z": 266.7},
                "nether_mining_hostiles": [{"name": "blaze", "distance": 0.9683798185249816}],
                "executor": {**observed["executor"], "epoch": 52, "safety_active": True}}
    receipt = {"preempt_cause": "safety_priority", "observation": terminal,
               "safety_interruption": {"event": "damage", "source_id": 117, "source_type": "hostile",
                                       "source_name": "blaze", "safety_action_id": "reflex-damage-b2"}}
    if case == "player":
        receipt["preempt_cause"] = "player_priority"
    elif case == "not_started":
        receipt["admission"] = {"started": False}

    released = {**observed, "revision": 81, "health": 17.366666793823242, "position": feet,
                "nether_mining_hostiles": [] if case == "cleared" else threats,
                "executor": {**observed["executor"], "epoch": 57}}
    if case == "other_session":
        released["session_id"] = "new-bridge"

    step = StepSpec("收棒", "collect_blaze_rods", {"count": 3, "radius": 48, "timeout_s": 300},
                    {"type": "inventory", "items": {"blaze_rod": 3}}, timeout_s=310, effect_class="replan")
    monkeypatch.setattr("voxkin.agent.goal_supervisor.choose_s5_action", lambda world, ledger: (step, None))
    dispatched = []
    queried = []
    first_sent, continued = asyncio.Event(), asyncio.Event()

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "collect_blaze_rods"
        dispatched.append((action_id, observed["revision"]))
        if len(dispatched) == 1 and case != "ordinary":
            observed.update(deepcopy(terminal))
            first_sent.set()
            if case == "unconfirmed":
                raise ActionError("替身未确认终态", status="preempted", action_id=action_id, data=receipt)
            return ActionResult(action_id, False, status="preempted", data=deepcopy(receipt))
        continued.set()
        return ActionResult(action_id, False, status="unknown")

    async def action_status(action_id, **kwargs):
        queried.append(action_id)
        assert case == "queried_receipt"
        return ActionStatusResult(action_id, "preempted", "局部安全抢占", deepcopy(receipt))

    async def announce(_):
        pass

    path = tmp_path / "blaze-safety.db"
    store = TaskStore(path)
    store.initialize()

    def make_manager():
        return RunManager(dispatch, lambda: deepcopy(observed), announce, store, runs_dir=tmp_path / "runs",
                          action_status=action_status, interrupts_enabled=False)

    manager = make_manager()
    try:
        task_id = (await manager.start("S5", budget_mode="adaptive"))["task_id"]
        if case == "ordinary":
            await asyncio.wait_for(continued.wait(), 1)
            assert dispatched[0][1] == 62
            assert not store.load_goal_state(task_id).get("s5_fortress_safety_wait")
            return

        await asyncio.wait_for(first_sent.wait(), 1)
        ledger = store.load_goal_state(task_id)
        hard_deadline = ledger["autonomy"]["hard_deadline_at"]
        assert ledger["pending_action"]["status"] == "preempted"
        assert ledger["autonomy"]["dispatches"] == 1
        if case in {"saved_receipt", "queried_receipt", "disconnected_receipt"}:
            await manager.close()
            if case == "queried_receipt":
                ledger = store.load_goal_state(task_id)
                ledger["pending_action"].update(status="unknown", receipt_confirmed=False, result_data={})
                store.save_goal_state(task_id, ledger)
            store.close()
            store = TaskStore(path)
            store.initialize()
            manager = make_manager()
            if case == "disconnected_receipt":
                observed.clear()
                manager.on_bridge_unavailable()
                disconnected = store.load_goal_state(task_id)
                assert disconnected["status"] == "disconnected"
                assert disconnected["pending_action"]["status"] == "preempted"

        observed.update(deepcopy(released))
        manager.on_state_update(observed)
        if case in {"cleared", "player", "unconfirmed", "not_started", "other_session"}:
            await asyncio.wait_for(continued.wait(), 2)
            assert not store.load_goal_state(task_id).get("s5_fortress_safety_wait")
            assert [revision for _, revision in dispatched] == [62, 81]
            return

        for _ in range(20):
            ledger = store.load_goal_state(task_id)
            if ledger["status"] == "waiting" and ledger.get("s5_fortress_safety_wait"):
                break
            await asyncio.sleep(0)

        waiting = ledger["s5_fortress_safety_wait"]
        assert waiting["action_id"] == dispatched[0][0] and waiting["terminal_revision"] == 71
        assert waiting["revision"] == 81 and ledger["pending_action"] is None
        assert waiting["nether_mining_hostiles"] == threats
        assert ledger["last_observation"]["inventory"]["blaze_rod"] == 1
        assert queried == ([dispatched[0][0]] if case == "queried_receipt" else [])
        assert ledger["counters"]["actions"] == ledger["autonomy"]["escalations"] == 0
        assert ledger["autonomy"]["dispatches"] == 1 and ledger["autonomy"]["local_recoveries"] == 0
        assert not ledger["counters"]["admission_rejections_total"]

        if case in {"restart_wait", "hard_limit", "stop"}:
            await manager.close()
            store.close()
            store = TaskStore(path)
            store.initialize()
            manager = make_manager()
            assert not manager.on_state_update(observed)
        if case == "hard_limit":
            ledger = store.load_goal_state(task_id)
            ledger["autonomy"]["hard_deadline_at"] = time.time() - 1
            store.save_goal_state(task_id, ledger)
            assert manager.on_state_update(observed)
            final = await asyncio.wait_for(manager.wait(), 2)
            assert final["result"]["block_reason"] == "budget_hard_limit" and len(dispatched) == 1
            return
        if case == "stop":
            manager.request_stop()
            observed.update(revision=94, health=18.8, nether_mining_hostiles=[])
            assert not manager.on_state_update(observed)
            assert store.load_goal_state(task_id)["status"] == "paused_by_user" and len(dispatched) == 1
            return

        for revision in (83, 88, 93):
            observed.update(revision=revision, health=18.8,
                            nether_mining_hostiles=[{"name": "blaze", "distance": 0.7976592848878308}])
            manager.on_state_update(observed)
            await asyncio.sleep(0)
        assert len(dispatched) == 1 and not continued.is_set()
        assert store.cognitive_usage(task_id)["calls"] == 0

        observed.update(revision=94, nether_mining_hostiles=[])
        manager.on_state_update(observed)
        await asyncio.wait_for(continued.wait(), 2)
        assert manager.current_task_id == task_id
        assert [revision for _, revision in dispatched] == [62, 94]
        assert dispatched[0][0] != dispatched[1][0]
        ledger = store.load_goal_state(task_id)
        assert "s5_fortress_safety_wait" not in ledger
        assert ledger["autonomy"]["hard_deadline_at"] == hard_deadline and ledger["autonomy"]["escalations"] == 0
        assert [event["payload"]["safe_revision"] for event in store.events(task_id)
                if event["kind"] == "fortress_safety_wait_resolved"] == [94]
    finally:
        await manager.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "hostile", "footing", "inventory", "session", "goal", "hard_limit"])
async def test_recheck_paid_fortress_recovery_after_confirmed_stale_admission(tmp_path, change):
    # 重演 _26 保存的 rev21 → rev23 准入拒绝，两个 Bridge 回执均由替身产生。
    foot = {"x": 259, "y": 55, "z": 253}
    spawner = {"x": 252, "y": 59, "z": 251}
    state = {**world(), "revision": 21, "dimension": "the_nether", "food": 20, "on_fire": False,
             "position": {"x": 259.5059944121607, "y": 55, "z": 253.5}, "nether_footing": foot,
             "nether_mining_hostiles": [], "inventory": {"iron_sword": 1, "shield": 1}, "off_hand": "shield"}
    actions = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "collect_blaze_rods" and args["camp_spawner"] == spawner
        actions.append(action_id)
        if len(actions) == 1:
            state["revision"] = 23
            return ActionResult(action_id, False, status="blocked", data={
                "admission": {"started": False, "retryable": True, "reason": "stale_observation"},
                "observation": deepcopy(state),
            })
        # 同一次升级重新准入后，复现已真实执行过的守候无进展回执。
        state.update(revision=31, position={"x": 259.3972914566813, "y": 56, "z": 253.5}, nether_footing=None)
        return ActionResult(action_id, False, status="partial", data={
            "reason": "fortress_approach_required", "observation": deepcopy(state),
        })

    store = TaskStore(tmp_path / "admission-26.db")
    store.initialize()
    goal = goal_for_stage("S5", budget_mode="adaptive")
    try:
        supervisor = GoalSupervisor(goal, store, dispatch, lambda: deepcopy(state))
        supervisor.task_id = store.create_task("烈焰棒", "S5").id
        supervisor.state = supervisor._new_state()
        ledger = supervisor.state
        initialize_monitor(ledger)
        observe_progress(ledger, state, ledger["created_at"])
        monitor = ledger["autonomy"]
        monitor.update(phase="ESCALATING", reason="REPEATED_SEQUENCE", escalations=1, incident_open=True)
        record_fortress_routes(ledger, {
            "tool": "raid_fortress", "receipt_confirmed": True, "status": "succeeded",
            "action_id": "b641e613fd41", "session_id": "paper", "revision": 20,
        }, {"observation": deepcopy(state), "fortress_recovery": {"origin": foot, "spawner": spawner, "targets": []}})
        failure = terminal_failure("S5", {
            "tool": "collect_blaze_rods", "action_id": "18dfca90a6f1", "session_id": "paper", "revision": 17,
            "status": "partial", "receipt_confirmed": True, "method_key": "rods",
            "result_data": {"reason": "fortress_approach_required", "observation": deepcopy(state)},
        })
        assert failure is not None
        ledger["cognitive_failures"] = [failure]
        supervisor.request_cognitive_interrupt("REPEATED_SEQUENCE")
        survey = StepSpec("侦察", "raid_fortress", {}, {"type": "result_event", "event": "fortress_route_found"})
        camp, camp_key, cursor = await supervisor._select_strategy(survey, "scout", None, deepcopy(state))
        saved_key = ledger["cognitive_checkpoint"]["event_key"]
        assert await supervisor._execute_step(camp, camp_key, cursor) == "retry"
        assert ledger["autonomy"]["escalations"] == 1 and ledger["counters"]["actions"] == 0
        assert ledger["counters"]["admission_retries"][camp_key] == 1
        assert ledger["counters"]["method_failures"] == {}
        assert ledger["action_history"][-1]["status"] == "rejected_before_start"

        # 从 SQLite 加载已付升级。重新准入前仍检查当前现场与预算。
        supervisor.state = ledger = store.load_goal_state(supervisor.task_id)
        state["revision"] += 1
        if change == "hostile":
            state["nether_mining_hostiles"] = [{"name": "blaze"}]
        elif change == "footing":
            state.update(position={**foot, "x": 260}, nether_footing={**foot, "x": 260})
        elif change == "inventory":
            state["inventory"]["blaze_rod"] = 1
        elif change == "session":
            state["session_id"] = "new-paper-session"
        elif change == "goal":
            ledger["cognitive_checkpoint"]["original_goal"] = "stage:s6"
        elif change == "hard_limit":
            ledger["autonomy"]["dispatches"] = ledger["budget"]["hard_actions"]
        retry = supervisor._retry_fortress_admission(deepcopy(state))
        assert "cognitive_admission_retry" not in ledger
        if change is not None:
            assert retry is None and len(actions) == 1
            invalid = next(event["payload"] for event in store.events(supervisor.task_id)
                           if event["kind"] == "cognitive_recovery_invalidated")
            assert invalid["event_key"] == saved_key and invalid["reason"] == "admission_context_changed"
            return

        assert retry == (camp, camp_key)
        await supervisor._execute_step(*retry, None)
        assert len(actions) == 2 and actions[0] != actions[1]
        assert ledger["autonomy"]["escalations"] == 1 and ledger["autonomy"]["dispatches"] == 2
        assert ledger["counters"]["actions"] == 1 and ledger["counters"]["method_failures"][camp_key] == 1
        proven = store.events(supervisor.task_id, limit=30)
        readmission = next(event["payload"] for event in proven if event["kind"] == "cognitive_recovery_admission_retried")
        assert readmission["event_key"] == saved_key and readmission["action_id"] == actions[0]
        assert len([event for event in proven if event["kind"] == "cognitive_recovery_selected"]) == 1
        assert store.cognitive_usage(supervisor.task_id)["calls"] == 0
        disposition, _ = review(ledger, state, ledger["created_at"] + 1)
        assert disposition == "interrupt" and ledger["autonomy"]["escalations"] == 2
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["collected", "stale_again", "safety", "footing", "inventory",
                                     "session", "expired", "candidate", "damage", "hostile", "hard_limit"])
async def test_original_fortress_collection_gets_one_strict_readmission_after_verified_move(tmp_path, outcome, monkeypatch):
    # 重演 88c29e9 已封存的走位落点与准入回执。WebSocket 对端和后继采棒回执使用测试替身。
    foot = {"x": 263, "y": 56, "z": 250}
    inventory = {"iron_sword": 1, "shield": 1, "cobblestone": 157, "diamond_pickaxe": 1}
    state = {**world(), "revision": 51, "dimension": "the_nether", "health": 19.2, "food": 20,
             "position": {"x": 263.51059841276407, "y": 56, "z": 250.62222809463324},
             "nether_footing": foot, "nether_mining_hostiles": [], "inventory": inventory, "on_fire": False}
    state["executor"].update(epoch=30, safety_handoff_pending=False)
    safe_receipt = {**state, "revision": 55, "health": 20, "food": 19,
                    "position": {"x": 263.5192045123238, "y": 56, "z": 250.36776319418547}}
    action = StepSpec("采棒", "collect_blaze_rods", {"count": 2, "radius": 48, "timeout_s": 300},
                      {"type": "inventory", "items": {"blaze_rod": 2}}, timeout_s=310, effect_class="replan")
    method = "s5:collect_blaze_rods:stock:2:area:8:7"
    recovery_action = "d1a6b583b7eb"
    dispatcher = ActionDispatcher(require_protocol=True)
    sent = []

    async def bridge(message):
        assert message["tool"] == action.tool and message["arguments"] == action.arguments
        sent.append((message["action_id"], message["state_revision"]))
        if len(sent) == 1:
            latest = deepcopy(safe_receipt)
            assert message["state_revision"] == 51
            result = ActionResult(message["action_id"], False, status="blocked", data={
                "requested_revision": 51, "expected_revision": 54, "observation": latest,
                "admission": {"started": False, "retryable": True, "reason": "stale_observation"},
            })
        elif outcome == "stale_again":
            assert message["state_revision"] == 55
            result = ActionResult(message["action_id"], False, status="blocked", data={
                "requested_revision": 55, "expected_revision": 56, "observation": {**safe_receipt, "revision": 57},
                "admission": {"started": False, "retryable": True, "reason": "stale_observation"},
            })
        else:
            assert outcome == "collected" and message["state_revision"] == 55
            result = ActionResult(message["action_id"], True, status="succeeded", data={
                "observation": {**safe_receipt, "revision": 57, "inventory": {**inventory, "blaze_rod": 2}},
            })
        dispatcher.resolve(result)

    dispatcher.attach(bridge)
    assert dispatcher.update_state(deepcopy(state))
    store = TaskStore(tmp_path / "original-collect-admission.db")
    store.initialize()
    goal = goal_for_stage("S5", budget_mode="adaptive")
    try:
        supervisor = GoalSupervisor(goal, store, dispatcher.dispatch_result, dispatcher.state_snapshot)
        supervisor.task_id = store.create_task("烈焰棒", "S5").id
        supervisor.state = ledger = supervisor._new_state()
        initialize_monitor(ledger)
        observe_progress(ledger, state, ledger["created_at"])
        ledger["autonomy"].update(escalations=1, dispatches=11, phase="STAGNATING")
        ledger["counters"].update(actions=3, admission_retries={method: 3}, admission_rejections_total={method: 6})
        ledger["budget"]["hard_actions"] = 12 if outcome == "hard_limit" else 13
        ledger["cognitive_followup"] = {
            "action_id": recovery_action, "context": "same-s5-fortress", "candidate": "survey_corridor",
            "resource": "blaze_rod", "verified_at": time.time(), "stock_after_recovery": 0,
            "evidence": {"goal": goal.goal_id, "original_method": method, "session_id": state["session_id"],
                         "dimension": state["dimension"], "revision": 51, "after": dict(state["position"]),
                         "accepted_condition": {"type": "cognitive_fortress_move", "target": foot},
                         "source": "local", "event_key": "L2:fortress:move", "request_id": None},
        }
        assert await supervisor._execute_step(action, method, None) == "retry"
        saved = store.load_goal_state(supervisor.task_id)
        assert saved["counters"]["actions"] == 3 and saved["autonomy"]["dispatches"] == 12
        assert saved["counters"]["admission_rejections_total"][method] == 7
        assert saved["s5_original_blaze_admission_retry"]["revision"] == 55
        assert saved["autonomy"]["escalations"] == 1 and not saved.get("cognitive_signal")

        if outcome not in {"collected", "stale_again"}:
            supervisor.state = saved
            latest = {**deepcopy(safe_receipt), "revision": 56}
            if outcome == "safety":
                latest["executor"]["safety_active"] = True
            elif outcome == "footing":
                latest.update(nether_footing={**foot, "z": 249}, position={**foot, "z": 249})
            elif outcome == "inventory":
                latest["inventory"].pop("shield")
            elif outcome == "session":
                latest["session_id"] = "different-session"
            elif outcome == "expired":
                saved["s5_original_blaze_admission_retry"]["expires_at"] = time.time() - 1
            elif outcome == "candidate":
                saved["cognitive_followup"]["candidate"] = "regroup_waypoint"
            elif outcome == "damage":
                latest["health"] = 19
            elif outcome == "hostile":
                latest["nether_mining_hostiles"] = [{"name": "blaze", "distance": 1.5}]
            assert supervisor._retry_original_blaze_admission(latest) is None
            assert len(sent) == 1 and saved["autonomy"]["dispatches"] == 12
            assert saved["block_reason"] == ("budget_hard_limit" if outcome == "hard_limit" else
                                              "blaze_admission_context_changed")
            return

        async def choose_again(*args, **kwargs):
            pytest.fail("重新准入原采棒时不应再次选择恢复动作")

        monkeypatch.setattr(supervisor, "_select_strategy", choose_again)
        result = await asyncio.wait_for(supervisor.run(supervisor.task_id, resume=True), 3)
        saved = store.load_goal_state(supervisor.task_id)
        assert [revision for _, revision in sent] == [51, 55]
        assert sent[0][0] != sent[1][0] and saved["autonomy"]["dispatches"] == 13
        assert saved["autonomy"]["escalations"] == 1
        assert store.cognitive_usage(supervisor.task_id)["calls"] == 0
        records = store.recovery_experiences("same-s5-fortress", EXPERIENCE_VERSION)
        if outcome == "collected":
            assert result["block_reason"] == "budget_hard_limit"
            assert saved["counters"]["actions"] == 4
            assert [(row["outcome"], row["evidence"]["original_action_id"]) for row in records] == [("success", sent[1][0])]
        else:
            assert result["block_reason"] == "budget_admission_retries"
            assert saved["counters"]["actions"] == 3 and not records
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "damage", "hostile", "position", "inventory", "hunger", "session", "dimension",
                                    "cancelled", "suspend_goal"])
async def test_model_observation_survives_passive_healing_at_same_safe_fortress_footing(tmp_path, change):
    from voxkin.llm.base import LLMDelta

    # 用受控 Paper 试验的前后回执端点重演。模型与第 180 版中间帧均为测试替身。
    foot = {"x": 271, "y": 57, "z": 249}
    state = {**world(), "dimension": "the_nether", "revision": 174, "health": 17.724882125854492, "food": 20,
             "nether_footing": foot, "position": {"x": 271.68116905876974, "y": 57, "z": 249.41096517229803},
             "on_fire": False, "nether_mining_hostiles": [], "inventory_free_slots": 8}
    calls = []
    actions = []

    class Observe:
        async def stream_chat(self, messages):
            prompt = json.loads(messages[-1]["content"])
            calls.append(prompt["decision_id"])
            assert prompt["facts"]["revision"] == 174
            assert set(prompt["candidates"]) == {"observe_here", "suspend_goal"}
            state.update(revision=180, health=17.991552352905273)
            if change == "damage":
                state["health"] = 17.2
            elif change == "hostile":
                state["nether_mining_hostiles"] = [{"name": "blaze"}]
            elif change == "position":
                new_foot = {**foot, "x": 272}
                state.update(position=new_foot, nether_footing=new_foot)
            elif change == "inventory":
                state["inventory"]["bread"] = 1
            elif change == "hunger":
                state["food"] = 19
            elif change == "session":
                state["session_id"] = "rebuilt-paper-connection"
            elif change == "dimension":
                state.update(dimension="overworld", overworld_mining_hostiles=[])
            elif change == "cancelled":
                supervisor.invalidate_decision()
            candidate = "suspend_goal" if change == "suspend_goal" else "observe_here"
            yield LLMDelta("text", json.dumps({"decision_id": prompt["decision_id"], "candidate_id": candidate}))

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "observe" and state["revision"] == 180
        actions.append(action_id)
        state["revision"] = 181
        return ActionResult(action_id, True, status="succeeded", data={"observation": deepcopy(state)})

    store = TaskStore(tmp_path / "readonly-regeneration.db")
    store.initialize()
    brain = DecisionBrain(Observe(), BrainConfig())
    try:
        supervisor = GoalSupervisor(GOALS["S5"], store, dispatch, lambda: deepcopy(state), decision_brain=brain)
        supervisor.task_id = store.create_task("收集烈焰棒", "S5").id
        supervisor.state = supervisor._new_state()
        supervisor.state["s5_recovery_survey_sites"] = [[state["session_id"], *foot.values()]]
        supervisor.request_cognitive_interrupt("STALE_ADMISSION")
        original = StepSpec("收集烈焰棒", "collect_blaze_rods", {"count": 2}, {})
        selection = await supervisor._select_strategy(original, "rods", None, deepcopy(state))
        assert len(calls) == 1
        if change is not None:
            assert selection is None and not actions
            assert not any(e["kind"] == "cognitive_diagnosis_selected" for e in store.events(supervisor.task_id))
            return

        assert selection is not None
        assert await supervisor._execute_step(*selection) == "done"
        events = {e["kind"]: e["payload"] for e in store.events(supervisor.task_id)}
        picked = events["cognitive_diagnosis_selected"]
        confirmed = events["cognitive_diagnosis_observed"]
        assert picked["source"] == "llm" and picked["request_id"] == calls[0]
        assert (picked["requested_revision"], picked["revision"], confirmed["revision"]) == (174, 180, 181)
        assert confirmed["request_id"] == picked["request_id"] and confirmed["action_id"] == actions[0]
        assert confirmed["verified"] is True and supervisor.state["status"] != "done"
    finally:
        await brain.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["stale_then_success", "stale_cap", "other_footing", "other_session",
                                     "nearby_hostile", "started_failed", "local_rejection"])
async def test_unstarted_fortress_survey_releases_only_its_own_site_until_admission_cap(tmp_path, outcome):
    # 按真实 c51ad7df5fc9 记录的脚位、观察版本和启动前拒绝重演。没有连接 Paper。
    foot = {"x": 271, "y": 57, "z": 249}
    pos = {"x": 271.68116905876974, "y": 57, "z": 249.41096517229803}
    state = {**world(), "dimension": "the_nether", "revision": 172, "health": 17.658214569091797, "food": 20,
             "nether_footing": foot, "position": pos, "nether_mining_hostiles": [], "on_fire": False}
    attempts = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "raid_fortress" and args == {"recovery_survey_only": True}
        attempts.append(action_id)
        state.update(revision=172 + 2 * len(attempts), health=17.724882125854492)
        if outcome == "started_failed":
            return ActionResult(action_id, False, status="failed", data={
                "reason": "fortress_survey_footing_changed", "observation": deepcopy(state),
            })
        if outcome == "stale_then_success" and len(attempts) == 2:
            return ActionResult(action_id, True, status="succeeded", data={
                "observation": deepcopy(state), "fortress_recovery": {"origin": foot, "targets": []},
            })
        if outcome == "other_footing":
            moved = {**foot, "x": 272}
            state.update(position=moved, nether_footing=moved)
        elif outcome == "other_session":
            state["session_id"] = "new-paper"
        elif outcome == "nearby_hostile":
            state["nether_mining_hostiles"] = [{"name": "blaze"}]
        admission = {"started": False, "retryable": True, "reason": "stale_observation"}
        if outcome == "local_rejection":
            admission["source"] = "core"
        return ActionResult(action_id, False, status="blocked", data={
            "admission": admission, "observation": deepcopy(state),
        })

    store = TaskStore(tmp_path / "fortress-survey-admission.db")
    store.initialize()
    goal = goal_for_stage("S5", budget_mode="adaptive")
    try:
        supervisor = GoalSupervisor(goal, store, dispatch, lambda: deepcopy(state))
        supervisor.task_id = store.create_task("要塞侦察", "S5").id
        supervisor.state = ledger = supervisor._new_state()
        initialize_monitor(ledger)
        observe_progress(ledger, state, ledger["created_at"])
        previous_sites = [["paper", x, 56, 240] for x in range(230, 262)]
        ledger["s5_recovery_survey_sites"] = deepcopy(previous_sites)
        method = "s5:fortress_recovery_survey"
        survey = next_fortress_recovery_survey(state, ledger)
        assert survey is not None
        await supervisor._execute_step(survey, method, None)
        if outcome in {"stale_then_success", "stale_cap"}:
            saved = store.load_goal_state(supervisor.task_id)
            assert saved["s5_recovery_survey_sites"] == previous_sites
            assert saved["action_history"][-1]["survey_reservation_released"] is True
            assert saved["counters"]["actions"] == 0 and saved["counters"]["admission_retries"][method] == 1
            supervisor.state = ledger = saved
            assert next_fortress_recovery_survey(state, ledger) == survey
            await supervisor._execute_step(survey, method, None)
            if outcome == "stale_cap":
                assert next_fortress_recovery_survey(state, ledger) == survey
                await supervisor._execute_step(survey, method, None)

        confirmed = store.load_goal_state(supervisor.task_id)
        assert confirmed["s5_recovery_survey_sites"] == [*previous_sites[1:], ["paper", *foot.values()]]
        observed_rejections = [e["payload"] for e in store.events(supervisor.task_id)
                               if e["kind"] == "action_rejected_before_start"]
        if outcome == "stale_then_success":
            assert confirmed["s5_cognitive_survey"]["action_id"] == attempts[-1]
            assert confirmed["counters"]["actions"] == 1
            assert confirmed["counters"]["admission_retries"][method] == 0
            assert [e.get("survey_retry_available") for e in observed_rejections] == [True]
        elif outcome == "stale_cap":
            assert confirmed["counters"]["actions"] == 0 and len(attempts) == 3
            assert [e.get("survey_retry_available") for e in observed_rejections] == [True, True, None]
        else:
            assert len(attempts) == 1
            assert not any(e.get("survey_retry_available") for e in observed_rejections)
        assert next_fortress_recovery_survey({**state, "position": pos, "nether_footing": foot,
                                             "session_id": "paper", "nether_mining_hostiles": []}, confirmed) is None
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["same_site", "changed_site", "second_stale"])
async def test_reuses_model_survey_once_when_bridge_never_started_it(tmp_path, later):
    foot = {"x": 258, "y": 56, "z": 249}
    state = {**world(), "dimension": "the_nether", "revision": 53, "on_fire": False,
             "position": {"x": 258.410, "y": 56, "z": 249.5}, "nether_footing": foot,
             "executor": {"epoch": 23, "safety_active": False, "active_action_id": None},
             "nether_mining_hostiles": [], "food": 20, "inventory": {"shield": 1, "iron_sword": 1}}
    actions = []

    async def dispatch(tool, arguments, timeout, *, action_id, **kwargs):
        assert tool == "raid_fortress" and arguments == {"recovery_survey_only": True}
        actions.append(action_id)
        state["revision"] += 2
        if len(actions) == 1 or later == "second_stale":
            return ActionResult(action_id, False, status="blocked", data={
                "admission": {"started": False, "retryable": True, "reason": "stale_observation"},
                "observation": deepcopy(state),
            })
        return ActionResult(action_id, True, status="succeeded", data={
            "observation": deepcopy(state), "fortress_recovery": {"origin": foot, "targets": []},
        })

    store = TaskStore(tmp_path / "model-survey-admission.db")
    store.initialize()
    try:
        supervisor = GoalSupervisor(goal_for_stage("S5", budget_mode="adaptive"), store, dispatch, lambda: deepcopy(state))
        supervisor.task_id = store.create_task("继续采棒", "S5").id
        supervisor.state = ledger = supervisor._new_state()
        initialize_monitor(ledger)
        observe_progress(ledger, state, ledger["created_at"])
        supervisor.request_cognitive_interrupt("RECOVERY_FAILED")
        rods = StepSpec("补烈焰棒", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})
        plan = interrupt_plan("S5", state, ledger, rods, "original_rods")
        assert plan.facts["fortress_recovery_status"] == "no_current_survey"
        survey = next_fortress_recovery_survey(state, ledger)
        method = f"l2:{plan.fault}:survey_routes"
        checkpoint = {"diagnosis_attempt": {"method_key": method, "event_key": plan.key,
                                             "candidate": "survey_routes", "request_id": "model-selection",
                                             "session_id": state["session_id"], "fault": plan.fault}}
        ledger["cognitive_checkpoint"] = checkpoint

        await supervisor._execute_step(survey, method, None)
        assert ledger["counters"]["actions"] == 0 and ledger["autonomy"]["dispatches"] == 1
        if later == "changed_site":
            state.update(revision=56, position={**state["position"], "x": 260.5}, nether_footing={**foot, "x": 260})
        selection = await supervisor._select_recovery_diagnosis(plan, rods, "original_rods", state, checkpoint)
        if later == "changed_site":
            assert selection is None and len(actions) == 1
        else:
            assert selection == (survey, method, None)
            await supervisor._execute_step(survey, method, None)
            assert len(set(actions)) == 2 and ledger["autonomy"]["dispatches"] == 2
            if later == "second_stale":
                assert await supervisor._select_recovery_diagnosis(plan, rods, "original_rods", state, checkpoint) is None
                assert ledger["counters"]["actions"] == 0 and len(actions) == 2
            else:
                assert ledger["s5_cognitive_survey"]["action_id"] == actions[-1]
                assert ledger["counters"]["actions"] == 1
            event, = [e for e in store.events(supervisor.task_id) if e["kind"] == "cognitive_diagnosis_resumed"]
            assert event["payload"]["request_id"] == "model-selection" and event["payload"]["action_id"] == actions[0]
    finally:
        store.close()


def test_fortress_passage_keeps_same_site_survey_and_rod_goal_from_paper_branch_fixture():
    # 使用受控 _06 的 rev75、三个实测终点和已确认足迹。只重演 Core 选择。
    foot = {"x": 271, "y": 57, "z": 244}
    west = {"x": 268, "y": 57, "z": 247}
    east = {"x": 274, "y": 57, "z": 247}
    south = {"x": 271, "y": 57, "z": 250}
    position = {"x": 271.49385437434694, "y": 57, "z": 244.49589738962166}
    nether = {**world(), "dimension": "the_nether", "position": position, "nether_footing": foot, "revision": 75, "food": 20,
              "nether_mining_hostiles": [], "inventory": {"iron_sword": 1, "shield": 1, "diamond_pickaxe": 1}}
    ledger = {"cognitive_signal": "STAGNATION", "goal_id": "stage:s5", "s5_fortress_footsteps": [east, west, south, foot]}
    record_fortress_routes(ledger, {"tool": "raid_fortress", "status": "succeeded", "revision": 71,
                           "session_id": nether["session_id"], "action_id": "c133a0cbf125", "receipt_confirmed": True},
                           {"observation": nether, "fortress_recovery": {"origin": foot, "spawner": {"x": 252, "y": 59, "z": 251},
                            "targets": [{"position": target, "fortress_floor": True} for target in [south, east, west]]}})
    failure = terminal_failure("S5", {"tool": "collect_blaze_rods", "status": "partial", "revision": 61,
                               "receipt_confirmed": True, "action_id": "ff08154725a1", "session_id": nether["session_id"],
                               "method_key": "rods", "result_data": {"reason": "fortress_approach_required",
                                                                    "observation": {**nether, "revision": 65}}})
    assert failure is not None
    ledger["cognitive_failures"] = [failure]
    key = "s5:raid_fortress:default:chunk:16:15:passage:271:57:244:east"
    mine = StepSpec("开巷", "strip_mine", {"direction": "east", "length": 12},
                    {"type": "position", "target": {"x": 283.5, "y": 57, "z": 244.5},
                     "radius": 2, "dimension": "the_nether"}, effect_class="replan")
    unrelated = interrupt_plan("S5", nether, ledger, mine, key)
    assert unrelated is not None and unrelated.facts["fortress_recovery_status"] == "unrelated_action"
    assert unrelated.goal_resource is None and not unrelated.options

    passage = replace(mine, verify={**mine.verify, "site": FORTRESS_PASSAGE})
    plan = interrupt_plan("S5", nether, ledger, passage, key)
    assert plan is not None and plan.goal_resource == "blaze_rod" and plan.event == "ff08154725a1"
    assert plan.facts["survey_receipt"] == "c133a0cbf125"
    # 靠近已有刷怪笼可以用旧落点，三个已踩落点都不能当作新的走廊。
    assert set(plan.options) == {"approach_spawner"}
    assert plan.options["approach_spawner"].verify["target"] == west

    changed = interrupt_plan("S5", {**nether, "nether_mining_hostiles": [{"name": "blaze"}]}, ledger, passage, key)
    assert changed.facts["fortress_recovery_status"] == "unsafe_state" and not changed.options
