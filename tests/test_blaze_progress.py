from copy import deepcopy
from dataclasses import asdict
import time

import pytest

from voxkin.agent.blaze_progress import restore_combat_method_retries
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import observe_progress, record_action_progress
from voxkin.agent.progress_monitor import initialize_monitor, review
from voxkin.agent.runner import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def position(x):
    return {"x": x, "y": 57, "z": 251}


def observation(revision=1, *, session="world-16", x=270, rods=0):
    return {"session_id": session, "revision": revision, "dimension": "the_nether", "ready": True, "alive": True,
            "position": position(x), "nether_footing": position(x), "health": 20, "food": 20,
            "inventory": {"blaze_rod": rods}}


def scenario():
    state = {"stage": "S5", "created_at": 0, "deadline_at": 1800,
             "budget": asdict(goal_for_stage("S5", budget_mode="adaptive").budget), "counters": {"actions": 0}}
    initialize_monitor(state)
    observe_progress(state, observation(), 0)
    return state


def report(state, revision, combat, *, x=256, session="world-16", rods=0, origin=256):
    obs = observation(revision, session=session, x=x, rods=rods)
    pending = {"session_id": session, "revision": revision - 1, "action_id": f"{session}-{revision}",
               "tool": "collect_blaze_rods", "baseline_position": position(origin), "receipt_confirmed": True,
               "progress_before": state["autonomy"]["verified_progress"]}
    state["counters"]["actions"] += 1
    record_action_progress(state, pending, {"observation": obs, "blaze_combat": combat}, revision)
    return obs


def closing():
    return {"start": position(270), "end": position(256), "visited": [position(x) for x in range(269, 255, -1)],
            "last_approach": {"target_id": 111, "target": {"x": 252.5, "y": 57, "z": 251.5},
                              "from": position(257), "to": position(256), "distance_before": 5, "distance_after": 4}}


def test_real_approach_then_two_empty_receipts_keep_the_original_goal():
    state = scenario()
    report(state, 2, {"swings": 1}, x=270)
    report(state, 3, closing(), origin=270)
    assert state["progress_watchdog"]["last_progress"] == "blaze_approach"
    report(state, 4, {"swings": 1})
    obs = report(state, 5, {"swings": 1})
    assert review(state, obs, 5) == ("", None)
    assert state["autonomy"]["verified_progress"] == 1
    assert state["autonomy"]["ineffective_actions"] == 3
    assert state["progress_watchdog"]["milestone_peaks"]["blaze_rod"] == 0


def test_stationary_enemy_motion_and_rewalking_the_same_corridor_do_not_refill():
    state = scenario()
    report(state, 2, closing(), origin=270)
    wrong = closing()
    wrong["last_approach"]["target"]["x"] -= 10
    wrong["last_approach"]["target_id"] = 223
    report(state, 3, wrong, origin=270)
    report(state, 4, dict(closing(), visited=[]), origin=270)
    report(state, 5, closing(), origin=270)
    report(state, 6, closing(), origin=256)
    assert state["autonomy"]["verified_progress"] == 1
    assert state["autonomy"]["blaze"]["credits"] == 1


def test_identified_hits_and_observed_deaths_are_bounded_and_drop_is_independent():
    state = scenario()
    hit = {"swings": 2, "confirmed_hits": 1, "hit_target_ids": [111]}
    report(state, 2, hit)
    report(state, 3, hit)
    report(state, 4, {"swings": 7, "confirmed_hits": 1})
    report(state, 5, {"confirmed_deaths": 1, "death_target_ids": [111]})
    monitor = state["autonomy"]
    assert monitor["verified_progress"] == 2
    assert state["progress_watchdog"]["milestone_peaks"]["blaze_rod"] == 0
    for revision in range(6, 16):
        report(state, revision, dict(hit, hit_target_ids=[revision]))
    assert monitor["blaze"]["credits"] == 6
    assert monitor["verified_progress"] == 6
    observe_progress(state, observation(1, session="reconnected", x=256), 16)
    report(state, 2, hit, session="reconnected", rods=1)
    assert monitor["blaze"]["credits"] == 1
    assert monitor["blaze"]["hits"].count("reconnected:111") == 1
    assert state["progress_watchdog"]["milestone_peaks"]["blaze_rod"] == 1
    for revision in range(3, 9):
        report(state, revision, dict(hit, hit_target_ids=[revision]), session="reconnected", rods=0)
    report(state, 9, dict(hit, hit_target_ids=[82]), session="reconnected", rods=1)
    assert monitor["blaze"]["credits"] == 6
    assert "reconnected:82" not in monitor["blaze"]["hits"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["adaptive", "acceptance"])
