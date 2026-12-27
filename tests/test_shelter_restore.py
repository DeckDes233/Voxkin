from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from voxkin.agent.actions import ActionDispatcher, ActionError
from voxkin.bridge import socket as bridge_socket
from voxkin.server import StudioServer


class RestoreManager:
    def __init__(self, hint: dict) -> None:
        self.hint = hint
        self.states: list[dict] = []
        self.state_event = asyncio.Event()

    def shelter_restore_hint(self) -> dict:
        return self.hint

    def on_state_update(self, state: dict) -> None:
        self.states.append(state)
        self.state_event.set()

    def on_bridge_unavailable(self, reason: str) -> None:
        return None


FLOOD_HINT = {"position": {"x": -45, "y": 59, "z": 8}, "size": 3, "dimension": "overworld",
              "flood_world_id": "paper:0123456789abcdef0123456789abcdef"}
FLOOD_ANCHOR = {"position": FLOOD_HINT["position"], "size": FLOOD_HINT["size"]}


@asynccontextmanager
async def memory_bridge(monkeypatch, hint):
    incoming, outgoing, handled = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()

    class Socket:
        closed = False
        close_code = None

        async def prepare(self, request):
            return None

        async def send_str(self, payload):
            outgoing.put_nowait(json.loads(payload))

        def __aiter__(self):
            return self

        async def __anext__(self):
            frame = await incoming.get()
            if frame is None:
                raise StopAsyncIteration
            return SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(frame))

        def exception(self):
            return None

    async def publish(payload):
        if payload["type"] == "bridge_state":
            handled.put_nowait(payload)

    async def deliver(frame):
        incoming.put_nowait({"type": "state", "data": frame})
        # 被退役会话丢弃的帧没有公开事件，使用下一帧作为屏障。

    async def deliver_state(frame):
        await deliver(frame)
        return await asyncio.wait_for(handled.get(), timeout=1)

    monkeypatch.setattr(bridge_socket.web, "WebSocketResponse", lambda **_: Socket())
    manager = RestoreManager(hint)
    dispatcher = ActionDispatcher(require_protocol=True)
    runtime = SimpleNamespace(dispatcher=dispatcher, run_manager=manager, hub=SimpleNamespace(publish=publish),
                              arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])))
    endpoint = bridge_socket.BridgeEndpoint(runtime, lambda *_: None, lambda *_: None)
    receiver = asyncio.create_task(endpoint.serve(SimpleNamespace(query={})))
    try:
        assert (await asyncio.wait_for(outgoing.get(), timeout=1))["type"] == "welcome"
        yield SimpleNamespace(manager=manager, dispatcher=dispatcher, outgoing=outgoing,
                              deliver=deliver, deliver_state=deliver_state)
    finally:
        incoming.put_nowait(None)
        await asyncio.wait_for(receiver, timeout=1)


def state_frame(
    revision: int,
    *,
    shelter: dict | None = None,
    dimension: str = "overworld",
    session_id: str = "bridge-session-2",
    ready: bool = True,
) -> dict:
    return {
        "session_id": session_id,
        "revision": revision,
        "ready": ready,
        "alive": True,
        "health": 20,
        "food": 12,
        "position": {"x": -34, "y": 73, "z": 130},
        "dimension": dimension,
        "inventory": {},
        "executor": {"active_action_id": None, "safety_active": False},
        "shelter": shelter,
    }


def flood_frame(revision: int, **overrides) -> dict:
    return {
        **state_frame(revision, ready=False), "world_id": FLOOD_HINT["flood_world_id"],
        "position": {"x": -44.7, "y": 60.0179, "z": 8.5}, "surface_access": {"in_water": True},
        "executor": {"active_action_id": None, "safety_active": False, "safety_handoff_pending": True},
        **overrides,
    }


def camp_request(session_id: str) -> dict:
    return {
        "type": "state_request", "shelter": FLOOD_ANCHOR,
        "camp_recovery": {"world_id": FLOOD_HINT["flood_world_id"], "session_id": session_id, "goal_id": "stage:s5"},
    }


