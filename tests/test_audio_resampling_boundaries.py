from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from support import RecordingSink, ToneTTS
from voxkin.audio.sinks import SpeakerSink, SpeakerUnavailable, resample_pcm
from voxkin.config import VoxkinConfig
from voxkin.events import MetricsStore, TurnTimeline
from voxkin.intent import plan
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline
from voxkin.voice.cache import SpeechCache


class CapturingSink(RecordingSink):
    def __init__(self, sample_rate):
        super().__init__(sample_rate)
        self.pcm = []
        self.wrote = asyncio.Event()

    async def play(self, turn_id, pcm):
        self.pcm.append((turn_id, pcm.copy()))
        self.wrote.set()
        await super().play(turn_id, pcm)


def make_pipeline(tts, sink, cache=None):
    async def reply(*args, **kwargs):
        yield LLMDelta(kind="text", text="这是一句语音。")

    config = VoxkinConfig()
    config.fast_path.enabled = False
    llm = SimpleNamespace(stream_chat=reply, close=AsyncMock())
    return ConversationPipeline(config, llm, tts, sink, MetricsStore(), cache=cache)


def sampled_tts(rate, pcm, widths):
    tts = ToneTTS()
    tts.sample_rate = rate

    async def synthesize(_text):
        offset = 0
        for width in widths:
            yield pcm[offset:offset + width]
            offset += width
        assert offset == pcm.size

    tts.synthesize = synthesize
    return tts


@pytest.mark.parametrize(("source_rate", "target_rate"), [(24000, 32000), (48000, 32000), (32000, 48000)])
async def test_reply_duration_and_waveform_are_independent_of_pcm_chunks(source_rate, target_rate):
    pcm = np.random.default_rng(124).integers(-30000, 29999, 97, dtype=np.int16)
    expected = resample_pcm(pcm, source_rate, target_rate)
    assert expected.size == round(pcm.size * target_rate / source_rate)
    for widths in [[1] * 97, [7, 1, 23, 5, 61], [97]]:
        sink = CapturingSink(target_rate)
        pipeline = make_pipeline(sampled_tts(source_rate, pcm, widths), sink)
        try:
            await pipeline.respond("你好。")
            output = np.concatenate([chunk for _, chunk in sink.pcm])
            np.testing.assert_array_equal(output, expected)
        finally:
            await pipeline.close()


async def test_cache_chunk_playback_has_the_same_samples_as_the_complete_clip(tmp_path):
    pcm = np.arange(95, dtype=np.int16) * 80 + 1200
    cache = SpeechCache(tmp_path, "voice")
    command = plan("挖两块泥土")
    assert command is not None and command.ack_key
    clip = await cache.put(command.ack_key, "好的。", [pcm], sample_rate=24000)
    sink = CapturingSink(32000)
    pipeline = make_pipeline(ToneTTS(), sink, cache)
    pipeline.config.voice_cache.chunk_ms = 1
    turn = TurnTimeline.start("cached")
    pipeline._active_turn = turn
    try:
        assert await pipeline._speak_ack(turn, command)
        output = np.concatenate([chunk for _, chunk in sink.pcm])
        np.testing.assert_array_equal(output, resample_pcm(clip.pcm, 24000, 32000))
    finally:
        await pipeline.close()


async def test_announcing_a_new_clip_after_interrupt_has_no_residual_pcm():
    old = np.array([-1201], dtype=np.int16)
    new = np.array([1200, 1500, 2000, 2500, 3200], dtype=np.int16)
    sink = CapturingSink(32000)
    tts = ToneTTS()
    tts.sample_rate = 24000
    discarded = asyncio.Event()

    async def synthesize(text):
        if text == "旧播报":
            try:
                yield old
                await asyncio.Event().wait()
            finally:
                discarded.set()
        else:
            for value in new:
                yield np.array([value], dtype=np.int16)

    tts.synthesize = synthesize
    pipeline = make_pipeline(tts, sink)
    task = asyncio.create_task(pipeline.announce("旧播报"))
    try:
        await asyncio.wait_for(sink.wrote.wait(), 2)
        assert sink.pcm[0][1][0] == old[0]
        await asyncio.wait_for(pipeline.interrupt(), 2)
        await asyncio.wait_for(task, 2)
        assert discarded.is_set()
        await pipeline.announce("新播报")
        output = np.concatenate([chunk for turn, chunk in sink.pcm if turn != sink.pcm[0][0]])
        np.testing.assert_array_equal(output, resample_pcm(new, 24000, 32000))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await pipeline.close()


