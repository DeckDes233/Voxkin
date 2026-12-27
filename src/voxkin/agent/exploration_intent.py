from __future__ import annotations

import math
import time
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any

from voxkin.agent.goals import GoalBudget, GoalSpec, dimension_id

EXPLORE_STAGE = "explore"
EXPLORE_TITLE = "定向探索"
EXPLORE_FINAL = frozenset({"done", "cancelled", "blocked", "failed"})


class ExploreConflict(RuntimeError):
    pass


class ExploreTurnExpired(ExploreConflict):
    pass


def finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def normalize_direction(value: Any) -> dict[str, float]:
    if not isinstance(value, dict) or set(value) != {"x", "z"}:
        raise ValueError("direction 必须包含 x、z 两个字段")
    x, z = value["x"], value["z"]
    if not all(map(finite_number, (x, z))) or (x == 0 and z == 0):
        raise ValueError("direction.x 和 direction.z 必须是有限数值，且不能同时为零")
    scale = max(abs(x), abs(z))
    sx, sz = x / scale, z / scale
    magnitude = math.hypot(sx, sz)
    return {"x": sx / magnitude, "z": sz / magnitude}


def position_of(value: Any) -> dict[str, float] | None:
    if isinstance(value, dict) and all(finite_number(value.get(axis)) for axis in "xyz"):
        return {axis: float(value[axis]) for axis in "xyz"}
    return None


def world_identity(world: dict[str, Any]) -> dict[str, str] | None:
    world_id, session_id = world.get("world_id"), world.get("session_id")
    dimension = dimension_id(world.get("dimension"))
    if not isinstance(session_id, str) or not session_id or not dimension:
        return None
    if isinstance(world_id, str) and world_id.strip():
        return {"world_id": world_id, "dimension": dimension}
    return {"session_id": session_id, "dimension": dimension}


def observed_dry_footing(world: dict[str, Any]) -> bool:
    surface = world.get("surface_access") or {}
    return (surface.get("in_water") is not True
            and (surface.get("dry_footing") is True or surface.get("covered_footing") is True
                 or position_of(world.get("nether_footing")) is not None
                 or position_of(world.get("end_footing")) is not None))


def exploration_region(point: dict[str, float]) -> str:
    return f"{math.floor(point['x'] / 16)},{math.floor(point['z'] / 16)}"


@dataclass(frozen=True)
class ExploreIntent:
    request_id: str
    direction: dict[str, float]
    mode: str = "directional"
    allow_detours: bool = True
    risk_policy: str = "survival"
    return_anchor: str = "start"
    stop_policy: str = "player_cancel_or_resource_limit"
    target_distance_blocks: float | None = None
    max_segments: int = 120
    max_elapsed_s: float = 7200.0

    @classmethod
    def from_request(cls, payload: Any) -> ExploreIntent:
        if not isinstance(payload, dict) or payload.keys() - cls.__dataclass_fields__.keys():
            raise ValueError("探索请求包含未知字段或格式无效")
        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not 1 <= len(request_id.strip()) <= 128:
            raise ValueError("request_id 必须是长度不超过 128 的非空字符串")
        intent = cls(**{**payload, "request_id": request_id.strip(),
                        "direction": normalize_direction(payload.get("direction"))})
        if intent.mode != "directional" or intent.risk_policy != "survival":
            raise ValueError("探索支持 directional 模式和 survival 风险策略")
        if type(intent.allow_detours) is not bool:
            raise ValueError("allow_detours 必须是布尔值")
        if intent.return_anchor not in ("start", "home", "none"):
            raise ValueError("return_anchor 必须是 start、home 或 none")
        if intent.stop_policy != "player_cancel_or_resource_limit":
            raise ValueError("stop_policy 必须是 player_cancel_or_resource_limit")
        if type(intent.max_segments) is not int or not 1 <= intent.max_segments <= 384:
            raise ValueError("max_segments 必须是 1 到 384 之间的整数")
        if not finite_number(intent.max_elapsed_s) or not 1 <= intent.max_elapsed_s <= 21600:
            raise ValueError("max_elapsed_s 必须是 1 到 21600 之间的有限数值")
        distance = intent.target_distance_blocks
        if distance is not None and (not finite_number(distance) or not 1 <= distance <= 18432):
            raise ValueError("target_distance_blocks 必须是 1 到 18432 之间的有限数值")
        return intent

    def budget(self) -> GoalBudget:
        # 补给也消耗动作预算，允许少量额外动作并保留原期限。
        return GoalBudget(max_actions=self.max_segments + 16, max_elapsed_s=self.max_elapsed_s)

    def initial_checkpoint(self, world: dict[str, Any]) -> dict[str, Any]:
        route = {
            "intent_revision": 1,
            "direction": dict(self.direction),
            "world": None,
            "position": None,
            "return_anchor": None,
            "net_direction_blocks": 0.0,
            "furthest_direction_blocks": 0.0,
            "visited_regions": [],
            "segments": 0,
            "no_progress": 0,
        }
        if world.get("ready") is True and world.get("alive") is True:
            bind_explore_location(self.return_anchor, route, world)
        now = time.time()
        return {"stage": EXPLORE_STAGE, "title": EXPLORE_TITLE, "status": "active",
                "created_at": now, "deadline_at": now + self.max_elapsed_s,
                "budget": asdict(self.budget()), "request": asdict(self), "explore": route}