@pytest.mark.asyncio
async def test_flooded_camp_cold_frame_restores_only_anchor_until_fresh_matching_geometry(monkeypatch) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        cold = flood_frame(4)
        await bridge.deliver_state(cold)
        assert bridge.outgoing.get_nowait() == camp_request(cold["session_id"])
        assert bridge.manager.states == []
        assert bridge.dispatcher.state_snapshot() == {}
        with pytest.raises(ActionError) as error:
            await bridge.dispatcher.dispatch_result("craft", {"item": "oak_planks", "count": 1})
        assert error.value.status == "blocked"

        geometry = {**FLOOD_ANCHOR, "sealed": True, "inside": True}
        await bridge.deliver_state(flood_frame(5, shelter=geometry))
        await bridge.deliver_state(flood_frame(6, ready=True, world_id="paper:other", shelter=geometry))
        await bridge.deliver_state(flood_frame(7, ready=True, shelter={**geometry, "size": 4}))
        await bridge.deliver_state(flood_frame(7, ready=True, shelter=geometry))
        assert bridge.outgoing.empty()
        assert bridge.manager.states == []
        assert bridge.dispatcher.state_snapshot() == {}

        await bridge.deliver_state(flood_frame(8, ready=True, shelter=geometry))
        assert bridge.manager.states[0]["revision"] == 8
        assert bridge.dispatcher.state_snapshot()["shelter"] == geometry


@pytest.mark.asyncio
async def test_flooded_camp_ready_first_frame_carries_full_world_and_current_session(monkeypatch) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        frame = flood_frame(1, ready=True, executor={"safety_active": False}, surface_access=None)
        await bridge.deliver_state(frame)
        assert bridge.outgoing.get_nowait() == camp_request(frame["session_id"])
        assert bridge.dispatcher.state_snapshot() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"world_id": "paper:0123456789abcdef"},
    {"dimension": "the_nether"},
    {"position": {"x": -45, "y": 61, "z": 8}},
    {"alive": False},
    {"surface_access": {}},
    {"executor": {"safety_active": False, "safety_handoff_pending": False}},
])
async def test_flooded_camp_cold_frame_requires_live_same_world_in_water_safety_ownership(monkeypatch, overrides) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        await bridge.deliver_state(flood_frame(1, **overrides))
        assert bridge.outgoing.empty()
        assert bridge.dispatcher.state_snapshot().get("ready") is False


@pytest.mark.asyncio
async def test_flooded_camp_after_reconnect_requires_new_session_request_and_confirmation(monkeypatch) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        await bridge.deliver_state(flood_frame(2))
        assert bridge.outgoing.get_nowait() == camp_request("bridge-session-2")
        replacement = {"session_id": "bridge-session-3"}
        geometry = {**FLOOD_ANCHOR, "sealed": True, "inside": True}
        await bridge.deliver_state(flood_frame(1, **replacement))
        assert bridge.outgoing.get_nowait() == camp_request("bridge-session-3")
        await bridge.deliver(flood_frame(3, ready=True, shelter=geometry))
        await bridge.deliver_state(flood_frame(2, shelter=geometry, **replacement))
        assert bridge.manager.states == []
        assert bridge.dispatcher.state_snapshot() == {}
        await bridge.deliver_state(flood_frame(3, ready=True, shelter=geometry, **replacement))
        assert bridge.manager.states[0]["session_id"] == "bridge-session-3"


@pytest.mark.asyncio
async def test_flooded_camp_rebinds_existing_matching_anchor_after_websocket_reconnect(monkeypatch) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        camp = {**FLOOD_ANCHOR, "sealed": False, "inside": False}
        cold = flood_frame(8, shelter=camp)
        await bridge.deliver_state(cold)
        assert bridge.outgoing.get_nowait() == camp_request(cold["session_id"])
        assert bridge.manager.states == []
        with pytest.raises(ActionError) as error:
            await bridge.dispatcher.dispatch_result("craft", {"item": "oak_planks", "count": 1})
        assert error.value.status == "blocked"
        await bridge.deliver_state(flood_frame(9, ready=True, shelter={**camp, "sealed": True, "inside": True}))
        assert bridge.dispatcher.state_snapshot()["revision"] == 9


