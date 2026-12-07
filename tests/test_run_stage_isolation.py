from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_stage.py"
SPEC = importlib.util.spec_from_file_location("voxkin_run_stage", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
run_stage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_stage)


def test_bridge_entry_requires_isolation_and_work_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    entry = tmp_path / "other.js"
    entry.write_text("", encoding="utf-8")
    parser = run_stage.build_parser()
    args = parser.parse_args(["--bridge-entry", str(entry)])
    monkeypatch.setattr(run_stage, "build_parser", lambda: argparse.ArgumentParser())
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda self: args)
    with pytest.raises(SystemExit, match="只允许隔离评测"):
        run_stage.main()
    args.isolate_from, args.isolate_target = "source", "target"
    with pytest.raises(SystemExit, match="work/"):
        run_stage.main()
    assert run_stage.bridge_command(args)[-1] == str(entry)


def make_server(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "paper.jar").write_bytes(b"paper")
    (path / "server.properties").write_text(
        "server-port=25566\nrcon.port=25576\nrcon.password=old\n", encoding="utf-8"
    )
    return path


def goal_status(
    state: str,
    *,
    running: bool = False,
    recovery_reason: str = "",
    pending_status: str = "",
    used: int = 2,
    limit: int = 48,
    deadline_at: float = 4_000_000_000.0,
    result: dict | None = None,
) -> dict:
    pending = None
    if pending_status:
        pending = {"action_id": "action-1", "tool": "craft_bed", "status": pending_status}
    return {
        "running": running,
        "task_id": 7,
        "stage_complete": False,
        "result": result,
        "action_budget": {"used": used, "limit": limit, "deadline_at": deadline_at},
        "goal": {
            "schema_version": 2,
            "goal_id": "stage:s2",
            "status": state,
            "block_reason": "",
            "recovery": {"reason": recovery_reason, "needs_reconcile": state != "done"},
            "pending_action": pending,
            "method_index": 3,
        },
    }


def test_isolated_paths_refuse_protected_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    source = make_server(tmp_path / "source")
    (tmp_path / "work/mc/eval_server").mkdir(parents=True)
    with pytest.raises(SystemExit, match="受保护"):
        run_stage.validate_isolated_paths(source, tmp_path / "work/mc/eval_server/copy")


def test_isolated_paths_require_new_target_under_mc_root(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    source = make_server(tmp_path / "source")
    with pytest.raises(SystemExit, match="work/mc"):
        run_stage.validate_isolated_paths(source, tmp_path / "outside")
    target = tmp_path / "work/mc/isolated"
    target.mkdir(parents=True)
    with pytest.raises(SystemExit, match="已存在"):
        run_stage.validate_isolated_paths(source, target)


def test_prepare_isolated_copies_server_and_sanitizes_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "port_open", lambda *_args, **_kwargs: False)
    source = make_server(tmp_path / "work/mc/eval_server")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "voxkin.yaml").write_text(
        "llm:\n  api_key: leaked\n  headers:\n    x-secret: value\n"
        "memory:\n  enabled: true\nserver:\n  port: 8765\n", encoding="utf-8"
    )
    args = argparse.Namespace(
        isolate_from=str(source), isolate_target="work/mc/s2_isolated",
        isolate_port=25666, isolate_rcon_port=25676, isolate_studio_port=8766,
        host="127.0.0.1", rcon_password="voxkin",
    )
    run_stage.prepare_isolated(args)
    target = tmp_path / "work/mc/s2_isolated"
    assert (target / "paper.jar").read_bytes() == b"paper"
    assert (source / "server.properties").read_text(encoding="utf-8").endswith("rcon.password=old\n")
    properties = (target / "server.properties").read_text(encoding="utf-8")
    assert "server-port=25666" in properties
    assert "rcon.port=25676" in properties
    assert "rcon.password=old" not in properties
    config = (target / ".voxkin-studio/voxkin.yaml").read_text(encoding="utf-8")
    assert "leaked" not in config
    assert "x-secret" not in config
    assert "enabled: false" in config
    assert "output: wav_dir" in config
    assert str(target / ".voxkin-studio" / "audio_out") in config
    assert args.port == 25666
    assert args.rcon_port == 25676
    assert args.studio == "http://127.0.0.1:8766"


def test_natural_start_copies_only_paper_assets_and_inherits_actual_world_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "port_open", lambda *_args, **_kwargs: False)
    source = make_server(tmp_path / "source")
    settings = (source / "server.properties").read_text(encoding="utf-8")
    settings += "level-name=current\nlevel-seed=old-property\ngamemode=creative\nenable-command-block=true\n"
    (source / "server.properties").write_text(settings, encoding="utf-8")
    for name in ("current", "world_nether", "world_the_end", "plugins", ".voxkin-studio", "libraries"):
        (source / name).mkdir()
        (source / name / "old.dat").write_bytes(b"old")
    (source / "current/level.dat").write_bytes(b"NBT fixture")
    config = tmp_path / "config/voxkin.yaml"
    config.parent.mkdir()
    config.write_text("tts:\n  engine: gpt_sovits\n  manage_service: true\n", encoding="utf-8")

    def read_seed(command, **_):
        assert command[-1] == str(source / "current/level.dat")
        return argparse.Namespace(stdout="-801234567890")

    monkeypatch.setattr(run_stage.subprocess, "run", read_seed)
    args = run_stage.build_parser().parse_args(["--natural-start", "--isolate-from", str(source),
                                               "--isolate-target", "work/mc/fresh"])
    run_stage.prepare_isolated(args)
    target = Path(args.server_dir)
    assert args.natural_seed == "-801234567890"
    assert (target / "libraries/old.dat").exists()
    for name in ("current", "world", "world_nether", "world_the_end", "plugins", ".voxkin-studio/old.dat"):
        assert not (target / name).exists()
    copied = (target / "server.properties").read_text(encoding="utf-8")
    assert "level-seed=-801234567890\n" in copied
    assert "gamemode=survival\n" in copied
    assert "difficulty=normal\n" in copied
    assert "enable-command-block=false\n" in copied
    studio_config = (target / ".voxkin-studio/voxkin.yaml").read_text(encoding="utf-8")
    assert "engine: silent\n" in studio_config and "manage_service: false\n" in studio_config
    assert (source / "server.properties").read_text(encoding="utf-8") == settings
    assert (source / ".voxkin-studio/old.dat").read_bytes() == b"old"


def test_private_brain_config_is_loaded_from_environment_only_in_child(tmp_path, monkeypatch):
    config = tmp_path / "isolated.yaml"
    config.write_text("llm:\n  api_key_env: UNEXPECTED_LLM_KEY\nserver:\n  port: 19234\n"
                      "tts:\n  engine: silent\n", encoding="utf-8")
    monkeypatch.setenv("UNEXPECTED_LLM_KEY", "not-available-to-isolated")
    monkeypatch.delenv("VOXKIN_ISOLATED_BRAIN_CONFIG", raising=False)
    assert not run_stage.read_isolated_studio_config(config).llm.resolve_api_key()

    private = tmp_path / "private.yaml"
    private.write_text("llm:\n  api_key: fixture-only\n  model: test-model\n"
                       "brain:\n  timeout_s: 3\nserver:\n  port: 9999\n", encoding="utf-8")
    opt_in = run_stage.isolated_studio_environment({}, private)
    monkeypatch.setenv("VOXKIN_ISOLATED_BRAIN_CONFIG", opt_in["VOXKIN_ISOLATED_BRAIN_CONFIG"])
    loaded = run_stage.read_isolated_studio_config(config)
    assert loaded.llm.resolve_api_key() == "fixture-only"
    assert loaded.llm.model == "test-model"
    assert loaded.brain.timeout_s == 3
    assert loaded.server.port == 19234 and loaded.tts.engine == "silent"
    command = run_stage.studio_launch_command(Path("python"), config)
    assert "fixture-only" not in str(command) and str(private) not in command
    assert "fixture-only" not in config.read_text(encoding="utf-8")


def test_natural_run_does_not_reset_or_inject_server_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    for name in ("ensure_studio", "ensure_bridge", "stop_server", "start_server"):
        monkeypatch.setattr(run_stage, name, lambda *_args: None)
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_args, **_kwargs: False)
    for name in ("reset_world", "apply_world_rules", "rcon"):
        monkeypatch.setattr(run_stage, name, lambda *_args, **_kwargs: pytest.fail("注入了自然模式禁用的动作"))
    args = argparse.Namespace(natural_start=True, studio="http://127.0.0.1:19234",
                              stage="S0", difficulty="normal", runs=1)
    assert run_stage.run_once(args, 1)["status"] == "bridge_unavailable"


@pytest.mark.parametrize("flag", ["cleanup_pending", "runtime_blocked", "runtime_active"])
def test_runner_marker_blocks_live_start(tmp_path, monkeypatch, flag):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    marker = tmp_path / "work/refactor_validation_20261027/active_progress.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({flag: True}), encoding="utf-8")
    with pytest.raises(SystemExit, match="progress marker"):
        run_stage.ensure_runtime_marker_allows_launch()


