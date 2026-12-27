import asyncio
from contextlib import closing

import pytest

from voxkin.agent.actions import ActionError

from voxkin.agent.game_interaction import GameInteraction
from voxkin.agent.plans import AUX_PLANS
from voxkin.agent.run_manager import RunManager
from voxkin.agent.runner import StepSpec, TaskRunner
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult
from voxkin.events import TurnTimeline


async def _noop(*args, **kwargs):
    pass


def _store(path):
    store = TaskStore(path / "tasks.db")
    store.initialize()
    return store


async def test_auxiliary_resume_reconciles_original_non_replayable_action(tmp_path, monkeypatch):
    stage = "AUDIT_NETHER"
    monkeypatch.setitem(AUX_PLANS, stage, (
        StepSpec("进入下界", "nether_travel", {"destination": "nether"}, {"type": "always"},
                 retries=0, timeout_s=0.02, effect_class="non_replayable"),
    ))
    sent, queried = [], []
    status = "unknown"

    async def dispatch(tool, arguments, timeout_s=None, *, action_id=""):
        sent.append((tool, action_id))
        if len(sent) == 1:
            await asyncio.Event().wait()
        return ActionResult(action_id, True, status="succeeded")

    async def action_status(action_id):
        queried.append(action_id)
        return ActionStatusResult(action_id, status)

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, dict, _noop, store, runs_dir=tmp_path, action_status=action_status)
        task_id = (await manager.start(stage))["task_id"]
        await manager.wait()
        original = sent[0][1]
        assert store.get_task(task_id).status == "unknown"
        await manager.close()

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, dict, _noop, store, runs_dir=tmp_path, action_status=action_status)
        try:
            await manager.resume(task_id)
            await manager.wait()
            assert sent == [("nether_travel", original)]
            assert original and queried == [original]
            assert store.load_checkpoint(task_id)["payload"]["pending_action"]["action_id"] == original
            status = "succeeded"
            await manager.resume(task_id)
            await manager.wait()
            assert sent == [("nether_travel", original)] and queried == [original, original]
            assert store.get_task(task_id).status == "done" and store.resume_cursor(task_id) == 1
        finally:
            await manager.close()


async def test_explore_turn_replaced_while_waiting_for_lock_cannot_create_goal(tmp_path):
    with closing(_store(tmp_path)) as store:
        manager = RunManager(_noop, dict, _noop, store, runs_dir=tmp_path)
        game = GameInteraction()
        game.runs = manager
        turn = TurnTimeline(request_id="old-player")
        turn.meta["game_stop_epoch"] = game.stop_epoch
        live = True
        try:
            async with manager._explore_control:
                pending = asyncio.create_task(game.dispatch(
                    {"name": "control_exploration", "arguments": {
                        "operation": "start", "direction": {"x": 1, "z": 0},
                    }}, turn, "player", lambda: live,
                ))
                await asyncio.sleep(0)
                live = False
            status, _ = await asyncio.wait_for(pending, 1)
            assert status == "cancelled" and manager.current_explore_id() is None
        finally:
            await manager.close()


async def test_explore_turn_replaced_during_survival_handoff_cannot_create_goal(tmp_path):
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def cancel(action_id, reason):
        waiting.set()
        await release.wait()
        return True

    world = {"session_id": "paper", "revision": 1, "ready": True, "alive": True, "health": 20,
             "dimension": "overworld", "position": {"x": 0, "y": 65, "z": 0},
             "executor": {"safety_active": False, "active_action_id": None}}

    with closing(_store(tmp_path)) as store:
        task = store.create_task("生存", "S0", initial_goal_state={
            "status": "active", "pending_action": {"action_id": "old-survival"},
        })
        manager = RunManager(_noop, lambda: world, _noop, store, runs_dir=tmp_path, cancel_action=cancel)
        game = GameInteraction()
        game.runs = manager
        turn = TurnTimeline(request_id="old-player")
        turn.meta["game_stop_epoch"] = game.stop_epoch
        live = True
        pending = asyncio.create_task(game.dispatch(
            {"name": "control_exploration", "arguments": {
                "operation": "start", "direction": {"x": 1, "z": 0},
            }}, turn, "player", lambda: live,
        ))
        try:
            await asyncio.wait_for(waiting.wait(), 1)
            assert store.load_goal_state(task.id)["status"] == "paused_by_user"
            live = False
            release.set()
            status, _ = await asyncio.wait_for(pending, 1)
            assert status == "cancelled" and manager.current_explore_id() is None
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            await manager.close()


@pytest.mark.parametrize("status", ["unknown", "failed", "partial"])
async def test_auxiliary_resume_blocks_legacy_unverified_action_without_id(tmp_path, monkeypatch, status):
    stage = "AUDIT_LEGACY_NETHER"
    monkeypatch.setitem(AUX_PLANS, stage, (
        StepSpec("进入下界", "nether_travel", {}, {"type": "always"}, effect_class="non_replayable"),
    ))
    calls = []

    async def dispatch(tool, arguments, timeout_s=None, *, action_id=""):
        calls.append(tool)
        return ActionResult("new", True, status="succeeded")

    with closing(_store(tmp_path)) as store:
        task = store.create_task(stage, stage)
        store.save_checkpoint(task.id, 0, {"status": status, "reason": "legacy_receipt"})
        store.set_status(task.id, "failed" if status == "partial" else status)
        manager = RunManager(dispatch, dict, _noop, store, runs_dir=tmp_path)
        try:
            await manager.resume(task.id)
            await manager.wait()
            assert store.get_task(task.id).status == "unknown"
            assert store.resume_cursor(task.id) == 0 and calls == []
        finally:
            await manager.close()


