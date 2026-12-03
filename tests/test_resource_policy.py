from copy import deepcopy
from dataclasses import replace

import pytest

from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS
from voxkin.agent.resource_policy import batch_resource_step, choose_supply_opportunity
from voxkin.agent.runner import StepSpec, Verifier
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def test_full_mining_inventory_stores_excess_before_collecting_new_drops():
    state = world(cobblestone=640, diamond_pickaxe=1, diamond=3, oak_log=15, crafting_table=1)
    state.update(inventory_free_slots=0, is_day=False)
    step, key = choose_supply_opportunity("S5", state, {})
    assert step.tool == "store_items"
    assert step.arguments == {"item": "cobblestone", "count": 512, "range": 5,
                              "place_if_missing": True, "craft_if_missing": True}
    assert step.verify == {"type": "inventory_free_slots", "min": 2}
    assert choose_supply_opportunity("S5", state, {"counters": {"method_failures": {key: 1}}}) is None
    state["inventory_free_slots"] = 6
    assert choose_supply_opportunity("S5", state, {}) is None


def test_slot_pressure_discards_observed_junk_before_storing_building_material():
    state = world(cobblestone=384, chest=1, acacia_sapling=4)
    state.update(inventory_free_slots=1, overworld_mining_hostiles=[], surface_access={"covered_footing": True})
    state["resource_sites"]["discardable_junk"] = ["acacia_sapling"]

    step, key = choose_supply_opportunity("S4", state, {})
    assert step.tool == "discard_junk" and step.arguments == {"item": "acacia_sapling"}
    assert step.verify == {"type": "inventory_free_slots", "min": 2}
    assert choose_supply_opportunity("S4", state, {"counters": {"method_failures": {key: 1}}})[0].tool == "store_items"
    assert choose_supply_opportunity("S4", {**state, "inventory_free_slots": 3}, {}) is None


def test_junk_is_skipped_with_an_unobserved_or_dangerous_exit():
    state = world(rotten_flesh=4)
    state.update(inventory_free_slots=0, overworld_mining_hostiles=[])
    state["resource_sites"]["discardable_junk"] = ["rotten_flesh"]
    assert choose_supply_opportunity("S5", state, {})[0].tool == "discard_junk"
    failed_exit = {"tool": "discard_junk", "status": "blocked", "receipt_confirmed": True,
                   "result_data": {"reason": "discard_route_unavailable", "observation": deepcopy({**state, "time": 100})}}
    assert choose_supply_opportunity("S5", {**state, "time": 105}, {"action_history": [failed_exit]}) is None
    assert choose_supply_opportunity("S5", {**state, "overworld_mining_hostiles": None}, {}) is None
    state["overworld_mining_hostiles"] = [{"name": "creeper", "distance": 3}]
    assert choose_supply_opportunity("S5", state, {}) is None


def test_full_nether_inventory_preserves_wood_and_avoids_repeated_drops_in_one_chunk():
    state = world(basalt=384, oak_planks=4, diamond=3)
    state.update(dimension="the_nether", inventory_free_slots=0)
    step, key = choose_supply_opportunity("S5", state, {})
    assert step.tool == "discard_rubble" and step.arguments == {"item": "basalt"}
    assert step.verify == {"type": "inventory_free_slots", "min": 2}
    state["inventory"]["diamond_pickaxe"] = 1
    assert choose_supply_opportunity("S5", state, {"method_index": 7}) is None
    assert choose_supply_opportunity("S5", state, {"method_index": 8})[0].tool == "discard_rubble"
    state["nether_mining_hostiles"] = [{"name": "blaze", "distance": 1.4}]
    assert choose_supply_opportunity("S5", state, {"method_index": 8}) is None
    state["nether_mining_hostiles"] = []
    ledger = {"action_history": [{"method_key": key, "status": "succeeded"}]}
    assert choose_supply_opportunity("S5", state, ledger) is None
    state["resource_sites"]["chests"] = [{"x": 1, "y": 64, "z": 1}]
    assert choose_supply_opportunity("S5", state, {"method_index": 8})[0].tool == "store_items"
    state["resource_sites"]["chests"] = []
    state["inventory"]["basalt"] = 128
    assert choose_supply_opportunity("S5", state, {}) is None