def test_natural_claim_shares_launch_lock_and_preserves_other_marker_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    old = {"runtime_active": False, "cleanup_pending": False, "paused_trial": {"status": "waiting"}}
    run_stage.write_runtime_marker(old)
    args = run_stage.build_parser().parse_args(["--natural-start", "--isolate-target", "work/mc/fresh"])
    with run_stage.natural_launch_claim(args):
        recorded = run_stage.read_runtime_marker()
        assert recorded[run_stage.NATURAL_CLAIM]["pid"] == os.getpid()
        assert recorded[run_stage.NATURAL_CLAIM]["ports"]["game"] == 25666
        run_stage.ensure_runtime_marker_allows_launch(args._natural_run_token)
        with pytest.raises(SystemExit, match="认领"):
            run_stage.ensure_runtime_marker_allows_launch()
        with pytest.raises(SystemExit, match="启动命令"):
            with run_stage.natural_launch_claim(args):
                pytest.fail("启动锁可被第二次认领")
        recorded["another_trial"] = {"result": "saved"}
        run_stage.write_runtime_marker(recorded)
    assert run_stage.read_runtime_marker() == {**old, "another_trial": {"result": "saved"}}


def test_natural_claim_retains_marker_when_cleanup_or_ports_are_unconfirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    args = run_stage.build_parser().parse_args(["--natural-start", "--isolate-target", "work/mc/fresh"])
    with run_stage.natural_launch_claim(args):
        args._cleanup_errors = [{"resource": "Paper server"}]
    assert run_stage.NATURAL_CLAIM in run_stage.read_runtime_marker()
    with pytest.raises(SystemExit, match="已有自然生存运行认领"):
        with run_stage.natural_launch_claim(args):
            pytest.fail("异常后遗留认领不能自动回收")

    run_stage.write_runtime_marker({})
    args._cleanup_errors = []
    args.isolated_mode = True
    monkeypatch.setattr(run_stage, "port_open", lambda *_args, **_kwargs: True)
    with pytest.raises(SystemExit, match="端口在监听"):
        with run_stage.natural_launch_claim(args):
            pass
    assert run_stage.NATURAL_CLAIM in run_stage.read_runtime_marker()


def test_natural_stage_timeout_defaults_to_goal_wall_clock_and_honors_short_diagnostic():
    args = run_stage.build_parser().parse_args(["--natural-start", "--chain-s0-s6"])
    run_stage.configure_isolated_run(args)
    assert run_stage.stage_outer_timeout(args, "S2") == 1800 + run_stage.STAGE_FINISH_GRACE_S
    assert run_stage.stage_outer_timeout(args, "S5") == 14400 + run_stage.STAGE_FINISH_GRACE_S
    args.budget_mode = "adaptive"
    assert run_stage.stage_outer_timeout(args, "S2") == 21600 + run_stage.STAGE_FINISH_GRACE_S
    args.stage_timeout = 12
    run_stage.configure_isolated_run(args)
    assert run_stage.stage_outer_timeout(args, "S5") == 12


def test_chain_survival_uses_ordered_stages():
    assert run_stage.stages_for(argparse.Namespace(stage="S2", chain_survival=True)) == (
        "S0", "S1", "S2", "M3_SHELTER", "M3_SLEEP", "M3_SLEEP", "M3_SLEEP", "M3_EXIT"
    )
    assert run_stage.stages_for(argparse.Namespace(stage="S2", chain_survival=False)) == ("S2",)


def test_bridge_cli_supports_repeatable_node_args_and_opt_in_restart_budget():
    defaults = run_stage.build_parser().parse_args([])
    assert defaults.bridge_restarts == 0
    assert defaults.node_args == []

    args = run_stage.build_parser().parse_args([
        "--node", "node-custom",
        "--node-arg=--jitless",
        "--node-arg=--trace-gc",
        "--bridge-restarts", "2",
    ])
    assert args.bridge_restarts == 2
    assert run_stage.bridge_command(args) == [
        "node-custom", "--jitless", "--trace-gc", "bridge/minecraft_bridge.js",
    ]


def test_full_progression_runs_s0_through_s6_without_world_resets():
    args = argparse.Namespace(stage="S4", chain_s0_s6=True, chain_survival=False)

    assert run_stage.stages_for(args) == ("S0", "S1", "S2", "S3", "S4", "S5", "S6")


def test_s0_through_s4_chain_stops_at_diamond_stage():
    args = argparse.Namespace(
        stage="S4", chain_s0_s4=True, chain_s0_s6=False, chain_survival=False
    )

    assert run_stage.stages_for(args) == ("S0", "S1", "S2", "S3", "S4")
    assert run_stage.configure_isolated_run(args) is None


def test_isolated_run_preserves_requested_stage_unless_chain_is_explicit():
    single = argparse.Namespace(runs=10, stage_timeout=900, chain_survival=False)
    run_stage.configure_isolated_run(single)
    assert single.runs == 1
    assert single.stage_timeout == 900
    assert run_stage.stages_for(argparse.Namespace(stage="S0", chain_survival=False)) == ("S0",)

    chain = argparse.Namespace(runs=10, stage_timeout=900, chain_survival=True)
    run_stage.configure_isolated_run(chain)
    assert chain.runs == 1
    assert chain.stage_timeout == 2700

    progression = argparse.Namespace(
        runs=10, stage_timeout=900, chain_survival=False, chain_s0_s6=True
    )
    run_stage.configure_isolated_run(progression)
    assert progression.runs == 1
    assert progression.stage_timeout == 3600


def test_isolated_studio_environment_does_not_inherit_api_keys():
    env = run_stage.isolated_studio_environment({
        "DEEPSEEK_API_KEY": "secret",
        "OPENAI_API_KEY": "also-secret",
        "PATH": "tools",
    })
    assert env == {"PATH": "tools", "PYTHONUTF8": "1"}


def test_isolated_reset_refuses_protected_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    protected = tmp_path / "work/mc/eval_server"
    protected.mkdir(parents=True)
    with pytest.raises(SystemExit, match="拒绝重置"):
        run_stage.reset_world(protected, isolated=True)


def test_stage_poll_preserves_disconnect_recovery_and_completion(monkeypatch):
    statuses = iter([
        goal_status("disconnected", recovery_reason="bridge_disconnected", pending_status="unknown"),
        goal_status("recovering", recovery_reason="bridge_disconnected", pending_status="unknown"),
        goal_status("active", running=True, recovery_reason="bridge_disconnected", pending_status="unknown"),
        goal_status("waiting", recovery_reason="bridge_action_still_active", pending_status="running"),
        goal_status("done", result={"ok": True, "status": "done", "method_index": 5}),
    ])
    calls = []

    def fake_http_json(url, payload=None, timeout=10.0):
        calls.append((url, payload))
        return next(statuses)

    monkeypatch.setattr(run_stage, "http_json", fake_http_json)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False, "ready": False})
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    args = argparse.Namespace(studio="http://127.0.0.1:8766", poll_interval_s=0)

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)

    assert result == {"ok": True, "status": "done", "method_index": 5}
    assert final["goal"]["status"] == "done"
    assert [entry["event"] for entry in history] == [
        "worker_interrupted", "worker_interrupted", "worker_resumed",
        "worker_interrupted", "goal_completed_after_recovery",
    ]
    assert [entry["goal_status"] for entry in history if entry["event"] == "worker_interrupted"] == [
        "disconnected", "recovering", "waiting",
    ]
    assert all(entry["task_id"] == 7 and entry["goal_id"] == "stage:s2" for entry in history)
    assert len(calls) == 5


def test_stage_poll_stops_at_terminal_goal_and_budget_exhaustion(monkeypatch):
    statuses = iter([
        goal_status("blocked", result={"ok": False, "status": "blocked", "detail": "unknown_action"}),
    ])
    monkeypatch.setattr(run_stage, "http_json", lambda *_args, **_kwargs: next(statuses))
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: pytest.fail("terminal goal must not poll bridge"))
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: pytest.fail("terminal goal must not wait"))
    args = argparse.Namespace(studio="http://127.0.0.1:8766", poll_interval_s=0)

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)

    assert result["status"] == "blocked"
    assert final["goal"]["status"] == "blocked"
    assert history == []

    budget = goal_status("active", used=48, limit=48)
    monkeypatch.setattr(run_stage, "http_json", lambda *_args, **_kwargs: budget)
    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)
    assert result["status"] == "blocked"
    assert result["detail"] == "目标动作预算耗尽"
    assert final is budget
    assert history == []


def test_stage_poll_keeps_legacy_taskrunner_result_contract(monkeypatch):
    legacy = {"running": False, "result": {"ok": False, "status": "dead", "cursor": 2, "detail": "legacy death"}}
    monkeypatch.setattr(run_stage, "http_json", lambda *_args, **_kwargs: legacy)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: pytest.fail("legacy result must not use goal recovery"))
    args = argparse.Namespace(studio="http://127.0.0.1:8766", poll_interval_s=0)

    result, history, final = run_stage.wait_for_stage_result(args, "legacy", timeout_s=10)

    assert result == legacy["result"]
    assert final is legacy
    assert history == []