@pytest.mark.asyncio
async def test_flooded_camp_refuses_existing_foreign_anchor_without_consuming_later_matching_request(monkeypatch) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        wrong = {"position": {"x": -44, "y": 59, "z": 8}, "size": 3, "sealed": False, "inside": False}
        await bridge.deliver_state(flood_frame(1, shelter=wrong))
        assert bridge.outgoing.empty()
        with pytest.raises(ActionError) as error:
            await bridge.dispatcher.dispatch_result("craft", {"item": "oak_planks", "count": 1})
        assert error.value.status == "blocked"
        await bridge.deliver_state(flood_frame(2, shelter={**wrong, **FLOOD_ANCHOR}))
        assert bridge.outgoing.get_nowait() == camp_request("bridge-session-2")
        assert bridge.dispatcher.state_snapshot() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change,session",
    [
        ({"world_id": "paper:another-world"}, "bridge-session-3"),
        ({"dimension": "minecraft:the_nether"}, "bridge-session-2"),
    ],
)
async def test_flooded_camp_releases_abandoned_hold_without_resuming_goal_in_other_world(monkeypatch, change, session) -> None:
    async with memory_bridge(monkeypatch, FLOOD_HINT) as bridge:
        await bridge.deliver_state(flood_frame(2))
        assert bridge.outgoing.get_nowait() == camp_request("bridge-session-2")
        new_location = {**change, "ready": True, "session_id": session, "surface_access": None}
        clear = {"active_action_id": None, "safety_active": False, "safety_handoff_pending": False}
        await bridge.deliver_state(flood_frame(3, **new_location, executor={**clear, "safety_handoff_pending": True}))
        assert bridge.dispatcher.state_snapshot() == {}
        await bridge.deliver_state(flood_frame(4, **new_location, executor=clear, alive=False))
        assert bridge.dispatcher.state_snapshot() == {}
        assert bridge.outgoing.empty()
        await bridge.deliver_state(flood_frame(5, **new_location, executor=clear))
        assert bridge.dispatcher.state_snapshot()["revision"] == 5
        assert bridge.dispatcher.state_snapshot()["ready"] is True
        assert bridge.manager.states == []
        await bridge.deliver_state(flood_frame(6, **new_location, executor=clear))
        assert bridge.dispatcher.state_snapshot()["revision"] == 6
        assert bridge.manager.states == []
        assert bridge.outgoing.empty()


@pytest.mark.asyncio
async def test_flooded_camp_ordinary_hint_keeps_original_ready_handshake(monkeypatch) -> None:
    old_hint = {key: value for key, value in FLOOD_HINT.items() if key != "flood_world_id"}
    async with memory_bridge(monkeypatch, old_hint) as bridge:
        await bridge.deliver_state(flood_frame(1))
        assert bridge.outgoing.empty()
        await bridge.deliver_state(flood_frame(2, ready=True))
        assert bridge.outgoing.get_nowait() == {"type": "state_request", "shelter": FLOOD_ANCHOR}
        assert bridge.dispatcher.state_snapshot() == {}
        geometry = {**FLOOD_ANCHOR, "sealed": False, "inside": False}
        await bridge.deliver_state(flood_frame(3, ready=True, shelter=geometry))
        assert bridge.dispatcher.state_snapshot()["shelter"] == geometry


