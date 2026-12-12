from __future__ import annotations

import math

from voxkin.agent.goal_methods import _danger_now, _nearby_crafting_table
from voxkin.agent.goals import dimension_id, inventory_count
from voxkin.agent.recovery_evidence import _fresh_terminal_observation
from voxkin.agent.runner import StepSpec


STATION_CRAFT_RECOVERY = "station_craft_recovery"
OVERWORLD = "minecraft:overworld"

# 仅核验阶段策略使用且需要 3×3 工作台的配方。其它物品仍交给原策略。
_TABLE_RECIPES = {
    "wooden_pickaxe": {"planks": 3, "stick": 2},
    "wooden_sword": {"planks": 2, "stick": 1},
    "stone_pickaxe": {"stone_material": 3, "stick": 2},
    "stone_sword": {"stone_material": 2, "stick": 1},
    "iron_pickaxe": {"iron_ingot": 3, "stick": 2},
    "iron_sword": {"iron_ingot": 2, "stick": 1},
    "diamond_pickaxe": {"diamond": 3, "stick": 2},
    "furnace": {"stone_material": 8},
    "bucket": {"iron_ingot": 3},
    "shield": {"planks": 6, "iron_ingot": 1},
    "iron_helmet": {"iron_ingot": 5},
    "iron_chestplate": {"iron_ingot": 8},
    "iron_leggings": {"iron_ingot": 7},
    "iron_boots": {"iron_ingot": 4},
    "bow": {"stick": 3, "string": 3},
    "bread": {"wheat": 3},
    "bowl": {"planks": 3},
}


def _cell(value: object, *, exact: bool = False) -> tuple[int, int, int] | None:
    if not isinstance(value, dict):
        return None
    coordinates = tuple(value.get(axis) for axis in "xyz")
    if exact:
        return coordinates if all(type(number) is int for number in coordinates) else None
    if all(type(number) in (int, float) and math.isfinite(number) for number in coordinates):
        return tuple(math.floor(number) for number in coordinates)
    return None


def station_craft_evidence(checkpoint: dict, world: dict) -> dict | None:
    plan = world.get("station_reposition")
    if not isinstance(plan, dict):
        return None
    origin, target = (_cell(plan.get(point), exact=True) for point in ("origin", "target"))
    if (origin is None or target is None or _cell(world.get("position")) != origin
            or target[1] != origin[1] or abs(target[0] - origin[0]) + abs(target[2] - origin[2]) != 1
            or dimension_id(world.get("dimension")) != OVERWORLD or not world.get("world_id")
            or not world.get("session_id") or type(world.get("revision")) is not int
            or _nearby_crafting_table(world) or _danger_now(world)
            or world.get("on_fire") or world.get("overworld_mining_hostiles")
            or (world.get("surface_access") or {}).get("in_water")):
        return None

    history = checkpoint.get("action_history") or []
    fault_id = (checkpoint.get("autonomy") or {}).get("failed_action_id")
    failed = next((entry for entry in reversed(history)
                   if entry.get("action_id") == fault_id or not fault_id
                   and entry.get("tool") != "observe" and entry.get("status") != "rejected_before_start"), {})
    data = failed.get("result_data") or {}
    diagnostics = data.get("placement_diagnostics") or {}
    terminal = _fresh_terminal_observation(failed, data)
    if (failed.get("tool") != "craft" or failed.get("goal_id") != checkpoint.get("goal_id")
            or failed.get("status") not in {"blocked", "failed"} or failed.get("receipt_confirmed") is not True
            or not failed.get("action_id") or not failed.get("method_key") or failed.get(STATION_CRAFT_RECOVERY)
            or data.get("phase") != "placement_no_target" or data.get("started") is not True
            or diagnostics.get("station_reposition_attempted") is True
            or failed.get("baseline_world_id") != world["world_id"]
            or not terminal or terminal.get("world_id") != world["world_id"]
            or dimension_id(terminal.get("dimension")) != OVERWORLD or _cell(terminal.get("position")) != origin
            or (terminal["session_id"] == world["session_id"] and world["revision"] < int(terminal["revision"]))):
        return None
    key = station_craft_method(failed["method_key"])
    if key in (checkpoint.get("station_craft_attempts") or {}):
        return None
    return {
        "failed_action_id": failed["action_id"],
        "original_method": failed["method_key"],
        "arguments": failed.get("arguments"),
        "condition": failed.get("expected_condition"),
        "site": {"origin": dict(plan["origin"]), "target": dict(plan["target"])},
    }


def station_craft_method(original_method: str) -> str:
    return original_method + ":station_reposition"


def station_craft_step_matches(step: StepSpec, evidence: dict, world: dict) -> bool:
    item = step.arguments.get("item")
    count = step.arguments.get("count", 1)
    recipe = _TABLE_RECIPES.get(item)
    inventory = world.get("inventory")
    if (step.tool != "craft" or step.arguments != evidence["arguments"] or step.verify != evidence["condition"]
            or not recipe or type(count) is not int or count < 1 or not isinstance(inventory, dict)
            or not inventory_count(inventory, "crafting_table")):
        return False
    targets = step.verify.get("items") or {}
    if (step.verify.get("type") != "inventory" or type(targets.get(item)) is not int
            or inventory_count(inventory, item) >= targets[item]):
        return False
    materials = {
        "planks": sum(inventory_count(inventory, name) for name in inventory if name.endswith("_planks")),
        "stone_material": sum(inventory_count(inventory, name)
                              for name in ("cobblestone", "blackstone", "cobbled_deepslate")),
    }
    operations = math.ceil(count / 4) if item == "bowl" else count
    return all(materials.get(material, inventory_count(inventory, material)) >= needed * operations
               for material, needed in recipe.items())
