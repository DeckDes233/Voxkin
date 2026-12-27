from __future__ import annotations

import math

from voxkin.agent.blaze_progress import combat_milestone
from voxkin.agent.fortress_progress import fortress_bank_milestone
from voxkin.agent.goal_methods import (
    FOOD_ITEMS, S2_SHELTER_BLOCKS, S2_WOOD_BLOCKS, S4_TARGET_Y,
    _bed_inside, _fresh_terminal_observation, _s4_stable_world_id, _s4_stop_cell, _shelter_structurally_ready,
)
from voxkin.agent.goals import GOALS, dimension_id, inventory_count
from voxkin.agent.late_game_methods import (
    S5_CARRIED_KELP, S5_COVERED_EXIT_ASCENT, S5_DRY_SURFACE_RETREAT, S5_EMERGENCY_FOOD_EXIT, S5_FOOD_REARM, S5_FURNACE_RETREAT,
)
from voxkin.agent.progress_monitor import _open_recovery_window, absolute_deadline, record_terminal, stage_progress
from voxkin.agent.recovery_evidence import (
    S4_SURFACE_SUPPLY_ASCENT, S4_SURFACE_SUPPLY_EXIT, S4_SURFACE_WOOD_RELOCATION, s2_wool_search_receipt, s2_wool_survey_positions,
)
from voxkin.agent.s4_surface_renewal import S4_RENEWAL_PROGRESS_SITES
from voxkin.agent.s4_water_layer_recovery import S4_WATER_LAYER_STEPS, s4_water_layer_ground
from voxkin.agent.resource_policy import FOOD_TARGETS, STOCK_TARGETS
from voxkin.agent.strategy_choices import safe_to_deliberate
from voxkin.bridge.protocol import safety_holds_executor


SURVIVAL_SHELTER_READY = "survival_shelter_ready"
S5_WOOD_FRONTIER_PROBE = "s5_wood_frontier_probe"
S5_WOOD_LEDGE_ASCENT = "s5_wood_ledge_ascent"
S5_WOOD_NEW_GROUND = "s5_wood_new_ground"


# 物资按阶段需求封顶；丢下再捡、反复合成同一个工具不能刷新窗口。
_MILESTONES = {
    "S0": {**GOALS["S0"].acceptance["items"], "stick": 4},
    "S1": {**GOALS["S1"].acceptance["items"], "cobblestone": 32},
    "S2": {"wool": 3, "bed": 1, "iron_ingot": 2, "shears": 1},
    "S3": {**GOALS["S3"].acceptance["items"], "raw_iron": 9, "iron_ingot": 9, "coal": 12},
    "S4": {**GOALS["S4"].acceptance["items"], "diamond": 3},
    "S5": {"obsidian": 10, "flint_and_steel": 1, "water_bucket": 1, "blaze_rod": 12, "ender_pearl": 24},
    "S6": {"ender_eye": 12},
}


def _s2_shelter_bed(observation: dict) -> bool:
    return (
        dimension_id(observation.get("dimension")) == "minecraft:overworld"
        and _shelter_structurally_ready(observation)
        and _bed_inside(observation)
    )


def s2_wool_recovery_ready(state: dict, observation: dict) -> bool | None:
    """返回 None 时，沿用该目标的常规自动恢复判断。"""
    monitor = state.get("autonomy") or {}
    if (state.get("stage") != "S2" or state.get("status") != "blocked"
            or state.get("block_reason") not in {"budget_recovery_exhausted", "budget_method_attempts", "preemption_budget"}
            or (monitor.get("objective") != "wool" and monitor.get("failed_tool") != "shear_sheep")):
        return None

    previous = state.get("last_observation") or {}
    previous_inventory = previous.get("inventory") or {}
    if (inventory_count(previous_inventory, "wool") >= 3 or inventory_count(previous_inventory, "bed") >= 1
            or _s2_shelter_bed(previous)):
        return None

    watchdog = state.get("progress_watchdog") or {}
    peaks = watchdog.get("milestone_peaks") or {}
    previous_revision = watchdog.get("revision")
    session, revision = observation.get("session_id"), observation.get("revision")
    if (not peaks or not session or type(revision) is not int or type(previous_revision) is not int
            or observation.get("ready") is not True or observation.get("alive") is not True
            or safety_holds_executor(observation)
            or dimension_id(observation.get("dimension")) != "minecraft:overworld"
            or (watchdog.get("session_id") == session and revision <= previous_revision)):
        return False

    inventory = observation.get("inventory") or {}
    return (
        (inventory_count(inventory, "wool") >= 3 and peaks.get("wool", 0) < 3)
        or (inventory_count(inventory, "bed") >= 1 and peaks.get("bed", 0) < 1)
        or (_s2_shelter_bed(observation) and not peaks.get("shelter_bed"))
        or any(inventory_count(inventory, item) >= count > max(peaks.get(item, 0), inventory_count(previous_inventory, item))
               for item, count in (("iron_ingot", 2), ("shears", 1)))
        or _new_wool_search_site(state, observation)
    )


