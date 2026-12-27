from __future__ import annotations

from voxkin.agent.goal_methods import (
    S4_DIAMOND_SEARCH_TOP_Y, S4_DIAMOND_TARGET, S4_MAX_DESCENT_SEGMENTS, S4_ORE_APPROACH, S4_TARGET_Y,
    _fresh_terminal_state, _s4_known_unsupported_landings, _s4_stable_world_id,
)
from voxkin.agent.goals import inventory_count
from voxkin.agent.s4_horizontal_recovery import _cell
from voxkin.agent.s4_water_layer_recovery import _forward, _offset, _probe_ready, _samples, _settled_receipt
from voxkin.agent.step_spec import StepSpec


def _ready(world: dict, world_id: str, feet: dict) -> bool:
    health, food = world.get("health"), world.get("food")
    return bool(_probe_ready(world, world_id, feet) and world.get("on_fire") is False
                and world.get("overworld_search_hostiles") == [] and world.get("container_window_open") is not True
                and type(health) in (int, float) and 12 < health <= 20
                and type(food) in (int, float) and 8 < food <= 20)


def _usable(sample: dict) -> bool:
    support = sample["descent_support"]
    return (_forward(sample) and support["solid"] is True
            and support["name"] not in {"water", "flowing_water", "lava", "flowing_lava", "magma_block"})


def ore_routes(world: dict, state: dict, *, planned_revision: int | None = None) -> dict[str, StepSpec]:
    # 历史回执只证明上次没有取得矿物。每个优先方向都取自本次桥接观察。
    monitor = state.get("autonomy") or {}
    last = (state.get("action_history") or [{}])[-1]
    incident = last.get("action_id")
    data = last.get("result_data") or {}
    terminal = data.get("observation") or {}
    world_id, feet = _s4_stable_world_id(world), _cell(world.get("position"))
    if (state.get("stage") != "S4" or monitor.get("failed_tool") != "mine_collect"
            or not incident or incident != monitor.get("failed_action_id") or incident not in monitor["receipt_ids"]
            or last.get("goal_id") != "stage:s4" or last.get("status") != "partial"
            or data.get("reason") != "harvest_interrupted" or data.get("item") != "diamond"
            or not _fresh_terminal_state(last, "partial", terminal)
            or not world_id or not feet or not S4_TARGET_Y < feet["y"] <= S4_DIAMOND_SEARCH_TOP_Y
            or state.get("s4_descent_segments", 0) >= S4_MAX_DESCENT_SEGMENTS
            or not _settled_receipt(last, data, world, feet, world_id) or not _ready(world, world_id, feet)):
        return {}
    bag = world.get("inventory") or {}
    count = last["baseline_diamond_count"]
    if (not 0 <= count < S4_DIAMOND_TARGET or inventory_count(bag, "diamond_pickaxe")
            or inventory_count(bag, "diamond") != count or inventory_count(terminal["inventory"], "diamond") != count):
        return {}
    revision = world["revision"] if planned_revision is None else planned_revision
    if world["revision"] < revision:
        return {}
    samples = _samples(world, feet)
    avoid = _s4_known_unsupported_landings(world, state)
    headings = [name for name, sample in samples.items()
                if _usable(sample) and _offset(feet, name, -1) not in avoid]
    headings.sort(key=lambda d: (samples[d].get("requires_dig") is not False, d))
    options = {}
    for index, direction in enumerate(headings[:2]):
        depth = min(1 if index == 0 else 4, feet["y"] - S4_TARGET_Y)
        args = {"direction": direction, "shaft": depth, "length": 0, "branches": 0, "branchLength": 1,
                "torchInterval": 0, "y": feet["y"] - depth}
        if avoid:
            args["known_unsupported_landings"] = avoid
        rule = {"type": "s4_depth_reached", "site": S4_ORE_APPROACH, "target_y": args["y"],
                "origin": feet, "world_id": world_id, "session_id": world["session_id"], "revision": revision,
                "incident": incident, "direction": direction, "support": samples[direction]["descent_support"],
                "diamonds": count}
        description = ("先下一级安全阶梯，复查附近矿脉" if index == 0 else f"改走另一方向，沿可返回阶梯下探至多 {depth} 层")
        options["continue_task" if index == 0 else "new_branch"] = StepSpec(
            f"{description}，优先 {direction}，逐格核验净空与支撑", "strip_mine", args, rule,
            retries=0, timeout_s=150, effect_class="non_replayable")
    return options


def ore_dispatch_eligible(rule: dict, world: dict) -> bool:
    feet = rule["origin"]
    if (world.get("session_id") != rule["session_id"] or not _ready(world, rule["world_id"], feet)
            or world["revision"] < rule["revision"] or inventory_count(world["inventory"], "diamond") != rule["diamonds"]
            or inventory_count(world["inventory"], "diamond_pickaxe")):
        return False
    sample = _samples(world, feet).get(rule["direction"])
    return bool(sample and _usable(sample) and sample["descent_support"] == rule["support"])
