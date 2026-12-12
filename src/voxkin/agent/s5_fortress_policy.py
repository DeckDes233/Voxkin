from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from voxkin.agent.cognitive_recovery import FORTRESS_PASSAGE, safe_at_fortress
from voxkin.agent.goal_methods import S3_MINING_PICKAXES
from voxkin.agent.goals import inventory_count
from voxkin.agent.progress_monitor import nether_site
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.step_spec import StepSpec
from voxkin.agent.terrain_policy import failed_attempts, finite_number, finite_position, relocation_emergency


@dataclass(frozen=True)
class FortressSurveyProgress:
    history: Sequence[dict]
    failures: Mapping[str, Any]
    excavated_from: dict | None
    traversed_passages: Sequence[list]
    max_attempts_per_method: int


def plan_fortress_scout(
    step: StepSpec, world: dict, key: str, progress: FortressSurveyProgress,
) -> tuple[StepSpec, str]:
    # 局部失败次数属于已走到的区块；阶段总预算仍覆盖全部区块。
    pos = world["position"]
    key += f":chunk:{math.floor(pos['x'] / 16)}:{math.floor(pos['z'] / 16)}"
    return plan_fortress_portal_exit(step, world, key, progress)


def fortress_terrain_exhausted(world: dict, history: Sequence[dict]) -> bool:
    if not safe_at_fortress(world):
        return False
    scout = next((row for row in reversed(history) if row.get("tool") == "raid_fortress"), {})
    data = scout.get("result_data") or {}
    evidence = data.get("fortress_evidence") or {}
    route = evidence.get("route") or {}
    terminal = _fresh_terminal_observation(scout, data) or {}
    return (
        scout.get("receipt_confirmed") is True and scout.get("status") == "blocked"
        and route.get("terrain_exhausted") is True and not evidence.get("observed_blocks")
        and route.get("origin") == world.get("nether_footing")
        and nether_site(terminal) == nether_site(world)
        and type(terminal.get("revision")) is int and type(world.get("revision")) is int
        and terminal["revision"] <= world["revision"]
    )


