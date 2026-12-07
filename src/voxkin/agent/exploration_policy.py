from __future__ import annotations

import math
import time
from typing import Any

from voxkin.agent.exploration_intent import (
    bind_explore_location,
    exploration_region,
    finite_number,
    observed_dry_footing,
    position_of,
    world_identity,
)
from voxkin.agent.goal_methods import FOOD_ITEMS, _danger_now, _hunt_closing, _is_day
from voxkin.agent.goal_policy import PolicyDecision
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.runner import StepSpec

SEGMENT_BLOCKS = 24
ROUTE_RECHECK_S = 60
MAX_FAILED_SEGMENTS = 4
RECOVERY_RANGE = 24
FOOD_SITE_TTL_S = 180
SAFE_RAW_MEAT = ("beef", "mutton", "porkchop", "rabbit")


def _retry_context(world: dict) -> dict:
    position = position_of(world.get("position"))
    footing = world.get("surface_access") or {}
    # revision 变化通常只是传入了另一帧；位置、脱险及地形证据才改变路径选择。
    return {
        "cell": [math.floor(position[axis]) for axis in "xyz"] if position else None,
        "session_id": world.get("session_id"),
        "connected_land": footing.get("connected_land"),
        "dry_ground_extent": footing.get("dry_ground_extent"),
        "dry_footing": footing.get("dry_footing"),
        "surface_exit": footing.get("exit"),
        "in_water": footing.get("in_water"),
        "on_fire": world.get("on_fire"),
        "hostile_nearby": bool(world.get("overworld_search_hostiles") or world.get("nether_mining_hostiles")
                               or world.get("end_dragon_hazard")),
    }


def _supply_context(world: dict) -> dict:
    stock = world.get("inventory") or {}
    return {"session_id": world.get("session_id"), "food": world.get("food"), "health": world.get("health"),
            "available_food": {item: stock[item] for item in FOOD_ITEMS if stock.get(item)}}


def _safe_recovery_footing(world: dict) -> bool:
    dimension = dimension_id(world.get("dimension"))
    threats_key = {"minecraft:overworld": "overworld_search_hostiles",
                   "minecraft:the_nether": "nether_mining_hostiles"}.get(dimension)
    return (threats_key is not None and world.get(threats_key) == []
            and not _danger_now(world) and world.get("on_fire") is not True
            and world.get("weather") != "thunder" and observed_dry_footing(world))


def _nearby_hunt_ready(world: dict) -> bool:
    return (dimension_id(world.get("dimension")) == "minecraft:overworld"
            and _is_day(world) is True and not _hunt_closing(world)
            and world["health"] > 10 and world.get("nearby_food_animal") is True
            and world.get("inventory_free_slots") != 0 and _safe_recovery_footing(world))


def _recovery_context(world: dict) -> dict:
    context = _retry_context(world)
    return {**context, "daylight": _is_day(world), "day": world.get("day")}


def _direction_delta(start: dict, end: dict, direction: dict) -> float:
    return sum((end[axis] - start[axis]) * direction[axis] for axis in "xz")


def _start_recovery_move(route: dict, key: str, context: dict, now: float, step: StepSpec) -> PolicyDecision | None:
    attempts = route.setdefault("supply_attempts", {})
    prior = attempts.get(key) or {}
    if prior.get("context") == context and prior.get("retry_after", 0) > now:
        return None
    attempts[key] = {"context": context, "retry_after": now + ROUTE_RECHECK_S}
    route.setdefault("recovery_origin", route["position"])
    return PolicyDecision(step=step, method_key=f"explore:supply:{key}")


