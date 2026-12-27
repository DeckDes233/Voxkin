from __future__ import annotations

import math
from collections.abc import Callable

from voxkin.agent.cognitive_recovery import (
    COGNITIVE_OBSERVATION, FORTRESS_RECOVERY_SURVEY, fortress_move_verified, next_fortress_recovery_survey,
    unspent_fortress_recovery,
)
from voxkin.agent.goal_methods import FOOD_ITEMS
from voxkin.agent.goals import dimension_id
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.resource_policy import choose_supply_opportunity
from voxkin.agent.runner import StepSpec
from voxkin.agent.s4_horizontal_recovery import S4_HORIZONTAL_HAZARD, S4_HORIZONTAL_RETREAT
from voxkin.agent.s4_ore_recovery import missing_handle_recovery, ore_routes
from voxkin.agent.strategy_choices import safe_to_deliberate
from voxkin.bridge.protocol import safety_holds_executor


NAVIGATION = {"goto", "explore_mining_site", "raid_fortress", "collect_blaze_rods", "hunt_material"}
SEARCH = NAVIGATION | {"mine_collect", "hunt_animal", "collect_blocks", "search_resource"}


def initialize_monitor(state: dict) -> None:
    budget = state["budget"]
    if budget.get("mode") == "adaptive" and budget.get("policy_version") == 2:
        state.setdefault("autonomy", {
            "phase": "PROGRESSING", "reason": "", "recent_routes": [], "receipt_ids": [],
            "dispatches": (state.get("counters") or {}).get("actions", 0),
            "action_reviews": 0, "window_end": (state.get("counters") or {}).get("actions", 0) + budget["batch_actions"],
            "window_progress": 0, "window_failures": 0,
            "objective": "", "failed_tool": "", "local_recoveries": 0, "verified_local_recoveries": 0,
            "escalations": 0, "verified_progress": 0, "ineffective_actions": 0, "repeated_routes": 0,
            "first_livelock_s": None, "failed_streak": 0, "incident_open": False,
            "hard_deadline_at": state["created_at"] + budget["hard_elapsed_s"],
        })
        monitor = state["autonomy"]
        fault_ids = ((state.get("cognitive_checkpoint") or {}).get("facts") or {}).get("failed_actions") or []
        if monitor.get("phase") in {"SUSPENDED", "ESCALATING"} and "failed_action_id" not in monitor and fault_ids:
            prior = next((row for row in reversed(state.get("action_history") or []) if row.get("action_id") == fault_ids[-1]
                          and row.get("receipt_confirmed") is True and row.get("status") in {"blocked", "failed", "partial"}), None)
            if prior and prior.get("tool"):
                monitor.update(failed_tool=prior["tool"], failed_action_id=prior["action_id"])
                if prior.get("method_key"):
                    monitor["last_method"] = prior["method_key"]


def stage_progress(state: dict, name: str) -> bool:
    monitor = state.get("autonomy")
    if monitor is None:
        return True
    # 制箭缺羽毛时，途中的补粮或合成木板不能重置找羽毛的失败次数。
    if monitor["objective"] in {"feather", "flint", "string", "blaze_rod"} and name not in {
        monitor["objective"], "arrow", "bow", "target_dimension", "blaze_rod", "ender_pearl", "visible_frames", "stronghold_cells",
    }:
        return False
    monitor["verified_progress"] += 1
    monitor.update(phase="PROGRESSING", reason="", failed_streak=0, incident_open=False,
                   recent_routes=[], review_reason="", failed_tool="", failed_action_id="")
    return True


def _cell(position: dict) -> list[int]:
    if not isinstance(position, dict) or not all(type(position.get(k)) in (int, float)
                                                and math.isfinite(position[k]) for k in "xyz"):
        return []
    return [math.floor(position[k] / 2) for k in "xyz"]


def nether_site(world: dict) -> list | None:
    foot = world.get("nether_footing")
    pos = world.get("position")
    if (dimension_id(world.get("dimension")) != "minecraft:the_nether" or not _cell(pos)
            or not isinstance(foot, dict) or not all(type(foot.get(a)) is int for a in "xyz")
            or any(foot[a] != math.floor(pos[a]) for a in "xz") or abs(foot["y"] - pos["y"]) > 1):
        return None
    return [world.get("session_id"), foot["x"], foot["y"], foot["z"]]