def test_bridge_exit_after_disconnect_does_not_forge_user_stop(monkeypatch):
    status = goal_status("disconnected", pending_status="disconnected")
    calls = []
    def http(url, *args, **kwargs):
        calls.append(url)
        assert url.endswith("/api/run/status")
        return status
    monkeypatch.setattr(run_stage, "http_json", http)
    monkeypatch.setattr(run_stage, "restart_exited_owned_bridge", lambda *_args: False)
    args = argparse.Namespace(
        studio="http://127.0.0.1:8766", poll_interval_s=0,
        _bridge_restart_blocked={"decision": "native_exit_no_retry", "exitcode": 0xC0000005},
    )
    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)
    assert result["status"] == "blocked"
    assert final["goal"]["status"] == "disconnected"
    assert final["goal"]["pending_action"]["status"] == "disconnected"
    assert not getattr(args, "_stage_stop_requested", False)
    assert calls == ["http://127.0.0.1:8766/api/run/status"]


def test_goal_budget_deadline_is_respected_but_done_wins(monkeypatch):
    expired = goal_status("active", deadline_at=1.0)
    exhausted, reason = run_stage.goal_budget_exhausted(expired, now=2.0)
    assert exhausted is True
    assert reason == "目标执行时长预算耗尽"

    completed = goal_status("done", used=48, limit=48, deadline_at=1.0,
                            result={"ok": True, "status": "done"})
    monkeypatch.setattr(run_stage, "http_json", lambda *_args, **_kwargs: completed)
    args = argparse.Namespace(studio="http://127.0.0.1:8766", poll_interval_s=0)
    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)
    assert result["ok"] is True
    assert final is completed
    assert history == []


def test_runner_defers_adaptive_window_to_supervisor():
    parser = run_stage.build_parser()
    assert parser.parse_args([]).budget_mode == "acceptance"
    assert parser.parse_args(["--budget-mode", "adaptive"]).budget_mode == "adaptive"
    reviewing = goal_status("recovering", used=24, limit=24, deadline_at=1.0)
    reviewing["action_budget"]["mode"] = "adaptive"
    assert run_stage.goal_budget_exhausted(reviewing, now=2.0) == (False, "")


class FakeProcess:
    def __init__(self, pid: int, exitcode: int | None = None):
        self.pid = pid
        self.exitcode = exitcode
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.exitcode

    def terminate(self):
        self.terminated = True
        self.exitcode = 0

    def wait(self, timeout=None):
        return self.exitcode

    def kill(self):
        self.killed = True
        self.exitcode = -9


class PollFailureProcess(FakeProcess):
    def poll(self):
        raise RuntimeError("poll failed")


class TerminateFailureProcess(FakeProcess):
    def terminate(self):
        raise RuntimeError("terminate failed")


@pytest.mark.parametrize(
    ("failing_process_type", "expected_message"),
    [
        (PollFailureProcess, "poll failed"),
        (TerminateFailureProcess, "terminate failed"),
    ],
)
def test_owned_bridge_cleanup_continues_after_one_process_raises(
    failing_process_type, expected_message
):
    later_owned = FakeProcess(2)
    failing = failing_process_type(1)
    external = FakeProcess(99)
    args = argparse.Namespace(
        _bridge_process=external,
        _owned_bridge_processes=[later_owned, failing],
    )

    errors = run_stage.stop_owned_bridge_processes(args)

    assert later_owned.terminated is True
    assert external.terminated is False
    assert len(errors) == 1
    assert errors[0]["resource"] == "Bridge pid=1"
    assert errors[0]["message"] == expected_message


def main_test_args(output: Path) -> argparse.Namespace:
    return argparse.Namespace(
        chain_s0_s6=False,
        chain_s0_s4=False,
        chain_survival=False,
        bridge_restarts=0,
        isolate_from=None,
        isolate_target=None,
        isolated_mode=True,
        runs=1,
        stage="S3",
        difficulty="peaceful",
        node="node-test",
        node_args=[],
        output=output,
        isolated_studio_dir=output.parent,
        _isolated_server_process=FakeProcess(30),
    )


def test_main_reports_cleanup_errors_and_still_stops_studio_and_other_owned_processes(
    tmp_path, monkeypatch
):
    output = tmp_path / "summary.json"
    args = main_test_args(output)
    bridge_after_failure = FakeProcess(2)
    failing_bridge = PollFailureProcess(1)
    external = FakeProcess(99)
    args._owned_bridge_processes = [bridge_after_failure, failing_bridge]
    studio = FakeProcess(3)
    server_stops = []

    class Parser:
        def parse_args(self):
            return args

    def stop_server(_args):
        server_stops.append(True)
        raise OSError("Paper stop failed")

    monkeypatch.setattr(run_stage, "build_parser", lambda: Parser())
    monkeypatch.setattr(run_stage, "ensure_studio", lambda _args: studio)
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _args: bridge_after_failure)
    monkeypatch.setattr(run_stage, "run_once", lambda _args, _index: {"ok": True, "duration_s": 1.0})
    monkeypatch.setattr(run_stage, "stop_server", stop_server)
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")

    result = run_stage.main()

    assert result == 1
    assert server_stops == [True]
    assert bridge_after_failure.terminated is True
    assert studio.terminated is True
    assert external.terminated is False
    summary = json.loads(output.read_text(encoding="utf-8"))
    assert [item["resource"] for item in summary["cleanup_errors"]] == [
        "Paper server",
        "Bridge pid=1",
    ]


def test_main_preserves_execution_error_while_attempting_all_owned_cleanup(
    tmp_path, monkeypatch, capsys
):
    args = main_test_args(tmp_path / "summary.json")
    bridge_after_failure = FakeProcess(2)
    failing_bridge = TerminateFailureProcess(1)
    external = FakeProcess(99)
    args._owned_bridge_processes = [bridge_after_failure, failing_bridge]
    studio = FakeProcess(3)
    server_stops = []

    class Parser:
        def parse_args(self):
            return args

    def stop_server(_args):
        server_stops.append(True)
        raise OSError("Paper stop failed")

    def fail_run(_args, _index):
        raise ValueError("original execution failure")

    monkeypatch.setattr(run_stage, "build_parser", lambda: Parser())
    monkeypatch.setattr(run_stage, "ensure_studio", lambda _args: studio)
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _args: bridge_after_failure)
    monkeypatch.setattr(run_stage, "run_once", fail_run)
    monkeypatch.setattr(run_stage, "stop_server", stop_server)

    with pytest.raises(ValueError, match="original execution failure") as captured:
        run_stage.main()

    assert server_stops == [True]
    assert bridge_after_failure.terminated is True
    assert studio.terminated is True
    assert external.terminated is False
    assert [item["resource"] for item in captured.value.cleanup_errors] == [
        "Paper server",
        "Bridge pid=1",
    ]
    assert "Paper server" in capsys.readouterr().err


def restart_args(tmp_path: Path, process: FakeProcess | None, budget: int = 1):
    processes = [process] if process is not None else []
    args = argparse.Namespace(
        isolated_mode=True,
        _bridge_process=process,
        _owned_bridge_processes=processes,
        _bridge_process_started_at={id(process): run_stage.time.time() - 2}
        if process is not None else {},
        _owned_bridge_session_ids={id(process): "session-old"}
        if process is not None else {},
        bridge_restarts=budget,
        _bridge_restarts_used=0,
        node="node-test",
        node_args=["--jitless", "--max-old-space-size=4096"],
        port=25666,
        host="127.0.0.1",
        studio="http://127.0.0.1:8766",
        isolated_studio_dir=tmp_path / "studio",
    )
    args.isolated_studio_dir.mkdir(parents=True)
    return args


def test_owned_bridge_exit_restarts_with_node_args_and_cleanup_stops_replacement(
    tmp_path, monkeypatch
):
    old = FakeProcess(1, exitcode=17)
    other_owned = FakeProcess(9)
    replacement = FakeProcess(2)
    args = restart_args(tmp_path, old)
    args._owned_bridge_processes.append(other_owned)
    commands = []
    delays = []

    def fake_popen(command, **kwargs):
        commands.append((command, kwargs))
        return replacement

    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False})
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(run_stage.time, "sleep", delays.append)

    assert run_stage.restart_exited_owned_bridge(
        args, goal_status("disconnected"), "stage_poll"
    ) is True

    assert commands[0][0] == [
        "node-test", "--jitless", "--max-old-space-size=4096", "bridge/minecraft_bridge.js"
    ]
    assert commands[0][1]["env"]["MC_PORT"] == "25666"
    assert commands[0][1]["env"].get("NODE_OPTIONS") == os.environ.get("NODE_OPTIONS")
    assert commands[0][1]["env"].get("PATH") == os.environ.get("PATH")
    assert delays == [run_stage.BRIDGE_RESTART_BASE_BACKOFF_S]
    assert args._bridge_process is replacement
    assert args._owned_bridge_processes == [old, other_owned, replacement]
    assert args._bridge_restart_history[0]["exitcode"] == 17
    assert args._bridge_restart_history[0]["exitcode_hex"] == "0x00000011"
    assert args._bridge_restart_history[0]["pid"] == 1
    assert args._bridge_restart_history[0]["restart_attempt"] == 1
    assert args._bridge_restart_history[0]["restarted"] is True
    assert args._bridge_restart_history[0]["exit_time"] > 0
    assert args._bridge_restart_history[0]["restart_time"] > 0

    run_stage.stop_owned_bridge_processes(args)
    assert replacement.terminated is True
    assert other_owned.terminated is True