async def test_speaker_gets_one_conversion_to_its_device_rate(monkeypatch):
    pcm = np.array([1000, 1500, 10000, 1800, -2200, -5000, 2000], dtype=np.int16)
    stream = Mock()
    chunks = []
    loop = asyncio.get_running_loop()
    written = asyncio.Event()

    def write(audio):
        chunks.append(audio.copy())
        if sum(p.size for p in chunks) >= 14:
            loop.call_soon_threadsafe(written.set)
        return False

    stream.write.side_effect = write
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Mock(return_value=stream)))
    speaker = SpeakerSink(sample_rate=48000)
    pipeline = make_pipeline(sampled_tts(24000, pcm, [1, 1, 1, 1, 1, 1, 1]), speaker)
    try:
        await pipeline.respond("你好。")
        await asyncio.wait_for(written.wait(), 2)
        np.testing.assert_array_equal(np.concatenate(chunks), resample_pcm(pcm, 24000, 48000))
    finally:
        await pipeline.close()


async def test_synthesized_sentences_do_not_share_resampler_history():
    pcm = np.array([1000], dtype=np.int16)
    tts = ToneTTS()
    tts.sample_rate = 32000
    sink = CapturingSink(48000)

    async def synthesize(text):
        yield pcm if "第一句" in text else -pcm

    async def reply(*args, **kwargs):
        yield LLMDelta(kind="text", text="第一句完成了。第二句也完成了。")

    tts.synthesize = synthesize
    pipeline = make_pipeline(tts, sink)
    pipeline.llm.stream_chat = reply
    try:
        await pipeline.respond("你好。")
        output = np.concatenate([chunk for _, chunk in sink.pcm])
        np.testing.assert_array_equal(output, [1000, 1000, -1000, -1000])
    finally:
        await pipeline.close()


async def test_dynamic_ack_waits_for_the_pcm_stream_sample_rate(tmp_path):
    pcm = np.array([0, 800, 1600, 2400], dtype=np.int16)
    tts = ToneTTS()
    cache = SpeechCache(tmp_path, "voice")
    sink = CapturingSink(32000)
    pipeline = make_pipeline(tts, sink, cache)
    command = plan("挖两块泥土")
    assert command and command.ack_key
    turn = TurnTimeline.start("dynamic")
    pipeline._active_turn = turn

    async def synthesize(_text):
        yield np.empty(0, dtype=np.int16)
        tts.sample_rate = 24000
        for sample in pcm:
            yield np.array([sample], dtype=np.int16)

    tts.synthesize = synthesize
    try:
        assert await pipeline._speak_ack(turn, command)
        assert turn.meta["ack_source"] == "dynamic"
        np.testing.assert_array_equal(np.concatenate([chunk for _, chunk in sink.pcm]),
                                      [0, 100, 700, 1300, 1900])
    finally:
        await pipeline.close()


async def test_speaker_legacy_play_accepts_32khz_pcm():
    speaker = SpeakerSink(sample_rate=48000)
    speaker.play_at_output_rate = AsyncMock()
    pcm = np.array([1200, 2400, 3400, 4000], dtype=np.int16)
    await speaker.play("legacy", pcm)
    speaker.play_at_output_rate.assert_awaited_once()
    turn, converted = speaker.play_at_output_rate.await_args.args
    assert turn == "legacy"
    assert converted.size == 6


async def test_speaker_close_survives_concurrent_flush_and_rejects_late_audio(monkeypatch):
    writing = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def write(_pcm):
        loop.call_soon_threadsafe(writing.set)
        assert release.wait(3)
        return False

    stream = Mock()
    stream.write.side_effect = write
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Mock(return_value=stream)))
    speaker = SpeakerSink()
    await speaker.start()
    await speaker.play("first", np.array([1200], dtype=np.int16))
    await asyncio.wait_for(writing.wait(), 2)
    closing = asyncio.create_task(speaker.close())
    try:
        await asyncio.sleep(0)
        await speaker.flush()
        with pytest.raises(RuntimeError, match="已关闭"):
            await speaker.play("late", np.array([2000], dtype=np.int16))
        release.set()
        await asyncio.wait_for(asyncio.shield(closing), 2)
        stream.write.assert_called_once()
        stream.close.assert_called_once()
        assert not speaker.is_playing()
    finally:
        release.set()
        await speaker.close()
        await asyncio.gather(closing, return_exceptions=True)


async def test_speaker_surfaces_device_start_failure_with_original_cause(monkeypatch):
    error = OSError("device busy")
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Mock(side_effect=error)))
    speaker = SpeakerSink()
    with pytest.raises(SpeakerUnavailable, match="device busy") as result:
        await speaker.start()
    assert result.value.__cause__ is error