def _new_wool_search_site(state: dict, observation: dict) -> bool:
    access = observation.get("surface_access") or {}
    if (not safe_to_deliberate(observation) or observation.get("overworld_search_hostiles") != []
            or access.get("dry_footing") is not True):
        return False
    origin = (state.get("last_observation") or {}).get("position") or {}
    position = observation["position"]
    if not all(type(origin.get(axis)) in (int, float) and math.isfinite(origin[axis]) for axis in "xz"):
        return False
    x, z = position["x"], position["z"]
    visited = (state.get("progress_watchdog") or {}).get("regions") or []
    return (math.hypot(x - origin["x"], z - origin["z"]) >= 32
            and f"minecraft:overworld:{math.floor(x / 32)}:{math.floor(z / 32)}" not in visited
            and all(math.hypot(x - point["x"], z - point["z"]) >= 24
                    for point in state.get("s2_wool_avoid_positions") or []))


def reopen_s2_survival_window(state: dict, observation: dict, now: float) -> None:
    if s2_wool_recovery_ready(state, observation) is not True:
        return
    budget, monitor = state.get("budget") or {}, state["autonomy"]
    used = (state.get("counters") or {}).get("actions", 0)
    if (budget.get("mode") != "adaptive" or not budget.get("hard_actions")
            or now >= absolute_deadline(state) or max(used, monitor.get("dispatches", 0)) >= budget["hard_actions"]):
        return
    if _new_wool_search_site(state, observation):
        state["s2_wool_search_region"] = int(state.get("s2_wool_search_region", 0)) + 1
    _open_recovery_window(state, monitor, budget, state["progress_watchdog"], "s2_survival_revisit", used, now)
    # 旧地点的失败仍保留。仅清理上次暂停时的连续失败信号，按现有硬预算重评。
    monitor.update(phase="PROGRESSING", incident_open=False, failed_streak=0, recent_routes=[],
                   window_end=used + budget["batch_actions"], window_failures=monitor["ineffective_actions"],
                   window_progress=monitor["verified_progress"])
    state.pop("cognitive_signal", None)


def _progress_evidence(state: dict, observation: dict) -> dict[str, int]:
    stage = state["stage"]
    inventory = observation.get("inventory") or {}
    evidence = {
        "wood_log": min(inventory_count(inventory, "wood_log"), STOCK_TARGETS[stage]["wood_log"]),
        "planks": min(sum(inventory_count(inventory, item) for item in S2_WOOD_BLOCKS), 12),
        "food_stock": min(sum(inventory_count(inventory, item) for item in FOOD_ITEMS), FOOD_TARGETS[stage]),
    }
    for prerequisite, targets in _MILESTONES.items():
        if prerequisite == "S2" and stage != "S2":
            continue
        for item, target in targets.items():
            evidence[item] = min(inventory_count(inventory, item), target)
        if prerequisite == stage:
            break
    if stage == "S2":
        evidence["shelter_material"] = min(40, sum(inventory_count(inventory, item) for item in S2_SHELTER_BLOCKS))
        evidence["sealed_shelter"] = int((observation.get("shelter") or {}).get("sealed") is True)
        evidence["shelter_bed"] = int(_s2_shelter_bed(observation))
    if stage == "S4" or (stage == "S5" and state.get("s5_rebuild_pickaxe")):
        stairs = state.get("s4_mining_stairs") or []
        if stairs:
            y = (stairs[-1].get("bottom") or {}).get("y")
            if type(y) is int:
                evidence["mining_depth"] = max(0, 320 - max(y, S4_TARGET_Y))
    if stage in {"S5", "S6"}:
        if state.get("autonomy"):
            for item, cap in (("feather", 12), ("flint", 12), ("arrow", 48), ("bow", 1), ("string", 3)):
                evidence[item] = min(inventory_count(inventory, item), cap)
        target = "minecraft:the_nether" if stage == "S5" else "minecraft:the_end"
        evidence["target_dimension"] = int(dimension_id(observation.get("dimension")) == target)
    if stage == "S6":
        # 搜索阶段、下探深度与龙血线均由监督器核验回执后入账。
        search = state.get("stronghold_search") or {}
        descent = search.get("descent") or {}
        layers = descent.get("layers_completed") if isinstance(descent, dict) else None
        if type(layers) is int and 0 < layers <= 96:
            evidence["descent_layers"] = layers
        corridor = search.get("corridor") or {}
        cells = corridor.get("visited") if isinstance(corridor, dict) else None
        if isinstance(cells, list) and 1 <= len(cells) <= 256:
            evidence["stronghold_cells"] = len(cells)
        evidence["visible_frames"] = int(search.get("phase") == "frames_found" and
                                         (search.get("scan") or {}).get("line_of_sight") is True)
        health = state.get("s6_lowest_dragon_health")
        if isinstance(health, (float, int)) and 0 < health <= 200:
            evidence["dragon_damage"] = int(200 - health)
    return evidence


