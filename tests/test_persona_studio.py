import time
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from voxkin.config import VoxkinConfig
from voxkin.events import EventHub
from voxkin.server import StudioServer


async def test_studio_registry_and_render_ack_reuse_existing_socket(tmp_path):
    stamps = []
    runtime = SimpleNamespace(config=VoxkinConfig(), hub=EventHub(), pipeline=SimpleNamespace(
        record_persona_rendered=lambda *args: stamps.append(args),
    ))
    async with TestClient(TestServer(StudioServer(runtime, tmp_path / "voxkin.yaml").build())) as client:
        disabled = await (await client.get("/api/persona/registry")).json()
        assert disabled["enabled"] is False
        runtime.config.interaction.vkil_enabled = True
        enabled = await (await client.get("/api/persona/registry")).json()
        assert enabled["enabled"] is True
        assert enabled["registry"]["behaviors"]["B05"]["expression"] == "smile"
        assert enabled["capabilities"]["fabric"] == "pcm_audio_only"

        async with client.ws_connect("/ws") as ws:
            identity = {"turn_id": "turn-1", "request_id": "request-1", "seq": 5}
            await runtime.hub.publish({"type": "persona_behavior", **identity, "turn_started_monotonic": time.perf_counter()})
            assert (await ws.receive_json(timeout=1))["type"] == "persona_behavior"
            receipt = {"type": "persona_rendered", "render_ms": 9.2, "visibility": "visible", **identity}
            await ws.send_json({**receipt, "turn_id": "wrong"})
            await ws.send_json({**receipt, "visibility": "hidden"})
            await ws.send_json(receipt)
            result = await ws.receive_json(timeout=1)
            assert result["type"] == "persona_rendered" and result["ttfm_ack_ms"] >= 0
            assert result["render_ms"] == 9.2 and stamps == [("turn-1", "request-1", result["server_monotonic"])]
            await ws.send_json(receipt)
            await runtime.hub.publish({"type": "persona_cancel", **identity, "seq": 6})
            assert (await ws.receive_json(timeout=1))["type"] == "persona_cancel"
            assert len(stamps) == 1


async def test_local_ack_is_optional_and_preserves_original_voice_t0(tmp_path):
    calls = []
    runtime = SimpleNamespace(config=VoxkinConfig(), hub=EventHub(), pipeline=SimpleNamespace(
        record_persona_rendered=lambda *args, **kwargs: calls.append((args, kwargs)),
    ))
    runtime.config.interaction.vkil_enabled = True
    async with TestClient(TestServer(StudioServer(runtime, tmp_path / "voxkin.yaml").build())) as client:
        config = await (await client.get("/api/persona/registry")).json()
        assert config["local_ack_behavior_id"] is None
        runtime.config.interaction.studio_local_ack = True
        config = await (await client.get("/api/persona/registry")).json()
        assert config["local_ack_behavior_id"] == "B01"

        async with client.ws_connect("/ws") as ws:
            identity = {"turn_id": "accepted", "request_id": "reused", "seq": 0}
            t0 = time.perf_counter() - 0.84
            await runtime.hub.publish({"type": "turn_started", **identity, "turn_started_monotonic": t0})
            assert (await ws.receive_json(timeout=1))["type"] == "turn_started"
            receipt = {"render_ms": 9.2, "visibility": "visible", **identity}
            await ws.send_json({**receipt, "type": "persona_rendered"})
            await ws.send_json({**receipt, "type": "persona_local_ack_rendered"})
            result = await ws.receive_json(timeout=1)
            assert result["type"] == "persona_local_ack_rendered"
            assert result["studio_local_ack_ms"] >= 840 and "ttfm_ack_ms" not in result
            assert calls == [(('accepted', 'reused', result['server_monotonic']), {"local_ack": True})]