def test_native_bridge_exit_codes_are_not_retried(tmp_path, monkeypatch):
    launches = []
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *args, **kwargs: launches.append(args))
    for exitcode in (0xC0000005, 0x80000003, -1073741819, -2147483645):
        dead = FakeProcess(10 + len(launches), exitcode=exitcode)
        args = restart_args(tmp_path / str(exitcode), dead, budget=1)
        assert run_stage.restart_exited_owned_bridge(
            args, goal_status("disconnected"), "stage_poll"
        ) is False
        event = args._bridge_restart_history[0]
        assert event["decision"] == "native_exit_no_retry"
        assert event["exitcode"] == exitcode
        assert args._bridge_restart_blocked is event
    assert launches == []


def test_restart_waits_for_old_session_disconnect_before_spawning(tmp_path, monkeypatch):
    old = FakeProcess(1, exitcode=4)
    replacement = FakeProcess(2)
    args = restart_args(tmp_path, old)
    states = iter([
        {"connected": True, "state": {"session_id": "session-old"}},
        {"connected": False, "state": {"session_id": "session-old"}},
    ])
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: next(states))
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *_args, **_kwargs: replacement)
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)

    assert run_stage.restart_exited_owned_bridge(
        args, goal_status("active"), "stage_poll"
    ) is False
    assert args._bridge_restart_history[0]["decision"] == "old_session_still_connected"
    assert args._bridge_process is old

    assert run_stage.restart_exited_owned_bridge(
        args, goal_status("active"), "stage_poll"
    ) is True
    assert args._bridge_process is replacement
    assert args._bridge_restart_history[-1]["decision"] == "restart_scheduled"


def test_bridge_restart_budget_and_unowned_process_are_not_restarted(
    tmp_path, monkeypatch
):
    owned_dead = FakeProcess(1, exitcode=17)
    no_budget = restart_args(tmp_path, owned_dead, budget=0)
    launches = []
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False})
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *a, **k: launches.append(a))

    assert run_stage.restart_exited_owned_bridge(
        no_budget, goal_status("active"), "stage_poll"
    ) is False
    assert launches == []
    assert no_budget._bridge_restart_history[0]["decision"] == "restart_budget_exhausted"
    assert no_budget._bridge_restart_history[0]["exitcode"] == 17

    unowned = FakeProcess(2, exitcode=23)
    external = argparse.Namespace(
        isolated_mode=True,
        _bridge_process=unowned,
        _owned_bridge_processes=[],
        bridge_restarts=5,
    )
    assert run_stage.restart_exited_owned_bridge(
        external, goal_status("active"), "stage_poll"
    ) is False
    assert launches == []
    assert not hasattr(external, "_bridge_restart_history")

    already_connected = FakeProcess(3, exitcode=24)
    connected_owner = argparse.Namespace(
        isolated_mode=True,
        _bridge_process=already_connected,
        _owned_bridge_processes=[already_connected],
        _owned_bridge_session_ids={id(already_connected): "session-old"},
        bridge_restarts=5,
        studio="http://127.0.0.1:8766",
    )
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {
        "connected": True, "state": {"session_id": "session-new"},
    })
    assert run_stage.restart_exited_owned_bridge(
        connected_owner, goal_status("active"), "stage_poll"
    ) is False
    assert launches == []
    assert connected_owner._bridge_restart_history[0]["decision"] == "bridge_session_already_connected"

    external_service = argparse.Namespace(studio="http://127.0.0.1:8766")
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": True})
    assert run_stage.ensure_bridge(external_service) is None
    assert not hasattr(external_service, "_bridge_process")


def test_stage_poll_restarts_owned_bridge_only_while_goal_is_recoverable(
    tmp_path, monkeypatch
):
    old = FakeProcess(1, exitcode=7)
    replacement = FakeProcess(2)
    args = restart_args(tmp_path, old)
    args.poll_interval_s = 0
    statuses = iter([
        goal_status("disconnected", recovery_reason="bridge_disconnected"),
        goal_status("done", result={"ok": True, "status": "done"}),
    ])
    monkeypatch.setattr(run_stage, "http_json", lambda *_args, **_kwargs: next(statuses))
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False})
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *_args, **_kwargs: replacement)

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)

    assert result == {"ok": True, "status": "done"}
    assert final["goal"]["status"] == "done"
    assert args._bridge_process is replacement
    assert args._bridge_restart_history[0]["phase"] == "stage_poll"
    assert args._bridge_restart_history[0]["restarted"] is True
    assert [entry["event"] for entry in history] == [
        "worker_interrupted", "goal_completed_after_recovery",
    ]


def test_exhausted_bridge_restart_preserves_disconnected_goal(tmp_path, monkeypatch):
    dead = FakeProcess(1, exitcode=17)
    args = restart_args(tmp_path, dead, budget=0)
    args.poll_interval_s = 0
    calls = []

    def fake_http_json(url, payload=None, timeout=10.0):
        calls.append((url, payload))
        if url.endswith("/api/run/status"):
            return goal_status("disconnected", recovery_reason="bridge_disconnected")
        return {"stopped": True}

    monkeypatch.setattr(run_stage, "http_json", fake_http_json)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False})
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=60)

    assert result["status"] == "blocked"
    assert "restart_budget_exhausted" in result["detail"]
    assert final["goal"]["status"] == "disconnected"
    assert [url.rsplit("/", 1)[-1] for url, _payload in calls] == ["status"]
    assert not getattr(args, "_run_stop_sent", False)
    assert not getattr(args, "_stage_stop_requested", False)
    assert history[-1]["event"] == "bridge_restart_blocked"
    assert history[-1]["bridge_restart"]["exitcode_hex"] == "0x00000011"

def test_native_bridge_exit_preserves_disconnected_goal_without_retry(tmp_path, monkeypatch):
    dead = FakeProcess(1, exitcode=-1073741819)
    args = restart_args(tmp_path, dead, budget=1)
    args.poll_interval_s = 0
    calls = []

    def fake_http_json(url, payload=None, timeout=10.0):
        calls.append((url, payload))
        if url.endswith("/api/run/status"):
            return goal_status("disconnected", recovery_reason="bridge_disconnected")
        return {"stopped": True}

    monkeypatch.setattr(run_stage, "http_json", fake_http_json)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: {"connected": False})
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        run_stage.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("native exit must not restart Node"),
    )

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=60)

    assert result["status"] == "blocked"
    assert "native_exit_no_retry" in result["detail"]
    assert final["goal"]["status"] == "disconnected"
    assert [url.rsplit("/", 1)[-1] for url, _payload in calls] == ["status"]
    assert not getattr(args, "_run_stop_sent", False)
    assert not getattr(args, "_stage_stop_requested", False)
    assert history[-1]["bridge_restart"]["decision"] == "native_exit_no_retry"


def test_done_goal_wins_over_exited_bridge_and_does_not_stop(tmp_path, monkeypatch):
    dead = FakeProcess(1, exitcode=7)
    args = restart_args(tmp_path, dead, budget=0)
    args.poll_interval_s = 0
    done = goal_status("done", running=True, result={"ok": True, "status": "done"})
    calls = []

    def fake_http_json(url, payload=None, timeout=10.0):
        calls.append((url, payload))
        return done

    monkeypatch.setattr(run_stage, "http_json", fake_http_json)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: pytest.fail("done 不需检查重启"))

    result, history, final = run_stage.wait_for_stage_result(args, "S2", timeout_s=10)

    assert result == done["result"]
    assert final is done
    assert len(calls) == 1
    assert not hasattr(args, "_bridge_restart_blocked")


def test_startup_wait_restarts_owned_bridge_but_respects_terminal_goal(
    tmp_path, monkeypatch
):
    old = FakeProcess(1, exitcode=1)
    replacement = FakeProcess(2)
    args = restart_args(tmp_path, old)
    args._planned_resume_task_id = 5
    paused = goal_status("paused_by_user")
    paused["task_id"] = 5
    states = iter([
        {"connected": False, "ready": False},
        {"connected": False, "ready": False},
        {"connected": True, "ready": True, "age_s": 0,
         "state": {"ready": True, "alive": True, "health": 20, "session_id": "session-new"}},
    ])
    monkeypatch.setattr(run_stage, "bridge_state", lambda _studio: next(states))
    monkeypatch.setattr(run_stage, "_current_run_status", lambda _args: paused)
    monkeypatch.setattr(run_stage, "time", type("Clock", (), {
        "time": staticmethod(lambda: 100.0),
        "sleep": staticmethod(lambda _seconds: None),
    }))
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *_args, **_kwargs: replacement)
    monkeypatch.setattr(run_stage, "log_dir", lambda _args: args.isolated_studio_dir)

    assert run_stage.wait_for_bridge(args.studio, timeout=10, args=args) is True
    assert args._bridge_process is replacement
    assert args._bridge_restart_history[0]["phase"] == "startup_wait"
    assert args._bridge_restart_history[0]["restarted"] is True

    terminal = restart_args(tmp_path / "terminal", FakeProcess(3, exitcode=2))
    terminal._planned_resume_task_id = 5
    paused_other = goal_status("paused_by_user")
    paused_other["task_id"] = 6
    assert run_stage.restart_exited_owned_bridge(
        terminal, paused_other, "startup_wait"
    ) is False
    assert terminal._bridge_restarts_used == 0
    assert terminal._bridge_restart_history[0]["decision"] == "goal_not_recoverable"
    paused_stage = restart_args(tmp_path / "paused_stage", FakeProcess(4, exitcode=3))
    paused_stage._planned_resume_task_id = 5
    assert run_stage.restart_exited_owned_bridge(
        paused_stage, paused, "stage_poll"
    ) is False
    assert paused_stage._bridge_restart_history[0]["decision"] == "goal_not_recoverable"

    stopped = restart_args(tmp_path / "stopped", FakeProcess(5, exitcode=5))
    stopped._planned_resume_task_id = 5
    stopped._stage_stop_requested = True
    assert run_stage.restart_exited_owned_bridge(
        stopped, paused, "startup_wait"
    ) is False
    assert stopped._bridge_restart_history[0]["decision"] == "explicit_stop"


