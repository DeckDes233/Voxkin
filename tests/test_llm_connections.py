import asyncio

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from voxkin.config import LLMConfig
from voxkin.llm.openai_compat import OpenAICompatLLM


@pytest.mark.parametrize("reuse", [False, True])
async def test_sse_connections_reuse_only_completed_http_responses(reuse):
    ports = []
    release = asyncio.Event()
    received_text = asyncio.Event()
    body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'

    async def handler(request):
        ports.append(request.transport.get_extra_info("peername")[1])
        mode = (await request.json())["messages"][0]["content"]
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(body)
        if mode in {"normal", "done_without_eof"}:
            await response.write(b"data: [DONE]\n\n")
        if mode in {"cancel", "timeout", "done_without_eof"}:
            await release.wait()
            return response
        if mode == "truncated":
            request.transport.abort()
            return response
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_post("/chat/completions", handler)
    async with TestServer(app) as server:
        llm = OpenAICompatLLM(LLMConfig(api_key="loopback", base_url=str(server.make_url("/")).rstrip("/"),
                                        reuse_connections=reuse, timeout_s=0.4))
        async def consume(mode):
            events = []
            async for delta in llm.stream_chat([{"role": "user", "content": mode}]):
                events.append(delta.kind)
                if delta.kind == "text":
                    assert delta.text == "ok"
                    received_text.set()
            return events

        try:
            assert await consume("normal") == ["text", "done"]
            for mode in ("normal", "eof_without_done", "done_without_eof", "cancel", "timeout", "truncated"):
                received_text.clear()
                if mode == "cancel":
                    task = asyncio.create_task(consume(mode))
                    await asyncio.wait_for(received_text.wait(), 2)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                elif mode == "timeout":
                    with pytest.raises(asyncio.TimeoutError):
                        await consume(mode)
                elif mode == "truncated":
                    with pytest.raises(aiohttp.ClientPayloadError):
                        await consume(mode)
                else:
                    assert await consume(mode) == ["text", "done"]
                assert await consume("normal") == ["text", "done"]
                assert (ports[-1] == ports[-2]) is (reuse and mode in {"normal", "eof_without_done"})
            assert len(ports) == 13
        finally:
            release.set()
            await llm.close()
