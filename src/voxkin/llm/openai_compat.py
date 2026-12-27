from __future__ import annotations

import json
import math
import sys
import time
from typing import Any, AsyncIterator, Iterable, Iterator, Sequence
from urllib.parse import urlsplit

import aiohttp

from voxkin.config import LLMConfig
from voxkin.llm.base import LLMDelta, LLMError


def _finite_arguments(value: Any) -> bool:
    if isinstance(value, dict):
        return all(_finite_arguments(item) for item in value.values())
    if isinstance(value, list):
        return all(_finite_arguments(item) for item in value)
    return not isinstance(value, float) or math.isfinite(value)


def _check_message(message: Any) -> None:
    if not isinstance(message, dict) or message.get("error") is not None:
        raise LLMError("LLM 返回错误事件或无效响应")


async def _event_data(stream: AsyncIterator[bytes]) -> AsyncIterator[str]:
    # SSE 的空行表示事件结束，多条 data 字段在事件内用换行连接。
    lines = []
    async for raw in stream:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif not line and lines:
            payload = "\n".join(lines).strip()
            lines.clear()
            if payload:
                yield payload
    if lines:
        payload = "\n".join(lines).strip()
        if payload:
            yield payload


class OpenAICompatLLM:
    """OpenAI 兼容接口的流式客户端，适用于 DeepSeek、vLLM、llama.cpp server。"""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self._session: aiohttp.ClientSession | None = None
        self._api_key = config.resolve_api_key()
        if not self._api_key:
            raise LLMError(
                f"缺少 API Key：请设置环境变量 {config.api_key_env} 或在 config/local.yaml 写入 llm.api_key"
            )

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=self.config.timeout_s)
            self._session = aiohttp.ClientSession(
                timeout=timeout, connector=aiohttp.TCPConnector(force_close=not self.config.reuse_connections)
            )
        return self._session

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "openai_compat",
            "base_url": self.config.base_url,
            "model": self.config.model,
            "stream": self.config.stream,
            "api_key_configured": bool(self._api_key),
        }

    def _usage_delta(self, usage: dict[str, Any]) -> LLMDelta:
        endpoint = urlsplit(self.config.base_url)
        billing = usage.get("opencode")
        cost = usage.get("cost")
        # OpenCode 的 cost 单位为美元，套餐内实扣为零。保留估价与额度的原始字段。
        if ("cost_usd" not in usage and endpoint.scheme == "https" and endpoint.hostname == "opencode.ai"
                and endpoint.path.rstrip("/") in {"/inference/openai/v1", "/inference/go/openai/v1"}
                and isinstance(billing, dict) and billing.get("estimated") is not True
                and type(cost) in (int, float) and 0 <= cost <= sys.float_info.max):
            usage = {**usage, "cost_usd": cost}
        return LLMDelta(kind="usage", usage=usage)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    def stream_decision(self, messages: Sequence[dict[str, str]]) -> AsyncIterator[LLMDelta]:
        return self.stream_chat(messages, decision=True)

    def decision_identity(self) -> dict[str, str]:
        host = urlsplit(self.config.base_url).hostname
        provider = {"opencode.ai": "opencode", "api.deepseek.com": "deepseek"}.get(host, "openai_compat")
        return {"provider": provider, "requested_model": self.config.model}

    def stream_decision_observed(self, messages: Sequence[dict[str, str]], *, fast_json: bool) -> AsyncIterator[LLMDelta]:
        return self.stream_chat(messages, decision=fast_json, observe_decision=True)

    def supports_fast_conversation(self) -> bool:
        endpoint = urlsplit(self.config.base_url)
        model = self.config.model.lower()
        if endpoint.scheme != "https":
            return False
        if endpoint.hostname == "api.deepseek.com":
            return model in {"deepseek-flash", "deepseek-v4-flash"}
        return (endpoint.hostname == "opencode.ai" and endpoint.path.rstrip("/") == "/inference/go/openai/v1"
                and model == "deepseek-v4.1-flash")

    def stream_fast_conversation(
        self, messages: Sequence[dict[str, str]], tools: Sequence[dict[str, Any]] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        return self.stream_chat(messages, tools, fast_conversation=True)

    async def stream_chat(
        self,
        messages: Sequence[dict[str, str]],
        tools: Sequence[dict[str, Any]] | None = None,
        *, decision: bool = False, fast_conversation: bool = False, observe_decision: bool = False,
    ) -> AsyncIterator[LLMDelta]:
        payload = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": self.config.stream,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        fast_choice = decision and (self.config.model.lower().startswith("deepseek-v4")
                                    or self.config.model.lower() == "deepseek-flash")
        fast_dialogue = not decision and fast_conversation and self.supports_fast_conversation()
        if fast_choice or fast_dialogue:
            payload["thinking"] = {"type": "disabled"}
        if fast_choice:
            # 这类模型默认先消耗长推理 token；候选 ID 用厂商支持的非思考 JSON 模式。
            payload.update(response_format={"type": "json_object"}, max_tokens=min(96, self.config.max_tokens))
        if self.config.stream and (self.config.include_stream_usage or fast_choice or fast_dialogue):
            payload["stream_options"] = {"include_usage": True}
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        headers.update(self.config.headers)
        session = self._get_session()
        async with session.post(url, json=payload, headers=headers) as response:
            if observe_decision:
                yield LLMDelta(kind="metadata", metadata={"http_status": response.status, "streaming": self.config.stream})
            if response.status != 200:
                # 上游可能原样回显鉴权头和提示词。只把响应状态交给日志。
                raise LLMError(f"LLM 请求失败 status={response.status}")
            if not self.config.stream:
                data = await response.json()
                _check_message(data)
                if not data.get("choices"):
                    raise LLMError("LLM 响应缺少候选")
                if observe_decision and isinstance(data.get("model"), str):
                    yield LLMDelta(kind="metadata", metadata={"model": data["model"]})
                if isinstance(data.get("usage"), dict):
                    yield self._usage_delta(data["usage"])
                choices = data.get("choices") or []
                message = (choices[0].get("message") or {}) if choices else {}
                text = message.get("content")
                if text:
                    yield LLMDelta(kind="text", text=text)
                tool_calls = [entry.get("function") or {} for entry in message.get("tool_calls") or []]
                if tool_calls and choices[0].get("finish_reason") not in (None, "stop", "tool_calls"):
                    raise LLMError("LLM 工具调用未完整结束")
                for delta in self._tool_deltas(tool_calls):
                    yield delta
                yield LLMDelta(kind="done")
                return
            async for delta in self._iter_sse(response, observe_decision=observe_decision):
                yield delta

    async def _iter_sse(self, response: aiohttp.ClientResponse, *, observe_decision: bool = False) -> AsyncIterator[LLMDelta]:
        tool_calls: dict[int, dict[str, Any]] = {}
        model_reported = False
        complete, finish = False, None
        async for data in _event_data(response.content):
            if data == "[DONE]":
                complete = True
                break
            try:
                chunk = json.loads(data)
            except (ValueError, RecursionError) as error:
                raise LLMError("LLM 流式事件不是合法 JSON") from error
            _check_message(chunk)
            if observe_decision and not model_reported and isinstance(chunk.get("model"), str) and chunk["model"]:
                model_reported = True
                yield LLMDelta(kind="metadata", metadata={"model": chunk["model"]})
            if isinstance(chunk.get("usage"), dict):
                yield self._usage_delta(chunk["usage"])
            choices = chunk.get("choices") or []
            if not choices:
                continue
            finish = choices[0].get("finish_reason") or finish
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if content:
                yield LLMDelta(kind="text", text=content)
            for entry in delta.get("tool_calls") or []:
                index = entry.get("index", 0)
                if type(index) is not int or index < 0:
                    raise LLMError("工具调用序号无效")
                slot = tool_calls.setdefault(index, {"name": "", "arguments": ""})
                function = entry.get("function") or {}
                for key, value in (("name", function.get("name")), ("id", entry.get("id"))):
                    if value:
                        if not isinstance(value, str) or (slot.get(key) and slot[key] != value):
                            raise LLMError("同一序号的工具调用身份冲突")
                        slot[key] = value
                fragment = function.get("arguments")
                if fragment is not None:
                    if not isinstance(fragment, str):
                        raise LLMError("工具调用参数片段无效")
                    slot["arguments"] += fragment
        if tool_calls and (finish not in (None, "tool_calls", "stop") or not (complete or finish)):
            raise LLMError("LLM 工具调用未完整结束")
        for delta in self._tool_deltas(tool_calls[index] for index in sorted(tool_calls)):
            yield delta
        yield LLMDelta(kind="done")

    @staticmethod
    def _tool_deltas(calls: Iterable[dict[str, Any]]) -> Iterator[LLMDelta]:
        # 整批解码成功才允许第一个有副作用的调用离开适配器。
        prepared = []
        for slot in calls:
            raw = slot.get("arguments") or "{}"
            try:
                arguments = json.loads(raw)
            except (TypeError, ValueError, RecursionError) as error:
                raise LLMError("工具调用参数不是合法 JSON") from error
            if not _finite_arguments(arguments):
                raise LLMError("工具调用参数包含非有限数")
            if not isinstance(arguments, dict) or not isinstance(slot.get("name"), str) or not slot["name"]:
                raise LLMError("工具调用缺少名称或参数不是 JSON 对象")
            prepared.append(LLMDelta(
                kind="tool_call", tool_call={"name": slot["name"], "arguments": arguments}
            ))
        yield from prepared


class TimedLLMProbe:
    """用于诊断接口：记录首 token 时间与总耗时。"""

    def __init__(self, adapter: OpenAICompatLLM) -> None:
        self.adapter = adapter

    async def run(self, messages: Sequence[dict[str, str]]) -> dict[str, Any]:
        started = time.perf_counter()
        first_token_at: float | None = None
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        async for delta in self.adapter.stream_chat(messages):
            if delta.kind == "text":
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                text_parts.append(delta.text)
            elif delta.kind == "tool_call" and delta.tool_call:
                tool_calls.append(delta.tool_call)
        finished = time.perf_counter()
        return {
            "text": "".join(text_parts),
            "tool_calls": tool_calls,
            "ttft_ms": round((first_token_at - started) * 1000, 1) if first_token_at else None,
            "total_ms": round((finished - started) * 1000, 1),
        }