def test_wait_for_bridge_waits_for_authoritative_state_ready(monkeypatch):
    state_not_ready = {
        "connected": True,
        "ready": True,
        "age_s": 0.1,
        "state": {
            "ready": False,
            "alive": True,
            "health": 20,
            "position": {"x": -18.5, "y": 57, "z": 143.4},
        },
    }
    state_ready = {
        "connected": True,
        "ready": True,
        "age_s": 0.1,
        "state": {
            "ready": True,
            "alive": True,
            "health": 20,
            "position": {"x": -18.5, "y": 57, "z": 143.4},
        },
    }
    snapshots = iter([state_not_ready, state_ready])
    observed = []
    clock = {"now": 0.0, "sleeps": []}

    def fake_bridge_state(_studio):
        snapshot = next(snapshots)
        observed.append(snapshot)
        return snapshot

    def fake_time():
        return clock["now"]

    def fake_sleep(seconds):
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(run_stage, "bridge_state", fake_bridge_state)
    monkeypatch.setattr(run_stage, "time", type("Clock", (), {
        "time": staticmethod(fake_time),
        "sleep": staticmethod(fake_sleep),
    }))

    assert run_stage.wait_for_bridge("http://127.0.0.1:8766", timeout=10) is True
    assert len(observed) == 2
    assert observed[0]["ready"] is True
    assert observed[0]["state"]["ready"] is False
    assert observed[1]["state"]["ready"] is True
    assert clock["sleeps"] == [2.0]


def test_run_once_times_out_without_starting_stage_when_state_never_ready(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    clock = {"now": 0.0}
    bridge_polls = []
    http_calls = []

    def fake_time():
        return clock["now"]

    def fake_sleep(seconds):
        clock["now"] += seconds

    def fake_bridge_state(_studio):
        bridge_polls.append(clock["now"])
        return {
            "connected": True,
            "ready": True,
            "age_s": 0.1,
            "state": {
                "ready": False,
                "alive": True,
                "health": 20,
                "position": {"x": -18.5, "y": 57, "z": 143.4},
            },
        }

    monkeypatch.setattr(run_stage, "ensure_studio", lambda _args: None)
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _args: None)
    monkeypatch.setattr(run_stage, "stop_server", lambda _args: None)
    monkeypatch.setattr(run_stage, "reset_world", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(run_stage, "start_server", lambda _args: object())
    monkeypatch.setattr(run_stage, "apply_world_rules", lambda _args: None)
    monkeypatch.setattr(run_stage, "bridge_state", fake_bridge_state)
    monkeypatch.setattr(run_stage, "http_json", lambda *args, **kwargs: http_calls.append((args, kwargs)))
    monkeypatch.setattr(run_stage, "time", type("Clock", (), {
        "time": staticmethod(fake_time),
        "sleep": staticmethod(fake_sleep),
    }))

    args = argparse.Namespace(
        studio="http://127.0.0.1:8766",
        server_dir=str(tmp_path / "isolated"),
        isolated_mode=False,
        stage="S3",
        runs=1,
        difficulty="normal",
    )
    result = run_stage.run_once(args, 1)

    assert result["status"] == "bridge_unavailable"
    assert len(bridge_polls) == 60
    assert clock["now"] == 120.0
    assert http_calls == []

def _make_continuation_source(path: Path) -> Path:
    import sqlite3
    source = make_server(path)
    (source / "world").mkdir()
    (source / "world/level.dat").write_bytes(b"saved world")
    data = source / ".voxkin-studio/data"
    data.mkdir(parents=True)
    with sqlite3.connect(data / "tasks.db") as connection:
        connection.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, stage TEXT, status TEXT)")
        connection.execute("CREATE TABLE goal_states (task_id INTEGER PRIMARY KEY, payload TEXT)")
        connection.execute("INSERT INTO tasks VALUES (4, 'S3', 'cancelled')")
        connection.execute("INSERT INTO goal_states VALUES (?, ?)", (4, json.dumps({
            "goal_id": "stage:s3", "status": "paused_by_user", "deadline_at": 12345,
            "counters": {"actions": 4}, "pending_action": {"action_id": "unknown"},
        })))
    return source


@pytest.fixture
def natural_resume(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_kw: False)
    source = _make_continuation_source(tmp_path / "work/mc/source")
    with (source / "server.properties").open("a", encoding="utf-8") as stream:
        stream.write("level-name=world\ngamemode=survival\ndifficulty=normal\nenable-command-block=false\n")
    for name in ("world_nether", "world_the_end", "world/playerdata", "logs"):
        (source / name).mkdir()
    for name in ("world_nether/level.dat", "world_the_end/level.dat", "world/playerdata/player.dat"):
        (source / name).write_bytes(b"saved data")
    (source / "logs/latest.log").write_text(
        "[Server thread/INFO]: Done (2s)!\n[Server thread/INFO]: Stopping server\n"
        + "".join(f"[Server thread/INFO]: ThreadedAnvilChunkStorage ({name}): All chunks are saved\n"
                  for name in ("world", "DIM-1", "DIM1")), encoding="utf-8")
    db = source / ".voxkin-studio/data/tasks.db"
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE tasks SET stage='S5'")
        connection.execute("UPDATE goal_states SET payload=?", (json.dumps({
            "goal_id": "stage:s5", "status": "paused_by_user", "paused_at": 1000,
            "deadline_at": 1001, "budget": {"mode": "adaptive"}, "autonomy": {"hard_deadline_at": 1300},
            "counters": {"actions": 4}, "pending_action": {"action_id": "unknown"},
        }),))
    (tmp_path / "config").mkdir()
    (tmp_path / "config/voxkin.yaml").write_text("server: {}\n", encoding="utf-8")
    (source / ".voxkin-studio/private.yaml").write_text("private placeholder", encoding="utf-8")
    args = run_stage.build_parser().parse_args(["--natural-resume", "4", "--isolate-from", str(source),
                                               "--isolate-target", "work/mc/resumed"])
    return source, db, args


def test_natural_resume_copies_exact_ledger_and_reaches_s6_without_world_changes(natural_resume, monkeypatch):
    source, _, args = natural_resume
    args.output = source.parent / "stage_summary.json"
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda _self: args)
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "test")
    for name in ("ensure_studio", "ensure_bridge", "stop_server", "start_server"):
        monkeypatch.setattr(run_stage, name, lambda *_a: None)
    for name in ("reset_world", "apply_world_rules", "rcon"):
        monkeypatch.setattr(run_stage, name, lambda *_a, **_k: pytest.fail("不得注入世界动作"))
    calls = []
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_a, **_k: True)
    completed = survival_status("complete", {"S5": survival_goal(4, "done"), "S6": survival_goal(5, "done")},
                                "S6", requested=False, required=("S5", "S6"))

    def http(url, payload=None, **_kwargs):
        calls.append((url.rsplit("/", 1)[-1], payload))
        return completed if payload is None else {}

    monkeypatch.setattr(run_stage, "http_json", http)
    monkeypatch.setattr(run_stage, "natural_observation", lambda *_a: None)
    monkeypatch.setattr(run_stage, "wait_for_stage_result",
                        lambda *_a: pytest.fail("自适应续跑不能使用旧逐阶段调度"))
    assert run_stage.main() == 0
    summary = json.loads(args.output.read_text(encoding="utf-8"))
    assert summary["budget_mode"] == "adaptive"
    assert summary["continuation"]["source_unchanged"]
    assert summary["continuation"]["resumed_task_id"] == 4
    stages = summary["records"][0]["stages"]
    assert [record["task_id"] for record in stages] == [4, 5]
    assert stages[0]["outer_timeout_s"] == 300 + run_stage.STAGE_FINISH_GRACE_S
    assert Path(summary["task_database"]).name == "tasks.db"
    assert run_stage.NATURAL_CLAIM not in run_stage.read_runtime_marker()
    target = Path(args.server_dir)
    assert run_stage.continuation_manifest(target, 4, natural=True) == args._source_continuation_manifest
    assert not (target / ".voxkin-studio/private.yaml").exists()
    assert not (target / "logs/latest.log").exists()
    config = run_stage.yaml.safe_load((target / ".voxkin-studio/voxkin.yaml").read_text(encoding="utf-8"))
    assert config["interaction"]["player_idle_enabled"] is True
    assert calls == [("start", {"task_id": 4}), ("status?view=survival", None)]


