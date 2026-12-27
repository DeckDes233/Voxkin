from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import numpy as np

from voxkin.config import TTSConfig
from voxkin.tts.base import TTSError


_MAX_HEADER_BYTES = 64 * 1024
_PCM_SUBFORMAT = bytes.fromhex("0100000000001000800000aa00389b71")


class _WavHeaderParser:
    def __init__(self) -> None:
        self.offset = 0
        self.needed = 12
        self.sample_rate = 0
        self.riff_end: int | None = None
        self.data_size: int | None = None

    def parse(self, buf: bytes | bytearray) -> bool:
        if len(buf) < self.needed:
            return False
        if self.offset == 0:
            if buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
                raise TTSError("GPT-SoVITS 返回的数据不是 WAV 流")
            riff_size = struct.unpack_from("<I", buf, 4)[0]
            if riff_size not in (0, 0xffffffff):
                self.riff_end = riff_size + 8
            self.offset = 12
        while True:
            start = self.offset + 8
            self._require(start)
            if len(buf) < start:
                return False
            tag, size = struct.unpack_from("<4sI", buf, self.offset)
            if tag == b"data":
                if not self.sample_rate:
                    raise TTSError("WAV 在 data 块之前缺少有效的 fmt 块")
                # api_v2 在开始合成时写入空 WAV 头，随后直接发送未知长度的 PCM。
                if size == 0 and self.riff_end not in (None, start):
                    raise TTSError("WAV 的 data 块为空")
                if size not in (0, 0xffffffff):
                    if self.riff_end is not None and start + size > self.riff_end:
                        raise TTSError("WAV 的 data 块超过 RIFF 声明的长度")
                    self.data_size = size
                self.offset = start
                return True
            end = start + size + size % 2
            self._require(end)
            if len(buf) < end:
                return False
            if tag == b"fmt ":
                if size < 16:
                    raise TTSError("WAV 的 fmt 块不完整")
                fmt, channels, rate, _, align, bits = struct.unpack_from("<HHIIHH", buf, start)
                if fmt == 0xfffe and size >= 40:
                    ext_size, valid_bits = struct.unpack_from("<HH", buf, start + 16)
                    if 22 <= ext_size <= size - 18 and valid_bits in (0, 16):
                        if buf[start + 24:start + 40] == _PCM_SUBFORMAT:
                            fmt = 1
                if fmt != 1 or channels != 1 or bits != 16 or align != 2 or not rate:
                    raise TTSError("仅支持单声道 16 位 PCM WAV 音频")
                self.sample_rate = rate
            self.offset = end

    def _require(self, size: int) -> None:
        if size > _MAX_HEADER_BYTES or (self.riff_end is not None and size > self.riff_end):
            raise TTSError("WAV 头超过长度限制或 RIFF 声明的范围")
        self.needed = size


def parse_wav_header(header: bytes) -> tuple[int, int]:
    """返回 (采样率, 数据起点)。"""
    info = _WavHeaderParser()
    if not info.parse(header):
        raise TTSError("WAV 头不完整")
    return info.sample_rate, info.offset


@dataclass(frozen=True, slots=True)
class WavHeader:
    raw: bytes
    sample_rate: int
    data_size: int | None
    riff_end: int | None


async def read_wav_header(stream: aiohttp.StreamReader) -> WavHeader:
    info = _WavHeaderParser()
    buf = bytearray()
    while not info.parse(buf):
        try:
            buf.extend(await stream.readexactly(info.needed - len(buf)))
        except asyncio.IncompleteReadError as error:
            raise TTSError("WAV 头不完整") from error
    return WavHeader(bytes(buf), info.sample_rate, info.data_size, info.riff_end)


async def _read_pcm(
    stream: aiohttp.StreamReader, info: WavHeader, *, require_http_eof: bool = False,
) -> AsyncIterator[np.ndarray]:
    pending = b""
    pcm_bytes = 0
    received = len(info.raw)
    async for chunk in stream.iter_any():
        received += len(chunk)
        if info.data_size is not None:
            chunk = chunk[:info.data_size - pcm_bytes]
        if chunk:
            pcm_bytes += len(chunk)
            data = pending + chunk
            end = len(data) - len(data) % 2
            pending = data[end:]
            if end:
                yield np.frombuffer(data[:end], dtype="<i2")
        if (not require_http_eof and info.data_size is not None and info.riff_end is not None
                and received >= info.riff_end):
            break
    if pending:
        raise TTSError("WAV 结尾缺少半个 16 位采样")
    if info.data_size is not None and pcm_bytes < info.data_size:
        raise TTSError(f"WAV 的 data 块不完整，收到 {pcm_bytes}/{info.data_size} 字节")
    if not pcm_bytes:
        raise TTSError("WAV 响应没有 PCM 采样")
    if info.riff_end is not None and received < info.riff_end:
        raise TTSError("WAV 响应未达到 RIFF 声明的长度")


