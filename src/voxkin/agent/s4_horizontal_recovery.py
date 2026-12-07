from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace

from voxkin.agent.goal_methods import _s4_partial_stair_stop
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.runner import StepSpec
from voxkin.bridge.protocol import safety_holds_executor


S4_HORIZONTAL_FALLBACK = "s4:ore_horizontal_fallback"
S4_HORIZONTAL_HAZARD = "s4_horizontal_hazard"
S4_HORIZONTAL_RETREAT = "s4_horizontal_retreat"
S4_HORIZONTAL_RELOCATION = "s4_horizontal_relocation"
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
        "requested_direction": args.get("direction"), "incident_action_id": rule.get("incident_action_id"),
        "inventory_net": delta, "tunnel_steps": steps,
        "overhead": offset == (0, 0),
    }


def remember_s4_horizontal_hazard(goal_state: dict, fact: dict) -> None:
    previous = goal_state.get(S4_HORIZONTAL_HAZARD) or {}
    same_route = (fact["world_id"] == previous.get("world_id")
                  and fact["dimension"] == previous.get("dimension")
                  and (fact["origin"] == previous.get("position")
                       or fact.get("incident_action_id") == previous.get("incident_action_id")))
    skipped = list(previous.get("tried_directions") or []) if same_route else []
    skipped.extend(d for d in (fact["direction"], fact["requested_direction"]) if d in _HEADINGS)
    goal_state[S4_HORIZONTAL_HAZARD] = {
        **fact, "anchor": previous["anchor"] if same_route else fact["origin"],
        "incident_action_id": previous.get("incident_action_id", previous.get("action_id")) if same_route else fact["action_id"],
        "tried_directions": list(dict.fromkeys(skipped)),
    }
    goal_state["s4_horizontal_stop"] = fact["position"]
    goal_state["s4_safe_route_fallback_pending"] = True


def _observed_retreat(world: dict, origin: dict) -> list[dict]:
    exits = world.get("overworld_mining_exits") or {}
    retreat = exits.get("retreat") or {}
    path = retreat.get("path")
    if (exits.get("origin") != origin or not isinstance(path, list) or not 2 <= len(path) <= 24
            or path[0] != origin or path[-1] != retreat.get("position") or any(_cell(p) != p for p in path)):
        return []
    return path


def _walked_return_path(action: dict, world_id: str, bottom: dict) -> list[dict]:
    if (action.get("tool") != "strip_mine" or (action.get("expected_condition") or {}).get("type") != "s4_depth_reached"
            or action.get("receipt_confirmed") is not True or action.get("status") not in {"partial", "succeeded"}
            or action.get("baseline_world_id") != world_id or not action.get("action_id")):
        return []
    data = action.get("result_data") or {}
    end = _fresh_terminal_observation(action, data)
    observed = data.get("observed") or {}
    start = _cell(action.get("baseline_position"))
    if (end is None or not _safe_footing(end) or end.get("world_id") != world_id
            or _cell(end.get("position")) != bottom or observed.get("position") != bottom
            or not start or observed.get("origin") != start or dimension_id(observed.get("dimension")) != _OVERWORLD):
        return []
    # 准许沿原始回执中真实站过的格子回走。开挖但没踩过的格子不能充当退路。
    stands = [start]
    for processed in observed.get("processed") or []:
        if not isinstance(processed, dict) or processed.get("confirmed") is not True:
            continue
        stand = _cell(processed.get("stand"))
        if stand and stand != stands[-1]:
            stands.append(stand)
    if bottom != stands[-1]:
        stands.append(bottom)
    if len(stands) < 2 or not all(a["y"] - b["y"] == 1
                                 and abs(a["x"] - b["x"]) + abs(a["z"] - b["z"]) == 1
                                 for a, b in zip(stands, stands[1:])):
        return []
    return stands[::-1]


def _retreat_target(history: list[dict], world: dict, origin: dict) -> tuple[dict, str] | None:
    path = _observed_retreat(world, origin)
    if not path:
        return None
    for row in reversed(history):
        stands = _walked_return_path(row, world["world_id"], origin)
        matched = []
        for known, fresh in zip(stands, path):
            if known != fresh:
                break
            matched.append(known)
        if len(matched) > 1:
            return matched[-1], row["action_id"]
    return None


