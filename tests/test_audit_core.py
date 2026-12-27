import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from voxkin.config import LLMConfig, MemoryConfig, VoxkinConfig, load_config, update_config_file
from voxkin.events import EventHub, MetricsStore, TurnTimeline
from voxkin.llm.base import LLMDelta, LLMError
from voxkin.llm.openai_compat import OpenAICompatLLM
from voxkin.memory import ContextBuilder, MemoryStore, MemoryWriter, estimate_tokens
from voxkin.runtime import Runtime
from voxkin.text import SentenceSplitter


@pytest.fixture
def memory(tmp_path):
    with closing(MemoryStore(MemoryConfig(db_path=str(tmp_path / "turns.db"), summarize_threshold=2))) as store:
        store.initialize()
        yield store


class SummaryModel:
    def __init__(self):
        self.sent = []

    async def stream_chat(self, messages):
        self.sent.append(messages[-1]["content"])
        await asyncio.sleep(0)
        yield LLMDelta(kind="text", text="记得在矿洞见面")


def test_summary_is_scoped_to_owner(memory):
    other_config = MemoryConfig(db_path=str(memory.path), session_id="second")
    with closing(MemoryStore(other_config)) as other:
        foreign_id = other.add_turn("a", "user", "另一局找煤")
        memory.mark_summarized([foreign_id])
        assert [t["id"] for t in other.unsummarized_turns()] == [foreign_id]


async def test_summary_does_not_discard_unseen_tail(memory):
    memory.add_turn("a", "user", "在山顶" * 1800)
    last = memory.add_turn("b", "user", "最新指令改为寻找要塞")
    model = SummaryModel()
    await MemoryWriter(memory, model, memory.config).maybe_summarize()
    unprocessed = {t["id"] for t in memory.unsummarized_turns()}
    assert "最新指令改为寻找要塞" in "".join(model.sent) or last in unprocessed
    assert "".join(model.sent).count("在山顶") >= 1799
    assert max(map(len, model.sent)) <= 4000


async def test_summary_rolls_back_the_record_if_marking_fails(memory):
    memory.add_turn("a", "user", "矿洞")
    memory.add_turn("b", "assistant", "记住了")
    with closing(sqlite3.connect(memory.path)) as db:
        db.execute("create trigger fail_marker before update on turns begin select raise(abort, 'fail'); end")
    with pytest.raises(sqlite3.IntegrityError):
        await MemoryWriter(memory, SummaryModel(), memory.config).maybe_summarize()
    assert len(memory.unsummarized_turns()) == 2
    assert memory.counts()["memories"] == 0


async def test_two_summary_workers_cannot_commit_same_batch(memory):
    memory.add_turn("a", "user", "矿洞")
    memory.add_turn("b", "assistant", "记住了")
    writers = [MemoryWriter(memory, SummaryModel(), memory.config) for _ in range(2)]
    await asyncio.gather(*(writer.maybe_summarize() for writer in writers))
    assert memory.counts()["memories"] == 1


def test_recalled_memories_respect_context_budget(memory):
    memory.config.context_token_budget = 48
    memory.add_memory("summary", "矿洞的坐标记录" * 280)
    memory.add_turn("a", "user", "见面")
    messages = ContextBuilder(memory, memory.config, "沃心").build("带我去矿洞")
    assert messages[-1]["content"] == "带我去矿洞"
    assert messages[0]["content"].startswith("沃心")
    assert sum(estimate_tokens(m["content"]) for m in messages[:-1]) <= 52


def test_context_never_starts_history_with_an_orphaned_answer(memory):
    memory.config.recent_turns = 1
    memory.add_turn("a", "user", "你把家拆了？")
    memory.add_turn("a", "assistant", "没有。")
    messages = ContextBuilder(memory, memory.config, "").build("回家")
    assert messages == [{"role": "user", "content": "回家"}]


