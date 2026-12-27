from __future__ import annotations

import json
from contextlib import closing
from copy import deepcopy

import pytest

from voxkin.agent.actions import ActionDispatcher, ActionError
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS
from voxkin.agent.receipt_evidence import receipt_evidence
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


WORLD = "paper:ab120000000000000000000000000000"
SESSION = "029f513d-46fc-4c83-97c2-7a42cdc369e4"
ACTION_ID = "1a2b3c4d5e6f"


def _world(revision=41, x=12):
    return {
        "world_id": WORLD, "session_id": SESSION, "revision": revision, "ready": True, "alive": True,
        "health": 17, "food": 10, "dimension": "overworld", "day": 9,
        "position": {"x": x, "y": 72, "z": 7.5}, "inventory": {"coal": 2, "raw_mutton": 3},
        "shelter": {"position": {"x": 14, "y": 71, "z": 7}, "size": 3, "sealed": True, "inside": True,
                    "bounds": {"min": {"x": 13, "y": 71, "z": 6}, "max": {"x": 15, "y": 74, "z": 8}}},
        "shelter_position_inside": True,
        "surface_access": {"dry_footing": True, "settled_dry_footing": False,
                           "in_water": False, "connected_land": True},
        "executor": {"active_action_id": None, "safety_active": False},
    }


def _pending(**changes):
    return {
        "action_id": ACTION_ID, "goal_id": "stage:s5", "tool": "leave_shelter",
        "baseline_world_id": WORLD, "session_id": SESSION, "revision": 40,
        "expected_condition": {"type": "outside_shelter", "site": "s5_camp_exit", "origin": "6f5e4d3c2b1a",
                               "center": {"x": 14, "y": 71, "z": 7}},
        **changes,
    }


def _receipt(data, *, status="succeeded", confirmed=True, pending=None, action_id=ACTION_ID):
    return receipt_evidence(pending or _pending(), status, data, confirmed=confirmed, action_id=action_id)


def test_receipt_projects_only_bounded_structured_evidence():
    observation = _world()
    observation.update(players=[{"name": "private player"}], resource_sites={"whole_map": ["too large"]})
    observation["position"]["player"] = "private name"
    observation["shelter"]["owner"] = "private name"
    observation["surface_access"]["buried_map"] = {"storage": "private inventory"}
    observation["food"] = float("nan")
    expected = {"type": "inventory", "site": "s5_night_wood", "night_wood_day": 9,
                "count": 3, "items": {"oak_log": 3}, "center": {"x": 14, "y": 71, "z": 7},
                "origin": "6f5e4d3c2b1a", "notes": "private notes", "radius": float("inf")}
    data = {"session_id": SESSION, "started": True, "state_revision": 40, "observation": observation,
            "text": "private details"}
    baseline = _pending(expected_condition=expected)
    before = deepcopy(data)
    evidence = _receipt(data, pending=baseline)

    assert evidence["receipt_confirmed"] is True and evidence["unavailable_reason"] is None
    assert {key: evidence[key] for key in ("action_id", "goal_id", "world_id", "session_id", "revision", "state_revision")} == {
        "action_id": ACTION_ID, "goal_id": "stage:s5", "world_id": WORLD, "session_id": SESSION,
        "revision": 40, "state_revision": 40,
    }
    assert evidence["observation"]["food"] is None
    assert evidence["observation"]["position"] == {"x": 12, "y": 72, "z": 7.5}
    assert evidence["observation"]["surface_access"] == _world()["surface_access"]
    assert evidence["observation"]["shelter"] == _world()["shelter"]
    assert evidence["expected_condition"] == {
        "type": "inventory", "site": "s5_night_wood", "night_wood_day": 9, "count": 3,
        "items": {"oak_log": 3}, "center": {"x": 14, "y": 71, "z": 7}, "origin": "6f5e4d3c2b1a", "radius": None,
    }
    assert "private" not in json.dumps(evidence, allow_nan=False)
    assert data["observation"]["position"] == before["observation"]["position"]


def test_receipt_rejects_large_or_private_inventory_instead_of_omitting_item_counts():
    observation = _world()
    observation["inventory"] = {f"item_{i}": 1 for i in range(65)}
    large = _receipt({"started": True, "observation": observation})
    assert large["observation"]["inventory"] is None
    observation["inventory"] = {"minecraft:coal": 1, "sk_do_not_log": 4}
    invalid = _receipt({"started": True, "observation": observation})
    assert invalid["observation"]["inventory"] is None
    assert "do_not_log" not in json.dumps(invalid, allow_nan=False)


