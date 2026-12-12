from __future__ import annotations

from collections.abc import Callable

from voxkin.agent.goal_methods import (
    S4_DESCENT_STEP, S4_DIAMOND_MINING_PICKAXES, S4_MAX_DESCENT_SEGMENTS, S4_TARGET_Y, _s4_known_unsupported_landings,
)
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.runner import StepSpec
from voxkin.agent.s4_horizontal_recovery import _CARDINAL, _cell
from voxkin.bridge.protocol import safety_holds_executor


S4_WATER_LAYER = "s4_water_layer_recovery"
S4_WATER_LAYER_PROBE = "s4_water_layer_probe"
S4_WATER_LAYER_DESCENT = "s4_water_layer_descent"
S4_WATER_LAYER_ROUTE_STOPPED = "s4_water_layer_route_stopped"
S4_WATER_LAYER_STEPS = frozenset({S4_WATER_LAYER_PROBE, S4_WATER_LAYER_DESCENT})
_PROBE_LENGTH = 8
_MAX_PROBES = 2
_WATER = {"water", "flowing_water"}
_OVERWORLD = "minecraft:overworld"


def _offset(feet: dict, direction: str, vertical: int, distance: int = 1) -> dict:
    dx, dz = _CARDINAL[direction]
    return {"x": feet["x"] + dx * distance, "y": feet["y"] + vertical, "z": feet["z"] + dz * distance}


def _standing(world: dict, world_id: str, feet: dict, *, quiet: bool = True) -> bool:
    access = world.get("surface_access") or {}
    return bool(feet and _cell(world.get("position")) == feet and world_id == world.get("world_id")
                and isinstance(world.get("session_id"), str) and world["session_id"] and world["session_id"] != world_id
                and type(world.get("revision")) is int and dimension_id(world.get("dimension")) == _OVERWORLD
                and world.get("ready") is True and world.get("alive") is True
                and access.get("settled_dry_footing") is True and access.get("in_water") is not True
                and not (world.get("executor") or {}).get("active_action_id") and not safety_holds_executor(world)
                and (not quiet or (world.get("overworld_mining_hostiles") == [] and world.get("on_fire") is not True)))


def _started(action: dict, data: dict) -> bool:
    admission = data.get("admission") or action.get("admission") or {}
    return isinstance(admission, dict) and admission.get("started") is not False and (
        data.get("started") is True or (data.get("started") is not False and admission.get("started") is True))


def _settled_receipt(action: dict, data: dict, current: dict, feet: dict, world_id: str) -> bool:
    terminal = _fresh_terminal_observation(action, data)
    return bool(action.get("action_id") and action.get("receipt_confirmed") is True
                and _started(action, data) and type(action.get("revision")) is int
                and action.get("baseline_world_id") == world_id and terminal is not None
                and _standing(terminal, world_id, feet, quiet=False) and _standing(current, world_id, feet)
                and (terminal["session_id"] != current["session_id"] or terminal["revision"] <= current["revision"]))


def _probe_ready(world: dict, world_id: str, feet: dict) -> bool:
    return (_standing(world, world_id, feet) and (world.get("surface_access") or {}).get("covered_footing") is True
            and any(inventory_count(world.get("inventory") or {}, pick) for pick in S4_DIAMOND_MINING_PICKAXES))


def _same_layer_water_stop(data: dict, feet: dict) -> bool:
    if data.get("phase") != "safe_stop" or data.get("reason") != "no_safe_stair" or data.get("position") != feet:
        return False
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != len(_CARDINAL):
        return False
    seen = set()
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return False
        direction = candidate.get("direction")
        if (not isinstance(direction, str) or direction not in _CARDINAL
                or candidate.get("ground_position") != _offset(feet, direction, -2)
                or candidate.get("loaded") is not True or candidate.get("reason") != "hazard"
                or candidate.get("name") not in _WATER or candidate.get("bounding_box") != "empty"):
            return False
        seen.add(direction)
    return len(seen) == len(_CARDINAL)


def _samples(world: dict, feet: dict) -> dict:
    exits = world.get("overworld_mining_exits") or {}
    if not isinstance(exits, dict) or exits.get("origin") != feet:
        return {}
    candidates = exits.get("candidates") or []
    if not isinstance(candidates, list) or len(candidates) != len(_CARDINAL):
        return {}
    samples = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return {}
        direction = candidate.get("direction")
        support = candidate.get("descent_support") or {}
        if (not isinstance(direction, str) or direction not in _CARDINAL or not isinstance(support, dict)
                or candidate.get("position") != _offset(feet, direction, 0)
                or support.get("position") != _offset(feet, direction, -2)
                or support.get("loaded") is not True or not isinstance(support.get("name"), str)
                or type(support.get("solid")) is not bool):
            return {}
        samples[direction] = candidate
    return samples if len(samples) == len(_CARDINAL) else {}


def _wet(samples: dict) -> bool:
    return bool(samples) and all(candidate["descent_support"]["name"] in _WATER
                                 and candidate["descent_support"]["solid"] is False for candidate in samples.values())


