from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Literal, Mapping

from voxkin.agent.goals import GOALS, dimension_id

_OVERWORLD = "minecraft:overworld"
_AXES = "xyz"


@dataclass(frozen=True)
class S4StairEvidence:
    action_id: str
    terminal_revision: int
    moved_down: bool
    disposition: Literal["awaiting_footing", "blocked", "replan"] = "awaiting_footing"
    observed_revision: int | None = None
    settled_position: dict[str, int] | None = None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _identity(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _revision(value: Any) -> bool:
    return type(value) is int and value >= 0


def _finite_number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _cell(value: Any) -> tuple[int, int, int] | None:
    position = _mapping(value)
    x, y, z = (position.get(axis) for axis in _AXES)
    if all(_finite_number(coordinate) for coordinate in (x, y, z)):
        return math.floor(x), math.floor(y), math.floor(z)
    return None


def _started(action: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    if data.get("started") is not True or action.get("started", True) is not True:
        return False
    for record in (action, data):
        admission = record.get("admission")
        if admission is not None and (not isinstance(admission, Mapping) or admission.get("started") is not True):
            return False
    return True


def _matches_receipt(action: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    if not _identity(action.get("action_id")) or data.get("action_id", action["action_id"]) != action["action_id"]:
        return False
    return all(
        _identity(action.get(field)) and data.get(field) == action[field]
        for field in ("goal_id", "intent_id", "session_id")
    )


def classify_s4_stair_evidence(
    action: Mapping[str, Any],
    current: Mapping[str, Any] | None = None,
    *,
    current_is_fresh: bool = False,
) -> S4StairEvidence | None:
    arguments = _mapping(action.get("arguments"))
    expected = _mapping(action.get("expected_condition"))
    data = _mapping(action.get("result_data"))
    shaft = arguments.get("shaft")
    if (
        action.get("goal_id") != GOALS["S4"].goal_id
        or action.get("tool") != "strip_mine"
        or not str(action.get("method_key") or "").startswith("s4:descend:")
        or expected.get("type") != "s4_depth_reached"
        or type(shaft) is not int or not 0 < shaft <= 64
        or type(arguments.get("length")) is not int or arguments["length"] != 0
        or action.get("status") not in ("partial", "failed", "blocked")
        or action.get("receipt_confirmed") is not True
        or data.get("phase") != "safe_stop" or data.get("reason") != "stair_landing_unconfirmed"
        or not _started(action, data) or not _matches_receipt(action, data)
    ):
        return None

    # 回执必须来自原会话，落地后的现场观察不能充当原回执。
    terminal = _mapping(data.get("observation"))
    session_id = action["session_id"]
    world_id = action.get("baseline_world_id")
    baseline_revision = action.get("revision")
    receipt_revision = data.get("state_revision")
    terminal_revision = terminal.get("revision")
    before = _cell(action.get("baseline_position"))
    stop_position = _mapping(data.get("position"))
    stop = _cell(stop_position)
    target_y = expected.get("target_y")
    if (
        not _identity(world_id) or terminal.get("world_id") != world_id
        or terminal.get("session_id") != session_id
        or dimension_id(action.get("dimension")) != _OVERWORLD
        or dimension_id(terminal.get("dimension")) != _OVERWORLD
        or not all(_revision(value) for value in (baseline_revision, receipt_revision, terminal_revision))
        or not baseline_revision <= receipt_revision <= terminal_revision or terminal_revision <= baseline_revision
        or terminal.get("ready") is not True or terminal.get("alive") is not True
        or before is None or type(target_y) is not int or before[1] - shaft != target_y
        or stop is None or any(type(stop_position.get(axis)) is not int for axis in _AXES)
        or _cell(terminal.get("position")) != stop
    ):
        return None

    evidence = S4StairEvidence(action["action_id"], terminal_revision, moved_down=stop[1] < before[1])
    if current is None:
        return evidence
    current_session = current.get("session_id")
    current_revision = current.get("revision")
    if not _identity(current_session) or not _revision(current_revision):
        return evidence
    if current_session == session_id:
        if current_revision <= terminal_revision:
            return evidence
    elif current_is_fresh is not True or world_id in (session_id, current_session):
        # 重连后 revision 从头计数，由 Core 的实时观察通道确认新鲜度。
        return evidence

    evidence = replace(evidence, observed_revision=current_revision)
    if current.get("ready") is not True:
        return evidence
    if (
        current.get("world_id") != world_id
        or dimension_id(current.get("dimension")) != _OVERWORLD
        or current.get("alive") is False
        or current.get("on_fire") is True
    ):
        return replace(evidence, disposition="blocked")

    access = _mapping(current.get("surface_access"))
    footing = _cell(current.get("position"))
    if access.get("in_water") is True:
        return replace(evidence, disposition="blocked")
    executor = _mapping(current.get("executor"))
    health = current.get("health")
    if (
        current.get("alive") is not True or not _finite_number(health) or health <= 0
        or access.get("settled_dry_footing") is not True or footing is None
        or "active_action_id" not in executor or executor["active_action_id"] is not None
        or executor.get("safety_active") is not False or executor.get("safety_handoff_pending") is not False
    ):
        return evidence

    # 停步的脚位可能还在上一级高度。只接受同列原高度或低一格的独立落地观察。
    if (footing[0], footing[2]) != (stop[0], stop[2]) or footing[1] not in (stop[1], stop[1] - 1):
        return replace(evidence, disposition="blocked")
    return replace(evidence, disposition="replan", settled_position=dict(zip(_AXES, footing)))