_S5_REBUILD_ITEMS = {
    "wood_log", "planks", "food_stock", "stick", "wooden_pickaxe", "stone_pickaxe", "crafting_table",
    "furnace", "raw_iron", "iron_ingot", "coal", "iron_pickaxe", "iron_sword", "shield",
    "bucket", "diamond", "diamond_pickaxe",
}


def observe_s5_rebuild_baseline(state: dict, observation: dict) -> None:
    milestones = _progress_evidence(state, observation)
    state["progress_watchdog"]["s5_rebuild_peaks"] = {name: milestones[name] for name in _S5_REBUILD_ITEMS if name in milestones}


def _extend(state: dict, reason: str, now: float) -> None:
    budget = state["budget"]
    watchdog = state["progress_watchdog"]
    watchdog["action_limit"] = max(watchdog["action_limit"], state["counters"]["actions"] + budget["max_actions"])
    watchdog["last_progress"] = reason
    state["deadline_at"] = max(state["deadline_at"], now + budget["max_elapsed_s"])
    if monitor := state.get("autonomy"):
        state["deadline_at"] = min(state["deadline_at"], monitor["hard_deadline_at"])
        watchdog["action_limit"] = min(watchdog["action_limit"], budget["hard_actions"])


def _record_wool_search_progress(state: dict, pending: dict, receipt: dict, data: dict, now: float) -> None:
    points = s2_wool_search_receipt(pending, data, receipt)
    if not points:
        return
    origin = pending.get("baseline_position")
    if not isinstance(origin, dict) or not all(
        type(origin.get(axis)) in (int, float) and math.isfinite(origin[axis]) for axis in ("x", "z")
    ):
        return

    def chunk(point: dict) -> str:
        return f"{math.floor(point['x'] / 16)},{math.floor(point['z'] / 16)}"

    watchdog = state["progress_watchdog"]
    if "wool_search_chunks" not in watchdog:
        history = [row for row in (state.get("action_history") or []) if row.get("action_id") != pending["action_id"]]
        watchdog["wool_search_chunks"] = list(dict.fromkeys(map(chunk, s2_wool_survey_positions(history, receipt))))
    covered = watchdog["wool_search_chunks"]
    known = set(covered)
    additions = dict.fromkeys(chunk(point) for point in points)
    covered.extend(key for key in additions if key not in known)
    # 起点原地检查只记覆盖。走到新扫过的区块才滚动软窗口，已扫区不能重复记账。
    origin_chunk = chunk(origin)
    if any(key not in known and key != origin_chunk for key in additions) and stage_progress(state, "wool_search_coverage"):
        _extend(state, "wool_search_coverage", now)