def _forward(candidate: dict) -> bool:
    return candidate.get("loaded") is True and candidate.get("feasible") is True and not candidate.get("up_step")


def choose_s4_water_layer_recovery(
    world: dict, state: dict, failures: Callable[[str], int],
) -> tuple[StepSpec, str] | None:
    incident = state.get(S4_WATER_LAYER) or {}
    world_id, feet = incident.get("world_id"), incident.get("position")
    origin, action_id = incident.get("origin"), incident.get("action_id")
    if (not isinstance(world_id, str) or not world_id.strip() or not action_id
            or not _probe_ready(world, world_id, feet) or not _cell(origin) or origin["y"] != feet["y"]):
        return None
    samples = _samples(world, feet)
    if not samples:
        return None
    probes = incident.get("probes")
    if type(probes) is not int or not 0 <= probes <= _MAX_PROBES or (probes and not incident.get("last_probe")):
        return None
    preferred = incident.get("direction")
    key = f"s4:water_layer:{action_id}"
    rule = {"world_id": world_id, "origin": feet, "water_incident_id": action_id, "probes": probes}
    solids = [direction for direction, candidate in samples.items()
              if candidate["descent_support"]["solid"] is True and candidate["descent_support"]["name"] not in _WATER]
    if probes and solids and feet["y"] > S4_TARGET_Y:
        target_y = max(S4_TARGET_Y, feet["y"] - S4_DESCENT_STEP)
        segments = int(state.get("s4_descent_segments", 0))
        if segments >= S4_MAX_DESCENT_SEGMENTS:
            return None
        resume_key = f"s4:descend:{segments}:{target_y}:water:{action_id}"
        if failures(resume_key):
            return None
        direction = preferred if preferred in solids else solids[0]
        args = {"shaft": feet["y"] - target_y, "length": 0, "branches": 0, "branchLength": 1,
                "torchInterval": 0, "direction": direction}
        landings = _s4_known_unsupported_landings(world, state)
        if landings:
            args["known_unsupported_landings"] = landings
        return StepSpec("新脚位下方已看到干燥支撑，重新核验下探阶梯", "strip_mine", args,
                        {**rule, "type": "s4_depth_reached", "site": S4_WATER_LAYER_DESCENT, "target_y": target_y,
                         "direction": direction, "descent_support": samples[direction]["descent_support"]},
                        retries=0, timeout_s=180, effect_class="non_replayable"), resume_key

    if probes >= _MAX_PROBES or not _wet(samples):
        return None
    if probes:
        direction = preferred if preferred in samples and _forward(samples[preferred]) else None
    else:
        choices = [direction for direction, candidate in samples.items() if _forward(candidate)]
        direction = min(choices, key=lambda item: samples[item].get("requires_dig") is not False, default=None)
    if direction is None:
        return None
    probe_key = f"{key}:probe:{probes + 1}:{direction}"
    if failures(probe_key):
        return None
    target = _offset(feet, direction, 0, _PROBE_LENGTH)
    args = {"direction": direction, "length": _PROBE_LENGTH, "shaft": False, "branches": 0,
            "torchInterval": 0, "keep_roof": True, "covered_only": True, "fixed_direction": True}
    return StepSpec("沿实时确认的干燥有顶巷道向前短探", "strip_mine", args,
                    {**rule, "type": "position", "site": S4_WATER_LAYER_PROBE, "target": target, "direction": direction,
                     "radius": 0}, retries=0, timeout_s=160, effect_class="non_replayable"), probe_key


def s4_water_layer_dispatch_eligible(rule: dict, world: dict) -> bool:
    feet = rule.get("origin")
    if not isinstance(rule.get("world_id"), str) or not _probe_ready(world, rule["world_id"], feet):
        return False
    samples = _samples(world, feet)
    if rule.get("site") == S4_WATER_LAYER_PROBE:
        return _wet(samples) and _forward(samples.get(rule.get("direction"), {}))
    support = rule.get("descent_support")
    selected = samples.get(rule.get("direction"), {})
    return bool(rule.get("site") == S4_WATER_LAYER_DESCENT and support and support.get("solid") is True
                and support.get("name") not in _WATER and selected.get("descent_support") == support)


def verify_s4_water_layer_probe(action: dict, status: str, data: dict, current: dict) -> bool:
    rule = action.get("expected_condition") or {}
    args = action.get("arguments") or {}
    origin, target, direction, world_id = (rule.get(key) for key in ("origin", "target", "direction", "world_id"))
    if (action.get("tool") != "strip_mine" or rule.get("site") != S4_WATER_LAYER_PROBE or status != "succeeded"
            or _cell(origin) != origin or not origin or direction not in _CARDINAL or not isinstance(world_id, str)
            or _cell(action.get("baseline_position")) != origin or args.get("direction") != direction
            or args.get("length") != _PROBE_LENGTH or args.get("covered_only") is not True
            or args.get("fixed_direction") is not True
            or target != _offset(origin, direction, 0, _PROBE_LENGTH)):
        return False
    observed, effects = data.get("observed"), data.get("effects")
    return (isinstance(observed, dict) and isinstance(effects, dict)
            and _settled_receipt(action, data, current, target, world_id)
            and observed.get("origin") == origin and observed.get("position") == target
            and dimension_id(observed.get("dimension")) == _OVERWORLD and effects.get("tunnel_steps") == _PROBE_LENGTH)