def plan_fortress_portal_exit(
    step: StepSpec, state: dict, key: str, progress: FortressSurveyProgress,
) -> tuple[StepSpec, str]:
    position = state["position"]
    history = progress.history
    # 本区可步行地形已走遍，按实到过的位置向外开巷。每次开挖仍由桥接逐格检查。
    scout = next((a for a in reversed(history) if a.get("tool") == "raid_fortress"
                  and a.get("receipt_confirmed") and a.get("status") in {"failed", "blocked"}), {})
    evidence = (scout.get("result_data") or {}).get("fortress_evidence") or {}
    route = evidence.get("route") or {}
    origin = route.get("origin")
    scoped_key = str(scout.get("method_key") or "")
    observed_survey = finite_position(origin) and bool(step.arguments.get("surveyed"))
    x, y, z = (math.floor(position[a]) for a in "xyz")
    footing_y = state.get("nether_footing_y")
    if type(footing_y) is int and footing_y == y + 1 and footing_y - position["y"] <= 0.15:
        y = footing_y
    stay_high = step.arguments.get("min_survey_y")
    gallery = f"{key}:gallery:{x // 8}:{y // 4}:{z // 8}"
    if type(stay_high) is int:
        gallery += f":shelf:{stay_high}"
    excavated = progress.excavated_from
    if finite_position(excavated) and math.dist((x + 0.5, y, z + 0.5), tuple(excavated[a] for a in "xyz")) <= 2:
        sample_key = f"{gallery}:sample:{x}:{y}:{z}"
        if not any(a.get("method_key") == sample_key and a.get("receipt_confirmed")
                   and a.get("status") != "rejected_before_start" for a in history):
            return step, sample_key
    for descent in reversed(history):
        if (descent.get("tool") != "strip_mine" or not descent.get("receipt_confirmed")
                or (descent.get("result_data") or {}).get("reason") != "no_safe_stair"):
            continue
        before = descent.get("baseline_position")
        after = (descent.get("terminal_observation") or {}).get("position")
        departure_y = before["y"] if finite_position(before) else None
        rule = descent.get("expected_condition") or {}
        shaft = (descent.get("arguments") or {}).get("shaft")
        if (departure_y is None and str(descent.get("method_key") or "").endswith(":descend")
                and rule.get("type") == "max_height" and rule.get("dimension") == "the_nether"
                and type(rule.get("y")) is int and type(shaft) is int and 2 <= shaft <= 8):
            departure_y = rule["y"] + shaft
        if (departure_y is not None and finite_position(after)
                and 2 <= departure_y - y <= 8 and math.dist((x + 0.5, y, z + 0.5), tuple(after[a] for a in "xyz")) <= 3):
            recovery_key = f"{gallery}:restore_stairs:{x}:{y}:{z}"
            if (not failed_attempts(progress.failures, recovery_key) and not relocation_emergency(state)
                    and inventory_count(state.get("inventory") or {}, "cobblestone") >= 4):
                rise = math.ceil(departure_y - y)
                return (StepSpec("补上断开的落脚格，沿原坡回到下探前的高度", "strip_mine",
                                 {"rise": rise, "fill_gaps": True},
                                 {"type": "min_height", "y": y + rise, "dimension": "the_nether"},
                                 retries=1, timeout_s=110, effect_class="replan"), recovery_key)
        break
    lengths = None
    for action in reversed(history):
        if not action.get("receipt_confirmed") or action.get("status") == "rejected_before_start":
            continue
        terminal = action.get("terminal_observation") or {}
        if not state.get("session_id") or terminal.get("session_id") != state["session_id"]:
            continue
        data = action.get("result_data") or {}
        passages = data.get("nether_passages") or {}
        if (action.get("tool") == "strip_mine" and passages.get("origin") == {"x": x, "y": y, "z": z}
                and isinstance(passages.get("lengths"), dict)):
            lengths = passages["lengths"]
            break
        # 角色从当前格启程并实际改动地形后，需要重新测这格。原地失败的步行和观察保留证据。
        start = action.get("baseline_position")
        if (action.get("tool") in {"strip_mine", "safe_descend", "raid_fortress"}
                and finite_position(start) and tuple(math.floor(start[a]) for a in "xyz") == (x, y, z)
                and action.get("status") == "succeeded"):
            break
    revisiting = observed_survey and failed_attempts(progress.failures, gallery) >= 2
    local_origins = [
        (((a.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}).get("origin")
        for a in history if a.get("tool") == "raid_fortress" and a.get("status") == "blocked" and a.get("receipt_confirmed")
    ][-12:]
    nearby_heights = [p["y"] for p in local_origins if finite_position(p)
                      and math.hypot(x - p["x"], z - p["z"]) <= 24]
    same_level = observed_survey and sum(abs(y - h) < 4 for h in nearby_heights) >= 4
    no_lower_bank = sum(
        1 for a in history[-32:] if a.get("tool") in {"safe_descend", "strip_mine"} and a.get("receipt_confirmed")
        and (a.get("result_data") or {}).get("reason") == "no_exit_bank"
        and finite_position(p := (a.get("terminal_observation") or {}).get("position"))
        and abs(y - p["y"]) <= 1 and math.hypot(x - p["x"], z - p["z"]) <= 8
    ) >= 2
    if (observed_survey and y <= 64 and route.get("attempted_waypoints") == 0
            and not evidence.get("observed_blocks") and not relocation_emergency(state)
            and state.get("nether_mining_hostiles") == []):
        no_exit = [p for p in local_origins if finite_position(p)
                   and abs(p["y"] - y) <= 0.15 and math.hypot(x + 0.5 - p["x"], z + 0.5 - p["z"]) <= 2]
        escape_key = f"{gallery}:column_exit:{x}:{y}:{z}"
        if len(no_exit) >= 2 and not failed_attempts(progress.failures, escape_key):
            return (StepSpec("底层已反复确认无路，沿已观察竖井回到上层", "goto",
                             {"x": x, "y": y + 32, "z": z, "nether_column": True},
                             {"type": "min_height", "y": y + 4, "dimension": "the_nether"},
                             retries=1, timeout_s=75, effect_class="replan"), escape_key)
    branch_key = f"{gallery}:branch"
    if (observed_survey and step.arguments.get("allow_branch_change")
            and not any(a.get("method_key") == branch_key and a.get("receipt_confirmed")
                        and a.get("status") != "rejected_before_start" for a in history)):
        return step, branch_key
    short_passages_only = lengths is not None and not any(type(n) is int and n >= 4 for n in lengths.values())
    resurvey_key = f"{gallery}:resurvey:{x}:{y}:{z}"
    if observed_survey and short_passages_only and not any(
        a.get("method_key") == resurvey_key and a.get("status") != "rejected_before_start" for a in history
    ) and (not lengths or any(
        a.get("tool") == "strip_mine" and a.get("receipt_confirmed")
        and (a.get("terminal_observation") or {}).get("session_id") == state.get("session_id")
        and str(a.get("method_key") or "").startswith(f"{key}:passage:{x}:{y}:{z}:")
        for a in history
    )):
        return replace(step, arguments={**step.arguments, "allow_branch_change": True}), resurvey_key
    wide_ledge_key = f"{gallery}:widen:{x}:{y}:{z}"
    if (observed_survey and route.get("attempted_waypoints") == 0 and state.get("nether_mining_hostiles") == []
            and inventory_count(state.get("inventory") or {}, "cobblestone") >= 4
            and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)
            and not relocation_emergency(state) and not failed_attempts(progress.failures, wide_ledge_key)):
        for action in reversed(history[-32:]):
            terminal = (action.get("terminal_observation") or {}).get("position")
            if (action.get("tool") == "strip_mine" and action.get("receipt_confirmed")
                    and (action.get("result_data") or {}).get("reason") == "no_safe_ascent"
                    and finite_position(terminal)
                    and math.dist((x + 0.5, y, z + 0.5), tuple(terminal[a] for a in "xyz")) <= 2):
                return (StepSpec("先加宽可见岩台，再沿干地开两级台阶", "strip_mine", {"rise": 2, "fill_gaps": True},
                                 {"type": "min_height", "y": y + 2, "dimension": "the_nether"},
                                 retries=1, timeout_s=110, effect_class="replan"), wide_ledge_key)
    stationary = (scoped_key.startswith(key + ":") and (scoped_key.endswith(":follow_cells") or ":gallery:" in scoped_key)
                  and not route.get("visited") and finite_position(origin))
    if ((revisiting or stationary or same_level or no_lower_bank)
            and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)
            and not relocation_emergency(state)):
        if not (revisiting or same_level or no_lower_bank) and math.dist((x, y, z), tuple(origin[a] for a in "xyz")) >= 4:
            return step, gallery
        ascent_key = f"{gallery}:ascend"
        if state.get("nether_mining_hostiles") == [] and any(
            a.get("method_key") == ascent_key and a.get("receipt_confirmed")
            and (a.get("result_data") or {}).get("reason") == "nearby_hostiles" for a in history
        ):
            ascent_key += ":threat_cleared"
        ascent_ceiling = 90 if no_lower_bank or step.arguments.get("allow_branch_change") else 72
        if ((same_level or no_lower_bank) and y < ascent_ceiling
                and not any(abs(y + 6 - h) < 3 for h in nearby_heights)
                and not failed_attempts(progress.failures, ascent_key)):
            return (StepSpec("当前高度已反复侦察，开安全上行台阶到未走过的岩层", "strip_mine", {"rise": 6},
                             {"type": "min_height", "y": y + 6, "dimension": "the_nether"},
                             retries=1, timeout_s=140, effect_class="replan"), ascent_key)
        descent_key = f"{gallery}:descend"
        shelf = next((a.get("result_data") or {} for a in reversed(history)
                      if a.get("method_key") == descent_key and a.get("receipt_confirmed")
                      and (a.get("result_data") or {}).get("reason") == "no_safe_stair"), {})
        column_key = f"{gallery}:column:{x}:{z}"
        if (y >= 54 and stay_high is None and not no_lower_bank and len(shelf.get("candidates") or []) == 4
                and all(c.get("reason") == "unsupported" for c in shelf["candidates"])
                and not failed_attempts(progress.failures, column_key)
                and any(inventory_count(state.get("inventory") or {}, item) >= 8 for item in
                        ("cobblestone", "dirt", "stone", "deepslate", "netherrack", "cobbled_deepslate"))):
            return (StepSpec("核对玄武岩台地下方落脚点，逐层垫方块下降", "safe_descend",
                             {"targetY": y - 8, "maxLayers": 8, "fill": True, "detour": False, "require_exit_bank": True},
                             {"type": "max_height", "y": y - 8, "dimension": "the_nether"},
                             retries=1, timeout_s=130, effect_class="replan"), column_key)
        if ((revisiting or same_level) and stay_high is None and not no_lower_bank
                and y >= 54 and not any(abs(y - 6 - h) < 3 for h in nearby_heights)
                and not failed_attempts(progress.failures, descent_key)):
            return (StepSpec("从反复走过的高台开六级安全台阶，换一层侦察要塞", "strip_mine",
                             {"shaft": 6, "length": 1, "branches": 0, "torchInterval": 0, "require_exit_bank": True},
                             {"type": "max_height", "y": y - 6, "dimension": "the_nether"},
                             retries=1, timeout_s=140, effect_class="replan"), descent_key)
        surveyed = [p for p in step.arguments.get("surveyed", []) if isinstance(p, dict)
                    and finite_number(p.get("x")) and finite_number(p.get("z"))]
        occupied_cells = set()
        for action in history[-48:]:
            if action.get("tool") not in {"raid_fortress", "strip_mine"} or not action.get("receipt_confirmed"):
                continue
            terminal = action.get("terminal_observation") or {}
            ground = terminal.get("position")
            if (str(terminal.get("dimension")).removeprefix("minecraft:") == "the_nether"
                    and finite_position(ground) and abs(ground["y"] - y) <= 0.15):
                occupied_cells.add((math.floor(ground["x"]), math.floor(ground["z"])))
        structures = [entry["position"] for entry in (evidence.get("observed_blocks") or [])
                      if isinstance(entry, dict) and finite_position(entry.get("position"))]
        toward = min(structures, key=lambda p: math.hypot(x - p["x"], z - p["z"]), default=None)
        directions = [("east", 1, 0), ("south", 0, 1), ("west", -1, 0), ("north", 0, -1)]
        length = 24 if revisiting else 12
        def frontier_score(direction):
            _, dx, dz = direction
            end_x, end_z = x + length * dx, z + length * dz
            if toward:
                return -math.hypot(end_x - toward["x"], end_z - toward["z"])
            distances = [math.hypot(end_x - p["x"], end_z - p["z"]) for p in surveyed]
            return min(distances) + distances[0] if distances else 0
        directions.sort(key=frontier_score, reverse=True)
        for heading, dx, dz in directions:
            dig_key = f"{key}:passage:{x}:{y}:{z}:{heading}"
            if failed_attempts(progress.failures, dig_key):
                continue
            span = length
            if lengths is not None:
                safe = lengths.get(heading, 0)
                if type(safe) is not int or not 1 <= safe <= 4:
                    continue
                if safe < 4:
                    span = safe
            if span < 4 and (x + span * dx, z + span * dz) in occupied_cells:
                continue
            start, stop = sorted([[x, y, z], [x + span * dx, y, z + span * dz]])
            if any(isinstance(leg, list) and len(leg) == 2 and all(isinstance(p, list) and len(p) == 3 for p in leg)
                   and all(leg[0][a] <= start[a] <= stop[a] <= leg[1][a] for a in range(3))
                   for leg in progress.traversed_passages):
                continue
            target = {"x": x + span * dx + 0.5, "y": y, "z": z + span * dz + 0.5}
            return (StepSpec("沿有支撑的下界岩层开巷，到新位置侦察要塞", "strip_mine",
                             {"direction": heading, "length": span, "branches": 0, "torchInterval": 0},
                             {"type": "position", "target": target, "radius": 0.45 if span < 4 else 2,
                              "dimension": "the_nether", "site": FORTRESS_PASSAGE},
                             retries=1, timeout_s=140, effect_class="replan"), dig_key)
    if not observed_survey and not failed_attempts(progress.failures, key):
        return step, key
    for action in reversed(history):
        if action.get("method_key") != key or action.get("status") not in {"failed", "blocked"}:
            continue
        route = ((action.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
        origin = route.get("origin")
        if route.get("attempted_waypoints") != 0 or not finite_position(origin):
            break
        position = state["position"]
        y = math.floor(position["y"])
        if abs(y - origin["y"]) >= 4:
            return step, f"{key}:layer:{y // 4}"
        bank = state.get("nether_portal_bank")
        if (bank in {"north", "south", "west", "east"} and not relocation_emergency(state)
                and any(inventory_count(state.get("inventory") or {}, p) for p in S3_MINING_PICKAXES)):
            return (StepSpec("从下界门旁的实心岩坡分段上行", "strip_mine", {"rise": 4, "direction": bank},
                             {"type": "min_height", "y": y + 4}, retries=1, timeout_s=150, effect_class="replan"),
                    f"{key}:bank:{bank}:{y}")
        break
    if observed_survey and (lengths is not None or failed_attempts(progress.failures, gallery) >= progress.max_attempts_per_method):
        # 穷尽当前落脚点后，沿已走过的下界干地回到另一个路口，再从那里向外找。
        tried = {a.get("method_key") for a in history if a.get("status") != "rejected_before_start"}
        candidates = []
        for entry in reversed(history):
            if entry.get("tool") != "raid_fortress" or not entry.get("receipt_confirmed"):
                continue
            route = ((entry.get("result_data") or {}).get("fortress_evidence") or {}).get("route") or {}
            if str(route.get("dimension")).removeprefix("minecraft:") != "the_nether":
                continue
            for p in route.get("visited") or []:
                if finite_position(p) and abs(y - p["y"]) <= 4 and (stay_high is None or p["y"] >= stay_high):
                    distance = math.hypot(x - p["x"], z - p["z"])
                    if 8 <= distance <= 24:
                        candidates.append((abs(distance - 14), p))
        for _, p in sorted(candidates, key=lambda candidate: candidate[0]):
            target = {a: math.floor(p[a]) for a in "xyz"}
            move_key = f"{gallery}:regroup:{target['x']}:{target['y']}:{target['z']}"
            if move_key not in tried:
                return (StepSpec("沿实走过的安全路线回到另一个下界路口", "goto", {**target, "nether_safe": True},
                                 {"type": "position", "target": target, "radius": 2, "dimension": "the_nether"},
                                 timeout_s=90, effect_class="replan"), move_key)
    if observed_survey:
        return step, gallery
    return step, key
