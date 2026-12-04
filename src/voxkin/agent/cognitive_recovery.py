from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field

from voxkin.agent.goal_methods import S3_OVERWORLD_WOOD_LOGS, _danger_now, _s3_food_count, normalize_s5_portal_transition
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.late_game_methods import s5_supply_ascent_detour
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, _position, failure_reason
from voxkin.agent.runner import StepSpec
from voxkin.agent.strategy_choices import safe_to_deliberate


EXPERIENCE_VERSION = 2
EXPERIENCE_TTL_S = 7 * 86400
FOLLOWUP_TTL_S = 420
_SEARCH = {"mine_collect", "explore_mining_site", "goto", "collect_flint", "hunt_material", "hunt_animal"}
_SAFETY = {"eat", "eat_if_hungry", "sleep_safe", "swim_out", "make_shelter", "leave_shelter"}
_FORTRESS_MOVES = {"approach_spawner", "survey_corridor", "survey_side_passage", "regroup_waypoint"}
_COLLECT = {"collect_blocks", "mine_collect", "hunt_material", "collect_flint", "collect_blaze_rods", "hunt_enderman"}
FORTRESS_PASSAGE = "s5_fortress_passage"
FORTRESS_RECOVERY_SURVEY = "fortress_recovery_survey"
FORTRESS_SAFETY_WAIT_REASON = "等待要塞附近的更新安全观察"
COGNITIVE_OBSERVATION = "cognitive_observation"

_FAILURE_CLASSES = {
    "REPEATED_SEQUENCE": "NAV_LIVELOCK",
    "RETRY_EXHAUSTED": "REPEATED_ACTION_FAILURE",
    "REPEATED_FAILURE": "REPEATED_ACTION_FAILURE",
    "RECOVERY_FAILED": "REPEATED_ACTION_FAILURE",
    "STAGNATION": "STAGE_STAGNATION",
    "path_unreachable": "PATH_UNREACHABLE",
    "unreachable": "PATH_UNREACHABLE",
    "surface_route_stalled": "PATH_UNREACHABLE",
    "no_dry_retreat": "PATH_UNREACHABLE",
    "no_safe_ascent": "PATH_UNREACHABLE",
    "inventory_full": "INVENTORY_BLOCKED",
    "missing_tool": "TOOL_UNAVAILABLE",
    "tool_unavailable": "TOOL_UNAVAILABLE",
    "nearby_hostiles": "DANGEROUS_ENVIRONMENT",
    "hazard": "DANGEROUS_ENVIRONMENT",
    "low_health": "DANGEROUS_ENVIRONMENT",
    "resource_not_found": "RESOURCE_SHORTAGE",
}
_CANONICAL_FAILURES = frozenset(_FAILURE_CLASSES.values()) | {"NO_VALID_RECOVERY"}