def observe_progress(state: dict, observation: dict, now: float) -> None:
    if (state.get("budget") or {}).get("mode") != "adaptive" or state.get("stage") not in GOALS:
        return
    if observation.get("ready") is not True or observation.get("alive") is not True:
        return
    session = observation.get("session_id")
    revision = observation.get("revision")
    if not session or type(revision) is not int:
        return
    watchdog = state.get("progress_watchdog")
    if watchdog and watchdog["session_id"] == session and watchdog["revision"] >= revision:
        return
    milestones = _progress_evidence(state, observation)
    dimension = dimension_id(observation.get("dimension"))
    position = observation.get("position") or {}
    x, z = position.get("x"), position.get("z")
    region = None
    if dimension and all(type(v) in (float, int) and math.isfinite(v) for v in (x, z)):
        region = f"{dimension}:{math.floor(x / 32)}:{math.floor(z / 32)}"
    if watchdog is None:
        state["progress_watchdog"] = {
            "milestone_peaks": milestones, "regions": [region] if region else [],
            "last_site": [dimension, x, z] if region else None, "methods": [], "exploration_credits": 0,
            "action_limit": state["budget"]["max_actions"], "last_progress": "initial_observation",
            "session_id": session, "revision": revision,
        }
        return
    watchdog.update(session_id=session, revision=revision)
    # S5 初次复活后若确实空包，从这次库存记录重建进展，不因死亡本身增加预算。
    death = state.get("last_death_at_action")
    respawn = state.get("pending_respawn") or {}
    if (state["stage"] == "S5" and type(death) is int and 0 <= death <= state["counters"]["actions"]
            and respawn.get("session_id") and type(respawn.get("revision")) is int
            and (session != respawn["session_id"] or revision > respawn["revision"])
            and not watchdog.get("s5_respawn_baseline") and not watchdog.get("s5_rebuild_peaks")
            and dimension == "minecraft:overworld" and observation.get("inventory") == {}
            and _s4_stable_world_id(observation) and not state.get("pending_action")):
        watchdog["s5_respawn_baseline"] = {"death_at_action": death}
        observe_s5_rebuild_baseline(state, observation)
    peaks = watchdog["milestone_peaks"]
    gained = [item for item, count in milestones.items() if count > peaks.get(item, 0)]
    peaks.update({item: milestones[item] for item in gained})
    rebuild = watchdog.get("s5_rebuild_peaks") or {}
    rebuilt = [item for item, count in milestones.items() if item in rebuild and count > rebuild[item]]
    rebuild.update({item: milestones[item] for item in rebuilt})
    for item in dict.fromkeys([*gained, *rebuilt]):
        if stage_progress(state, item):
            watchdog["exploration_credits"] = 0
            _extend(state, ("milestone:" if item in gained else "rebuild:") + item, now)
            break
    if rebuild and (milestones.get("diamond_pickaxe") or dimension == "minecraft:the_nether"):
        watchdog.pop("s5_rebuild_peaks", None)
    # 仅越过区块边界可能只移动了一步；新区域还须有实际水平位移。
    site = watchdog["last_site"]
    if (region and region not in watchdog["regions"] and watchdog["exploration_credits"] < 3
            and not s4_water_layer_ground(state, observation)
            and (site is None or site[0] != dimension or math.hypot(x - site[1], z - site[2]) >= 24)):
        watchdog["regions"].append(region)
        watchdog["last_site"] = [dimension, x, z]
        if not gained and not rebuilt:
            watchdog["exploration_credits"] += 1
            _extend(state, "region:" + region, now)


def _inside_safe_camp(observation: dict) -> bool:
    shelter = observation.get("shelter") or {}
    return (observation.get("ready") is True and observation.get("alive") is True
            and dimension_id(observation.get("dimension")) == "minecraft:overworld"
            and not observation.get("on_fire") and not safety_holds_executor(observation)
            and shelter.get("sealed") is True and shelter.get("inside") is True
            and shelter.get("missing_blocks", 0) == 0 and shelter.get("unsafe_blocks", 0) == 0
            and _s4_stop_cell(shelter.get("position")) is not None)


_HUNT_FOOD = ("beef", "porkchop", "mutton", "chicken", "rabbit")