def test_ranged_preparation_can_store_mixed_rock_without_losing_building_reserve():
    state = world(cobblestone=128, granite=64, diorite=12, andesite=25, basalt=20, oak_log=2, crafting_table=1)
    state.update(inventory_free_slots=1, surface_access={"connected_land": True}, overworld_mining_hostiles=[])

    step, key = choose_supply_opportunity("S5", state, {})
    assert step.arguments["items"] == {"granite": 64, "diorite": 12, "andesite": 25}
    assert step.verify == {"type": "inventory_free_slots", "min": 4}
    fallback, _ = choose_supply_opportunity("S5", state, {"counters": {"method_failures": {key: 1}}})
    assert fallback.tool == "discard_rubble" and fallback.arguments == {"item": "granite", "mixed_reserve": True}
    state["inventory"].pop("oak_log")
    assert choose_supply_opportunity("S5", state, {})[0].tool == "discard_rubble"
    state["overworld_mining_hostiles"] = [{"name": "spider", "distance": 3}]
    assert choose_supply_opportunity("S5", state, {}) is None


def test_full_nether_inventory_can_clear_a_mixed_stack_before_collection():
    state = world(cobblestone=192, basalt=64, blackstone=32, diamond_pickaxe=1)
    state.update(dimension="the_nether", inventory_free_slots=0, nether_mining_hostiles=[])
    assert choose_supply_opportunity("S5", state, {"method_index": 7}) is None
    step, _ = choose_supply_opportunity("S5", state, {"method_index": 8})
    assert step.tool == "discard_rubble"
    assert step.arguments == {"item": "basalt", "mixed_reserve": True}
    assert step.verify == {"type": "inventory_free_slots", "min": 1}
    state["nether_mining_hostiles"] = [{"name": "blaze", "distance": 5}]
    assert choose_supply_opportunity("S5", state, {"method_index": 8}) is None


@pytest.mark.parametrize("legacy", [False, True])
def test_blocked_discard_exit_applies_to_other_materials_until_the_site_changes(legacy):
    state = world(cobblestone=192, basalt=64, blackstone=32, diamond_pickaxe=1)
    state.update(dimension="the_nether", time=23999, inventory_free_slots=0, nether_mining_hostiles=[])
    failure = {"tool": "discard_rubble", "status": "blocked", "receipt_confirmed": True,
               "result_data": {"observation": deepcopy(state)}}
    if legacy:
        failure["result_detail"] = "动作 discard_rubble 执行失败: 附近没有已观察的干燥路线离开掉落物"
    else:
        failure["result_data"]["reason"] = "discard_route_unavailable"
    ledger = {"method_index": 8, "action_history": [failure]}
    state["time"] = 2
    assert choose_supply_opportunity("S5", state, ledger) is None
    state["resource_sites"]["chests"] = [{"x": 1, "y": 64, "z": 0}]
    assert choose_supply_opportunity("S5", state, ledger)[0].tool == "store_items"
    state["resource_sites"] = {}
    state["position"]["x"] += 2
    assert choose_supply_opportunity("S5", state, ledger)[0].tool == "discard_rubble"
    state["position"]["x"] -= 2
    state["time"] = 61
    assert choose_supply_opportunity("S5", state, ledger)[0].tool == "discard_rubble"


def test_visible_water_fills_a_bucket_after_s3_only_once_per_source():
    state = world(bucket=1)
    state["resource_sites"]["water_source"] = {"x": 1, "y": 63, "z": 0}
    ledger = {}
    assert choose_supply_opportunity("S3", state, ledger) is None
    step, _ = choose_supply_opportunity("S4", state, ledger)
    assert step.tool == "fill_water_bucket"
    assert choose_supply_opportunity("S4", state, ledger) is None