def _s4_dry_retreat_footing(world: dict) -> bool:
    surface = world.get("surface_access") or {}
    executor = world.get("executor") or {}
    return (dimension_id(world.get("dimension")) == "minecraft:overworld" and bool(_cell(world.get("position")))
            and world.get("ready") is True and world.get("alive") is True
            and world.get("overworld_mining_hostiles") == [] and world.get("on_fire") is False
            and executor.get("safety_active") is False and "active_action_id" in executor and not executor["active_action_id"]
            and not safety_holds_executor(world) and surface.get("in_water") is not True
            and (surface.get("covered_footing") is True or surface.get("dry_footing") is True))


def _s4_prior_retreat_failure(state: dict, started: dict) -> dict | None:
    monitor = state["autonomy"]
    args = started.get("arguments") or {}
    failed_id = monitor.get("failed_action_id")
    goal_id = state.get("goal_id")
    if (state.get("stage") != "S4" or not goal_id or started.get("goal_id") != goal_id
            or started.get("tool") != "explore_mining_site" or args.get("connected_route") is not True
            or args.get("covered_escape") is not True or not args.get("avoid_positions") or not failed_id):
        return None
    failed = next((row for row in reversed(state.get("action_history") or []) if row.get("action_id") == failed_id), {})
    if (failed.get("receipt_confirmed") is not True or failed.get("status") not in {"blocked", "failed"}
            or failed.get("goal_id") != started.get("goal_id")
            or (failed.get("expected_condition") or {}).get("type") != "s4_threat_relocation"
            or (failed.get("arguments") or {}).get("avoid_positions") != args["avoid_positions"]):
        return None
    terminal = _fresh_terminal_observation(failed, {})
    if (terminal and terminal.get("session_id") == started.get("session_id") == monitor.get("route_session")
            and dimension_id(terminal.get("dimension")) == "minecraft:overworld"
            and type(started.get("revision")) is int and type(terminal.get("revision")) is int
            and terminal["revision"] <= started["revision"]):
        return failed
    return None


def _consume_s4_retreat_failures(state: dict, session: str) -> None:
    monitor = state["autonomy"]
    # 变更旧失败窗的归属，动作、物资和恢复额度保留原账。
    monitor["reviewed_failures"] = {"session_id": session, "through": monitor["ineffective_actions"]}
    monitor.update(failed_action_id="", failed_tool="", failed_streak=0)
    if monitor.get("review_reason") == "REPEATED_FAILURE":
        monitor["review_reason"] = ""
    if state.get("cognitive_signal") == "REPEATED_FAILURE":
        state.pop("cognitive_signal")


def _s4_resume_inventory_matches(previous: dict, world: dict, events: list[dict], goal_id: str) -> bool:
    original, current = previous.get("inventory"), world.get("inventory")
    if not isinstance(original, dict) or not isinstance(current, dict):
        return False
    if original == current:
        return True
    changed = [item for item in original.keys() | current.keys() if original.get(item, 0) != current.get(item, 0)]
    if len(changed) != 1 or changed[0] not in FOOD_ITEMS or world.get("food") != previous.get("food"):
        return False
    item = changed[0]
    before, after = original.get(item, 0), current.get(item, 0)
    if type(before) is not int or type(after) is not int or after < 0 or before != after + 1:
        return False
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event["kind"] != "goal_action_started":
            continue
        started = event["payload"]
        action_id, revision = started.get("action_id"), started.get("revision")
        if (started.get("tool") != "eat_if_hungry" or started.get("goal_id") != goal_id or not action_id
                or started.get("session_id") != previous.get("session_id")
                or type(revision) is not int or revision >= previous["revision"]
                or (started.get("arguments") or {}).get("item") not in (None, item)):
            return False
        # 旧版进食回执验收饥饿值，最后一份食物的扣减可能比这一帧晚到。
        return any(r["kind"] == "goal_action_finished" and r["payload"].get("action_id") == action_id
                   and r["payload"].get("tool") == "eat_if_hungry" and r["payload"].get("status") == "succeeded"
                   for r in events[index + 1:])
    return False


