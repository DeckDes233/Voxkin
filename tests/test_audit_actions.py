import asyncio
import json
from contextlib import closing


from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.arbiter import ActionArbiter, ActionTicket
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.game_interaction import GameInteraction
from voxkin.agent.run_manager import RunManager
from voxkin.agent.runner import StepSpec, TaskRunner
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionProgress, ActionResult
from voxkin.config import BrainConfig
from voxkin.events import TurnTimeline
from voxkin.llm.base import LLMDelta


def _ready_world():
    return {
        "session_id": "paper", "revision": 1, "ready": True, "alive": True, "health": 20,
        "dimension": "overworld", "position": {"x": 0, "y": 65, "z": 0},
        "inventory": {"stone_pickaxe": 1, "stone_sword": 1, "furnace": 1},
        "executor": {"active_action_id": None, "safety_active": False},
    }


def _store(path):
    store = TaskStore(path / "tasks.db")
    store.initialize()
    return store


async def _noop(*args, **kwargs):
    pass


async def test_audit_replaced_player_turn_cannot_submit_a_world_action():
    game = GameInteraction()
    turn = TurnTimeline(request_id="replaced")
    turn.meta["game_stop_epoch"] = game.stop_epoch
    sent = []

    async def action_handler(call, action_turn):
        sent.append((call, action_turn))
        return "done"

    game.action_handler = action_handler
    result = await game.dispatch({"name": "collect_blocks", "arguments": {}}, turn, "player", lambda: False)
    assert (result[0], sent) == ("cancelled", [])


async def test_audit_player_tool_loop_stops_when_an_action_outcome_is_unknown():
    game = GameInteraction()
    game.state_provider = lambda: {}
    llm_calls, actions = [], []

    async def stream(messages, tools=None):
        llm_calls.append(tools)
        name = "place_block" if len(llm_calls) == 1 else "collect_blocks"
        if len(llm_calls) <= 2:
            yield LLMDelta(kind="tool_call", tool_call={"name": name, "arguments": {}})

    async def execute(call, turn, **options):
        actions.append(call["name"])
        return "unknown", "Bridge 未确认结果"

    turn = TurnTimeline(request_id="place")
    deltas = [delta async for delta in game.follow_tools(
        turn, "放下方块", [{"role": "user", "content": "放下方块"}], [{"x": True}], {},
        stream, lambda *a, **kw: asyncio.create_task(execute(*a, **kw)), lambda: True, lambda _: None,
    )]
    assert len(llm_calls) == 1 and actions == ["place_block"]
    assert any(delta.kind == "text" and "Bridge 未确认结果" in delta.text for delta in deltas)


async def test_audit_status_timeout_includes_transport_write():
    dispatcher = ActionDispatcher()

    async def stalled_send(message):
        await asyncio.Event().wait()

    dispatcher.attach(stalled_send)
    result = await asyncio.wait_for(dispatcher.action_status("in-flight", timeout_s=0.05), timeout=0.4)
    assert result.status == "unknown"
    assert not dispatcher._pending_status


async def test_audit_delayed_progress_does_not_replace_newer_sample():
    dispatcher = ActionDispatcher(require_protocol=True)
    dispatcher.attach(_noop)
    dispatcher.update_state(_ready_world())
    task = asyncio.create_task(dispatcher.dispatch_result("collect_blocks", {}, action_id="active"))
    await asyncio.sleep(0)
    try:
        assert dispatcher.on_progress(ActionProgress("active", progress=0.75, session_id="paper", state_revision=3, executor_epoch=4))
        assert not dispatcher.on_progress(ActionProgress("active", progress=0.25, session_id="paper", state_revision=2, executor_epoch=4))
        assert dispatcher.progress_snapshot("active")["progress"] == 0.75
    finally:
        dispatcher.resolve(ActionResult("active", True, status="succeeded"))
        await task


def test_audit_nonfinite_progress_never_means_complete():
    progress = ActionProgress.from_message({"type": "action_progress", "action_id": "one", "progress": "NaN"})
    assert progress.progress == 0.0


def test_audit_fractional_revision_cannot_become_action_admission_state():
    dispatcher = ActionDispatcher(require_protocol=True)
    valid = _ready_world()
    assert dispatcher.update_state(valid)
    assert not dispatcher.update_state({**valid, "revision": 2.9})
    assert dispatcher.state_snapshot()["revision"] == 1


async def test_audit_auxiliary_timeout_does_not_repeat_unconfirmed_work(tmp_path):
    attempts = []

    async def dispatch(tool, arguments, timeout_s):
        attempts.append(tool)
        await asyncio.Event().wait()

    with closing(_store(tmp_path)) as store:
        runner = TaskRunner(dispatch, lambda: {}, store)
        result = await runner.run("收集", [StepSpec("拿取物品", "collect_blocks", {}, {"type": "always"},
                                                retries=1, timeout_s=0.01)])
        assert (result.status, attempts) == ("unknown", ["collect_blocks"])
        assert store.resume_cursor(result.task_id) == 0