def test_early_stock_plants_one_available_sapling_without_counting_wood():
    state, ledger = world(oak_sapling=3), {}
    soil = {"x": 2, "y": 64, "z": 0}
    state["resource_sites"]["oak_planting_site"] = soil
    step, _ = choose_supply_opportunity("S1", state, ledger)
    assert step.tool == "place_block" and step.arguments == {"block": "oak_sapling", **soil}
    assert choose_supply_opportunity("S1", state, ledger) is None
    assert state["inventory"] == {"oak_sapling": 3}


def test_prepares_wood_for_shield_and_spare_handles_once_before_entering_mine():
    state = world(oak_log=1, oak_planks=2, stick=3)
    state["surface_access"] = {"connected_land": True}
    ledger = {}
    step, _ = choose_supply_opportunity("S3", state, ledger)
    assert step.arguments["count"] == 3
    assert choose_supply_opportunity("S3", state, ledger) is None
    state["inventory"]["oak_log"] = 3
    assert choose_supply_opportunity("S3", state, {}) is None


def world(**inventory):
    return {"dimension": "overworld", "health": 20, "food": 20, "is_day": True,
            "resource_sites": {}, "inventory_free_slots": 10, "inventory": inventory,
            "position": {"x": 0, "y": 64, "z": 0}, "shelter": {"inside": False},
            "alive": True, "ready": True, "session_id": "supply", "revision": 1,
            "executor": {"safety_active": False, "active_action_id": None}}


def armor_camp(**inventory):
    state = world(**{"raw_iron": 8, "coal": 17, "furnace": 1, "iron_sword": 1, "diamond_pickaxe": 1,
                     "bucket": 1, "shield": 1, "crafting_table": 1, **inventory})
    state.update(time=4000, overworld_mining_hostiles=[], surface_access={"dry_footing": True},
                 armor_slots=dict.fromkeys(("chestplate", "leggings", "boots", "helmet")))
    return state


def test_s5_surplus_iron_preserves_ignition_and_verifies_equipment_slot():
    state, ledger, verifier = armor_camp(), {}, Verifier()
    inv = state["inventory"]
    smelt, key = choose_supply_opportunity("S5", state, ledger)
    assert smelt.arguments == {"item": "raw_iron", "count": 8, "output": "iron_ingot", "fuel": "coal"}
    assert choose_supply_opportunity("S5", state, {"counters": {"method_failures": {key: 1}}}) is None
    inv.update(raw_iron=0, iron_ingot=8, coal=16)
    assert verifier.check(smelt.verify, state)[0]
    craft, _ = choose_supply_opportunity("S5", state, ledger)
    assert craft.tool == "craft" and craft.arguments == {"item": "iron_leggings", "count": 1}
    assert not verifier.check(craft.verify, state)[0]
    inv.update(iron_ingot=1, iron_leggings=1)
    assert verifier.check(craft.verify, state)[0]
    equip, _ = choose_supply_opportunity("S5", state, ledger)
    assert equip.tool == "equip_armor"
    state["armor_slots"]["helmet"] = "iron_helmet"
    assert not verifier.check(equip.verify, state)[0]
    del inv["iron_leggings"]
    state["armor_slots"]["leggings"] = "iron_leggings"
    assert verifier.check(craft.verify, state)[0] and verifier.check(equip.verify, state)[0]
    assert choose_supply_opportunity("S5", state, ledger) is None


def test_s5_blank_slots_and_surplus_govern_armor_choice():
    state = armor_camp(raw_iron=0, iron_ingot=8, flint_and_steel=1, furnace=0, coal=0)
    assert choose_supply_opportunity("S5", state, {})[0].arguments == {"item": "iron_chestplate", "count": 1}
    state["armor_slots"]["chestplate"] = "leather_chestplate"
    assert choose_supply_opportunity("S5", state, {})[0].arguments == {"item": "iron_leggings", "count": 1}
    state["inventory"]["leather_boots"] = 1
    assert choose_supply_opportunity("S5", state, {})[0].verify == {"type": "armor_slot", "slot": "boots"}
    state["inventory"].update(leather_boots=0, bucket=0, shield=0, iron_sword=0, diamond_pickaxe=0)
    assert choose_supply_opportunity("S5", state, {}) is None

    state = armor_camp(raw_iron=0, iron_ingot=11, flint_and_steel=1)
    assert choose_supply_opportunity("S5", state, {})[0].arguments["item"] == "iron_leggings"
    state["armor_slots"]["leggings"] = "iron_leggings"
    state["inventory"]["iron_ingot"] -= 7
    assert choose_supply_opportunity("S5", state, {})[0].arguments["item"] == "iron_boots"