def restore_s4_retreat_window(state: dict, world: dict, events: list[dict]) -> None:
    monitor = state.get("autonomy") or {}
    checkpoint = state.get("cognitive_checkpoint") or {}
    facts = checkpoint.get("facts") or {}
    previous = state.get("last_observation") or {}
    old_surface = (facts.get("observations") or {}).get("surface_access") or {}
    old_session, old_revision = previous.get("session_id"), previous.get("revision")
    old_feet, feet = previous.get("position"), world.get("position")
    session, revision = world.get("session_id"), world.get("revision")
    if (monitor.get("reason") != "budget_recovery_exhausted" or monitor.get("review_reason") != "REPEATED_FAILURE"
            or facts.get("interrupt") != "REPEATED_FAILURE" or facts.get("failed_actions") != []
            or facts.get("original_goal") != state.get("goal_id") or not old_session
            or facts.get("session_id") != old_session or facts.get("revision") != old_revision
            or facts.get("failed_action_id") != monitor.get("failed_action_id")
            or old_surface.get("covered_footing") is not True
            or monitor.get("last_review_action") != (state.get("counters") or {}).get("actions")
            or not session or type(revision) is not int or type(old_revision) is not int
            or (session == old_session and revision <= old_revision)
            or previous.get("ready") is not True or previous.get("alive") is not True
            or dimension_id(previous.get("dimension")) != "minecraft:overworld"
            or not _cell(old_feet) or not _s4_dry_retreat_footing(world)):
        return
    old_cell = {axis: math.floor(old_feet[axis]) for axis in "xyz"}
    if facts.get("position") != old_cell or any(math.floor(feet[axis]) != old_cell[axis] for axis in "xyz"):
        return
    # 旧账本只存撤离进度和最终验收。这里的 skip 证明原帧已通过有顶干地的诊断安全检查。
    diagnosis = next((i for i, event in enumerate(events)
                      if event["kind"] == "cognitive_call_skipped" and event["payload"].get("reason") == "missing_brain"
                      and event["payload"].get("fault") == checkpoint.get("fault")
                      and event["payload"].get("session_id") == old_session and event["payload"].get("revision") == old_revision
                      and event["payload"].get("action_id") == facts.get("failed_action_id")), None)
    if diagnosis is None:
        return
    events = events[:diagnosis]
    for index, event in enumerate(events):
        started = event["payload"]
        action_id = started.get("action_id")
        if (event["kind"] != "goal_action_started" or not action_id or started.get("session_id") != old_session
                or not _s4_prior_retreat_failure(state, started) or started["revision"] >= old_revision):
            continue
        route = {}
        for reply in events[index + 1:]:
            payload = reply["payload"]
            if payload.get("action_id") != action_id:
                continue
            if reply["kind"] == "goal_action_progress":
                route = (payload.get("data") or {}).get("relocation") or route
            if reply["kind"] != "goal_action_finished":
                continue
            destination = (route.get("attempted_positions") or [None])[-1]
            origin = route.get("origin")
            if (payload.get("status") == "succeeded" and payload.get("condition") == "已在新鲜观察中确认换矿区"
                    and destination == old_cell and _cell(origin)
                    and math.hypot(feet["x"] - origin["x"], feet["z"] - origin["z"]) >= 12
                    and _s4_resume_inventory_matches(previous, world, events[index + 1:], state["goal_id"])):
                _consume_s4_retreat_failures(state, session)
                return
            break


def _s4_ledge_method(method: object) -> tuple[str, int, int] | None:
    if not isinstance(method, str) or not method.startswith("s4:explore_mining_site:"):
        return None
    route, _, tail = method.partition(":tunnel:")
    fields = tail.split(":")
    if len(fields) != 3 or fields[0] not in {"north", "south", "east", "west"}:
        return None
    try:
        return route, int(fields[1]), int(fields[2])
    except ValueError:
        return None


