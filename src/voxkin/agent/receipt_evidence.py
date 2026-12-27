from __future__ import annotations

import math
import re
from typing import Any

from voxkin.agent.outcome_reconciler import ACTIVE_RECEIPTS, TERMINAL_RECEIPTS


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", re.ASCII)
_ITEM = re.compile(r"(?:minecraft:)?[a-z0-9][a-z0-9_]{0,63}", re.ASCII)
_SECRET_PREFIXES = ("sk-", "sk_", "ghp_", "gho_", "ghs_", "ghu_", "ghr_", "github_pat_", "xox", "aiza", "eyj")
_DIMENSIONS = frozenset({"overworld", "the_nether", "the_end",
                         "minecraft:overworld", "minecraft:the_nether", "minecraft:the_end"})
_FOOTING = ("dry_footing", "settled_dry_footing", "in_water", "connected_land")
_JSON_SAFE_INT = 2**53 - 1
_MAX_ITEMS = 64
_RECEIPT_EVENTS = frozenset({
    "camp_column_landed", "camp_drained", "connected_bank_reached", "dry_bank_reached",
    "ender_dragon_killed", "fortress_recovery_surveyed", "fortress_route_found",
})
_RECEIPT_STATUSES = ACTIVE_RECEIPTS | TERMINAL_RECEIPTS | {"unknown"}

_CONDITION_LABELS = (
    "type", "site", "slot", "item", "leg", "origin", "world_id", "session_id",
    "incident", "incident_action_id", "route_proof", "renewal_action_id", "furnace_recovery_method",
)
_CONDITION_NUMBERS = ("min", "y", "target_y", "min_health", "min_food", "count", "radius", "min_distance",
                      "camp_day", "night_wood_day", "diamonds", "revision")
_CONDITION_FLAGS = ("allow_carried", "food_bridge", "mining_threat", "wool_search_threat", "threat_free", "wood_worksite")
_CONDITION_POSITIONS = ("origin", "target", "center", "cell", "hazard", "observed_exit", "support", "descent_support")


def _identifier(value: object) -> str | None:
    if (type(value) is str and _IDENTIFIER.fullmatch(value)
            and not any(part.lower().startswith(_SECRET_PREFIXES) for part in value.split(":"))):
        return value
    return None


def _boolean(value: object) -> bool | None:
    return value if type(value) is bool else None