def continue_s4_verified_retreat(world: dict, goal_state: dict) -> tuple[StepSpec, str] | None:
    fact = goal_state.get(S4_HORIZONTAL_HAZARD) or {}
    history = goal_state.get("action_history") or []
    step = history[-1] if history else {}
    rule = step.get("expected_condition") or {}
    args = step.get("arguments") or {}
    data = step.get("result_data") or {}
    world_id = world.get("world_id")
    action_id = step.get("action_id")
    method = step.get("method_key")
    if (not action_id or not method or not fact.get("incident_action_id") or fact.get("retreated_to")
            or not world_id or world_id != fact.get("world_id") or world_id != step.get("baseline_world_id")
            or world_id != rule.get("world_id") or rule.get("incident_action_id") != fact["incident_action_id"]
            or rule.get("site") != S4_HORIZONTAL_RETREAT or step.get("tool") != "goto"
            or step.get("status") not in {"failed", "blocked", "partial"} or step.get("receipt_confirmed") is not True
            or data.get("reason") != "coordinate_unreachable" or data.get("started") is not True
            or (data.get("admission") or {}).get("started") is False
            or args.get("dry_only") is not True or args.get("exact_surface") is not True
            or not _safe_footing(world) or world.get("overworld_mining_hostiles") != [] or world.get("on_fire") is True):
        return None
    terminal = _fresh_terminal_observation(step, data)
    current = _cell(world.get("position"))
    start = _cell(step.get("baseline_position"))
    target = _cell(rule.get("target"))
    observed = data.get("observed")
    reported = observed if isinstance(observed, dict) else data
    if (not target or target != rule.get("target") or target != _cell(args) or target != _cell(reported.get("target"))
            or not start or start != rule.get("origin") or not current or terminal is None
            or not _safe_footing(terminal) or terminal.get("world_id") != world_id
            or _cell(terminal.get("position")) != current or _cell(reported.get("position")) != current
            or world_id in {world.get("session_id"), terminal.get("session_id")}
            or not world.get("session_id") or type(world.get("revision")) is not int
            or (world["session_id"] == terminal.get("session_id") and world["revision"] < int(terminal["revision"]))):
        return None
    descent = next((row for row in reversed(history) if row.get("action_id") == rule.get("route_proof")), {})
    path = _walked_return_path(descent, world_id, fact["position"])
    if start not in path or current not in path or target not in path:
        return None
    start_index, current_index, target_index = path.index(start), path.index(current), path.index(target)
    if not start_index < current_index < target_index:
        return None
    if isinstance(observed, dict) and (observed.get("on_ground") is not True
            or dimension_id(observed.get("dimension")) != _OVERWORLD or observed.get("origin") != start
            or observed.get("steps") != path[start_index + 1:current_index + 1]):
        return None
    remaining = path[current_index:target_index + 1]
    if _observed_retreat(world, current)[:len(remaining)] != remaining:
        return None
    key = method.split(":continuation:", 1)[0] + f":continuation:{current['x']}:{current['y']}:{current['z']}"
    return StepSpec(
        "沿重新确认的剩余台阶走到原干燥检查点", "goto", {**target, "dry_only": True, "exact_surface": True, "mining_return": True},
        {**rule, "origin": current, "continuation_of": action_id},
        retries=0, timeout_s=75, effect_class="replan",
    ), key