async def test_partial_rod_receipts_charge_only_their_method_and_keep_hard_limits(tmp_path, mode):
    store = TaskStore(tmp_path / "rods.db")
    store.initialize()
    goal = goal_for_stage("S5", budget_mode=mode)
    obs = observation()
    obs.update(executor={"active_action_id": None, "safety_active": False})
    evidence = {}
    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        obs["revision"] += 1
        return ActionResult(action_id, False, status="partial",
                            data={"observation": deepcopy(obs), "blaze_combat": dict(evidence)})
    try:
        sup = GoalSupervisor(goal, store, dispatch, lambda: obs)
        sup.task_id, sup.state = store.create_task("收棒", "S5").id, sup._new_state()
        initialize_monitor(sup.state)
        observe_progress(sup.state, obs, time.time())
        counters = sup.state["counters"]
        key = "s5:collect_blaze_rods:stock:2:area:8:8"
        step = StepSpec("收棒", "collect_blaze_rods", {"count": 2}, {"type": "inventory", "items": {"blaze_rod": 2}})
        counters["method_failures"]["different"] = 4
        # _29 的 8:8 区域共九份真实收棒回执。第 2、4、6 份带有首次命中/死亡证据。
        for n, target in enumerate((0, 106, 0, 224, 0, 475, 0, 0, 0), 1):
            evidence = {}
            if target:
                evidence.update(confirmed_hits=1, hit_target_ids=[target])
                if target != 106:
                    evidence.update(confirmed_deaths=1, death_target_ids=[target])
            outcome = await sup._execute_step(step, key, 8)
            if mode == "acceptance" and n >= goal.budget.max_attempts_per_method:
                assert outcome == "blocked"
                break
            assert outcome == "retry"
            if mode == "adaptive":
                assert counters["method_failures"][key] == (1, 0, 1, 0, 1, 0, 1, 2, 3)[n-1]
        if mode == "acceptance":
            assert sup._method_failure_count(key) == goal.budget.max_attempts_per_method
            return
        monitor = sup.state["autonomy"]
        assert counters["attempts"][key] == 9 and counters["method_failures"]["different"] == 4
        assert monitor["verified_progress"] == 3 and not obs["inventory"]["blaze_rod"]
        assert monitor.get("review_reason") != "RETRY_EXHAUSTED"
        # 恢复旧存档只在实体账本与物理回执逐条完全吻合时修正本方法。时间和原已花预算保持。
        legacy = deepcopy(sup.state)
        del legacy["autonomy"]["method_receipts"]
        legacy["counters"]["method_failures"][key] = 9
        legacy.update(cognitive_signal="RETRY_EXHAUSTED", cognitive_checkpoint={"original_method": "next_scout",
                      "facts": {"interrupt": "RETRY_EXHAUSTED", "failed_action_id": legacy["action_history"][-1]["action_id"]}})
        legacy["autonomy"].update(last_method=key, review_reason="RETRY_EXHAUSTED", escalations=1, phase="SUSPENDED")
        incomplete = deepcopy(legacy)
        del incomplete["action_history"][1]
        restore_combat_method_retries(incomplete)
        assert incomplete["counters"]["method_failures"][key] == 9 and incomplete["cognitive_signal"] == "RETRY_EXHAUSTED"
        restore_combat_method_retries(legacy)
        assert legacy["counters"]["method_failures"] == {key: 3, "different": 4}
        assert legacy["autonomy"]["escalations"] == 1 and legacy["autonomy"]["phase"] == "SUSPENDED"
        assert "cognitive_signal" not in legacy and legacy["deadline_at"] == sup.state["deadline_at"]
        # 迟到的同一份可信回执不能重复加时、归零或再扣次数。
        saved = deepcopy((monitor, counters, sup.state["deadline_at"]))
        for row in sup.state["action_history"]:
            record_action_progress(sup.state, row, row["result_data"], time.time() + 3600)
            sup._mark_attempt(key, pending=row)
        assert saved == (monitor, counters, sup.state["deadline_at"])
        for _ in range(6):
            assert await sup._execute_step(step, key, 8) == "retry"
        assert counters["method_failures"][key] == 9 and monitor["review_reason"] == "RETRY_EXHAUSTED"
        assert await sup._execute_step(step, key, 8) == "blocked"
        assert counters["attempts"][key] == counters["actions"] == monitor["dispatches"] == 15
        assert monitor["hard_deadline_at"] == saved[0]["hard_deadline_at"]
    finally:
        store.close()