@pytest.mark.parametrize(("patch", "expected"), [
    ({"started": False}, "not_started"),
    ({"admission": {"started": False}}, "conflicting_started"),
    ({"state_revision": 42}, "request_revision_mismatch"),
    ({"observation": None}, "missing_observation"),
    ({"observation": _world(revision=40)}, "stale_observation"),
    ({"observation": {**_world(), "session_id": "other-session"}}, "observation_identity_mismatch"),
    ({"observation": {**_world(), "world_id": "other-world"}}, "observation_identity_mismatch"),
    ({"observation": {**_world(), "revision": float("inf")}}, "missing_observation_revision"),
    ({"session_id": "old-session"}, "receipt_identity_mismatch"),
])
def test_foreign_stale_or_rejected_receipt_never_publishes_an_observation(patch, expected):
    result = _receipt({"started": True, "state_revision": 40, "observation": _world(), **patch})
    assert result["observation"] is None
    assert result["unavailable_reason"] == expected
    if expected == "conflicting_started":
        assert result["started"] is None
    elif expected == "not_started":
        assert result["started"] is False and result["receipt_confirmed"] is True


def test_missing_started_does_not_borrow_live_state_or_assume_the_action_ran():
    result = _receipt({"observation": _world()})
    assert result["started"] is result["state_revision"] is result["observation"] is None
    assert result["unavailable_reason"] == "missing_started"


def test_nonterminal_or_unconfirmed_receipt_cannot_expose_observation_even_with_fields():
    data = {"started": True, "observation": _world()}
    running = _receipt(data, status="running")
    unconfirmed = _receipt(data, confirmed=False)
    no_action_id = _receipt(data, action_id="")
    for result in (running, unconfirmed, no_action_id):
        assert result["receipt_confirmed"] is False and result["observation"] is None
    assert [value["unavailable_reason"] for value in (running, unconfirmed, no_action_id)] == [
        "non_terminal_receipt", "unconfirmed_receipt", "action_mismatch",
    ]


def _runtime(store, state, dispatch, *, action_status=None, policy=None, stage="S0"):
    store.initialize()
    task = store.create_task("动作回执", stage)
    runtime = GoalRuntime(GOALS[stage], store, dispatch, lambda: state, action_status=action_status, policy=policy)
    runtime.task_id = task.id
    runtime.state = runtime._new_state()
    store.save_goal_state(task.id, runtime.state)
    return runtime


@pytest.mark.parametrize("source", ["bridge_success", "bridge_failure", "legacy_text"])
async def test_normal_action_events_persist_receipt_fields_without_live_fallback(tmp_path, source):
    live = _world(40, x=0)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        live.update(_world(99, x=999))
        if source == "legacy_text":
            return "执行成功"
        result = ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "succeeded" if source == "bridge_success" else "failed",
            "session_id": SESSION, "state_revision": 40, "goal_id": "stage:s0", "started": True,
            "data": {"observation": _world(41, x=12)},
        })
        if source == "bridge_failure":
            raise ActionError("路径失败", status=result.status, action_id=action_id, data=result.data, receipt_confirmed=True)
        return result

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        await runtime._execute_step(StepSpec("取煤", "collect_blocks", {"block": "coal_ore"}, {"type": "always"}),
                                    "test:receipt", None)
        events = store.events(runtime.task_id)
        expected_event = "goal_action_failed" if source == "bridge_failure" else "goal_action_finished"
        row = next(event["payload"] for event in events if event["kind"] == expected_event)
        receipt = row["receipt_v1"]
        assert receipt["action_id"] == row["action_id"] and receipt["tool"] == row["tool"] == "collect_blocks"
        assert receipt["revision"] == 40 and receipt["expected_condition"] == {"type": "always"}
        if source == "legacy_text":
            assert receipt["receipt_confirmed"] is False and receipt["observation"] is None
            assert receipt["unavailable_reason"] == "unconfirmed_receipt"
        else:
            assert receipt["observation"]["revision"] == 41 and receipt["observation"]["position"]["x"] == 12
            assert receipt["receipt_confirmed"] is True and receipt["started"] is True
        assert "receipt_v1" not in (store.load_goal_state(runtime.task_id).get("action_history") or [{}])[-1]