def _recovery_decision(world: dict, route: dict, health: float, food: float,
                       nearby_food: bool, now: float) -> PolicyDecision:
    threshold = 18 if health <= 10 else 9
    if food >= threshold:
        return PolicyDecision(wait_reason="health_recovery", wait_timeout=15)
    stock = world.get("inventory") or {}
    if any(inventory_count(stock, item) > 0 for item in FOOD_ITEMS):
        supply_wait = route.get("supply_retry_after", 0) - now
        if supply_wait > 0 and route.get("supply_context") == _supply_context(world):
            return PolicyDecision(wait_reason="supply_unverified", wait_timeout=min(15, supply_wait))
        route.pop("supply_retry_after", None)
        route.pop("supply_context", None)
        step = StepSpec("先用现有食物补给", "eat_if_hungry",
                        {"threshold": threshold, "count": 0},
                        {"type": "food", "min": min(threshold, math.floor(food) + 1)},
                        retries=0, timeout_s=30, effect_class="replan")
        return PolicyDecision(step=step, method_key="explore:supply")

    # 由 Bridge 按短程步行路线再次核验可达性和近处敌怪。
    context = _recovery_context(world)
    if nearby_food:
        step = StepSpec("步行接近已观察到的猎物，补充一份食物", "hunt_animal",
                        {"count": 1, "radius": RECOVERY_RANGE, "min_health": 10, "walk_only": True,
                         "nearby_only": True, "exclude_species": ["chicken"]},
                        {"type": "inventory_any", "items": list(SAFE_RAW_MEAT), "count": 1},
                        retries=0, timeout_s=35, effect_class="replan")
        if decision := _start_recovery_move(route, "hunt", context, now, step):
            return decision

    if _safe_recovery_footing(world):
        food_site = route.get("supply_site") or {}
        if food_site.get("expires_at", 0) <= now:
            food_site = {}
        anchor = route.get("return_anchor") or {}
        position = route["position"]
        for key, site in (("observed_food_site", food_site), ("return_anchor", anchor)):
            if not site.get("verified_footing") or not all(site.get(name) == value for name, value in route["world"].items()):
                continue
            target = site["position"]
            distance = math.dist(tuple(position.values()), tuple(target.values()))
            if not 2 < distance <= RECOVERY_RANGE:
                continue
            arguments = {**target, "dry_only": True, "exact_surface": True}
            if route["world"]["dimension"] == "minecraft:the_nether":
                arguments.update(nether_safe=True, nether_route_target=True)
            step = StepSpec("沿干地退到已确认的补给位置" if key == "observed_food_site" else "沿干地退到已确认的返回锚点",
                            "goto", arguments,
                            {"type": "position", "target": target, "radius": 2,
                             "dimension": route["world"]["dimension"]},
                            retries=0, timeout_s=25, effect_class="replan")
            if decision := _start_recovery_move(route, key, {**context, "target": target}, now, step):
                return decision

    return PolicyDecision(wait_reason="resources_required", wait_timeout=15)