@pytest.mark.parametrize(("case", "allowed"), [
    ("current_plan", True),
    ("current_task_inferred", True),
    ("outdated_plan", False),
    ("different_task", False),
    ("fixed_acceptance", False),
    ("hard_limit", False),
])
def test_natural_resume_of_older_s2_requires_membership_in_latest_adaptive_plan(natural_resume, case, allowed):
    import sqlite3
    _, database, args = natural_resume
    with sqlite3.connect(database) as connection:
        current = json.loads(connection.execute("SELECT payload FROM goal_states WHERE task_id=4").fetchone()[0])
        plan_tasks = {"S2": 99} if case == "different_task" else {"S2": 4}
        plan = {"start_stage": "S0", "tasks": plan_tasks}
        current["goal_id"] = "stage:s2"
        if case == "current_task_inferred":
            current["survival_plan"] = {"start_stage": "S0", "tasks": {"S3": 7}}
        if case == "fixed_acceptance":
            current["budget"]["mode"] = "acceptance"
        if case == "hard_limit":
            current["autonomy"]["hard_deadline_at"] = current["paused_at"]
        connection.execute("ALTER TABLE tasks ADD COLUMN updated_at REAL")
        connection.execute("UPDATE tasks SET stage='S2', updated_at=? WHERE id=4",
                           (40 if case == "current_task_inferred" else 10,))
        connection.execute("UPDATE goal_states SET payload=? WHERE task_id=4", (json.dumps(current),))
        connection.execute("INSERT INTO tasks VALUES (7, 'S3', 'done', 20)")
        connection.execute("INSERT INTO goal_states VALUES (7, ?)", (json.dumps({
            "goal_id": "stage:s3", "status": "done", "survival_plan": plan,
        }),))
        connection.execute("INSERT INTO tasks VALUES (9, 'S4', 'queued', 50)")
        if case == "outdated_plan":
            connection.execute("INSERT INTO tasks VALUES (6, 'S3', 'done', 30)")
            connection.execute("INSERT INTO goal_states VALUES (6, ?)",
                               (json.dumps({"goal_id": "stage:s3", "status": "done"}),))

    if not allowed:
        reason = "剩余预算" if case == "hard_limit" else "最新自适应生存计划"
        with pytest.raises(SystemExit, match=reason):
            run_stage.validate_natural_resume_source(args)
        return

    run_stage.validate_natural_resume_source(args)
    run_stage.prepare_isolated(args)
    manifest = args._source_continuation_manifest
    assert manifest["stage"] == "S2" and manifest["task_id"] == 4
    assert manifest["counters"]["actions"] == 4
    assert run_stage.continuation_manifest(Path(args.server_dir), 4, natural=True) == manifest


@pytest.mark.parametrize(("failure", "message"), [
    ("detached", "同目录"), ("running", "仍在监听"), ("unclean", "正常关服"),
    ("wal", "检查点"), ("expired", "剩余预算"), ("blocked", "状态不允许"),
    ("dispatch_limit", "剩余预算"), ("paused_hard_reason", "状态不允许"), ("paused_exhausted_phase", "状态不允许"),
])
def test_natural_resume_refuses_invalid_sources(natural_resume, monkeypatch, failure, message):
    import sqlite3

    source, db, args = natural_resume
    if failure == "detached":
        db.rename(source.parent / "external.db")
    elif failure == "running":
        monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_kw: True)
    elif failure == "unclean":
        log = source / "logs/latest.log"
        log.write_text(log.read_text(encoding="utf-8") + "[Server thread/INFO]: Done (2s)!\n", encoding="utf-8")
    elif failure == "wal":
        db.with_suffix(".db-wal").touch()
    else:
        with sqlite3.connect(db) as connection:
            payload = json.loads(connection.execute("SELECT payload FROM goal_states").fetchone()[0])
            if failure == "expired":
                payload["autonomy"]["hard_deadline_at"] = 1000
            elif failure == "dispatch_limit":
                payload["autonomy"]["dispatches"] = 384
            elif failure == "paused_hard_reason":
                payload["autonomy"]["reason"] = "budget_hard_limit"
            elif failure == "paused_exhausted_phase":
                payload["autonomy"]["phase"] = "EXHAUSTED"
            else:
                payload["status"] = "blocked"
            connection.execute("UPDATE goal_states SET payload=?", (json.dumps(payload),))
    with pytest.raises(SystemExit, match=message):
        run_stage.validate_natural_resume_source(args)


def test_natural_resume_preserves_a_suspended_tasks_remaining_budget(natural_resume):
    import sqlite3

    _, db, args = natural_resume
    deadline = run_stage.time.time() + 600
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE tasks SET status='blocked'")
        payload = json.loads(connection.execute("SELECT payload FROM goal_states").fetchone()[0])
        payload.update(status="blocked", block_reason="budget_recovery_exhausted")
        payload["autonomy"].update(phase="SUSPENDED", hard_deadline_at=deadline, dispatches=31)
        connection.execute("UPDATE goal_states SET payload=?", (json.dumps(payload),))
    run_stage.validate_natural_resume_source(args)
    assert args.budget_mode == "adaptive"
    assert args._source_continuation_manifest["hard_deadline_at"] == deadline
    assert args._source_continuation_manifest["autonomy_dispatches"] == 31
    assert args._source_continuation_manifest["counters"]["actions"] == 4


@pytest.mark.parametrize(("reason", "phase", "suspended"), [
    ("", "PROGRESSING", False),
    ("budget_recovery_exhausted", "STAGNATING", False),
    ("budget_recovery_exhausted", "SUSPENDED", True),
    ("budget_recovery_exhausted", None, True),
])
@pytest.mark.parametrize("remaining", [-60, 60])
def test_natural_resume_uses_wall_clock_for_recovery_suspended_before_stop(
    natural_resume, monkeypatch, reason, phase, suspended, remaining,
):
    import sqlite3

    _, db, args = natural_resume
    now = 1800
    with sqlite3.connect(db) as connection:
        payload = json.loads(connection.execute("SELECT payload FROM goal_states").fetchone()[0])
        payload["autonomy"].update(reason=reason, phase=phase, hard_deadline_at=now + remaining)
        connection.execute("UPDATE goal_states SET payload=?", (json.dumps(payload),))
    monkeypatch.setattr(run_stage.time, "time", lambda: now)
    if suspended and remaining < 0:
        with pytest.raises(SystemExit, match="剩余预算"):
            run_stage.validate_natural_resume_source(args)
        return

    run_stage.validate_natural_resume_source(args)

    assert args._source_continuation_manifest["hard_deadline_at"] == now + remaining
    assert args._source_continuation_manifest["autonomy_reason"] == reason
    expected = remaining if suspended else now + remaining - payload["paused_at"]
    assert run_stage.stage_outer_timeout(args, "S5") == expected + run_stage.STAGE_FINISH_GRACE_S


@pytest.mark.parametrize("effect", ["replan", "non_replayable"])
def test_natural_resume_reconciles_saved_replan_action_after_supervisor_exception(natural_resume, effect):
    import sqlite3

    _, db, args = natural_resume
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE tasks SET status='failed'")
        payload = json.loads(connection.execute("SELECT payload FROM goal_states").fetchone()[0])
        payload.update(status="failed", recovery={"reason": "supervisor_failure"},
                       pending_action={"tool": "goto", "action_id": "old-action", "effect_class": effect})
        payload["autonomy"].update(phase="FAILED", hard_deadline_at=run_stage.time.time() + 600, dispatches=28)
        connection.execute("UPDATE goal_states SET payload=?", (json.dumps(payload),))
    if effect == "non_replayable":
        with pytest.raises(SystemExit, match="状态不允许"):
            run_stage.validate_natural_resume_source(args)
        return
    run_stage.validate_natural_resume_source(args)
    assert args._source_continuation_manifest["pending_action"]["action_id"] == "old-action"
    assert args._source_continuation_manifest["autonomy_dispatches"] == 28


def test_continuation_copies_world_db_and_preserves_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_kw: False)
    source = _make_continuation_source(tmp_path / "work/mc/source")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/voxkin.yaml").write_text("server: {}\n", encoding="utf8")
    args = argparse.Namespace(isolate_from=str(source), isolate_target="work/mc/continue", continue_task=4,
        isolate_port=26790, isolate_rcon_port=26791, isolate_studio_port=8874, host="127.0.0.1", rcon_password="voxkin")
    run_stage.validate_continuation_source(args)
    original = args._source_continuation_manifest
    run_stage.prepare_isolated(args)
    assert run_stage.continuation_manifest(source, 4) == original
    assert run_stage.continuation_manifest(tmp_path / "work/mc/continue", 4) == original
    assert original["pending_action"]["action_id"] == "unknown"
    assert original["counters"]["actions"] == 4
    assert original["deadline_at"] == 12345


