from copy import deepcopy

import pytest

from voxkin.agent.goal_observation import GoalObservation
from voxkin.agent.method_verifier import MethodVerifier
from voxkin.agent.runner import Verifier
from voxkin.agent.station_craft_recovery import STATION_CRAFT_RECOVERY


def _playable(revision=11, session="bridge-a", **fields):
    return {
        "session_id": session,
        "revision": revision,
        "world_id": "world-a",
        "dimension": "minecraft:overworld",
        "ready": True,
        "alive": True,
        "health": 20,
        "position": {"x": 1, "y": 65, "z": 1},
        "executor": {"safety_active": False, "active_action_id": None},
        **fields,
    }


def _method_verifier(goal="S4", method="S4"):
    return MethodVerifier(goal_stage=goal, method_stage=method, verifier=Verifier(), observation=GoalObservation())


def test_world_identity_guard_distinguishes_sessions_from_stable_worlds():
    current = _playable(1, "bridge-b", world_id="world-b")
    assert GoalObservation(last_observation=_playable()).state_usable(current) == (False, "goal_world_changed")
    assert GoalObservation(last_observation=_playable(), allow_world_change=True).state_usable(current)[0]
    assert GoalObservation(last_observation=_playable(world_id="bridge-a")).state_usable(current)[0]
    assert GoalObservation(last_observation=_playable()).state_usable({**current, "world_id": "bridge-b"})[0]


def test_readiness_uses_configured_age_and_respawn_baselines():
    before_respawn = {"session_id": "bridge-a", "revision": 10}
    checks = GoalObservation(pending_respawn=before_respawn, age_s=15.0)
    assert not checks.state_usable(_playable(10))[0]
    assert not checks.state_usable(_playable(11), after=("bridge-a", 11))[0]
    assert checks.state_usable(_playable(11), after=("bridge-a", 10))[0]
    assert checks.state_usable(_playable(1, "bridge-b"), after=("bridge-a", 99))[0]
    assert not GoalObservation(age_s=15.001).state_usable(_playable())[0]
    assert not GoalObservation(age_s=None).state_usable(_playable())[0]
    executor = {"active_action_id": None, "safety_active": False, "safety_handoff_pending": True}
    assert not checks.state_usable(_playable(executor=executor))[0]


def test_legacy_observation_only_bypasses_protocol_checks_when_no_protocol_fields_exist():
    checks = GoalObservation(require_protocol=False)
    legacy = {"alive": True, "health": 20}
    assert checks.state_usable(legacy)[0]
    assert not checks.state_usable({**legacy, "session_id": "bridge-a"})[0]
    assert not checks.terminal_reconciliation_requires_fresh_observation({}, legacy, {})
    assert checks.terminal_reconciliation_requires_fresh_observation({}, legacy, {"observation": {"revision": 0}})
    refusal = {"admission": {"started": False, "retryable": True, "reason": "safety_active"}}
    assert not GoalObservation().terminal_reconciliation_requires_fresh_observation({}, _playable(), refusal)


def test_reconciliation_baselines_preserve_zero_and_legacy_checkpoint_fallbacks():
    checks = GoalObservation(
        last_observation=_playable(7), recovery={"baseline_session_id": "bridge-b", "baseline_revision": 5},
    )
    pending = {"session_id": "bridge-c", "revision": 0}
    assert checks.dispatch_action_baseline(pending) == ("bridge-c", 0)
    assert checks.dispatch_action_baseline({"revision": "bad"}) == ("bridge-b", 5)
    assert GoalObservation(last_observation=_playable(7)).dispatch_action_baseline({}) == ("bridge-a", 7)
    assert checks.pending_reconciliation_baseline({**pending, "terminal_receipt_baseline": {
        "session_id": "bridge-c", "revision": 3,
    }}) == ("bridge-c", 3)
    assert checks.pending_reconciliation_baseline({**pending, "terminal_receipt_baseline": {
        "session_id": "bridge-b",
    }}) == ("bridge-c", 0)
    assert not checks.fresh_reconciliation_observation(pending, _playable(0, "bridge-c"))[0]
    assert checks.fresh_reconciliation_observation(pending, _playable(1, "bridge-c"))[0]