def s5_saved_food_delivery(state: dict, events: list[dict], now: float) -> tuple[str, float] | None:
    # 旧存档在复活清包后仍按上条命的库存峰值判断。只补认最新一次已验收的空包寻食。
    monitor, watch = state.get("autonomy") or {}, state.get("progress_watchdog") or {}
    budget, prior = state.get("budget") or {}, state.get("last_observation") or {}
    receipts = monitor.get("receipt_ids") or []
    history = state.get("action_history") or []
    death = state.get("last_death_at_action")
    if (state.get("stage") != "S5" or state.get("goal_id") != GOALS["S5"].goal_id
            or budget.get("mode") != "adaptive" or not watch or not receipts or not history
            or watch.get("s5_respawn_baseline") or watch.get("s5_rebuild_peaks") or not state.get("s5_rebuilding_field_gear")
            or type(death) is not int or not 0 <= death < state["counters"]["actions"]
            or monitor.get("reason") != "budget_recovery_exhausted" or monitor.get("objective")
            or monitor.get("review_reason") != "RETRY_EXHAUSTED" or monitor.get("failed_tool") != "hunt_animal"
            or state.get("pending_action") or state.get("unresolved_action") or state.get("cognitive_signal")
            or max(state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]):
        return None
    aid, failed = receipts[-1], history[-1]
    original = failed.get("action_id")
    initial = _fresh_terminal_observation(failed, {}) or {}
    wid = _s4_stable_world_id(prior)
    if (not aid or not original or original != monitor.get("failed_action_id") or original not in receipts[:-1]
            or failed.get("tool") != "hunt_animal" or failed.get("goal_id") != state["goal_id"]
            or failed.get("receipt_confirmed") is not True or failed.get("status") != "partial"
            or initial.get("inventory") != {} or not wid
            or any(_s4_stable_world_id(o) != wid or o.get("alive") is not True or o.get("ready") is not True
                   or dimension_id(o.get("dimension")) != "minecraft:overworld" for o in (initial, prior))
            or not prior.get("session_id") or type(prior.get("revision")) is not int
            or not any(inventory_count(prior.get("inventory") or {}, name) > 0 for name in _HUNT_FOOD)):
        return None
    matching = [e for e in events if (e.get("payload") or {}).get("action_id") == aid
                and e.get("kind") != "goal_action_progress"]
    if [e.get("kind") for e in matching] != ["goal_action_started", "goal_action_finished"]:
        return None
    start, end = (e["payload"] for e in matching)
    began, finished = (e.get("created_at") for e in matching)
    if (start.get("method_key") not in {f"s5:food_contact:{original}", f"s5:food_contact:reacquire:{original}"}
            or start.get("goal_id") != state["goal_id"] or start.get("session_id") != prior["session_id"]
            or type(start.get("revision")) is not int or start["revision"] >= prior["revision"]
            or any(p.get("tool") != "hunt_animal" or p.get("world_id", wid) != wid for p in (start, end))
            or end.get("goal_id", state["goal_id"]) != state["goal_id"]
            or end.get("session_id", prior["session_id"]) != prior["session_id"]
            or end.get("status") != "succeeded" or end.get("condition") != "背包满足"
            or end.get("started", True) is not True or end.get("verified", True) is not True
            or end.get("receipt_confirmed", True) is not True or (end.get("admission") or {}).get("started") is False
            or not all(type(t) in (float, int) and math.isfinite(t) for t in (began, finished))
            or not state["created_at"] <= began <= finished <= now < min(monitor["hard_deadline_at"], finished + budget["max_elapsed_s"])):
        return None
    return aid, finished


def restore_s5_food_delivery(state: dict, world: dict, events: list[dict], now: float) -> bool:
    receipt = s5_saved_food_delivery(state, events, now)
    if not receipt:
        return False
    prior = state["last_observation"]
    if (not world.get("session_id") or _s4_stable_world_id(world) != _s4_stable_world_id(prior)
            or world.get("alive") is not True or world.get("ready") is not True
            or dimension_id(world.get("dimension")) != "minecraft:overworld"
            or type(world.get("revision")) is not int or world["revision"] <= 0
            or (world["session_id"] == prior["session_id"] and world["revision"] <= prior["revision"])
            or not any(all(inventory_count(o.get("inventory") or {}, name) > 0 for o in (prior, world))
                       for name in _HUNT_FOOD)):
        return False
    aid, finished = receipt
    if not stage_progress(state, "food_stock"):
        return False
    state["progress_watchdog"]["s5_respawn_baseline"] = {
        "death_at_action": state["last_death_at_action"], "action_id": aid, "finished_at": finished,
    }
    observe_s5_rebuild_baseline(state, world)
    _extend(state, "rebuild:food_stock", finished)
    return True


def _credit_s5_night_camp(state: dict, observation: dict, action_id: str, finished: float, now: float) -> bool:
    monitor, budget = state.get("autonomy") or {}, state.get("budget") or {}
    watchdog = state.get("progress_watchdog") or {}
    # 只给本阶段首次验收的夜间营地记一次安全进展。用原回执时间，重连不能续期。
    if (state.get("stage") != "S5" or state.get("goal_id") != GOALS["S5"].goal_id or not action_id
            or not monitor or not watchdog or budget.get("mode") != "adaptive" or watchdog.get("s5_night_camp")
            or type(finished) not in (int, float) or not math.isfinite(finished)
            or not _inside_safe_camp(observation)
            or not _s4_stable_world_id(observation) or monitor.get("objective")
            or monitor.get("review_reason") not in (None, "", "STAGNATION", "RECOVERY_FAILED")
            or state.get("cognitive_signal") not in (None, "", "STAGNATION", "RECOVERY_FAILED")
            or max(state["counters"]["actions"], monitor["dispatches"]) >= budget["hard_actions"]
            or not state["created_at"] <= finished <= now < min(monitor["hard_deadline_at"], finished + budget["max_elapsed_s"])):
        return False
    if not stage_progress(state, "s5_night_camp"):
        return False
    watchdog["s5_night_camp"] = {"action_id": action_id, "finished_at": finished}
    state.pop("cognitive_signal", None)
    _extend(state, "s5_night_camp", finished)
    return True


