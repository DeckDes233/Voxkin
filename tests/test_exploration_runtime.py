from __future__ import annotations

import asyncio

import pytest

from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.arbiter import ActionArbiter, ActionTicket
from voxkin.agent.exploration_intent import ExploreConflict
from voxkin.agent.goal_policy import StageGoalPolicy
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


class ExploreBridge:
    def __init__(self, store, runs_dir):
        self.store = store
        self.runs_dir = runs_dir
        self.frames = asyncio.Queue()
        self.dispatcher = ActionDispatcher(require_protocol=True)
        self.dispatcher.attach(self.frames.put)
        self.arbiter = ActionArbiter(self.dispatcher)
        self.world = {
            "session_id": "bridge-1", "world_id": "paper-world-1", "revision": 1,
            "ready": True, "alive": True, "health": 20, "food": 20, "inventory": {},
            "dimension": "overworld", "position": {"x": 0, "y": 64, "z": 0},
            "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
        }
        self.dispatcher.update_state(self.world)
        self.manager = self.open_manager()

    def open_manager(self):
        async def dispatch(tool, arguments, timeout_s, **identity):
            return await self.arbiter.submit(ActionTicket(tool=tool, arguments=arguments,
                                                          timeout_s=timeout_s, **identity))

        self.manager = RunManager(
            dispatch, self.dispatcher.state_snapshot, lambda _: asyncio.sleep(0),
            self.store, runs_dir=self.runs_dir, action_status=self.dispatcher.action_status,
            state_age_provider=self.dispatcher.state_age_s, cancel_actions=self.arbiter.cancel_all,
            cancel_action=self.arbiter.cancel,
        )
        return self.manager

    async def next_frame(self, expected="action"):
        frame = await asyncio.wait_for(self.frames.get(), 2)
        assert frame["type"] == expected, frame
        return frame

    def update(self, **changes):
        self.world.update(changes)
        self.world["revision"] += 1
        self.dispatcher.update_state(self.world)
        return self.manager.on_state_update(self.world)

    def receipt(self, frame, position, *, status="partial", started=True, continuation=None,
                session_id=None, world_id=None, reason=None):
        # Bridge 真实入站路径使用同一个协议解析、派发器与目标对账入口。
        if session_id is None:
            self.world.update(revision=self.world["revision"] + 1, position=position)
        observation = {**self.world, "session_id": session_id or self.world["session_id"],
                       "world_id": world_id or self.world["world_id"], "position": position}
        result = ActionResult.from_message({
            "type": "action_result", "action_id": frame["action_id"], "status": status,
            "ok": status == "succeeded", "skill_id": frame["tool"],
            "session_id": observation["session_id"], "state_revision": observation["revision"],
            "started": started, "reason": reason or "segment_" + status, "data": {"observation": observation},
            "observed": {"position": {**position, "dimension": observation["dimension"]}},
            "effects": {"visited_cells": [position]}, "continuation": continuation or {},
        })
        self.dispatcher.resolve(result)
        accepted = self.manager.on_action_result(result)
        self.manager.on_state_update(self.dispatcher.state_snapshot())
        return accepted