def _s4_landing_avoidance(
    route_args: dict, fact: dict, history: list[dict],
) -> dict:
    # 已确认干燥的停脚只限制原矿层。失去凭据的区域仍按旧的水平半径避开。
    positions = route_args.get("avoid_positions") or []
    world_id = fact["world_id"]
    local_stops = [fact["position"]]
    for row in reversed(history):
        data = row.get("result_data") or {}
        if (row.get("tool") != "strip_mine" or row.get("receipt_confirmed") is not True
                or row.get("status") not in {"partial", "failed", "blocked"}
                or (row.get("expected_condition") or {}).get("type") != "s4_depth_reached"
                or row.get("baseline_world_id") != world_id
                or data.get("reason") != "no_safe_stair" or data.get("phase") != "safe_stop"
                or data.get("position") not in positions):
            continue
        end = _fresh_terminal_observation(row, data)
        if (end is not None and end.get("world_id") == world_id and world_id != end.get("session_id")
                and _s4_partial_stair_stop(data, end) and data["position"] not in local_stops):
            local_stops.append(data["position"])
    local_stops = local_stops[:12]
    return {**route_args, "avoid_positions": [p for p in positions if _cell(p) not in local_stops],
            "avoid_mining_landings": local_stops}


def _dry_link(world: dict, feet: dict) -> bool:
    access = world.get("surface_access") or {}
    if access.get("dry_footing") is True and access.get("connected_land") is True:
        return True
    exits = world.get("overworld_mining_exits") or {}
    if exits.get("origin") != feet:
        return False
    for candidate in exits.get("candidates") or []:
        direction = candidate.get("direction")
        if (direction in _CARDINAL and candidate.get("loaded") is True and candidate.get("feasible") is True
                and candidate.get("requires_dig") is False):
            dx, dz = _CARDINAL[direction]
            if candidate.get("position") == {"x": feet["x"] + dx, "y": feet["y"], "z": feet["z"] + dz}:
                return True
    return False


def _confirmed_dry_relocation_attempt(action: dict, world_id: str, checkpoint: dict) -> tuple[dict, dict] | None:
    rule, args, data = (action.get(k) or {} for k in ("expected_condition", "arguments", "result_data"))
    if (action.get("tool") != "explore_mining_site" or action.get("receipt_confirmed") is not True
            or action.get("baseline_world_id") != world_id or dimension_id(action.get("dimension")) != _OVERWORLD
            or rule.get("type") != "s4_surface_relocation" or rule.get("site") != S4_HORIZONTAL_RELOCATION
            or rule.get("world_id") != world_id or rule.get("origin") != checkpoint or rule.get("continuation_of")
            or _cell(action.get("baseline_position")) != checkpoint or data.get("started") is not True
            or (data.get("admission") or {}).get("started") is False or args.get("connected_route") is not True
            or args.get("covered_escape") is not True or args.get("search_surface_bank") is not False):
        return None
    terminal = _fresh_terminal_observation(action, data)
    relocation = data.get("relocation") or {}
    measured, stopped = _cell(relocation.get("origin")), _cell(terminal.get("position")) if terminal else None
    minimum = args.get("min_distance")
    if (not terminal or terminal.get("world_id") != world_id or terminal.get("alive") is not True
            or dimension_id(terminal.get("dimension")) != _OVERWORLD or measured != checkpoint or stopped is None
            or type(minimum) is not int or not 8 <= minimum <= 48 or relocation.get("min_distance") != minimum
            or type(relocation.get("dry_ground_extent")) not in (int, float)
            or not minimum <= relocation["dry_ground_extent"] <= 80 or math.dist(stopped.values(), measured.values()) < 4):
        return None
    interrupted = (action.get("status") in {"failed", "blocked", "partial"} and data.get("reason") == "nearby_hostiles")
    safety = (data.get("safety_interruption") or {}).get("safety_action_id")
    preempted = action.get("status") == "preempted" and data.get("preempt_cause") == "safety_priority" and bool(safety)
    if not (interrupted or preempted):
        return None
    return terminal, relocation