def test_invalid_yaml_section_cannot_silently_enable_defaults(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("brain: [disabled]\n", encoding="utf8")
    with pytest.raises(ValueError, match="brain"):
        load_config(path, with_local=False)


def test_string_false_cannot_start_managed_service(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("tts:\n  start_command: [python, demo.py]\n", encoding="utf8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="manage_service"):
        update_config_file(path, {"tts": {"manage_service": "false"}})
    assert path.read_bytes() == before


def test_service_command_cannot_be_split_into_individual_characters(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("tts:\n  manage_service: true\n  start_command: python demo.py\n", encoding="utf8")
    with pytest.raises(ValueError, match="start_command"):
        load_config(path, with_local=False)


def test_invalid_sample_rate_is_rejected_before_microphone_start(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("stt: {sample_rate: 0}\n", encoding="utf8")
    with pytest.raises(ValueError, match="sample_rate"):
        load_config(path, with_local=False)


def test_negative_history_limit_cannot_fetch_every_turn(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("memory: {recent_turns: -1}\n", encoding="utf8")
    with pytest.raises(ValueError, match="recent_turns"):
        load_config(path, with_local=False)


def test_invalid_fast_path_threshold_cannot_bypass_confidence_checks(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("fast_path: {action_min_confidence: .nan}\n", encoding="utf8")
    with pytest.raises(ValueError, match="confidence|置信度"):
        load_config(path, with_local=False)


def test_bulk_input_honours_tts_request_length():
    sentence = "前方有一个非常危险的岩浆湖，我们需要绕开它才能继续向前移动。"
    splitter = SentenceSplitter(max_chars=10)
    segments = splitter.feed(sentence + "走吧。") + splitter.flush()
    assert all(len(s) <= 10 for s in segments)
    assert "".join(segments) == sentence + "走吧。"


def test_number_at_end_of_english_sentence_flushes_before_next():
    splitter = SentenceSplitter()
    assert splitter.feed("Collect 10. Turn left.") == ["Collect 10."]
    assert splitter.flush() == ["Turn left."]


def test_last_cjk_character_survives_hard_limit():
    splitter = SentenceSplitter(max_chars=6)
    sentences = splitter.feed("最后一根木头棒") + splitter.flush()
    assert "".join(sentences) == "最后一根木头棒"


def test_metric_snapshot_is_not_rewritten_by_late_mutation():
    metrics = MetricsStore()
    turn = TurnTimeline.start()
    turn.meta["decision"] = {"path": ["left"]}
    metrics.add(turn)
    turn.meta["decision"]["path"].append("right")
    assert metrics.recent()[0]["meta"]["decision"]["path"] == ["left"]


def test_zero_recent_metric_limit_does_not_return_every_turn():
    metrics = MetricsStore()
    metrics.add(TurnTimeline.start())
    assert metrics.recent(0) == []


async def test_dropped_hub_event_does_not_leave_queue_join_pending():
    hub = EventHub(queue_size=1)
    consumer = hub.subscribe()
    await hub.publish({"id": 1})
    await hub.publish({"id": 2})
    assert consumer.get_nowait()["id"] == 2
    consumer.task_done()
    await asyncio.wait_for(consumer.join(), 0.2)


async def stream(lines):
    async def content():
        for line in lines:
            yield line.encode("utf8") + b"\n"

    client = OpenAICompatLLM(LLMConfig(api_key="test"))
    async for delta in client._iter_sse(SimpleNamespace(content=content())):
        yield delta


def frame(*entries, reason=None):
    payload = {"choices": [{"delta": {"tool_calls": entries}, "finish_reason": reason}]}
    return "data: " + json.dumps(payload)


def call(name="craft", arguments="{}", index=0):
    return {"index": index, "function": {"name": name, "arguments": arguments}}


async def test_model_error_frame_cannot_look_like_success():
    with pytest.raises(LLMError):
        async for _ in stream(['data: {"error":{"message":"denied"}}', "", "data: [DONE]"]):
            pass


async def test_truncated_tool_call_cannot_dispatch_even_with_valid_json():
    seen = []
    with pytest.raises(LLMError):
        async for part in stream([frame(call()), ""]):
            seen.append(part.kind)
    assert "tool_call" not in seen


async def test_bad_last_call_blocks_the_whole_batch_before_any_dispatch():
    seen = []
    with pytest.raises(LLMError):
        async for part in stream([frame(call(), call("drop", "{", 1)), "", "data: [DONE]"]):
            seen.append(part.kind)
    assert "tool_call" not in seen


async def test_conflicting_tool_identity_cannot_relabel_a_previous_call():
    lines = [frame(call("craft", '{"count":')), "", frame(call("drop", "3}")), "", "data: [DONE]"]
    with pytest.raises(LLMError):
        async for _ in stream(lines):
            pass


async def test_multiline_sse_dispatches_one_complete_text_event():
    lines = ['data: {"choices": [', 'data: {"delta": {"content": "挖矿"}}]}', "", "data: [DONE]"]
    assert [(d.kind, d.text) async for d in stream(lines)] == [("text", "挖矿"), ("done", "")]


async def test_non_finite_tool_coordinates_never_leave_decoder():
    with pytest.raises(LLMError):
        async for _ in stream([frame(call("go_to", '{"x":1e999}')), "", "data: [DONE]"]):
            pass


async def test_provider_cannot_echo_configuration_into_error_log():
    async def reject(request):
        return web.Response(status=403, text=request.headers["Authorization"])

    app = web.Application()
    app.router.add_post("/chat/completions", reject)
    async with TestServer(app) as server:
        client = OpenAICompatLLM(LLMConfig(api_key="fixture-credential", base_url=str(server.make_url("/"))))
        try:
            with pytest.raises(LLMError) as exc:
                async for _ in client.stream_chat([]):
                    pass
            assert "403" in str(exc.value)
            assert "fixture-credential" not in str(exc.value)
        finally:
            await client.close()


async def test_runtime_releases_independent_owners_even_when_run_manager_fails():
    runtime = Runtime(VoxkinConfig(), Mock(), Mock(), Mock(), Mock(), Mock(), MetricsStore(), EventHub(), Mock(),
                      SimpleNamespace(close=AsyncMock()), SimpleNamespace(close=AsyncMock()),
                      run_manager=SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("fault"))), memory=Mock())
    with pytest.raises(RuntimeError, match="fault"):
        await runtime.close()
    runtime.pipeline.close.assert_awaited_once()
    runtime.supervisor.close.assert_awaited_once()
    runtime.memory.close.assert_called_once()
