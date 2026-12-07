import asyncio
import io
import struct
import time
import wave

import numpy as np
import pytest
from aiohttp import web

from support import RecordingSink, ToneTTS
from voxkin.bridge.protocol import ActionResult
from voxkin.config import TTSConfig, VoxkinConfig
from voxkin.events import MetricsStore
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline, TurnInputTiming
from voxkin.text import SentenceSplitter
from voxkin.tts.genie import GenieTTS
from voxkin.tts.gpt_sovits import GPTSoVITSClient


class ReplyStream:
    def __init__(self, tokens):
        self.tokens = tokens

    async def stream_chat(self, messages, tools=None):
        for token in self.tokens:
            yield LLMDelta(kind="text", text=token)

    def describe(self):
        return {"provider": "test"}

    async def close(self):
        pass


class SpeedTTS(ToneTTS):
    def __init__(self):
        super().__init__(delay_s=0)
        self.speeds = []

    async def synthesize_with_prosody(self, text, *, speed):
        self.speeds.append((text, speed))
        async for pcm in self.synthesize(text):
            yield pcm


def make_pipeline(llm, tts, events, *, enabled=True):
    config = VoxkinConfig()
    config.fast_path.enabled = False
    config.voice_cache.enabled = False
    config.interaction.vkil_enabled = enabled
    config.interaction.adaptive_segments = enabled

    async def emit(event):
        events.append(event)

    return ConversationPipeline(config, llm, tts, RecordingSink(), MetricsStore(), emit)


async def test_vkil_behaviors_split_speech_and_apply_supported_speed():
    events = []
    tts = SpeedTTS()
    pipeline = make_pipeline(ReplyStream(["[B0", "3]我还在这儿", "[B05]我们继续。"]), tts, events)
    try:
        summary = await pipeline.respond("继续聊聊", "req")
    finally:
        await pipeline.close()

    frames = [event for event in events if event["type"] == "persona_behavior"]
    assert [event["seq"] for event in frames] == [1, 2]
    assert len({event["turn_id"] for event in frames}) == 1
    assert all(event["request_id"] == "req" and event["elapsed_ms"] >= 0 for event in frames)
    assert frames[0]["turn_started_monotonic"] == frames[1]["turn_started_monotonic"]
    assert tts.speeds == [(text, event["behavior"]["prosody"]["speed"])
                          for text, event in zip(["我还在这儿", "我们继续。"], frames)]
    assert summary["meta"]["spoken"] == "我还在这儿我们继续。"
    assert "vkil_first_instruction" in summary["marks"]
    assert pipeline.history[-1]["content"] == "我还在这儿我们继续。"
    assert {event["seq"] for event in events if event["type"] == "persona_audio_started"} == {1, 2}