async def test_reconcile_persists_original_ledger_observation_without_request_revision(tmp_path):
    live = _world(99, x=999)
    async def dispatch(*args, **kwargs):
        pytest.fail("对账不应重新派发")

    async def action_status(action_id):
        return ActionStatusResult.from_message({
            "type": "action_status_result", "action_id": action_id, "status": "succeeded", "session_id": SESSION,
            "data": {"admission": {"started": True}, "observation": _world(42, x=16)},
        })

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch, action_status=action_status)
        runtime.state["pending_action"] = _pending(goal_id="stage:s0", tool="collect_blocks", method_key="test:ledger",
                                                    status="running", expected_condition={"type": "always"})
        store.save_goal_state(runtime.task_id, runtime.state)
        assert await runtime._reconcile_pending(live)
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        evidence = row["receipt_v1"]
        assert row["reconciled"] is True and row["action_id"] == evidence["action_id"] == ACTION_ID
        assert evidence["receipt_confirmed"] is True and evidence["started"] is True and evidence["state_revision"] is None
        assert evidence["observation"]["revision"] == 42 and evidence["observation"]["position"]["x"] == 16


async def test_policy_success_event_also_persists_original_observation(tmp_path):
    live = _world(40)

    class Policy:
        def observe_action(self, state, pending, data, current, *, verified):
            assert verified

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        live.update(_world(43, x=99))
        return ActionResult(action_id, True, status="succeeded",
                            data={"started": True, "observation": _world(41, x=19)})

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch, policy=Policy())
        assert await runtime._execute_step(StepSpec("前进", "explore_segment", {}, {"type": "always"}),
                                           "test:policy", None) == "done"
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        assert row["receipt_v1"]["observation"]["position"]["x"] == 19


async def test_admission_log_keeps_confirmed_not_started_without_terminal_observation(tmp_path):
    live = _world(40)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        result = ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "blocked", "session_id": SESSION,
            "state_revision": 40,
            "data": {"admission": {"started": False, "retryable": True, "reason": "stale_observation"},
                     "requested_revision": 40, "expected_revision": 41, "observation": _world(42)},
        })
        raise ActionError("过期观察", status="blocked", action_id=action_id, data=result.data, receipt_confirmed=True)

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        await runtime._execute_step(StepSpec("取煤", "collect_blocks", {"block": "coal_ore"}, {"type": "always"}),
                                    "test:reject", None)
        events = store.events(runtime.task_id)
        row = next(event["payload"] for event in events if event["kind"] == "action_rejected_before_start")
        evidence = row["receipt_v1"]
        assert evidence["receipt_confirmed"] is True and evidence["started"] is False
        assert evidence["observation"] is None and evidence["unavailable_reason"] == "not_started"
        assert all(event["kind"] not in {"goal_action_failed", "goal_action_finished"} for event in events)
        assert store.load_goal_state(runtime.task_id)["counters"]["actions"] == 0


def test_interrupted_verification_never_promotes_its_fallback_frame_into_receipt(tmp_path):
    live = _world(99, x=999)
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, None)
        pending = _pending(goal_id="stage:s0", tool="collect_blocks", method_key="test:interrupted",
                           status="failed", receipt_confirmed=True, expected_condition={"type": "inventory", "items": {"coal": 2}})
        # 当前背包能独立满足步骤，但 Bridge 账本没有原动作终态帧。
        data = {"started": True, "state_revision": 40}
        assert runtime._resolve_interrupted_action(pending, "failed", live, data)
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        assert row["verified"] is True and row["observation_revision"] == 99
        receipt = row["receipt_v1"]
        assert receipt["observation"] is None and receipt["unavailable_reason"] == "missing_observation"
        assert receipt["started"] is True and receipt["state_revision"] == 40


async def test_condition_missing_event_keeps_successful_wire_receipt(tmp_path):
    live = _world(40)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        live.update(_world(99, x=999))
        return ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "succeeded", "skill_id": tool,
            "session_id": SESSION, "started": True, "state_revision": 40, "data": {"observation": _world(41)},
        })

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        await runtime._execute_step(
            StepSpec("取十块煤", "collect_blocks", {"block": "coal_ore"}, {"type": "inventory", "items": {"coal": 10}}),
            "test:condition-missing", None,
        )
        events = store.events(runtime.task_id)
        row = next(event["payload"] for event in events if event["kind"] == "goal_method_condition_missing")
        assert all(event["kind"] not in {"goal_action_failed", "goal_action_finished"} for event in events)
        assert row["receipt_v1"]["observation"]["revision"] == 41
        assert row["receipt_v1"]["expected_condition"] == {"type": "inventory", "items": {"coal": 10}}