def _settled_after_relocation(world: dict, feet: dict, terminal: dict, later: list[dict]) -> dict | None:
    end = _cell(terminal.get("position"))
    session, revision = world.get("session_id"), world.get("revision")
    if (not session or type(revision) is not int or type(terminal.get("revision")) is not int
            or not end or not 1 <= math.dist(feet.values(), end.values()) <= 12
            or (session == terminal.get("session_id") and revision <= terminal["revision"])):
        return None
    for row in reversed(later):
        if (row.get("tool") != "swim_out" or not row.get("action_id") or row.get("receipt_confirmed") is not True
                or row.get("status") not in {"succeeded", "preempted"}
                or row.get("baseline_world_id") != world.get("world_id") or row.get("session_id") != terminal.get("session_id")
                or type(row.get("revision")) is not int or row["revision"] < terminal["revision"]):
            continue
        data = row.get("result_data") or {}
        if data.get("started") is False or (data.get("admission") or {}).get("started") is False:
            continue
        sample = _fresh_terminal_observation(row, data)
        last = _cell(sample.get("position")) if sample else None
        if (not last or sample.get("world_id") != world.get("world_id") or sample.get("alive") is not True
                or dimension_id(sample.get("dimension")) != _OVERWORLD or type(sample.get("revision")) is not int
                or (session == sample.get("session_id") and revision <= sample["revision"])
                or math.dist(feet.values(), last.values()) > 8):
            continue
        direct = row["status"] == "succeeded" and _safe_footing(sample)
        interrupted = (data.get("preempt_cause") == "safety_priority"
                and (data.get("safety_interruption") or {}).get("safety_action_id")
                and (sample.get("surface_access") or {}).get("in_water") is True)
        if direct or interrupted:
            return {"recovery_swim_action_id": row["action_id"], "recovery_swim_session": sample["session_id"],
                    "recovery_swim_terminal_revision": sample["revision"], "recovery_swim_status": row["status"]}
    return None


def verified_s4_relocation_swim_handoff(rule: dict, events: list[dict], world: dict | None = None) -> bool:
    for event in events:
        data = event.get("payload") or {}
        if event.get("kind") != "goal_action_finished" or data.get("action_id") != rule.get("recovery_swim_action_id"):
            continue
        if data.get("tool") == "swim_out" and data.get("status") == rule.get("recovery_swim_status") == "succeeded":
            # 直接结束的游水已经由动作回执中的安全脚位核验；旧事件只记录正常完成。
            return True
        bank = data.get("expected_condition") or {}
        observed = data.get("observation_revision")
        terminal = rule.get("recovery_swim_terminal_revision")
        prior_session = rule.get("recovery_swim_session")
        if (data.get("tool") == "swim_out" and data.get("status") == rule.get("recovery_swim_status") == "preempted"
                and data.get("verified") is True and data.get("reconciled") is True and data.get("receipt_confirmed") is True
                and bank == {"type": "result_event", "event": "dry_bank_reached"}
                and type(observed) is int and type(terminal) is int and observed > terminal
                and data.get("terminal_revision") == terminal and data.get("observation_session_id") == prior_session
                and (world is None or world.get("session_id") != prior_session
                     or type(world.get("revision")) is int and world["revision"] >= observed)):
            return True
    return False


def _observed_ascent_heading(world: dict, feet: dict) -> str | None:
    path = _observed_retreat(world, feet)
    if not path or path[1]["y"] != feet["y"] + 1:
        return None
    return next((direction for direction, (dx, dz) in _CARDINAL.items()
                 if path[1]["x"] - feet["x"] == dx and path[1]["z"] - feet["z"] == dz), None)


def _dry_relocation_history(state: dict, world_id: str, checkpoint: dict) -> tuple[dict, dict, dict, list[dict]] | None:
    history = state.get("action_history") or []
    hazard = (state.get(S4_HORIZONTAL_HAZARD) or {}).get("action_id")
    for index in range(len(history) - 1, -1, -1):
        action = history[index]
        if hazard and action.get("action_id") == hazard:
            break
        if not action.get("action_id") or not action.get("method_key") or action.get("goal_id") != state.get("goal_id"):
            continue
        evidence = _confirmed_dry_relocation_attempt(action, world_id, checkpoint)
        if evidence is not None:
            terminal, relocation = evidence
            return action, terminal, relocation, history[index + 1:]
    return None