async def test_player_goal_continues_with_verified_tool_outcomes():
    calls = []
    observations = {"ready": True, "inventory": {"oak_log": 1}, "position": {"x": 0, "y": 64, "z": 0}}
    steps = [
        ({"name": "inventory", "arguments": {}}, "有 1 块橡木"),
        ({"name": "craft", "arguments": {"item": "oak_planks", "count": 4}}, "合成 4 块木板"),
        ({"name": "craft", "arguments": {"item": "crafting_table", "count": 1}}, "确认工作台入包"),
        ({"name": "place_block", "arguments": {"block": "crafting_table", "x": 1, "y": 64, "z": 0}}, "确认已放置"),
    ]

    class PlayerReply(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            if calls:
                assert steps[len(calls) - 1][1] in messages[-2]["content"]
                assert '本轮开工前的背包总数\n{"oak_log":1}' in messages[-2]["content"]
                if len(calls) == 3:
                    assert '当前背包总数\n{"crafting_table":1}' in messages[-2]["content"]
            assert messages[-1]["content"] == "用原木做个工作台，放在我旁边。"
            if len(calls) < len(steps):
                yield LLMDelta(kind="text", text="我在主世界，坐标 0,64,0。背包里还有原木。")
                yield LLMDelta(kind="tool_call", tool_call=steps[len(calls)][0])
            else:
                yield LLMDelta(kind="text", text="工作台已放好。我的坐标是 0,64,0。")

    class Controller:
        async def submit(self, ticket):
            call, receipt = steps[len(calls)]
            assert (ticket.tool, ticket.arguments, ticket.origin) == (call["name"], call["arguments"], "player")
            calls.append(ticket.tool)
            if len(calls) == 3:
                observations["inventory"] = {"crafting_table": 1}
            return ActionResult(str(len(calls)), True, receipt, "succeeded")

    pipeline = make_pipeline(PlayerReply([]), ToneTTS(delay_s=0), [], enabled=False)
    pipeline.set_action_controller(Controller())
    pipeline.set_state_provider(lambda: observations)
    try:
        summary = await pipeline.respond("用原木做个工作台，放在我旁边。")
    finally:
        await pipeline.close()
    assert calls == ["inventory", "craft", "craft", "place_block"]
    assert [row["detail"] for row in summary["meta"]["player_tool_receipts"]] == [row[1] for row in steps]
    assert summary["meta"]["spoken"] == "工作台已放好。"


async def test_survival_handoff_replies_without_stopping_until_a_local_action_is_confirmed():
    class NoModel(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            raise AssertionError("本地接手回复不调用模型")
            yield

    actions = []
    stops = []
    dispatched = asyncio.Event()

    class Controller:
        async def submit(self, ticket):
            actions.append((ticket.tool, ticket.arguments, ticket.origin))
            dispatched.set()
            return ActionResult("arrive", True, "已到附近", "succeeded")

    async def handoff(text, player):
        assert player == "Alex"
        if text == "你忙吗":
            return "我在找钻石，要我现在过来吗？", None
        assert text == "好"
        return "好，我现在过来。", {"name": "come_to_player", "arguments": {"player": "Alex"}}

    pipeline = make_pipeline(NoModel([]), ToneTTS(delay_s=0), [], enabled=False)
    pipeline.set_player_turn_handler(handoff)
    pipeline.set_action_controller(Controller())
    pipeline.set_stop_handler(lambda: stops.append(True))
    try:
        offer = await pipeline.respond("你忙吗", player="Alex")
        assert offer["meta"]["spoken"] == "我在找钻石，要我现在过来吗？"
        assert not stops and not actions and "t2_llm_first_token" not in offer["marks"]
        await pipeline.respond("好", player="Alex")
        await asyncio.wait_for(dispatched.wait(), 1)
        assert actions == [("come_to_player", {"player": "Alex"}, "player")]
    finally:
        await pipeline.close()


async def test_vkil_interrupt_closes_stream_and_discards_late_same_request_id():
    events = []
    tts = ToneTTS(delay_s=0)
    blocked = asyncio.Event()
    cancelled = asyncio.Event()

    class SlowReply(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            if messages[-1]["content"] == "新话":
                yield LLMDelta(kind="text", text="[B05]新话。")
                return
            yield LLMDelta(kind="text", text="[B03]")
            blocked.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                yield LLMDelta(kind="text", text="[B05]迟到的旧话。")

    pipeline = make_pipeline(SlowReply([]), tts, events)
    try:
        old = asyncio.create_task(pipeline.respond("旧话", "same"))
        await asyncio.wait_for(blocked.wait(), 1)
        latest = await pipeline.respond("新话", "same")
        previous = await asyncio.wait_for(old, 1)
    finally:
        await pipeline.close()

    assert cancelled.is_set()
    assert previous["meta"]["interrupted"] == "superseded"
    assert latest["meta"]["turn_id"] != previous["meta"]["turn_id"]
    assert tts.texts == ["新话。"]
    assert [event["turn_id"] for event in events if event["type"] == "persona_cancel"] == [previous["meta"]["turn_id"]]
    assert all("迟到" not in event.get("text", "") for event in events)


async def test_vkil_interrupt_never_forwards_late_pcm():
    synthesis_entered = asyncio.Event()
    synthesis_closed = asyncio.Event()

    class LateAudio(ToneTTS):
        async def synthesize(self, text):
            if text == "旧话。":
                synthesis_entered.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    yield np.ones(800, dtype=np.int16)
                finally:
                    synthesis_closed.set()
            else:
                yield np.ones(160, dtype=np.int16)

    class TwoReplies(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            yield LLMDelta(kind="text", text=f"[B03]{messages[-1]['content']}。")

    pipeline = make_pipeline(TwoReplies([]), LateAudio(), [])
    try:
        previous = asyncio.create_task(pipeline.respond("旧话", "reused"))
        await asyncio.wait_for(synthesis_entered.wait(), 1)
        latest = await pipeline.respond("新话", "reused")
        await asyncio.wait_for(previous, 1)
    finally:
        await pipeline.close()
    assert synthesis_closed.is_set()
    assert [(turn, size) for turn, size, _ in pipeline.sink.plays] == [(latest["meta"]["turn_id"], 160)]


async def test_vkil_disabled_keeps_legacy_text_and_emits_no_persona():
    events = []
    tts = ToneTTS(delay_s=0)
    pipeline = make_pipeline(ReplyStream(["[B03]旧文本。"]), tts, events, enabled=False)
    try:
        await pipeline.respond("说话")
    finally:
        await pipeline.close()
    assert tts.texts == ["[B03]旧文本。"]
    assert not any(event["type"].startswith("persona_") for event in events)


async def test_vkil_unknown_opcode_degrades_to_neutral_without_reading_the_header():
    events = []
    tts = ToneTTS(delay_s=0)
    pipeline = make_pipeline(ReplyStream(["[B99]普通答复。"]), tts, events)
    try:
        summary = await pipeline.respond("说话")
    finally:
        await pipeline.close()
    assert tts.texts == ["普通答复。"]
    assert summary["meta"]["vkil_invalid"] == 1
    assert "vkil_first_instruction" not in summary["marks"]
    assert next(event["behavior"] for event in events if event["type"] == "persona_behavior")["behavior_id"] == "B00"


async def test_reasoning_only_usage_returns_no_output_and_keeps_feedback_out_of_model_history():
    class SpentBudget(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            yield LLMDelta(kind="usage", usage={"prompt_tokens": 81, "completion_tokens": 256,
                                               "completion_tokens_details": {"reasoning_tokens": 256}})

    events = []
    tts = ToneTTS(delay_s=0)
    pipeline = make_pipeline(SpentBudget([]), tts, events, enabled=False)
    try:
        summary = await pipeline.respond("说话", "no-text")
    finally:
        await pipeline.close()

    assert summary["meta"]["reply_status"] == "no_output"
    assert summary["meta"]["no_output_reason"] == "reasoning_only"
    assert summary["error"] and summary["meta"]["feedback_audio"]
    assert tts.texts == [summary["meta"]["feedback_text"]]
    assert summary["first_audible_ms"] is None
    assert summary["marks"]["t6_feedback_playback_start"] >= summary["marks"]["t0_speech_end"]
    assert pipeline.history == [{"role": "user", "content": "说话"}]
    assert [event["status"] for event in events if event["type"] == "turn_failed"] == ["no_output"]
    assert all(event["type"] != "turn_finished" for event in events)


async def test_filtered_provider_text_stays_in_history_without_becoming_spoken_feedback():
    tts = ToneTTS(delay_s=0)
    text = "```python\nprint(1)\n```"
    pipeline = make_pipeline(ReplyStream([text]), tts, [])
    try:
        summary = await pipeline.respond("给我一个例子")
    finally:
        await pipeline.close()

    assert summary["meta"]["no_output_reason"] == "no_speakable_text"
    assert pipeline.history[-1] == {"role": "assistant", "content": text}
    assert tts.texts == [summary["meta"]["feedback_text"]]


async def test_preconnect_runs_in_parallel_and_a_failed_probe_keeps_tts_available():
    probe_started = asyncio.Event()

    class ProbeTTS(ToneTTS):
        async def preconnect(self):
            probe_started.set()
            raise OSError("预连接超时")

    class ParallelReply(ReplyStream):
        async def stream_chat(self, messages, tools=None):
            await asyncio.wait_for(probe_started.wait(), 1)
            yield LLMDelta(kind="text", text="继续播放。")

    tts = ProbeTTS(delay_s=0)
    pipeline = make_pipeline(ParallelReply([]), tts, [])
    pipeline.config.interaction.tts_preconnect = True
    try:
        summary = await pipeline.respond("说话")
    finally:
        await pipeline.close()
    assert summary["meta"]["tts_preconnect_error"] == "预连接超时"
    assert tts.texts == ["继续播放。"]


def test_adaptive_splitter_yields_a_short_first_segment_and_keeps_longer_followups():
    splitter = SentenceSplitter(max_chars=36, first_chars=8)
    assert splitter.feed("很高兴见到你啊，今天我们一起去看看") == ["很高兴见到你啊，"]
    assert splitter.feed("吧。") == ["今天我们一起去看看吧。"]


async def test_gpt_sovits_reuses_preconnected_http_socket_and_sends_speed(tmp_path):
    transports = []
    requests = []
    with io.BytesIO() as file:
        with wave.open(file, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(32000)
            wav.writeframes(b"\x01\x00")
        packet = file.getvalue()
    reference = tmp_path / "ref.wav"
    reference.write_bytes(packet)

    async def discovery(request):
        transports.append(request.transport)
        return web.json_response({})

    async def speech(request):
        transports.append(request.transport)
        requests.append(await request.json())
        return web.Response(body=packet, content_type="audio/wav")

    app = web.Application()
    app.router.add_get("/openapi.json", discovery)
    app.router.add_post("/tts", speech)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    engine = GPTSoVITSClient(TTSConfig(base_url=f"http://127.0.0.1:{port}", reference_audio=str(reference)))
    try:
        await engine.initialize()
        await engine.preconnect()
        pcm = [chunk async for chunk in engine.synthesize_with_prosody("继续。", speed=0.9)]
    finally:
        await engine.close()
        await runner.cleanup()
    assert transports[0] is transports[1] is transports[2]
    assert requests[0]["speed_factor"] == 0.9
    assert pcm[0].tolist() == [1]


@pytest.mark.parametrize("clean_http_eof", [False, True])
async def test_gpt_sovits_midstream_disconnect_degrades_then_next_turn_recovers(tmp_path, clean_http_eof):
    with io.BytesIO() as file:
        with wave.open(file, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(32000)
            wav.writeframes(b"\x01\x00")
        packet = file.getvalue()
    reference = tmp_path / "ref.wav"
    reference.write_bytes(packet)
    first_pcm = asyncio.Event()
    calls = 0

    async def discovery(request):
        return web.json_response({})

    async def speech(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            return web.Response(body=packet, content_type="audio/wav")
        if clean_http_eof:
            partial = bytearray(packet)
            struct.pack_into("<I", partial, 4, len(packet) - 8 + 2)
            struct.pack_into("<I", partial, 40, 4)
            return web.Response(body=bytes(partial), content_type="audio/wav")
        response = web.StreamResponse(headers={"Content-Length": str(len(packet) + 100)})
        await response.prepare(request)
        await response.write(packet)
        await asyncio.wait_for(first_pcm.wait(), 2)
        request.transport.close()
        return response

    app = web.Application()
    app.router.add_get("/openapi.json", discovery)
    app.router.add_post("/tts", speech)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    engine = GPTSoVITSClient(TTSConfig(base_url=f"http://127.0.0.1:{port}", timeout_s=3,
                                      reference_audio=str(reference)))
    events = []
    pipeline = make_pipeline(ReplyStream(["继续。"]), engine, events, enabled=False)
    original_play = pipeline.sink.play

    async def play(turn_id, pcm):
        await original_play(turn_id, pcm)
        first_pcm.set()

    pipeline.sink.play = play
    try:
        first = await pipeline.respond("第一轮", "broken")
        second = await pipeline.respond("第二轮", "recovered")
    finally:
        await pipeline.close()
        await runner.cleanup()
    assert first["meta"]["degraded"] and first["meta"]["tts_error"]
    assert [event["request_id"] for event in events if event["type"] == "tts_failed"] == ["broken"]
    assert "tts_error" not in second["meta"]
    assert [(turn, size) for turn, size, _ in pipeline.sink.plays] == [("broken", 1), ("recovered", 1)]


async def test_microphone_timeline_preserves_pre_stt_marks_including_vad_tail():
    tts = ToneTTS(delay_s=0)
    pipeline = make_pipeline(ReplyStream(["收到。"]), tts, [])
    stt_final = time.perf_counter()
    endpoint = stt_final - 0.05
    speech_end = endpoint - 0.4
    try:
        summary = await pipeline.respond("说话", input_timing=TurnInputTiming(
            speech_end, stt_final, "mic_vad_frame_estimate", endpoint,
        ))
    finally:
        await pipeline.close()
    marks = summary["marks"]
    assert marks["t0_speech_end"] == round(speech_end, 4)
    assert marks["t_vad_endpoint"] == round(endpoint, 4)
    assert marks["t1_stt_final"] == round(stt_final, 4)
    assert summary["meta"]["t0_source"] == "mic_vad_frame_estimate"
    assert summary["first_audible_ms"] >= 450


async def test_genie_closing_a_consumer_also_stops_the_native_session():
    class FakeGenie:
        stops = 0

        async def tts_async(self, **kwargs):
            yield b"\x01\x00"
            await asyncio.Future()

        def stop(self):
            self.stops += 1

    engine = GenieTTS(TTSConfig())
    engine._genie = FakeGenie()
    engine._loaded = True
    stream = engine.synthesize("旧内容")
    assert (await anext(stream)).tolist() == [1]
    await stream.aclose()
    assert engine._genie.stops == 1
    assert not engine._lock.locked()