@pytest.mark.parametrize("wrong_field", ["outer_skill_id", "outer_tool", "action_id", "tool", "skill_id",
                                        "observation_action_id", "observation_goal_id", "observation_tool"])
async def test_direct_action_identity_conflict_marks_evidence_unavailable_without_changing_decision(tmp_path, wrong_field):
    live = _world(40)
    wrong_value = {"action_id": "other-action", "observation_action_id": "other-action",
                   "observation_goal_id": "stage:s4"}.get(wrong_field, "eat_if_hungry")

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        data = {"observation": _world(41)}
        outer = {"skill_id": tool}
        if wrong_field.startswith("outer_"):
            outer = {wrong_field.removeprefix("outer_"): wrong_value}
        elif wrong_field.startswith("observation_"):
            data["observation"][wrong_field.removeprefix("observation_")] = wrong_value
        else:
            data[wrong_field] = wrong_value
        result = ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "succeeded",
            "session_id": SESSION, "started": True, "state_revision": 40, "data": data, **outer,
        })
        if wrong_field == "outer_tool":
            assert result.skill_id == "" and "tool" not in result.data
        return result

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        assert await runtime._execute_step(StepSpec("取煤", "collect_blocks", {}, {"type": "always"}),
                                           "test:conflicting-identity", None) == "done"
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        proof = row["receipt_v1"]
        assert proof["receipt_confirmed"] is False and proof["observation"] is None
        assert proof["unavailable_reason"] == "receipt_identity_mismatch"
        assert wrong_value not in json.dumps(proof)


@pytest.mark.parametrize("identity_field", ["skill_id", "tool"])
async def test_real_dispatcher_keeps_rejected_outer_skill_on_failure_for_receipt_only(tmp_path, identity_field):
    live = _world(40)
    dispatcher = ActionDispatcher()

    async def send(message):
        dispatcher.resolve(ActionResult.from_message({
            "type": "action_result", "action_id": message["action_id"], identity_field: "eat_if_hungry",
            "status": "failed", "session_id": SESSION, "started": True, "state_revision": 40,
            "data": {"observation": _world(41)},
        }))

    dispatcher.attach(send)
    assert dispatcher.update_state(live)
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatcher.dispatch_result)
        await runtime._execute_step(StepSpec("取煤", "collect_blocks", {}, {"type": "always"}),
                                    "test:dispatcher-failure", None)
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_failed")
        assert row["status"] == "failed"
        assert row["receipt_v1"]["observation"] is None and row["receipt_v1"]["receipt_confirmed"] is False
        assert row["receipt_v1"]["unavailable_reason"] == "receipt_identity_mismatch"


async def test_saved_result_with_other_action_id_is_not_trusted_on_reconcile(tmp_path):
    live = _world(99)
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, None)
        runtime.state["pending_action"] = _pending(
            goal_id="stage:s0", tool="collect_blocks", method_key="test:saved-conflict", status="succeeded",
            expected_condition={"type": "always"}, terminal_saved=True, receipt_confirmed=True,
            result_data={"action_id": "different-original-action", "started": True, "observation": _world(41)},
        )
        store.save_goal_state(runtime.task_id, runtime.state)
        assert await runtime._reconcile_pending(live)
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        assert row["reconciled"] is True
        assert row["receipt_v1"]["receipt_confirmed"] is False and row["receipt_v1"]["observation"] is None
        assert row["receipt_v1"]["unavailable_reason"] == "receipt_identity_mismatch"


@pytest.mark.parametrize(("stage", "tool", "arguments", "method", "event", "resolved"), [
    ("S3", "strip_mine", {"target": "iron_ore"}, "plan:s3:0", "goal_action_terminal_failure_replanned", True),
    ("S0", "leave_shelter", {}, "test:blocked", "interrupted_action_blocked", False),
])
def test_interrupted_failed_events_keep_original_receipt(tmp_path, stage, tool, arguments, method, event, resolved):
    live = _world(99, x=999)
    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, None, stage=stage)
        pending = _pending(goal_id=f"stage:{stage.lower()}", tool=tool, arguments=arguments, method_key=method,
                           status="failed", receipt_confirmed=True, expected_condition={"type": "always"})
        data = {"started": True, "state_revision": 40, "observation": _world(41)}
        assert runtime._resolve_interrupted_action(pending, "failed", live, data) is resolved
        row = next(log["payload"] for log in store.events(runtime.task_id) if log["kind"] == event)
        assert row["receipt_v1"]["observation"]["revision"] == 41


