from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable

from voxkin.audio.capture import Microphone
from voxkin.pipeline import ConversationPipeline, TurnInputTiming
from voxkin.stt.vad import VadSegmenter
from voxkin.stt.whisper import WhisperSTT

StatusCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


class VoiceLoop:
    """麦克风 → 端点检测 → 识别 → 对话管线；播放期间只对更响的语音让路。"""

    def __init__(
        self,
        pipeline: ConversationPipeline,
        stt: WhisperSTT,
        vad: VadSegmenter,
        microphone: Microphone,
        emit=None,
        barge_in: bool = True,
        barge_in_rms: float = 0.08,
        gain: float = 1.0,
        playback_cooldown_s: float = 0.9,
        on_status: StatusCallback | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.stt = stt
        self.vad = vad
        self.microphone = microphone
        self.emit = emit
        self.barge_in = barge_in
        self.barge_in_rms = barge_in_rms
        self.gain = gain
        self.playback_cooldown_s = playback_cooldown_s
        self._resume_at = 0.0
        self._was_speaking = False
        self.on_status = on_status
        self._running = False
        self._reply_task: asyncio.Task | None = None
        self.last_transcript = ""
        self.last_stt_ms: float | None = None

    async def _status(self, kind: str, payload: dict[str, Any]) -> None:
        if self.on_status is not None:
            await self.on_status(kind, payload)

    async def run(self, listen_only: bool = False) -> None:
        self._running = True
        try:
            await asyncio.to_thread(self.stt.load)
            if not self._running:
                return
            opening = asyncio.create_task(asyncio.to_thread(self.microphone.start))
            try:
                await asyncio.shield(opening)
            except asyncio.CancelledError:
                await asyncio.gather(opening, return_exceptions=True)
                raise
            if not self._running:
                return
            await self._calibrate()
            if self._running:
                await self._status("ready", self.status())
                await self._listen(listen_only)
        finally:
            self._running = False
            try:
                await asyncio.to_thread(self.microphone.close)
            finally:
                await self._finish_reply("mic_stopped")

    async def _listen(self, listen_only: bool) -> None:
        while self._running:
            if self._reply_task is not None and self._reply_task.done():
                await self._finish_reply("completed")
            chunk = await asyncio.to_thread(self.microphone.read, 0.5)
            if chunk is None:
                continue
            chunk_seen = time.perf_counter()
            chunk = self._apply_gain(chunk)
            speaking = self.pipeline.is_audible
            if self._was_speaking and not speaking:
                self._resume_at = time.monotonic() + self.playback_cooldown_s
            self._was_speaking = speaking
            if not speaking and time.monotonic() < self._resume_at:
                continue
            if speaking:
                if not self.barge_in:
                    continue
                if self._rms(chunk) < self.barge_in_rms:
                    continue
                await self.pipeline.interrupt("barge_in")
                # 已让出播放权，下一帧仍是玩家正在说的话。
                self._was_speaking = False
                self._resume_at = 0.0
                await self._status("barge_in", {})
            was_active = self.vad._active
            utterances = self.vad.feed(chunk)
            endpoint = time.perf_counter()
            if self.vad._active and not was_active:
                await self._status("speech_start", {})
            offsets = getattr(self.vad, "completed_offsets", ())
            for index, utterance in enumerate(utterances):
                speech_end, source = endpoint, "mic_endpoint_observed"
                if index < len(offsets):
                    after_endpoint, trailing_silence = offsets[index]
                    speech_end = chunk_seen - (after_endpoint + trailing_silence) / self.vad.sample_rate
                    source = "mic_vad_frame_estimate"
                await self._handle_utterance(utterance, listen_only, speech_end, endpoint, source)

    async def _handle_utterance(
        self, pcm, listen_only: bool, speech_end: float, endpoint: float, source: str
    ) -> None:
        stt_started = time.perf_counter()
        text = await asyncio.to_thread(self.stt.transcribe, pcm)
        stt_final = time.perf_counter()
        self.last_transcript = text
        self.last_stt_ms = round((stt_final - stt_started) * 1000, 1)
        await self._status("transcript", {"text": text, "stt_ms": self.last_stt_ms})
        if self.emit is not None:
            await self.emit({"type": "stt_final", "text": text, "stt_ms": self.last_stt_ms})
        if not text or listen_only:
            return
        await self._finish_reply("superseded")
        request_id = f"mic-{uuid.uuid4().hex[:12]}"
        timing = TurnInputTiming(speech_end, stt_final, source, endpoint)
        self._reply_task = asyncio.create_task(self._reply(text, request_id, timing), name=request_id)

    async def _reply(self, text: str, request_id: str, timing: TurnInputTiming) -> None:
        summary = await self.pipeline.respond(text, request_id, input_timing=timing)
        await self._status("reply", {"summary": summary})

    async def _finish_reply(self, reason: str) -> None:
        task = self._reply_task
        if task is None:
            return
        if not task.done():
            await self.pipeline.interrupt(reason, request_id=task.get_name())
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._reply_task = None
        if not task.cancelled():
            task.result()

    async def _calibrate(self) -> None:
        samples = []
        border = time.monotonic() + 1.2
        while self._running and time.monotonic() < border:
            chunk = await asyncio.to_thread(self.microphone.read, 0.3)
            if chunk is not None:
                samples.append(self._rms(self._apply_gain(chunk)))
        if samples:
            samples.sort()
            self.vad.calibrate(samples[len(samples) // 2])

    def _apply_gain(self, chunk):
        if self.gain == 1.0:
            return chunk
        import numpy as np

        boosted = chunk.astype(np.float32) * self.gain
        return np.clip(boosted, -32768, 32767).astype(np.int16)

    @staticmethod
    def _rms(chunk) -> float:
        import numpy as np

        data = chunk.astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(np.square(data))))

    def stop(self) -> None:
        self._running = False

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "last_transcript": self.last_transcript,
            "last_stt_ms": self.last_stt_ms,
            "barge_in": self.barge_in,
        }