def choose_s4_interrupted_relocation(
    world: dict, state: dict, failures: Callable[[str], int],
) -> tuple[StepSpec, str] | None:
    fact = state.get(S4_HORIZONTAL_HAZARD) or {}
    checkpoint, world_id = fact.get("retreated_to"), world.get("world_id")
    feet = _cell(world.get("position"))
    health, food = world.get("health"), world.get("food")
    if (not checkpoint or not feet or feet == checkpoint or world_id != fact.get("world_id")
            or not isinstance(world_id, str) or not world_id or world_id == world.get("session_id")
            or type(health) not in (int, float) or not 10 < health <= 20
            or type(food) not in (int, float) or not 8 <= food <= 20
            or not s4_hazard_step_matches_footing({"origin": feet, "world_id": world_id}, world)):
        return None
    evidence = _dry_relocation_history(state, world_id, checkpoint)
    if evidence is None:
        return None
    action, terminal, relocation, later = evidence
    action_id = action["action_id"]
    key = f"{action['method_key']}:after_safety:{action_id}"
    handoff = _settled_after_relocation(world, feet, terminal, later)
    consumed = (state.get("autonomy") or {}).get("s4_interrupted_relocation_proofs") or []
    if (not handoff or failures(key) or action_id in consumed
            or any(row.get("method_key") == key and row.get("status") != "rejected_before_start" for row in later)):
        return None
    args = action["arguments"]
    # 换起点后只避开实试过的换区终点和上一层矿井脚位，不扩大成整列封锁。
    landings = [*(args.get("avoid_mining_landings") or []), *(relocation.get("attempted_positions") or [])]
    cells = {tuple(cell.values()): cell for point in landings if (cell := _cell(point)) is not None}
    route = {**args, "avoid_mining_landings": list(cells.values())[-12:]}
    verify = {**action["expected_condition"], **handoff, "origin": feet, "continuation_of": action_id}
    access = world.get("surface_access") or {}
    exit_point, direction = _cell(access.get("exit")), _observed_ascent_heading(world, feet)
    pickaxes = ("stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe")
    if (access.get("covered_footing") is True and exit_point and direction
            and 2 <= exit_point["y"] - feet["y"] <= 24
            and math.hypot(exit_point["x"] - feet["x"], exit_point["z"] - feet["z"]) <= 8
            and any(inventory_count(world.get("inventory") or {}, pick) for pick in pickaxes)):
        rise = min(8, exit_point["y"] - feet["y"])
        rule = {**verify, "type": "min_height", "site": "s4_renewal_ascent", "observed_exit": exit_point,
                "y": feet["y"] + rise, "renewal_action_id": action_id, "renewal_avoid_positions": route.get("avoid_positions") or [],
                "renewal_avoid_mining_landings": route["avoid_mining_landings"]}
        return StepSpec("从新干地沿已验证的第一阶向观测出口上行", "strip_mine", {"rise": rise, "direction": direction},
                        rule, retries=0, timeout_s=160, effect_class="replan"), key
    if _dry_link(world, feet):
        return StepSpec("从脱险后的新干脚位继续沿连通矿道换区", "explore_mining_site", route, verify,
                        retries=0, timeout_s=90, effect_class="replan"), key
    return None