async def test_audit_cancelled_paused_auxiliary_step_is_never_dispatched(tmp_path):
    dispatched = []

    async def dispatch(tool, arguments):
        dispatched.append(tool)
        return ActionResult("one", True, status="succeeded")

    with closing(_store(tmp_path)) as store:
        runner = TaskRunner(dispatch, lambda: {}, store)
        runner.pause()
        task = asyncio.create_task(runner.run("取消", [StepSpec("拿取物品", "collect_blocks", {}, {"type": "always"})]))
        await asyncio.sleep(0)
        runner.cancel()
        result = await asyncio.wait_for(task, 1)
        assert result.status == "cancelled" and dispatched == []


async def test_audit_auxiliary_replans_only_after_safety_handoff_has_ended(tmp_path):
    revisions = iter([
        {"revision": 1, "session_id": "paper", "alive": True, "executor": {"safety_active": True}},
        {"revision": 2, "session_id": "paper", "alive": True,
         "executor": {"safety_active": False, "safety_handoff_pending": True}},
        {"revision": 3, "session_id": "paper", "alive": True,
         "executor": {"safety_active": False, "safety_handoff_pending": False}},
    ])
    with closing(_store(tmp_path)) as store:
        runner = TaskRunner(_noop, lambda: next(revisions), store)
        observed, safe = await asyncio.wait_for(runner._wait_after_preemption(), 1)
        assert safe and observed["revision"] == 3


async def test_audit_expired_model_choice_is_not_booked_as_completed(monkeypatch):
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0.0

    class LateReply:
        async def stream_chat(self, messages):
            nonlocal offset
            offset = 10.0
            decision_id = json.loads(messages[-1]["content"])["decision_id"]
            yield LLMDelta(kind="text", text=json.dumps({"decision_id": decision_id, "candidate_id": "b"}))

    finished = []
    brain = DecisionBrain(LateReply(), BrainConfig(timeout_s=1))
    brain.bind_accounting(lambda *_: "admitted", lambda _, outcome, usage: finished.append((outcome, usage["candidate_id"])))
    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: real_time() + offset)
        brain.select("route", {"a": "前进", "b": "等待"}, {})
        assert await brain.wait_ready("route") is None
    try:
        assert finished == [("timed_out", None)]
    finally:
        await brain.close()


async def test_audit_restart_recovers_claimed_queue_owner_when_latest_task_is_terminal(tmp_path):
    with closing(_store(tmp_path)) as store:
        world = _ready_world()
        first = RunManager(_noop, lambda: world, _noop, store, runs_dir=tmp_path)
        owner_id = first.enqueue("S1")["task_id"]
        await first.close()
        assert store.running_queue_owner() == owner_id
        later = store.create_task("另一次运行", "S0")
        store.set_status(later.id, "done")
        manager = RunManager(_noop, lambda: world, _noop, store, runs_dir=tmp_path)
        try:
            assert manager.on_state_update(world)
            assert (await asyncio.wait_for(manager.wait(), 2))["task_id"] == owner_id
            assert store.get_task(owner_id).status == "done"
        finally:
            await manager.close()


async def test_audit_auxiliary_runs_in_same_second_have_separate_logs(tmp_path, monkeypatch):
    from voxkin.agent.plans import AUX_PLANS

    monkeypatch.setattr("voxkin.agent.run_manager.time.time", lambda: 1000.0)
    monkeypatch.setitem(AUX_PLANS, "AUDIT_AUX", (StepSpec("查看", "look", {}, {"type": "always"}),))

    async def dispatch(tool, arguments, timeout_s):
        return ActionResult("look", True, status="succeeded")

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, lambda: {}, _noop, store, runs_dir=tmp_path)
        try:
            first = (await manager.start("AUDIT_AUX"))["task_id"]
            await manager.wait()
            second = (await manager.start("AUDIT_AUX"))["task_id"]
            await manager.wait()
            logs = [{json.loads(line)["task_id"] for line in path.read_text(encoding="utf-8").splitlines()}
                    for path in tmp_path.glob("AUDIT_AUX-*.jsonl")]
            assert {frozenset(record) for record in logs} == {frozenset({first}), frozenset({second})}
        finally:
            await manager.close()


def test_audit_cognitive_token_usage_does_not_overflow_sqlite_sum(tmp_path):
    with closing(_store(tmp_path)) as store:
        task_id = store.create_task("策略").id
        config = BrainConfig()
        token_count = 2**62 - 1
        for number in range(3):
            request_id = f"receipt-{number}"
            assert store.admit_cognitive_call(task_id, request_id, "L1", "route", "one", config) == "admitted"
            store.finish_cognitive_call(request_id, "completed", {"total_tokens": token_count})
        assert store.cognitive_usage(task_id)["reported_tokens"] == 3 * token_count


async def test_audit_stop_is_sent_without_a_fresh_world_snapshot():
    dispatcher = ActionDispatcher(require_protocol=True)
    sent = []

    async def send(message):
        sent.append(message)
        dispatcher.resolve(ActionResult(message["action_id"], True, status="succeeded"))

    dispatcher.attach(send)
    result = await ActionArbiter(dispatcher).submit(ActionTicket("stop", origin="player"))
    assert result.status == "succeeded"
    assert [message["tool"] for message in sent] == ["stop"]
