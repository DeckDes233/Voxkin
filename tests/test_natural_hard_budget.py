from __future__ import annotations

import json

import pytest

from scripts import run_stage
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.player_idle import PlayerIdle
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore


@pytest.mark.asyncio
async def test_hard_budget_remains_terminal_across_world_changes_stop_and_resume(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("准备工具", "S0")
    goal = goal_for_stage("S0", budget_mode="adaptive")
    world = {
        "session_id": "world", "revision": 1, "ready": True, "alive": True, "health": 20, "food": 20,
        "dimension": "overworld", "position": {"x": 0, "y": 64, "z": 0}, "is_day": True, "inventory": {},
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }
    clock = [0.0]

    async def unexpected_dispatch(*args, **kwargs):
        pytest.fail("硬预算已耗尽，不能派发动作")

    runtime = GoalRuntime(goal, store, unexpected_dispatch, lambda: world)
    checkpoint = runtime._new_state()
    checkpoint["counters"]["actions"] = checkpoint["budget"]["hard_actions"]
    checkpoint["survival_plan"] = {"start_stage": "S0", "tasks": {"S0": task.id}}
    store.save_goal_state(task.id, checkpoint)

    runs = RunManager(unexpected_dispatch, lambda: world, None, store, tmp_path / "runs")
    player = PlayerIdle(None, runs, lambda: world, lambda: 0, clock=lambda: clock[0])
    await player.start_survival(task_id=task.id)
    await player.tick()
    await runs.wait()

    persisted = store.load_goal_state(task.id)
    assert persisted["status"] == "blocked" and persisted["block_reason"] == "budget_hard_limit"
    assert persisted["deadline_at"] == checkpoint["deadline_at"]
    assert persisted["counters"]["actions"] == checkpoint["counters"]["actions"]

    for revision in range(2, 7):
        clock[0] += 601
        world.update(revision=revision, is_day=bool(revision % 2), health=20 - revision)
        await player.tick()
    assert player.status()["phase"] == "survival_blocked"
    assert player.status()["survival_requested"] is False
    assert not runs.running

    runs.request_stop()
    with pytest.raises(ValueError, match="预算已用完"):
        await runs.resume(task.id)
    restarted = PlayerIdle(None, runs, lambda: world, lambda: 0, clock=lambda: clock[0])
    assert (await restarted.start_survival(task_id=task.id))["survival_requested"] is False
    await restarted.tick()

    assert store.get_task(task.id).status == "blocked"
    assert store.load_goal_state(task.id) == persisted
    assert [event["kind"] for event in store.events(task.id)].count("goal_recovery_started") == 1
    await runs.close()


def test_natural_runner_finishes_with_report_and_normal_cleanup_on_hard_budget(tmp_path, monkeypatch):
    args = run_stage.build_parser().parse_args([
        "--natural-start", "--chain-s0-s6", "--budget-mode", "adaptive", "--runs", "1",
        "--output", str(tmp_path / "result.json"),
    ])
    args.isolated_mode = True
    args.isolated_studio_dir = tmp_path / "studio"
    args.natural_seed = "1"
    lifecycle = []
    calls = []
    hard = {
        "task_id": 3, "status": "blocked", "stage_complete": False, "block_reason": "budget_hard_limit",
        "detail": "达到任务硬上限", "actions": 384, "elapsed_s": 5,
    }

    def fake_http(url, payload=None, **kwargs):
        calls.append((url.split("/api", 1)[1], payload))
        if payload is not None:
            return {}
        return {
            "task_id": 3,
            "stage": "S2",
            "survival": {
                "phase": "survival_blocked", "survival_requested": True, "survival_task_id": 3,
                "goals": {"S2": hard},
            },
        }

    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "http_json", fake_http)
    monkeypatch.setattr(run_stage, "ensure_studio", lambda _args: "studio")
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _args: None)
    monkeypatch.setattr(run_stage, "start_server", lambda _args: object())
    monkeypatch.setattr(run_stage, "stop_server", lambda _args: lifecycle.append("paper_stop"))
    monkeypatch.setattr(run_stage, "stop_owned_bridge_processes", lambda _args: lifecycle.append("bridge_stop") or [])
    monkeypatch.setattr(run_stage, "stop_process", lambda process: lifecycle.append(process + "_stop"))
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda *args, **kwargs: True)
    monkeypatch.setattr(run_stage, "natural_observation", lambda _url: {})
    monkeypatch.setattr(run_stage, "node_version", lambda _node: "fixture")
    monkeypatch.setattr(run_stage, "natural_trial_evidence", lambda *_args: {})
    monkeypatch.setattr(run_stage, "bridge_state", lambda _url: pytest.fail("硬终态应直接结束轮询"))

    run_stage.run_configured_stages(args)
    report = json.loads(args.output.read_text(encoding="utf-8"))
    assert calls == [("/run/survival/start", {}), ("/run/status?view=survival", None)]
    assert lifecycle == ["paper_stop", "paper_stop", "bridge_stop", "studio_stop"]
    assert report["cleanup_errors"] == []
    record = report["records"][0]
    assert record["status"] == "blocked" and record["block_reason"] == "budget_hard_limit"
    assert record["ok"] is False and record["stages"][0]["task_id"] == 3
