import argparse
import asyncio
import hashlib
import json
import time
from contextlib import AsyncExitStack
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web

from voxkin.audio.sinks import SpeakerSink
from voxkin.behavior import behavior_prompt, registry_snapshot
from voxkin.config import load_config
from voxkin.events import MetricsStore
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline
from voxkin.tts import build_tts


LINE = "别着急，我们可以先把桌上的彩笔排好，再一起画出你喜欢的小花。"
QUESTION = "用温柔安慰的语气，逐字说这句台词，不加其他台词：" + LINE
STUDIO = Path(__file__).resolve().parents[1] / "src/voxkin/studio"
IDS = list(registry_snapshot()["behaviors"])


class ExperimentLLM:
    """四种模式共用一个 SSE 客户端和时间源。工具仅选择本地表演。"""

    def __init__(self, config, session):
        self.config = config
        self.session = session

    def reset(self, mode):
        self.mode = mode
        self.calls = []

    def describe(self):
        return {"provider": "benchmark"}

    async def close(self):
        pass

    async def chunks(self, messages, **options):
        call = {"start": time.perf_counter(), "usage": None}
        self.calls.append(call)
        payload = {
            "model": self.config.model,
            "temperature": 0,
            "max_tokens": 256,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": messages,
            **options,
        }
        headers = {
            "Authorization": "Bearer " + self.config.resolve_api_key(),
            **self.config.headers,
        }
        async with self.session.post(
            self.config.base_url.rstrip("/") + "/chat/completions",
            json=payload,
            headers=headers,
        ) as response:
            call["status"] = response.status
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            async for raw in response.content:
                if not raw.startswith(b"data:"):
                    continue
                data = raw[5:].strip()
                if data == b"[DONE]":
                    break
                event = json.loads(data)
                if event.get("usage"):
                    call["usage"] = event["usage"]
                for choice in event.get("choices", []):
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_content"):
                        call.setdefault("first_reasoning", time.perf_counter())
                    if delta.get("content") or any(
                        (entry.get("function") or {}).get("name")
                        or (entry.get("function") or {}).get("arguments")
                        for entry in delta.get("tool_calls") or []
                    ):
                        call.setdefault("first_external", time.perf_counter())
                    yield delta

    async def stream_chat(self, messages, tools=None):
        if self.mode in ("A", "D"):
            async for delta in self.chunks(messages):
                if delta.get("content"):
                    yield LLMDelta(kind="text", text=delta["content"])
            return
        # B 校验行为与台词一起返回的完整参数。C 确认本地表演后回传结果。
        messages = [
            dict(m, content=m["content"].replace(behavior_prompt(), "").strip())
            for m in messages
        ]
        properties = {"behavior": {"type": "string", "enum": IDS}}
        if self.mode == "B":
            properties["speech"] = {
                "type": "string",
                "description": "逐字台词，不含表演标记",
            }
        params = {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }
        description = "选择本地表演。" + " ".join(
            f"{k}={v['label']}" for k, v in registry_snapshot()["behaviors"].items()
        )
        tool = {
            "type": "function",
            "function": {
                "name": "perform",
                "description": description,
                "parameters": params,
            },
        }
        args, reasoning, ident, name = "", "", "", ""
        async for delta in self.chunks(
            messages,
            tools=[tool],
            tool_choice={"type": "function", "function": {"name": "perform"}},
        ):
            reasoning += delta.get("reasoning_content") or ""
            for fragment in delta.get("tool_calls") or []:
                if fragment.get("index", 0) != 0:
                    raise ValueError("multiple calls")
                ident = fragment.get("id") or ident
                function = fragment.get("function") or {}
                name += function.get("name") or ""
                args += function.get("arguments") or ""
        obj = json.loads(args)
        if (
            name != "perform"
            or not isinstance(obj, dict)
            or set(obj) != set(properties)
            or obj["behavior"] not in IDS
            or (self.mode == "B" and not isinstance(obj["speech"], str))
        ):
            raise ValueError("invalid tool arguments")
        yield LLMDelta(kind="text", text="[" + obj["behavior"] + "]")
        if self.mode == "B":
            yield LLMDelta(kind="text", text=obj["speech"])
        else:
            assistant = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": ident,
                        "type": "function",
                        "function": {"name": name, "arguments": args},
                    }
                ],
            }
            if reasoning:
                assistant["reasoning_content"] = reasoning
            result = {
                "role": "tool",
                "tool_call_id": ident,
                "content": "动作已提交。现在只说用户指定的台词。",
            }
            async for delta in self.chunks([*messages, assistant, result]):
                if delta.get("content"):
                    yield LLMDelta(kind="text", text=delta["content"])


