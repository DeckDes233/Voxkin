import asyncio
import struct
from contextlib import asynccontextmanager

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from voxkin.config import TTSConfig
from voxkin.tts.base import TTSError
from voxkin.tts.gpt_sovits import GPTSoVITSClient, parse_wav_header


def chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


def riff(chunks):
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks


FMT = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 22050, 44100, 2, 16))
SAMPLES = struct.pack("<hhh", 1, -2, 3)
FIXED = riff(FMT + chunk(b"data", SAMPLES))
OPEN = riff(FMT + chunk(b"data", b""))


@asynccontextmanager
async def engine_using(handler):
    app = web.Application()
    app.router.add_post("/tts", handler)
    async with TestServer(app) as server:
        client = GPTSoVITSClient(TTSConfig(base_url=str(server.make_url("/"))))
        try:
            yield client
        finally:
            await client.close()


@pytest.mark.parametrize("parallel_infer", [None, False, True])
async def test_only_explicit_inference_mode_is_sent_to_speech_service(parallel_infer):
    requests = []

    async def speech(request):
        requests.append(await request.json())
        return web.Response(body=FIXED)

    async with engine_using(speech) as engine:
        engine.config.parallel_infer = parallel_infer
        assert b"".join([part.tobytes() async for part in engine.synthesize("短音频")]) == SAMPLES

    assert len(requests) == 1
    assert requests[0]["streaming_mode"] is True
    if parallel_infer is None:
        assert "parallel_infer" not in requests[0]
    else:
        assert requests[0]["parallel_infer"] is parallel_infer


@pytest.mark.parametrize("mode", ["finite", "zero", "sentinel", "extra_chunks"])
async def test_first_complete_sample_available_before_tail_and_no_metadata_audio(mode):
    packet = FIXED
    offset = 44
    if mode == "zero":
        packet = OPEN + SAMPLES
    elif mode == "sentinel":
        packet = b"RIFF" + b"\xff" * 4 + OPEN[8:40] + b"\xff" * 4 + SAMPLES
    elif mode == "extra_chunks":
        extra = chunk(b"JUNK", b"odd") + FMT + chunk(b"LIST", b"hello")
        packet = riff(extra + chunk(b"data", SAMPLES) + chunk(b"JUNK", b"tail"))
        offset = 12 + len(extra) + 8
    assert parse_wav_header(packet) == (22050, offset)
    accept_tail = asyncio.Event()

    async def speech(request):
        response = web.StreamResponse()
        await response.prepare(request)
        for i in range(offset + 3):
            await response.write(packet[i:i + 1])
            await asyncio.sleep(0)
        await accept_tail.wait()
        await response.write(packet[offset + 3:])
        return response

    async with engine_using(speech) as engine:
        stream = engine.synthesize("短音频")
        try:
            first = await asyncio.wait_for(anext(stream), 2)
            assert first.tolist() == [1]
            assert engine.sample_rate == 22050
        finally:
            accept_tail.set()
        assert first.tobytes() + b"".join([part.tobytes() async for part in stream]) == SAMPLES


@pytest.mark.parametrize(("packet", "played", "error"), [
    (FIXED[:10], b"", "WAV 头不完整"),
    (FIXED[:33], b"", "WAV 头不完整"),
    (FIXED[:43], b"", "WAV 头不完整"),
    (OPEN, b"", "没有 PCM 采样"),
    (OPEN + SAMPLES[:3], SAMPLES[:2], "半个"),
    (FIXED[:-2], SAMPLES[:-2], "data 块不完整"),
    (FIXED[:-1], SAMPLES[:-2], "半个"),
    (riff(FMT + chunk(b"data", SAMPLES) + chunk(b"JUNK", b"tail"))[:-4], SAMPLES, "RIFF 声明"),
    (riff(chunk(b"data", SAMPLES)), b"", "缺少有效的 fmt"),
    (riff(FMT + chunk(b"data", b"") + chunk(b"JUNK", b"tail")), b"", "data 块为空"),
    (b"RIFF" + b"\xff" * 4 + b"WAVEJUNK" + struct.pack("<I", 1024 * 1024), b"", "长度限制"),
    (FIXED[:20] + b"\x03\x00" + FIXED[22:], b"", "PCM WAV"),
])
async def test_clean_http_eof_or_invalid_header_fails_and_next_request_recovers(packet, played, error):
    requests = []

    async def speech(request):
        text = (await request.json())["text"]
        requests.append(text)
        return web.Response(body=packet if text == "首轮" else FIXED)

    async with engine_using(speech) as engine:
        output = bytearray()
        with pytest.raises(TTSError, match=error):
            async for samples in engine.synthesize("首轮"):
                output.extend(samples.tobytes())
        assert output == played
        recovered = [part.tobytes() async for part in engine.synthesize("次轮")]
        assert b"".join(recovered) == SAMPLES
        assert requests == ["首轮", "次轮"]


def test_extensible_pcm_requires_pcm_subformat():
    fmt = struct.pack("<HHIIHHHHI", 0xfffe, 1, 32000, 64000, 2, 16, 22, 16, 4)
    guid = bytes.fromhex("0100000000001000800000aa00389b71")
    wav = riff(chunk(b"fmt ", fmt + guid) + chunk(b"data", SAMPLES))
    assert parse_wav_header(wav) == (32000, 68)
    with pytest.raises(TTSError, match="PCM WAV"):
        parse_wav_header(wav.replace(guid, b"\x03" + guid[1:]))