def choose_s4_horizontal_hazard_route(
    step: StepSpec, method: str, world: dict, goal_state: dict, failures: Callable[[str], int],
) -> tuple[StepSpec | None, str] | None:
    fact = goal_state.get(S4_HORIZONTAL_HAZARD) or {}
    if (step.verify.get("type") != "s4_surface_relocation" or not fact
            or not step.arguments.get("avoid_positions") or step.arguments["avoid_positions"][-1] != fact["position"]
            or world.get("world_id") != fact["world_id"] or dimension_id(world.get("dimension")) != fact["dimension"]):
        return None
    anchor = fact["anchor"]
    route = f"{method}:horizontal:{anchor['x']}:{anchor['y']}:{anchor['z']}"
    continuation = choose_s4_interrupted_relocation(world, goal_state, failures)
    if continuation is not None:
        return continuation
    if (fact.get("retreated_to") and not (world.get("surface_access") or {}).get("in_water")
            and _dry_relocation_history(goal_state, fact["world_id"], fact["retreated_to"])):
        return None, "等待脱险后的新干地路线、上行阶梯或补给机会"
    if (fact.get("retreated_to") and _cell(world.get("position")) == fact["retreated_to"]):
        # 已验收返程后，从实际干燥落脚重新选矿区，避免再次从原井底开挖。
        route_args = _s4_landing_avoidance(
            {**step.arguments, "covered_escape": True, "connected_route": True, "search_surface_bank": False},
            fact, goal_state.get("action_history") or [],
        )
        verify = {**step.verify, "site": S4_HORIZONTAL_RELOCATION, "world_id": fact["world_id"],
                  "origin": fact["retreated_to"]}
        return replace(step, arguments=route_args, verify=verify), route + ":from_dry_checkpoint"

    access = world.get("surface_access") or {}
    exits = world.get("overworld_mining_exits") or {}
    origin = _cell(world.get("position"))
    if (origin == fact["position"] and exits.get("origin") == origin and _safe_footing(world)
            and world.get("on_fire") is not True and world.get("overworld_mining_hostiles") == []
            and access.get("sky_light") == 0 and access.get("covered_footing") is True):
        handoff = _retreat_target(goal_state.get("action_history") or [], world, origin)
        if handoff is not None:
            target, proof = handoff
            key = f"{route}:retreat:{target['x']}:{target['y']}:{target['z']}"
            if not failures(key):
                return StepSpec(
                    "沿已走过且重新确认有支撑的阶梯退回干燥检查点",
                    "goto", {**target, "dry_only": True, "exact_surface": True, "mining_return": True},
                    {"type": "position", "target": target, "radius": 1, "site": S4_HORIZONTAL_RETREAT,
                     "world_id": fact["world_id"], "origin": origin, "incident_action_id": fact["incident_action_id"],
                     "route_proof": proof},
                    retries=0, timeout_s=75, effect_class="replan",
                ), key
        if not fact["overhead"]:
            samples = exits.get("candidates") or []
            for direction, (dx, dz) in _CARDINAL.items():
                key = f"{route}:tunnel:{direction}:{anchor['x']}:{anchor['z']}"
                front = {"x": origin["x"] + dx, "y": origin["y"], "z": origin["z"] + dz}
                if direction in fact["tried_directions"] or failures(key) or not any(
                    isinstance(candidate, dict) and candidate.get("direction") == direction
                    and candidate.get("position") == front and candidate.get("loaded") is True
                    and candidate.get("feasible") is True and not candidate.get("up_step") for candidate in samples
                ):
                    continue
                return StepSpec(
                    "从确认能安全开挖的一侧开有顶短巷",
                    "strip_mine",
                    {"direction": direction, "shaft": False, "length": 8, "branches": 0,
                     "torchInterval": 0, "keep_roof": True, "covered_only": True},
                    {"type": "s4_ledge_bypass", "hazard": dict(fact["position"]), "site": S4_HORIZONTAL_HAZARD,
                     "world_id": fact["world_id"], "origin": origin, "incident_action_id": fact["incident_action_id"]},
                    retries=0, timeout_s=160, effect_class="non_replayable",
                ), key
    return step, route


def s4_hazard_step_matches_footing(verify: dict, world: dict) -> bool:
    return (verify.get("world_id") == world.get("world_id")
            and verify.get("origin") == _cell(world.get("position"))
            and _safe_footing(world) and world.get("overworld_mining_hostiles") == []
            and world.get("on_fire") is not True)


def verified_s4_hazard_retreat(action: dict, status: str, data: dict, current: dict) -> bool:
    target = (action.get("expected_condition") or {}).get("target")
    rule = action.get("expected_condition") or {}
    end = _fresh_terminal_observation(action, data)
    return bool(status == "succeeded" and action.get("receipt_confirmed") is True
                and action.get("tool") == "goto" and (action.get("arguments") or {}).get("dry_only") is True
                and rule.get("site") == S4_HORIZONTAL_RETREAT and target and target != rule.get("origin")
                and action.get("baseline_world_id") == rule.get("world_id") == current.get("world_id")
                and _cell(action.get("baseline_position")) == rule.get("origin")
                and end and end.get("world_id") == current.get("world_id")
                and _cell(end.get("position")) == target == _cell(current.get("position"))
                and _safe_footing(end) and _safe_footing(current))
