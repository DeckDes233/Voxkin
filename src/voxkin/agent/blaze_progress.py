from __future__ import annotations

import math

from voxkin.agent.recovery_evidence import _fresh_terminal_observation


def _point(value: object, *, cell: bool = False) -> tuple | None:
    if not isinstance(value, dict):
        return None
    coords = tuple(value.get(axis) for axis in "xyz")
    types = (int,) if cell else (float, int)
    return coords if all(type(n) in types and math.isfinite(n) for n in coords) else None


def _approach(combat: dict, pending: dict, obs: dict) -> tuple | None:
    move = combat.get("last_approach")
    if not isinstance(move, dict) or type(move.get("target_id")) is not int or move["target_id"] < 0:
        return None
    start = _point(combat.get("start"), cell=True)
    end = _point(combat.get("end"), cell=True)
    before, after = (_point(move.get(key), cell=True) for key in ("from", "to"))
    target = _point(move.get("target"))
    baseline, actual = _point(pending.get("baseline_position")), _point(obs.get("position"))
    if not all((start, end, before, after, target, baseline, actual)):
        return None
    if (math.dist(start, baseline) > 1.8 or math.dist(end, actual) > 1.8 or math.dist(after, end) > 1
            or abs(before[0] - after[0]) + abs(before[2] - after[2]) != 1 or abs(before[1] - after[1]) > 1):
        return None
    route = combat.get("visited")
    if not isinstance(route, list) or len(route) > 96:
        return None
    visited = [start, *(_point(p, cell=True) for p in route)]
    if (before, after) not in zip(visited, visited[1:]):
        return None
    # 以同一个实测目标位置核对两个站位，避免把烈焰人主动靠近当作角色的进展。
    def distance(foot: tuple) -> float:
        return math.dist((foot[0] + 0.5, foot[1], foot[2] + 0.5), target)
    old, new = distance(before), distance(after)
    for name, computed in (("distance_before", old), ("distance_after", new)):
        declared = move.get(name)
        if type(declared) not in (float, int) or not math.isclose(declared, computed, abs_tol=0.05):
            return None
    band = next((radius for radius in (4, 8, 16) if new <= radius), None)
    if band is None or new >= old or distance(start) <= band:
        return None
    return move["target_id"], band, after


def combat_milestone(state: dict, pending: dict, obs: dict, data: dict) -> str:
    combat = data.get("blaze_combat")
    monitor = state.get("autonomy")
    if (not monitor or state.get("stage") != "S5" or pending.get("tool") != "collect_blaze_rods"
            or not isinstance(combat, dict) or str(obs.get("dimension")).removeprefix("minecraft:") != "the_nether"):
        return ""
    ledger = monitor.setdefault("blaze", {"peak_rods": 0, "credits": 0, "hits": [], "deaths": [],
                                          "approaches": {}, "stances": []})
    peak = state["progress_watchdog"]["milestone_peaks"].get("blaze_rod", 0)
    if peak > ledger["peak_rods"]:
        ledger.update(peak_rods=peak, credits=0)
    if ledger["credits"] >= 6:
        return ""
    session = obs["session_id"]
    reason = ""
    for kind, total, ids in (("hits", "confirmed_hits", "hit_target_ids"),
                             ("deaths", "confirmed_deaths", "death_target_ids")):
        targets, count = combat.get(ids), combat.get(total)
        if (not isinstance(targets, list) or type(count) is not int or not 0 < len(targets) <= min(12, count)
                or not all(type(target) is int and target >= 0 for target in targets)):
            continue
        for target in targets:
            key = f"{session}:{target}"
            if key not in ledger[kind]:
                ledger[kind].append(key)
                reason = "blaze_hit" if kind == "hits" else "blaze_death"
    approach = _approach(combat, pending, obs)
    if approach:
        target, band, after = approach
        key = f"{session}:{target}"
        stance = list(after)
        if band < ledger["approaches"].get(key, 100) and stance not in ledger["stances"]:
            ledger["approaches"][key] = band
            ledger["stances"].append(stance)
            reason = reason or "blaze_approach"
    if reason:
        ledger["credits"] += 1
    return reason


def restore_combat_method_retries(state: dict) -> None:
    monitor = state.get("autonomy")
    if state.get("stage") != "S5" or not monitor or "method_receipts" in monitor:
        return
    journal = monitor["method_receipts"] = {}
    if not (monitor.get("blaze") or {}).get("credits"):
        return
    # 使用旧存档已有的完整实体/站位账本校对回放；缺行或归属不清时保留原预算。
    peaks = {"blaze_rod": 0}
    replay = {"stage": "S5", "autonomy": {"replaying": True}, "progress_watchdog": {"milestone_peaks": peaks}}
    receipts = {}
    methods = {}
    for row in state.get("action_history") or []:
        if (row.get("tool") != "collect_blaze_rods" or row.get("receipt_confirmed") is not True
                or row.get("status") not in {"partial", "blocked", "failed"} or not row.get("method_key")
                or not row.get("action_id") or row["action_id"] in receipts):
            continue
        data = row.get("result_data") or {}
        obs = _fresh_terminal_observation(row, data)
        if (not obs or obs.get("ready") is not True or obs.get("alive") is not True
                or (data.get("admission") or row.get("admission") or {}).get("started") is False):
            continue
        rods = (obs.get("inventory") or {}).get("blaze_rod", 0)
        if type(rods) is not int:
            return
        peaks["blaze_rod"] = max(peaks["blaze_rod"], rods)
        reason = combat_milestone(replay, row, obs, data)
        entry = receipts[row["action_id"]] = {"method": row["method_key"], "counted": True}
        if reason:
            entry["progress"] = reason
        methods.setdefault(row["method_key"], []).append(row["action_id"])
    if replay["autonomy"].get("blaze") != monitor["blaze"]:
        return
    counters = state["counters"]
    failures = counters.get("method_failures") or {}
    for method, ids in methods.items():
        if failures.get(method) != len(ids):
            continue
        last = max((i for i, aid in enumerate(ids) if receipts[aid].get("progress")), default=-1)
        if last < 0:
            continue
        failures[method] = len(ids) - last - 1
        journal.update({aid: receipts[aid] for aid in ids})
        limit = state["budget"]["max_attempts_per_method"]
        checkpoint = state.get("cognitive_checkpoint") or {}
        facts = checkpoint.get("facts") or {}
        cause_matches = (facts["failed_action_id"] in ids if facts.get("failed_action_id")
                         else checkpoint.get("original_method") == method)
        if (len(ids) >= limit > failures[method] and method == monitor.get("last_method")
                and cause_matches and state.get("cognitive_signal") == "RETRY_EXHAUSTED"
                and facts.get("interrupt") == "RETRY_EXHAUSTED"):
            state.pop("cognitive_signal")
            if monitor.get("review_reason") == "RETRY_EXHAUSTED":
                monitor["review_reason"] = ""