def _integer(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= _JSON_SAFE_INT else None


def _number(value: object) -> int | float | None:
    return value if type(value) in (int, float) and -_JSON_SAFE_INT <= value <= _JSON_SAFE_INT and math.isfinite(value) else None


def _dimension(value: object) -> str | None:
    return value if type(value) is str and value in _DIMENSIONS else None


def _position(value: object) -> dict[str, int | float] | None:
    if type(value) is not dict:
        return None
    point = {axis: _number(value.get(axis)) for axis in "xyz"}
    return point if all(component is not None for component in point.values()) else None


def _coordinate_sample(value: object) -> dict | list | None:
    if type(value) in (list, tuple) and len(value) == 3:
        points = [_number(component) for component in value]
        return points if all(component is not None for component in points) else None
    return _position(value)


def _item(value: object) -> str | None:
    return value if _identifier(value) and _ITEM.fullmatch(value) else None


def _items(value: object) -> dict[str, int] | None:
    if type(value) is not dict or len(value) > _MAX_ITEMS:
        return None
    if any(_item(key) is None or _integer(count) is None for key, count in value.items()):
        return None  # 缺损的库存映射不能被当作完整快照。
    return dict(value)


def _event(value: object) -> str | None:
    return value if type(value) is str and value in _RECEIPT_EVENTS else None


def _events(value: object) -> list[str | None] | None:
    return [_event(event) for event in value] if type(value) is list and len(value) <= 64 else None


def _hostiles_empty(value: object) -> bool | None:
    return not value if type(value) is list else None


def _condition(value: object) -> dict[str, Any] | None:
    if type(value) is not dict or _identifier(value.get("type")) is None:
        return None
    clean = {key: _identifier(value[key]) for key in _CONDITION_LABELS if key in value}
    if "event" in value:
        clean["event"] = _event(value["event"])
    clean.update({key: _number(value[key]) for key in _CONDITION_NUMBERS if key in value})
    clean.update({key: _boolean(value[key]) for key in _CONDITION_FLAGS if key in value})
    for key in _CONDITION_POSITIONS:
        if key in value and (point := _coordinate_sample(value[key])) is not None:
            clean[key] = point
    for key in ("value", "dimension"):
        if key in value:
            clean[key] = _dimension(value[key])
    direction = value.get("direction")
    if type(direction) is dict:
        dx, dz = _number(direction.get("x")), _number(direction.get("z"))
        if dx is not None and dz is not None:
            clean["direction"] = {"x": dx, "z": dz}
    elif direction in ("north", "south", "east", "west"):
        clean["direction"] = direction
    products = value.get("items")
    if type(products) in (list, tuple) and len(products) <= _MAX_ITEMS and all(_item(item) for item in products):
        clean["items"] = list(products)
    elif "items" in value:
        clean["items"] = _items(products)
    return clean


def _shelter(value: object) -> dict[str, Any] | None:
    if type(value) is not dict:
        return None
    result = {
        "position": _position(value.get("position")), "size": _integer(value.get("size")),
        "sealed": _boolean(value.get("sealed")), "inside": _boolean(value.get("inside")),
    }
    for key in ("missing_blocks", "unsafe_blocks"):
        if key in value:
            result[key] = _integer(value[key])
    bounds = value.get("bounds")
    if type(bounds) is dict:
        result["bounds"] = {end: _position(bounds.get(end)) for end in ("min", "max")}
    return result


def _started(data: dict) -> tuple[bool | None, str | None]:
    admission = data.get("admission")
    sources = (data, admission) if type(admission) is dict else (data,)
    flags = [source["started"] for source in sources if "started" in source]
    if not flags:
        return None, "missing_started"
    if any(type(flag) is not bool for flag in flags):
        return None, "invalid_started"
    if any(flag != flags[0] for flag in flags):
        return None, "conflicting_started"
    return flags[0], None


def _identity_conflicts(record: object, identity: dict[str, Any]) -> bool:
    return type(record) is dict and any(key in record and record[key] != value for key, value in identity.items())


def receipt_evidence(pending: dict, status: str | None, data: object, *, confirmed: bool,
                     action_id: object, skill_id: object = "", identity_conflict: bool = False) -> dict[str, Any]:
    """构造只供审计读取的收据。null 表示缺证，后续状态帧不参与。"""
    data = data if type(data) is dict else {}
    if pending.get("receipt_status_missing") is True:
        status = None
    dispatch_id = _identifier(pending.get("action_id"))
    goal_id = _identifier(pending.get("goal_id"))
    tool = _identifier(pending.get("tool"))
    world_id = _identifier(pending.get("baseline_world_id"))
    session_id = _identifier(pending.get("session_id"))
    revision = _integer(pending.get("revision"))
    state_revision = _integer(data.get("state_revision"))
    started, started_error = _started(data)
    evidence = {
        "action_id": dispatch_id, "goal_id": goal_id, "tool": tool, "world_id": world_id,
        "session_id": session_id, "revision": revision, "receipt_confirmed": False,
        "started": started, "state_revision": state_revision,
        "expected_condition": _condition(pending.get("expected_condition")),
        "status": status if type(status) is str and status in _RECEIPT_STATUSES else None,
        "events": None, "oxygen": None, "dry_ticks": None,
        "observation": None, "unavailable_reason": None,
    }
    observation = data.get("observation")
    alternate = data.get("terminal_observation")
    action_identity = {"action_id": dispatch_id, "tool": tool, "skill_id": tool,
                       "goal_id": goal_id, "intent_id": pending.get("intent_id")}
    if confirmed is not True:
        reason = "unconfirmed_receipt"
    elif type(status) is not str or status not in TERMINAL_RECEIPTS:
        reason = "non_terminal_receipt"
    elif not dispatch_id or action_id != dispatch_id:
        reason = "action_mismatch"
    elif not all((goal_id, tool, world_id, session_id)) or revision is None:
        reason = "missing_dispatch_identity"
    elif (identity_conflict or pending.get("receipt_identity_conflict") is True
          or (skill_id != "" and skill_id != tool)
          or _identity_conflicts(data, {**action_identity, "session_id": session_id, "world_id": world_id})
          or _identity_conflicts(observation, action_identity)
          or _identity_conflicts(alternate, action_identity)):
        reason = "receipt_identity_mismatch"
    elif alternate is not None and observation is not None and alternate != observation:
        reason = "conflicting_terminal_observation"
    elif "state_revision" in data and state_revision != revision:
        reason = "request_revision_mismatch"
    else:
        evidence["receipt_confirmed"] = True
        if started is True:
            oxygen = _number(data.get("oxygen"))
            evidence.update(events=_events(data.get("events")),
                            oxygen=oxygen if oxygen is not None and 0 <= oxygen <= 20 else None,
                            dry_ticks=_integer(data.get("dry_ticks")))
        if started_error:
            reason = started_error
        elif started is False:
            reason = "not_started"
        elif type(observation) is not dict:
            reason = "missing_observation"
        elif not _identifier(observation.get("world_id")) or not _identifier(observation.get("session_id")):
            reason = "missing_observation_identity"
        elif observation["world_id"] != world_id or observation["session_id"] != session_id:
            reason = "observation_identity_mismatch"
        elif (observed_revision := _integer(observation.get("revision"))) is None:
            reason = "missing_observation_revision"
        elif observed_revision <= revision:
            reason = "stale_observation"
        else:
            access = observation.get("surface_access")
            executor = observation.get("executor")
            evidence["observation"] = {
                "world_id": world_id, "session_id": session_id, "revision": observed_revision,
                "ready": _boolean(observation.get("ready")), "alive": _boolean(observation.get("alive")),
                "health": _number(observation.get("health")), "food": _number(observation.get("food")),
                "dimension": _dimension(observation.get("dimension")), "day": _integer(observation.get("day")),
                "position": _position(observation.get("position")), "inventory": _items(observation.get("inventory")),
                "shelter": _shelter(observation.get("shelter")),
                "shelter_position_inside": _boolean(observation.get("shelter_position_inside")),
                "on_fire": _boolean(observation.get("on_fire")),
                "executor": ({key: _boolean(executor.get(key)) for key in ("safety_active", "safety_handoff_pending")}
                             if type(executor) is dict else None),
                "overworld_search_hostiles_empty": _hostiles_empty(observation.get("overworld_search_hostiles")),
                "overworld_mining_hostiles_empty": _hostiles_empty(observation.get("overworld_mining_hostiles")),
                "nether_mining_hostiles_empty": _hostiles_empty(observation.get("nether_mining_hostiles")),
                "surface_access": {key: _boolean(access.get(key)) for key in _FOOTING} if type(access) is dict else None,
            }
            reason = None
    evidence["unavailable_reason"] = reason
    return evidence


def saved_receipt_evidence(pending: dict, status: str, data: object) -> dict[str, Any]:
    # 旧派发器的纯文本答复也可能被任务层当作成功。没有协议字段时不把它标为桥接收据。
    confirmed = pending.get("receipt_confirmed") is True and type(data) is dict and bool(data)
    return receipt_evidence(pending, status, data, confirmed=confirmed, action_id=pending.get("action_id"))
