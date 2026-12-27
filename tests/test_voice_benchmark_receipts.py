import asyncio
import hashlib
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tools.bench_voice import AuditedSpeaker, disconnect, drain
from voxkin.audio.wav import pcm16_to_wav_bytes
from voxkin.config import VoxkinConfig


@pytest.fixture
def output_stream(monkeypatch):
    stream = Mock()
    stream.write.return_value = False
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Mock(return_value=stream)))
    return stream


async def test_audited_speaker_records_legacy_play_at_the_physical_rate(output_stream):
    speaker = AuditedSpeaker(sample_rate=48000, volume=1.0)
    pcm = np.array([100, 200, 500, 1000], dtype=np.int16)
    await speaker.start()
    try:
        await speaker.play("legacy", pcm)
        await asyncio.wait_for(speaker.first_write.wait(), 2)
        await drain(speaker, 2)
        receipt = speaker.receipt("legacy")
        written = output_stream.write.call_args.args[0]
        assert receipt["sample_rate"] == 48000
        assert receipt["samples"] == written.size == 6
        assert receipt["pcm_sha256"] == hashlib.sha256(written.astype("<i2").tobytes()).hexdigest()
        assert receipt["last_queue_at"] <= receipt["first_write_at"]
    finally:
        await speaker.close()
    with pytest.raises(RuntimeError):
        await speaker.play("rejected", pcm)
    assert speaker.receipt("rejected") == {}


@pytest.mark.parametrize("alter_pcm", [False, True])
@pytest.mark.parametrize(("source_rate", "output_rate", "sample_counts"), [
    (32000, 48000, [6, 10]),
    (24000, 32000, [5, 9]),
    (32000, 32000, [4, 7]),
])
async def test_disconnect_compares_exact_upstream_pcm_at_output_rate(
    output_stream, alter_pcm, tmp_path, source_rate, output_rate, sample_counts,
):
    samples = [
        np.array([150, -200, 300, -400, 550, 670, 810, -930], dtype="<i2"),
        np.array([880, -1280, 1330, 1470, -1560, 1710, 1990], dtype="<i2"),
    ]
    responses = iter(samples)

    async def speech(request):
        await request.json()
        packet = pcm16_to_wav_bytes(next(responses).tobytes(), source_rate)
        output = web.StreamResponse(headers={"Content-Type": "audio/wav"})
        await output.prepare(request)
        await output.write(packet[:45])
        await asyncio.sleep(0.005)
        await output.write(packet[45:])
        return output

    class TestSpeaker(AuditedSpeaker):
        async def play_at_output_rate(self, turn_id, pcm):
            if alter_pcm:
                pcm = pcm.copy()
                pcm[0] += 1
            await super().play_at_output_rate(turn_id, pcm)

    async def schema(_request):
        return web.json_response({})

    app = web.Application()
    app.router.add_get("/openapi.json", schema)
    app.router.add_post("/tts", speech)
    async with TestServer(app) as server:
        cfg = VoxkinConfig()
        cfg.tts.engine = "gpt_sovits"
        reference = tmp_path / "reference.wav"
        reference.write_bytes(pcm16_to_wav_bytes(samples[0].tobytes(), source_rate))
        cfg.tts.reference_audio = str(reference)
        cfg.tts.base_url = str(server.make_url("/")).rstrip("/")
        cfg.interaction.vkil_enabled = True
        sink = TestSpeaker(output_rate, volume=1.0)
        args = SimpleNamespace(cut_bytes=8, timeout=2)
        report = await disconnect(args, cfg, sink)

    assert report["passed"] is (not alter_pcm)
    assert [row["pcm_rate"] for row in report["requests"]] == [source_rate, source_rate]
    assert [row["pcm_bytes"] for row in report["requests"]] == [8, 14]
    assert [row["output_pcm_rate"] for row in report["requests"]] == [output_rate, output_rate]
    assert [row["output_pcm_samples"] for row in report["requests"]] == sample_counts
    assert report["requests"][0]["pcm_sha256"] == hashlib.sha256(samples[0][:4].tobytes()).hexdigest()
    assert report["requests"][1]["pcm_sha256"] == hashlib.sha256(samples[1].tobytes()).hexdigest()
    for expected, receipt in zip(report["requests"], report["playback"]):
        assert receipt["sample_rate"] == output_rate
        assert receipt["samples"] == expected["output_pcm_samples"]
        assert (receipt["pcm_sha256"] == expected["output_pcm_sha256"]) is (not alter_pcm)
        assert receipt["first_write_at"] is not None