def _s4_ledge_bypass_resolves_failure(state: dict, action: dict, world: dict) -> bool:
    monitor = state["autonomy"]
    failed_id = monitor.get("failed_action_id")
    action_id = action.get("action_id")
    route = _s4_ledge_method(action.get("method_key"))
    session, revision = action.get("session_id"), action.get("revision")
    world_id = world.get("world_id")
    if (state.get("stage") != "S4" or not action_id or not failed_id or not route
            or action_id == monitor.get("s4_reviewed_ledge_bypass")
            or action.get("tool") != "strip_mine" or action.get("goal_id") != state.get("goal_id")
            or not session or type(revision) is not int
            or not isinstance(world_id, str) or not world_id.strip() or world_id in {session, world.get("session_id")}
            or not _s4_dry_retreat_footing(world)):
        return False
    failed = next((row for row in reversed(state.get("action_history") or []) if row.get("action_id") == failed_id), {})
    if (failed.get("tool") != "strip_mine" or failed.get("goal_id") != state.get("goal_id")
            or failed.get("receipt_confirmed") is not True or failed.get("status") not in {"blocked", "failed", "partial"}
            or _s4_ledge_method(failed.get("method_key")) != route):
        return False
    terminal = _fresh_terminal_observation(failed, {}) or {}
    earlier, feet = terminal.get("position"), world["position"]
    return (terminal.get("session_id") == session and terminal.get("world_id") == world_id
            and dimension_id(terminal.get("dimension")) == "minecraft:overworld"
            and type(terminal.get("revision")) is int and terminal["revision"] <= revision
            and bool(_cell(earlier)) and abs(feet["y"] - earlier["y"]) <= 1
            and math.hypot(feet["x"] - earlier["x"], feet["z"] - earlier["z"]) >= 4
            and math.hypot(feet["x"] - route[1], feet["z"] - route[2]) >= 7)


def _consume_s4_ledge_failure(state: dict, action_id: str, session: str, now: float) -> None:
    monitor = state["autonomy"]
    watchdog = state.get("progress_watchdog") or {}
    budget = state["budget"]
    used = state["counters"]["actions"]
    # 只消费已有旁路证据的旧事故。动作总数、失败账本、升级次数和硬时限仍使用原值。
    _consume_s4_retreat_failures(state, session)
    monitor.update(phase="PROGRESSING", reason="", incident_open=False, recent_routes=[],
                   s4_reviewed_ledge_bypass=action_id)
    state.pop("cognitive_checkpoint", None)
    if watchdog and (now >= state["deadline_at"] or used >= watchdog.get("action_limit", budget["max_actions"])):
        _open_recovery_window(state, monitor, budget, watchdog, "s4_verified_ledge_bypass", used, now)


def restore_s4_ledge_bypass_window(state: dict, world: dict, events: list[dict], now: float) -> None:
    monitor = state.get("autonomy") or {}
    previous = state.get("last_observation") or {}
    used = state["counters"]["actions"]
    if (monitor.get("reason") != "budget_recovery_exhausted" or monitor.get("review_reason") != "REPEATED_FAILURE"
            or state.get("pending_action") or state.get("unresolved_action")
            or max(used, monitor["dispatches"]) >= state["budget"]["hard_actions"] or now >= absolute_deadline(state)
            or not _s4_dry_retreat_footing(world) or previous.get("world_id") != world.get("world_id")
            or dimension_id(previous.get("dimension")) != "minecraft:overworld"
            or previous.get("ready") is not True or previous.get("alive") is not True):
        return
    feet, old_feet = world["position"], previous.get("position")
    session, revision = world.get("session_id"), world.get("revision")
    old_session, old_revision = previous.get("session_id"), previous.get("revision")
    if (not session or not old_session or world.get("world_id") == session or type(revision) is not int
            or type(old_revision) is not int or (session == old_session and revision <= old_revision)
            or not _cell(old_feet) or any(math.floor(feet[a]) != math.floor(old_feet[a]) for a in "xyz")):
        return
    # 旧存档可由按顺序记录的已验收成功事件及最后观测恢复；中途另派动作则拒绝这份证据。
    started, finished, finished_index = {}, {}, -1
    for index, event in enumerate(events):
        if event["kind"] == "goal_action_started":
            started, finished = event["payload"], {}
        elif event["kind"] == "goal_action_finished" and event["payload"].get("action_id") == started.get("action_id"):
            finished, finished_index = event["payload"], index
    action_id = started.get("action_id")
    if (not action_id or monitor.get("receipt_ids", [])[-1:] != [action_id]
            or finished.get("tool") != "strip_mine" or finished.get("status") != "succeeded"
            or started.get("session_id") != old_session or type(started.get("revision")) is not int
            or old_revision <= started["revision"]
            or not _s4_ledge_bypass_resolves_failure(state, started, world)
            or not _s4_resume_inventory_matches(previous, world, events[finished_index + 1:], state["goal_id"])):
        return
    _consume_s4_ledge_failure(state, action_id, session, now)


