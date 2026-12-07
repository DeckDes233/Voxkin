import asyncio
import json
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
import numpy as np
import pytest

from support import ToneTTS
from voxkin.audio.websocket import WebSocketAudioSink
from voxkin.config import VoxkinConfig
from voxkin.events import MetricsStore
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline
from voxkin.server import StudioServer


def receipt(header, kind):
    return {key: header[key] for key in ("turn_id", "seq", "generation")} | {"type": kind}


async def acknowledge(ws, message):
    await ws.send_json(message)
    # pong 与回执共用接收循环。收到后可读取已处理完毕的服务端指标。
    await ws.send_str("ping")
    assert (await ws.receive_str(timeout=1)) == "pong"


async def test_audio_route_separates_send_receipt_and_late_client_consumption(tmp_path):
    async def reply(*args, **kwargs):
        yield LLMDelta(kind="text", text="你好。")

    async def close_reply():
        return None

    sink = WebSocketAudioSink()
    metrics = MetricsStore()
    pipeline = ConversationPipeline(VoxkinConfig(), SimpleNamespace(stream_chat=reply, close=close_reply),
                                    ToneTTS(chunk_ms=10, delay_s=0), sink, metrics)
    server = StudioServer(SimpleNamespace(pipeline=pipeline), tmp_path / "voxkin.yaml")
    async with TestClient(TestServer(server.build())) as client:
        try:
            async with client.ws_connect("/ws/audio") as ws:
                assert (await ws.receive_json(timeout=1))["type"] == "welcome"
                turn = asyncio.create_task(pipeline.respond("你好！"))
                flush = await ws.receive_json(timeout=1)
                assert flush["type"] == "flush"
                frames = []
                for _ in range(3):
                    header = await ws.receive_json(timeout=1)
                    assert header["generation"] == flush["generation"]
                    assert header["type"] == "pcm"
                    pcm = await ws.receive_bytes(timeout=1)
                    assert len(pcm) == header["bytes"] == 640
                    assert int.from_bytes(pcm[:2], "little", signed=True) == 1200
                    frames.append(header)

                summary = await asyncio.wait_for(turn, 2)
                assert summary["audio_sent_ms"] is not None
                assert summary["audio_received_ms"] is None
                assert summary["audio_client_consumed_ms"] is None
                assert summary["first_audible_ms"] is None
                first = frames[0]
                async with client.ws_connect("/ws/audio") as late_client:
                    await late_client.receive_json(timeout=1)
                    await acknowledge(late_client, receipt(first, "pcm_received"))
                await acknowledge(ws, receipt(first, "pcm_consumed"))
                assert metrics.recent()[0]["audio_received_ms"] is None
                assert metrics.recent()[0]["audio_client_consumed_ms"] is None

                await acknowledge(ws, receipt(first, "pcm_received"))
                received = metrics.recent()[0]
                assert received["audio_received_ms"] >= received["audio_sent_ms"]
                assert received["audio_client_consumed_ms"] is None
                await acknowledge(ws, receipt(first, "pcm_consumed"))
                consumed = metrics.recent()[0]
                assert consumed["audio_client_consumed_ms"] >= consumed["audio_received_ms"]
                assert consumed["first_audible_ms"] is None

                await pipeline.interrupt()
                interrupted = await ws.receive_json(timeout=1)
                assert interrupted["type"] == "flush"
                assert interrupted["generation"] > first["generation"]
                await acknowledge(ws, receipt(first, "pcm_received"))
                await acknowledge(ws, receipt(first, "pcm_consumed"))
                assert metrics.recent()[0] == consumed
        finally:
            await pipeline.close()


async def test_cancel_and_flush_keep_frames_ordered_across_generations():
    sink = WebSocketAudioSink()
    in_payload = asyncio.Event()
    release = asyncio.Event()
    frames = []

    async def send(message):
        if isinstance(message, bytes) and not in_payload.is_set():
            in_payload.set()
            await release.wait()
        frames.append(json.loads(message) if isinstance(message, str) else message)

    sink.attach(send)
    pcm = np.ones(320, dtype=np.int16)
    old = asyncio.create_task(sink.play("old", pcm))
    await asyncio.wait_for(in_payload.wait(), 1)
    waiting = asyncio.create_task(sink.play("queued-before-flush", pcm))
    await asyncio.sleep(0)
    old.cancel()
    flush = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)
    assert len(frames) == 1
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(old, 1)
    await asyncio.wait_for(asyncio.gather(waiting, flush), 1)
    await sink.play("after-flush", pcm)

    old_frame, old_payload, flush_frame, fresh_frame, fresh_payload = frames
    assert (old_frame["turn_id"], fresh_frame["turn_id"]) == ("old", "after-flush")
    assert old_payload == fresh_payload == pcm.tobytes()
    assert old_frame["generation"] < flush_frame["generation"] == fresh_frame["generation"]
    assert not sink.acknowledge(send, receipt(old_frame, "pcm_received"))
    assert sink.acknowledge(send, receipt(fresh_frame, "pcm_received"))
    assert sink.acknowledge(send, receipt(fresh_frame, "pcm_consumed"))
    assert not sink.acknowledge(send, receipt(fresh_frame, "pcm_consumed"))
