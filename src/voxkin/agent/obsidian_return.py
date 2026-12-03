from __future__ import annotations

import math

from voxkin.agent.goals import inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation, _position


def _cell(p):
    return {k: math.floor(p[k]) for k in "xyz"} if _position(p) else None


def _distance(a, b):
    return math.dist(tuple(a[k] for k in "xyz"), tuple(b[k] for k in "xyz"))


def _append(trip, p):
    p = _cell(p)
    if p and _distance(trip["outward"][-1], p) >= 3:
        trip["outward"].append(p)
        del trip["outward"][1:-127]


def record_obsidian_trip(ledger, row, data):
    if (ledger.get("stage") != "S5" or not ledger.get("goal_id") or row.get("goal_id") != ledger["goal_id"] or not row.get("action_id")
            or row.get("receipt_confirmed") is not True or row.get("status") not in {"succeeded", "blocked", "partial", "failed", "preempted"}):
        return
    obs = _fresh_terminal_observation(row, data) or {}
    stand = _cell(obs.get("position"))
    access = obs.get("surface_access")
    if (not stand or obs.get("ready") is not True or obs.get("alive") is not True or not isinstance(access, dict)
            or str(obs.get("dimension")).removeprefix("minecraft:") != "overworld"):
        return
    trip = ledger.get("s5_obsidian_trip")
    inv = obs.get("inventory") or {}
    tool = row.get("tool")
    key = str(row.get("method_key") or "")
    detail = str(row.get("result_detail") or "")
    lost = data.get("reason") == "casting_water_not_reclaimed" or detail.endswith("黑曜石已生成，但没有成功收回水源")
    gathered = (row.get("status") == "succeeded" and not (row.get("arguments") or {}).get("water_only")
                and type(row.get("baseline_obsidian")) is int
                and inventory_count(inv, "obsidian") > row["baseline_obsidian"])
    if tool == "collect_obsidian" and (lost or gathered):
        if (not trip or trip["source_id"] != row["action_id"]) and (not trip or
                float(row.get("started_at") or 0) >= trip.get("started_at", 0)):
            ledger["s5_obsidian_trip"] = {"source_id": row["action_id"], "started_at": float(row.get("started_at") or 0),
                                          "site": stand, "outward": [] if access.get("in_water") else [stand],
                                          "departed": False, "closed": False}
        return
    if not trip or trip["closed"] or access.get("in_water") or row.get("started_at", 0) < trip["started_at"]:
        return
    # 浇铸失败时人物可能站在水中，只记得这里有矿。随后实际站过的邻近岸边才作回程终点。
    if not trip["outward"]:
        if _distance(trip["site"], stand) > 5:
            return
        trip["outward"].append(stand)
    if key.startswith("s5:water_surface:") and tool in {"goto", "strip_mine", "safe_descend"} and not inventory_count(inv, "water_bucket"):
        # 记录实际终止站位；目标坐标、计划高度和被拒绝执行的动作不能作脚印。
        _append(trip, row.get("baseline_position"))
        _append(trip, stand)
        trip["departed"] = len(trip["outward"]) > 1
    if tool == "collect_obsidian" and trip["departed"] and inventory_count(inv, "water_bucket"):
        trip.setdefault("refill", stand)
    if key.startswith("s5:obsidian_return:") and data.get("reason") == "obsidian_return_unreachable":
        trip["closed"] = True
    if (tool == "collect_obsidian" and inventory_count(inv, "water_bucket") and _distance(stand, trip["outward"][0]) <= 5
            and "静止岩浆源耗尽" in detail):
        trip["closed"] = True


def restore_obsidian_trip(ledger, events):
    # 旧账本保留失败动作。成功的上行段只在任务事件中保留了已验收的三维出口目标。
    # 这些出口代表曾走到其两格内，回去时仍须通过当前地形重新检查。
    for row in ledger.get("action_history") or []:
        record_obsidian_trip(ledger, row, row.get("result_data") or {})
    trip = ledger.get("s5_obsidian_trip")
    if not trip or trip["closed"] or not trip["departed"]:
        return
    exits = {}
    for event in events():
        payload = event.get("payload") or {}
        if event.get("created_at", 0) < trip["started_at"] or not payload.get("action_id"):
            continue
        if (event["kind"] == "goal_action_started" and payload.get("goal_id") == ledger.get("goal_id")
                and str(payload.get("method_key")).startswith("s5:water_surface:") and payload.get("tool") == "goto"
                and payload.get("session_id") and _position(payload.get("arguments"))):
            level = str(payload["method_key"]).rsplit(":exit:", 1)
            if len(level) == 2 and level[1].lstrip("-").isdigit():
                exits[payload["action_id"]] = (payload["arguments"], int(level[1]))
            else:
                exits[payload["action_id"]] = (payload["arguments"], None)
        if event["kind"] in {"goal_method_condition_missing", "goal_action_finished"} and payload.get("tool") == "goto" and payload["action_id"] in exits:
            target, low = exits[payload["action_id"]]
            # 旧 goto 可能在同列搭柱。这里只记录当时看见并尝试过的出口列；
            # 是否真有旧柱、可回走的台阶和下方原通道，由现场碰撞与实体动作验证。
            if low is not None and 2 <= target["y"] - low <= 32:
                columns = trip.setdefault("old_exits", [])
                if not any((c["x"], c["z"]) == (target["x"], target["z"]) for c in columns):
                    columns.append({"x": target["x"], "z": target["z"], "low": low, "high": target["y"]})
        if (event["kind"] == "goal_action_finished" and payload.get("status") == "succeeded"
                and payload.get("tool") == "goto" and payload["action_id"] in exits):
            _append(trip, exits.pop(payload["action_id"])[0])


def next_obsidian_waypoint(trip, state):
    if not trip or trip["closed"] or not trip["departed"]:
        return None
    feet = _cell(state.get("position"))
    if not feet or str(state.get("dimension")).removeprefix("minecraft:") != "overworld":
        return None
    route = trip["outward"]
    if _distance(feet, route[0]) <= 3:
        return route[0]
    # 回程只向原工作面消费脚印。矿道弯折时不能反复选刚刚走过的上一段。
    last = min(trip.get("return_index", len(route) - 1), len(route) - 1)
    index = (last if trip.get("refill") and _distance(feet, trip["refill"]) <= 6 else
             min(range(last + 1), key=lambda i: _distance(feet, route[i])))
    while index > 0 and _distance(feet, route[index]) <= 3:
        index -= 1
    trip["return_index"] = index
    return route[index]
