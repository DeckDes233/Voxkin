from __future__ import annotations

import asyncio
import time

import pytest

from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionStatusResult


def _legacy_checkpoint(stage: str, cursor: int, **facts: object) -> dict:
    # 直接构造 v2 保存格式，避免从待验收的新运行器生成测试数据。
    now = time.time()
    return {
        "schema_version": 2,
        "stage": stage,
        "goal_id": f"stage:{stage.lower()}",
        "status": "disconnected",
        "created_at": now - 600,
        "updated_at": now - 50,
        "deadline_at": now - 15,
        "method_index": cursor,
        "budget": {"mode": "acceptance", "max_attempts_per_method": 5},
        "counters": {"actions": 9, "attempts": {"previous_method": 3}},
        "last_observation": {"session_id": "before-restart", "revision": 70},
        "pending_action": None,
        "recovery": {
            "needs_reconcile": True,
            "reason": "bridge_disconnected",
            "baseline_session_id": "before-restart",
            "baseline_revision": 70,
        },
        **facts,
    }


def _reopen(tmp_path, saved: dict):
    path = tmp_path / "legacy.db"
    original = TaskStore(path)
    original.initialize()
    task = original.create_task(saved["goal_id"], saved["stage"], initial_goal_state=saved)
    original.set_status(task.id, "cancelled" if saved["status"] == "paused_by_user" else saved["status"])
    original.close()
    reopened = TaskStore(path)
    reopened.initialize()
    return reopened, task.id


def _world(dimension="overworld", *, inventory=None) -> dict:
    return {
        "session_id": "after-restart",
        "revision": 1,
        "ready": True,
        "alive": True,
        "health": 20,
        "food": 16,
        "dimension": dimension,
        "position": {"x": 12, "y": 64, "z": 20},
        "inventory": inventory or {},
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }


def _manager(tmp_path, store, world, *, action_status=None):
    async def dispatch(tool, *args, **kwargs):
        pytest.fail(f"此检查点不可重新派发 {tool}")

    async def announce(text):
        pass

    return RunManager(dispatch, lambda: world, announce, store,
                      runs_dir=tmp_path / "runs", action_status=action_status)


@pytest.mark.parametrize(
    ("stage", "cursor", "dimension", "facts"),
    [
        ("S1", 1, "overworld", {"last_observation": {
            "session_id": "before-restart", "revision": 70, "inventory": {"cobblestone": 17},
        }}),
        ("S4", 4, "overworld", {"s4_surface_stops": [{"x": -2, "y": 61, "z": 9}]}),
        ("S5", 6, "the_nether", {"s5_portal_checkpoint": {
            "schema_version": 1,
            "transition": {
                "source": {"dimension": "minecraft:overworld", "observed": "nether_portal_block",
                           "position": {"x": 96, "y": 64, "z": 160}},
                "target": {"dimension": "minecraft:the_nether", "observed": "arrival_checkpoint",
                           "position": {"x": 12, "y": 64, "z": 20}},
            },
            "receipt": {"action_id": "entered-portal", "session_id": "before-restart", "revision": 67},
        }}),
    ],
)
async def test_runtime_resumes_expired_legacy_budget_in_original_task(tmp_path, stage, cursor, dimension, facts):
    saved = _legacy_checkpoint(stage, cursor, **facts)
    store, task_id = _reopen(tmp_path, saved)
    manager = _manager(tmp_path, store, _world(dimension))
    try:
        await manager.resume(task_id)
        result = await asyncio.wait_for(manager.wait(), timeout=2)
        migrated = store.load_goal_state(task_id)
        assert result["task_id"] == store.latest_task().id == task_id
        assert result["result"]["status"] == store.get_task(task_id).status == "blocked"
        assert migrated["schema_version"] == 3
        assert migrated["goal_id"] == saved["goal_id"]
        assert migrated["deadline_at"] == saved["deadline_at"]
        assert migrated["method_index"] == cursor
        assert migrated["counters"]["actions"] == 9
        assert migrated["counters"]["attempts"] == saved["counters"]["attempts"]
        assert all(migrated[key] == value for key, value in facts.items())
    finally:
        await manager.close()
        store.close()


async def test_legacy_paused_goal_remains_stopped_on_fresh_observations(tmp_path):
    saved = _legacy_checkpoint("S1", 1, status="paused_by_user", block_reason="user_stop",
                               paused_at=time.time() - 20)
    store, task_id = _reopen(tmp_path, saved)
    world = _world()
    manager = _manager(tmp_path, store, world)
    try:
        for revision in [1, 2, 3]:
            world["revision"] = revision
            assert manager.on_state_update(world) is False
            await asyncio.sleep(0)
        persisted = store.load_goal_state(task_id)
        assert manager.running is False
        assert persisted["status"] == "paused_by_user"
        assert persisted["block_reason"] == "user_stop"
        assert persisted["paused_at"] == saved["paused_at"]
        assert persisted["deadline_at"] == saved["deadline_at"]
        assert persisted["counters"] == saved["counters"]
    finally:
        await manager.close()
        store.close()


async def test_s6_legacy_pending_eye_queried_once_and_never_replayed(tmp_path):
    search = {
        "schema_version": 1,
        "search_id": "search-before-restart",
        "phase": "descend",
        "evidence": {"kind": "eye_overhead"},
        "eye_accounting": {"throws_completed": 2, "inventory_before": 5, "inventory_after": 3,
                           "inventory_net_change": -2},
        "descent": {"layers_completed": 8, "max_layers": 96, "segment_layers": 8},
    }
    pending = {
        "action_id": "eye-in-flight",
        "goal_id": "stage:s6",
        "tool": "throw_eye",
        "method_key": "s6:throw_eye",
        "arguments": {"count": 1},
        "expected_condition": {"type": "always"},
        "effect_class": "nonreplayable",
        "session_id": "before-restart",
        "revision": 70,
        "status": "disconnected",
        "receipt_confirmed": False,
    }
    saved = _legacy_checkpoint("S6", 7, pending_action=pending, stronghold_search=search)
    store, task_id = _reopen(tmp_path, saved)
    world = _world(inventory={"ender_eye": 3})
    queries = []

    async def action_status(action_id):
        queries.append(action_id)
        return ActionStatusResult.from_message({
            "type": "action_status_result", "action_id": action_id, "status": "unknown",
        })

    manager = _manager(tmp_path, store, world, action_status=action_status)
    try:
        for _ in range(2):
            await manager.resume(task_id)
            status = await asyncio.wait_for(manager.wait(), timeout=2)
            assert status["result"]["status"] == "blocked"
        migrated = store.load_goal_state(task_id)
        assert queries == ["eye-in-flight"]
        assert migrated["schema_version"] == 3
        assert migrated["pending_action"] is None
        assert migrated["unresolved_action"]["action_id"] == pending["action_id"]
        assert migrated["unresolved_action"]["session_id"] == pending["session_id"]
        assert migrated["unresolved_action"]["revision"] == pending["revision"]
        assert migrated["stronghold_search"] == search
        assert migrated["method_index"] == saved["method_index"]
        assert migrated["deadline_at"] == saved["deadline_at"]
        assert migrated["counters"]["actions"] == saved["counters"]["actions"]
        assert world["inventory"]["ender_eye"] == 3
    finally:
        await manager.close()
        store.close()
