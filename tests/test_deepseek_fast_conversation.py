import pytest

from support import RecordingSink, ToneTTS
from voxkin.config import LLMConfig, VoxkinConfig
from voxkin.events import MetricsStore
from voxkin.llm.base import LLMDelta
from voxkin.llm.openai_compat import OpenAICompatLLM
from voxkin.pipeline import ConversationPipeline


@pytest.mark.parametrize(("url", "model", "expected"), [
    ("https://api.deepseek.com/v1", "deepseek-flash", True),
    ("https://opencode.ai/inference/go/openai/v1", "deepseek-v4.1-flash", True),
    ("https://opencode.ai/zen/v1", "deepseek-v4.1-flash", False),
    ("https://api.deepseek.com.example.org/v1", "deepseek-flash", False),
    ("https://api.deepseek.com/v1", "deepseek-v4-pro", False),
])
def test_conversation_fast_mode_requires_known_host_and_flash_model(url, model, expected):
    llm = OpenAICompatLLM(LLMConfig(base_url=url, model=model, api_key="test"))
    assert llm.supports_fast_conversation() is expected


@pytest.mark.parametrize(("url", "usage", "expected"), [
    ("https://opencode.ai/inference/go/openai/v1", {"cost": 0, "opencode": {"allowance": .01}}, 0),
    ("https://opencode.ai/inference/openai/v1", {"cost": .00412, "opencode": {"billing_source": "balance"}}, .00412),
    ("https://opencode.ai/inference/openai/v1", {"cost": .00412, "opencode": {"estimated": True}}, None),
    ("https://opencode.ai/inference/go/openai/v1", {"opencode": {"list_cost": .01}}, None),
    ("https://other.example/v1", {"cost": .00412, "opencode": {}}, None),
])
def test_opencode_billed_dollars_keep_subscription_allowance_separate(url, usage, expected):
    llm = OpenAICompatLLM(LLMConfig(base_url=url, api_key="test"))
    received = llm._usage_delta(usage).usage
    assert received.get("cost_usd") == expected
    assert all(received[key] == value for key, value in usage.items())
    assert "cost_usd" not in usage


async def test_dialogue_and_brain_apply_only_their_own_request_options(monkeypatch):
    llm = OpenAICompatLLM(LLMConfig(base_url="https://opencode.ai/inference/go/openai/v1",
                                    model="deepseek-v4.1-flash", api_key="test", max_tokens=256, stream=False))
    payloads = []

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def json(self):
            return {"choices": [{"message": {"content": "好了。"}}]}

    class Session:
        def post(self, url, *, json, headers):
            payloads.append(json)
            return Response()

    monkeypatch.setattr(llm, "_get_session", lambda: Session())
    messages = [{"role": "user", "content": "说话"}]
    for request in (llm.stream_fast_conversation, llm.stream_decision, llm.stream_chat):
        assert [delta.text async for delta in request(messages) if delta.kind == "text"] == ["好了。"]
    fast, decision, default = payloads
    assert fast["thinking"] == {"type": "disabled"}
    assert fast["max_tokens"] == default["max_tokens"] == 256
    assert "response_format" not in fast
    assert decision["response_format"] == {"type": "json_object"}
    assert decision["max_tokens"] == 96
    assert "thinking" not in default


async def test_pipeline_switch_preserves_world_commands_on_regular_conversation_route():
    routes = []

    class Adapter:
        def supports_fast_conversation(self):
            return True

        async def stream_fast_conversation(self, messages, tools=None):
            routes.append("fast")
            yield LLMDelta(kind="text", text="你好。")

        async def stream_chat(self, messages, tools=None):
            routes.append("normal")
            yield LLMDelta(kind="text", text="明白。")

        async def close(self):
            pass

    config = VoxkinConfig()
    config.fast_path.enabled = False
    config.voice_cache.enabled = False
    pipeline = ConversationPipeline(config, Adapter(), ToneTTS(delay_s=0), RecordingSink(), MetricsStore())
    try:
        await pipeline.respond("聊聊春天的花。")
        config.interaction.deepseek_non_thinking = True
        fast = await pipeline.respond("聊聊春天的花。")
        await pipeline.respond("跟着我。")
    finally:
        await pipeline.close()
    assert routes == ["normal", "fast", "normal"]
    assert fast["meta"]["llm_request_mode"] == "non_thinking_requested"