@pytest.mark.asyncio
async def test_shelter_restore_gates_dispatch_until_same_session_fresh_geometry(tmp_path: Path) -> None:
    hint = {"position": {"x": -34, "y": 72, "z": 130}, "size": 4, "dimension": "overworld"}
    manager = RestoreManager(hint)
    dispatcher = ActionDispatcher(require_protocol=True)
    runtime = SimpleNamespace(
        dispatcher=dispatcher,
        run_manager=manager,
        hub=SimpleNamespace(publish=AsyncMock()),
        arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])),
    )
    client = TestClient(TestServer(StudioServer(runtime, tmp_path / "config.yaml").build()))
    await client.start_server()
    socket = await client.ws_connect("/ws/bridge")
    try:
        welcome = json.loads((await socket.receive()).data)
        assert welcome["type"] == "welcome"

        await socket.send_json({"type": "state", "data": state_frame(1)})
        request = json.loads((await socket.receive()).data)
        assert request == {"type": "state_request", "shelter": {"position": hint["position"], "size": 4}}
        assert manager.states == []
        assert dispatcher.state_snapshot() == {}

        with pytest.raises(ActionError) as error:
            await dispatcher.dispatch_result("craft", {"item": "oak_planks", "count": 1})
        assert error.value.status == "blocked"

        broken_structure = {
            "position": dict(hint["position"]),
            "size": 4,
            "sealed": False,
            "inside": False,
        }
        await socket.send_json({"type": "state", "data": state_frame(2, shelter=broken_structure)})
        await asyncio.wait_for(manager.state_event.wait(), timeout=1.0)

        assert len(manager.states) == 1
        assert manager.states[0]["shelter"]["sealed"] is False
        assert dispatcher.state_snapshot()["ready"] is True
    finally:
        await socket.close()
        await client.close()


@pytest.mark.asyncio
async def test_shelter_restore_does_not_replace_existing_bridge_context_or_cross_dimensions(tmp_path: Path) -> None:
    hint = {"position": {"x": -34, "y": 72, "z": 130}, "size": 4, "dimension": "overworld"}
    for state in (
        state_frame(
            1,
            shelter={"position": {"x": 10, "y": 64, "z": 10}, "size": 3, "sealed": False, "inside": False},
        ),
        state_frame(1, dimension="the_nether"),
    ):
        manager = RestoreManager(hint)
        dispatcher = ActionDispatcher(require_protocol=True)
        runtime = SimpleNamespace(
            dispatcher=dispatcher,
            run_manager=manager,
            hub=SimpleNamespace(publish=AsyncMock()),
            arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])),
        )
        client = TestClient(TestServer(StudioServer(runtime, tmp_path / f"config-{len(state['dimension'])}.yaml").build()))
        await client.start_server()
        socket = await client.ws_connect("/ws/bridge")
        try:
            await socket.receive()
            await socket.send_json({"type": "state", "data": state})
            await asyncio.wait_for(manager.state_event.wait(), timeout=1.0)
            assert len(manager.states) == 1
            assert dispatcher.state_snapshot()["ready"] is True
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(socket.receive(), timeout=0.02)
        finally:
            await socket.close()
            await client.close()


@pytest.mark.asyncio
async def test_shelter_restore_retries_new_session_and_rejects_retired_session(tmp_path: Path) -> None:
    hint = {"position": {"x": -34, "y": 72, "z": 130}, "size": 4, "dimension": "overworld"}
    manager = RestoreManager(hint)
    dispatcher = ActionDispatcher(require_protocol=True)
    runtime = SimpleNamespace(
        dispatcher=dispatcher,
        run_manager=manager,
        hub=SimpleNamespace(publish=AsyncMock()),
        arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])),
    )
    client = TestClient(TestServer(StudioServer(runtime, tmp_path / "config.yaml").build()))
    await client.start_server()
    socket = await client.ws_connect("/ws/bridge")
    try:
        await socket.receive()
        await socket.send_json({"type": "state", "data": state_frame(1)})
        first_request = json.loads((await socket.receive()).data)
        assert first_request["type"] == "state_request"
        assert dispatcher.state_snapshot() == {}

        await socket.send_json(
            {
                "type": "state",
                "data": state_frame(1, session_id="bridge-session-3"),
            }
        )
        second_request = json.loads((await socket.receive()).data)
        assert second_request["type"] == "state_request"
        assert manager.states == []
        assert dispatcher.state_snapshot() == {}

        await socket.send_json(
            {
                "type": "state",
                "data": state_frame(2, session_id="bridge-session-3"),
            }
        )
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(socket.receive(), timeout=0.02)
        assert manager.states == []
        assert dispatcher.state_snapshot() == {}

        stale_shelter = {
            "position": dict(hint["position"]),
            "size": 4,
            "sealed": True,
            "inside": True,
        }
        await socket.send_json(
            {
                "type": "state",
                "data": state_frame(2, shelter=stale_shelter, session_id="bridge-session-2"),
            }
        )
        await asyncio.sleep(0.02)
        assert manager.states == []
        assert dispatcher.state_snapshot() == {}

        fresh_broken_shelter = {**stale_shelter, "sealed": False, "inside": False}
        await socket.send_json(
            {
                "type": "state",
                "data": state_frame(3, shelter=fresh_broken_shelter, session_id="bridge-session-3"),
            }
        )
        await asyncio.wait_for(manager.state_event.wait(), timeout=1.0)
        assert len(manager.states) == 1
        assert manager.states[0]["session_id"] == "bridge-session-3"
        assert manager.states[0]["shelter"]["sealed"] is False
        assert dispatcher.state_snapshot()["session_id"] == "bridge-session-3"
    finally:
        await socket.close()
        await client.close()


