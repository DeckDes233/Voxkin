import argparse
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from scripts import run_stage


def test_stage_poll_retries_share_deadline_before_one_bounded_stop(monkeypatch):
    now = 100.0
    requests = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def stall(request, timeout):
        requests.append((request.get_method(), now, timeout))
        sleep(timeout)
        raise TimeoutError("mock Studio request timed out")

    monkeypatch.setattr(run_stage, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(run_stage.urllib.request, "urlopen", stall)
    args = argparse.Namespace(studio="http://localhost", poll_interval_s=0.25)

    result, _, _ = run_stage.wait_for_stage_result(args, "S0", 0.5)
    run_stage._request_stage_stop_once(args)

    assert result["status"] == "timeout"
    assert len(requests) == 2
    assert requests[0] == ("GET", 100.0, 0.5)
    method, started, timeout = requests[1]
    assert method == "POST" and started == pytest.approx(100.5)
    assert 0 < timeout <= 15.0
    assert now == pytest.approx(100.5 + timeout)


def test_studio_retry_recomputes_timeout_after_failed_attempt_and_backoff(monkeypatch):
    now = 100.0
    requests = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def stall(_request, timeout):
        requests.append((now, timeout))
        sleep(0.25 if len(requests) == 1 else timeout)
        raise TimeoutError("mock Studio request timed out")

    monkeypatch.setattr(run_stage, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(run_stage.urllib.request, "urlopen", stall)

    with pytest.raises(TimeoutError):
        run_stage.http_json("http://localhost/api/run/status", timeout=2.0)

    assert requests == [(100.0, 2.0), (101.25, 0.75)]
    assert now == pytest.approx(102.0)


@pytest.mark.parametrize("owned_dead", [False, True])
def test_disconnected_stage_bridge_query_uses_remaining_poll_time(monkeypatch, owned_dead):
    now = 100.0
    requests = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def request(url, timeout):
        path = url.selector
        requests.append((path, now, timeout))
        if path == "/api/run/status":
            sleep(0.4)
            return nullcontext(SimpleNamespace(read=lambda: b'{"goal":{"schema_version":2,"status":"disconnected"}}'))
        if path == "/api/bridge/state":
            sleep(timeout)
            raise TimeoutError("mock bridge status timed out")
        return nullcontext(SimpleNamespace(read=lambda: b"{}"))

    monkeypatch.setattr(run_stage, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, sleep=sleep))
    monkeypatch.setattr(run_stage.urllib.request, "urlopen", request)
    args = argparse.Namespace(studio="http://localhost", poll_interval_s=0.25)
    if owned_dead:
        process = SimpleNamespace(poll=lambda: 7, pid=1)
        args.isolated_mode = True
        args._bridge_process = process
        args._owned_bridge_processes = [process]
        args.bridge_restarts = 1
        monkeypatch.setattr(run_stage, "_launch_bridge", lambda args: pytest.fail("Bridge status was never confirmed"))

    result, history, _ = run_stage.wait_for_stage_result(args, "S0", 0.5)

    assert result["status"] == "timeout"
    assert [path for path, _, _ in requests] == ["/api/run/status", "/api/bridge/state", "/api/run/stop"]
    assert requests[1][2] == pytest.approx(0.1)
    assert requests[2][1] == pytest.approx(100.5)
    assert history[-1]["event"] == "stage_timeout"


def test_disconnected_stage_skips_restart_if_backoff_will_miss_deadline(monkeypatch):
    now = 100.0
    launches = []
    stops = []
    process = SimpleNamespace(poll=lambda: 7, pid=1)
    args = argparse.Namespace(studio="http://localhost", poll_interval_s=0.25, isolated_mode=True,
                              _bridge_process=process, _owned_bridge_processes=[process], bridge_restarts=1)

    def sleep(seconds):
        nonlocal now
        now += seconds

    def request(url, payload=None, **kwargs):
        if url.endswith("/api/run/stop"):
            stops.append(now)
            return {}
        sleep(0.4)
        return {"goal": {"schema_version": 2, "status": "disconnected"}}

    monkeypatch.setattr(run_stage, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, sleep=sleep))
    monkeypatch.setattr(run_stage, "http_json", request)
    monkeypatch.setattr(run_stage, "bridge_state", lambda studio: {"connected": False})
    monkeypatch.setattr(run_stage, "_launch_bridge", lambda args: launches.append(now) or process)

    result, _, _ = run_stage.wait_for_stage_result(args, "S0", 0.5)

    assert result["status"] == "timeout"
    assert launches == []
    assert stops == pytest.approx([100.5])
    assert getattr(args, "_bridge_restarts_used", 0) == 0


def test_disconnected_stage_rechecks_deadline_after_restart_backoff(monkeypatch):
    now = 100.0
    launches = []
    process = SimpleNamespace(poll=lambda: 7, pid=1)
    args = argparse.Namespace(studio="http://localhost", poll_interval_s=0.25, isolated_mode=True,
                              _bridge_process=process, _owned_bridge_processes=[process], bridge_restarts=1)

    def sleep(seconds):
        nonlocal now
        now += seconds + 0.2

    def request(url, payload=None, **kwargs):
        if url.endswith("/api/run/stop"):
            return {}
        return {"goal": {"schema_version": 2, "status": "disconnected"}}

    monkeypatch.setattr(run_stage, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, sleep=sleep))
    monkeypatch.setattr(run_stage, "http_json", request)
    monkeypatch.setattr(run_stage, "bridge_state", lambda studio: {"connected": False})
    monkeypatch.setattr(run_stage, "_launch_bridge", lambda args: launches.append(now) or process)

    result, _, _ = run_stage.wait_for_stage_result(args, "S0", 0.6)

    assert result["status"] == "timeout"
    assert launches == []
    assert getattr(args, "_bridge_restarts_used", 0) == 0
