from __future__ import annotations

import asyncio
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from pathlib import Path
from typing import Callable

import numpy as np

from voxkin.audio.resample import resample_pcm


class AudioSink(ABC):
    sample_rate: int = 32000

    def __init__(self) -> None:
        self._on_playback_start: Callable[[str, float], None] | None = None

    def set_playback_start_callback(self, callback: Callable[[str, float], None]) -> None:
        self._on_playback_start = callback

    def _notify_playback_start(self, turn_id: str) -> None:
        if self._on_playback_start is not None:
            self._on_playback_start(turn_id, time.perf_counter())

    def is_playing(self) -> bool:
        return False

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def play(self, turn_id: str, pcm: np.ndarray) -> None: ...

    async def play_at_output_rate(self, turn_id: str, pcm: np.ndarray) -> None:
        await self.play(turn_id, pcm)

    @abstractmethod
    async def flush(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    def describe(self) -> dict: ...


class SpeakerUnavailable(RuntimeError):
    pass


class SpeakerSink(AudioSink):
    """通过 PortAudio 直接播放，端到端延迟最低。"""

    def __init__(self, sample_rate: int = 48000, device: str = "", volume: float = 1.0) -> None:
        super().__init__()
        self.sample_rate = sample_rate
        self.device = device
        self.volume = volume
        self._queue: deque[tuple[str, np.ndarray]] = deque()
        self._thread: threading.Thread | None = None
        self._started_turns: set[str] = set()
        self._error: Exception | None = None
        self._closed = False
        self._writing = False
        self._ready_to_write = threading.Condition()
        self._write_counts = {"first_writes": 0, "first_underflows": 0, "continuing_writes": 0, "continuing_underflows": 0}

    def write_counts(self) -> dict[str, int]:
        with self._ready_to_write:
            return self._write_counts.copy()

    def describe(self) -> dict:
        return {"output": "speaker", "sample_rate": self.sample_rate, "device": self.device or "default"}

    def is_playing(self) -> bool:
        with self._ready_to_write:
            return self._writing or bool(self._queue)

    async def start(self) -> None:
        import sounddevice as sd

        if self._thread is not None:
            return
        device_index = None
        if self.device:
            try:
                devices = sd.query_devices()
            except Exception as error:
                raise SpeakerUnavailable(str(error)) from error
            device_index = next((index for index, device in enumerate(devices)
                                 if device["max_output_channels"] > 0 and self.device in device["name"]), None)
            if device_index is None:
                raise SpeakerUnavailable(f"找不到音频输出设备: {self.device}")
        with self._ready_to_write:
            self._closed = False
            self._error = None
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        self._thread = threading.Thread(
            target=self._run, args=(device_index, loop, ready), name="voxkin-speaker", daemon=True,
        )
        self._thread.start()
        try:
            if error := await asyncio.shield(ready):
                raise SpeakerUnavailable(str(error)) from error
        except (SpeakerUnavailable, asyncio.CancelledError):
            await self.close()
            raise

    def _run(self, device_index: int | None, loop: asyncio.AbstractEventLoop, ready: asyncio.Future) -> None:
        import sounddevice as sd

        stream = None
        try:
            stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=1024,
                device=device_index,
            )
            stream.start()
        except Exception as error:
            with self._ready_to_write:
                self._error = error
            try:
                if stream is not None:
                    stream.close()
            finally:
                loop.call_soon_threadsafe(ready.set_result, error)
            return
        loop.call_soon_threadsafe(ready.set_result, None)
        try:
            while True:
                with self._ready_to_write:
                    self._ready_to_write.wait_for(lambda: self._closed or self._queue)
                    if self._closed:
                        break
                    turn_id, pcm = self._queue.popleft()
                    self._writing = True
                first_write = turn_id not in self._started_turns
                if first_write:
                    self._started_turns.add(turn_id)
                    self._notify_playback_start(turn_id)
                if self.volume != 1.0:
                    pcm = (pcm.astype(np.float32) * self.volume).clip(-32768, 32767).astype(np.int16)
                underflow = None
                try:
                    underflow = stream.write(pcm)
                finally:
                    with self._ready_to_write:
                        if underflow is not None:
                            prefix = "first" if first_write else "continuing"
                            self._write_counts[prefix + "_writes"] += 1
                            self._write_counts[prefix + "_underflows"] += int(underflow)
                        self._writing = False
        except Exception as error:
            with self._ready_to_write:
                self._error = error
                self._writing = False
                self._queue.clear()
        finally:
            try:
                stream.stop()
            finally:
                stream.close()

    async def play(self, turn_id: str, pcm: np.ndarray) -> None:
        # 兼容直接传入 32 kHz PCM 的调用方。
        await self.play_at_output_rate(turn_id, resample_pcm(pcm, 32000, self.sample_rate))

    async def play_at_output_rate(self, turn_id: str, pcm: np.ndarray) -> None:
        with self._ready_to_write:
            if self._closed:
                raise RuntimeError("扬声器已关闭")
            if self._error is not None:
                raise RuntimeError("扬声器无法播放音频") from self._error
            self._queue.append((turn_id, pcm))
            self._ready_to_write.notify()

    async def flush(self) -> None:
        with self._ready_to_write:
            self._queue.clear()

    async def close(self) -> None:
        with self._ready_to_write:
            self._closed = True
            self._queue.clear()
            self._ready_to_write.notify_all()
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, 5)
            if self._thread is thread and not thread.is_alive():
                self._thread = None
                self._started_turns.clear()