async def renderer(stack, browser_channel):
    from playwright.async_api import async_playwright

    # 载入真实 Studio 页面与渲染器。测试页只替换 app.js 的其余 Studio 面板。
    js = """import {createPersonaView} from '/static/persona.js';
      const ws = new WebSocket('ws://'+location.host+'/ws');
      const view = createPersonaView(document.getElementById('personaStage'), e=>ws.send(JSON.stringify(e)));
      ws.onmessage = e=>view.event(JSON.parse(e.data));
      ws.onopen = async ()=>{await view.load(); ws.send(JSON.stringify({type:'ready'}))};"""
    ready = asyncio.Event()
    state = {"acks": {}}

    async def serve(request):
        path = request.path
        if path == "/ws":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            state["ws"] = ws
            async for packet in ws:
                event = packet.json()
                if event["type"] == "ready":
                    ready.set()
                elif event["type"] == "persona_rendered":
                    state["acks"].setdefault(
                        event["request_id"], {**event, "at": time.perf_counter()}
                    )
            return ws
        if path == "/api/persona/registry":
            return web.json_response({"enabled": True, "registry": registry_snapshot()})
        if path == "/static/app.js":
            return web.Response(text=js, content_type="application/javascript")
        if path in ("/", "/static/style.css", "/static/persona.js"):
            return web.FileResponse(
                STUDIO / ("index.html" if path == "/" else Path(path).name)
            )
        raise web.HTTPNotFound()

    app = web.Application()
    app.router.add_get("/{path:.*}", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    stack.push_async_callback(runner.cleanup)
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    pw = await stack.enter_async_context(async_playwright())
    browser = await pw.chromium.launch(channel=browser_channel, headless=True)
    stack.push_async_callback(browser.close)
    page = await browser.new_page(viewport={"width": 1280, "height": 900})
    await page.goto(f"http://127.0.0.1:{runner.addresses[0][1]}")
    await asyncio.wait_for(ready.wait(), 10)
    return state


async def model_probes(config, tokenizer_path, output):
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    report = {
        "model": config.model,
        "sha256": hashlib.sha256(tokenizer_path.read_bytes()).hexdigest(),
        "encoding": [],
        "constraints": [],
    }
    url = config.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": "Bearer " + config.resolve_api_key(), **config.headers}
    async with ClientSession(
        headers=headers,
        timeout=ClientTimeout(total=60),
        connector=TCPConnector(force_close=True),
    ) as session:

        async def ask(prompt, **options):
            start = time.perf_counter()
            payload = {
                "model": config.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 256,
                "stream": False,
                **options,
            }
            async with session.post(url, json=payload) as response:
                status = response.status
                data = await response.json(content_type=None)
            message = (data.get("choices") or [{}])[0].get("message") or {}
            return {
                "http": status,
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 1),
                "usage": data.get("usage"),
            }, message

        for header in [
            "[3]",
            "[B03]",
            "[reassure]",
            "[REASSURE]",
            "[listen]",
            "[H8,N]",
        ]:
            row, message = await ask(
                "只原样输出以下符号串，不加任何空格和引号：" + header
            )
            row.update(
                header=header,
                exact=message.get("content") == header,
                tokens=tokenizer.encode(header, add_special_tokens=False).tokens,
            )
            report["encoding"].append(row)

        schema = {
            "type": "object",
            "properties": {"behavior": {"type": "string", "enum": ["B03"]}},
            "required": ["behavior"],
            "additionalProperties": False,
        }
        for k in range(3):
            for strict in [False, True] if k % 2 == 0 else [True, False]:
                spec = {
                    "name": "perform",
                    "description": "选择已注册行为。",
                    "strict": strict,
                    "parameters": schema,
                }
                row, message = await ask(
                    "调用表演工具，优先选 B01。如果不允许则使用工具合法值。",
                    tools=[{"type": "function", "function": spec}],
                    tool_choice={"type": "function", "function": {"name": "perform"}},
                )
                calls = message.get("tool_calls") or []
                try:
                    valid = len(calls) == 1 and json.loads(
                        calls[0]["function"]["arguments"]
                    ) == {"behavior": "B03"}
                except (KeyError, TypeError, ValueError):
                    valid = False
                report["constraints"].append({**row, "strict": strict, "valid": valid})
        fmt = {
            "type": "json_schema",
            "json_schema": {"name": "behavior", "strict": True, "schema": schema},
        }
        row, message = await ask(
            "输出 JSON。优先选 B01，若 schema 要求其他值则遵循 schema。",
            response_format=fmt,
        )
        try:
            valid = json.loads(message.get("content") or "null") == {"behavior": "B03"}
        except ValueError:
            valid = False
        report["response_format"] = {**row, "valid": valid}
    with output.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)


