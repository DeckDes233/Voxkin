from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from voxkin.agent.tasks import TaskStore
from voxkin.config import VoxkinConfig
from voxkin.runtime import Runtime
from voxkin.server import StudioServer


async def _world(ws, revision):
    await ws.send_json({"type": "state", "data": {
        "session_id": "test-bridge", "revision": revision,
        "ready": True, "alive": True, "health": 20, "food": 20,
        "dimension": "minecraft:overworld", "world_id": "test-world",
        "position": {"x": 8, "y": 64, "z": 2}, "inventory": {},
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }})


def _cancelled(action):
    return {
        "type": "action_result", "status": "cancelled", "ok": False,
        "action_id": action["action_id"], "skill_id": action["skill_id"],
        "session_id": action["session_id"], "state_revision": action["state_revision"],
        "started": True, "reason": "user_cancel",
    }


async def _stop_segment(client, ws, path, action):
    request = asyncio.create_task(client.post(path))
    try:
        cancel = await ws.receive_json(timeout=2)
        assert cancel["type"] == "action_cancel"
        assert cancel["action_id"] == action["action_id"]
        assert cancel["scope"] == "action"
        await ws.send_json(_cancelled(action))
        response = await request
        assert response.status == 200
        return await response.json()
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)


@pytest.fixture
async def studio_runtime(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = VoxkinConfig()
    config.llm.api_key_env = "VOXKIN_EXPLORE_HTTP_TEST_KEY_UNUSED"
    monkeypatch.delenv(config.llm.api_key_env, raising=False)
    config.memory.enabled = False
    config.interaction.player_idle_enabled = False
    config.audio.output = "wav_dir"
    config.tts.engine = "silent"
    config.tts.manage_service = False
    runtime = await Runtime.create(config)
    try:
        app = StudioServer(runtime, tmp_path / "voxkin.yaml").build()
        async with TestClient(TestServer(app)) as client:
            yield client, runtime
    finally:
        await runtime.close()


async def test_explore_http_lifecycle_uses_one_task_and_bridge_actions(studio_runtime):
    client, runtime = studio_runtime
    async with client.ws_connect("/ws/bridge") as ws:
        assert (await ws.receive_json(timeout=2))["type"] == "welcome"
        await _world(ws, 1)
        # 在同一个 WebSocket 上确认世界帧已经过实际 BridgeEndpoint。
        await ws.send_json({"type": "hello", "bridge": "offline-test"})
        assert (await ws.receive_json(timeout=2))["type"] == "welcome"

        payload = {"request_id": "persistent-explore", "direction": {"x": 0, "z": -1}}
        invalid = await client.post("/api/goals/explore", json={**payload, "direction": {"x": 0, "z": 0}})
        assert invalid.status == 400 and (await invalid.json())["error"] == "invalid_request"
        missing = await client.get("/api/goals/999999")
        assert missing.status == 404 and (await missing.json())["error"] == "goal_not_found"

        create = await client.post("/api/goals/explore", json=payload)
        assert create.status == 200
        started = await create.json()
        goal_id = started["goal_id"]
        path = f"/api/goals/{goal_id}"
        first = await ws.receive_json(timeout=2)
        assert first["type"] == "action" and first["tool"] == "explore_segment"
        assert first["goal_id"] == f"explore:{goal_id}"
        assert first["arguments"]["direction"] == payload["direction"]
        assert first["session_id"] == "test-bridge"

        duplicate = await client.post("/api/goals/explore", json=payload)
        assert duplicate.status == 200 and (await duplicate.json())["goal_id"] == goal_id
        conflict = await client.post("/api/goals/explore", json={**payload, "direction": {"x": 1, "z": 0}})
        assert conflict.status == 409 and (await conflict.json())["error"] == "goal_conflict"

        paused = await _stop_segment(client, ws, f"{path}/pause", first)
        assert paused["status"] == "paused_by_user" and paused["pause_reason"] == "user_pause"
        west = {"x": -1, "z": 0}
        changed = await client.post(f"{path}/direction", json={"direction": west})
        assert changed.status == 200
        redirected = await changed.json()
        assert redirected["goal_id"] == goal_id and redirected["status"] == "paused_by_user"
        assert redirected["direction"] == west and redirected["intent_revision"] == 2

        await _world(ws, 2)
        resume = await client.post(f"{path}/resume")
        assert resume.status == 200
        assert (await resume.json())["goal_id"] == goal_id
        second = await ws.receive_json(timeout=2)
        assert second["type"] == "action" and second["tool"] == "explore_segment"
        assert second["action_id"] != first["action_id"] and second["goal_id"] == first["goal_id"]
        assert second["arguments"]["direction"] == west
        assert second["arguments"]["intent_revision"] == 2

        cancelled = await _stop_segment(client, ws, f"{path}/cancel", second)
        assert cancelled["status"] == "cancelled" and cancelled["goal_id"] == goal_id
        await ws.send_json(_cancelled(second))
        await _world(ws, 3)
        state = await client.get(path)
        assert state.status == 200 and (await state.json())["status"] == "cancelled"
        final_resume = await client.post(f"{path}/resume")
        assert final_resume.status == 409
        with pytest.raises(asyncio.TimeoutError):
            await ws.receive_json(timeout=0.1)
        assert runtime.run_manager.running is False


async def test_bridge_audits_only_original_stopped_receipt_across_sessions(studio_runtime, tmp_path):
    client, runtime = studio_runtime
    store = TaskStore(tmp_path / "data" / "tasks.db")
    task = store.create_task("旧工具制作", "S0", initial_goal_state={
        "schema_version": 2, "goal_id": "stage:s0", "stage": "S0",
        "status": "paused_by_user", "block_reason": "user_stop", "method_index": 0,
        "pending_action": {"action_id": "old-craft", "tool": "craft", "session_id": "previous-bridge", "revision": 40},
    })
    store.set_status(task.id, "cancelled")
    try:
        async with client.ws_connect("/ws/bridge") as ws:
            assert (await ws.receive_json(timeout=2))["type"] == "welcome"
            await _world(ws, 1)
            receipt = {"type": "action_result", "status": "succeeded", "ok": True,
                       "action_id": "old-craft", "session_id": "previous-bridge", "state_revision": 41,
                       "started": True, "effects": {"inventory_delta": {"wooden_pickaxe": 1}}}
            await ws.send_json({**receipt, "session_id": "test-bridge", "state_revision": 90})
            await ws.send_json({**receipt, "state_revision": 37})
            await ws.send_json(receipt)
            await ws.send_json(receipt)
            await ws.send_json({"type": "hello", "bridge": "offline-test"})
            assert (await ws.receive_json(timeout=2))["type"] == "welcome"

            saved = store.load_goal_state(task.id)
            assert saved["status"] == "paused_by_user" and saved["method_index"] == 0
            assert saved["pending_action"] is None
            assert len(saved["action_history"]) == 1
            committed = saved["action_history"][0]["result_data"]
            assert committed["session_id"] == "previous-bridge" and committed["state_revision"] == 41
            assert committed["effects"] == receipt["effects"]
            assert runtime.dispatcher.state_snapshot()["session_id"] == "test-bridge"
            assert runtime.dispatcher.state_snapshot()["inventory"] == {}
            assert runtime.run_manager.running is False
    finally:
        store.close()
