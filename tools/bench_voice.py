"""用外部合成 WAV 复测语音链路，或在本机注入一次真实 TTS 下行断流。"""

import argparse
import asyncio
import hashlib
import json
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import numpy as np
from aiohttp import web

from voxkin.audio.resample import resample_pcm
from voxkin.audio.sinks import SpeakerSink
from voxkin.config import load_config
from voxkin.events import MetricsStore, percentile
from voxkin.llm.base import LLMDelta
from voxkin.llm.openai_compat import OpenAICompatLLM
from voxkin.pipeline import ConversationPipeline
from voxkin.stt.vad import VadSegmenter
from voxkin.stt.whisper import WhisperSTT
from voxkin.tts import build_tts
from voxkin.tts.gpt_sovits import read_wav_header
from voxkin.voice.loop import VoiceLoop

RATE = 16000
BLOCK = 512
MEASURES = ("endpoint_wait_ms", "stt_decode_ms", "llm_ttft_ms", "ttfi_ms", "ttfa_ms", "first_audible_ms")


class PacedWav:
    def __init__(self, path):
        with wave.open(str(path), "rb") as file:
            if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
                raise ValueError("输入需要 16 kHz 单声道 16 位 PCM WAV")
            self.pcm = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2")
        if not self.pcm.size:
            raise ValueError("输入 WAV 为空")
        self.pcm = np.pad(self.pcm, (BLOCK * 50, (-self.pcm.size) % BLOCK))
        self.silence = np.zeros(BLOCK, dtype=np.int16)
        self.index = 0
        self.closed = False

    def start(self):
        self.index = 0
        self.closed = False
        self.deadline = time.perf_counter()

    def read(self, _timeout):
        if self.closed:
            return None
        self.deadline += BLOCK / RATE
        time.sleep(max(0, self.deadline - time.perf_counter()))
        frame = self.pcm[self.index:self.index + BLOCK]
        self.index += BLOCK
        return frame if frame.size else self.silence

    def close(self):
        self.closed = True


class FixedText:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def stream_chat(self, messages, tools=None):
        yield LLMDelta(kind="text", text=next(self.replies))

    def describe(self):
        return {"provider": "fixed_text"}

    async def close(self):
        pass


class AuditedSpeaker(SpeakerSink):
    def __init__(self, sample_rate, volume):
        super().__init__(sample_rate=sample_rate, volume=volume)
        self.first_write = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        self.records = {}
        self.wrote_at = {}

    def _notify_playback_start(self, turn_id):
        self.wrote_at[turn_id] = time.perf_counter()
        self.loop.call_soon_threadsafe(self.first_write.set)
        super()._notify_playback_start(turn_id)

    async def play_at_output_rate(self, turn_id, pcm):
        queued_at = time.perf_counter()
        await super().play_at_output_rate(turn_id, pcm)
        record = self.records.setdefault(turn_id, {
            "sample_rate": self.sample_rate, "samples": 0, "digest": hashlib.sha256(),
        })
        record["samples"] += int(pcm.size)
        record["digest"].update(pcm.astype("<i2", copy=False).tobytes())
        record["last_queue_at"] = queued_at

    def receipt(self, turn_id):
        record = self.records.get(turn_id)
        return ({"sample_rate": record["sample_rate"], "samples": record["samples"],
                 "pcm_sha256": record["digest"].hexdigest(), "last_queue_at": record["last_queue_at"],
                 "first_write_at": self.wrote_at.get(turn_id)}
                if record else {})