def record_terminal(state: dict, pending: dict, observation: dict, data: dict, *, verified: bool, now: float) -> None:
    monitor = state.get("autonomy")
    if monitor is None:
        return
    action_id = pending.get("action_id")
    if not action_id or action_id in monitor["receipt_ids"]:
        return
    monitor["receipt_ids"].append(action_id)
    del monitor["receipt_ids"][:-32]
    condition = (pending.get("expected_condition") or {}).get("type")
    if condition in {FORTRESS_RECOVERY_SURVEY, COGNITIVE_OBSERVATION}:
        # 原地观察按动作计数，但不会重写造成这次异常的工具，也不会增加探索进度。
        if not verified:
            monitor["ineffective_actions"] += 1
        return
    tool = pending["tool"]
    progress = monitor["verified_progress"] > pending.get("progress_before", monitor["verified_progress"])
    if progress:
        monitor.update(failed_tool="", failed_action_id="")
    if not verified and not progress:
        monitor.update(failed_tool=tool, failed_action_id=action_id)
        if pending.get("budget_phase") not in {"RECOVERING", "ESCALATING"}:
            monitor["last_method"] = pending.get("method_key", "")
    if tool in SEARCH:
        monitor["last_search_tool"] = tool
        if not monitor.get("failed_tool") and pending.get("budget_phase") not in {"RECOVERING", "ESCALATING"}:
            monitor["last_method"] = pending.get("method_key", "")
    args = pending.get("arguments") or {}
    if tool == "hunt_material" and args.get("item"):
        monitor["objective"] = args["item"]
    if state["stage"] == "S2" and tool == "shear_sheep":
        monitor["objective"] = "wool"
    if tool in {"raid_fortress", "collect_blaze_rods"}:
        monitor["objective"] = "blaze_rod"
        site = nether_site(observation)
        patrol = data.get("patrol") or {}
        if (site and not verified and tool == "collect_blaze_rods" and data.get("reason") == "fortress_approach_required"
                and patrol.get("attempted") == 0 and patrol.get("visited") == [] and data.get("blaze_evidence") == []):
            if site != monitor.get("empty_patrol_site"):
                monitor.update(empty_patrol_site=site, empty_patrol_count=0)
            monitor["empty_patrol_count"] += 1
    # 终态回执与动作的启动时限配对。未结束的冶炼、挖掘或等待不作停滞判定。
    duration = max(0.0, now - pending.get("started_at", now))
    monitor["last_duration_s"] = round(duration, 3)
    monitor["expected_duration_s"] = pending.get("timeout_s")
    monitor["health"] = observation.get("health")
    monitor["food"] = observation.get("food")
    monitor["free_slots"] = observation.get("inventory_free_slots")
    if (verified and condition == "s4_threat_relocation" and pending.get("receipt_confirmed") is True
            and observation.get("session_id") == pending.get("session_id") and _s4_dry_retreat_footing(observation)
            and _s4_prior_retreat_failure(state, pending)):
        _consume_s4_retreat_failures(state, observation["session_id"])
    phase = pending.get("budget_phase")
    if (verified and phase == "ESCALATING" and monitor["escalations"] > 0
            and condition == "cognitive_fortress_move" and fortress_move_verified(pending, data)):
        facts = (pending.get("cognitive_recovery") or {}).get("facts") or {}
        covered = facts.get("ineffective_actions")
        session, goal = observation["session_id"], state.get("goal_id")
        if (goal and pending.get("goal_id") == facts.get("original_goal") == goal
                and facts.get("session_id") == monitor.get("route_session") == session
                and type(covered) is int and monitor["window_failures"] < covered <= monitor["ineffective_actions"]):
            reviewed = monitor.get("reviewed_failures") or {}
            if reviewed.get("session_id") != session or reviewed["through"] < covered:
                # 记下已处理的失败范围，保留原始失败数和物资验收。
                monitor["reviewed_failures"] = {"session_id": session, "through": covered}
    if phase == "RECOVERING" and verified:
        monitor["verified_local_recoveries"] += 1
        if condition == "autonomy_relocation":
            monitor["retry_site"] = {"method": monitor.get("last_method"), "dimension": observation.get("dimension"),
                                     "position": observation.get("position"), "attempt": monitor["local_recoveries"]}
    if phase in {"RECOVERING", "ESCALATING"}:
        monitor["phase"] = "PROGRESSING" if progress else "STAGNATING"
        if not verified and not progress:
            monitor["review_reason"] = "RECOVERY_FAILED"
    if (verified and condition == "s4_ledge_bypass" and pending.get("receipt_confirmed") is True
            and observation.get("session_id") == pending.get("session_id")
            and pending.get("baseline_world_id") == observation.get("world_id")
            and _s4_ledge_bypass_resolves_failure(state, pending, observation)):
        _consume_s4_ledge_failure(state, action_id, observation["session_id"], now)
    if progress:
        return
    if not verified:
        monitor["ineffective_actions"] += 1
        monitor["failed_streak"] += 1
        monitor["phase"] = "STAGNATING"
    if tool in NAVIGATION:
        site = _cell(observation.get("position"))
        if site:
            route = [dimension_id(observation.get("dimension")), tool, args.get("item") or "", site, _cell(args)]
            if tool == "goto" and _cell(args):
                distance = math.dist([observation["position"][k] for k in "xyz"], [args[k] for k in "xyz"])
                target = [route[0], args["x"], args["y"], args["z"]]
                if target != monitor.get("target"):
                    monitor.update(target=target, closest_distance=round(distance, 2))
                if distance + 2 < monitor["closest_distance"]:
                    monitor["closest_distance"] = round(distance, 2)
                    monitor["failed_streak"] = 0
                monitor["target_distance"] = round(distance, 2)
            recent = monitor["recent_routes"]
            if monitor.get("route_session") != observation["session_id"]:
                recent.clear()
                monitor["route_session"] = observation["session_id"]
            recent.append({"route": route, "start": pending.get("started_at", now)})
            del recent[:-8]
            signatures = [row["route"] for row in recent]
            stationary = len(recent) >= 3 and signatures[-3:] == [route] * 3 and (not verified or tool == "goto")
            cycle = len(recent) >= 4 and signatures[-4:-2] == signatures[-2:] and signatures[-1] != signatures[-2]
            if stationary or cycle:
                sequence = cycle and signatures[-1][3] == signatures[-2][3] and signatures[-1][1] != signatures[-2][1]
                if sequence:
                    monitor["repeated_sequences"] = monitor.get("repeated_sequences", 0) + 1
                else:
                    monitor["repeated_routes"] += 1
                if verified:
                    monitor["ineffective_actions"] += 1
                monitor["review_reason"] = "REPEATED_SEQUENCE" if sequence else "NAV_LIVELOCK"
                if monitor["first_livelock_s"] is None:
                    monitor["first_livelock_s"] = round(max(0, now - recent[-(3 if stationary else 4)]["start"]), 3)
                monitor["phase"] = "STAGNATING"
    if monitor["failed_streak"] >= state["budget"]["max_attempts_per_method"]:
        monitor["review_reason"] = monitor.get("review_reason") or "RETRY_EXHAUSTED"


