import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from threading import Barrier

import pytest
from aiohttp.test_utils import TestClient, TestServer

from voxkin.agent.goals import GOALS
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.server import StudioServer


def scene():
    return {"session_id": "paper", "revision": 1, "ready": True, "alive": True, "health": 20, "food": 20,
            "dimension": "overworld", "position": {"x": 0, "y": 65, "z": 0},
            "inventory": {"stone_pickaxe": 1, "stone_sword": 1, "furnace": 1},
            "executor": {"active_action_id": None, "safety_active": False}}


def manager(store, world, directory):
    return RunManager(lambda *a, **k: pytest.fail("仅应执行状态验收"),
                      lambda: world, lambda _: asyncio.sleep(0), store, runs_dir=directory)


@pytest.mark.asyncio
async def test_suspended_goal_releases_queue_fifo_without_resuming_old_goal(tmp_path, monkeypatch):
    s0 = GOALS["S0"]
    monkeypatch.setitem(GOALS, "S0", replace(s0, budget=replace(s0.budget, max_actions=0)))
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    m = manager(store, scene(), tmp_path)
    try:
        first = (await m.start("S0"))["task_id"]
        second = m.enqueue("S1", budget_mode="adaptive", request_id="next1")["task_id"]
        third = m.enqueue("S1", request_id="next2")["task_id"]
        assert m.enqueue("S1", budget_mode="adaptive", request_id="next1")["task_id"] == second
        status = await asyncio.wait_for(m.wait(), 3)
        assert store.get_task(first).status == "blocked" and store.load_goal_state(first)["block_reason"] == "budget_actions"
        assert store.get_task(second).status == store.get_task(third).status == "done"
        assert store.get_task(second).updated_at <= store.get_task(third).updated_at
        assert store.load_goal_state(second)["budget"]["mode"] == "adaptive"
        assert status["task_id"] == third and m.queue_status() == {"paused": False, "tasks": []}
    finally:
        await m.close()
        store.close()


@pytest.mark.asyncio
async def test_queue_api_stop_persists_across_restart_and_explicit_resume_only_runs_waiting(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    world = scene()
    world["ready"] = False
    first = manager(store, world, tmp_path)
    server = StudioServer(SimpleNamespace(run_manager=first), tmp_path / "config.yaml")
    async with TestClient(TestServer(server.build())) as client:
        assert (await client.post("/api/run/queue", json={})).status == 400
        assert (await client.post("/api/run/queue", json={"stage": "unknown"})).status == 400
        own = await (await client.post("/api/run/queue", json={"stage": "S1", "request_id": "a"})).json()
        cancel = await (await client.post("/api/run/queue", json={"stage": "S6"})).json()
        assert len((await (await client.get("/api/run/queue")).json())["tasks"]) == 2
        assert (await client.post("/api/run/queue", json={"stage": "S6", "request_id": "a"})).status == 400
        assert (await client.delete(f"/api/run/queue/{cancel['task_id']}")).status == 200
        assert (await client.delete(f"/api/run/queue/{cancel['task_id']}")).status == 200
        assert (await client.delete("/api/run/queue/999")).status == 404
        await client.post("/api/run/stop")
    await first.close()
    store.close()
    world["ready"] = True
    store = TaskStore(path)
    store.initialize()
    new = manager(store, world, tmp_path)
    try:
        assert not new.on_state_update(world)
        assert new.queue_status()["paused"] and store.get_task(own["task_id"]).status == "queued"
        with pytest.raises(ValueError):
            await new.resume(cancel["task_id"])
        async with TestClient(TestServer(StudioServer(SimpleNamespace(run_manager=new), tmp_path / "cfg").build())) as client:
            assert (await client.post("/api/run/queue/resume")).status == 200
            await asyncio.wait_for(new.wait(), 3)
            assert (await client.delete(f"/api/run/queue/{own['task_id']}")).status == 409
        assert store.get_task(own["task_id"]).status == "done"
        assert store.get_task(cancel["task_id"]).status == "queue_cancelled"
    finally:
        await new.close()
        store.close()


@pytest.mark.asyncio
async def test_queue_never_claims_during_reflex_or_unknown_pending_receipt(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    world = scene()
    previous = store.create_task("未对账", "S0", initial_goal_state={"status": "blocked", "pending_action": {"status": "unknown"}})
    store.set_status(previous.id, "blocked")
    m = manager(store, world, tmp_path)
    try:
        queued = m.enqueue("S1")["task_id"]
        assert not m.on_state_update(world)
        store.save_goal_state(previous.id, {"status": "blocked", "pending_action": None})
        world["executor"]["safety_active"] = True
        assert not m.on_state_update(world)
        world["executor"]["safety_active"] = False
        assert m.on_state_update(world) and not m.on_state_update(world)
        assert (await m.wait())["task_id"] == queued
        assert store.get_task(queued).status == "done"
    finally:
        await m.close()
        store.close()


def test_sqlite_fifo_claim_is_single_owner_between_connections(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    try:
        first = store.create_task("1", "S0", queued=True)
        second = store.create_task("2", "S0", queued=True)
        barrier = Barrier(2)
        def claim():
            other = TaskStore(path)
            try:
                barrier.wait(timeout=2)
                return other.claim_queued_run()
            finally:
                other.close()
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(claim) for _ in range(2)]
            assert [t.id for f in results if (t := f.result())] == [first.id]
        assert store.get_task(second.id).status == "queued"
        store.set_status(first.id, "blocked")
        assert store.claim_queued_run().id == second.id
    finally:
        store.close()


@pytest.mark.asyncio
async def test_restart_after_claim_reconciles_same_owner_before_next_queued_task(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.initialize()
    world = scene()
    m = manager(store, world, tmp_path)
    first = m.enqueue("S1", request_id="a")["task_id"]
    second = m.enqueue("S1", request_id="b")["task_id"]
    await m.close()
    assert store.get_task(first).status == "active" and store.get_task(second).status == "queued"
    store.close()
    store = TaskStore(path)
    store.initialize()
    m = manager(store, world, tmp_path)
    try:
        assert m.on_state_update(world) and m.status()["task_id"] == first
        assert (await asyncio.wait_for(m.wait(), 3))["task_id"] == second
        assert store.get_task(first).status == store.get_task(second).status == "done"
        assert m.enqueue("S1", request_id="a")["task_id"] == first and not m.running
    finally:
        await m.close()
        store.close()