async def test_explore_turn_replaced_during_redirect_keeps_original_direction(tmp_path):
    world = {"session_id": "paper", "world_id": "world", "revision": 1, "ready": True, "alive": True,
             "health": 20, "food": 20, "inventory": {}, "dimension": "overworld",
             "position": {"x": 0, "y": 65, "z": 0},
             "executor": {"safety_active": False, "active_action_id": None}}
    sent = asyncio.Event()
    cancelling = asyncio.Event()
    receipt = asyncio.Event()

    async def dispatch(tool, arguments, timeout_s=None, *, action_id="", **identity):
        sent.set()
        await receipt.wait()
        return ActionResult(action_id, False, status="cancelled", data={"started": False})

    async def cancel(action_id, reason):
        cancelling.set()
        await receipt.wait()
        return True

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, lambda: world, _noop, store, runs_dir=tmp_path, cancel_action=cancel)
        game = GameInteraction()
        game.runs = manager
        turn = TurnTimeline(request_id="old-redirect")
        turn.meta["game_stop_epoch"] = game.stop_epoch
        live = True
        changing = None
        try:
            first = await manager.create_explore({"request_id": "start", "direction": {"x": 1, "z": 0}})
            await asyncio.wait_for(sent.wait(), 1)
            changing = asyncio.create_task(game.dispatch(
                {"name": "control_exploration", "arguments": {
                    "operation": "direction", "goal_id": first["goal_id"], "direction": {"x": -1, "z": 0},
                }}, turn, "player", lambda: live,
            ))
            await asyncio.wait_for(cancelling.wait(), 1)
            live = False
            receipt.set()
            status, _ = await asyncio.wait_for(changing, 1)
            current = manager.get_explore(first["goal_id"])
            assert status == "cancelled" and current["direction"] == first["direction"]
            assert current["intent_revision"] == first["intent_revision"]
        finally:
            receipt.set()
            if changing is not None:
                await asyncio.gather(changing, return_exceptions=True)
            await manager.close()


@pytest.mark.parametrize("receipt_status", ["failed", "partial"])
async def test_real_m3_exit_does_not_retry_after_leaving_a_new_opening(tmp_path, receipt_status):
    sent, queried = [], []

    async def dispatch(tool, arguments, timeout_s=None, *, action_id=""):
        sent.append((tool, arguments, action_id))
        if receipt_status == "partial":
            return ActionResult(action_id, False, "已挖开出口", "partial", data={"started": True})
        raise ActionError("已挖开出口，离开路线超时", "failed", action_id,
                          data={"started": True}, receipt_confirmed=True)

    async def action_status(action_id):
        queried.append(action_id)
        return ActionStatusResult(action_id, receipt_status, data={"started": True})

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, dict, _noop, store, runs_dir=tmp_path, action_status=action_status)
        try:
            task_id = (await manager.start("M3_EXIT"))["task_id"]
            result = await manager.wait()
            original_id = sent[0][2]
            assert original_id and sent == [("leave_shelter", {"range": 3}, original_id)]
            assert result["result"]["status"] == receipt_status
            assert store.load_checkpoint(task_id)["payload"]["pending_action"]["action_id"] == original_id
            await manager.resume(task_id)
            await manager.wait()
            assert sent == [("leave_shelter", {"range": 3}, original_id)]
            assert queried == [original_id] and store.resume_cursor(task_id) == 0
            assert store.load_checkpoint(task_id)["payload"]["pending_action"]["action_id"] == original_id
        finally:
            await manager.close()


@pytest.mark.parametrize("confirmed", [True, False])
async def test_real_m3_exit_requires_confirmation_that_failed_action_never_started(tmp_path, confirmed):
    sent = []

    async def dispatch(tool, arguments, timeout_s=None, *, action_id=""):
        sent.append(action_id)
        if len(sent) == 1:
            raise ActionError("未取得执行权", "blocked", action_id,
                              data={"started": False}, receipt_confirmed=confirmed)
        return ActionResult(action_id, True, status="succeeded")

    with closing(_store(tmp_path)) as store:
        manager = RunManager(dispatch, dict, _noop, store, runs_dir=tmp_path)
        try:
            task_id = (await manager.start("M3_EXIT"))["task_id"]
            await manager.wait()
            if confirmed:
                assert len(sent) == 2 and all(sent) and sent[0] != sent[1]
                assert store.get_task(task_id).status == "done"
            else:
                assert len(sent) == 1 and sent[0]
                assert store.load_checkpoint(task_id)["payload"]["pending_action"]["action_id"] == sent[0]
                assert store.resume_cursor(task_id) == 0
        finally:
            await manager.close()


async def test_default_goto_does_not_retry_after_plain_exception_with_unknown_effect(tmp_path):
    calls = []

    async def dispatch(tool, arguments):
        calls.append(tool)
        raise RuntimeError("网络抖动")

    with closing(_store(tmp_path)) as store:
        runner = TaskRunner(dispatch, dict, store)
        result = await runner.run("移动", [StepSpec("走一步", "goto", {"x": 1, "y": 2, "z": 3},
                                                  {"type": "always"}, retries=1)])
        assert not result.ok and calls == ["goto"]
        assert store.load_checkpoint(result.task_id)["payload"]["pending_action"]["tool"] == "goto"
