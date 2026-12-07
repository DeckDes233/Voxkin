from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.agent.actions import ActionError


def modern_state(inventory: dict[str, int] | None = None, *, revision: int = 1) -> dict:
    return {
        "session_id": "world-1",
        "revision": revision,
        "ready": True,
        "alive": True,
        "health": 20,
        "food": 12,
        "position": {"x": 0, "y": 64, "z": 0},
        "dimension": "overworld",
        "is_day": True,
        "inventory": dict(inventory or {}),
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }


def test_run_manager_completes_s0(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = modern_state()
    inventory: dict[str, int] = state["inventory"]
    messages: list[str] = []

    async def dispatch(tool: str, arguments: dict, timeout_s: float = 0, **kwargs) -> str:
        if tool == "mine_collect":
            inventory["oak_log"] = 4
        elif tool == "craft":
            inventory[arguments["item"]] = int(arguments.get("count", 1))
        state["revision"] += 1
        return "ok"

    async def announce(text: str) -> None:
        messages.append(text)

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: state,
        announce=announce,
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        await manager.start("S0")
        status = await manager.wait()
        assert status["running"] is False
        assert status["result"]["ok"] is True
        assert status["result"]["steps_done"] == 2
        assert inventory["wooden_pickaxe"] == 1
        assert messages[-1] == "目标「木头与工作台」已由当前观察验收完成。"

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("manual_resume", [True, False])
async def test_resume_preserves_budget_after_shutdown_at_start(tmp_path, manual_resume):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = modern_state({"wooden_pickaxe": 1, "crafting_table": 1})

    def manager():
        return RunManager(lambda *a, **kw: pytest.fail("目标已满足"), lambda: state,
                          lambda text: asyncio.sleep(0), store, runs_dir=tmp_path / "runs")

    first = manager()
    started = await first.start("S0", budget_mode="adaptive")
    assert started["action_budget"]["mode"] == "adaptive"
    assert started["action_budget"]["limit"] == 24
    await first.close()

    restarted = manager()
    if manual_resume:
        await restarted.resume(started["task_id"])
    else:
        assert restarted.on_state_update(state)
    finished = await restarted.wait()
    assert finished["stage_complete"] and finished["result"]["ok"]
    assert finished["action_budget"]["mode"] == "adaptive"
    assert finished["goal"]["progress_watchdog"]["action_limit"] == finished["action_budget"]["limit"]


@pytest.mark.asyncio
async def test_explicit_resume_persists_active_task_before_core_restart(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    task = store.create_task("S0", "S0", initial_goal_state={"status": "paused_by_user"})
    store.set_status(task.id, "cancelled")
    world = modern_state()

    async def dispatch(tool, arguments, timeout_s=0, **kwargs):
        if tool == "mine_collect":
            world["inventory"]["oak_log"] = 4
        elif tool == "craft":
            world["inventory"][arguments["item"]] = int(arguments.get("count", 1))
        world["revision"] += 1
        return "ok"

    def manager(task_store):
        return RunManager(dispatch, lambda: world, lambda text: asyncio.sleep(0), task_store,
                          runs_dir=tmp_path / "runs")

    first = manager(store)
    assert not first.on_state_update(world)
    await first.resume(task.id)
    snapshot = tmp_path / "restarted.db"
    # 复制尚未正常关闭时的持久状态，模拟进程突然退出。
    with sqlite3.connect(path) as source, sqlite3.connect(snapshot) as target:
        source.backup(target)
    await first.close()
    store.close()

    reopened = TaskStore(snapshot)
    reopened.initialize()
    restarted = manager(reopened)
    assert reopened.get_task(task.id).status == "active"
    assert restarted.on_state_update(world)
    result = await asyncio.wait_for(restarted.wait(), 8)
    assert result["task_id"] == task.id and result["stage_complete"]
    assert world["inventory"]["crafting_table"] == 1
    await restarted.close()
    reopened.close()


@pytest.mark.asyncio
async def test_latest_goal_keeps_the_pending_shelter_checkpoint_after_completion_and_restart(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    shelter = store.create_task("准备过夜", "S2", initial_goal_state={
        "status": "blocked", "block_reason": "budget_recovery_exhausted",
    })
    store.set_status(shelter.id, "blocked")
    plan = {"start_stage": "S2", "tasks": {"S2": shelter.id}}
    world = modern_state({"iron_pickaxe": 1, "iron_sword": 1, "shield": 1, "bucket": 1})

    def manager(task_store):
        return RunManager(lambda *a, **kw: pytest.fail("铁装已满足"), lambda: world,
                          lambda text: asyncio.sleep(0), task_store, runs_dir=tmp_path / "runs")

    first = manager(store)
    started = await first.start("S3", budget_mode="adaptive", survival_plan=plan)
    assert (await first.wait())["stage_complete"]
    assert store.load_goal_state(started["task_id"])["survival_plan"] == plan
    await first.close()
    store.close()

    reopened = TaskStore(path)
    reopened.initialize()
    restored = manager(reopened).survival_checkpoint(shelter.id)
    assert restored["goal_status"] == "blocked"
    assert restored["goal"]["survival_plan"] == {
        "start_stage": "S2", "tasks": {"S2": shelter.id, "S3": started["task_id"]},
    }
    reopened.close()


@pytest.mark.asyncio
async def test_iron_goal_yields_at_action_boundary_when_shelter_gains_a_new_option(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    previous = modern_state()
    shelter = store.create_task("准备过夜", "S2", initial_goal_state={
        "stage": "S2", "status": "blocked", "block_reason": "budget_recovery_exhausted",
        "autonomy": {"objective": "wool", "hard_deadline_at": time.time() + 60},
        "progress_watchdog": {"session_id": "world-1", "revision": 1, "milestone_peaks": {"wool": 0, "bed": 0}},
        "last_observation": previous,
    })
    store.set_status(shelter.id, "blocked")
    world = modern_state({"iron_ingot": 2, "crafting_table": 1}, revision=2)
    plan = {"start_stage": "S2", "tasks": {"S2": shelter.id}}
    manager = RunManager(lambda *a, **kw: pytest.fail("铁装应先在动作边界交回控制"), lambda: world,
                         lambda text: asyncio.sleep(0), store, runs_dir=tmp_path / "runs")
    started = await manager.start("S3", budget_mode="adaptive", survival_plan=plan)
    status = await manager.wait()
    assert status["goal_status"] == "waiting"
    assert status["blocked_reason"] == "survival_shelter_ready"
    assert status["action_budget"]["used"] == 0
    assert status["goal"]["survival_plan"] == plan
    assert store.get_task(shelter.id).status == "blocked"
    assert not manager.on_state_update(world)
    assert manager.current_task_id == started["task_id"]
    await manager.close()
    store.close()


def test_status_reports_absolute_adaptive_limit_after_extensions(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("采钻", "S4", initial_goal_state={
        "budget": {"mode": "adaptive", "max_actions": 24},
        "counters": {"actions": 122},
        "progress_watchdog": {"action_limit": 143},
    })
    manager = RunManager(lambda *args: asyncio.sleep(0), modern_state, lambda text: asyncio.sleep(0), store)
    status = manager.status()
    assert status["task_id"] == task.id
    assert status["action_budget"] == {"mode": "adaptive", "used": 122, "limit": 143, "deadline_at": None}


def test_respawn_does_not_automatically_resume_unrelated_old_task(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    old_task = store.create_task("S0", stage="S0")
    store.save_checkpoint(old_task.id, 0, {"status": "dead"})
    store.set_status(old_task.id, "dead")
    calls: list[str] = []

    async def dispatch(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "unexpected"

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: {
            "alive": True,
            "health": 20,
            "position": {"x": 0, "y": 64, "z": 0},
            "inventory": {"oak_log": 4},
        },
        announce=lambda text: asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        manager.on_respawn({"alive": True, "health": 20})
        await asyncio.sleep(0)
        assert manager._death_task is None
        assert calls == []
        assert store.get_task(old_task.id).status == "dead"

    asyncio.run(scenario())


def test_run_manager_reconciles_world_when_resuming_without_checkpoint(
    tmp_path: Path,
) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S0", stage="S0")
    store.set_status(task.id, "failed")
    inventory = {
        "oak_log": 4,
        "oak_planks": 12,
        "crafting_table": 1,
        "stick": 4,
        "wooden_pickaxe": 1,
    }
    calls: list[str] = []

    async def dispatch(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "ok"

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: modern_state(inventory),
        announce=lambda text: asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        await manager.resume(task.id)
        result = await manager.wait()
        assert result["result"]["ok"] is True
        assert calls == []
        assert store.load_goal_state(task.id)["status"] == "done"

    asyncio.run(scenario())


def test_run_manager_persists_forced_cancellation(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = modern_state()

    async def dispatch(tool: str, arguments: dict, timeout_s: float = 0, **kwargs) -> str:
        await asyncio.Event().wait()
        return "unreachable"

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: state,
        announce=lambda text: asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        status = await manager.start("S0")
        task_id = status["task_id"]
        await asyncio.sleep(0.01)
        assert manager._task is not None
        manager.request_stop()
        manager._task.cancel()
        result = await manager.wait()
        assert result["result"]["status"] == "cancelled"
        assert store.get_task(task_id).status == "cancelled"
        goal_state = store.load_goal_state(task_id)
        assert goal_state["status"] == "paused_by_user"
        assert goal_state["pending_action"]["status"] == "unknown"

    asyncio.run(scenario())


@pytest.mark.parametrize("timestamp_key", ["updated_at", "paused_at"])
def test_resume_preserves_unused_budget_after_an_overnight_pause(tmp_path, timestamp_key):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S0", stage="S0")
    paused = time.time() - 86400
    store.save_goal_state(task.id, {"status": "paused_by_user", timestamp_key: paused, "deadline_at": paused + 45,
                                    "counters": {"actions": 7}})
    state = modern_state({"wooden_pickaxe": 1, "crafting_table": 1})
    manager = RunManager(dispatch=lambda *args: pytest.fail("目标已满足"), state_provider=lambda: state,
                         announce=lambda text: asyncio.sleep(0), store=store, runs_dir=tmp_path / "runs")

    async def scenario():
        before = time.time()
        await manager.resume(task.id)
        result = await manager.wait()
        saved = store.load_goal_state(task.id)
        assert result["stage_complete"] and saved["counters"]["actions"] == 7
        assert before + 45 <= saved["deadline_at"] <= time.time() + 45

    asyncio.run(scenario())


@pytest.mark.parametrize(("reason", "phase", "suspended"), [
    ("", "PROGRESSING", False),
    ("budget_recovery_exhausted", "STAGNATING", False),
    ("budget_recovery_exhausted", "SUSPENDED", True),
    ("budget_recovery_exhausted", None, True),
])
def test_explicit_resume_freezes_time_only_for_an_active_player_pause(tmp_path, reason, phase, suspended):
    from voxkin.agent.goal_runtime import GoalRuntime
    from voxkin.agent.goals import goal_for_stage
    from voxkin.agent.progress_monitor import initialize_monitor

    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    goal = goal_for_stage("S4", budget_mode="adaptive")
    world = modern_state({"diamond_pickaxe": 1} if not suspended else {})
    runtime = GoalRuntime(goal, store, None, lambda: world)
    now = time.time()
    paused = now - 86400
    checkpoint = runtime._new_state()
    initialize_monitor(checkpoint)
    checkpoint.update(status="paused_by_user", paused_at=paused, deadline_at=paused + 45)
    checkpoint["counters"]["actions"] = 24
    checkpoint["autonomy"].update(phase=phase, reason=reason,
                                   hard_deadline_at=paused + 80, dispatches=27)
    store.save_goal_state(task.id, checkpoint, task_status="cancelled")
    manager = RunManager(dispatch=lambda *args: pytest.fail("不能凭暂停延长硬截止后再派发"),
                         state_provider=lambda: world, announce=None, store=store, runs_dir=tmp_path / "runs")

    async def scenario():
        before = time.time()
        await manager.resume(task.id)
        result = await asyncio.wait_for(manager.wait(), timeout=3)
        saved = store.load_goal_state(task.id)
        assert saved["counters"]["actions"] == 24 and saved["autonomy"]["dispatches"] == 27
        if suspended:
            assert result["result"]["block_reason"] == "budget_hard_limit"
            assert saved["deadline_at"] == paused + 45
            assert saved["autonomy"]["hard_deadline_at"] == paused + 80
        else:
            assert result["stage_complete"]
            assert before + 80 <= saved["autonomy"]["hard_deadline_at"] <= time.time() + 81
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("status", "block_reason", "phase", "reason"), [
    ("blocked", "budget_hard_limit", "SUSPENDED", "budget_hard_limit"),
    ("blocked", "", "SUSPENDED", "budget_hard_limit"),
    ("paused_by_user", "目标由用户停止", "SUSPENDED", "budget_hard_limit"),
    ("paused_by_user", "目标由用户停止", "EXHAUSTED", ""),
])
def test_stop_then_explicit_resume_preserves_hard_budget_verdict(tmp_path, status, block_reason, phase, reason):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    now = time.time()
    checkpoint = {
        "status": status, "block_reason": block_reason, "deadline_at": now - 60, "paused_at": now - 3600,
        "autonomy": {"phase": phase, "reason": reason, "hard_deadline_at": now - 30, "dispatches": 27},
        "counters": {"actions": 24, "attempts": {"s4:descend:4:41": 1}},
    }
    store.save_goal_state(task.id, checkpoint, task_status="blocked" if status == "blocked" else "cancelled")
    manager = RunManager(dispatch=lambda *args: pytest.fail("硬终态不得再次派发"), state_provider=modern_state,
                         announce=None, store=store, runs_dir=tmp_path / "runs")

    async def scenario():
        await manager.stop()
        with pytest.raises(ValueError, match="累计动作或时限预算已用完"):
            await manager.resume(task.id)
        assert store.load_goal_state(task.id) == checkpoint
        assert not manager.running
        await manager.close()

    asyncio.run(scenario())


def test_run_manager_rejects_unknown_stage(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    manager = RunManager(
        dispatch=lambda tool, arguments: asyncio.sleep(0, result="ok"),
        state_provider=lambda: {},
        announce=lambda text: asyncio.sleep(0),
        store=store,
    )

    async def scenario() -> None:
        with pytest.raises(KeyError):
            await manager.start("S9")

    asyncio.run(scenario())


def test_run_manager_status_reads_stage_event_from_current_task(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S6", stage="S6")
    manager = RunManager(
        dispatch=lambda tool, arguments: asyncio.sleep(0, result="ok"),
        state_provider=lambda: modern_state(),
        announce=lambda text: asyncio.sleep(0),
        store=store,
    )
    manager._stage = "S6"
    manager._task_id = task.id

    assert manager.status()["stage_complete"] is False

    store.log_event(task.id, "goal_event", {"event": "ender_dragon_killed"})

    assert manager.status()["stage_complete"] is True


def test_run_manager_restores_completed_stage_status_after_restart(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S6", stage="S6")
    store.log_event(
        task.id,
        "goal_event",
        {"event": "ender_dragon_killed", "evidence": "dragon_health_zero"},
    )
    store.save_checkpoint(task.id, 6, {"detail": "阶段完成"})
    store.set_status(task.id, "done")
    manager = RunManager(
        dispatch=lambda tool, arguments: asyncio.sleep(0, result="ok"),
        state_provider=lambda: modern_state(),
        announce=lambda text: asyncio.sleep(0),
        store=store,
    )

    status = manager.status()

    assert status["task_id"] == task.id
    assert status["stage"] == "S6"
    assert status["stage_complete"] is True
    assert status["result"] == {
        "ok": True,
        "status": "done",
        "cursor": 6,
        "detail": "阶段完成",
    }


@pytest.mark.asyncio
async def test_resume_s6_accepts_dragon_evidence_before_recent_progress(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S6", stage="S6")
    store.log_event(task.id, "goal_event", {"event": "ender_dragon_killed"})
    with sqlite3.connect(store.path) as history:
        history.executemany(
            "insert into events (task_id, kind, created_at) values (?, 'goal_action_progress', 0)",
            ((task.id,) for _ in range(10001)),
        )
    history.close()

    async def dispatch(*args, **kwargs):
        pytest.fail("已有末影龙击杀证据，不应再派发动作")

    manager = RunManager(dispatch, modern_state, lambda _: asyncio.sleep(0), store, tmp_path)
    await manager.resume(task.id)
    status = await manager.wait()
    assert status["stage_complete"] is True
    assert status["goal_status"] == "done"
    store.close()


def test_run_manager_resumes_latest_checkpointed_task(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S0", stage="S0")
    store.save_checkpoint(task.id, 1, {"reason": "bridge restarted"})
    store.set_status(task.id, "cancelled")
    inventory = {"oak_log": 4, "oak_planks": 12, "crafting_table": 1, "stick": 4}
    calls: list[str] = []
    state = modern_state()
    state["inventory"].update(inventory)
    inventory = state["inventory"]

    async def dispatch(tool: str, arguments: dict, timeout_s: float = 0, **kwargs) -> str:
        calls.append(tool)
        inventory[arguments["item"]] = int(arguments.get("count", 1))
        state["revision"] += 1
        return "ok"

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: state,
        announce=lambda text: asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        status = await manager.resume()
        assert status["task_id"] == task.id
        result = await manager.wait()
        assert result["result"]["ok"] is True
        assert result["result"]["steps_done"] == 2
        assert calls == ["craft"]
        assert store.get_task(task.id).status == "done"

    asyncio.run(scenario())


def test_death_recovery_skips_completed_collect_step_and_continues(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = modern_state()
    calls: list[str] = []
    first = {"value": True}
    messages: list[str] = []
    manager_holder: dict[str, RunManager] = {}

    async def dispatch(tool: str, arguments: dict, timeout_s: float = 0, **kwargs) -> str:
        calls.append(tool)
        if first["value"]:
            first["value"] = False
            state["alive"] = False
            state["health"] = 0
            manager_holder["manager"].on_death(
                {"health": 0, "session_id": "world-1", "revision": state["revision"]}
            )
            raise ActionError("角色死亡", status="dead", action_id=kwargs.get("action_id", ""))
        item = arguments["item"]
        state["inventory"][item] = int(arguments.get("count", 1))
        state["revision"] += 1
        return "ok"

    async def announce(text: str) -> None:
        messages.append(text)

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: state,
        announce=announce,
        store=store,
        runs_dir=tmp_path / "runs",
    )
    manager_holder["manager"] = manager

    async def scenario() -> None:
        started = await manager.start("S0")
        task_id = started["task_id"]
        dead = await manager.wait()
        assert dead["result"]["status"] == "dead"
        assert store.get_task(task_id).status == "dead"
        assert store.resume_cursor(task_id) == 0

        state["alive"] = True
        state["health"] = 20
        state["inventory"]["oak_log"] = 4
        state["revision"] += 1
        manager.on_respawn(state)
        await asyncio.sleep(0.02)
        await manager.wait()

        assert calls == ["mine_collect", "craft", "craft", "craft", "craft"]
        assert store.get_task(task_id).status == "done"
        assert any(event["kind"] == "goal_recovery_started" for event in store.events(task_id))

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("death_source", ["current", "rotated", "old_revision", "other_session", "stopped",
                                           "rotated_old_revision", "rotated_other_session", "rotated_missing_revision",
                                           "rotated_not_dead", "rotated_stopped", "rotated_after_prior_death",
                                           "rotated_while_already_dead", "rotated_without_first_ready", "rotated_waiting_task"])
async def test_s5_safety_handoff_retains_task_ownership_until_respawn(tmp_path: Path, death_source: str) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    state = modern_state({"iron_sword": 1, "shield": 1, "iron_pickaxe": 1, "cooked_beef": 1}, revision=51)
    state.update(food=10, health=12, time=6000)
    recovered = asyncio.Event()
    calls = []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, state["session_id"], state["revision"]))
        if len(calls) == 1:
            state.update(revision=55, ready=False, health=0.864,
                         executor={**state["executor"], "safety_handoff_pending": True})
            raise ActionError("等待安全执行权", status="blocked", action_id=action_id, receipt_confirmed=True,
                              data={"observation": dict(state),
                                    "admission": {"started": False, "retryable": True,
                                                  "reason": "stale_observation", "source": "bridge"}})
        recovered.set()
        await asyncio.Event().wait()

    manager = RunManager(dispatch, lambda: state, lambda _: asyncio.sleep(0), store, runs_dir=tmp_path / "runs")
    try:
        task_id = (await manager.start("S5", budget_mode="adaptive"))["task_id"]
        await manager.wait()
        assert not manager.running
        parked = store.load_goal_state(task_id)
        assert parked["status"] == "waiting"
        assert parked["recovery"]["reason"] == "safety_handoff"
        assert parked["recovery"]["baseline_revision"] == 55
        assert calls == [("eat_if_hungry", "world-1", 51)]

        prior_respawn = None
        if death_source in {"rotated_after_prior_death", "rotated_while_already_dead", "rotated_without_first_ready"}:
            prior_respawn = {"lifecycle_id": "first-death", "session_id": "world-1", "revision": 1}
            parked["pending_respawn"] = prior_respawn
            if death_source == "rotated_while_already_dead":
                parked["status"] = "dead"
            else:
                parked["last_observation"]["session_id"] = "before-first-death"
            if death_source == "rotated_without_first_ready":
                parked["recovery"]["baseline_revision"] = 1
            store.save_goal_state(task_id, parked, task_status="dead")
        if death_source == "rotated_waiting_task":
            store.set_status(task_id, "waiting")
        if death_source.endswith("stopped"):
            manager.request_stop()
        death = {**state, "alive": False, "health": 0, "lifecycle_id": "skeleton-death",
                 "revision": 54 if death_source == "old_revision" else 55,
                 "session_id": "old-world" if death_source == "other_session" else "world-1"}
        if death_source.startswith("rotated"):
            failed_frame = {**state, "session_id": "world-2", "revision": 1, "alive": False, "health": 0,
                            "executor": {**state["executor"], "safety_active": True}}
            state.update(failed_frame)
            death.update(failed_frame, previous_session_id="world-1", previous_revision=55)
            if death_source == "rotated_old_revision":
                death["previous_revision"] = 54
            elif death_source == "rotated_other_session":
                death["previous_session_id"] = "old-world"
            elif death_source == "rotated_missing_revision":
                death.pop("previous_revision")
            elif death_source == "rotated_not_dead":
                death["health"] = 0.864
        manager.on_death(death)
        if death_source not in {"current", "rotated", "rotated_after_prior_death", "rotated_while_already_dead", "rotated_waiting_task"}:
            goal = store.load_goal_state(task_id)
            assert goal["status"] == ("paused_by_user" if death_source.endswith("stopped") else "waiting")
            assert goal.get("pending_respawn") == prior_respawn
            assert not any(event["kind"] == "player_death" for event in store.events(task_id))
            return

        manager.on_death(death)
        dead = store.load_goal_state(task_id)
        assert dead["status"] == store.get_task(task_id).status == "dead"
        assert dead["pending_respawn"] == {key: death[key] for key in ("lifecycle_id", "session_id", "revision")}
        assert dead["last_death_at_action"] == parked["counters"]["actions"]
        assert dead["budget"] == parked["budget"] and dead["counters"] == parked["counters"]
        assert dead["autonomy"] == parked["autonomy"]
        assert sum(event["kind"] == "player_death" for event in store.events(task_id)) == 1
        if death_source == "rotated":
            saved_death = store.last_death_observation(task_id)
            assert (saved_death["previous_session_id"], saved_death["previous_revision"]) == ("world-1", 55)

        state.update(modern_state(revision=8), session_id="world-2", time=6000, food=20, ready=False)
        manager.on_respawn({**state, "lifecycle_id": "skeleton-death"})
        assert not manager.running
        state.update(ready=True, revision=9)
        assert manager.on_state_update(state)
        await asyncio.wait_for(recovered.wait(), timeout=2)
        assert manager.current_task_id == task_id
        assert calls[-1] == ("hunt_animal", "world-2", 9)
        rebuilt = store.load_goal_state(task_id)
        assert rebuilt["s5_rebuilding_field_gear"] is True
        assert rebuilt["last_respawn_lifecycle_id"] == "skeleton-death"
        assert store.get_task(task_id).status == "active"
    finally:
        await manager.close()
        store.close()


def test_duplicate_death_lifecycle_events_are_ignored(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    manager = RunManager(
        dispatch=lambda tool, arguments: asyncio.sleep(0),
        state_provider=lambda: {},
        announce=lambda text: asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )
    task = store.create_task("S0", stage="S0")
    manager._task_id = task.id
    async def scenario() -> None:
        manager._task = asyncio.create_task(asyncio.sleep(30))
        manager.on_death({"lifecycle_id": "death-7", "health": 0})
        manager.on_death({"lifecycle_id": "death-7", "health": 0})

        events = store.events(task.id)
        assert len([event for event in events if event["kind"] == "player_death"]) == 1
        manager._task.cancel()
        try:
            await manager._task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())


def test_death_recovery_does_not_replay_unverifiable_step(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("M3 shelter", stage="M3_SHELTER")
    store.save_checkpoint(task.id, 1, {"status": "dead"})
    store.set_status(task.id, "dead")
    state = {
        "alive": True,
        "health": 20,
        "position": {"x": 0, "y": 64, "z": 0},
        "inventory": {"dirt": 40},
    }
    calls: list[str] = []
    messages: list[str] = []

    async def dispatch(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "unexpected"

    manager = RunManager(
        dispatch=dispatch,
        state_provider=lambda: state,
        announce=lambda text: messages.append(text) or asyncio.sleep(0),
        store=store,
        runs_dir=tmp_path / "runs",
    )

    async def scenario() -> None:
        manager._pending_death_task_id = task.id
        manager.on_respawn(state)
        await manager._death_task

        assert calls == []
        assert store.get_task(task.id).status == "dead"
        assert store.events(task.id)[-1]["kind"] == "death_recovery_manual_review"
        assert "避免重复动作" in messages[-1]

    asyncio.run(scenario())