@pytest.mark.parametrize("mode", ["acceptance", "adaptive"])
def test_continuation_never_resets_world_or_changes_rules_and_resumes_before_s4(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(run_stage, "ensure_studio", lambda _a: None)
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _a: None)
    monkeypatch.setattr(run_stage, "stop_server", lambda _a: None)
    monkeypatch.setattr(run_stage, "start_server", lambda _a: object())
    monkeypatch.setattr(run_stage, "reset_world", lambda *_a, **_k: pytest.fail("世界不得重置"))
    monkeypatch.setattr(run_stage, "apply_world_rules", lambda *_a: pytest.fail("规则不得修改"))
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_a, **_k: True)
    monkeypatch.setattr(run_stage, "http_json", lambda url, payload=None, **_k: calls.append((url, payload)) or {})
    monkeypatch.setattr(run_stage, "wait_for_stage_result", lambda _a, stage, _t: (
        {"ok": True, "status": "done"}, [], {"stage_complete": True, "goal": {"status": "done", "goal_id": f"stage:{stage.lower()}"}}
    ))
    args = argparse.Namespace(studio="http://127.0.0.1:8874", server_dir=str(tmp_path), isolated_mode=True,
        continue_task=4, runs=1, difficulty="normal", stage_timeout=60, stage="S3", budget_mode=mode)
    result = run_stage.run_once(args, 1)
    assert result["ok"] is True
    assert calls == [("http://127.0.0.1:8874/api/run/resume", {"task_id": 4}),
                     ("http://127.0.0.1:8874/api/run/start", {"stage": "S4", **({"budget_mode": mode} if mode == "adaptive" else {})})]


def test_continuation_failed_s3_does_not_start_s4(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    calls = []
    for name in ("ensure_studio", "ensure_bridge", "stop_server"):
        monkeypatch.setattr(run_stage, name, lambda *_a: None)
    monkeypatch.setattr(run_stage, "start_server", lambda _a: object())
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_a, **_k: True)
    monkeypatch.setattr(run_stage, "http_json", lambda url, payload=None, **_k: calls.append((url, payload)) or {})
    monkeypatch.setattr(run_stage, "wait_for_stage_result", lambda *_a: ({"ok": False, "status": "blocked"}, [], {"goal": {}}))
    args = argparse.Namespace(studio="http://localhost", server_dir=str(tmp_path), isolated_mode=True,
        continue_task=4, runs=1, difficulty="normal", stage_timeout=60, stage="S3")
    assert run_stage.run_once(args, 1)["ok"] is False
    assert calls == [("http://localhost/api/run/resume", {"task_id": 4})]

def test_continuation_rejects_live_source_and_wal(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    source = _make_continuation_source(tmp_path / "work/mc/source")
    args = argparse.Namespace(isolate_from=str(source), continue_task=4)
    monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_k: True)
    with pytest.raises(SystemExit, match="端口仍被占用"):
        run_stage.validate_continuation_source(args)
    monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_k: False)
    (source / ".voxkin-studio/data/tasks.db-wal").write_bytes(b"pending")
    with pytest.raises(SystemExit, match="SQLite WAL"):
        run_stage.validate_continuation_source(args)


def test_continuation_detects_copy_or_source_change(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "port_open", lambda *_a, **_k: False)
    source = _make_continuation_source(tmp_path / "work/mc/source")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/voxkin.yaml").write_text("server: {}\n", encoding="utf8")
    args = argparse.Namespace(isolate_from=str(source), isolate_target="work/mc/continue", continue_task=4,
        isolate_port=26790, isolate_rcon_port=26791, isolate_studio_port=8874, host="127.0.0.1", rcon_password="voxkin")
    run_stage.validate_continuation_source(args)
    (source / "world/level.dat").write_bytes(b"changed after validation")
    with pytest.raises(SystemExit, match="不一致"):
        run_stage.prepare_isolated(args)
    assert not (tmp_path / "work/mc/continue").exists()


def test_natural_chain_stops_if_stage_result_lacks_acceptance(tmp_path, monkeypatch):
    calls = []
    for name in ("ensure_studio", "ensure_bridge", "stop_server", "start_server"):
        monkeypatch.setattr(run_stage, name, lambda *_: None)
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_a, **_k: True)
    monkeypatch.setattr(run_stage, "natural_observation", lambda *_: {"inventory": {}, "alive": True})
    monkeypatch.setattr(run_stage, "http_json", lambda url, payload, **_k: calls.append((url, payload)))
    monkeypatch.setattr(run_stage, "wait_for_stage_result", lambda *_: (
        {"ok": True, "status": "done"}, [], {"task_id": 1, "stage_complete": False},
    ))
    args = argparse.Namespace(
        natural_start=True, studio="http://127.0.0.1:8899", isolated_mode=True,
        server_dir=str(tmp_path), chain_s0_s6=True, stage="S0", stage_timeout=90,
        difficulty="normal", runs=1,
    )
    result = run_stage.run_once(args, 1)
    assert result["ok"] is False
    assert len(calls) == 1 and calls[0][1] == {"stage": "S0"}
    assert result["stages"][0]["stage_complete"] is False
    assert result["stages_not_started"] == ["S1", "S2", "S3", "S4", "S5", "S6"]


def survival_goal(task_id, status, *, actions=0, block_reason=None):
    return {"task_id": task_id, "status": status, "stage_complete": status == "done",
            "actions": actions, "block_reason": block_reason, "elapsed_s": 5.5,
            "started_at": 100.0, "finished_at": 105.5 if status == "done" else None}


def survival_status(phase, goals, stage, *, requested=True, required=()):
    focused = goals.get(stage) or {}
    task_id = focused.get("task_id")
    return {
        "stage": stage,
        "task_id": task_id,
        "running": focused.get("status") == "active",
        "goal": {"schema_version": 2, "status": focused.get("status"), "pending_action": {
            "action_id": "iron-mine", "tool": "mine_collect",
        }} if stage == "S3" and focused.get("status") == "active" else {},
        "survival": {"phase": phase, "survival_requested": requested, "goals": goals,
                     "survival_stage": stage, "survival_task_id": task_id, "required_stages": list(required)},
    }


def survival_args():
    args = run_stage.build_parser().parse_args([
        "--natural-start", "--chain-s0-s6", "--budget-mode", "adaptive", "--stage-timeout", "10", "--runs", "1",
    ])
    args.poll_interval_s = 0
    return args


def test_adaptive_natural_chain_keeps_paper_after_s2_defers_and_observes_s3(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from scripts.report_runtime_trials import stage_accounting

    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    lifecycle = []
    for name in ("ensure_studio", "ensure_bridge", "stop_server", "start_server"):
        monkeypatch.setattr(run_stage, name, lambda _args, name=name: lifecycle.append(name))
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *_a, **_k: True)
    monkeypatch.setattr(run_stage, "natural_observation", lambda _url: {"alive": True, "inventory": {}})
    monkeypatch.setattr(run_stage, "bridge_state", lambda _url: {"connected": True})
    monkeypatch.setattr(run_stage, "wait_for_stage_result",
                        lambda *_args: pytest.fail("自适应连跑不能用旧逐阶段调度"))
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(run_stage.time, "time", lambda: 106.0)
    early = {"S0": survival_goal(1, "done"), "S1": survival_goal(2, "done")}
    deferred = {**early, "S2": survival_goal(3, "deferred", actions=20, block_reason="wool_not_found")}
    later = {**deferred, "S3": survival_goal(4, "active", actions=2)}
    delivered = {**deferred, "S3": survival_goal(4, "done", actions=7)}
    statuses = iter([
        survival_status("survival", {**early, "S2": survival_goal(3, "active")}, "S2"),
        survival_status("survival_blocked", deferred, "S2"),
        survival_status("survival", later, "S3"),
        survival_status("survival_paused", delivered, "S3", requested=False),
    ])
    requests = []

    def http(url, payload=None, **_kwargs):
        requests.append((url.split("/api", 1)[1], payload))
        return next(statuses) if payload is None else {}

    monkeypatch.setattr(run_stage, "http_json", http)
    record = run_stage.run_once(survival_args(), 1)
    assert requests == [("/run/survival/start", {})] + [("/run/status?view=survival", None)] * 4
    assert lifecycle == ["ensure_studio", "ensure_bridge", "stop_server", "start_server"]
    assert record["status"] == "stopped" and record["ok"] is False
    assert record["stages_not_started"] == ["S4", "S5", "S6"]
    stages = {stage["stage"]: stage for stage in record["stages"]}
    assert stages["S2"]["status"] == "deferred" and stages["S2"]["task_id"] == 3
    assert stages["S2"]["ok"] is False and stages["S2"]["stage_complete"] is False
    iron = stages["S3"]
    assert iron["ok"] is True and iron["actions"] == 7
    assert iron["goal_finished_at"] == 105.5 and iron["stage_finished_at"] == 106.0
    database = tmp_path / "tasks.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, task_id, created_at, kind, payload)")
        connection.execute("INSERT INTO events VALUES (1, 4, 105.6, 'goal_done', ?)", (json.dumps({
            "goal_id": "stage:s3", "evidence": {"session_id": "paper", "revision": 90},
        }),))
        connection.commit()
    evidence = stage_accounting(database, iron["task_id"], iron["stage_started_at"], iron["duration_s"], {},
                                iron["stage_finished_at"])
    assert evidence["stage_completion_evidence"]["revision"] == 90
    blocked, active = record["survival_history"][1:3]
    assert blocked["phase"] == "survival_blocked"
    assert active["survival_stage"] == "S3" and active["goals"]["S3"]["status"] == "active"
    assert active["goals"]["S2"]["status"] == "deferred"


