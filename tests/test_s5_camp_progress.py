from copy import deepcopy
import time

import pytest

from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import record_action_progress, restore_s5_night_camp
from voxkin.agent.progress_monitor import review
from voxkin.agent.tasks import TaskStore


@pytest.fixture
def camp(tmp_path):
    now = time.time()
    old = dict(session_id="old", world_id="paper:w", revision=40, ready=True, alive=True, is_day=True,
               on_fire=False, dimension="overworld", health=20, food=20, inventory_free_slots=12,
               position={"x": 91.5, "y": 67, "z": 51.5},
               shelter=dict(sealed=True, inside=True, missing_blocks=0, unsafe_blocks=0,
                            size=3, position=dict(x=91, y=66, z=51)),
               inventory=dict(iron_ingot=1, diamond_pickaxe=1, shield=1, cobblestone=70, iron_sword=1),
               executor=dict(safety_active=False, safety_handoff_pending=False, active_action_id=None))
    current = deepcopy(dict(old, session_id="new", revision=3))
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        runtime = GoalRuntime(goal_for_stage("S5", budget_mode="adaptive"), store, None, lambda: current)
        runtime.task_id = store.create_task("S5", "S5").id
        state = runtime.state = runtime._new_state()
        state.update(created_at=now-1200, deadline_at=now-2, night_required=True, last_observation=old,
                     cognitive_signal="RECOVERY_FAILED")
        runtime._progress.initialize(state)
        runtime._progress.observe(state, old, now-100)
        state["autonomy"].update(phase="SUSPENDED", reason="budget_recovery_exhausted", review_reason="STAGNATION",
                                  local_recoveries=1, escalations=2, incident_open=True, receipt_ids=["camp"], dispatches=25)
        state["counters"]["actions"] = 12
        begin = dict(goal_id="stage:s5", tool="make_shelter", action_id="camp", session_id="old",
                     revision=20, method_key="s5:make_shelter:day:4")
        state["action_history"] = [dict(begin, revision=19, action_id="old-attempt", receipt_confirmed=True,
                                        result_data={"observation": dict(old, revision=20, is_day=False)})]
        end = dict(action_id="camp", tool="make_shelter", status="succeeded")
        rows = [dict(kind="goal_action_started", payload=begin, created_at=now-608),
                dict(kind="goal_action_finished", payload=end, created_at=now-590)]
        yield state, current, rows, now
    finally:
        store.close()


def test_camp_restores_one_window_from_completion_not_restart(camp):
    state, current, rows, now = camp
    before = deepcopy(state)
    assert review(deepcopy(state), current, now)[0] == "budget_recovery_exhausted"
    assert restore_s5_night_camp(state, current, rows, now)
    assert review(state, current, now) == ("", None)
    assert state["deadline_at"] == rows[-1]["created_at"] + state["budget"]["max_elapsed_s"]
    for key in ("hard_deadline_at", "dispatches", "local_recoveries", "escalations", "ineffective_actions"):
        assert state["autonomy"][key] == before["autonomy"][key]
    assert state["counters"] == before["counters"]
    state["autonomy"]["reason"] = "budget_recovery_exhausted"
    assert not restore_s5_night_camp(state, current, rows, now+30)


@pytest.mark.parametrize("cause", [
    "daytime_dispatch", "unrelated_night", "expired", "not_started", "foreign", "no_shelter", "departed", "changed_camp", "missing", "conflict",
    "wrong_id", "wrong_session", "stale", "prior_day_only", "hard_actions", "hard_time", "unverified",
    "preempted", "resource", "pending", "safety", "interrupted", "unrelated",
])
def test_no_spurious_credit(camp, cause):
    state, current, rows, now = camp
    m = state["autonomy"]
    if cause == "daytime_dispatch":
        state["night_required"] = False
        state["last_observation"]["is_day"] = False
        state["action_history"][0]["result_data"]["observation"]["is_day"] = True
    elif cause == "unrelated_night":
        state["action_history"][0]["result_data"]["observation"]["revision"] = 19
    elif cause == "expired":
        now = rows[-1]["created_at"] + state["budget"]["max_elapsed_s"]
    elif cause == "not_started":
        rows[-1]["payload"]["started"] = False
    elif cause == "foreign":
        current["world_id"] = "other"
    elif cause == "no_shelter":
        state["last_observation"]["shelter"]["sealed"] = False
    elif cause == "departed":
        current["shelter"]["inside"] = False
    elif cause == "changed_camp":
        current["shelter"]["position"]["x"] += 1
    elif cause == "missing":
        rows.pop()
    elif cause == "conflict":
        rows.append(rows[-1])
    elif cause == "wrong_id":
        m["receipt_ids"].append("other")
    elif cause == "wrong_session":
        rows[0]["payload"]["session_id"] = "not-old"
    elif cause == "stale":
        current.update(session_id="old", revision=40)
    elif cause == "prior_day_only":
        state["night_required"] = False
    elif cause == "hard_actions":
        m["dispatches"] = state["budget"]["hard_actions"]
    elif cause == "hard_time":
        m["hard_deadline_at"] = now
    elif cause == "unverified":
        rows[-1]["payload"]["verified"] = False
    elif cause == "preempted":
        rows[-1]["payload"]["status"] = "preempted"
    elif cause == "resource":
        m["objective"] = "flint"
    elif cause == "pending":
        state["pending_action"] = {"action_id":"unresolved"}
    elif cause == "safety":
        current["executor"]["safety_active"] = True
    elif cause == "interrupted":
        state["cognitive_signal"] = "NAV_LIVELOCK"
    elif cause == "unrelated":
        rows[0]["payload"]["method_key"] = "s5:collect_flint"
    old = deepcopy(state)
    assert not restore_s5_night_camp(state, current, rows, now)
    assert state == old


@pytest.mark.parametrize("cause", ["ok", "not_verified", "no_proof", "not_started", "not_inside", "foreign",
                                   "stale", "day", "saved_expired", "no_timestamp"])
def test_live_first_camp_only(camp, cause):
    state, _, rows, now = camp
    m = state["autonomy"]
    m.update(phase="PROGRESSING", reason="", review_reason="", receipt_ids=[])
    m["hard_deadline_at"] = now+300
    observed = deepcopy(dict(state["last_observation"], revision=41, is_day=False))
    if cause == "day":
        observed["is_day"] = True
    if cause == "not_inside":
        observed["shelter"]["inside"] = False
    if cause == "foreign":
        observed["world_id"] = "foreign"
    if cause == "stale":
        observed["revision"] = 21
    row = dict(rows[0]["payload"], expected_condition={"type":"sealed_camp","camp_day":4},
               baseline_world_id="paper:w", receipt_confirmed=cause!="no_proof", status="succeeded")
    row["terminal_saved"] = True
    if cause != "no_timestamp":
        row["camp_terminal_at"] = now-2000 if cause == "saved_expired" else now-10
    for aid in ("camp", "again"):
        data = dict(started=cause!="not_started", observation=observed)
        record_action_progress(state, dict(row, action_id=aid), data, now, verified=cause!="not_verified")
    assert bool(state["progress_watchdog"].get("s5_night_camp")) == (cause=="ok")
    if cause=="ok":
        assert state["progress_watchdog"]["s5_night_camp"]["action_id"] == "camp"
        assert state["progress_watchdog"]["s5_night_camp"]["finished_at"] == now-10
        assert state["deadline_at"] == now+300
        assert m["verified_progress"] == 1