def prepare(args):
    import sounddevice

    cfg = load_config(args.config, with_local=False)
    cfg.tts.base_url = args.tts_url
    cfg.persona.max_history_turns = 0
    cfg.persona.system_prompt = args.system_prompt
    cfg.llm.enable_tools = cfg.fast_path.enabled = cfg.voice_cache.enabled = False
    cfg.interaction.vkil_enabled = cfg.interaction.adaptive_segments = True
    cfg.interaction.tts_preconnect = True
    selected = args.device if args.device is not None else cfg.audio.device
    if isinstance(selected, str) and selected.isdigit():
        selected = int(selected)
    device = sounddevice.query_devices(selected if selected != "" else None, "output")
    sounddevice.check_output_settings(device=device["index"], samplerate=args.output_rate, channels=1, dtype="int16")
    # 生产 SpeakerSink 使用 PortAudio 默认输出；只在本进程内设置。
    sounddevice.default.device = (sounddevice.default.device[0], device["index"])
    return cfg, {"name": device["name"], "host": sounddevice.query_hostapis(device["hostapi"])["name"],
                 "sample_rate": args.output_rate}


def capture_summary(summary):
    if summary is None:
        return None
    meta = summary["meta"]
    return {**{name: summary.get(name) for name in MEASURES}, "request_id": summary["request_id"],
            "turn_id": meta.get("turn_id"), "marks": summary["marks"],
            "failed": bool(summary["error"]), "tts_failed": bool(meta.get("tts_error")),
            "tts_degraded": bool(meta.get("degraded")), "status": meta.get("reply_status"),
            "t0_source": meta.get("t0_source"), "llm_request_mode": meta.get("llm_request_mode"),
            "llm_usage": meta.get("llm_usage")}


async def drain(sink, timeout):
    async def wait_for_pcm():
        while sink.is_playing():
            await asyncio.sleep(0.05)
    await asyncio.wait_for(wait_for_pcm(), timeout)


async def voice(args, cfg, sink):
    if cfg.stt.sample_rate != RATE:
        raise ValueError("本工具的实际 Whisper 输入需要 16 kHz")
    stt, tts = WhisperSTT(cfg.stt), build_tts(cfg.tts)
    modes = ("default", "fast") if args.mode == "both" else (args.mode,)
    llm = FixedText([args.fixed_reply] * len(args.wav)) if args.fixed_reply else OpenAICompatLLM(cfg.llm)
    if "fast" in modes and (args.fixed_reply or not llm.supports_fast_conversation()):
        raise ValueError("fast/both 需要支持非思考模式的真实 DeepSeek Flash 配置")
    recordings = [(path, PacedWav(path), hashlib.sha256(path.read_bytes()).hexdigest()) for path in args.wav]
    results = []
    pipeline = ConversationPipeline(cfg, llm, tts, sink, MetricsStore())
    try:
        await pipeline.start()
        for mode in modes:
            cfg.interaction.deepseek_non_thinking = mode == "fast"
            for path, microphone, digest in recordings:
                row = {"mode": mode, "input_name": path.name, "input_sha256": digest}

                async def status(kind, payload):
                    if kind == "reply":
                        row["turn"] = capture_summary(payload["summary"])
                        loop.stop()
                    elif kind == "transcript" and not payload["text"]:
                        row["status"] = "no_transcript"
                        loop.stop()

                loop = VoiceLoop(pipeline, stt, VadSegmenter.from_config(cfg.stt), microphone,
                                 barge_in=False, on_status=status)
                before = sink.write_counts()
                try:
                    await asyncio.wait_for(loop.run(), args.timeout)
                    await drain(sink, args.timeout)
                except asyncio.TimeoutError:
                    row["status"] = "timeout"
                    loop.stop()
                row["writes"] = {name: value - before[name] for name, value in sink.write_counts().items()}
                turn = row.get("turn") or {}
                row["playback"] = sink.receipt(turn.get("turn_id"))
                results.append(row)
                print(f"{mode} {path.name}: {turn.get('first_audible_ms')} ms", flush=True)
    finally:
        await pipeline.close()
    aggregates = {}
    for mode in modes:
        turns = [row["turn"] for row in results if row["mode"] == mode and row.get("turn")]
        aggregates[mode] = {measure: {"p50": percentile([turn[measure] for turn in turns], 0.5),
                                     "p95": percentile([turn[measure] for turn in turns], 0.95)}
                            for measure in MEASURES}
    return {"llm": llm.describe()["provider"], "model": None if args.fixed_reply else cfg.llm.model,
            "llm_stream": None if args.fixed_reply else cfg.llm.stream,
            "stt": stt.describe(), "tts_engine": cfg.tts.engine, "order": list(modes),
            "vad_min_silence_ms": cfg.stt.vad_min_silence_ms, "samples": results, "aggregates_ms": aggregates,
            "sampling": "外部 16 kHz WAV；以 512 样本/32 ms 实时注入，非 ADC 或声学回环"}