@pytest.mark.parametrize("s2", ["done", "deferred", "missing_acceptance"])
def test_adaptive_chain_requires_every_stage_acceptance(s2, monkeypatch):
    finished = {f"S{number}": survival_goal(number + 1, "done") for number in range(7)}
    if s2 == "deferred":
        finished["S2"] = survival_goal(3, "deferred")
    elif s2 == "missing_acceptance":
        del finished["S2"]["stage_complete"]
    terminal = survival_status("complete", finished, "S6", requested=False)
    monkeypatch.setattr(run_stage, "http_json", lambda _url, payload=None, **_kwargs: terminal if payload is None else {})
    monkeypatch.setattr(run_stage, "bridge_state",
                        lambda _url: pytest.fail("连续生存终态无需再检查桥接"))
    record = run_stage.run_adaptive_survival(survival_args(), 1, None)
    assert record["ok"] is (s2 == "done")
    assert record["stages"][2]["ok"] is (s2 == "done")
    assert sum(row["ok"] for row in record["stages"]) == (7 if s2 == "done" else 6)


@pytest.mark.parametrize("original_task", [True, False])
def test_adaptive_resume_preserves_task_and_earlier_deferred_stage(original_task, monkeypatch):
    args = survival_args()
    args.natural_start = args.chain_s0_s6 = False
    args.natural_resume = 9
    args._source_continuation_manifest = {"stage": "S5", "goal_status": "paused_by_user",
                                         "paused_at": 100, "hard_deadline_at": 150}
    returned_id = 9 if original_task else 11
    goals = {"S2": survival_goal(3, "deferred"), "S5": survival_goal(returned_id, "active")}
    statuses = iter([
        survival_status("survival", goals, "S5", required=("S2", "S5", "S6")),
        survival_status("complete", {"S2": survival_goal(3, "done"), "S5": survival_goal(returned_id, "done"),
                                     "S6": survival_goal(12, "done")},
                        "S6", requested=False, required=("S2", "S5", "S6")),
    ])
    calls = []

    def http(url, payload=None, **_kwargs):
        calls.append((url.split("/api", 1)[1], payload))
        return next(statuses) if payload is None else {}

    monkeypatch.setattr(run_stage, "http_json", http)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _url: {"connected": True})
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    record = run_stage.run_adaptive_survival(args, 1, None)
    assert calls[0] == ("/run/survival/start", {"task_id": 9})
    assert record["required_stages"] == ["S2", "S5", "S6"]
    assert record["outer_timeout_s"] == 30
    assert record["ok"] is original_task and record["stages"][1]["ok"] is original_task
    assert record["stages"][0]["task_id"] == 3 and record["stages"][0]["ok"] is True


def test_adaptive_survival_blocked_uses_runner_wall_limit_and_explicitly_stops_once(monkeypatch):
    args = survival_args()
    args.poll_interval_s = 1
    args.stage_timeout = 1
    now = [0.0]
    monkeypatch.setattr(run_stage.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(run_stage.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(run_stage, "bridge_state", lambda _url: {"connected": True, "ready": False})
    calls = []

    def http(url, payload=None, **_kwargs):
        if payload is not None:
            calls.append((url.split("/api", 1)[1], payload, now[0]))
            return {}
        return survival_status("survival_blocked", {"S2": survival_goal(3, "deferred")}, "S2")

    monkeypatch.setattr(run_stage, "http_json", http)
    record = run_stage.run_adaptive_survival(args, 1, None)
    assert calls == [("/run/survival/start", {}, 0.0), ("/run/stop", {}, 7.0)]
    assert record["status"] == "timeout" and record["duration_s"] == 7.0
    assert record["stages"][0]["stage_complete"] is False


@pytest.mark.parametrize("restart_budget", [0, 1])
def test_adaptive_survival_handles_owned_bridge_exit_while_goal_is_blocked(tmp_path, monkeypatch, restart_budget):
    old = FakeProcess(1, exitcode=17)
    replacement = FakeProcess(2)
    args = restart_args(tmp_path, old, budget=restart_budget)
    args.__dict__.update(vars(survival_args()))
    args.bridge_restarts = restart_budget
    blocked = survival_status("survival_blocked", {"S2": survival_goal(3, "deferred")}, "S2")
    paused = survival_status("survival_paused", {"S2": survival_goal(3, "deferred")}, "S2", requested=False)
    states = iter([blocked, blocked, paused])
    calls = []

    def http(url, payload=None, **_kwargs):
        calls.append((url.split("/api", 1)[1], payload))
        if payload is not None:
            return {}
        if len(calls) == 2 and restart_budget:
            raise OSError("Core temporarily unavailable")
        return next(states)

    bridge = iter([{"connected": False}, {"connected": False}, {"connected": True}])
    monkeypatch.setattr(run_stage, "http_json", http)
    monkeypatch.setattr(run_stage, "bridge_state", lambda _url: next(bridge))
    monkeypatch.setattr(run_stage.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "v24.test")
    monkeypatch.setattr(run_stage.subprocess, "Popen", lambda *_a, **_kw: replacement)

    record = run_stage.run_adaptive_survival(args, 1, None)

    assert record["status"] == ("stopped" if restart_budget else "bridge_unavailable")
    assert record["stages"][0]["status"] == "deferred"
    assert args._bridge_restart_history[0]["restarted"] is bool(restart_budget)
    assert all(path != "/run/stop" for path, _payload in calls)


@pytest.mark.parametrize(("flags", "uses_player_idle"), [
    (["--natural-start", "--chain-s0-s6", "--budget-mode", "adaptive"], True),
    (["--natural-resume", "5", "--budget-mode", "adaptive"], True),
    (["--natural-start", "--chain-s0-s6"], False),
    (["--natural-resume", "5"], False),
    (["--natural-start", "--stage", "S5", "--budget-mode", "adaptive"], False),
    (["--saved-world-fixture", "--stage", "S5", "--budget-mode", "adaptive"], False),
    (["--chain-s0-s6", "--budget-mode", "adaptive"], False),
])
def test_player_idle_enabled_for_adaptive_natural_chain_only(tmp_path, monkeypatch, flags, uses_player_idle):
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config/voxkin.yaml").write_text("interaction:\n  player_idle_enabled: false\n", encoding="utf-8")
    args = run_stage.build_parser().parse_args(flags)
    config = run_stage.create_isolated_studio_config(tmp_path / "studio", 8766,
                                                     player_idle=run_stage.uses_survival_scheduler(args))
    isolated = run_stage.yaml.safe_load(config.read_text(encoding="utf-8"))
    assert isolated["interaction"]["player_idle_enabled"] is uses_player_idle


def test_saved_world_fixture_copies_dimensions_without_reusing_the_task_ledger(natural_resume, monkeypatch):
    source, source_database, _ = natural_resume
    monkeypatch.setattr(run_stage, "read_natural_seed", lambda *_: "20261022")
    args = run_stage.build_parser().parse_args([
        "--saved-world-fixture", "--stage", "S5", "--isolate-from", str(source),
        "--isolate-target", "work/mc/s5_fixture",
    ])
    original = source_database.read_bytes()
    (source / "world/session.lock").write_bytes(b"closed session")
    run_stage.prepare_isolated(args)
    target = Path(args.server_dir)
    assert args.natural_seed == "20261022"
    assert run_stage.stages_for(args) == ("S5",)
    for name in ("world", "world_nether", "world_the_end"):
        assert (target / name / "level.dat").read_bytes() == (source / name / "level.dat").read_bytes()
    assert not (target / "world/session.lock").exists()
    assert not (target / ".voxkin-studio/data/tasks.db").exists()
    assert source_database.read_bytes() == original


def test_saved_world_fixture_rejects_continuous_natural_acceptance(monkeypatch):
    args = run_stage.build_parser().parse_args([
        "--saved-world-fixture", "--chain-s0-s6", "--isolate-from", "source", "--isolate-target", "target",
    ])
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda _self: args)
    with pytest.raises(SystemExit, match="只能运行单个阶段"):
        run_stage.main()


def test_fault_fixture_commands_require_the_runner_owned_isolation(monkeypatch):
    args = argparse.Namespace(
        fixture_command=["gamerule doMobSpawning false"], saved_world_fixture=True, isolated_mode=True,
        host="127.0.0.1", rcon_port=26789, rcon_password="fixture-only",
    )
    calls = []
    monkeypatch.setattr(run_stage, "rcon", lambda *a: calls.append(a) or "changed")
    with pytest.raises(SystemExit, match="自有的隔离存档副本"):
        run_stage.prepare_fault_fixture(args)
    assert calls == []
    args._natural_run_token = "owned"
    args._isolated_server_process = argparse.Namespace(poll=lambda: None)
    assert run_stage.prepare_fault_fixture(args)[0]["paper_response"] == "changed"
    assert calls == [("127.0.0.1", 26789, "fixture-only", "gamerule doMobSpawning false")]


def test_natural_chain_rejects_pre_stage_fault_injection(monkeypatch):
    args = run_stage.build_parser().parse_args([
        "--natural-start", "--chain-s0-s6", "--fixture-command", "gamerule doMobSpawning false",
    ])
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda _self: args)
    with pytest.raises(SystemExit, match="故障布置需要存档复现模式"):
        run_stage.main()