@pytest.mark.parametrize("change", [
    {"on_fire": True}, {"is_day": False}, {"time": 11500}, {"weather": "thunder"}, {"health": 10}, {"food": 12},
    {"dimension": "the_nether"}, {"armor_slots": {}}, {"overworld_mining_hostiles": None},
    {"overworld_mining_hostiles": [{"name": "creeper"}]}, {"executor": {"safety_active": True}},
    {"surface_access": {"dry_footing": True, "in_water": True}},
    {"shelter": {"inside": True}}, {"inventory_free_slots": 1},
])
def test_s5_armor_skips_unobserved_or_unsafe_worksite(change):
    state = armor_camp()
    state.update(change)
    assert choose_supply_opportunity("S5", state, {}) is None


@pytest.mark.parametrize("inventory", [{"raw_iron": 3}, {"coal": 1}, {"furnace": 0},
                                      {"crafting_table": 0}, {"blaze_rod": 12}])
def test_s5_armor_never_gathers_extra_inputs(inventory):
    assert choose_supply_opportunity("S5", armor_camp(**inventory), {}) is None


@pytest.mark.asyncio
async def test_s5_supervisor_reconciles_smelt_craft_and_worn_armor(tmp_path):
    state = armor_camp(raw_iron=7, flint_and_steel=1)
    store = TaskStore(tmp_path / "armor.db")
    store.initialize()
    task = store.create_task("S5 armor", "S5")
    goal = replace(GOALS["S5"], budget=replace(GOALS["S5"].budget, max_actions=3))
    calls = []

    async def dispatch(tool, args, timeout_s=0, **kwargs):
        calls.append(tool)
        inv = state["inventory"]
        if tool == "smelt_batch":
            assert args["count"] == 7 and args["fuel"] == "coal"
            inv.update(raw_iron=0, iron_ingot=7, coal=16)
        elif tool == "craft":
            assert args == {"item": "iron_leggings", "count": 1}
            inv.update(iron_ingot=0, iron_leggings=1)
        elif tool == "equip_armor":
            del inv["iron_leggings"]
            state["armor_slots"]["leggings"] = "iron_leggings"
        else:
            pytest.fail(tool)
        state["revision"] += 1
        return ActionResult(kwargs["action_id"], True, status="succeeded", data={"observation": deepcopy(state)})

    try:
        supervisor = GoalSupervisor(goal, store, dispatch, lambda: state)
        result = await supervisor.run(task.id)
        assert calls == ["smelt_batch", "craft", "equip_armor"]
        assert result["status"] == "blocked" and result["block_reason"] == "budget_actions"
        receipts = [row["payload"] for row in store.events(task.id) if row["kind"] == "goal_action_finished"]
        assert [(r["tool"], r["status"]) for r in receipts] == [(tool, "succeeded") for tool in calls]
        assert supervisor.state["last_observation"]["armor_slots"]["leggings"] == "iron_leggings"
    finally:
        store.close()


def test_bulk_stock_preserves_hard_requirement_and_accounts_for_existing_refined_material():
    step = StepSpec("补铁", "mine_collect", {"block": "iron_ore", "count": 3},
                    {"type": "inventory", "items": {"raw_iron": 3}}, effect_class="replan")
    batched = batch_resource_step("S3", step, world(iron_ingot=8))
    assert batched.arguments == {"block": "iron_ore", "count": 16, "minimum_count": 3}
    assert batched.verify == step.verify
    state = world()
    state["inventory_free_slots"] = 1
    assert batch_resource_step("S3", step, state) == step
    state.pop("resource_sites")
    assert batch_resource_step("S3", step, state) == step


