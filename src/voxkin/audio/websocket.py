from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import time
from typing import Awaitable, Callable

import numpy as np

from voxkin.audio.sinks import AudioSink

Sender = Callable[[bytes | str], Awaitable[None]]
DeliveryCallback = Callable[[str, str, float], None]

_SEND_TIMEOUT_S = 1.0
_MAX_PCM_BYTES = 64_000
_MAX_LEAD_S = 4.0
_MAX_FRAME_HISTORY = 128
_MAX_TURN_HISTORY = 64


@dataclass
class _Frame:
    turn_id: str
    sent: bool = False
    received: bool = False
    consumed: bool = False


@dataclass
class _Client:
    disconnect: Callable[[], None] | None
    frames: OrderedDict[int, _Frame] = field(default_factory=OrderedDict)


class WebSocketAudioSink(AudioSink):
    """广播 PCM，单独记录送出、客户端收齐和客户端读入声音引擎。"""

    def __init__(self, sample_rate: int = 32000) -> None:
        super().__init__()
        self.sample_rate = sample_rate
        self._clients: dict[Sender, _Client] = {}
        self._sequence = 0
        self._generation = 0
        self._flushed = asyncio.Event()
        self._buffer_until = 0.0
        self._send_lock = asyncio.Lock()
        self._turn_phases: OrderedDict[str, set[str]] = OrderedDict()
        self._on_delivery: DeliveryCallback | None = None

    def describe(self) -> dict:
        return {
            "output": "websocket",
            "sample_rate": self.sample_rate,
            "clients": len(self._clients),
        }

    def set_delivery_callback(self, callback: DeliveryCallback) -> None:
        self._on_delivery = callback

    def attach(self, sender: Sender, disconnect: Callable[[], None] | None = None) -> None:
        self._clients[sender] = _Client(disconnect)

    def detach(self, sender: Sender) -> None:
        self._clients.pop(sender, None)

    async def start(self) -> None:
        return None

    async def play(self, turn_id: str, pcm: np.ndarray) -> None:
        payload = pcm.astype("<i2", copy=False).tobytes()
        generation = self._generation
        flushed = self._flushed
        async with self._send_lock:
            for offset in range(0, len(payload), _MAX_PCM_BYTES):
                if generation != self._generation or not self._clients:
                    return
                delay = self._buffer_until - time.monotonic() - _MAX_LEAD_S
                if delay > 0:
                    try:
                        await asyncio.wait_for(flushed.wait(), delay)
                        return
                    except asyncio.TimeoutError:
                        if generation != self._generation:
                            return
                chunk = payload[offset:offset + _MAX_PCM_BYTES]
                self._sequence += 1
                header = json.dumps({
                    "type": "pcm",
                    "turn_id": turn_id,
                    "seq": self._sequence,
                    "generation": generation,
                    "sample_rate": self.sample_rate,
                    "channels": 1,
                    "format": "s16le",
                    "bytes": len(chunk),
                }, ensure_ascii=False)
                # 取消可停止后续分块。已开始的帧对必须发完或断开连接。
                await self._send_ordered(header, chunk, turn_id=turn_id, sequence=self._sequence, generation=generation)
                if generation == self._generation:
                    self._buffer_until = max(self._buffer_until, time.monotonic()) + len(chunk) / (self.sample_rate * 2)

    async def _send_ordered(
        self,
        *messages: bytes | str,
        turn_id: str | None = None,
        sequence: int = 0,
        generation: int = 0,
    ) -> None:
        if not self._clients:
            return
        sending = asyncio.gather(*(
            self._send_client(sender, client, messages, turn_id, sequence, generation)
            for sender, client in tuple(self._clients.items())
        ))
        try:
            await asyncio.shield(sending)
        except asyncio.CancelledError:
            await sending
            raise

    async def _send_client(
        self, sender: Sender, client: _Client, messages: tuple[bytes | str, ...],
        turn_id: str | None, sequence: int, generation: int,
    ) -> None:
        if self._clients.get(sender) is not client or (turn_id is not None and generation != self._generation):
            return
        frame = None
        if turn_id is not None:
            frame = _Frame(turn_id)
            client.frames[sequence] = frame
            if len(client.frames) > _MAX_FRAME_HISTORY:
                client.frames.popitem(last=False)

        async def send() -> None:
            for message in messages:
                await sender(message)

        try:
            await asyncio.wait_for(send(), timeout=_SEND_TIMEOUT_S)
        except (OSError, RuntimeError, asyncio.TimeoutError, asyncio.CancelledError) as error:
            if self._clients.get(sender) is client:
                self.detach(sender)
                if client.disconnect is not None:
                    client.disconnect()
            if isinstance(error, asyncio.CancelledError):
                raise
            return
        if frame is not None and generation == self._generation and self._clients.get(sender) is client:
            frame.sent = True
            self._publish_frame(frame)

    def acknowledge(self, sender: Sender, payload: dict) -> bool:
        client = self._clients.get(sender)
        generation = payload.get("generation")
        sequence = payload.get("seq")
        event = payload.get("type")
        if (client is None or type(generation) is not int or generation != self._generation
                or type(sequence) is not int or event not in ("pcm_received", "pcm_consumed")):
            return False
        frame = client.frames.get(sequence)
        if frame is None or frame.turn_id != payload.get("turn_id"):
            return False
        if event == "pcm_received" and not frame.received:
            frame.received = True
        elif event == "pcm_consumed" and frame.received and not frame.consumed:
            frame.consumed = True
        else:
            return False
        if frame.sent:
            self._publish_frame(frame)
        if frame.consumed:
            client.frames.pop(sequence, None)
        return True

    def _publish_frame(self, frame: _Frame) -> None:
        phases = self._turn_phases.setdefault(frame.turn_id, set())
        self._turn_phases.move_to_end(frame.turn_id)
        if len(self._turn_phases) > _MAX_TURN_HISTORY:
            self._turn_phases.popitem(last=False)
        for phase, reached in (("sent", frame.sent), ("received", frame.received), ("client_consumed", frame.consumed)):
            if reached and phase not in phases:
                phases.add(phase)
                if self._on_delivery is not None:
                    self._on_delivery(frame.turn_id, phase, time.perf_counter())
                if phase == "client_consumed":
                    self._notify_playback_start(frame.turn_id)

    async def flush(self) -> None:
        self._generation += 1
        message = json.dumps({"type": "flush", "generation": self._generation})
        self._flushed.set()
        self._flushed = asyncio.Event()
        self._buffer_until = 0.0
        self._turn_phases.clear()
        for client in self._clients.values():
            client.frames.clear()
        async with self._send_lock:
            await self._send_ordered(message)

    async def close(self) -> None:
        self._flushed.set()
        self._clients.clear()
        self._turn_phases.clear()