def verify_s4_water_layer_descent(action: dict, status: str, data: dict, current: dict) -> bool:
    rule = action.get("expected_condition") or {}
    args = action.get("arguments") or {}
    origin, target_y, world_id = (rule.get(key) for key in ("origin", "target_y", "world_id"))
    feet = _cell(current.get("position"))
    observed = data.get("observed") or {}
    return bool(action.get("tool") == "strip_mine" and rule.get("site") == S4_WATER_LAYER_DESCENT
                and status == "succeeded" and _cell(origin) == origin and origin and feet
                and isinstance(world_id, str) and type(target_y) is int and feet["y"] == target_y
                and 0 < origin["y"] - target_y <= S4_DESCENT_STEP
                and _cell(action.get("baseline_position")) == origin and args.get("length") == 0
                and type(args.get("shaft")) is int and args["shaft"] == origin["y"] - target_y
                and args.get("direction") == rule.get("direction") and args["direction"] in _CARDINAL
                and isinstance(observed, dict) and observed.get("origin") == origin and observed.get("position") == feet
                and dimension_id(observed.get("dimension")) == _OVERWORLD
                and _settled_receipt(action, data, current, feet, world_id))


def s4_water_layer_ground(state: dict, observation: dict) -> bool:
    point = {"world_id": observation.get("world_id"), "position": _cell(observation.get("position"))}
    return point in (state.get("s4_water_layer_used_positions") or [])


def _remember_used_position(state: dict, world_id: str, feet: dict) -> bool:
    used = state.setdefault("s4_water_layer_used_positions", [])
    point = {"world_id": world_id, "position": feet}
    if point in used:
        return False
    used.append(point)
    del used[:-128]
    return True


def record_s4_water_layer_recovery(state: dict, action: dict, status: str, data: dict, current: dict) -> str | None:
    rule = action.get("expected_condition") or {}
    site = rule.get("site")
    incident = state.get(S4_WATER_LAYER) or {}
    world_id, feet = current.get("world_id"), _cell(current.get("position"))
    if site in S4_WATER_LAYER_STEPS:
        if (action.get("tool") != "strip_mine" or not incident or rule.get("water_incident_id") != incident.get("action_id")
                or rule.get("origin") != incident.get("position") or rule.get("world_id") != incident.get("world_id")
                or rule.get("probes") != incident.get("probes") or status not in {"succeeded", "partial", "blocked", "failed", "cancelled"}
                or not _settled_receipt(action, data, current, feet, world_id)):
            return None
        if (site == S4_WATER_LAYER_PROBE and type(incident.get("probes")) is int
                and 0 <= incident["probes"] < _MAX_PROBES and verify_s4_water_layer_probe(action, status, data, current)):
            _remember_used_position(state, world_id, feet)
            state[S4_WATER_LAYER] = {**incident, "position": rule["target"], "direction": rule["direction"],
                                     "probes": incident["probes"] + 1, "last_probe": action["action_id"]}
            return S4_WATER_LAYER_PROBE
        state.pop(S4_WATER_LAYER)
        if verify_s4_water_layer_descent(action, status, data, current):
            state["s4_safe_route_fallback_pending"] = False
            return S4_WATER_LAYER_DESCENT
        _remember_used_position(state, world_id, feet)
        return S4_WATER_LAYER_ROUTE_STOPPED

    args = action.get("arguments") or {}
    observed = data.get("observed")
    baseline = _cell(action.get("baseline_position"))
    if (action.get("tool") != "strip_mine" or rule.get("type") != "s4_depth_reached"
            or not str(action.get("method_key") or "").startswith("s4:descend:")
            or status not in {"partial", "blocked", "failed"} or args.get("length") != 0
            or type(args.get("shaft")) is not int or args["shaft"] < 1 or not isinstance(world_id, str)
            or not feet or not baseline or not 0 <= baseline["y"] - feet["y"] < args["shaft"]
            or not _same_layer_water_stop(data, feet) or not _settled_receipt(action, data, current, feet, world_id)):
        return None
    # 无采掘效果的安全停步可能只有站位和候选四格，没有 HarvestTask 的 observed 字段。
    if observed is None:
        if feet != baseline:
            return None
    elif (not isinstance(observed, dict) or observed.get("position") != feet or observed.get("origin") != baseline
          or dimension_id(observed.get("dimension")) != _OVERWORLD):
        return None
    if not _remember_used_position(state, world_id, feet):
        return None
    state[S4_WATER_LAYER] = {"action_id": action["action_id"], "world_id": world_id, "origin": feet,
                             "position": feet, "probes": 0}
    return S4_WATER_LAYER
