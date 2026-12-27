import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from voxkin.audio.sinks import SpeakerSink
from voxkin.config import MemoryConfig, VoxkinConfig
from voxkin.events import MetricsStore
from voxkin.memory import ContextBuilder, MemoryStore, estimate_tokens
from voxkin.pipeline import ConversationPipeline
from voxkin.runtime import Runtime
from voxkin.tts.base import TTSError
from voxkin.tts.silent import SilentTTS


def test_chinese_token_budget_counts_characters_in_one_run():
    assert estimate_tokens("矿" * 100) == 91


def test_previous_exchange_takes_priority_over_old_summary(tmp_path):
    config = MemoryConfig(db_path=str(tmp_path / "turns.db"), context_token_budget=180)
    with closing(MemoryStore(config)) as store:
        store.initialize()
        store.add_turn("p", "user", "找铁" * 35)
        store.add_turn("p", "assistant", "挖矿" * 35)
        store.add_memory("summary", "矿洞" * 46)
        assert store.search("接着矿洞计划")
        messages = ContextBuilder(store, config, "沃心").build("接着矿洞计划")
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert sum(estimate_tokens(m["content"]) for m in messages[1:-1]) <= 180
    assert messages[0]["content"] == "沃心"


@pytest.mark.parametrize("rate", [8000, 48000])
def test_whisper_microphone_rejects_mislabelled_audio(rate):
    config = VoxkinConfig()
    config.stt.sample_rate = rate
    with pytest.raises(ValueError, match="16000"):
        config.validate()


@pytest.mark.parametrize("tts_failed", [False, True])
async def test_core_stays_available_without_speaker(monkeypatch, tts_failed):
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        OutputStream=Mock(side_effect=RuntimeError("no speaker")),
    ))
    tts = AsyncMock(sample_rate=32000)
    if tts_failed:
        tts.initialize.side_effect = TTSError("offline")
    metrics = MetricsStore()
    config = VoxkinConfig()
    sink = SpeakerSink()
    llm = SimpleNamespace(describe=dict, close=AsyncMock())
    pipeline = ConversationPipeline(config, llm, tts, sink, metrics)
    runtime = Runtime(config=config, llm=llm, tts=tts, sink=sink, stt=SimpleNamespace(describe=dict),
                      vad=None, metrics=metrics, hub=None, dispatcher=None, pipeline=pipeline,
                      supervisor=AsyncMock())
    try:
        await runtime.start()
        await runtime.start()
        assert isinstance(runtime.tts, SilentTTS)
        assert pipeline.sink is runtime.sink
        assert runtime.status(studio=True)["audio"] == {
            "output": "speaker", "adapter_ready": False, "reason": "no speaker",
        }
        assert not runtime.sink.is_playing()
        assert pipeline.cache is None
        tts.close.assert_awaited_once()
    finally:
        await runtime.close()
