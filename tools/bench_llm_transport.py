import argparse
import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from voxkin.config import load_config
from voxkin.llm.openai_compat import OpenAICompatLLM


class TransportProbe(OpenAICompatLLM):
    def instrument(self):
        self.row = {}
        trace = aiohttp.TraceConfig()

        def mark(field):
            async def record(session, context, params):
                self.row[field] = round((time.perf_counter() - self.started) * 1000, 2)
            return record

        trace.on_connection_create_start.append(mark("connect_start_ms"))
        trace.on_connection_create_end.append(mark("connect_end_ms"))
        trace.on_connection_reuseconn.append(mark("reuse_ms"))
        trace.on_request_end.append(mark("headers_ms"))
        trace.freeze()
        self._get_session().trace_configs.append(trace)

    async def _iter_sse(self, response):
        async for delta in super()._iter_sse(response):
            if delta.kind == "done":
                self.row["http_eof_at_done"] = response.content.is_eof()
            yield delta

    async def measure(self, warmup, pair):
        self.row = {"warmup": warmup, "pair": pair, "reuse_enabled": self.config.reuse_connections}
        self.started = time.perf_counter()
        text = []
        try:
            async for delta in self.stream_fast_conversation([{"role": "user", "content": "代码审查状态测试，请只回复：已检查。"}]):
                if delta.kind == "text" and delta.text:
                    if not text:
                        self.row["first_content_ms"] = round((time.perf_counter() - self.started) * 1000, 2)
                    text.append(delta.text)
                if delta.kind == "usage" and delta.usage:
                    for key in ("prompt_tokens", "completion_tokens", "cost_usd"):
                        if key in delta.usage:
                            self.row[key] = delta.usage[key]
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as error:
            self.row["error_type"] = type(error).__name__
        self.row["total_ms"] = round((time.perf_counter() - self.started) * 1000, 2)
        self.row["matched"] = "".join(text).strip() == "已检查。"
        return self.row


async def main(config_path, output):
    config = load_config(config_path, with_local=False).llm
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    config = replace(config, stream=True, temperature=0, max_tokens=24,
                     headers={**config.headers, "User-Agent": "Voxkin/LLM-transport-bench"})
    adapters = [TransportProbe(replace(config, reuse_connections=value)) for value in (False, True)]
    if not adapters[0].supports_fast_conversation():
        raise ValueError("此对照使用支持非思考对话的真实 Flash 路由")
    results = {"started_utc": datetime.now(timezone.utc).isoformat(), "aiohttp": aiohttp.__version__,
               "host": urlsplit(config.base_url).hostname, "model": config.model, "samples": []}
    try:
        for adapter in adapters:
            adapter.instrument()
        for pair, order in enumerate([(0, 1), (0, 1), (1, 0), (0, 1)]):
            for index in order:
                row = await adapters[index].measure(pair == 0, pair)
                results["samples"].append(row)
                print(json.dumps(row), flush=True)
    finally:
        await asyncio.gather(*(adapter.close() for adapter in adapters))
        # Windows / Python 3.10 的 TLS transport 会在 session 关闭后继续完成握手收尾。
        await asyncio.sleep(0.25)
        with output.open("x", encoding="utf-8") as file:
            json.dump(results, file, indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.config, args.output))
