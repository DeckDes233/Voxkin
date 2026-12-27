from copy import deepcopy
import time
from unittest.mock import AsyncMock, Mock

import pytest

from voxkin.agent.goal_dispatch import reserve_action
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import observe_progress, record_action_progress, restore_s5_food_delivery, restore_s5_night_camp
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


def test_respawn_empty_inventory_starts_one_baseline_without_credit_for_dying(camp):
    state, current, _, now = camp
    state.update(last_death_at_action=10, s5_rebuilding_field_gear=True,
                 pending_respawn=dict(session_id="old", revision=41))
    current["inventory"] = {}
    watch = state["progress_watchdog"]
    watch["milestone_peaks"]["food_stock"] = 3
    monitor = state["autonomy"]
    previous, deadline = monitor["verified_progress"], state["deadline_at"]
    observe_progress(state, current, now)
    assert watch["s5_rebuild_peaks"]["food_stock"] == 0
    assert monitor["verified_progress"] == previous and state["deadline_at"] == deadline
    observe_progress(state, dict(current, inventory={"beef": 1}, revision=4), now+10)
    assert monitor["verified_progress"] == previous+1 and watch["last_progress"] == "rebuild:food_stock"
    assert watch["milestone_peaks"]["food_stock"] == 3
    observe_progress(state, dict(current, revision=5), now+15)
    observe_progress(state, dict(current, inventory={"beef": 1}, revision=6), now+20)
    assert monitor["verified_progress"] == previous+1 and watch["s5_rebuild_peaks"]["food_stock"] == 1


def test_old_death_and_later_empty_meals_do_not_reopen_rebuild(camp):
    state, current, _, now = camp
    state.update(last_death_at_action=1, s5_rebuilding_field_gear=False)
    state["last_observation"]["inventory"] = {"beef": 1}
    watch = state["progress_watchdog"]
    watch["milestone_peaks"]["food_stock"] = 3
    before = state["autonomy"]["verified_progress"], state["deadline_at"]
    observe_progress(state, dict(current, inventory={}), now)
    observe_progress(state, dict(current, inventory={"beef": 1}, revision=4), now+10)
    assert "s5_respawn_baseline" not in watch and "s5_rebuild_peaks" not in watch
    assert before == (state["autonomy"]["verified_progress"], state["deadline_at"])


@pytest.mark.asyncio
async def test_meal_resume_waits_for_a_new_frame_before_accounting(camp, tmp_path):
    state, _, rows, _ = camp
    _prepare_meal(camp)
    old = state["last_observation"]
    state.update(status="recovering", recovery={"reason": "explicit_resume", "needs_reconcile": False})
    frames = iter([old, old, dict(old, revision=41)])
    store = TaskStore(tmp_path / "resume.db")
    store.initialize()
    try:
        task_id = store.create_task("S5", "S5").id
        store.save_goal_state(task_id, state)
        for row in rows:
            store.log_event(task_id, row["kind"], row["payload"])

        def read():
            frame = next(frames, None)
            if frame is None:
                runtime.stop("验证首帧处理后停止")
                return dict(old, revision=42)
            return frame

        runtime = GoalRuntime(goal_for_stage("S5", budget_mode="adaptive"), store, None, read)
        runtime._wait_for_observation = AsyncMock()
        await runtime.run(task_id, resume=True)
        assert runtime._wait_for_observation.await_count == 2
        assert runtime.state["progress_watchdog"]["s5_respawn_baseline"]["action_id"] == "follow"
        assert runtime.state["autonomy"]["dispatches"] == state["autonomy"]["dispatches"]
        assert runtime.state["autonomy"]["hard_deadline_at"] == state["autonomy"]["hard_deadline_at"]
    finally:
        store.close()


def _prepare_meal(camp):
    state, current, rows, _ = camp
    state.update(last_death_at_action=10, s5_rebuilding_field_gear=True, cognitive_signal=None)
    old = state["last_observation"]
    old["inventory"] = current["inventory"] = {"beef": 1, "leather": 1}
    monitor = state["autonomy"]
    monitor.update(review_reason="RETRY_EXHAUSTED", failed_tool="hunt_animal", failed_action_id="search",
                   receipt_ids=["search", "follow"])
    search = dict(goal_id="stage:s5", action_id="search", tool="hunt_animal", session_id="search", revision=5,
                  receipt_confirmed=True, status="partial",
                  result_data={"observation": dict(old, session_id="search", revision=7, inventory={})})
    state["action_history"] = [search]
    rows[0]["payload"].update(action_id="follow", tool="hunt_animal", method_key="s5:food_contact:search")
    rows[1]["payload"].update(action_id="follow", tool="hunt_animal", condition="背包满足")


