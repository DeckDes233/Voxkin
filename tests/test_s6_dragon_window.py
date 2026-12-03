import asyncio
import time

import pytest

from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["repeat", "damage", "heal_then_same", "legacy", "missing_footing", "changed_session",
                                  "different_dragon", "restart", "limit", "hard_deadline", "stop"])
async def test_s6_waits_for_a_new_safe_opportunity_after_confirmed_zero_damage_window(tmp_path, case):
    # 用 _02 的同龙 rev83→178 和真实玩家脚位重演。新结构字段、后续观察及出手仍是测试替身。
    health = 12.56573486328125
    dragon = {"health": health, "phase": 6, "entity_id": 48,
              "position": {"x": 1.2954787731570208, "y": 65.96717970951015, "z": 0.6513888671118098}}
    terminal_foot = {"x": -14, "y": 63, "z": -4}
    inventory = {"iron_sword": 1, "bow": 1, "shield": 1, "cooked_beef": 38}
    state = {
        "session_id": "saved-end", "revision": 83, "dimension": "the_end", "ready": True, "alive": True,
        "health": 20, "food": 20, "on_fire": False, "end_dragon_hazard": False, "end_dragon": dragon,
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 17},
        "inventory": inventory, "position": {"x": -0.49703066020715464, "y": 63, "z": 17.322466437148012},
        "end_footing": {"x": -1, "y": 63, "z": 17},
    }
    terminal = {**state, "revision": 178, "end_footing": terminal_foot, "inventory": {**inventory, "cooked_beef": 36},
                "position": {"x": -13.68211622863894, "y": 63, "z": -3.695552398697823}}
    if case == "missing_footing":
        terminal.pop("end_footing")
    started = asyncio.Event()
    received = asyncio.Event()
    observed = asyncio.Event()
    sent = []
    store = TaskStore(tmp_path / "dragon-window.db")
    store.initialize()

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        assert tool == "fight_dragon"
        sent.append((action_id, state["revision"]))
        if len(sent) == 1:
            state.clear()
            state.update(terminal)
            data = {"observation": dict(state)}
            if case != "legacy":
                data["dragon_window"] = {
                    "outcome": "combat_window_elapsed", "entity_id": 48, "duration_s": 280,
                    "started_health": health, "remaining_health": health,
                }
            received.set()
            return ActionResult(action_id, False, "还差 13 点血才能击杀末影龙", status="partial", data=data)
        started.set()
        if len(sent) == 2:
            initial_health = health + 6 if case == "heal_then_same" else health
            remaining = health - 6 if case == "damage" else health
            state.update(revision=260, end_dragon={**dragon, "health": remaining},
                         inventory={**inventory, "cooked_beef": 34})
            data = {
                "observation": dict(state),
                "dragon_window": {"outcome": "combat_window_elapsed", "entity_id": 48, "duration_s": 280,
                                  "started_health": initial_health, "remaining_health": remaining},
            }
            if case in {"damage", "heal_then_same"}:
                data["dragon_progress"] = {"started_health": initial_health, "remaining_health": remaining}
            return ActionResult(action_id, False, status="partial", data=data)
        return ActionResult(action_id, False, status="unknown")

    supervisor = GoalSupervisor(GOALS["S6"], store, dispatch, lambda: dict(state), observation_event=observed)
    initial = supervisor._new_state()
    initial["counters"]["actions"] = 119 if case == "limit" else 1
    task_id = store.create_task("结束末影龙战斗", "S6", initial_goal_state=initial).id
    running = asyncio.create_task(supervisor.run(task_id, resume=True))

    async def push(**updates):
        state.update(updates)
        observed.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    try:
        await asyncio.wait_for(received.wait(), 2)
        if case in {"legacy", "missing_footing"}:
            result = await asyncio.wait_for(running, 2)
            assert result["block_reason"].startswith("interrupted_non_replayable_action:fight_dragon:")
            assert [revision for _, revision in sent] == [83]
            assert "s6_dragon_window" not in store.load_goal_state(task_id)
            return

        saved = store.load_goal_state(task_id)
        assert saved["status"] == "waiting" and saved["pending_action"] is None
        window = saved["s6_dragon_window"]
        assert window["revision"] == 178 and window["health"] == health
        assert saved["last_observation"]["inventory"]["cooked_beef"] == 36
        assert window["expires_at"] <= initial["deadline_at"] == saved["deadline_at"]
        assert saved["budget"]["max_actions"] == 120 and saved["budget"]["max_elapsed_s"] == 14400.0
        assert not started.is_set() and not store.has_event(task_id, "goal_event", "ender_dragon_killed")
        if case in {"changed_session", "different_dragon"}:
            if case == "changed_session":
                await push(revision=1, session_id="new-end-session")
            else:
                await push(revision=179, end_dragon={**dragon, "entity_id": 49})
            result = await asyncio.wait_for(running, 2)
            assert result["block_reason"] == "dragon_window_context_changed"
            assert len(sent) == 1
            return
        if case == "stop":
            supervisor.stop()
            await asyncio.wait_for(running, 2)
            assert store.load_goal_state(task_id)["status"] == "paused_by_user" and len(sent) == 1
            return
        if case in {"restart", "hard_deadline"}:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            if case == "hard_deadline":
                expired = store.load_goal_state(task_id)
                expired["deadline_at"] = time.time() - 1
                store.save_goal_state(task_id, expired)
            supervisor = GoalSupervisor(GOALS["S6"], store, dispatch, lambda: dict(state), observation_event=observed)
            running = asyncio.create_task(supervisor.run(task_id, resume=True))
            if case == "hard_deadline":
                result = await asyncio.wait_for(running, 2)
                assert result["block_reason"] == "budget_elapsed" and len(sent) == 1
                return

        await push(revision=179)
        await push(revision=180, end_dragon={**dragon, "phase": 0}, end_dragon_hazard=True)
        await push(revision=181, end_dragon=dragon)
        assert len(sent) == 1 and not started.is_set()
        await push(revision=182, end_dragon={**dragon, "phase": 0}, end_dragon_hazard=False)
        for _ in range(30):
            if store.load_goal_state(task_id)["s6_dragon_window"]["saw_flight"]:
                break
            await asyncio.sleep(0)
        assert store.load_goal_state(task_id)["s6_dragon_window"]["saw_flight"]
        await push(revision=183, end_dragon=dragon)
        result = await asyncio.wait_for(running, 2)
        if case == "limit":
            assert result["block_reason"] == "budget_actions" and len(sent) == 1
            return
        assert sent[0][0] != sent[1][0] and [x[1] for x in sent[:2]] == [83, 183]
        saved = store.load_goal_state(task_id)
        assert saved["deadline_at"] == initial["deadline_at"]
        assert not store.has_event(task_id, "goal_event", "ender_dragon_killed")
        if case == "damage":
            assert len(sent) == 3 and "s6_dragon_window" not in saved
            assert any(event["payload"].get("recovery_reason") == "dragon_damage_observed"
                       for event in store.events(task_id) if event["kind"] == "goal_action_recovered")
        else:
            assert len(sent) == 2 and saved["counters"]["actions"] == 3
            assert result["block_reason"] == "dragon_window_no_progress"
            assert saved["s6_dragon_window"]["exhausted"] and not saved.get("unresolved_action")
            assert saved["last_observation"]["inventory"]["cooked_beef"] == 34
            await supervisor.run(task_id, resume=True)
            assert len(sent) == 2
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        store.close()
