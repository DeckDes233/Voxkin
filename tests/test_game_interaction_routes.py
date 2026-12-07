from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from voxkin.config import VoxkinConfig
from voxkin.runtime import Runtime
from voxkin.server import StudioServer


def ready_world(revision=1):
    return {"ready": True, "alive": True, "dimension": "overworld", "session_id": "world-session",
            "world_id": "interaction-test-world", "revision": revision, "health": 20, "food": 20,
            "position": {"x": 0, "y": 64, "z": 0}, "inventory": {},
            "executor": {"active_action_id": None, "safety_active": False}}


async def read_kind(socket, kind):
    while True:
        message = await socket.receive_json(timeout=2)
        if message["type"] == kind:
            return message


async def send_ready(socket, runtime):
    await socket.send_json({"type": "state", "data": ready_world()})
    for _ in range(40):
        if runtime.dispatcher.state_snapshot().get("ready"):
            return
        await asyncio.sleep(0.01)
    pytest.fail("Bridge readiness did not reach the dispatcher")


async def say(client, text):
    response = await client.post("/api/say", json={"text": text, "wait": True})
    assert response.status == 200
    return (await response.json())["summary"]


@pytest.fixture
def test_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = VoxkinConfig()
    config.llm.api_key_env = "VOXKIN_TEST_KEY_UNUSED"
    monkeypatch.delenv(config.llm.api_key_env, raising=False)
    config.tts.engine = "silent"
    config.audio.output = "wav_dir"
    config.memory.enabled = False
    config.interaction.player_idle_enabled = True
    return config


async def test_bridge_chat_explicit_stop_precedes_success_receipt_and_idle_cannot_restart(test_config, tmp_path):
    runtime = await Runtime.create(test_config)
    manager, idle = runtime.run_manager, runtime.player_idle
    elapsed = [0.0]
    idle._clock = lambda: elapsed[0]
    try:
        app = StudioServer(runtime, tmp_path / "config.yaml").build()
        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/ws/bridge") as socket:
                await read_kind(socket, "welcome")
                await send_ready(socket, runtime)
                await idle.tick()
                elapsed[0] = 600
                await idle.tick()
                outbound = await read_kind(socket, "action")
                task_id = manager.current_task_id
                assert idle.driving_survival
                offer = await say(client, "你忙吗")
                assert "要我现在过来吗" in offer["meta"]["spoken"]
                interrupted = await say(client, "停止播报")
                assert interrupted["meta"]["reply_status"] == "speech_stopped"
                assert idle.driving_survival and manager.current_task_id == task_id

                await socket.send_json({"type": "chat", "player": "Alex", "text": "停止"})
                receipt = {"type": "action_result", "action_id": outbound["action_id"], "status": "succeeded",
                           "skill_id": outbound["skill_id"], "ok": True, "detail": "已结束原动作",
                           "data": {"session_id": "world-session", "observation": ready_world(2)}}
                await socket.send_json(receipt)
                await socket.send_json(receipt)
                assert (await read_kind(socket, "action_cancel"))["scope"] == "all"
                stopped = await read_kind(socket, "action")
                assert stopped["skill_id"] == "stop"
                await socket.send_json({"type": "action_result", "action_id": stopped["action_id"],
                                        "skill_id": "stop", "status": "succeeded", "ok": True})
                elapsed[0] = 3600
                await idle.tick()
                assert manager.current_task_id == task_id
                assert manager.status()["goal_status"] == "paused_by_user"
                assert idle.status()["phase"] == "survival_paused"
                assert not idle.driving_survival
    finally:
        await runtime.close()