def restore_s5_night_camp(state: dict, world: dict, events: list[dict], now: float) -> bool:
    monitor = state.get("autonomy") or {}
    prior = state.get("last_observation") or {}
    receipts = monitor.get("receipt_ids") or []
    if (monitor.get("reason") != "budget_recovery_exhausted" or not receipts or state.get("pending_action")
            or state.get("unresolved_action") or not _inside_safe_camp(world)
            or not _s4_stable_world_id(world) or _s4_stable_world_id(world) != _s4_stable_world_id(prior)
            or (world.get("shelter") or {}).get("position") != (prior.get("shelter") or {}).get("position")
            or not world.get("session_id") or type(world.get("revision")) is not int
            or type(prior.get("revision")) is not int or not prior.get("session_id")
            or (world["session_id"] == prior["session_id"] and world["revision"] <= prior["revision"])):
        return False
    aid = receipts[-1]
    matching = [e for e in events if (e.get("payload") or {}).get("action_id") == aid
                and e.get("kind") != "goal_action_progress"]
    if len(matching) != 2 or [e["kind"] for e in matching] != ["goal_action_started", "goal_action_finished"]:
        return False
    start, end = (e["payload"] for e in matching)
    began, finished = (e.get("created_at") for e in matching)
    # 天亮自动恢复会覆盖最后一帧的昼夜状态。旧档还要有同任务营地方法和已经历夜晚的记录。
    if (start.get("tool") != "make_shelter" or end.get("tool") != "make_shelter"
            or not str(start.get("method_key") or "").startswith("s5:make_shelter:day:")
            or start.get("goal_id") != state.get("goal_id") or start.get("session_id") != prior["session_id"]
            or type(start.get("revision")) is not int or start["revision"] >= prior["revision"]
            or not all(type(t) in (int, float) and math.isfinite(t) for t in (began, finished))
            or not state["created_at"] <= began <= finished or end.get("status") != "succeeded"
            or end.get("verified", True) is not True or end.get("receipt_confirmed", True) is not True
            or end.get("started", True) is not True or (end.get("admission") or {}).get("started") is False
            or any(p.get("world_id", prior["world_id"]) != prior["world_id"] for p in (start, end))
            or end.get("session_id", prior["session_id"]) != prior["session_id"]
            or end.get("goal_id", state.get("goal_id")) != state.get("goal_id")):
        return False
    if prior.get("is_day") is not False or world.get("is_day") is not False:
        # 若最后一帧已是白天，用派发同一帧的真实夜间观察印证，不能只凭昨晚的标志。
        if state.get("night_required") is not True or not any(
            row.get("receipt_confirmed") is True and row.get("method_key") == start["method_key"]
            and (obs := _fresh_terminal_observation(row, row.get("result_data") or {}))
            and obs.get("world_id") == prior["world_id"] and obs.get("session_id") == start["session_id"]
            and obs.get("revision") == start["revision"] and obs.get("is_day") is False
            for row in state.get("action_history") or []
        ):
            return False
    return _credit_s5_night_camp(state, prior, aid, finished, now)


def _record_handle_ascent(state: dict, pending: dict, receipt: dict, data: dict, now: float) -> None:
    rule, args = pending.get("expected_condition") or {}, pending.get("arguments") or {}
    origin, end = _s4_stop_cell(pending.get("baseline_position")), _s4_stop_cell(receipt.get("position"))
    shelter = _s4_stop_cell((receipt.get("shelter") or {}).get("position"))
    bag, access = receipt.get("inventory") or {}, receipt.get("surface_access") or {}
    rise, world_id = args.get("rise"), _s4_stable_world_id(receipt)
    if (pending.get("goal_id") != "stage:s4" or pending.get("tool") != "strip_mine"
            or not str(pending.get("method_key") or "").startswith("s4:surface_route:shelter_anchor:ascent:")
            or pending.get("status") != "succeeded" or data.get("started") is not True
            or not world_id or world_id != pending.get("baseline_world_id")
            or dimension_id(receipt.get("dimension")) != "minecraft:overworld"
            or not origin or not end or not shelter or type(rise) is not int or not 1 <= rise <= 6
            or rule.get("type") != "min_height" or origin[1] + rise != rule.get("y")
            or end[1] != rule["y"] or end[1] > shelter[1] or access.get("in_water") is True
            or access.get("settled_dry_footing") is not True or safety_holds_executor(receipt)
            or inventory_count(bag, "diamond") < 3 or inventory_count(bag, "stick") >= 2
            or inventory_count(bag, "diamond_pickaxe")):
        return
    # 仅证明返程上升到了新高度，不计作取得木料或完成钻石镐。
    peaks = state["progress_watchdog"].setdefault("s4_supply_heights", {})
    if end[1] > peaks.get(world_id, origin[1]) and stage_progress(state, "s4_supply_ascent"):
        peaks[world_id] = end[1]
        _extend(state, "s4_supply_ascent", now)