class WavDirSink(AudioSink):
    """把每轮语音写为 WAV 文件，用于没有声卡时的基准测试与人工试听。"""

    def __init__(self, directory: Path, sample_rate: int = 32000) -> None:
        super().__init__()
        self.directory = Path(directory)
        self.sample_rate = sample_rate
        self._sequence: dict[str, int] = {}

    def describe(self) -> dict:
        return {"output": "wav_dir", "directory": str(self.directory), "sample_rate": self.sample_rate}

    async def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)

    async def play(self, turn_id: str, pcm: np.ndarray) -> None:
        if turn_id not in self._sequence:
            self._sequence[turn_id] = 0
            self._notify_playback_start(turn_id)
        self._sequence[turn_id] += 1
        import wave

        path = self.directory / f"{turn_id}_{self._sequence[turn_id]:03d}.wav"
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(self.sample_rate)
            handle.writeframes(pcm.tobytes())

    async def flush(self) -> None:
        return None

    async def close(self) -> None:
        return None


class MinecraftFileSink(AudioSink):
    """把语音写成交接给现有 Minecraft 音频 Mod 的 WAV 分段。

    现有 Mod 通过监听目录内的 .wav 新建事件播放音频，同一时间到达的文件会互相重叠，
    因此这里按照音频时长节流写入，保证分段顺序。
    """

    def __init__(self, directory: Path, sample_rate: int = 32000, lead_s: float = 0.05) -> None:
        super().__init__()
        self.directory = Path(directory)
        self.sample_rate = sample_rate
        self.lead_s = lead_s
        self._next_allowed = 0.0
        self._counter = 0
        self._flushed = asyncio.Event()
        self._play_lock = asyncio.Lock()

    def describe(self) -> dict:
        return {
            "output": "minecraft_file",
            "directory": str(self.directory),
            "sample_rate": self.sample_rate,
        }

    async def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)

    async def play(self, turn_id: str, pcm: np.ndarray) -> None:
        import wave

        flushed = self._flushed
        async with self._play_lock:
            if flushed.is_set():
                return
            wait = self._next_allowed - time.perf_counter()
            if wait > 0:
                try:
                    await asyncio.wait_for(flushed.wait(), wait)
                except asyncio.TimeoutError:
                    pass
                if flushed.is_set():
                    return
            self._counter += 1
            path = self.directory / f"voxkin_{int(time.time() * 1000)}_{self._counter:04d}.wav"
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(self.sample_rate)
                handle.writeframes(pcm.tobytes())
            duration = pcm.size / self.sample_rate
            self._next_allowed = time.perf_counter() + duration - self.lead_s
            self._notify_playback_start(turn_id)

    async def flush(self) -> None:
        self._flushed.set()
        self._flushed = asyncio.Event()
        self._next_allowed = 0.0

    async def close(self) -> None:
        await self.flush()


def build_sink(choice: str, **kwargs) -> AudioSink:
    if choice == "speaker":
        return SpeakerSink(
            sample_rate=kwargs.get("sample_rate", 48000),
            device=kwargs.get("device", ""),
            volume=kwargs.get("volume", 1.0),
        )
    if choice == "wav_dir":
        return WavDirSink(Path(kwargs["directory"]))
    if choice == "minecraft_file":
        return MinecraftFileSink(Path(kwargs["directory"]), lead_s=kwargs.get("lead_s", 0.05))
    if choice == "websocket":
        from voxkin.audio.websocket import WebSocketAudioSink

        return WebSocketAudioSink(sample_rate=kwargs.get("sample_rate", 32000))
    raise ValueError(f"未知的音频输出方式: {choice}")