class GPTSoVITSClient:
    """对接 GPT-SoVITS api_v2 的流式语音客户端，复用现有音色权重与参考音频。"""

    capability = {
        "streaming_audio": True,
        "streaming_text": False,
        "word_timestamps": False,
        "emotion_control": False,
        "prosody_fields": ["speed"],
        "preconnect": True,
    }

    def __init__(self, config: TTSConfig) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self.sample_rate = config.sample_rate
        self._session: aiohttp.ClientSession | None = None
        self._response: aiohttp.ClientResponse | None = None
        self._lock = asyncio.Lock()
        self.last_first_chunk_seconds: float | None = None

    def describe(self) -> dict[str, Any]:
        return {
            "engine": "gpt_sovits",
            "character": self.config.character,
            "base_url": self.base_url,
            "reference_audio": self.config.reference_audio,
            "text_lang": self.config.text_lang,
            "prompt_lang": self.config.prompt_lang,
            "sample_rate": self.sample_rate,
            "capability": self.capability,
            "loaded": self._session is not None and not self._session.closed,
            "adapter_ready": self._session is not None and not self._session.closed,
        }

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=self.config.timeout_s)
            self._session = aiohttp.ClientSession(
                timeout=timeout, connector=aiohttp.TCPConnector(keepalive_timeout=30)
            )
        return self._session

    async def initialize(self) -> None:
        reference = Path(self.config.reference_audio)
        if not reference.exists():
            raise TTSError(f"参考音频不存在: {reference}")
        try:
            try:
                await self.preconnect()
            except aiohttp.ClientConnectorError as error:
                raise TTSError(
                    f"无法连接 GPT-SoVITS 服务 {self.base_url}，请先启动 api_v2.py"
                ) from error
        except (Exception, asyncio.CancelledError):
            await self.close()
            raise

    async def preconnect(self) -> None:
        session = self._get_session()
        async with session.get(self.base_url + "/openapi.json") as response:
            if response.status != 200:
                raise TTSError(f"GPT-SoVITS 服务不可用: HTTP {response.status}")
            await response.read()

    def _payload(self, text: str, speed: float = 1.0) -> dict[str, Any]:
        payload = {
            "text": text,
            "text_lang": self.config.text_lang,
            "ref_audio_path": str(Path(self.config.reference_audio).resolve()),
            "prompt_text": self.config.reference_text,
            "prompt_lang": self.config.prompt_lang,
            "text_split_method": "cut5",
            "batch_size": 1,
            "speed_factor": speed,
            "media_type": "wav",
            "streaming_mode": True,
        }
        if self.config.parallel_infer is not None:
            payload["parallel_infer"] = self.config.parallel_infer
        return payload

    def synthesize(self, text: str) -> AsyncIterator[np.ndarray]:
        return self.synthesize_with_prosody(text, speed=1.0)

    async def synthesize_with_prosody(self, text: str, *, speed: float) -> AsyncIterator[np.ndarray]:
        async with self._lock:
            session = self._get_session()
            async with session.post(self.base_url + "/tts", json=self._payload(text, speed)) as response:
                self._response = response
                try:
                    if response.status != 200:
                        body = await response.text()
                        raise TTSError(f"GPT-SoVITS 合成失败: HTTP {response.status} {body[:300]}")
                    info = await read_wav_header(response.content)
                    self.sample_rate = info.sample_rate
                    # HTTP 明确声明长度时，保留 aiohttp 对响应体截断的检查。
                    async for samples in _read_pcm(
                        response.content, info, require_http_eof=response.content_length is not None,
                    ):
                        yield samples
                finally:
                    self._response = None

    async def stop(self) -> None:
        if self._response is not None and not self._response.closed:
            self._response.close()

    async def close(self) -> None:
        await self.stop()
        if self._session is not None and not self._session.closed:
            await self._session.close()
