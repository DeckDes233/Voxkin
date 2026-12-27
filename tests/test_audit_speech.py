from __future__ import annotations

import asyncio
import json
import sys
import weakref
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from support import RecordingSink, ToneTTS
from voxkin.audio.capture import Microphone
from voxkin.audio.sinks import MinecraftFileSink, SpeakerSink, WavDirSink
from voxkin.config import TTSConfig, VoxkinConfig
from voxkin.events import MetricsStore
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline
from voxkin.stt.filter import filter_text
from voxkin.stt.vad import VadSegmenter
from voxkin.tts.base import TTSError
from voxkin.tts.gpt_sovits import GPTSoVITSClient, WavHeader, _read_pcm
from voxkin.voice.cache import SpeechCache
from voxkin.voice.loop import VoiceLoop


async def reply(*args, **kwargs):
    yield LLMDelta(kind="text", text="语音通道已经准备好了。")


def make_pipeline(tts=None, sink=None, **kwargs):
    return ConversationPipeline(
        VoxkinConfig(),
        SimpleNamespace(stream_chat=reply, close=AsyncMock()),
        tts or ToneTTS(chunk_ms=10, delay_s=0),
        sink or RecordingSink(),
        MetricsStore(),
        **kwargs,
    )


async def test_turn_resamples_from_the_tts_rate():
    tts = ToneTTS(chunk_ms=10, delay_s=0)
    tts.sample_rate = 24000
    sink = RecordingSink(sample_rate=48000)
    pipeline = make_pipeline(tts, sink)
    try:
        await pipeline.respond("你好。")
        assert [size for _, size, _ in sink.plays] == [480, 480, 480]
    finally:
        await pipeline.close()


async def test_turn_start_failure_releases_its_speech_worker():
    async def emit(event):
        if event["type"] == "turn_started":
            raise RuntimeError("emit failed")

    pipeline = make_pipeline(emit=emit)
    try:
        with pytest.raises(RuntimeError, match="emit failed"):
            await pipeline.respond("你好。", "failed-start")
        assert not pipeline.is_speaking
        assert all(task.get_name() != "tts-failed-start" for task in asyncio.all_tasks())
    finally:
        await pipeline.close()