def bind_explore_location(anchor: str, route: dict, world: dict) -> bool:
    identity = world_identity(world)
    position = position_of(world.get("position"))
    if not identity or not position or (route["world"] is not None and route["world"] != identity):
        return False
    route["world"] = identity
    route["position"] = position
    if not route["visited_regions"]:
        route["visited_regions"] = [exploration_region(position)]
    if anchor == "none":
        return True
    saved_anchor = route["return_anchor"]
    if saved_anchor is not None:
        if (not saved_anchor.get("verified_footing") and observed_dry_footing(world)
                and math.dist(tuple(position.values()), tuple(saved_anchor["position"].values())) <= 1):
            saved_anchor["verified_footing"] = True
        return True
    verified_footing = observed_dry_footing(world)
    if anchor == "home":
        shelter = world.get("shelter") or {}
        position = position_of(shelter.get("position")) if shelter.get("sealed") is True else None
        if position is None:
            return False
        # 庇护所报告的是地板，回程锚点用站立高度。
        position = {axis: position[axis] + (1 if axis == "y" else 0.5) for axis in "xyz"}
        verified_footing = True
    route["return_anchor"] = {"name": anchor, "position": position, "verified_footing": verified_footing, **identity}
    return True


def explore_goal(task_id: int, checkpoint: dict[str, Any]) -> GoalSpec:
    intent = ExploreIntent(**checkpoint["request"])
    return GoalSpec(f"explore:{task_id}", EXPLORE_STAGE, EXPLORE_TITLE, {},
                    "explore:directional", intent.budget())


def redirect_explore(route: dict[str, Any], direction: dict[str, float]) -> dict[str, Any]:
    updated = deepcopy(route)
    updated.update(direction=direction, intent_revision=route["intent_revision"] + 1,
                   net_direction_blocks=0.0, furthest_direction_blocks=0.0, no_progress=0)
    for key in ("continuation", "retry_after", "retry_context", "last_segment_reason", "recovery_origin", "recovery_retrace_blocks"):
        updated.pop(key, None)
    return updated


def explore_view(task_id: int, checkpoint: dict, world: dict | None = None) -> dict[str, Any]:
    route = checkpoint["explore"]
    request = checkpoint["request"]
    live_position = (position_of(world.get("position")) if world and world.get("ready") is True and world.get("alive") is True
                     and world_identity(world) == route["world"] else None)
    status = checkpoint["status"]
    reason = checkpoint.get("block_reason", "")
    return {
        "goal_id": task_id,
        "request_id": request["request_id"],
        "status": status,
        "mode": request["mode"],
        "direction": dict(route["direction"]),
        "intent_revision": route["intent_revision"],
        "allow_detours": request["allow_detours"],
        "risk_policy": request["risk_policy"],
        "stop_policy": request["stop_policy"],
        "world": route["world"],
        "position": live_position or route["position"],
        "position_is_current": live_position is not None,
        "return_anchor": route["return_anchor"],
        "return_anchor_name": request["return_anchor"],
        "target_distance_blocks": request["target_distance_blocks"],
        "net_direction_blocks": round(route["net_direction_blocks"], 3),
        "new_regions": max(0, len(route["visited_regions"]) - 1),
        "segments": route["segments"],
        "max_segments": request["max_segments"],
        "deadline_at": checkpoint.get("deadline_at"),
        "block_reason": reason,
        "pause_reason": reason if status == "paused_by_user" else "",
        "last_segment_reason": route.get("last_segment_reason", ""),
        "detail": checkpoint.get("detail", ""),
    }
