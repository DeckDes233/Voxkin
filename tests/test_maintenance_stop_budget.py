from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
import pytest

from test_run_stage_isolation import natural_resume, run_stage
from voxkin.agent import run_manager
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.tasks import TaskStore
from voxkin.server import StudioServer


def unresolved_strip_mine():
    return {
        "action_id": "strip-mine-before-stop",
        "tool": "strip_mine",
        "effect_class": "non_replayable",
        "status": "partial",
        "terminal_saved": True,
        "receipt_confirmed": True,
        "reason": "下探段证据不足",
    }


@pytest.mark.parametrize("already_stopped", [False, True])
async def test_maintenance_stop_does_not_extend_blocked_action_budget(tmp_path, monkeypatch, already_stopped):
    stopped, resumed = 10_000.0, 10_300.0
    soft_deadline, hard_deadline = 10_200.0, 11_000.0
    clock = SimpleNamespace(time=lambda: stopped)
    monkeypatch.setattr(run_manager, "time", clock)
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    world = {
        "ready": True, "alive": True, "health": 20, "food": 20, "inventory": {},
        "position": {"x": 0, "y": 64, "z": 0}, "dimension": "overworld",
        "session_id": "resumed-session", "world_id": "saved-world", "revision": 2,
    }
    goal = goal_for_stage("S4", budget_mode="adaptive")
    saved = GoalRuntime(goal, store, None, lambda: world)._new_state()
    initialize_monitor(saved)
    saved.update(
        status="blocked", block_reason="interrupted_non_replayable_action:strip_mine",
        deadline_at=soft_deadline, pending_action=None, unresolved_action=unresolved_strip_mine(),
        recovery={"reason": "unresolved_non_replayable_action", "needs_reconcile": False},
    )
    saved["autonomy"].update(phase="PROGRESSING", reason="s4_verified_ledge_bypass",
                             hard_deadline_at=hard_deadline, dispatches=30)
    saved["counters"]["actions"] = 26
    if already_stopped:
        saved.update(status="paused_by_user", paused_at=stopped, block_reason="目标由用户停止")
    store.save_goal_state(task.id, saved, task_status="cancelled" if already_stopped else "blocked")

    manager = run_manager.RunManager(
        dispatch=lambda *args: pytest.fail("未对账动作不能重发"), state_provider=lambda: world,
        announce=None, store=store, runs_dir=tmp_path / "runs",
    )
    dispatcher = SimpleNamespace(connected=True, state_snapshot=lambda: world, state_age_s=lambda: 0)
    server = StudioServer(SimpleNamespace(run_manager=manager, dispatcher=dispatcher), tmp_path / "config.yaml")
    try:
        async with TestClient(TestServer(server.build())) as client:
            if not already_stopped:
                assert (await client.post("/api/run/stop", json={})).status == 200
                paused = store.load_goal_state(task.id)
                assert paused["status"] == "paused_by_user"
                assert paused["paused_at"] == stopped
                assert paused["unresolved_action"] == saved["unresolved_action"]
            clock.time = lambda: resumed
            response = await client.post("/api/run/resume", json={"task_id": task.id})
            assert response.status == 200
            result = await manager.wait()
        persisted = store.load_goal_state(task.id)
        assert result["result"]["status"] == "blocked"
        assert persisted["autonomy"]["hard_deadline_at"] == hard_deadline
        assert persisted["deadline_at"] == soft_deadline
        assert persisted["autonomy"]["dispatches"] == 30
        assert persisted["counters"]["actions"] == 26
        assert persisted["unresolved_action"] == saved["unresolved_action"]
    finally:
        await manager.close()
        store.close()


@pytest.mark.parametrize("remaining", [-60, 60])
def test_natural_resume_uses_remaining_wall_budget_for_maintenance_stop(natural_resume, monkeypatch, remaining):
    import json
    import sqlite3

    _, db, args = natural_resume
    now = 1800
    with sqlite3.connect(db) as connection:
        saved = json.loads(connection.execute("SELECT payload FROM goal_states").fetchone()[0])
        connection.execute("UPDATE tasks SET stage='S4'")
        saved.update(goal_id="stage:s4", pending_action=None, unresolved_action=unresolved_strip_mine())
        saved["autonomy"].update(phase="PROGRESSING", reason="s4_verified_ledge_bypass", hard_deadline_at=now + remaining)
        connection.execute("UPDATE goal_states SET payload=?", (json.dumps(saved),))
    monkeypatch.setattr(run_stage.time, "time", lambda: now)
    if remaining < 0:
        with pytest.raises(SystemExit, match="剩余预算"):
            run_stage.validate_natural_resume_source(args)
        return
    run_stage.validate_natural_resume_source(args)
    assert run_stage.stage_outer_timeout(args, "S4") == remaining + run_stage.STAGE_FINISH_GRACE_S
