from __future__ import annotations

import math
from collections.abc import Callable

from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.runner import StepSpec
from voxkin.bridge.protocol import safety_holds_executor


S4_HORIZONTAL_FALLBACK = "s4:ore_horizontal_fallback"
S4_HORIZONTAL_HAZARD = "s4_horizontal_hazard"
_OVERWORLD = "minecraft:overworld"
_CARDINAL = {"east": (1, 0), "west": (-1, 0), "north": (0, -1), "south": (0, 1)}
_HEADINGS = {**_CARDINAL, "north-east": (1, -1), "north-west": (-1, -1),
             "south-east": (1, 1), "south-west": (-1, 1)}


def _cell(position: object) -> dict[str, int] | None:
    if not isinstance(position, dict) or not all(
        type(position.get(a)) in (int, float) and math.isfinite(position[a]) for a in "xyz"
    ):
        return None
    return {a: math.floor(position[a]) for a in "xyz"}


def _safe_footing(observation: dict) -> bool:
    access = observation.get("surface_access") or {}
    return (observation.get("ready") is True and observation.get("alive") is True
            and dimension_id(observation.get("dimension")) == _OVERWORLD
            and not (observation.get("executor") or {}).get("active_action_id")
            and not safety_holds_executor(observation) and access.get("in_water") is not True
            and (access.get("covered_footing") is True or access.get("dry_footing") is True))


def _inventory_delta(observed: dict, effects: dict, terminal: dict) -> dict[str, int] | None:
    before, after, delta = observed.get("inventory_start"), observed.get("inventory"), effects.get("inventory_net")
    bag = terminal.get("inventory")
    if (observed.get("inventory_current") is not True or not all(isinstance(v, dict) for v in (before, after, delta, bag))
            or not before.keys() == after.keys() == delta.keys()):
        return None
    if any(type(before[item]) is not int or before[item] < 0 or type(after[item]) is not int
           or type(delta[item]) is not int or after[item] - before[item] != delta[item]
           or inventory_count(bag, item) != after[item] for item in delta):
        return None
    return dict(delta)


def confirmed_s4_horizontal_hazard(action: dict, status: str, data: dict, current: dict) -> dict | None:
    rule = action.get("expected_condition") or {}
    args = action.get("arguments") or {}
    length = args.get("length")
    if (action.get("tool") != "strip_mine" or not action.get("action_id") or action.get("receipt_confirmed") is not True
            or status not in {"partial", "failed", "blocked"} or data.get("phase") != "safe_stop" or data.get("reason") != "hazard"
            or data.get("started") is not True or (data.get("admission") or action.get("admission") or {}).get("started") is False
            or not ((action.get("method_key") == S4_HORIZONTAL_FALLBACK and rule.get("type") == "always")
                    or (rule.get("type") == "s4_ledge_bypass" and rule.get("site") == S4_HORIZONTAL_HAZARD))
            or args.get("shaft", False) is not False or args.get("rise", 0) != 0 or args.get("branches") != 0
            or type(length) is not int or length <= 0 or dimension_id(action.get("dimension")) != _OVERWORLD):
        return None
    terminal = _fresh_terminal_observation(action, data)
    if terminal is None or not _safe_footing(terminal) or not _safe_footing(current):
        return None
    world_id = terminal.get("world_id")
    session, revision = current.get("session_id"), current.get("revision")
    if (not isinstance(world_id, str) or not world_id.strip()
            or world_id in {terminal.get("session_id"), session} or current.get("world_id") != world_id
            or action.get("baseline_world_id") != world_id or not session or type(revision) is not int
            or type(terminal.get("revision")) is not int
            or (session == terminal["session_id"] and revision < terminal["revision"])):
        return None

    observed, effects, continuation = (data.get(k) for k in ("observed", "effects", "continuation"))
    stop = _cell(terminal.get("position"))
    origin = _cell(action.get("baseline_position"))
    danger = _cell(data.get("position"))
    if (not all(isinstance(v, dict) for v in (observed, effects, continuation)) or not stop or not origin
            or not danger or danger != data.get("position") or not _cell(current.get("position"))):
        return None
    requirement = continuation.get("requirement") or {}
    steps = effects.get("tunnel_steps")
    if (observed.get("origin") != origin or observed.get("position") != stop or continuation.get("position") != stop
            or dimension_id(observed.get("dimension")) != _OVERWORLD
            or dimension_id(continuation.get("dimension")) != _OVERWORLD or continuation.get("world_id") != world_id
            or requirement.get("mode") != "tunnel_steps" or requirement.get("count") != length
            or type(steps) is not int or not 0 <= steps < length or data.get("progress") != steps):
        return None
    delta = _inventory_delta(observed, effects, terminal)
    if delta is None:
        return None
    # 明确区分危险方块与角色脚位；头顶本身有风险时直接离开。
    failure = next((entry for entry in reversed(continuation.get("failed") or [])
                    if isinstance(entry, dict) and entry.get("reason") == "hazard"
                    and entry.get("position") == stop and entry.get("direction") in _HEADINGS), None)
    if failure is None or danger["y"] - stop["y"] not in (0, 1, 2):
        return None
    dx, dz = _HEADINGS[failure["direction"]]
    offset = danger["x"] - stop["x"], danger["z"] - stop["z"]
    if offset not in {(dx, dz), (0, 0)}:
        return None
    return {
        "action_id": action["action_id"], "world_id": world_id, "dimension": _OVERWORLD,
        "position": stop, "origin": origin, "danger": danger, "direction": failure["direction"],
        "requested_direction": args.get("direction"), "inventory_net": delta, "tunnel_steps": steps,
        "overhead": offset == (0, 0),
    }


