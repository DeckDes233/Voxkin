from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.arbiter import ActionArbiter, ActionTicket
from voxkin.agent.goals import GOALS
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


@pytest.mark.asyncio
async def test_s4_mining_retreats_and_resumes_the_same_inventory_goal(tmp_path):
    origin = {"x": -10.5, "y": -48, "z": 159.5}
    new_site = {"x": -24.5, "y": -48, "z": 159.5}
    inventory = {"diamond": 1, "iron_pickaxe": 1, "crafting_table": 1, "stick": 3, "cooked_porkchop": 4}
    zombie = {"id": 8, "name": "zombie", "distance": 3.5}
    world = {
        "session_id": "bridge-mining-1", "world_id": "world-mining-1", "revision": 20,
        "ready": True, "alive": True, "health": 20, "food": 20, "is_day": True,
        "dimension": "overworld", "position": origin, "inventory": dict(inventory),
        "shelter": {"inside": False}, "surface_access": {"sky_light": 0, "covered_footing": True},
        "overworld_mining_hostiles": [],
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }
    frames = asyncio.Queue()
    dispatcher = ActionDispatcher(require_protocol=True)
    dispatcher.attach(frames.put)
    dispatcher.update_state(deepcopy(world))
    arbiter = ActionArbiter(dispatcher)
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()

    async def dispatch(tool, arguments, timeout_s, **identity):
        return await arbiter.submit(ActionTicket(tool=tool, arguments=arguments, timeout_s=timeout_s, **identity))

    manager = RunManager(
        dispatch, dispatcher.state_snapshot, lambda _: asyncio.sleep(0), store, runs_dir=tmp_path / "runs",
        action_status=dispatcher.action_status, state_age_provider=dispatcher.state_age_s,
        cancel_actions=arbiter.cancel_all, cancel_action=arbiter.cancel,
    )

    def observe(**changes):
        world.update(changes, revision=world["revision"] + 1)
        assert dispatcher.update_state(deepcopy(world))
        manager.on_state_update(dispatcher.state_snapshot())

    def result(frame, status, *, changes, reason="", effects=None, evidence=None):
        # 与 Bridge WebSocket 的 action_result 分支采用同样的解析及对账入口。
        world.update(changes, revision=world["revision"] + 1)
        receipt = ActionResult.from_message({
            "type": "action_result", "action_id": frame["action_id"], "skill_id": frame["tool"],
            "ok": status == "succeeded", "status": status, "started": True, "reason": reason,
            "session_id": world["session_id"], "state_revision": world["revision"], "effects": effects or {},
            "data": {"observation": deepcopy(world), **(evidence or {})},
        })
        dispatcher.resolve(receipt)
        manager.on_action_result(receipt)
        manager.on_state_update(dispatcher.state_snapshot())
        return receipt

    async def next_action(tool):
        action = await asyncio.wait_for(frames.get(), 3)
        assert action["type"] == "action" and action["tool"] == tool, action
        assert action["goal_id"] == GOALS["S4"].goal_id
        assert arbiter.status()["tracked"] == 1
        assert arbiter.status()["actions"][0]["action_id"] == action["action_id"]
        return action

    async def assert_no_dispatch():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(frames.get(), 0.05)

    idle_executor = dict(world["executor"])
    safety_executor = {"active_action_id": "local-safety", "safety_active": True, "epoch": 2}
    try:
        task_id = (await manager.start("S4", budget_mode="adaptive"))["task_id"]
        mining = await next_action("mine_collect")
        assert mining["arguments"]["block"] == "diamond_ore"
        assert mining["arguments"]["count"] == 3
        initial = store.load_goal_state(task_id)
        assert initial["autonomy"]["dispatches"] == 1
        assert initial["pending_action"]["baseline_diamond_count"] == 1

        observe(executor={**idle_executor, "active_action_id": mining["action_id"]},
                overworld_mining_hostiles=[zombie])
        await assert_no_dispatch()

        inventory["diamond"] = 2
        stopped = result(mining, "preempted", reason="nearby_hostiles", effects={"inventory_net": {"diamond": 1}},
                         changes={"executor": safety_executor, "health": 16, "inventory": dict(inventory)}, evidence={
                             "preempt_cause": "safety_priority", "hostiles": [zombie],
                             "safety_interruption": {"event": "hostile_nearby", "safety_action_id": "local-safety"},
                         })
        await assert_no_dispatch()
        assert arbiter.status()["tracked"] == 0
        assert arbiter.status()["current"] == "local-safety"

        observe(executor={**idle_executor, "epoch": 2})
        retreat = await next_action("explore_mining_site")
        assert retreat["arguments"]["avoid_positions"] == [origin]
        assert retreat["arguments"]["min_distance"] == 12
        checkpoint = store.load_goal_state(task_id)
        assert checkpoint["autonomy"]["dispatches"] == 2
        assert checkpoint["autonomy"]["hard_deadline_at"] == initial["autonomy"]["hard_deadline_at"]
        assert checkpoint["budget"] == initial["budget"]
        dispatcher.resolve(stopped)
        assert not manager.on_action_result(stopped)
        observe(executor={**idle_executor, "active_action_id": retreat["action_id"], "epoch": 2})
        await assert_no_dispatch()

        result(retreat, "succeeded", changes={"position": new_site, "overworld_mining_hostiles": [],
                                                "executor": {**idle_executor, "epoch": 2}},
               evidence={"relocation": {"origin": origin, "destination": new_site}})
        resumed = await next_action("mine_collect")
        assert resumed["action_id"] != mining["action_id"]
        assert resumed["arguments"]["count"] == mining["arguments"]["count"]
        resumed_checkpoint = store.load_goal_state(task_id)
        assert resumed_checkpoint["pending_action"]["baseline_position"] == new_site
        assert resumed_checkpoint["pending_action"]["baseline_diamond_count"] == 2
        assert resumed_checkpoint["autonomy"]["dispatches"] == 3
        assert manager.current_task_id == task_id

        inventory["diamond"] = 3
        result(resumed, "succeeded", changes={"inventory": dict(inventory)}, effects={"inventory_net": {"diamond": 1}})
        craft = await next_action("craft")
        assert craft["arguments"] == {"item": "diamond_pickaxe", "count": 1}
        assert not manager.status()["stage_complete"]
        inventory.update(diamond=0, diamond_pickaxe=1, stick=1)
        result(craft, "succeeded", changes={"inventory": dict(inventory)})

        final = await asyncio.wait_for(manager.wait(), 3)
        assert final["task_id"] == task_id and final["stage_complete"]
        ledger = store.load_goal_state(task_id)
        assert ledger["autonomy"]["dispatches"] == 4
        assert ledger["autonomy"]["hard_deadline_at"] == initial["autonomy"]["hard_deadline_at"]
        assert ledger["budget"] == initial["budget"]
        assert ledger["pending_action"] is None
        assert store.get_task(task_id).status == "done"
        assert dispatcher.state_snapshot()["inventory"]["diamond_pickaxe"] == 1
        events = store.events(task_id)
        expected = [step["action_id"] for step in (mining, retreat, resumed, craft)]
        assert [row["payload"]["action_id"] for row in events if row["kind"] == "goal_action_started"] == expected
        assert [(row["payload"]["action_id"], row["payload"]["status"])
                for row in events if row["kind"] in {"interrupted_action_replanned", "goal_action_finished"}] == [
            *zip(expected, ("preempted", "succeeded", "succeeded", "succeeded")),
        ]
        assert ledger["action_history"][0]["terminal_observation"]["inventory"]["diamond"] == 2
        assert not arbiter.status()["tracked"] and frames.empty()
    finally:
        await manager.close()
        store.close()