class ExplorePolicy:
    def choose(self, world: dict, checkpoint: dict) -> PolicyDecision:
        request = checkpoint["request"]
        route = checkpoint["explore"]
        identity = world_identity(world)
        if identity is None:
            return PolicyDecision(wait_reason="world_identity_missing", wait_timeout=15)
        if route["world"] is not None and route["world"] != identity:
            return PolicyDecision(wait_reason="world_or_dimension_changed", wait_timeout=15)
        if not bind_explore_location(request["return_anchor"], route, world):
            return PolicyDecision(wait_reason="return_anchor_unverified", wait_timeout=15)

        if route["segments"] >= request["max_segments"]:
            return PolicyDecision(block_reason="segment_budget_exhausted", detail="已用完探索路段预算")

        health, food = world.get("health"), world.get("food")
        if not finite_number(health) or not finite_number(food):
            return PolicyDecision(wait_reason="survival_observation_missing", wait_timeout=15)
        now = time.time()
        nearby_food = _nearby_hunt_ready(world)
        if nearby_food:
            route["supply_site"] = {"position": route["position"], "verified_footing": True,
                                    "expires_at": now + FOOD_SITE_TTL_S, **identity}
        if food < 9 or health <= 10:
            return _recovery_decision(world, route, health, food, nearby_food, now)

        context = _retry_context(world)
        if route.get("retry_after", 0) > now and route.get("retry_context") == context:
            return PolicyDecision(wait_reason="no_new_exploration_evidence",
                                  wait_timeout=min(15, route["retry_after"] - now))
        if "retry_after" in route:
            route.pop("retry_after")
            route.pop("retry_context", None)
            route.pop("continuation", None)
            route["no_progress"] = 0

        recovery_origin = route.pop("recovery_origin", None)
        if recovery_origin:
            offset = _direction_delta(recovery_origin, route["position"], route["direction"])
            route["recovery_retrace_blocks"] = max(0.0, route.get("recovery_retrace_blocks", 0) - offset)

        distance = SEGMENT_BLOCKS
        if request["target_distance_blocks"] is not None:
            remaining = (request["target_distance_blocks"] - route["net_direction_blocks"]
                         + route.get("recovery_retrace_blocks", 0))
            distance = max(1, min(distance, math.ceil(remaining)))
        arguments: dict[str, Any] = {
            "direction": dict(route["direction"]),
            "distance": distance,
            "allow_detours": request["allow_detours"],
            "risk_policy": request["risk_policy"],
            "intent_revision": route["intent_revision"],
        }
        continuation = route.get("continuation")
        if continuation and continuation.get("session_id") == world.get("session_id"):
            arguments["continuation"] = continuation["route"]
        step = StepSpec("按当前方向探索下一段", "explore_segment", arguments, {"type": "always"},
                        retries=0, timeout_s=90, effect_class="replan")
        return PolicyDecision(step=step, method_key=f"explore:direction:{route['intent_revision']}")

    def complete(self, world: dict, checkpoint: dict, completed_events: set[str]) -> tuple[bool, str]:
        route = checkpoint["explore"]
        target = checkpoint["request"]["target_distance_blocks"]
        if target is None or route["world"] is None or world_identity(world) != route["world"]:
            return False, ""
        if route["net_direction_blocks"] < target:
            return False, ""
        return True, f"已按当前方向净前进 {route['net_direction_blocks']:.1f} 格"

    def observe_action(self, checkpoint: dict, pending: dict, data: dict, world: dict, *,
                       verified: bool) -> None:
        tool = pending.get("tool")
        if tool not in {"eat_if_hungry", "hunt_animal", "goto", "explore_segment"} or not pending.get("receipt_confirmed"):
            return
        if data.get("started") is False or pending.get("status") == "unknown":
            return
        route = checkpoint["explore"]
        # 对账后的下一次派发由 GoalRuntime 保存。这里不消费旧会话的位置或路线。
        if route["world"] is None or route["world"] != world_identity(world):
            return
        if not pending.get("session_id") or world.get("session_id") != pending["session_id"]:
            return
        if pending.get("baseline_world_id") not in {None, world.get("world_id")}:
            return

        receipt_observation = data.get("observation") or {}
        if receipt_observation and world_identity(receipt_observation) != route["world"]:
            return
        if tool == "eat_if_hungry":
            if not verified:
                route["supply_retry_after"] = time.time() + ROUTE_RECHECK_S
                route["supply_context"] = _supply_context(world)
            return
        if tool != "explore_segment":
            key = str(pending.get("method_key", "")).removeprefix("explore:supply:")
            attempt = (route.get("supply_attempts") or {}).get(key)
            if attempt is not None and not verified:
                # 部分移动后从实际位置开始冷却，避免刚走回来的旧路在下一帧重试。
                attempt["context"].update(_recovery_context(world))
                attempt["retry_after"] = time.time() + ROUTE_RECHECK_S
            return
        action_id = pending.get("action_id")
        if not action_id:
            return
        consumed = route.setdefault("consumed_actions", [])
        if action_id in consumed:
            return
        consumed.append(action_id)

        route["segments"] += 1
        reason = data.get("reason") or pending.get("status") or ""
        arguments = pending.get("arguments") or {}
        current_direction = arguments.get("intent_revision") == route["intent_revision"]

        start = position_of(pending.get("baseline_position"))
        observed = data.get("observed") or {}
        end = position_of(observed.get("position"))
        explicit_dimension = (observed.get("position") or {}).get("dimension")
        if explicit_dimension and dimension_id(explicit_dimension) != route["world"]["dimension"]:
            end = None
        # 防止重生、传送等非路段跳跃进入探索账本。
        if end and start and math.dist(tuple(start.values()), tuple(end.values())) > 96:
            end = None
        if end:
            route["position"] = end
        visited_regions = set(route["visited_regions"])
        initial_coverage = len(visited_regions)
        visited = (data.get("effects") or {}).get("visited_cells")
        points = list(visited[:128]) if start and end and isinstance(visited, list) else []
        if end:
            points.append(end)
        for point in points:
            position = position_of(point)
            if position and start and math.dist(tuple(start.values()), tuple(position.values())) <= 96:
                region = exploration_region(position)
                if region not in visited_regions:
                    route["visited_regions"].append(region)
                    visited_regions.add(region)
        if not current_direction:
            return

        route["last_segment_reason"] = reason
        previous_frontier = route["furthest_direction_blocks"]
        if start and end:
            moved = _direction_delta(start, end, route["direction"])
            retrace = route.get("recovery_retrace_blocks", 0)
            if retrace > 0:
                # 回到补给前的最远进展之前，重走的距离不重复计入目标。
                consumed_distance = min(moved, retrace)
                route["recovery_retrace_blocks"] = retrace - consumed_distance
                moved -= consumed_distance
            route["net_direction_blocks"] += moved
            route["furthest_direction_blocks"] = max(previous_frontier, route["net_direction_blocks"])

        continuation = data.get("continuation")
        if isinstance(continuation, dict) and continuation:
            route["continuation"] = {"session_id": pending["session_id"], "route": continuation}
        else:
            route.pop("continuation", None)

        newly_visited = len(visited_regions) > initial_coverage
        if newly_visited or route["furthest_direction_blocks"] >= previous_frontier + 1:
            route["no_progress"] = 0
        else:
            route["no_progress"] += 1
        request = checkpoint["request"]
        limit = MAX_FAILED_SEGMENTS if request["allow_detours"] else 1
        # 已经扫完整片可用地形却没选到候选时，当前观察下再扫一次不会换出路线。
        # 实际尝试过某条候选时仍允许在新记录的失败边以外寻找另一条。
        exhausted_frontier = (reason == "exploration_frontier_blocked"
                              and pending.get("status") == "blocked" and not newly_visited)
        if exhausted_frontier or route["no_progress"] >= limit:
            route["retry_context"] = _retry_context(world)
            route["retry_after"] = time.time() + ROUTE_RECHECK_S