def upstream_pcm_evidence(raw_pcm: bytes | bytearray, pcm_rate: int, output_rate: int) -> dict:
    samples = np.frombuffer(raw_pcm, dtype="<i2")
    output_pcm = resample_pcm(samples, pcm_rate, output_rate).astype("<i2", copy=False)
    return {
        "pcm_bytes": len(raw_pcm),
        "pcm_sha256": hashlib.sha256(raw_pcm).hexdigest(),
        "nonzero_samples": int(np.count_nonzero(samples)),
        "output_pcm_rate": output_rate,
        "output_pcm_samples": int(output_pcm.size),
        "output_pcm_sha256": hashlib.sha256(output_pcm.tobytes()).hexdigest(),
    }


async def disconnect(args, cfg, sink):
    if cfg.tts.engine != "gpt_sovits":
        raise ValueError("断流注入要求 gpt_sovits 的 WAV 流接口")
    upstream, requests, events = cfg.tts.base_url.rstrip("/"), [], []
    cfg.interaction.tts_preconnect = cfg.interaction.adaptive_segments = False
    fixture = FixedText(["[B00]先确认语音断开只影响当前回合。", "[B00]再确认新回合已经恢复。"])

    async def emit(event):
        if event["type"] in {"tts_failed", "turn_finished", "turn_failed"}:
            events.append({"type": event["type"], "time": time.perf_counter(),
                           "request_id": event.get("request_id") or event["summary"]["request_id"]})

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=args.timeout)) as session:
        async def schema(_request):
            async with session.get(upstream + "/openapi.json") as response:
                return web.Response(status=response.status, body=await response.read(), content_type="application/json")

        async def forward(request):
            row = {"started": time.perf_counter()}
            requests.append(row)
            async with session.post(upstream + "/tts", json=await request.json()) as response:
                row["status"] = response.status
                response.raise_for_status()
                output = web.StreamResponse(headers={"Content-Type": response.headers["Content-Type"]})
                await output.prepare(request)
                header = await read_wav_header(response.content)
                row["pcm_rate"] = header.sample_rate
                if len(requests) == 1:
                    if header.data_size is not None and header.data_size <= args.cut_bytes:
                        raise ValueError("断流点需要位于本轮 WAV 的 PCM 内部")
                    first = await response.content.readexactly(args.cut_bytes)
                    await output.write(header.raw + first)
                    await asyncio.wait_for(sink.first_write.wait(), args.timeout)
                    row["cut_tcp_at"] = time.perf_counter()
                    request.transport.abort()
                    row.update(upstream_pcm_evidence(first, header.sample_rate, sink.sample_rate))
                    return output
                await output.write(header.raw)
                forwarded_pcm = bytearray()
                async for chunk in response.content.iter_any():
                    audio = chunk if header.data_size is None else chunk[:header.data_size - len(forwarded_pcm)]
                    forwarded_pcm.extend(audio)
                    await output.write(chunk)
                row.update(upstream_pcm_evidence(forwarded_pcm, header.sample_rate, sink.sample_rate))
                await output.write_eof()
                return output

        app = web.Application()
        app.router.add_get("/openapi.json", schema)
        app.router.add_post("/tts", forward)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = runner.addresses[0][1]
            cfg.tts.base_url = f"http://127.0.0.1:{port}"
            pipeline = ConversationPipeline(cfg, fixture, build_tts(cfg.tts), sink, MetricsStore(), emit)
            try:
                await pipeline.start()
                turns = [capture_summary(await asyncio.wait_for(pipeline.respond(name, name), args.timeout))
                         for name in ("disconnect", "recover")]
                await drain(sink, args.timeout)
            finally:
                await pipeline.close()
        finally:
            await runner.cleanup()
    observed = [sink.receipt(turn["turn_id"]) for turn in turns]
    passed = (len(requests) == 2 and all(row.get("status") == 200 for row in requests)
              and all(row.get("first_write_at") is not None for row in observed)
              and requests[0].get("cut_tcp_at") is not None and requests[0].get("nonzero_samples", 0) > 0
              and turns[0]["tts_failed"] and turns[0]["tts_degraded"] and not turns[1]["tts_failed"]
              and all(row.get("output_pcm_rate") == write.get("sample_rate")
                      and row.get("output_pcm_samples") == write.get("samples", 0) > 0
                      and row.get("output_pcm_sha256") == write.get("pcm_sha256")
                      for row, write in zip(requests, observed))
              and observed[0]["last_queue_at"] < requests[1]["started"])
    return {"llm": "fixed_text", "paid_llm_calls": 0, "tts_engine": "gpt_sovits",
            "injection": "真实上游的首个 PCM 段交给声卡后，仅中止回环代理下游 TCP",
            "passed": passed, "requests": requests, "turns": turns, "playback": observed,
            "events": events, "writes": sink.write_counts()}