async def test_interrupted_announcement_closes_its_tts_iterator():
    started = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()

    async def synthesize(_text):
        try:
            started.set()
            await release.wait()
            yield np.ones(320, dtype=np.int16)
        finally:
            closed.set()

    tts = ToneTTS()
    tts.synthesize = synthesize
    pipeline = make_pipeline(tts)
    announcing = asyncio.create_task(pipeline.announce("准备就绪。"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        await asyncio.wait_for(pipeline.interrupt(), 2)
        assert closed.is_set()
        await asyncio.wait_for(announcing, 2)
    finally:
        release.set()
        await asyncio.gather(announcing, return_exceptions=True)
        await pipeline.close()


def test_microphone_keeps_capture_running_after_overflow_status():
    mic = Microphone()
    frames = np.array([[15], [-27]], dtype=np.int16)
    mic._callback(frames, 2, None, "input overflow")
    np.testing.assert_array_equal(mic.read(timeout=0), [15, -27])


def test_microphone_failed_start_releases_handle_and_can_retry(monkeypatch):
    broken = Mock()
    broken.start.side_effect = RuntimeError("device unavailable")
    healthy = Mock()
    input_stream = Mock(side_effect=[broken, healthy])
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(InputStream=input_stream))
    mic = Microphone()
    try:
        with pytest.raises(RuntimeError, match="device unavailable"):
            mic.start()
        mic.start()
        broken.close.assert_called_once()
        healthy.start.assert_called_once()
    finally:
        mic.close()


async def test_voice_loop_closes_microphone_when_calibration_fails():
    mic = SimpleNamespace(start=Mock(), close=Mock())
    stt = SimpleNamespace(load=Mock())
    loop = VoiceLoop(SimpleNamespace(), stt, VadSegmenter(), mic)
    loop._calibrate = AsyncMock(side_effect=RuntimeError("calibration error"))
    with pytest.raises(RuntimeError, match="calibration error"):
        await loop.run(listen_only=True)
    mic.close.assert_called_once()


def test_vad_flush_keeps_the_partial_frame():
    vad = VadSegmenter(sample_rate=1000, frame_size=10, min_speech_ms=10)
    speech = np.full(15, 0.5, dtype=np.float32)
    assert vad.feed(speech) == []
    pending, = vad.flush()
    np.testing.assert_array_equal(pending, speech)
    assert vad.feed(np.zeros(5, dtype=np.float32)) == []


def test_vad_finishes_at_the_configured_maximum():
    vad = VadSegmenter(sample_rate=1000, frame_size=10, min_speech_ms=10, max_utterance_s=0.02)
    utterance, = vad.feed(np.full(20, 0.5, dtype=np.float32))
    assert utterance.size == 20


def test_vad_does_not_round_the_silence_requirement_down():
    vad = VadSegmenter(sample_rate=1000, frame_size=10, min_speech_ms=10, min_silence_ms=15)
    assert vad.feed(np.full(10, 0.5, dtype=np.float32)) == []
    assert vad.feed(np.zeros(10, dtype=np.float32)) == []
    utterance, = vad.feed(np.zeros(10, dtype=np.float32))
    assert utterance.size == 30


def test_stt_filter_keeps_whisper_transcripts_in_non_latin_scripts():
    assert filter_text("こんにちは") == "こんにちは"
    assert filter_text("안녕하세요") == "안녕하세요"
    assert filter_text("مرحبا") == "مرحبا"
    assert filter_text("。！") == ""


async def test_cache_preload_skips_a_hashed_but_malformed_wav(tmp_path):
    cache = SpeechCache(tmp_path, "voice")
    await cache.put("valid", "有效语音", [np.full(4, 1200, dtype=np.int16)])
    corrupt = cache.directory / "broken.wav"
    corrupt.write_bytes(b"RIFF")
    corrupt.with_suffix(".json").write_text(json.dumps({
        "voice_id": "voice",
        "sha256": sha256(corrupt.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    await cache.load()
    assert cache.describe()["miss_reasons"] == {"corrupt_audio": 1}
    assert cache.lookup("valid") is not None


async def test_cache_put_rejects_audio_from_the_wrong_engine(tmp_path):
    cache = SpeechCache(tmp_path, "voice", expected_engine="genie")
    with pytest.raises(ValueError, match="engine_mismatch"):
        await cache.put("phrases", "准备好了", [np.full(4, 1200, dtype=np.int16)], engine="gpt_sovits")
    assert cache.lookup("phrases") is None
    assert not (cache.directory / "phrases.wav").exists()


async def test_output_stream_resolves_the_requested_speaker(monkeypatch):
    stream = Mock()
    output_stream = Mock(return_value=stream)
    devices = [
        {"name": "Office USB Input", "max_output_channels": 0},
        {"name": "Office USB Audio", "max_output_channels": 2},
    ]
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        OutputStream=output_stream,
        query_devices=lambda: devices,
    ))
    sink = SpeakerSink(device="Office USB")
    try:
        await sink.start()
    finally:
        await sink.close()
    assert output_stream.call_args.kwargs.get("device") == 1


async def test_speaker_start_surfaces_device_failure(monkeypatch):
    stream = Mock()
    stream.start.side_effect = RuntimeError("output device unavailable")
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        OutputStream=Mock(return_value=stream),
        query_devices=list,
    ))
    sink = SpeakerSink()
    try:
        with pytest.raises(RuntimeError, match="output device unavailable"):
            await sink.start()
        stream.close.assert_called_once()
        assert not sink.is_playing()
    finally:
        await sink.close()


async def test_gpt_sovits_failed_preconnect_closes_session(tmp_path):
    reference = tmp_path / "reference.wav"
    reference.touch()
    tts = GPTSoVITSClient(TTSConfig(reference_audio=str(reference)))
    session = SimpleNamespace(closed=False)

    async def close_session():
        session.closed = True

    tts._session = session
    session.close = AsyncMock(side_effect=close_session)
    tts.preconnect = AsyncMock(side_effect=TTSError("service unavailable"))
    try:
        with pytest.raises(TTSError, match="service unavailable"):
            await tts.initialize()
        session.close.assert_awaited_once()
        assert not tts.describe()["adapter_ready"]
    finally:
        await tts.close()


async def test_finite_wav_ends_when_all_riff_bytes_have_arrived():
    async def chunks():
        yield np.array([1000, -1000], dtype="<i2").tobytes()
        raise AssertionError("the adapter read beyond the completed WAV")

    info = WavHeader(raw=b" " * 44, sample_rate=32000, data_size=4, riff_end=48)
    result = [pcm.tolist() async for pcm in _read_pcm(SimpleNamespace(iter_any=chunks), info)]
    assert result == [[1000, -1000]]


async def test_minecraft_file_sink_flush_discards_a_waiting_chunk(tmp_path):
    sink = MinecraftFileSink(tmp_path, lead_s=0)
    pcm = np.ones(16000, dtype=np.int16)
    await sink.start()
    await sink.play("old", pcm)
    awaiting = asyncio.create_task(sink.play("old", pcm))
    try:
        await asyncio.sleep(0)
        assert not awaiting.done()
        await sink.flush()
        await asyncio.wait_for(awaiting, 2)
        assert len(list(tmp_path.glob("*.wav"))) == 1
        await sink.play("new", pcm)
        assert len(list(tmp_path.glob("*.wav"))) == 2
    finally:
        awaiting.cancel()
        await asyncio.gather(awaiting, return_exceptions=True)
        await sink.close()


async def test_wav_directory_does_not_keep_written_pcm_in_memory(tmp_path):
    sink = WavDirSink(tmp_path)
    await sink.start()
    pcm = np.array([1200, -1200], dtype=np.int16)
    reference = weakref.ref(pcm)
    await sink.play("saved", pcm)
    del pcm
    assert (tmp_path / "saved_001.wav").is_file()
    assert reference() is None