@pytest.mark.asyncio
async def test_shelter_restore_keeps_gate_closed_after_retry_limit_until_fresh_geometry(tmp_path: Path) -> None:
    hint = {"position": {"x": -34, "y": 72, "z": 130}, "size": 4, "dimension": "overworld"}
    manager = RestoreManager(hint)
    dispatcher = ActionDispatcher(require_protocol=True)
    runtime = SimpleNamespace(
        dispatcher=dispatcher,
        run_manager=manager,
        hub=SimpleNamespace(publish=AsyncMock()),
        arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])),
    )
    client = TestClient(TestServer(StudioServer(runtime, tmp_path / "config.yaml").build()))
    await client.start_server()
    socket = await client.ws_connect("/ws/bridge")
    try:
        await socket.receive()
        await socket.send_json({"type": "state", "data": state_frame(1)})
        assert json.loads((await socket.receive()).data)["type"] == "state_request"

        await socket.send_json({"type": "state", "data": state_frame(2)})
        assert json.loads((await socket.receive()).data)["type"] == "state_request"

        await socket.send_json({"type": "state", "data": state_frame(3)})
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(socket.receive(), timeout=0.02)
        assert manager.states == []
        assert dispatcher.state_snapshot() == {}
        with pytest.raises(ActionError) as error:
            await dispatcher.dispatch_result("craft", {"item": "oak_planks", "count": 1})
        assert error.value.status == "blocked"

        fresh_geometry = {
            "position": dict(hint["position"]),
            "size": 4,
            "sealed": False,
            "inside": False,
        }
        await socket.send_json({"type": "state", "data": state_frame(4, shelter=fresh_geometry)})
        await asyncio.wait_for(manager.state_event.wait(), timeout=1.0)
        assert len(manager.states) == 1
        assert manager.states[0]["shelter"] == fresh_geometry
        assert dispatcher.state_snapshot()["ready"] is True
    finally:
        await socket.close()
        await client.close()


@pytest.mark.asyncio
async def test_shelter_restore_waits_for_ready_frame_before_marking_request_attempted(tmp_path: Path) -> None:
    hint = {"position": {"x": -34, "y": 72, "z": 130}, "size": 4, "dimension": "overworld"}
    manager = RestoreManager(hint)
    dispatcher = ActionDispatcher(require_protocol=True)
    runtime = SimpleNamespace(
        dispatcher=dispatcher,
        run_manager=manager,
        hub=SimpleNamespace(publish=AsyncMock()),
        arbiter=SimpleNamespace(cancel_all=AsyncMock(return_value=[])),
    )
    client = TestClient(TestServer(StudioServer(runtime, tmp_path / "config.yaml").build()))
    await client.start_server()
    socket = await client.ws_connect("/ws/bridge")
    try:
        await socket.receive()
        await socket.send_json({"type": "state", "data": state_frame(1, ready=False)})
        await asyncio.wait_for(manager.state_event.wait(), timeout=1.0)
        assert manager.states[0]["ready"] is False
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(socket.receive(), timeout=0.02)

        await socket.send_json({"type": "state", "data": state_frame(2, ready=True)})
        request = json.loads((await socket.receive()).data)
        assert request["type"] == "state_request"
        assert dispatcher.state_snapshot() == {}
    finally:
        await socket.close()
        await client.close()