def _key(parts: list) -> str:
    raw = json.dumps(parts, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _site(world: dict) -> tuple | None:
    pos = world.get("position") or {}
    if not isinstance(pos, dict) or any(type(pos.get(a)) not in (int, float) or not math.isfinite(pos[a]) for a in "xyz"):
        return None
    return tuple(math.floor(pos[a] / 16) for a in "xyz")


def _resource(args: dict) -> str:
    return str(args.get("block") or args.get("item") or "")


def _fortress_action(tool: str, condition: dict) -> bool:
    return (tool in {"raid_fortress", "collect_blaze_rods"}
            or (tool == "strip_mine" and condition.get("site") == FORTRESS_PASSAGE
                and condition.get("type") == "position" and condition.get("dimension") == "the_nether"))


def _goal_resource(tool: str, args: dict, condition: dict) -> str | None:
    if _fortress_action(tool, condition):
        return "blaze_rod"
    block = args.get("block")
    if (condition.get("type") == "s3_wood_relocation"
            or (tool == "mine_collect" and (block == "wood_log"
                or (args.get("surface_wood") and block in S3_OVERWORLD_WOOD_LOGS)))):
        return "wood_log"
    items = condition.get("items")
    if tool in _COLLECT and condition.get("type") == "inventory" and isinstance(items, dict) and len(items) == 1:
        return next(iter(items))
    return None


def _cell(p):
    if isinstance(p, dict) and all(type(p.get(a)) is int for a in "xyz"):
        return tuple(p[a] for a in "xyz")
    return None


def _on_observed_foot(world: dict) -> bool:
    foot = _cell(world.get("nether_footing"))
    if foot is None or not _site(world):
        return False
    pos = world["position"]
    return foot[0] == math.floor(pos["x"]) and foot[2] == math.floor(pos["z"]) and abs(foot[1] - pos["y"]) < 1


def safe_at_fortress(world: dict) -> bool:
    return _fortress_readiness(world) == "ready"


def _fortress_readiness(world: dict) -> str:
    ex = world.get("executor") or {}
    healthy = (world.get("ready") is True and world.get("alive") is True
                and str(world.get("dimension")).removeprefix("minecraft:") == "the_nether"
                and ex.get("safety_active") is False and not ex.get("safety_handoff_pending") and not ex.get("active_action_id")
                and not _danger_now(world) and not world.get("on_fire") and world.get("nether_mining_hostiles") == []
                and type(world.get("health")) in (float, int) and 16 <= world["health"] <= 20
                and type(world.get("food")) in (float, int) and 14 <= world["food"] <= 20)
    if not healthy:
        return "unsafe_state"
    return "ready" if _on_observed_foot(world) else "awaiting_footing"


def record_fortress_routes(ledger, pending, data):
    fresh = _fresh_terminal_observation(pending, data)
    routes = data.get("fortress_recovery")
    if (pending.get("tool") != "raid_fortress" or pending.get("receipt_confirmed") is not True
            or not fresh or type(fresh.get("revision")) is not int):
        return
    last = ledger.get("s5_last_scout") or {}
    if last.get("session") == fresh["session_id"] and last.get("revision", -1) >= fresh["revision"]:
        return
    ledger.pop("s5_cognitive_survey", None)
    origin = _cell(routes.get("origin")) if isinstance(routes, dict) else None
    position = fresh.get("position") or {}
    foot = _cell(fresh.get("nether_footing"))
    scout_position = dict(zip("xyz", foot)) if foot else (
        {axis: math.floor(position[axis]) for axis in "xyz"} if _position(position) else None)
    blaze = data.get("blaze_evidence")
    visible_blaze = bool(blaze) if isinstance(blaze, list) else None
    # 普通要塞侦察用单个位置对象回报近处烈焰人。
    if (isinstance(blaze, dict) and _position(blaze.get("position")) and _on_observed_foot(fresh)
            and (origin is None or origin == foot)
            and dimension_id(blaze.get("dimension")) == dimension_id(fresh.get("dimension")) == "minecraft:the_nether"):
        visible_blaze = True
    exposed = routes.get("exposed") if isinstance(routes, dict) else None
    ledger["s5_last_scout"] = {"action_id": pending["action_id"], "session": fresh["session_id"], "revision": fresh["revision"],
        "visible_blaze": visible_blaze, "surveyed": isinstance(routes, dict),
        "exposed": exposed if type(exposed) is bool else None,
        "position": scout_position,
        "measured_targets": len(routes["targets"]) if isinstance(routes, dict) and isinstance(routes.get("targets"), list) else None}
    footing = _cell(fresh.get("nether_footing"))
    # 扫描本身已实测起点和目标。终态帧恰好离地时仅保存证据，直到同一起点出现实踩观察才可生成候选。
    if (pending.get("status") == "succeeded" and origin and isinstance(routes.get("targets"), list)
            and not routes.get("exposed") and not data.get("blaze_evidence")
            and _fortress_readiness(fresh) in {"ready", "awaiting_footing"} and _site(fresh)
            and (footing is None or footing == origin)
            and origin[0] == math.floor(position["x"]) and origin[2] == math.floor(position["z"])
            and abs(origin[1] - position["y"]) < 1):
        ledger["s5_cognitive_survey"] = {"action_id": pending["action_id"], "session": fresh["session_id"],
                                         "revision": fresh["revision"], "recorded": time.time(), "origin": routes["origin"],
                                         "spawner": routes.get("spawner"), "targets": (routes.get("targets") or [])[:9]}


def _current_fortress_survey(world: dict, ledger: dict) -> dict | None:
    survey = ledger.get("s5_cognitive_survey") or {}
    if (_cell(survey.get("origin")) is None or _cell(survey["origin"]) != _cell(world.get("nether_footing"))
            or survey.get("session") != world.get("session_id")
            or not 0 <= time.time() - survey.get("recorded", 0) < 90
            or type(survey.get("revision")) is not int or type(world.get("revision")) is not int
            or world["revision"] < survey["revision"]):
        return None
    return survey


def fortress_survey_site(world: dict) -> list | None:
    if not world.get("session_id") or type(world.get("revision")) is not int or not safe_at_fortress(world):
        return None
    return [world["session_id"], *_cell(world["nether_footing"])]


def next_fortress_recovery_survey(world: dict, ledger: dict) -> StepSpec | None:
    site = fortress_survey_site(world)
    if (site is None or site in ledger.get("s5_recovery_survey_sites", [])
            or _current_fortress_survey(world, ledger)):
        return None
    return StepSpec("原地观察要塞掩体和可达走廊", "raid_fortress", {"recovery_survey_only": True},
                    {"type": FORTRESS_RECOVERY_SURVEY, "origin": dict(world["nether_footing"])},
                    timeout_s=8, effect_class="replan")


def unspent_fortress_recovery(world: dict, ledger: dict) -> bool:
    checkpoint = ledger.get("cognitive_checkpoint") or {}
    facts = checkpoint.get("facts") or {}
    monitor = ledger.get("autonomy") or {}
    # 旧版在缺少同会话路况时已经记了一次升级。原故障尚未选择或执行恢复动作。
    return (ledger.get("stage") == "S5" and bool(fortress_survey_site(world))
            and monitor.get("escalations", 0) > 0 and monitor.get("incident_open") is True
            and facts.get("fortress_recovery_status") == "no_current_survey"
            and facts.get("interrupt") == ledger.get("cognitive_signal")
            and facts.get("stage") == "S5" and str(facts.get("dimension")).removeprefix("minecraft:") == "the_nether"
            and _cell(facts.get("position")) == _cell(world.get("nether_footing"))
            and checkpoint.get("original_goal") == ledger.get("goal_id")
            and not checkpoint.get("candidate") and bool(checkpoint.get("event"))
            and checkpoint["event"] not in ledger.get("cognitive_handled", []))


def fortress_recovery_survey_verified(condition: dict, pending: dict, data: dict) -> bool:
    observed = _fresh_terminal_observation(pending, data) or {}
    routes = data.get("fortress_recovery")
    origin = _cell(condition.get("origin"))
    return (pending.get("receipt_confirmed") is True and isinstance(routes, dict)
            and origin is not None and _cell(routes.get("origin")) == origin
            and _cell(observed.get("nether_footing")) == origin and safe_at_fortress(observed)
            and not routes.get("exposed") and isinstance(routes.get("targets"), list))


def _fortress_options(world, ledger, step):
    if not _fortress_action(step.tool, step.verify):
        return {}, {"fortress_recovery_status": "unrelated_action"}
    readiness = _fortress_readiness(world)
    if readiness != "ready":
        return {}, {"fortress_recovery_status": readiness}
    survey = _current_fortress_survey(world, ledger)
    start = _cell(world["nether_footing"])
    if survey is None:
        return {}, {"fortress_recovery_status": "no_current_survey", "observed_footing": start}
    candidates = {p: row.get("fortress_floor") is True for row in survey["targets"] if isinstance(row, dict)
                  and (p := _cell(row.get("position"))) and math.dist(start, p) <= 12
                  and math.hypot(start[0] - p[0], start[2] - p[2]) >= 2}
    options = {}
    def offer(name, label, p):
        if p is None:
            return
        dest = dict(zip("xyz", p))
        options[name] = StepSpec(label, "goto", {**dest, "nether_safe": True, "nether_toward": True, "nether_retreat": True,
                                                "nether_route_target": True},
                                 {"type": "cognitive_fortress_move", "target": dest}, timeout_s=30, effect_class="replan")
        for nearby in [c for c in candidates if math.dist(c, p) < 2]:
            del candidates[nearby]
    spawner = _cell(survey.get("spawner"))
    if spawner:
        closer = [p for p in candidates if math.dist(spawner, p) <= math.dist(spawner, start) - 2]
        offer("approach_spawner", "沿已观察的遮挡走廊靠近刷怪笼", min(closer, key=lambda p: math.dist(spawner, p), default=None))
    visited = {_cell(p) for p in ledger.get("s5_fortress_footsteps", [])}
    floors = [p for p in candidates if candidates[p] and p not in visited]
    offer("survey_corridor", "换到实测可达的另一段要塞砖走廊", max(floors, key=lambda p: math.dist(start, p), default=None))
    checkpoint = ledger.get("s5_portal_checkpoint") or {}
    transition = normalize_s5_portal_transition(checkpoint.get("transition"))
    if transition and (checkpoint.get("receipt") or {}).get("action_id"):
        anchor = next(_cell(v["position"]) for v in transition.values() if v["dimension"] == "minecraft:the_nether")
        retreat = [p for p in candidates if math.dist(anchor, p) <= math.dist(anchor, start) - 1]
        offer("regroup_waypoint", "先沿遮挡干地向已实测的返程门方向换位", min(retreat, key=lambda p: math.dist(anchor, p), default=None))
    if set(options) == {"survey_corridor"}:
        main = _cell(options["survey_corridor"].verify["target"])
        opposite = [p for p, floor in candidates.items() if floor and p not in visited
                    and (p[0]-start[0])*(main[0]-start[0]) + (p[2]-start[2])*(main[2]-start[2]) <= 0]
        offer("survey_side_passage", "走另一方向的已观察要塞侧廊", max(opposite, key=lambda p: math.dist(start, p), default=None))
    inventory = world.get("inventory") or {}
    if (spawner and math.dist([world["position"][a] for a in "xyz"], [v + .5 for v in spawner]) < 16
            and (world.get("off_hand") == "shield" or inventory.get("shield"))
            and any(inventory.get(f"{mat}_sword") for mat in ("iron", "diamond", "netherite"))):
        wanted = int(inventory.get("blaze_rod", 0)) + 1
        options["camp_spawner"] = StepSpec("留在已启动刷怪笼旁的掩护，等一轮并确认捡到一根棒", "collect_blaze_rods",
                                           {"count": wanted, "radius": 16, "camp_spawner": dict(zip("xyz", spawner)), "timeout_s": 45},
                                           {"type": "inventory", "items": {"blaze_rod": wanted}}, timeout_s=55, effect_class="replan")
    return options, {"fortress_recovery_status": "routes_observed" if options else "no_safe_route",
                     "survey_receipt": survey.get("action_id"), "survey_revision": survey["revision"], "spawner": spawner,
                     "route_targets": {name: s.verify["target"] for name, s in options.items() if "target" in s.verify}}


def fortress_move_verified(pending, data):
    obs = _fresh_terminal_observation(pending, data) or {}
    foot = _cell(obs.get("nether_footing"))
    start = pending.get("baseline_position") or {}
    target = _cell((pending.get("expected_condition") or {}).get("target"))
    if (pending.get("receipt_confirmed") is not True or not target or not foot or not _site({"position": start})
            or not _on_observed_foot(obs) or obs.get("alive") is not True or str(obs.get("dimension")).removeprefix("minecraft:") != "the_nether"):
        return False
    origin = tuple(math.floor(start[a]) for a in "xyz")
    return math.dist(foot, target) <= 1.5 and math.hypot(foot[0] - origin[0], foot[2] - origin[2]) >= 2


def _context(stage, world, tool, resource, reason) -> str:
    # 库中的候选只包含技能 ID。世界身份缺失时将匹配范围收窄到当前桥接 session。
    return _key([stage, world.get("world_id") or world.get("session_id"), world.get("dimension"),
                 tool, resource, reason, world.get("is_day"), (world.get("surface_access") or {}).get("connected_land")])


def terminal_failure(stage: str, row: dict) -> dict | None:
    condition = row.get("expected_condition") or {}
    if (row.get("tool") not in _SEARCH | _COLLECT | {"strip_mine", "raid_fortress"} or not row.get("action_id")
            or row.get("status") not in {"failed", "blocked", "partial"}
            or condition.get("type") in {COGNITIVE_OBSERVATION, FORTRESS_RECOVERY_SURVEY}):
        return None
    data = row.get("result_data") or {}
    end = _fresh_terminal_observation(row, data)
    if (not end or row.get("receipt_confirmed") is not True or end.get("alive") is not True or not _site(end)
            or (data.get("admission") or {}).get("started") is False):
        return None
    reason = failure_reason(row)
    if not reason:
        return None
    args = row.get("arguments") or {}
    resource = _goal_resource(row["tool"], args, row.get("expected_condition") or {}) or _resource(args)
    context = _context(stage, end, row["tool"], resource, reason)
    return {"context": context, "stage": stage, "reason": reason, "tool": row["tool"], "resource": resource,
            "action_id": row["action_id"], "method_key": row.get("method_key"), "session_id": end["session_id"],
            "revision": end["revision"], "site": list(_site(end)), "dimension": end.get("dimension"),
            "observed_at": time.time()}


@dataclass
class Interrupt:
    context: str
    fault: str
    event: str
    facts: dict
    options: dict[str, StepSpec]
    inventory: dict = field(repr=False)
    goal_resource: str | None = field(default=None, repr=False)

    @property
    def key(self):
        return f"L2:{self.fault}:{self.event}"


def _fault_class(signal: str, receipt_reason: str | None) -> str:
    for reason in (signal, receipt_reason):
        if reason in _CANONICAL_FAILURES:
            return reason
        if (mapped := _FAILURE_CLASSES.get(reason)) and mapped != "REPEATED_ACTION_FAILURE":
            return mapped
    return _FAILURE_CLASSES.get(signal, "REPEATED_ACTION_FAILURE")


def _make_site_relocation(pos: dict) -> StepSpec:
    return StepSpec("沿连通干地离开反复失败的位置", "explore_mining_site",
                    {"min_distance": 16, "connected_route": True, "avoid_positions": [pos]},
                    {"type": "cognitive_relocation", "min_distance": 16}, timeout_s=120, effect_class="replan")


def build_interrupt_context(stage: str, world: dict, ledger: dict, *, method_key: str, reason: str, resource: str,
                            matching: list[dict], tried_route: bool, route_facts: dict) -> dict:
    pos = {axis: math.floor(world["position"][axis]) for axis in "xyz"}
    inventory = world.get("inventory") or {}
    resources = {name: inventory[name] for name in sorted(inventory)
                 if name == resource or name.endswith(("_pickaxe", "_sword")) or name in {"bread", "cobblestone", "shield"}}
    monitor = ledger.get("autonomy") or {}
    surface = world.get("surface_access") or {}
    access = {key: surface.get(key) for key in ("connected_land", "dry_footing", "covered_footing", "in_water", "sky_light")}
    exit_point = surface.get("exit")
    if _position(exit_point):
        access["exit"] = {axis: exit_point[axis] for axis in "xyz"}
    observations = {"surface_access": access, "nether_footing": _cell(world.get("nether_footing")),
                    "inventory_free_slots": world.get("inventory_free_slots"),
                    "on_fire": world.get("on_fire"), "safety_active": (world.get("executor") or {}).get("safety_active"),
                    "receipt_reasons": [row["reason"] for row in matching[-4:]]}
    resume = route_facts.get("fortress_recovery_status")
    unknowns = []
    if resume in {"no_current_survey", "awaiting_footing"}:
        unknowns.append("accessible_covered_fortress_routes")
    if not access.get("connected_land") and world.get("dimension") in {"overworld", "minecraft:overworld"}:
        unknowns.append("connected_dry_surface_route")
    if resource and resume != "routes_observed":
        unknowns.append("new_resource_source")
    last = matching[-1] if matching else {}
    facts = {"layer": "L2", "interrupt": reason, "stage": stage, "original_goal": ledger.get("goal_id"),
             "method": method_key, "position": pos, "session_id": world["session_id"], "revision": world["revision"],
             "dimension": world.get("dimension"), "failed_actions": [row["action_id"] for row in matching[-4:]],
             "failed_methods": [row["method_key"] for row in matching[-4:]], "resources": resources, "resource": resource,
             "health": world.get("health"), "food": world.get("food"), "local_recoveries": monitor.get("local_recoveries", 0),
             "observations": observations, "inferences": {"fault_class": _fault_class(reason, last.get("reason")),
                                                          "connected_route_failed_here": tried_route}, "unknowns": unknowns}
    if monitor:
        facts.update(recent_routes=monitor.get("recent_routes", [])[-4:], failed_tool=monitor.get("failed_tool"),
                     failed_action_id=monitor.get("failed_action_id"), objective=monitor.get("objective"),
                     ineffective_actions=monitor.get("ineffective_actions"))
    return {**facts, **route_facts}


def diagnosis_ready(world: dict, ledger: dict) -> bool:
    if not _site(world) or world.get("ready") is not True or world.get("alive") is not True or world.get("on_fire"):
        return False
    ex = world.get("executor") or {}
    if (ex.get("safety_active") is not False or ex.get("safety_handoff_pending") or ex.get("active_action_id")
            or _danger_now(world)):
        return False
    dimension = str(world.get("dimension")).removeprefix("minecraft:")
    if dimension == "the_nether":
        last = ledger.get("s5_last_scout") or {}
        known_exposure = (last.get("session") == world.get("session_id")
                          and _cell(last.get("position")) == _cell(world.get("nether_footing"))
                          and (last.get("exposed") is True or last.get("visible_blaze") is True))
        return safe_at_fortress(world) and not known_exposure
    surface = world.get("surface_access") or {}
    occupied = world.get("overworld_mining_hostiles")
    health, food = world.get("health"), world.get("food")
    return (dimension == "overworld" and type(health) in (int, float) and 10 < health <= 20
            and type(food) in (int, float) and 8 < food <= 20 and not occupied
            and surface.get("in_water") is not True
            and (surface.get("dry_footing") is True or surface.get("connected_land") is True
                 or surface.get("covered_footing") is True and occupied == []))


def fortress_safety_wait_ready(world: dict, ledger: dict) -> bool:
    waiting = ledger.get("s5_fortress_safety_wait")
    if not waiting:
        return True
    session, revision = world.get("session_id"), world.get("revision")
    return (bool(session) and type(revision) is int
            and (session != waiting["session_id"] or revision > waiting["revision"])
            and diagnosis_ready(world, ledger))


def recovery_diagnoses(plan: Interrupt, world: dict, ledger: dict) -> dict[str, StepSpec]:
    if not diagnosis_ready(world, ledger):
        return {}
    options = {
        "observe_here": StepSpec("原地补查脚位、背包和警戒区", "observe", {"radius": 12}, {"type": COGNITIVE_OBSERVATION},
                                 timeout_s=5, effect_class="replan"),
    }
    if plan.facts.get("fortress_recovery_status") == "no_current_survey":
        survey = next_fortress_recovery_survey(world, ledger)
        if survey:
            options["survey_routes"] = survey
    if (safe_to_deliberate(world) and "change_site" not in plan.options
            and plan.facts["inferences"]["fault_class"] in {"PATH_UNREACHABLE", "NAV_LIVELOCK", "RESOURCE_SHORTAGE"}
            and not plan.facts["inferences"]["connected_route_failed_here"]):
        options["replan_region"] = _make_site_relocation(plan.facts["position"])
    return options


def interrupt_suppression(world: dict, step: StepSpec) -> str | None:
    if step.verify.get("type") == "autonomy_relocation":
        return "local_recovery_priority"
    if step.tool in _SAFETY:
        return "local_safety_priority"
    if not _site(world) or not world.get("session_id") or type(world.get("revision")) is not int:
        return "incomplete_observation"
    return None


def interrupt_plan(stage: str, world: dict, ledger: dict, step: StepSpec, method_key: str) -> Interrupt | None:
    signal = ledger.get("cognitive_signal")
    failures = ledger.get("cognitive_failures") or []
    if (not signal and len(failures) < 2) or interrupt_suppression(world, step):
        return None
    site = _site(world)
    fortress = stage == "S5" and str(world.get("dimension")).removeprefix("minecraft:") == "the_nether"
    if fortress and not signal:
        return None
    goal_resource = _goal_resource(step.tool, step.arguments, step.verify)
    resource = goal_resource or _resource(step.arguments)
    seeking_rods = fortress and _fortress_action(step.tool, step.verify)
    matching = [f for f in failures if f.get("observed_at", 0) + EXPERIENCE_TTL_S > time.time()
                and tuple(f["site"]) == site and f["session_id"] == world["session_id"]
                and (f["tool"] == step.tool or (seeking_rods and f["tool"] == "collect_blaze_rods"))
                and f["resource"] == resource and f["dimension"] == world.get("dimension")]
    if not signal and (len({f["action_id"] for f in matching}) < 2 or matching[-1]["method_key"] != method_key):
        return None
    last = matching[-1] if matching else {}
    reason = str(signal or last["reason"])
    context = _context(stage, world, step.tool, resource, reason)
    fault = _key([context, site])
    event = last.get("action_id") or _key([reason, ledger.get("counters", {}).get("actions"), method_key])
    if not signal and event in ledger.get("cognitive_handled", []):
        return None
    pos = {a: math.floor(world["position"][a]) for a in "xyz"}
    previous = ledger.get("cognitive_checkpoint") or {}
    previous_facts = previous.get("facts") or {}
    if (signal and previous.get("diagnosis_attempt") and previous.get("fault") == fault
            and previous.get("original_method") == method_key and previous_facts.get("session_id") == world["session_id"]
            and previous_facts.get("position") == pos and (not last or previous.get("event") == last.get("action_id"))):
        # 只读补查会占用一个动作，同一故障不能靠这个动作号重新取得模型额度。
        event = previous.get("event") or event
    inventory = dict(world.get("inventory") or {})
    options = {}
    safe = safe_to_deliberate(world)
    tried_route = False
    for row in reversed(ledger.get("action_history", [])[-12:]):
        if (row.get("tool") != "explore_mining_site" or row.get("receipt_confirmed") is not True
                or row.get("status") not in {"blocked", "failed", "partial"}
                or (row.get("arguments") or {}).get("connected_route") is not True):
            continue
        end = _fresh_terminal_observation(row, row.get("result_data") or {})
        if not end or end.get("session_id") != world["session_id"] or end.get("dimension") != world.get("dimension"):
            continue
        start = row.get("baseline_position") or ((row.get("result_data") or {}).get("relocation") or {}).get("origin")
        if (isinstance(start, dict) and _site({"position": start})
                and math.dist([start[a] for a in "xyz"], [pos[a] for a in "xyz"]) < 4):
            tried_route = True
            break
    if safe and step.tool in _SEARCH and not tried_route:
        options["change_site"] = _make_site_relocation(pos)
    if safe and world["food"] < 18 and _s3_food_count(inventory) > 0:
        options["take_meal"] = StepSpec("从背包进食，再继续原目标", "eat_if_hungry", {"threshold": 18, "count": 0},
                                      {"type": "food", "min": int(world["food"]) + 1}, timeout_s=30, effect_class="replan")
    if not safe and not signal and not diagnosis_ready(world, ledger):
        return None
    route_facts = {}
    if fortress:
        options, route_facts = _fortress_options(world, ledger, step)
        last_scout = ledger.get("s5_last_scout") or {}
        if last_scout.get("session") == world.get("session_id"):
            route_facts["last_scout"] = last_scout
    elif (stage == "S5" and signal and step.verify.get("site") == "s5_supply_ascent_detour"
            and s5_supply_ascent_detour(world, ledger) == step):
        options = {"detour_wet_ceiling": step}
    facts = build_interrupt_context(stage, world, ledger, method_key=method_key, reason=reason, resource=resource,
                                    matching=matching, tried_route=tried_route, route_facts=route_facts)
    return Interrupt(context, fault, event, facts, options, inventory, goal_resource)


def _stock(world: dict, resource: str) -> int | None:
    inventory = world.get("inventory")
    if isinstance(inventory, dict) and all(type(n) is int and n >= 0 for n in inventory.values()):
        return inventory_count(inventory, resource)
    return None


def bind_original_attempt(ledger: dict, pending: dict, before: dict) -> None:
    recovery = pending.get("cognitive_recovery")
    if recovery:
        if recovery.get("goal_resource"):
            pending["cognitive_stock_before"] = _stock(before, recovery["goal_resource"])
        return

    followup = ledger.get("cognitive_followup") or {}
    if not followup:
        return
    evidence = followup["evidence"]
    position = before.get("position")
    if (before.get("session_id") != evidence["session_id"] or before.get("dimension") != evidence["dimension"]
            or pending.get("goal_id") != evidence["goal"] or before.get("alive") is not True
            or not 0 <= pending["started_at"] - followup["verified_at"] <= FOLLOWUP_TTL_S
            or not _position(position) or not _position(evidence["after"])
            or math.dist([position[a] for a in "xyz"], [evidence["after"][a] for a in "xyz"]) > 8):
        ledger.pop("cognitive_followup", None)
        return
    tool = pending["tool"]
    if tool not in _COLLECT or _goal_resource(tool, pending["arguments"], pending["expected_condition"]) != followup["resource"]:
        return
    revision = before.get("revision")
    stock = _stock(before, followup["resource"])
    if stock is None or type(revision) is not int or revision < evidence["revision"]:
        return
    pending["cognitive_followup"] = {**followup, "stock_at_dispatch": stock}


def record_original_attempt(store, task_id, ledger: dict, pending: dict, data: dict) -> None:
    followup = pending.get("cognitive_followup")
    if (not followup or not task_id or pending.get("receipt_confirmed") is not True
            or (data.get("admission") or {}).get("started") is False
            or pending.get("status") not in {"succeeded", "partial", "blocked", "failed"}):
        return
    end = _fresh_terminal_observation(pending, data)
    evidence = followup["evidence"]
    if (not end or end.get("alive") is not True or end.get("dimension") != evidence["dimension"]
            or end.get("session_id") != evidence["session_id"]):
        return
    resource = followup["resource"]
    remaining = _stock(end, resource)
    baseline = max(followup["stock_at_dispatch"], followup["stock_after_recovery"])
    if remaining is None:
        return
    gained = remaining > baseline
    store.record_experience(
        task_id, followup["action_id"], "success" if gained else "failure", EXPERIENCE_VERSION,
        followup["context"], followup["candidate"],
        {**evidence, "scope": "original_resource", "resource": resource, "original_action_id": pending["action_id"],
         "original_status": pending["status"], "terminal_revision": end["revision"],
         "stock_before": baseline, "stock_after": remaining},
        EXPERIENCE_TTL_S, terminal=True,
    )
    if (ledger.get("cognitive_followup") or {}).get("action_id") == followup["action_id"]:
        ledger.pop("cognitive_followup")


def remember_outcome(store, task_id, pending, data, *, success: bool, ledger: dict | None = None) -> bool:
    tag = pending.get("cognitive_recovery")
    if not tag or not task_id or not pending.get("action_id") or pending.get("receipt_confirmed") is not True:
        return False
    end = _fresh_terminal_observation(pending, data)
    if (not end or end.get("alive") is not True or end.get("dimension") != tag["dimension"]
            or (data.get("admission") or {}).get("started") is False
            or (not success and pending.get("status") not in {"blocked", "failed", "partial"})):
        return False
    start = pending.get("baseline_position") or tag["position"]
    if not _site({"position": start}) or not _site(end):
        return False
    evidence = {"goal": tag["goal"], "event": tag["event"], "event_key": tag.get("event_key"), "request_id": tag.get("request_id"),
                "session_id": end["session_id"], "revision": end["revision"],
                "dimension": end["dimension"], "before": start, "after": end["position"], "accepted_condition": pending.get("expected_condition"),
                "source": tag["source"], "fault": tag["fault"], "original_method": tag.get("original_method"),
                "diagnosis_request_id": tag.get("diagnosis_request_id"), "diagnosis_action_id": tag.get("diagnosis_action_id"),
                "tool": pending.get("tool"), "arguments": pending.get("arguments"),
                "resources": (tag.get("facts") or {}).get("resources"), "trigger": (tag.get("facts") or {}).get("interrupt")}
    if type(pending.get("started_at")) in (int, float):
        evidence["elapsed_s"] = max(0, time.time() - pending["started_at"])
    if success:
        if pending.get("status") != "succeeded":
            return False
        if tag["candidate"] in {"change_site", "replan_region"}:
            if math.hypot(end["position"]["x"] - start["x"], end["position"]["z"] - start["z"]) < 16:
                return False
        elif tag["candidate"] == "detour_wet_ceiling":
            condition = pending.get("expected_condition") or {}
            if (condition.get("site") != "s5_supply_ascent_detour" or (end.get("surface_access") or {}).get("in_water")
                    or math.hypot(end["position"]["x"] - start["x"], end["position"]["z"] - start["z"]) < 8):
                return False
        elif tag["candidate"] == "take_meal":
            if type(end.get("food")) not in (int, float) or end["food"] <= tag["food"]:
                return False
            evidence.update(food_before=tag["food"], food_after=end["food"])
        elif tag["candidate"] in _FORTRESS_MOVES:
            if not fortress_move_verified(pending, data):
                return False
        elif tag["candidate"] == "camp_spawner":
            target = (pending.get("expected_condition") or {}).get("items", {}).get("blaze_rod")
            observed = (end.get("inventory") or {}).get("blaze_rod", 0)
            if type(target) is not int or type(observed) is not int or target < 1 or observed < target:
                return False
            evidence.update(blaze_rods_before=target-1, blaze_rods_after=observed)
        else:
            return False
    else:
        evidence["reason"] = failure_reason({**pending, "result_data": data}) or pending.get("status")
    store.record_experience(task_id, pending["action_id"], "action_verified" if success else "failure", EXPERIENCE_VERSION,
                            tag["context"], tag["candidate"], {**evidence, "scope": "action"}, EXPERIENCE_TTL_S,
                            terminal=not success)
    resource = tag.get("goal_resource")
    if not success or not resource:
        return True

    stock_after = _stock(end, resource)
    if stock_after is None:
        return True
    if tag["candidate"] == "camp_spawner":
        stock_before = pending.get("cognitive_stock_before")
        if type(stock_before) is int:
            store.record_experience(
                task_id, pending["action_id"], "success" if stock_after > stock_before else "failure",
                EXPERIENCE_VERSION, tag["context"], tag["candidate"],
                {**evidence, "scope": "original_resource", "resource": resource, "original_action_id": pending["action_id"],
                 "terminal_revision": end["revision"], "stock_before": stock_before, "stock_after": stock_after},
                EXPERIENCE_TTL_S, terminal=True,
            )
    elif ledger is not None:
        ledger["cognitive_followup"] = {"action_id": pending["action_id"], "context": tag["context"],
                                        "candidate": tag["candidate"], "resource": resource, "evidence": evidence,
                                        "stock_after_recovery": stock_after, "verified_at": time.time()}
    return True