def remember_s4_horizontal_hazard(goal_state: dict, fact: dict) -> None:
    previous = goal_state.get(S4_HORIZONTAL_HAZARD) or {}
    same_route = (fact["world_id"] == previous.get("world_id")
                  and fact["dimension"] == previous.get("dimension")
                  and fact["origin"] == previous.get("position"))
    skipped = list(previous.get("tried_directions") or []) if same_route else []
    skipped.extend(d for d in (fact["direction"], fact["requested_direction"]) if d in _HEADINGS)
    goal_state[S4_HORIZONTAL_HAZARD] = {
        **fact, "anchor": previous["anchor"] if same_route else fact["origin"],
        "incident_action_id": previous.get("incident_action_id", previous.get("action_id")) if same_route else fact["action_id"],
        "tried_directions": list(dict.fromkeys(skipped)),
    }
    goal_state["s4_horizontal_stop"] = fact["position"]
    goal_state["s4_safe_route_fallback_pending"] = True


def choose_s4_horizontal_hazard_route(
    step: StepSpec, method: str, world: dict, goal_state: dict, failures: Callable[[str], int],
) -> tuple[StepSpec, str] | None:
    fact = goal_state.get(S4_HORIZONTAL_HAZARD) or {}
    if (step.verify.get("type") != "s4_surface_relocation" or not fact
            or not step.arguments.get("avoid_positions") or step.arguments["avoid_positions"][-1] != fact["position"]
            or world.get("world_id") != fact["world_id"] or dimension_id(world.get("dimension")) != fact["dimension"]):
        return None
    anchor = fact["anchor"]
    route = f"{method}:horizontal:{anchor['x']}:{anchor['y']}:{anchor['z']}"
    access = world.get("surface_access") or {}
    if (not fact["overhead"] and _safe_footing(world) and _cell(world.get("position")) == fact["position"]
            and access.get("sky_light") == 0 and access.get("covered_footing") is True):
        for direction in _CARDINAL:
            key = f"{route}:tunnel:{direction}:{anchor['x']}:{anchor['z']}"
            if direction in fact["tried_directions"] or failures(key):
                continue
            return StepSpec(
                "从未受阻的一侧开挖有顶短巷",
                "strip_mine",
                {"direction": direction, "shaft": False, "length": 8, "branches": 0,
                 "torchInterval": 0, "keep_roof": True, "covered_only": True},
                {"type": "s4_ledge_bypass", "hazard": dict(fact["position"]), "site": S4_HORIZONTAL_HAZARD},
                retries=0, timeout_s=160, effect_class="non_replayable",
            ), key
    # 四向按单个矿点归账。换区后由新脚位重新规划。
    return step, route