def test_village_is_attempted_once_then_existing_task_can_continue():
    state = world()
    state["resource_sites"] = {"chests": [{"name": "chest", "x": 10, "y": 64, "z": 0}]}
    ledger = {}
    step, key = choose_supply_opportunity("S2", state, ledger)
    assert step.tool == "loot_village" and step.arguments["food_target"] == 8
    assert step.arguments["max_search_steps"] == 0
    assert choose_supply_opportunity("S2", state, ledger) is None
    assert key.startswith("supply:village:")


def test_hay_and_wheat_use_recipe_yields_and_existing_food():
    state = world(hay_block=2, bread=2, crafting_table=1)
    step, _ = choose_supply_opportunity("S2", state, {})
    assert step.arguments == {"item": "wheat", "count": 18}
    state["inventory"] = {"wheat": 18, "bread": 2, "crafting_table": 1}
    step, _ = choose_supply_opportunity("S2", state, {})
    assert step.arguments == {"item": "bread", "count": 6}
    assert step.verify["items"]["bread"] == 8


def test_golem_requires_observation_weapon_blocks_and_food_and_is_not_repeated():
    state = world(iron_sword=1, dirt=3)
    state["resource_sites"] = {"golems": [{"id": 9, "x": 3, "y": 64, "z": 0}]}
    ledger = {}
    step, _ = choose_supply_opportunity("S3", state, ledger)
    assert step.tool == "harvest_iron_golem" and step.arguments == {"entity_id": 9}
    assert choose_supply_opportunity("S3", state, ledger) is None
    state["inventory"]["dirt"] = 2
    assert choose_supply_opportunity("S3", state, {}) is None


@pytest.mark.asyncio
async def test_supervisor_uses_bulk_wood_and_continues_after_empty_village(tmp_path):
    state = world()
    state["resource_sites"] = {"chests": [{"name": "chest", "x": 10, "y": 64, "z": 0}]}
    calls = []
    store = TaskStore(tmp_path / "supply.db")
    store.initialize()
    task = store.create_task("S0 resource policy", "S0")

    async def dispatch(tool, args, timeout_s=0, **kwargs):
        calls.append((tool, args))
        status = "succeeded"
        inv = state["inventory"]
        if tool == "loot_village":
            status = "partial"
        elif tool == "mine_collect":
            assert args["count"] == 8 and args["minimum_count"] < 8
            # 储备未满，但已拿到当前木工具和工作台所需材料。
            inv["oak_log"] = args["minimum_count"]
        elif tool == "craft":
            if args["item"] == "oak_planks":
                consumed = (args["count"] + 3) // 4
                assert inv["oak_log"] >= consumed
                inv["oak_log"] -= consumed
                inv["oak_planks"] = inv.get("oak_planks", 0) + consumed * 4
            else:
                # 这里仅验证监督器路由；配方扣料连续流程由 early_progression 覆盖。
                inv[args["item"]] = inv.get(args["item"], 0) + args["count"]
        else:
            raise AssertionError(tool)
        state["revision"] += 1
        return ActionResult(kwargs["action_id"], True, status=status, data={"observation": deepcopy(state)})

    result = await GoalSupervisor(GOALS["S0"], store, dispatch, lambda: state).run(task.id)
    assert result["status"] == "done", result
    assert sum(tool == "loot_village" for tool, _ in calls) == 1
    assert any(tool == "mine_collect" for tool, _ in calls)
    store.close()

def test_bulk_stock_never_truncates_multistack_hard_target(monkeypatch):
    from voxkin.agent.resource_policy import STOCK_TARGETS
    monkeypatch.setitem(STOCK_TARGETS, "S3", {"iron_ore": 100})
    step = StepSpec("补铁", "mine_collect", {"block": "iron_ore", "count": 90},
                    {"type": "inventory", "items": {"raw_iron": 90}}, effect_class="replan")
    result = batch_resource_step("S3", step, world())
    assert result.arguments["count"] == 100
    assert result.arguments["minimum_count"] == 90
    assert result.verify == step.verify
