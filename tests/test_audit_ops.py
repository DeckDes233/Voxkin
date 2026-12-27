import argparse
import asyncio
import json
import socket
import sqlite3
import struct
from contextlib import closing
from types import SimpleNamespace

import pytest

from scripts import report_runtime_trials, run_stage
from voxkin import __main__ as cli
from voxkin import runtime as runtime_module
from voxkin import tts as tts_module
from voxkin.services import ServiceError, ServiceSpec, ServiceSupervisor


def service_supervisor(tmp_path, *names):
    supervisor = ServiceSupervisor(tmp_path)
    for name in names:
        supervisor.register(ServiceSpec(name, ["engine"], str(tmp_path)))
    return supervisor


async def test_concurrent_service_start_launches_once(tmp_path, monkeypatch):
    supervisor = service_supervisor(tmp_path, "tts")
    creating, release = asyncio.Event(), asyncio.Event()
    launches = []

    async def launch(*args, **kwargs):
        launches.append(args)
        creating.set()
        await release.wait()
        return SimpleNamespace(pid=len(launches), returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    first = asyncio.create_task(supervisor.start("tts"))
    await creating.wait()
    second = asyncio.create_task(supervisor.start("tts"))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert len(launches) == 1
    assert results[0]["pid"] == 1
    assert isinstance(results[1], ServiceError)


async def test_service_status_reports_unexpected_process_exit(tmp_path):
    supervisor = service_supervisor(tmp_path, "tts")
    supervisor.get("tts").process = SimpleNamespace(pid=15, returncode=7)
    status = (await supervisor.status())["tts"]
    assert status["running"] is False
    assert status["last_return_code"] == 7


async def test_service_close_visits_other_engines_after_stop_failure(tmp_path, monkeypatch):
    supervisor = service_supervisor(tmp_path, "tts", "worker")
    for name in supervisor.names():
        supervisor.get(name).process = SimpleNamespace(returncode=None)
    visited = []

    async def stop(name):
        visited.append(name)
        if name == "tts":
            raise OSError("stop failed")

    monkeypatch.setattr(supervisor, "stop", stop)
    with pytest.raises(OSError, match="stop failed"):
        await supervisor.close()
    assert visited == ["tts", "worker"]


async def test_service_missing_executable_is_a_service_error(tmp_path, monkeypatch):
    supervisor = service_supervisor(tmp_path, "tts")

    async def launch(*args, **kwargs):
        raise FileNotFoundError("missing executable")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(ServiceError, match="tts"):
        await supervisor.start("tts")


async def test_serve_closes_runtime_and_runner_when_bind_fails(monkeypatch):
    from aiohttp import web

    calls = []

    class Runtime:
        @classmethod
        async def create(cls, config):
            return cls()

        async def start(self):
            calls.append("started")

        async def close(self):
            calls.append("runtime closed")

    class Runner:
        def __init__(self, app):
            pass

        async def setup(self):
            pass

        async def cleanup(self):
            calls.append("runner closed")

    class Site:
        def __init__(self, runner, host, port):
            pass

        async def start(self):
            raise OSError("already in use")

    monkeypatch.setattr(runtime_module, "Runtime", Runtime)
    monkeypatch.setattr(cli, "StudioServer", lambda *a, **kw: SimpleNamespace(build=lambda: None))
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(web, "AppRunner", Runner)
    monkeypatch.setattr(web, "TCPSite", Site)
    config = SimpleNamespace(server=SimpleNamespace(host="127.0.0.1", port=8765))
    with pytest.raises(OSError, match="already in use"):
        await cli.run_serve(config)
    assert calls == ["started", "runtime closed", "runner closed"]


async def test_tts_cli_closes_engine_after_synthesis_failure(tmp_path, monkeypatch):
    class Engine:
        closed = False

        async def initialize(self):
            pass

        async def synthesize(self, text):
            yield b""
            raise RuntimeError("synthesis failed")

        async def close(self):
            self.closed = True

    engine = Engine()
    monkeypatch.setattr(tts_module, "build_tts", lambda cfg: engine)
    with pytest.raises(RuntimeError, match="synthesis failed"):
        await cli.run_tts(SimpleNamespace(tts=None), "text", tmp_path / "out.wav")
    assert engine.closed


async def test_timed_mic_cli_cleans_up_after_microphone_failure(monkeypatch):
    class Runtime:
        closed = False
        pipeline = stt = None
        hub = SimpleNamespace(publish=None)

        async def start(self):
            pass

        async def close(self):
            self.closed = True

    class VoiceLoop:
        def __init__(self, **kwargs):
            pass

        async def run(self, **kwargs):
            raise RuntimeError("microphone failed")

        def stop(self):
            pass

    runtime = Runtime()

    async def create(config):
        return runtime

    monkeypatch.setattr(runtime_module.Runtime, "create", create)
    monkeypatch.setattr(cli, "VoiceLoop", VoiceLoop)
    monkeypatch.setattr(cli, "Microphone", lambda **kwargs: None)
    monkeypatch.setattr(cli.VadSegmenter, "from_config", lambda config: None)
    config = SimpleNamespace(stt=SimpleNamespace(sample_rate=16000, input_device=None,
                                                  input_gain=1, playback_cooldown_s=0))
    with pytest.raises(RuntimeError, match="microphone failed"):
        await cli.run_mic(config, 0.001, False, None, None, False)
    assert runtime.closed


def test_doctor_prints_the_requested_config_path(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "explicit.yaml"
    config = SimpleNamespace(
        llm=SimpleNamespace(base_url="local", model="model", resolve_api_key=lambda: ""),
        tts=SimpleNamespace(model_dir=str(tmp_path), reference_audio="missing"),
        audio=SimpleNamespace(output="wav_dir"),
    )
    monkeypatch.setattr(cli.Microphone, "list_devices", lambda: [])
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["--config", str(config_path), "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["config_path"] == str(config_path)


def test_stage_poll_recovers_after_temporary_status_failure(monkeypatch):
    calls = 0

    def status(url, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("temporary connection reset")
        return {"running": False, "result": {"ok": True}}

    args = argparse.Namespace(studio="http://localhost", poll_interval_s=0)
    monkeypatch.setattr(run_stage, "http_json", status)
    result, _, last = run_stage.wait_for_stage_result(args, "S0", 1)
    assert calls == 2
    assert result["ok"] and last["result"]["ok"]


def test_isolated_stop_waits_for_paper_after_game_port_closes(tmp_path, monkeypatch):
    waits = []
    process = SimpleNamespace(poll=lambda: None, wait=lambda timeout: waits.append(timeout))
    args = argparse.Namespace(isolated_mode=True, server_dir=tmp_path / "work/mc/isolated",
                              _isolated_server_process=process, host="127.0.0.1", port=25666,
                              rcon_port=25676, rcon_password="mock-only", server_timeout=5)
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    ports = iter([True, False])
    monkeypatch.setattr(run_stage, "port_open", lambda *args: next(ports))
    monkeypatch.setattr(run_stage, "rcon", lambda *args: "stopping")
    run_stage.stop_server(args)
    assert len(waits) == 1 and 0 < waits[0] <= args.server_timeout


def test_stage_summary_even_sample_p50_is_the_median(tmp_path, monkeypatch):
    output = tmp_path / "report.json"
    args = argparse.Namespace(isolate_from=None, isolate_target=None, runs=2, stage="S0",
                              difficulty="normal", node="not-used", node_args=[],
                              bridge_restarts=0, output=output)
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "ensure_studio", lambda args: None)
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda args: None)
    monkeypatch.setattr(run_stage, "node_version", lambda node: None)
    monkeypatch.setattr(run_stage, "run_once", lambda args, index: {"ok": True, "duration_s": 2 * index})
    assert run_stage.run_configured_stages(args) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["p50_s"] == 3


def test_stage_mutating_http_request_is_not_replayed_after_lost_reply(monkeypatch):
    attempts = []

    def send(request, **kwargs):
        attempts.append(request)
        raise TimeoutError("response lost")

    monkeypatch.setattr(run_stage.urllib.request, "urlopen", send)
    monkeypatch.setattr(run_stage.time, "sleep", lambda seconds: None)
    with pytest.raises(TimeoutError):
        run_stage.http_json("http://localhost/api/run/start", {"stage": "S2"})
    assert len(attempts) == 1


def test_rcon_reads_a_tcp_header_split_across_packets(monkeypatch):
    def packet(request_id, kind, body):
        data = struct.pack("<ii", request_id, kind) + body + b"\0\0"
        return struct.pack("<i", len(data)) + data

    auth, reply = packet(1, 2, b""), packet(2, 0, b"stopped")
    fragments = [bytearray(auth), bytearray(reply[:1]), bytearray(reply[1:4]), bytearray(reply[4:])]

    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def sendall(self, data):
            pass

        def recv(self, size):
            if not fragments:
                return b""
            fragment = fragments[0]
            chunk = bytes(fragment[:size])
            del fragment[:size]
            if not fragment:
                fragments.pop(0)
            return chunk

    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: Sock())
    assert run_stage.rcon("127.0.0.1", 25676, "mock-only", "stop") == "stopped"


def test_legacy_trial_receipts_end_at_the_sampled_stage_result(tmp_path):
    (tmp_path / "launch.json").write_text('{"started_at":"1970-01-01T00:01:40+00:00"}', encoding="utf-8")
    database = tmp_path / "core/data/tasks.db"
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("create table events(id integer primary key, task_id int, created_at real, kind text, payload text)")
        for event, timestamp, action in [("started", 110, "first"), ("finished", 116, "first"), ("started", 122, "later")]:
            connection.execute("insert into events(task_id, created_at, kind, payload) values(?,?,?,?)",
                               (4, timestamp, "goal_action_" + event, json.dumps({"action_id": action})))
        connection.commit()
    report = tmp_path / "result.json"
    entries = [{"event": "stage_result", "stage": "S3", "t": 20,
                "status": {"task_id": 4, "goal": {"created_at": 100}}}]
    report.write_text(json.dumps(entries), encoding="utf-8")
    stage = report_runtime_trials.summarize_trial("local", report)["stages"][0]
    assert stage["receipts"]["dispatch_ids"] == 1


def test_runtime_report_does_not_count_a_failed_paper_exit_as_clean(tmp_path):
    report = tmp_path / "stage_summary.json"
    report.write_text(json.dumps({"isolated": True, "cleanup_errors": [], "records": [{}],
                                  "evidence": {"paper_exit_code": 9}}), encoding="utf-8")
    trial = report_runtime_trials.summarize_trial("local", report)
    assert trial["clean_shutdown"] is False
    assert trial["java_exit"] == 9