def absolute_deadline(state: dict) -> float:
    return float((state.get("autonomy") or {}).get("hard_deadline_at", state.get("deadline_at")) or 0)


def site_method(monitor: dict, step: StepSpec, key: str, world: dict) -> str:
    site = monitor.get("retry_site") or {}
    pos = world.get("position")
    if (step.tool not in SEARCH or site.get("method") != key or world.get("dimension") != site.get("dimension")
            or not _cell(pos) or not _cell(site.get("position"))):
        return key
    if math.dist([pos[k] for k in "xyz"], [site["position"][k] for k in "xyz"]) > 16:
        return key
    return f"{key}:recovery_site:{site['attempt']}"


def record_s4_hazard_retreat(state: dict, pending: dict, observation: dict, now: float) -> None:
    fact = state.get(S4_HORIZONTAL_HAZARD) or {}
    rule = pending.get("expected_condition") or {}
    if (rule.get("site") != S4_HORIZONTAL_RETREAT or not fact or fact.get("retreated_to")
            or not rule.get("incident_action_id") or fact.get("incident_action_id") != rule["incident_action_id"]):
        return
    fact["retreated_to"] = dict(rule["target"])
    if (monitor := state.get("autonomy")) is None:
        return
    if monitor.get("s4_horizontal_recovery_incident") != rule["incident_action_id"]:
        return
    _consume_s4_retreat_failures(state, observation["session_id"])
    monitor.update(phase="PROGRESSING", reason="", review_reason="", incident_open=False, recent_routes=[])
    watchdog = state.get("progress_watchdog")
    if watchdog and (now >= state["deadline_at"] or state["counters"]["actions"] >= watchdog["action_limit"]):
        _open_recovery_window(state, monitor, state["budget"], watchdog, "s4_verified_horizontal_retreat",
                              state["counters"]["actions"], now)


