import asyncio

from voxkin.agent.actions import ActionDispatcher
from voxkin.bridge.protocol import ActionProgress, ActionResult


async def test_dispatch_moves_completed_progress_to_bounded_cache_and_detaches():
    dispatcher = ActionDispatcher()

    async def send(message):
        aid = message["action_id"]
        dispatcher.on_progress(ActionProgress(action_id=aid, detail="observed"))
        dispatcher.resolve(ActionResult(aid, True, status="succeeded"))

    dispatcher.attach(send)
    for n in range(70):
        await dispatcher.dispatch_result("inventory", {}, action_id=str(n))
    assert not dispatcher._progress
    assert dispatcher.progress_snapshot("0") == {}
    assert dispatcher.progress_snapshot("69")["detail"] == "observed"
    dispatcher.detach()
    assert dispatcher.progress_snapshot("69") == {}


async def test_explicit_wrong_session_receipt_cannot_consume_active_future():
    dispatcher = ActionDispatcher()
    sent = asyncio.Event()

    async def send(message):
        sent.set()

    dispatcher.attach(send)
    dispatcher.update_state({"session_id": "new", "revision": 3, "ready": True})
    pending = asyncio.create_task(dispatcher.dispatch_result("inventory", {}, action_id="target"))
    await sent.wait()
    payload = {"type": "action_result", "action_id": "target", "ok": True, "status": "succeeded"}
    dispatcher.resolve(ActionResult.from_message({**payload, "session_id": "old"}))
    dispatcher.resolve(ActionResult.from_message({**payload, "session_id": "new", "state_revision": 2}))
    dispatcher.resolve(ActionResult.from_message({**payload, "status": "running", "session_id": "new"}))
    assert dispatcher.pending_count == 1
    dispatcher.resolve(ActionResult.from_message({**payload, "session_id": "new", "started": True, "effects": {"ore": 1}}))
    result = await pending
    assert result.data == {"session_id": "new", "started": True, "effects": {"ore": 1}}
    assert ActionResult.from_message({**payload, "status": "unrecognized"}).ok is False
    assert ActionResult.from_message({**payload, "status": "failed"}).ok is False