@pytest.mark.parametrize("response_type", ["action_result", "action_status_result"])
def test_protocol_keeps_conflict_signal_when_legacy_payload_flattens_identity(response_type):
    message = {
        "type": response_type, "action_id": ACTION_ID, "status": "succeeded", "session_id": SESSION,
        "data": {"session_id": "other-session", "goal_id": "different-goal", "observation": _world(41)},
        "goal_id": "stage:s5", "started": True,
    }
    parse = ActionResult.from_message if response_type == "action_result" else ActionStatusResult.from_message
    result = parse(message)
    assert result.data["session_id"] == SESSION and result.data["goal_id"] == "stage:s5"
    assert result.receipt_identity_conflict is True
    evidence = receipt_evidence(_pending(), result.status, result.data, confirmed=True, action_id=result.action_id,
                                identity_conflict=result.receipt_identity_conflict)
    assert evidence["observation"] is None and evidence["unavailable_reason"] == "receipt_identity_mismatch"
    assert "other-session" not in json.dumps(evidence)


def test_protocol_marks_conflicting_raw_started_even_if_flattening_keeps_outer_value():
    result = ActionResult.from_message({
        "type": "action_result", "action_id": ACTION_ID, "status": "succeeded", "started": True,
        "data": {"started": False, "observation": _world(41)},
    })
    assert result.data["started"] is True and result.receipt_identity_conflict is True
    evidence = receipt_evidence(_pending(), result.status, result.data, confirmed=True, action_id=result.action_id,
                                identity_conflict=result.receipt_identity_conflict)
    assert evidence["observation"] is None and evidence["receipt_confirmed"] is False


def test_s5_receipt_preserves_only_enumerated_camp_and_safety_evidence():
    observation = _world(41)
    observation.update(on_fire=False, overworld_search_hostiles=[],
                       overworld_mining_hostiles=[{"name": "creeper", "location": "private coordinates"}],
                       nether_mining_hostiles=None)
    observation["executor"].update(safety_handoff_pending=False, current_skill="private label")
    expected = {"type": "result_event", "event": "camp_column_landed", "site": "s5_camp_exit"}
    data = {"started": True, "observation": observation, "events": ["camp_column_landed", "private_named_event", "camp_drained"],
            "oxygen": 19, "dry_ticks": 120}
    result = _receipt(data, pending=_pending(expected_condition=expected))
    assert result["status"] == "succeeded" and result["unavailable_reason"] is None
    assert result["events"] == ["camp_column_landed", None, "camp_drained"]
    assert result["oxygen"] == 19 and result["dry_ticks"] == 120
    assert result["expected_condition"]["event"] == "camp_column_landed"
    terminal = result["observation"]
    assert terminal["on_fire"] is False
    assert terminal["executor"] == {"safety_active": False, "safety_handoff_pending": False}
    assert terminal["overworld_search_hostiles_empty"] is True
    assert terminal["overworld_mining_hostiles_empty"] is False
    assert terminal["nether_mining_hostiles_empty"] is None
    assert "private" not in json.dumps(result, allow_nan=False)

    expected["event"] = "private_named_event"
    data.update(oxygen=float("nan"), dry_ticks=-1, events=["private_named_event"])
    unreported = _receipt(data, pending=_pending(expected_condition=expected))
    assert unreported["oxygen"] is unreported["dry_ticks"] is unreported["expected_condition"]["event"] is None
    assert unreported["events"] == [None]


async def test_preempted_outer_skill_conflict_remains_unavailable_after_reloading_sqlite(tmp_path):
    live = _world(40)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        return ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "preempted", "skill_id": "eat_if_hungry",
            "session_id": SESSION, "state_revision": 40, "started": True, "data": {"observation": _world(41)},
        })

    path = tmp_path / "tasks.db"
    with closing(TaskStore(path)) as store:
        runtime = _runtime(store, live, dispatch)
        task_id = runtime.task_id
        spec = StepSpec("取煤", "collect_blocks", {}, {"type": "inventory", "items": {"coal": 2}})
        assert await runtime._execute_step(spec, "test:restart-identity", None) == "preempted"

    with closing(TaskStore(path)) as store:
        live.update(_world(99))
        runtime = GoalRuntime(GOALS["S0"], store, None, lambda: live)
        runtime.task_id = task_id
        runtime.state = store.load_goal_state(task_id)
        pending = runtime.state["pending_action"]
        assert pending["receipt_identity_conflict"] is True
        assert "skill_id" not in pending["result_data"]
        assert await runtime._reconcile_pending(live)
        row = next(event["payload"] for event in store.events(task_id) if event["kind"] == "goal_action_finished")
        assert row["verified"] is True
        assert row["receipt_v1"]["status"] == "preempted"
        assert row["receipt_v1"]["observation"] is None
        assert row["receipt_v1"]["unavailable_reason"] == "receipt_identity_mismatch"