async def main(args):
    url = urlsplit(args.tts_url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
        raise ValueError("TTS URL 需要 HTTP(S) 地址且不应包含认证信息")
    cfg, device = prepare(args)
    sink = AuditedSpeaker(args.output_rate, args.volume)
    result = await (voice(args, cfg, sink) if args.command == "voice" else disconnect(args, cfg, sink))
    report = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "output_device": device,
              "playback_boundary": "PortAudio OutputStream.write 首次调用入口，非物理录音",
              "queued_pcm_boundary": "输出采样率的入队 PCM，扬声器音量调整前", **result}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(args.output)
    if args.command == "disconnect":
        return 0 if report["passed"] else 1
    if not all(row.get("playback", {}).get("first_write_at") for row in report["samples"]):
        return 1
    return 0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--config", type=Path, required=True, help="外部 YAML，独立读取，不合并仓库 local.yaml")
    shared.add_argument("--tts-url", required=True, help="实际 TTS HTTP 地址")
    shared.add_argument("--output", type=Path, required=True, help="写入基准 JSON")
    shared.add_argument("--device", help="输出设备名称或 PortAudio 数字索引，省略时沿用配置或系统默认")
    shared.add_argument("--output-rate", type=int, default=48000)
    shared.add_argument("--volume", type=float, default=0.10)
    shared.add_argument("--timeout", type=float, default=60)
    shared.add_argument("--system-prompt", default="这是公开、中性的合成语音测试。请用一句简短中文答复。回复开头使用 [B00]。")
    commands = parser.add_subparsers(dest="command", required=True)
    paced = commands.add_parser("voice", parents=[shared], help="实际 VAD → faster-whisper → 对话 → TTS → 声卡")
    paced.add_argument("--wav", type=Path, nargs="+", required=True, help="单一话轮的 16 kHz 单声道 PCM WAV")
    paced.add_argument("--mode", choices=["default", "fast", "both"], default="both")
    paced.add_argument("--fixed-reply", help="本地固定式答复，只用于 default 模式的无付费复跑")
    fault = commands.add_parser("disconnect", parents=[shared], help="TTS 回环代理首 PCM 后单次断流")
    fault.add_argument("--cut-bytes", type=int, default=16384)
    args = parser.parse_args()
    if args.command == "disconnect" and (args.cut_bytes <= 0 or args.cut_bytes % 2):
        parser.error("--cut-bytes 必须是正偶数")
    return args


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