@pytest.mark.parametrize("issue", ["ok", "wrong_world", "not_started", "missing_receipt", "expired", "stale",
                                   "no_meat", "wrong_source", "hard_count", "pending", "duplicate", "no_death",
                                   "wrong_goal", "wrong_session"])
def test_post_death_delivery_restores_only_from_confirmed_receipt(camp, issue):
    _prepare_meal(camp)
    state, current, rows, now = camp
    old, monitor = state["last_observation"], state["autonomy"]
    if issue == "wrong_world":
        current["world_id"] = "paper:foreign"
    elif issue == "not_started":
        rows[1]["payload"]["started"] = False
    elif issue == "missing_receipt":
        rows.pop()
    elif issue == "expired":
        now += 3000
    elif issue == "stale":
        current.update(session_id=old["session_id"], revision=old["revision"])
    elif issue == "no_meat":
        current["inventory"] = {"leather": 1}
    elif issue == "wrong_source":
        rows[0]["payload"]["method_key"] = "s5:food_contact:other"
    elif issue == "hard_count":
        monitor["dispatches"] = state["budget"]["hard_actions"]
    elif issue == "pending":
        state["pending_action"] = {"action_id": "another"}
    elif issue == "duplicate":
        rows.append(deepcopy(rows[-1]))
    elif issue == "wrong_goal":
        rows[1]["payload"]["goal_id"] = "stage:s4"
    elif issue == "wrong_session":
        rows[1]["payload"]["session_id"] = "other"
    elif issue == "no_death":
        del state["last_death_at_action"]
    before = deepcopy(state)
    assert restore_s5_food_delivery(state, current, rows, now) == (issue == "ok")
    if issue != "ok":
        assert before == state
        return
    assert review(state, current, now) == ("", None)
    assert state["deadline_at"] == rows[-1]["created_at"] + state["budget"]["max_elapsed_s"]
    assert state["progress_watchdog"]["s5_rebuild_peaks"]["food_stock"] == 1
    assert monitor["verified_progress"] == before["autonomy"]["verified_progress"] + 1
    for key in ("hard_deadline_at", "dispatches", "local_recoveries", "escalations", "ineffective_actions"):
        assert monitor[key] == before["autonomy"][key]
    assert state["counters"] == before["counters"]
    monitor["reason"] = "budget_recovery_exhausted"
    assert not restore_s5_food_delivery(state, current, rows, now+1)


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


def _flooded_exit(camp):
    state, current, _, now = camp
    current.update(world_id="paper:w", is_day=False, time=18764, day=8, shelter_position_inside=True,
                   overworld_search_hostiles=[], overworld_mining_hostiles=[], food=12, inventory={"dirt": 9},
                   surface_access={"in_water": True, "open_water": True})
    current["shelter"].update(sealed=False, inside=False, missing_blocks=2)
    before = dict(deepcopy(current), session_id="old", revision=22)
    state["action_history"] = [
        dict(tool="leave_shelter", status="blocked", action_id="breach", receipt_confirmed=True,
             session_id="old", revision=20, goal_id="stage:s5", baseline_world_id=current["world_id"],
             result_data=dict(started=True, observation=before)),
        dict(tool="swim_out", status="failed", action_id="swim", receipt_confirmed=True),
    ]
    state["progress_watchdog"]["s5_night_camp"] = {"action_id": "older"}
    observe_progress(state, current, now)
    runtime = GoalRuntime(goal_for_stage("S5", budget_mode="adaptive"), None, None, lambda: current)
    runtime.state = state
    return runtime, state, current