@pytest.fixture
def explore_bridge(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    return ExploreBridge(store, tmp_path / "runs")


REQUEST = {"request_id": "head-east", "direction": {"x": 1, "z": 0}}


@pytest.mark.asyncio
async def test_explore_idempotent_create_and_finite_arrival(explore_bridge, monkeypatch):
    def forbid_stage_planning(*args, **kwargs):
        pytest.fail("玩家探索不能触发通关阶段脚本")

    monkeypatch.setattr(StageGoalPolicy, "choose", forbid_stage_planning)
    monkeypatch.setattr(StageGoalPolicy, "next_repair", forbid_stage_planning)
    bridge = explore_bridge
    manager = bridge.manager
    request = {**REQUEST, "direction": {"x": 2, "z": 0}, "target_distance_blocks": 20}
    first, duplicate = await asyncio.gather(manager.create_explore(request), manager.create_explore(request))
    goal_id = first["goal_id"]
    assert duplicate["goal_id"] == goal_id
    with pytest.raises(ExploreConflict):
        await manager.create_explore({**request, "direction": {"x": 0, "z": 1}})
    action = await bridge.next_frame()
    assert action["tool"] == "explore_segment"
    assert action["goal_id"] == f"explore:{goal_id}"
    assert action["arguments"]["direction"] == {"x": 1, "z": 0}
    assert action["arguments"]["distance"] == 20
    bridge.receipt(action, {"x": 17, "y": 64, "z": 0})
    second = await bridge.next_frame()
    assert second["action_id"] != action["action_id"]
    assert second["arguments"]["distance"] == 3
    progress = manager.get_explore(goal_id)
    assert progress["status"] != "done"
    assert (progress["net_direction_blocks"], progress["new_regions"]) == (17, 1)
    bridge.receipt(second, {"x": 20, "y": 64, "z": 0}, status="succeeded")
    await asyncio.wait_for(manager.wait(), 2)
    assert manager.get_explore(goal_id)["status"] == "done"
    assert manager.get_explore(goal_id)["net_direction_blocks"] == 20
    assert bridge.frames.empty()


@pytest.mark.asyncio
async def test_stop_beats_success_and_old_receipts(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore({**REQUEST, "target_distance_blocks": 2}))["goal_id"]
    action = await bridge.next_frame()
    cancelling = asyncio.create_task(manager.cancel_explore(goal_id))
    cancel = await bridge.next_frame("action_cancel")
    assert cancel["action_id"] == action["action_id"]
    assert manager.get_explore(goal_id)["status"] == "cancelled"
    assert not bridge.receipt(action, {"x": 4, "y": 64, "z": 0}, status="succeeded", session_id="old-session")
    assert bridge.receipt(action, {"x": 4, "y": 64, "z": 0}, status="succeeded")
    assert (await cancelling)["net_direction_blocks"] == 4
    assert not bridge.receipt(action, {"x": 4, "y": 64, "z": 0}, status="succeeded")
    assert manager.get_explore(goal_id)["segments"] == 1
    assert (await manager.create_explore({**REQUEST, "target_distance_blocks": 2}))["status"] == "cancelled"
    assert not bridge.update()
    with pytest.raises(ExploreConflict):
        await manager.resume_explore(goal_id)
    assert bridge.frames.empty()


@pytest.mark.asyncio
async def test_explore_restart_pause_anchor_and_change_direction(explore_bridge):
    bridge = explore_bridge
    first = bridge.manager
    goal_id = (await first.create_explore(REQUEST))["goal_id"]
    action = await bridge.next_frame()
    pausing = asyncio.create_task(first.pause_explore(goal_id))
    await bridge.next_frame("action_cancel")
    bridge.receipt(action, {"x": 18, "y": 64, "z": 0}, status="cancelled",
                   continuation={"failed_edges": [{"from": {"x": 17, "y": 64, "z": 0},
                                                   "to": {"x": 19, "y": 64, "z": 0}}]})
    assert (await pausing)["status"] == "paused_by_user"
    await first.close()

    manager = bridge.open_manager()
    assert not bridge.update(session_id="bridge-2", world_id="different-world")
    with pytest.raises(ExploreConflict):
        await manager.resume_explore(goal_id)
    assert not bridge.update(world_id="paper-world-1", dimension="the_nether")
    with pytest.raises(ExploreConflict):
        await manager.resume_explore(goal_id)
    assert not bridge.update(dimension="overworld")
    changed = await manager.change_explore_direction(goal_id, {"x": 0, "z": -1})
    assert changed["status"] == "paused_by_user"
    assert changed["intent_revision"] == 2
    assert changed["net_direction_blocks"] == 0
    assert changed["new_regions"] == 1
    assert changed["return_anchor"]["position"] == {"x": 0, "y": 64, "z": 0}
    await manager.resume_explore(goal_id)
    next_action = await bridge.next_frame()
    assert next_action["arguments"]["direction"] == {"x": 0, "z": -1}
    assert next_action["arguments"]["intent_revision"] == 2
    assert "continuation" not in next_action["arguments"]
    cancelling = asyncio.create_task(manager.cancel_explore(goal_id))
    await bridge.next_frame("action_cancel")
    bridge.receipt(next_action, {"x": 18, "y": 64, "z": -8}, status="cancelled")
    assert (await cancelling)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_redirect_inflight_keeps_goal_and_discards_old_continuation(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    original = await bridge.next_frame()
    redirecting = asyncio.create_task(manager.change_explore_direction(goal_id, {"x": -1, "z": 0}))
    await bridge.next_frame("action_cancel")
    bridge.receipt(original, {"x": 18, "y": 64, "z": 0}, status="partial",
                   continuation={"failed_edges": [{"from": {"x": 17, "y": 64, "z": 0},
                                                   "to": {"x": 19, "y": 64, "z": 0}}]})
    changed = await redirecting
    assert changed["net_direction_blocks"] == 0
    assert changed["new_regions"] == 1
    assert changed["status"] != "cancelled"
    action = await bridge.next_frame()
    assert action["goal_id"] == original["goal_id"]
    assert action["arguments"]["direction"] == {"x": -1, "z": 0}
    assert "continuation" not in action["arguments"]
    manager.request_stop()
    bridge.receipt(action, {"x": 14, "y": 64, "z": 0}, status="cancelled")
    await asyncio.wait_for(manager.wait(), 2)
    assert manager.get_explore(goal_id)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_explicit_stop_before_pending_dispatch_is_permanent(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    manager.request_stop()
    await asyncio.wait_for(manager.wait(), 2)
    assert manager.get_explore(goal_id)["status"] == "cancelled"
    assert not bridge.update()
    assert bridge.frames.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", [{"x": 0, "z": 0}, {"x": float("inf"), "z": 1},
                                       {"x": True, "z": 1}, {"x": 1, "z": 0, "y": 1}])
async def test_explore_invalid_direction_has_no_side_effect(explore_bridge, direction):
    bridge = explore_bridge
    with pytest.raises(ValueError):
        await bridge.manager.create_explore({**REQUEST, "direction": direction})
    assert bridge.manager.current_explore_id() is None
    assert bridge.frames.empty()


@pytest.mark.asyncio
async def test_explore_revisited_loop_does_not_inflate_progress(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    # 绕行跨区后从原路线返回，重复脚位不会增加累计覆盖。
    for x, z in [(6, 18), (0, 0), (6, 18), (0, 0), (6, 18)]:
        action = await bridge.next_frame()
        bridge.receipt(action, {"x": x, "y": 64, "z": z})
    for _ in range(50):
        view = manager.get_explore(goal_id)
        if view["status"] == "waiting":
            break
        await asyncio.sleep(0.01)
    assert view["status"] == "waiting"
    assert view["block_reason"] == "no_new_exploration_evidence"
    assert view["net_direction_blocks"] == 6
    assert view["new_regions"] == 1
    assert bridge.frames.empty()
    assert (await manager.cancel_explore(goal_id))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_stopped_pending_receipt_is_reconciled_after_manager_restart(explore_bridge):
    bridge = explore_bridge
    first = bridge.manager
    goal_id = (await first.create_explore(REQUEST))["goal_id"]
    action = await bridge.next_frame()
    first.request_stop()
    await first.close()
    cancelled = await bridge.next_frame("action_cancel")
    assert cancelled["action_id"] == action["action_id"]

    manager = bridge.open_manager()
    assert bridge.receipt(action, {"x": 18, "y": 64, "z": 0}, status="succeeded")
    assert not bridge.receipt(action, {"x": 18, "y": 64, "z": 0}, status="succeeded")
    result = manager.get_explore(goal_id)
    assert result["status"] == "cancelled"
    assert result["net_direction_blocks"] == 18
    assert result["segments"] == 1
    assert bridge.frames.empty()


@pytest.mark.asyncio
async def test_explore_world_gate_precedes_side_effects_from_stage_policies(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    bridge.update(world_id="different-world", session_id="bridge-2",
                  inventory={"dirt": 64}, inventory_free_slots=1,
                  resource_sites={"discardable_junk": ["dirt"]}, overworld_mining_hostiles=[])
    try:
        for _ in range(50):
            view = manager.get_explore(goal_id)
            if view["status"] == "waiting" or not bridge.frames.empty():
                break
            await asyncio.sleep(0.01)
        assert bridge.frames.empty()
        assert view["status"] == "waiting"
        assert view["block_reason"] == "world_or_dimension_changed"
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("global_stop", [False, True])
async def test_player_exploration_handoff_drains_survival_before_start(explore_bridge, global_stop):
    bridge = explore_bridge
    manager = bridge.manager
    survival = await manager.start("S0")
    pending = await bridge.next_frame()
    assert pending["tool"] == "mine_collect"
    with pytest.raises(ExploreConflict):
        await manager.create_explore(REQUEST)
    request = asyncio.create_task(manager.create_explore(REQUEST, takeover=True))
    cancel = await bridge.next_frame("action_cancel")
    assert cancel["action_id"] == pending["action_id"]
    before = bridge.store.load_goal_state(survival["task_id"])
    assert before["status"] == "paused_by_user"
    assert before["block_reason"] == "player_interaction"
    assert bridge.frames.empty()
    if global_stop:
        manager.request_stop()
    bridge.receipt(pending, {"x": 0, "y": 64, "z": 0}, status="cancelled")
    if global_stop:
        with pytest.raises(ExploreConflict):
            await request
        assert manager.current_explore_id() is None
        assert bridge.frames.empty()
        return

    goal = await request
    action = await bridge.next_frame()
    assert action["tool"] == "explore_segment"
    assert action["goal_id"] == f"explore:{goal['goal_id']}"
    after = bridge.store.load_goal_state(survival["task_id"])
    assert after["status"] == "paused_by_user"
    assert after["deadline_at"] == before["deadline_at"]
    assert after["counters"]["actions"] == before["counters"]["actions"]
    assert after["pending_action"] is None
    cancelling = asyncio.create_task(manager.cancel_explore(goal["goal_id"]))
    await bridge.next_frame("action_cancel")
    bridge.receipt(action, {"x": 0, "y": 64, "z": 0}, status="cancelled")
    assert (await cancelling)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_explore_rechecks_supplies_without_losing_direction(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    bridge.update(food=7, inventory={"bread": 1})
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    supply = await bridge.next_frame()
    assert supply["tool"] == "eat_if_hungry"
    bridge.receipt(supply, {"x": 0, "y": 64, "z": 0}, status="failed")
    try:
        for _ in range(50):
            view = manager.get_explore(goal_id)
            if view["status"] == "waiting":
                break
            await asyncio.sleep(0.01)
        assert view["block_reason"] == "supply_unverified"
        assert view["segments"] == 0
        assert bridge.frames.empty()
        bridge.update(food=14, inventory={})
        segment = await bridge.next_frame()
        assert segment["tool"] == "explore_segment"
        assert segment["arguments"]["direction"] == {"x": 1, "z": 0}
        assert segment["goal_id"] == f"explore:{goal_id}"
        cancelling = asyncio.create_task(manager.cancel_explore(goal_id))
        await bridge.next_frame("action_cancel")
        bridge.receipt(segment, {"x": 0, "y": 64, "z": 0}, status="cancelled")
        assert (await cancelling)["status"] == "cancelled"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_active_explore_recovers_pending_action_on_bridge_restart(explore_bridge):
    bridge = explore_bridge
    first = bridge.manager
    goal_id = (await first.create_explore(REQUEST))["goal_id"]
    original = await bridge.next_frame()
    saved = bridge.store.load_goal_state(goal_id)
    await first.close()
    cancelled = await bridge.next_frame("action_cancel")
    assert cancelled["action_id"] == original["action_id"]

    manager = bridge.open_manager()
    assert bridge.update(session_id="bridge-2", position={"x": 8, "y": 64, "z": 0})
    query = await bridge.next_frame("action_status")
    assert query["action_id"] == original["action_id"]
    bridge.dispatcher.resolve_action_status(ActionStatusResult.from_message({
        "type": "action_status_result", "action_id": original["action_id"], "status": "unknown",
        "session_id": bridge.world["session_id"],
    }))
    resumed = await bridge.next_frame()
    assert resumed["action_id"] != original["action_id"]
    assert resumed["goal_id"] == original["goal_id"]
    view = manager.get_explore(goal_id)
    assert view["net_direction_blocks"] == 0
    assert view["position"] == {"x": 8, "y": 64, "z": 0}
    assert view["deadline_at"] == saved["deadline_at"]
    assert bridge.store.load_goal_state(goal_id)["counters"]["actions"] == 2
    stopping = asyncio.create_task(manager.cancel_explore(goal_id))
    await bridge.next_frame("action_cancel")
    bridge.receipt(resumed, {"x": 8, "y": 64, "z": 0}, status="cancelled")
    await stopping


@pytest.mark.asyncio
async def test_explore_gets_observed_local_food_before_returning(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    bridge.update(food=7, nearby_food_animal=True, is_day=True, time=6000,
                  surface_access={"dry_footing": True}, overworld_search_hostiles=[])
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    try:
        hunt = await bridge.next_frame()
        assert hunt["tool"] == "hunt_animal"
        assert hunt["arguments"]["walk_only"] is True
        assert hunt["arguments"]["nearby_only"] is True
        assert hunt["arguments"]["count"] == 1
        # 部分狩猎结果中已到账的食物足以继续下一次补给判断。
        bridge.world["inventory"] = {"beef": 1}
        bridge.receipt(hunt, {"x": -3, "y": 64, "z": 0}, status="partial")
        eating = await bridge.next_frame()
        assert eating["tool"] == "eat_if_hungry"
        assert manager.get_explore(goal_id)["net_direction_blocks"] == 0
        bridge.world.update(food=10, inventory={})
        bridge.receipt(eating, {"x": -3, "y": 64, "z": 0}, status="succeeded")
        action = await bridge.next_frame()
        assert action["tool"] == "explore_segment"
        assert action["goal_id"] == hunt["goal_id"]
        assert action["arguments"]["direction"] == {"x": 1, "z": 0}
        assert manager.get_explore(goal_id)["net_direction_blocks"] == 0
        cancelling = asyncio.create_task(manager.cancel_explore(goal_id))
        await bridge.next_frame("action_cancel")
        bridge.receipt(action, {"x": -3, "y": 64, "z": 0}, status="cancelled")
        await cancelling
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("return_succeeded", [True, False])
async def test_explore_returns_once_and_does_not_double_count_retraced_distance(explore_bridge, return_succeeded):
    bridge = explore_bridge
    manager = bridge.manager
    bridge.update(is_day=True, time=6000, surface_access={"dry_footing": True}, overworld_search_hostiles=[])
    request = {**REQUEST, "target_distance_blocks": 36}
    first = await manager.create_explore(request)
    goal_id = first["goal_id"]
    try:
        segment = await bridge.next_frame()
        bridge.world["food"] = 7
        bridge.receipt(segment, {"x": 20, "y": 64, "z": 0}, status="partial")
        retreat = await bridge.next_frame()
        assert retreat["tool"] == "goto"
        assert retreat["arguments"]["dry_only"] is True
        assert retreat["arguments"]["x"] == 0
        stop_x = 0 if return_succeeded else 19
        bridge.receipt(retreat, {"x": stop_x, "y": 64, "z": 0},
                       status="succeeded" if return_succeeded else "blocked")
        for _ in range(50):
            view = manager.get_explore(goal_id)
            if view["status"] == "waiting":
                break
            await asyncio.sleep(0.01)
        assert view["block_reason"] == "resources_required"
        assert view["net_direction_blocks"] == 20
        assert view["deadline_at"] == first["deadline_at"]
        assert bridge.frames.empty()

        # 补给后以新鲜饥饿与背包状态继续，途经退回的旧路不会增加净进展。
        bridge.update(food=14, inventory={})
        resumed = await bridge.next_frame()
        assert resumed["tool"] == "explore_segment"
        assert resumed["goal_id"] == segment["goal_id"]
        assert resumed["arguments"]["direction"] == {"x": 1, "z": 0}
        bridge.receipt(resumed, {"x": 20, "y": 64, "z": 0}, status="partial")
        beyond = await bridge.next_frame()
        assert beyond["arguments"]["distance"] == 16
        assert manager.get_explore(goal_id)["net_direction_blocks"] == 20
        assert manager.get_explore(goal_id)["new_regions"] == 1
        bridge.receipt(beyond, {"x": 36, "y": 64, "z": 0}, status="succeeded")
        await asyncio.wait_for(manager.wait(), 2)
        assert manager.get_explore(goal_id)["status"] == "done"
        assert manager.get_explore(goal_id)["net_direction_blocks"] == 36
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_empty_frontier_waits_on_identical_live_observations_until_ttl(explore_bridge, monkeypatch):
    bridge = explore_bridge
    manager = bridge.manager
    monkeypatch.setattr("voxkin.agent.exploration_policy.ROUTE_RECHECK_S", 0.25)
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    try:
        for attempt in (1, 2):
            segment = await bridge.next_frame()
            bridge.receipt(segment, bridge.world["position"], status="blocked", reason="exploration_frontier_blocked")
            for _ in range(30):
                view = manager.get_explore(goal_id)
                if view["status"] == "waiting":
                    break
                await asyncio.sleep(0.005)
            assert view["segments"] == attempt
            assert view["block_reason"] == "no_new_exploration_evidence"
            bridge.update()
            bridge.update()
            assert bridge.frames.empty()
        assert (await manager.cancel_explore(goal_id))["status"] == "cancelled"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_explore_tries_another_frontier_after_an_actual_edge_failure(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    try:
        first = await bridge.next_frame()
        failure = {"from": {"x": 0, "y": 64, "z": 0}, "to": {"x": 3, "y": 64, "z": 0}}
        bridge.receipt(first, bridge.world["position"], status="blocked", reason="exploration_edge_blocked",
                       continuation={"failed_edges": [failure]})
        second = await bridge.next_frame()
        assert second["arguments"]["continuation"]["failed_edges"] == [failure]
        bridge.receipt(second, {"x": 0, "y": 64, "z": 3}, status="partial")
        third = await bridge.next_frame()
        assert third["goal_id"] == second["goal_id"]
        stopping = asyncio.create_task(manager.cancel_explore(goal_id))
        await bridge.next_frame("action_cancel")
        bridge.receipt(third, {"x": 0, "y": 64, "z": 3}, status="cancelled")
        await stopping
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_changed_footing_wakes_empty_frontier_without_waiting_for_ttl(explore_bridge):
    bridge = explore_bridge
    manager = bridge.manager
    goal_id = (await manager.create_explore(REQUEST))["goal_id"]
    try:
        first = await bridge.next_frame()
        bridge.receipt(first, bridge.world["position"], status="blocked", reason="exploration_frontier_blocked")
        for _ in range(30):
            if manager.get_explore(goal_id)["status"] == "waiting":
                break
            await asyncio.sleep(0.005)
        assert bridge.frames.empty()
        bridge.update(surface_access={"dry_footing": True, "exit": {"x": 1, "y": 65, "z": 0}})
        next_segment = await bridge.next_frame()
        assert next_segment["goal_id"] == first["goal_id"]
        stopping = asyncio.create_task(manager.cancel_explore(goal_id))
        await bridge.next_frame("action_cancel")
        bridge.receipt(next_segment, bridge.world["position"], status="cancelled")
        await stopping
    finally:
        await manager.close()