def record_action_progress(state: dict, pending: dict, data: dict, now: float, *, verified: bool = False) -> None:
    watchdog = state.get("progress_watchdog")
    if not watchdog or (state.get("budget") or {}).get("mode") != "adaptive" or pending.get("receipt_confirmed") is not True:
        return
    admission = data.get("admission") or pending.get("admission") or {}
    if state.get("autonomy") and isinstance(admission, dict) and admission.get("started") is False:
        return
    receipt = _fresh_terminal_observation(pending, data)
    if not pending.get("tool") or receipt is None or receipt["session_id"] != watchdog["session_id"]:
        return
    revision = receipt.get("revision")
    if receipt.get("ready") is not True or receipt.get("alive") is not True:
        return
    if type(revision) is not int:
        return
    monitor = state.get("autonomy")
    action_id = pending.get("action_id")
    condition = pending.get("expected_condition") or {}
    if condition.get("site") in S4_WATER_LAYER_STEPS and not verified:
        record_terminal(state, pending, receipt, data, verified=False, now=now)
        return
    if state.get("stage") == "S4" and condition.get("site") in S4_RENEWAL_PROGRESS_SITES and not verified:
        # 仍记成功条件未达，但不能把旧终态里的位置和物资当当前进展。
        record_terminal(state, pending, {}, {}, verified=False, now=now)
        return
    if monitor and action_id in monitor.get("method_receipts", {}):
        return
    kelp_recovery = bool(monitor and monitor.get("reason") == "budget_recovery_exhausted"
                         and state["stage"] == "S5" and verified and pending["tool"] == "smelt_batch"
                         and condition.get("site") == S5_CARRIED_KELP)
    progress_before = monitor["verified_progress"] if monitor else 0
    observe_progress(state, receipt, now)
    if monitor and action_id and action_id not in monitor["receipt_ids"]:
        if state["stage"] == "S2":
            _record_wool_search_progress(state, pending, receipt, data, now)
        if (state["stage"] == "S5" and verified and pending.get("goal_id") == GOALS["S5"].goal_id
                and pending["tool"] == "make_shelter" and condition.get("type") == "sealed_camp"
                and pending.get("status") == "succeeded" and data.get("started") is True
                and pending.get("baseline_world_id") == _s4_stable_world_id(receipt)
                and receipt.get("is_day") is False and revision >= watchdog["revision"]):
            _credit_s5_night_camp(state, receipt, action_id, pending.get("camp_terminal_at"), now)
        supply_site = condition.get("site")
        # 堵水没有离开营地。沿原竖井回到干地后，以进水前那次失败的动作 ID 去重。
        if (state["stage"] == "S5" and verified and supply_site == "s5_camp_exit"
                and pending["tool"] == "leave_shelter" and pending.get("status") == "succeeded"
                and condition.get("origin") and watchdog.get("s5_camp_exit_source") != condition["origin"]
                and stage_progress(state, supply_site)):
            watchdog["s5_camp_exit_source"] = condition["origin"]
            _extend(state, supply_site, now)
        if state["stage"] == "S4" and verified:
            _record_handle_ascent(state, pending, receipt, data, now)
        if (state["stage"] == "S4" and verified and supply_site in {
                S4_SURFACE_SUPPLY_EXIT, S4_SURFACE_SUPPLY_ASCENT, S4_SURFACE_WOOD_RELOCATION, "s4_pickaxe_rebuilt_at_portable_table"}
                and stage_progress(state, "s4_surface_supply")):
            if state.get("cognitive_signal") in {"STAGNATION", "RECOVERY_FAILED"}:
                state.pop("cognitive_signal")
            _extend(state, "s4_surface_supply", now)
        if (state["stage"] == "S5" and verified and supply_site in {S5_COVERED_EXIT_ASCENT, S5_DRY_SURFACE_RETREAT}
                and stage_progress(state, supply_site)):
            checkpoint = state.get("cognitive_checkpoint") or {}
            if str(checkpoint.get("original_method") or "").startswith("s5:leave_threat:"):
                state.pop("cognitive_signal", None)
                state.pop("cognitive_checkpoint", None)
            _extend(state, supply_site, now)
        if (state["stage"] == "S5" and verified and supply_site == S5_EMERGENCY_FOOD_EXIT
                and pending["tool"] == "strip_mine" and stage_progress(state, supply_site)):
            _extend(state, supply_site, now)
        if (state["stage"] == "S5" and verified and supply_site == S5_FOOD_REARM
                and pending["tool"] in {"mine_collect", "craft", "explore_mining_site", "make_shelter"}
                and stage_progress(state, supply_site)):
            state.pop("cognitive_signal", None)
            state.pop("cognitive_checkpoint", None)
            if not watchdog.get("s5_rebuild_peaks"):
                observe_s5_rebuild_baseline(state, receipt)
            _extend(state, supply_site, now)
        if kelp_recovery and (monitor["verified_progress"] > progress_before or stage_progress(state, "food_stock")):
            checkpoint = state.get("cognitive_checkpoint") or {}
            if str(checkpoint.get("original_method") or "").startswith(("s5:hunt_animal:", "s5:relocate_material:food:")):
                state.pop("cognitive_signal", None)
                state.pop("cognitive_checkpoint", None)
            _extend(state, "s5_carried_kelp", now)
        if (state["stage"] == "S5" and verified
                and ((supply_site == S5_WOOD_FRONTIER_PROBE and pending["tool"] == "mine_collect")
                     or (supply_site == S5_WOOD_LEDGE_ASCENT and pending["tool"] == "strip_mine")
                     or (supply_site == S5_WOOD_NEW_GROUND and pending["tool"] == "explore_mining_site"))
                and (monitor["verified_progress"] > progress_before or stage_progress(state, "wood_log"))):
            checkpoint = state.get("cognitive_checkpoint") or {}
            if str(checkpoint.get("original_method") or "").startswith("s5:mine_collect:wood_log:"):
                state.pop("cognitive_signal", None)
                state.pop("cognitive_checkpoint", None)
            _extend(state, supply_site, now)
        furnace_incident = condition.get("furnace_incident")
        if state["stage"] == "S5" and (furnace_incident or condition.get("site") == S5_FURNACE_RETREAT):
            if furnace_incident:
                monitor["local_recoveries"] += 1
            if verified and stage_progress(state, "furnace_worksite"):
                if furnace_incident:
                    monitor["verified_local_recoveries"] += 1
                    if state.get("cognitive_signal") == "REPEATED_FAILURE":
                        state.pop("cognitive_signal")
                        checkpoint = state.get("cognitive_checkpoint") or {}
                        if str(checkpoint.get("original_method") or "").startswith("s5:smelt_batch:"):
                            state.pop("cognitive_checkpoint")
                _extend(state, "furnace_worksite", now)
        reason = combat_milestone(state, pending, receipt, data) or fortress_bank_milestone(state, pending, receipt, data)
        if reason:
            method = pending.get("method_key")
            if method:
                # 只重开本方法的连续无效次数。动作数、该方法累计尝试和其它方法保持原账。
                state["counters"].setdefault("method_failures", {})[method] = 0
                monitor.setdefault("method_receipts", {})[action_id] = {"method": method, "progress": reason}
            monitor["verified_progress"] += 1
            monitor.update(phase="PROGRESSING", reason=reason, failed_streak=0, incident_open=False,
                           recent_routes=[], review_reason="")
            watchdog["last_progress"] = reason
            budget = state["budget"]
            watchdog["action_limit"] = min(budget["hard_actions"], max(
                watchdog["action_limit"], state["counters"]["actions"] + budget["batch_actions"]))
            state["deadline_at"] = min(monitor["hard_deadline_at"], max(state["deadline_at"], now + min(300, budget["max_elapsed_s"])))
    record_terminal(state, pending, receipt, data, verified=verified, now=now)
    if condition.get("site") == S5_FURNACE_RETREAT:
        return
    if revision < watchdog["revision"]:
        return
    # 方法名称和参数变化并非游戏进展。只认有实际探查坐标的回执。
    if watchdog["exploration_credits"] >= 3:
        return
    relocation = data.get("relocation") or {}
    attempted = relocation.get("attempted_positions") if isinstance(relocation, dict) else None
    attempted = attempted or data.get("attempted_positions")
    if not isinstance(attempted, list) or not any(
        isinstance(pos, dict) and all(type(pos.get(a)) in (float, int) and math.isfinite(pos[a]) for a in "xyz")
        for pos in attempted
    ):
        return
    method = f"{pending['tool']}:{(pending.get('expected_condition') or {}).get('type', '')}"
    if method not in watchdog["methods"]:
        watchdog["methods"].append(method)
        watchdog["exploration_credits"] += 1
        _extend(state, "survey:" + method, now)