@pytest.mark.asyncio
async def test_flooded_camp_keeps_the_previous_budget_and_verifies_drain_separately(camp):
    runtime, state, wet = _flooded_exit(camp)
    monitor = state["autonomy"]
    original = deepcopy(monitor)
    plan = await runtime._plan_stage_action(wet, set(), "", None)
    assert plan.step.tool == "swim_out" and plan.step.arguments == {"seal_camp": True}
    assert monitor["hard_deadline_at"] == original["hard_deadline_at"]
    assert monitor["dispatches"] == original["dispatches"]
    for change in ({"world_id": "elsewhere"}, {"shelter_position_inside": False},
                   {"executor": {"safety_handoff_pending": True}}, {"ready": False},
                   {"session_id": "old", "revision": 20}):
        assert runtime._stage_policy._s5_flooded_camp(dict(wet, **change), monitor) is None
    wet["executor"]["safety_active"] = True
    assert runtime._admit_step(plan) == "retry"
    wet["executor"]["safety_active"] = False
    dry = dict(deepcopy(wet), revision=5, surface_access={"settled_dry_footing": True})
    dry["shelter"].update(sealed=True, inside=True, missing_blocks=0)
    pending = dict(action_id="seal", tool="swim_out", goal_id="stage:s5", session_id="new", revision=3,
                   receipt_confirmed=True, status="succeeded", baseline_world_id=wet["world_id"],
                   expected_condition=plan.step.verify)
    data = dict(observation=dry, started=True, oxygen=20, events=["camp_drained"])
    verify = runtime._verify_pending_method_condition
    assert verify(plan.step.verify, dry, pending, "succeeded", data)[0]
    assert verify(plan.step.verify, dry, pending, "succeeded", dict(data, oxygen=None, dry_ticks=100))[0]
    for change in ({"oxygen": 10}, {"events": ["connected_bank_reached"]}, {"started": False},
                   {"oxygen": None, "dry_ticks": 99}, {"observation": dict(dry, on_fire=True)},
                   {"observation": dict(dry, health=0)},
                   {"observation": wet}, {"observation": dict(dry, revision=3)},
                   {"observation": dict(dry, executor={"safety_active": True})}):
        assert not verify(plan.step.verify, dry, pending, "succeeded", dict(data, **change))[0]
    assert runtime._stage_policy._s5_flooded_camp(dry, monitor)[0] is None
    daytime = dict(dry, time=550, day=9, is_day=True)
    step, key = runtime._stage_policy._s5_flooded_camp(daytime, monitor)
    assert step.tool == "leave_shelter" and step.arguments == {"camp_column": True}
    top = dict(daytime, position=dict(daytime["position"], y=70), revision=7, shelter_position_inside=False)
    top["shelter"] = dict(daytime["shelter"], sealed=False, inside=False)
    pending.update(action_id="exit", tool="leave_shelter", revision=5, expected_condition=step.verify, method_key=key)
    delivered = dict(observation=top, started=True, events=["camp_column_landed"])
    assert verify(step.verify, top, pending, "succeeded", delivered)[0]
    assert not verify(step.verify, wet, pending, "succeeded", dict(delivered, observation=wet))[0]
    record_action_progress(state, pending, delivered, time.time(), verified=True)
    watchdog = state["progress_watchdog"]
    assert watchdog["s5_camp_exit_source"] == "breach" and watchdog["s5_night_camp"] == {"action_id": "older"}
    after = monitor["verified_progress"]
    record_action_progress(state, pending, delivered, time.time(), verified=True)
    assert monitor["verified_progress"] == after
    assert runtime._stage_policy._s5_flooded_camp(daytime, monitor) is None
    assert monitor["hard_deadline_at"] == original["hard_deadline_at"]


def test_flooded_camp_rejects_foreign_failures_duplicate_attempts_and_hard_limits(camp):
    runtime, state, wet = _flooded_exit(camp)
    monitor = state["autonomy"]
    choose = runtime._stage_policy._s5_flooded_camp
    _, key = choose(wet, monitor)
    for field, value in (("dispatches", state["budget"]["hard_actions"]), ("hard_deadline_at", time.time() - 1)):
        old = monitor[field]
        monitor[field] = value
        assert choose(wet, monitor) is None
        monitor[field] = old
    row = state["action_history"][0]
    for change in ({"receipt_confirmed": False}, {"goal_id": "stage:s2"}, {"baseline_world_id": "elsewhere"},
                   {"status": "rejected_before_start"}, {"revision": 22}):
        state["action_history"][0] = dict(row, **change)
        assert choose(wet, monitor) is None
    state["action_history"][0] = row
    state["counters"]["method_failures"][key] = 1
    assert choose(wet, monitor) is None
    assert not runtime._verify_method_condition({"type": "outside_shelter"}, dict(wet, shelter_position_inside=False))[0]
    assert not runtime.verifier.check({"type": "result_event", "event": "connected_bank_reached"}, wet,
                                      {"events": ["connected_bank_reached"]})[0]