async def test_explicit_explore_command_takes_over_an_active_survival_goal(test_config, tmp_path):
    runtime = await Runtime.create(test_config)
    manager, idle = runtime.run_manager, runtime.player_idle
    try:
        app = StudioServer(runtime, tmp_path / "config.yaml").build()
        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/ws/bridge") as socket:
                await read_kind(socket, "welcome")
                await send_ready(socket, runtime)
                await idle.start_survival()
                await idle.tick()
                previous = await read_kind(socket, "action")
                survival_id = manager.current_task_id
                assert idle.driving_survival

                await socket.send_json({"type": "chat", "player": "Alex", "text": "一直向北探索"})
                cancelled = await read_kind(socket, "action_cancel")
                assert cancelled["scope"] == "action" and cancelled["action_id"] == previous["action_id"]
                await socket.send_json({"type": "action_result", "action_id": previous["action_id"],
                                        "skill_id": previous["skill_id"], "status": "cancelled",
                                        "data": {"session_id": "world-session", "observation": ready_world(2)}})
                segment = await read_kind(socket, "action")
                assert segment["tool"] == "explore_segment" and segment["action_id"] != previous["action_id"]
                goal_id = manager.current_explore_id()
                assert goal_id != survival_id
                assert manager.get_explore(goal_id)["direction"] == {"x": 0, "z": -1}
                assert manager.goal_outcome(survival_id) == ("paused_by_user", "player_interaction")
                assert idle.status()["idle_delay_s"] == 300 and not idle.driving_survival
    finally:
        await runtime.close()


async def test_player_explore_turns_control_the_same_http_goal(test_config, tmp_path):
    runtime = await Runtime.create(test_config)
    try:
        app = StudioServer(runtime, tmp_path / "config.yaml").build()
        async with TestClient(TestServer(app)) as client:
            created = (await say(client, "一直向北探索"))["meta"]["exploration"]
            goal_id = created["goal_id"]
            assert created["direction"] == {"x": 0, "z": -1}
            for text, expected in (
                ("暂停探索", "paused_by_user"),
                ("改向西", "paused_by_user"),
                ("继续", None),
            ):
                turn = await say(client, text)
                goal = turn["meta"]["exploration"]
                assert goal["goal_id"] == goal_id
                if expected is not None:
                    assert goal["status"] == expected
                else:
                    assert goal["status"] != "paused_by_user"
            stopped = await say(client, "停止")
            assert "t_stop_sent" in stopped["marks"]
            goal = await (await client.get(f"/api/goals/{goal_id}")).json()
            assert goal["direction"] == {"x": -1, "z": 0}
            assert goal["status"] == "cancelled"
            assert (await client.post(f"/api/goals/{goal_id}/resume")).status == 409
    finally:
        await runtime.close()


@pytest.mark.parametrize("content", [None, "我来看看。"])
async def test_nonstream_model_tool_controls_persisted_exploration(test_config, tmp_path, content):
    async def llm(request):
        body = await request.json()
        tools = {tool["function"]["name"] for tool in body["tools"]}
        assert "control_exploration" in tools and "explore_segment" not in tools
        assert body["stream"] is False
        call = {"id": "goal_query", "type": "function", "function": {
            "name": "control_exploration", "arguments": json.dumps({"operation": "status"}),
        }}
        return web.json_response({"choices": [{"message": {"content": content, "tool_calls": [call]}}]})

    service = web.Application()
    service.router.add_post("/chat/completions", llm)
    async with TestServer(service) as provider:
        test_config.llm.api_key = "loopback-test"
        test_config.llm.base_url = str(provider.make_url("/")).rstrip("/")
        test_config.llm.stream = False
        runtime = await Runtime.create(test_config)
        try:
            created = await runtime.run_manager.create_explore({"request_id": "initial-goal", "direction": {"x": 1, "z": 0}})
            app = StudioServer(runtime, tmp_path / "config.yaml").build()
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/ws/bridge") as socket:
                    await read_kind(socket, "welcome")
                    await send_ready(socket, runtime)
                    result = await say(client, "能告诉我这趟往东走了多远吗？")
                    assert result["meta"]["tool_calls"] == 1
                    assert result["meta"]["exploration"]["goal_id"] == created["goal_id"]
                    assert "净推进" in result["meta"]["spoken"]
        finally:
            await runtime.close()


async def test_studio_status_dto_serves_persona_and_uptime(test_config, tmp_path):
    test_config.persona.name = "测试角色"
    runtime = await Runtime.create(test_config)
    try:
        app = StudioServer(runtime, tmp_path / "config.yaml").build()
        async with TestClient(TestServer(app)) as client:
            status = await (await client.get("/api/status?view=studio")).json()
            assert status["persona"] == "测试角色"
            assert type(status["uptime_s"]) is float and status["uptime_s"] >= 0
            assert {"speaking", "llm", "tts", "stt", "audio"} <= status.keys()
            assert {"config_path", "arbiter", "metrics"}.isdisjoint(status)
    finally:
        await runtime.close()
