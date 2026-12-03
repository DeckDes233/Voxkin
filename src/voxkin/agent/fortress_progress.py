from __future__ import annotations

import math


def _cell(value: object) -> tuple[int, int, int] | None:
    if isinstance(value, dict):
        value = [value.get(k) for k in "xyz"]
    if isinstance(value, list) and len(value) == 3 and all(type(n) is int for n in value):
        return tuple(value)
    return None


def _bank(values: object) -> list[tuple]:
    if not isinstance(values, list) or not 1 <= len(values) <= 32:
        return []
    cells = []
    for value in values:
        p = _cell(value)
        if not p or p in cells or (cells and not any(
                abs(p[0] - x) + abs(p[2] - z) == 1 and abs(p[1] - y) <= 1 for x, y, z in cells)):
            return []
        cells.append(p)
    return cells


def _crossing(row: dict, visited: set) -> tuple[list, list] | None:
    departure, arrival = _bank(row.get("departure")), _bank(row.get("arrival"))
    landed = _cell(row.get("landed"))
    if (not departure or len(arrival) < 2 or landed != arrival[0] or landed not in visited
            or not set(departure).isdisjoint(arrival)):
        return None
    supports = row.get("supports")
    if not isinstance(supports, list) or not 1 <= len(supports) <= 24:
        return None
    previous = departure[0]
    seen = set(departure) | set(arrival)
    for support in supports:
        if not isinstance(support, list) or len(support) != 4 or support[3] not in (
                "cobblestone", "cobbled_deepslate", "basalt", "netherrack"):
            return None
        p = _cell(support[:3])
        if not p:
            return None
        tile = (p[0], p[1] + 1, p[2])
        if tile in seen or tile[1] != previous[1] or abs(tile[0] - previous[0]) + abs(tile[2] - previous[2]) != 1:
            return None
        seen.add(tile)
        previous = tile
    if landed[1] != previous[1] or abs(landed[0] - previous[0]) + abs(landed[2] - previous[2]) != 1:
        return None
    return departure, arrival


def fortress_bank_milestone(state: dict, pending: dict, obs: dict, data: dict) -> str:
    if (state.get("stage") != "S5" or pending.get("tool") != "raid_fortress"
            or (pending.get("arguments") or {}).get("scout_only") is not True
            or str(obs.get("dimension")).removeprefix("minecraft:") != "the_nether"):
        return ""
    evidence = data.get("fortress_evidence")
    if not isinstance(evidence, dict) or not isinstance(evidence.get("route"), dict):
        return ""
    route = evidence["route"]
    rows = route.get("crossings")
    if (evidence.get("dimension") != "minecraft:the_nether" or route.get("dimension") != "minecraft:the_nether"
            or not isinstance(rows, list) or not 1 <= len(rows) <= 4 or not isinstance(route.get("visited"), list)):
        return ""
    origin = _cell(route.get("origin"))
    baseline = pending.get("baseline_position")
    if (not origin or not isinstance(baseline, dict) or not all(
            type(baseline.get(a)) in (float, int) and math.isfinite(baseline[a]) for a in "xyz")
            or math.dist(origin, tuple(baseline[a] for a in "xyz")) > 1.8):
        return ""
    ledger = state["autonomy"].setdefault("fortress_banks", {"credits": 0, "cells": []})
    if ledger["credits"] >= 3:
        return ""
    itinerary = [_cell(p) for p in route["visited"][-24:]]
    visited = set(itinerary)
    known = {tuple(p) for p in ledger["cells"]}
    surveyed = (pending.get("arguments") or {}).get("surveyed")
    for p in surveyed[:128] if isinstance(surveyed, list) else ():
        if isinstance(p, dict) and all(type(p.get(a)) in (float, int) and math.isfinite(p[a]) for a in "xyz"):
            known.add(tuple(math.floor(p[a]) for a in "xyz"))
    added = False
    observed = set()
    for row in rows:
        crossing = _crossing(row, visited) if isinstance(row, dict) else None
        if not crossing:
            continue
        departure, arrival = crossing
        previous_stops = itinerary[:itinerary.index(arrival[0])]
        if known.isdisjoint(arrival) and set(arrival).isdisjoint(previous_stops):
            added = True
        known.update(departure)
        known.update(arrival)
        observed.update(departure)
        observed.update(arrival)
    if added:
        ledger["credits"] += 1
        # 仅持久化回读过的两岸，传入的路线记忆仍由原账本持有。
        ledger["cells"] = [list(p) for p in sorted({tuple(p) for p in ledger["cells"]} | observed)]
        return "fortress_new_bank"
    return ""