@pytest.mark.asyncio
async def test_recover_open_column_only_after_matching_failed_exit(camp):
    runtime, state, world = _flooded_exit(camp)
    monitor = state["autonomy"]
    world.update(is_day=True, time=3300, day=9, surface_access={"settled_dry_footing": True})
    world["shelter"].update(missing_blocks=1)
    end = dict(deepcopy(world), session_id="prior", revision=72)
    original = "s5:s5_camp_exit:breach"
    condition = {"type": "outside_shelter", "site": "s5_camp_exit", "origin": "breach",
                 "center": deepcopy(world["shelter"]["position"])}
    row = dict(tool="leave_shelter", goal_id="stage:s5", action_id="first_jump", method_key=original,
               arguments={"camp_column": True}, expected_condition=condition, status="blocked",
               baseline_world_id=world["world_id"], session_id="prior", revision=68,
               receipt_confirmed=True, terminal_saved=True, result_data=dict(started=True, observation=end))
    state["action_history"].append(row)
    monitor.update(failed_action_id="first_jump", failed_tool="leave_shelter", last_method=original)
    before = monitor["dispatches"], monitor["hard_deadline_at"]
    state["counters"]["method_failures"][original] = 1
    plan = await runtime._plan_stage_action(world, set(), "", None)
    assert plan.method_key == original + ":open" and plan.step.verify == condition
    assert plan.step.arguments == {"camp_column": True, "open_column_only": True}
    assert (monitor["dispatches"], monitor["hard_deadline_at"]) == before
    choose = runtime._stage_policy._s5_flooded_camp
    for change in ({"session_id": "prior", "revision": 70}, {"on_fire": True}, {"is_day": False},
                   {"overworld_search_hostiles": ["skeleton"]}, {"surface_access": {"in_water": True}},
                   {"shelter": dict(world["shelter"], missing_blocks=2)}):
        assert choose(dict(world, **change), monitor) is None
    for change in ({"receipt_confirmed": False}, {"goal_id": "stage:s6"}, {"terminal_saved": False},
                   {"arguments": plan.step.arguments}, {"expected_condition": dict(condition, origin="different")},
                   {"action_id": "later"}, {"revision": 74}):
        state["action_history"][-1] = dict(row, **change)
        assert choose(world, monitor) is None
    state["action_history"][-1] = row
    world["shelter"]["unsafe_blocks"] = 1
    assert runtime._admit_step(plan) == "retry"
    world["shelter"]["unsafe_blocks"] = 0
    state["counters"]["method_failures"][plan.method_key] = 1
    assert choose(world, monitor) is None
    state["counters"]["method_failures"].pop(plan.method_key)
    unstarted = dict(row, status="rejected_before_start", action_id="reject", method_key=plan.method_key,
                     session_id="new", revision=world["revision"], arguments=plan.step.arguments,
                     result_data=dict(started=False, admission=dict(started=False, retryable=True, reason="stale_observation")))
    state["action_history"].append(unstarted)
    assert choose(world, monitor) is None
    world["revision"] += 1
    assert choose(world, monitor) == (plan.step, plan.method_key)
    for change in ({"arguments": {"camp_column": True}}, {"receipt_confirmed": False},
                   {"status": "blocked"}, {"result_data": dict(unstarted["result_data"], started=True)},
                   {"method_key": original}, {"baseline_world_id": "paper:elsewhere"}):
        state["action_history"][-1] = dict(unstarted, **change)
        assert choose(world, monitor) is None
    state["action_history"][-1] = unstarted
    state["counters"]["admission_retries"] = {plan.method_key: 3}
    assert choose(world, monitor) is None
    state["counters"]["admission_retries"].clear()
    state["counters"]["admission_rejections_total"] = {plan.method_key: 3}
    assert choose(world, monitor) is None
    state["counters"]["admission_rejections_total"].clear()
    state["action_history"].pop()
    runtime.store = Mock()
    runtime.task_id = 6
    runtime._save = Mock()
    initial = monitor["local_recoveries"], state["counters"]["actions"], monitor["hard_deadline_at"]
    for expected in ("retry", "retry", "blocked"):
        current = await runtime._plan_stage_action(world, set(), "", None)
        prepared = runtime._admit_step(current)[0]
        pending = prepared.pending
        reserve_action(state, prepared)
        runtime._progress.reserve(state, pending, pending["started_at"])
        pending["receipt_confirmed"] = True
        world["revision"] += 1
        result = await runtime._handle_admission_rejection(
            pending, dict(unstarted["result_data"], observation=deepcopy(world)), plan.method_key)
        assert result == expected
    assert state["block_reason"] == "budget_admission_retries"
    assert initial == (monitor["local_recoveries"], state["counters"]["actions"], monitor["hard_deadline_at"])
    state["counters"]["admission_retries"].clear()
    assert choose(dict(world, session_id="reconnected", revision=1), monitor) is None