async def test_receipt_does_not_turn_legacy_ok_flag_into_raw_status(tmp_path):
    live = _world(40)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        return ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "skill_id": tool, "ok": True,
            "session_id": SESSION, "started": True, "state_revision": 40, "data": {"observation": _world(41)},
        })

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        assert await runtime._execute_step(StepSpec("取煤", "collect_blocks", {}, {"type": "always"}),
                                           "test:legacy-status", None) == "done"
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        assert row["status"] == "succeeded"
        assert row["receipt_v1"]["status"] is None and row["receipt_v1"]["observation"] is None
        assert row["receipt_v1"]["unavailable_reason"] == "non_terminal_receipt"


async def test_consumed_s6_eye_bearing_uses_only_original_terminal_frame(tmp_path):
    live = _world(40)
    origin = dict(live["position"])
    bearing = dict(schema_version=1, phase="bearing", search_id="search", throw_limit=3,
                   position=origin, eye_accounting={"throws_completed": 1}, descent={},
                   evidence={"kind": "eye_bearing", "throw_origin": origin, "eye_position": dict(origin, x=20)},
                   scan={"fresh": True, "stable": True, "dimension": "overworld"})

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        live.update(_world(99))
        return ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "partial", "skill_id": tool,
            "goal_id": "stage:s6", "session_id": SESSION, "started": True, "state_revision": 40,
            "data": {"observation": _world(41), "stronghold_search": bearing},
        })

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch, stage="S6")
        await runtime._execute_step(StepSpec("核对方向", "throw_eye", {}, {"type": "always"}), "s6:eye", None)
        row = next(event["payload"] for event in store.events(runtime.task_id)
                   if event["kind"] == "s6_stronghold_partial_consumed")
        proof = row["receipt_v1"]
        assert row["phase"] == "bearing"
        assert proof["status"] == "partial" and proof["observation"]["revision"] == 41


@pytest.mark.parametrize("alternate", ["inner_foreign_world", "outer_foreign_world", "different_footing", "same",
                                       "header_foreign_world", "frame_foreign_world"])
async def test_two_explicit_terminal_frames_must_agree_to_publish_evidence(tmp_path, alternate):
    live = _world(40)

    async def dispatch(tool, arguments, timeout_s, *, action_id, **identity):
        observation = _world(41)
        secondary = deepcopy(observation)
        if alternate.endswith("foreign_world"):
            secondary["world_id"] = "other-world"
        elif alternate == "different_footing":
            secondary["surface_access"]["settled_dry_footing"] = True
        outer = {"terminal_observation": secondary} if alternate == "outer_foreign_world" else {}
        if alternate == "header_foreign_world":
            outer = {"world_id": "other-world"}
        elif alternate == "frame_foreign_world":
            outer = {"observation": secondary}
        data = {"observation": observation} if outer else {"observation": observation, "terminal_observation": secondary}
        return ActionResult.from_message({
            "type": "action_result", "action_id": action_id, "status": "succeeded", "skill_id": tool, **outer,
            "session_id": SESSION, "started": True, "state_revision": 40, "data": data,
        })

    with closing(TaskStore(tmp_path / "tasks.db")) as store:
        runtime = _runtime(store, live, dispatch)
        assert await runtime._execute_step(StepSpec("取煤", "collect_blocks", {}, {"type": "always"}),
                                           "test:dual-observation", None) == "done"
        row = next(event["payload"] for event in store.events(runtime.task_id) if event["kind"] == "goal_action_finished")
        proof = row["receipt_v1"]
        if alternate == "same":
            assert proof["observation"]["revision"] == 41 and proof["receipt_confirmed"] is True
        else:
            assert proof["observation"] is None and proof["receipt_confirmed"] is False
            assert proof["unavailable_reason"] in {"receipt_identity_mismatch", "conflicting_terminal_observation"}