def review(state: dict, world: dict, now: float, *,
           terrain_detour: Callable[[], tuple[StepSpec, str] | None] | None = None,
           terrain_followup: Callable[[], tuple[StepSpec, str] | None] | None = None) -> tuple[str, StepSpec | None]:
    monitor = state["autonomy"]
    budget = state["budget"]
    used = state["counters"]["actions"]
    if now >= monitor["hard_deadline_at"] or max(used, monitor["dispatches"]) >= budget["hard_actions"]:
        return "budget_hard_limit", None
    # 下界要塞的原地循环在主世界重生后已经失去位置依据。保留消耗、次数和全部硬上限。
    route_alerts = {"REPEATED_SEQUENCE", "NAV_LIVELOCK"}
    route_reason = monitor.get("review_reason") or state.get("cognitive_signal") or monitor.get("reason")
    if (state.get("stage") == "S5" and type(state.get("last_death_at_action")) is int
            and world.get("ready") is True and world.get("alive") is True
            and str(world.get("dimension")).removeprefix("minecraft:") == "overworld"
            and route_reason in route_alerts):
        routes = (monitor.get("recent_routes") or [])[-4:]
        if routes and all(row.get("route") and str(row["route"][0]).removeprefix("minecraft:") == "the_nether" for row in routes):
            monitor.update(phase="PROGRESSING", incident_open=False, failed_streak=0, recent_routes=[])
            for key in ("reason", "review_reason"):
                if monitor.get(key) in route_alerts:
                    monitor[key] = ""
            if state.get("cognitive_signal") in route_alerts:
                state.pop("cognitive_signal")
    watchdog = state.get("progress_watchdog") or {}
    due = monitor.get("review_reason")
    if used >= monitor["window_end"]:
        gains = monitor["verified_progress"] - monitor["window_progress"]
        failures = monitor["ineffective_actions"] - monitor["window_failures"]
        reviewed = monitor.get("reviewed_failures") or {}
        covered = reviewed["through"] if reviewed and reviewed["session_id"] == world.get("session_id") else 0
        new_failures = monitor["ineffective_actions"] - max(monitor["window_failures"], covered)
        monitor["action_reviews"] += 1
        monitor["last_window"] = {"progress": gains, "ineffective": failures, "ended_at_action": used}
        monitor.update(window_end=used + budget["batch_actions"], window_progress=monitor["verified_progress"],
                       window_failures=monitor["ineffective_actions"])
        if not gains and new_failures * 2 >= budget["batch_actions"]:
            due = due or "REPEATED_FAILURE"
    if not due and (used >= watchdog.get("action_limit", budget["max_actions"]) or now >= state["deadline_at"]):
        due = "STAGNATION"
    if not due and monitor["phase"] not in {"RECOVERING", "ESCALATING"}:
        return "", None
    local = None
    local_method = None
    slots = world.get("inventory_free_slots")
    if type(slots) is int and slots <= 1:
        supply = choose_supply_opportunity(state["stage"], world, state)
        if supply and supply[0].verify.get("type") == "inventory_free_slots":
            local, local_method = supply
    hazard = state.get(S4_HORIZONTAL_HAZARD) or {}
    paid_horizontal = hazard.get("incident_action_id")
    if (local is None and due == "RECOVERY_FAILED" and monitor["incident_open"] and terrain_followup
            and state.get("stage") == "S4" and paid_horizontal
            and monitor.get("s4_horizontal_recovery_incident") == paid_horizontal):
        if (0 < monitor["local_recoveries"] <= budget["max_local_recoveries"]
                and used < watchdog.get("action_limit", budget["max_actions"])):
            continuation = terrain_followup()
            if continuation:
                local, local_method = continuation
                # 续用已支付窗口的剩余动作，不再消耗一次局部恢复额度或刷新期限。
                monitor.update(phase="RECOVERING", reason=due, review_reason="", local_stage_method=local_method)
                return "", local
        # 没有新路线时仍保留旧事故，避免用一般升级重新派同一片矿地。
        monitor["reason"] = due
        return "budget_recovery_exhausted", None
    eligible = ((due and not monitor["incident_open"] and monitor["local_recoveries"] < budget["max_local_recoveries"])
                or (not due and monitor["phase"] == "RECOVERING"))
    recovery_tool = monitor["failed_tool"] or monitor.get("last_search_tool")
    if (local is None and eligible and state.get("stage") == "S4" and due == "REPEATED_FAILURE"
            and recovery_tool == "craft"):
        alternative = missing_handle_recovery(world, state)
        if alternative:
            local, local_method = alternative
            monitor["handle_recovery_incident"] = monitor["failed_action_id"]
    if (local is None and state.get("stage") == "S4" and recovery_tool == "mine_collect"
            and state.get("cognitive_signal") in {None, "STAGNATION"}):
        incident = monitor.get("failed_action_id")
        paid = incident and monitor.get("ore_recovery_incident") == incident
        # 即使上次认知升级没给出路线，也可用一次剩余局部额度。等待观察不重复开窗口。
        if ((due == "STAGNATION" and not paid and monitor["local_recoveries"] < budget["max_local_recoveries"])
                or (not due and paid and monitor["phase"] == "RECOVERING")):
            route = ore_routes(world, state).get("continue_task")
            if route:
                local = route
                local_method = f"s4:descend:{state.get('s4_descent_segments', 0)}:ore:{incident}"
                monitor["ore_recovery_incident"] = incident
                state.pop("cognitive_signal", None)
                eligible = True
    if local is None and eligible and terrain_detour and recovery_tool in {"raid_fortress", "strip_mine"}:
        # 路面已走尽时，原阶段可能已经算出一条有终点的开巷或撤离方法。
        alternative = terrain_detour()
        if alternative:
            local, local_method = alternative
    if local is None and recovery_tool in SEARCH:
        nether = (state["stage"] == "S5" and monitor.get("empty_patrol_count", 0) >= 2
                  and nether_site(world) == monitor.get("empty_patrol_site") and world.get("nether_mining_hostiles") == []
                  and world.get("ready") is True and world.get("alive") is True and world.get("health", 0) >= 16
                  and world.get("food", 0) >= 14 and not (world.get("executor") or {}).get("safety_active")
                  and not (world.get("executor") or {}).get("active_action_id"))
        if nether or safe_to_deliberate(world):
            local = StepSpec("沿连通干地离开失效路线", "explore_mining_site",
                             {"min_distance": 16, "connected_route": True, "avoid_positions": [dict(world["position"])]},
                             {"type": "autonomy_relocation", "min_distance": 16, "dimension": world["dimension"]},
                             timeout_s=60, effect_class="replan")
    if local and eligible:
        if local_method:
            monitor["local_stage_method"] = local_method
        else:
            monitor.pop("local_stage_method", None)
        if due:
            _open_recovery_window(state, monitor, budget, watchdog, due, used, now)
            monitor["local_recoveries"] += 1
            monitor.update(phase="RECOVERING", incident_open=True, failed_streak=0)
        return "", local
    paid = unspent_fortress_recovery(world, state)
    can_escalate = monitor["escalations"] < budget["max_escalations"]
    if (state["stage"] == "S5" and recovery_tool in {"raid_fortress", "collect_blaze_rods"}
            and (due or monitor["phase"] == "ESCALATING") and (can_escalate or paid or not due)):
        survey = next_fortress_recovery_survey(world, state)
        if survey:
            if due:
                monitor["review_reason"] = due
            monitor["local_stage_method"] = "s5:" + FORTRESS_RECOVERY_SURVEY
            return "", survey
    if monitor["phase"] == "ESCALATING" and not due:
        return "", None
    if (state.get("stage") == "S4" and paid_horizontal
            and monitor.get("s4_horizontal_recovery_incident") == paid_horizontal and not can_escalate and not paid):
        if due:
            monitor["reason"] = due
        return "budget_recovery_exhausted", None
    if not can_escalate and not paid:
        if due:
            monitor["reason"] = due
        return "budget_recovery_exhausted", None
    if due:
        _open_recovery_window(state, monitor, budget, watchdog, due, used, now)
    if not paid:
        monitor["escalations"] += 1
    monitor.update(phase="ESCALATING", incident_open=True, failed_streak=0)
    return "interrupt", None


def _open_recovery_window(state: dict, monitor: dict, budget: dict, watchdog: dict, reason: str, used: int, now: float) -> None:
    monitor.update(reason=reason, review_reason="", last_review_action=used)
    # 每次局部恢复或升级最多有四次动作检验原目标；只允许真实成果重新开放局部恢复。
    watchdog["action_limit"] = min(used + min(4, budget["max_actions"]), budget["hard_actions"])
    state["deadline_at"] = min(now + min(300.0, budget["max_elapsed_s"]), monitor["hard_deadline_at"])