def test_receipt_without_observation_proposes_baseline_without_mutating_pending():
    checks = GoalObservation()
    pending = {"action_id": "action-a", "session_id": "bridge-a", "revision": 10}
    original = pending.copy()
    first = checks.fresh_terminal_receipt_observation(pending, {}, _playable(11), status="succeeded")
    assert not first.fresh and first.baseline == ("bridge-a", 11)
    assert pending == original
    session_id, revision = first.baseline
    pending["terminal_receipt_baseline"] = {"session_id": session_id, "revision": revision}
    assert not checks.fresh_terminal_receipt_observation(pending, {}, _playable(11), status="succeeded").fresh
    assert checks.fresh_terminal_receipt_observation(pending, {}, _playable(12), status="succeeded").fresh


def test_terminal_snapshot_requires_current_revision_and_idle_executor():
    checks = GoalObservation()
    pending = {"action_id": "action-a", "session_id": "bridge-a", "revision": 10}
    original = pending.copy()
    receipt = {"observation": _playable(12)}
    behind = checks.fresh_terminal_receipt_observation(pending, receipt, _playable(11), status="succeeded")
    assert not behind.fresh and behind.baseline == ("bridge-a", 12)
    assert checks.fresh_terminal_receipt_observation(pending, receipt, _playable(12), status="succeeded").fresh

    executor = {"active_action_id": "action-a", "safety_active": False}
    finishing = {"observation": _playable(12, executor=executor)}
    same = checks.fresh_terminal_receipt_observation(pending, finishing, _playable(12), status="succeeded")
    assert not same.fresh and same.baseline == ("bridge-a", 12)
    later = checks.fresh_terminal_receipt_observation(pending, finishing, _playable(13), status="succeeded")
    assert later.fresh and later.baseline == ("bridge-a", 12)
    busy = checks.fresh_terminal_receipt_observation(pending, finishing, _playable(13, executor=executor), status="succeeded")
    assert not busy.fresh and busy.baseline == ("bridge-a", 12)
    assert pending == original


@pytest.mark.parametrize("status", ["dead", "disconnected"])
def test_new_ready_session_reconciles_transport_receipt_without_crossing_an_unrelated_session(status):
    checks = GoalObservation()
    pending = {"action_id": "action-a", "session_id": "bridge-a", "revision": 10}
    assert not checks.fresh_terminal_receipt_observation(pending, {}, _playable(11), status=status).fresh
    assert checks.fresh_terminal_receipt_observation(pending, {}, _playable(1, "bridge-b"), status=status).fresh
    executor = {"active_action_id": "action-a", "safety_active": False}
    receipt = {"observation": _playable(2, "bridge-b", executor=executor)}
    result = checks.fresh_terminal_receipt_observation(pending, receipt, _playable(1, "bridge-c"), status=status)
    assert not result.fresh and result.baseline == ("bridge-b", 2)


def test_s4_acceptance_can_use_confirmed_depth_receipt_from_a_failed_action():
    verifier = _method_verifier(goal="S6", method="S4")
    condition = {"type": "s4_depth_reached", "target_y": -58}
    pending = {"session_id": "bridge-a", "revision": 10, "receipt_confirmed": True}
    current = _playable(10)
    depth = _playable(11, position={"x": 1, "y": -58, "z": 1})
    data = {"observation": depth}
    assert verifier.verify_pending(condition, current, pending, "failed", data)[0]
    assert not verifier.verify_pending(condition, current, pending, "partial", data)[0]
    assert not verifier.verify_pending(condition, current, {**pending, "receipt_confirmed": False}, "failed", data)[0]
    wrong_session = {"observation": {**depth, "session_id": "bridge-b"}}
    assert not verifier.verify_pending(condition, current, pending, "failed", wrong_session)[0]
    refusal = {**pending, "admission": {"started": False}}
    assert not verifier.verify_pending(condition, current, refusal, "failed", data)[0]


def test_station_recovery_requires_actual_craft_evidence_from_the_same_world():
    verifier = _method_verifier(goal="S3", method="S3")
    condition = {"type": "inventory", "items": {"stone_pickaxe": 1}}
    pending = {STATION_CRAFT_RECOVERY: True, "session_id": "bridge-a", "revision": 10,
               "receipt_confirmed": True, "baseline_world_id": "world-a"}
    current = _playable(12, inventory={"stone_pickaxe": 1})
    before = deepcopy((condition, pending, current))
    receipt = {"observation": _playable(11, inventory={"stone_pickaxe": 1})}
    assert verifier.verify_pending(condition, current, pending, "succeeded", receipt)[0]
    for field, value in (("revision", 10), ("world_id", "world-b"), ("inventory", {}), ("ready", False)):
        data = {"observation": {**receipt["observation"], field: value}}
        assert not verifier.verify_pending(condition, current, pending, "succeeded", data)[0]
    assert (condition, pending, current) == before