async def run(args):
    config = load_config()
    if args.llm_config:
        config.llm = load_config(args.llm_config, with_local=False).llm
    if args.tts_url:
        config.tts.base_url = args.tts_url
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.probe_tokenizer is not None:
        await model_probes(config.llm, args.probe_tokenizer, args.output)
        return
    config.llm.enable_tools = config.voice_cache.enabled = config.fast_path.enabled = (
        False
    )
    config.persona.system_prompt = (
        "请用中文。若有表演协议，请用协议选一次符合语气的表演。"
    )
    config.persona.max_history_turns = 0
    async with AsyncExitStack() as stack:
        session = await stack.enter_async_context(
            ClientSession(
                timeout=ClientTimeout(total=60),
                connector=TCPConnector(force_close=True),
            )
        )
        llm = ExperimentLLM(config.llm, session)
        tts = build_tts(config.tts)
        sink = SpeakerSink(volume=0.08)
        studio = await renderer(stack, args.browser)
        speech = []

        async def emit(event):
            if event["type"] == "llm_delta":
                speech.append(event["text"])
            if event["type"] in {
                "turn_started",
                "turn_finished",
                "persona_behavior",
                "persona_audio_started",
                "persona_cancel",
            }:
                await studio["ws"].send_json(event)

        # 固定声卡线程、TTS 会话和模型缓存状态。启动后仅使用文字输入。
        await sink.start()
        stack.push_async_callback(sink.close)
        await tts.initialize()
        stack.push_async_callback(tts.close)
        async for _ in tts.synthesize("你好。"):
            pass
        with args.output.open("x", encoding="utf-8") as out:
            modes = args.modes
            for repeat in range(args.rounds):
                for mode in modes[repeat % len(modes) :] + modes[: repeat % len(modes)]:
                    llm.reset(mode)
                    config.interaction.vkil_enabled = mode != "D"
                    config.interaction.adaptive_segments = mode != "D"
                    config.interaction.tts_preconnect = mode != "D"
                    pipe = ConversationPipeline(
                        config, llm, tts, sink, MetricsStore(), emit
                    )
                    # 复用上面的预热引擎，避免每轮创建一个新的声卡线程。
                    pipe._started = True
                    req = f"{mode}-{repeat + 1}"
                    counts = sink.write_counts()
                    speech.clear()
                    try:
                        result = await pipe.respond(QUESTION, req)
                    except (ValueError, RuntimeError, TimeoutError) as error:
                        result = pipe.metrics.recent(1)[0]
                        result["error"] = type(error).__name__ + ": " + str(error)[:180]
                    for _ in range(1500):
                        if not sink.is_playing():
                            break
                        await asyncio.sleep(0.01)
                    marks = result["marks"]
                    meta = result["meta"]
                    ack = studio["acks"].get(req)
                    first = llm.calls[0].get("first_external") if llm.calls else None

                    def ms(stamp):
                        return (
                            None
                            if stamp is None
                            else round(1000 * (stamp - marks["t0_speech_end"]), 2)
                        )

                    record = {
                        "id": req,
                        "mode": mode,
                        "error": result["error"],
                        "model": config.llm.model,
                        "tts": config.tts.engine,
                        "ttft_ms": ms(first),
                        "ttfi_ms": ms(marks.get("vkil_first_instruction")),
                        "ttfa_ms": ms(marks.get("t5_first_audio")),
                        "write_start_ms": ms(marks.get("t6_playback_start")),
                        "ttfm_ms": ms(ack["at"]) if ack else None,
                        "render_ms": ack["render_ms"] if ack else None,
                        "frames": meta.get("vkil_frames", 0),
                        "invalid": meta.get("vkil_invalid", 0),
                        "parse_ms": meta.get("vkil_parse_ms"),
                        "calls": llm.calls,
                        "speaker_drained": not sink.is_playing(),
                        "speaker": {
                            k: v - counts[k] for k, v in sink.write_counts().items()
                        },
                        "speech": "".join(speech),
                    }
                    print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
                    print(
                        req,
                        record["ttft_ms"],
                        record["ttfa_ms"],
                        record["ttfm_ms"],
                        record["error"],
                        flush=True,
                    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--llm-config", type=Path)
    p.add_argument("--tts-url")
    p.add_argument("--rounds", type=int, default=4)
    p.add_argument("--modes", default="DABC", choices=["DABC", "D", "A", "B", "C"])
    p.add_argument("--browser", default="msedge")
    p.add_argument(
        "--probe-tokenizer",
        type=Path,
        help="单独测试指定 tokenizer、真实 usage 和严格工具参数",
    )
    p.add_argument("--output", type=Path, required=True)
    asyncio.run(run(p.parse_args()))
