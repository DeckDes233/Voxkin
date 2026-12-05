from __future__ import annotations

import math
from dataclasses import replace
from itertools import combinations

from voxkin.agent.goal_methods import FOOD_ITEMS, S2_WOOD_BLOCKS, _danger_now, _hunt_closing, _nearby_crafting_table, early_craft, has_furnace
from voxkin.agent.goals import inventory_count
from voxkin.agent.runner import StepSpec
from voxkin.bridge.protocol import safety_holds_executor


# 储备是一次采集的软目标；验收保留当前阶段的硬缺口，避免为了囤货卡住进度。
STOCK_TARGETS = {
    "S0": {"wood_log": 8},
    "S1": {"wood_log": 12, "stone": 32},
    "S2": {"wood_log": 12, "stone": 32},
    "S3": {"wood_log": 16, "stone": 32, "iron_ore": 24, "coal_ore": 16},
    "S4": {"wood_log": 16, "stone": 32, "iron_ore": 12, "coal_ore": 16, "diamond_ore": 6},
    "S5": {"wood_log": 16, "stone": 32, "iron_ore": 8, "coal_ore": 16},
    "S6": {"wood_log": 16, "stone": 32, "coal_ore": 16},
}
FOOD_TARGETS = {"S0": 8, "S1": 8, "S2": 8, "S3": 12, "S4": 16, "S5": 24, "S6": 24}
# 配方铁锭数、穿戴后护甲值。
IRON_ARMOR = {"chestplate": (8, 6), "leggings": (7, 5), "boots": (4, 2), "helmet": (5, 2)}


def supports_resource_policy(state: dict) -> bool:
    # 老 Bridge 没有声明资源观察时，保持原动作参数兼容，不发送新采集合同。
    return isinstance(state.get("resource_sites"), dict)


def batch_resource_step(stage: str, step: StepSpec, state: dict) -> StepSpec:
    if not supports_resource_policy(state):
        return step
    slots = state.get("inventory_free_slots")
    if isinstance(slots, (int, float)) and slots < 2:
        return step
    if isinstance(state.get("health"), (int, float)) and state["health"] <= 10:
        return step
    if step.tool != "mine_collect" or "night_wood_day" in step.verify:
        return step
    block = str(step.arguments.get("block") or "")
    resource = "wood_log" if block.endswith("_log") else block.replace("deepslate_", "")
    if block == "deepslate":
        resource = "stone"
    target = STOCK_TARGETS.get(stage, {}).get(resource, 0)
    minimum = int(step.arguments.get("count") or 1)
    inventory = state.get("inventory") or {}
    if resource == "iron_ore":
        target = max(0, target - inventory_count(inventory, "iron_ingot"))
    if resource == "wood_log":
        planks = sum(inventory_count(inventory, name) for name in inventory if name.endswith("_planks"))
        target = max(0, target - planks // 4)
    if target <= minimum:
        return step
    return replace(step, arguments={**step.arguments, "count": target, "minimum_count": minimum},
                   description=f"{step.description}，顺路补足后续储备（最低 {minimum}，目标 {target}）")


def _s5_armor_opportunity(state: dict, ledger: dict) -> tuple[StepSpec, str] | None:
    inventory = state.get("inventory") or {}
    worn = state.get("armor_slots")
    if (not isinstance(worn, dict) or not IRON_ARMOR.keys() <= worn.keys()
            or inventory_count(inventory, "blaze_rod") >= 12
            or (state.get("health") or 0) < 16 or (state.get("food") or 0) < 18
            or state.get("on_fire") or _danger_now(state) or state.get("overworld_mining_hostiles") != []
            or state.get("weather") == "thunder" or _hunt_closing(state)
            or (state.get("surface_access") or {}).get("dry_footing") is not True
            or (state.get("surface_access") or {}).get("in_water")):
        return None
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    empty = [slot for slot in IRON_ARMOR if worn[slot] is None]
    if not empty:
        return None
    for slot in empty:
        if any(name.endswith(f"_{slot}") and inventory_count(inventory, name) for name in inventory):
            key = f"supply:armor:equip:{slot}"
            if failures.get(key):
                return None
            return StepSpec("出征前穿上背包里的护甲", "equip_armor", {},
                            {"type": "armor_slot", "slot": slot}, timeout_s=30, effect_class="replan"), key
    if not (_nearby_crafting_table(state) or inventory_count(inventory, "crafting_table")):
        return None
    # 为尚缺的出征装备留铁。只使用现成铁料、炉子和余煤，保留一份燃料做饭。
    reserve = int(not inventory_count(inventory, "flint_and_steel")) + int(not inventory_count(inventory, "shield"))
    if not any(inventory_count(inventory, f"{tier}_pickaxe") for tier in ("iron", "diamond", "netherite")):
        reserve += 3
    if not any(inventory_count(inventory, f"{tier}_sword") for tier in ("iron", "diamond", "netherite")):
        reserve += 2
    if not any(inventory_count(inventory, name) for name in ("bucket", "water_bucket", "lava_bucket")):
        reserve += 3
    ingots = inventory_count(inventory, "iron_ingot")
    fuels = ("coal", "charcoal")
    spare_fuel = max(0, sum(inventory_count(inventory, fuel) for fuel in fuels) - 1)
    furnace = has_furnace(inventory, nearby_owned=state.get("nearby_owned_furnace"))
    usable_raw = min(inventory_count(inventory, "raw_iron"), spare_fuel * 8) if furnace else 0
    surplus = ingots + usable_raw - reserve
    if surplus < min(IRON_ARMOR[slot][0] for slot in empty):
        return None
    # 最多 15 种组合。11 锭能做护腿和靴子，共 7 点，比单做 6 点的胸甲更划算。
    best, best_protection, best_cost = (), 0, 0
    for size in range(1, len(empty) + 1):
        for slots in combinations(empty, size):
            cost = sum(IRON_ARMOR[slot][0] for slot in slots)
            protection = sum(IRON_ARMOR[slot][1] for slot in slots)
            if cost <= surplus and (protection, -cost) > (best_protection, -best_cost):
                best, best_protection, best_cost = slots, protection, cost
    slot = best[0]
    if ingots < IRON_ARMOR[slot][0]:
        key = "supply:armor:smelt"
        if failures.get(key):
            return None
        count = min(8, usable_raw, best_cost + reserve - ingots)
        fuel = max(fuels, key=lambda name: inventory_count(inventory, name))
        return StepSpec("顺手熔炼现有生铁制甲", "smelt_batch",
                        {"item": "raw_iron", "count": count, "output": "iron_ingot", "fuel": fuel},
                        {"type": "inventory", "items": {"iron_ingot": ingots + count}},
                        timeout_s=150, effect_class="replan"), key
    item, key = f"iron_{slot}", f"supply:armor:craft:{slot}"
    if failures.get(key):
        return None
    return StepSpec("用出征装备之外的余铁制甲", "craft", {"item": item, "count": 1},
                    {"type": "armor_slot", "slot": slot, "item": item, "allow_carried": True},
                    timeout_s=75, effect_class="replan"), key


def _discard_exit_just_failed(state: dict, ledger: dict) -> bool:
    history = ledger.get("action_history") or []
    last = history[-1] if history else {}
    if last.get("tool") not in {"discard_rubble", "discard_junk"} or last.get("status") != "blocked" or not last.get("receipt_confirmed"):
        return False
    data = last.get("result_data") or {}
    if data.get("reason") != "discard_route_unavailable" and "附近没有已观察的干燥路线离开掉落物" not in str(last.get("result_detail")):
        return False
    old = data.get("observation") or {}
    if (not state.get("session_id") or old.get("session_id") != state["session_id"]
            or state.get("dimension") != old.get("dimension")):
        return False
    before, now = old.get("time"), state.get("time")
    if type(before) is not int or type(now) is not int or (now - before) % 24000 > 60:
        return False
    # 同一落脚点没有离开掉落物的干路，换丢另一种材料也不能使它可走。
    feet, previous = state.get("position") or {}, old.get("position") or {}
    return all(isinstance(feet.get(a), (int, float)) and isinstance(previous.get(a), (int, float))
               and abs(feet[a] - previous[a]) < 0.35 for a in "xyz")


def _discard_junk_opportunity(state: dict, ledger: dict, dimension: str, slots: object) -> tuple[StepSpec, str] | None:
    candidates = state["resource_sites"].get("discardable_junk")
    health = state.get("health")
    if (not isinstance(candidates, list) or not candidates or type(slots) is not int or not 0 <= slots <= 2
            or dimension not in {"overworld", "the_nether"} or type(health) not in (int, float) or not health >= 14
            or state.get("on_fire") or _danger_now(state) or safety_holds_executor(state)
            or (state.get("shelter") or {}).get("inside") is True
            or (state.get("surface_access") or {}).get("in_water") or _discard_exit_just_failed(state, ledger)):
        return None
    threats = state.get("nether_mining_hostiles" if dimension == "the_nether" else "overworld_mining_hostiles")
    feet = state.get("position") or {}
    if threats != [] or not all(type(feet.get(a)) in (int, float) and math.isfinite(feet[a]) for a in "xz"):
        return None
    area = f"{dimension}:{math.floor(feet['x'] / 16)}:{math.floor(feet['z'] / 16)}"
    failures = (ledger.get("counters") or {}).get("method_failures") or {}
    for item in candidates:
        if not isinstance(item, str) or not item:
            continue
        key = f"supply:discard_junk:{area}:{item}"
        if failures.get(key):
            continue
        return StepSpec("清理一组低优先级物品，为目标掉落物腾出背包格", "discard_junk", {"item": item},
                        {"type": "inventory_free_slots", "min": slots + 1}, retries=0, timeout_s=30,
                        effect_class="replan"), key
    return None


def choose_supply_opportunity(stage: str, state: dict, ledger: dict) -> tuple[StepSpec, str] | None:
    if not supports_resource_policy(state):
        return None
    if stage == "S2" and isinstance(state.get("health"), (int, float)) and state["health"] <= 10:
        return None
    inventory = state.get("inventory") or {}
    slots = state.get("inventory_free_slots")
    dimension = str(state.get("dimension") or "").removeprefix("minecraft:")
    clear_junk = _discard_junk_opportunity(state, ledger, dimension, slots)
    if clear_junk:
        return clear_junk
    if dimension == "the_nether" and any(
            isinstance(threat.get("distance"), (int, float)) and threat["distance"] <= 6
            for threat in (state.get("nether_mining_hostiles") or []) if isinstance(threat, dict)):
        return None
    if (dimension == "the_nether" and stage == "S5" and inventory_count(inventory, "blaze_rod") < 12
            and (int(ledger.get("method_index", 0)) < 8 or ledger.get("s5_fortress_approach_required"))
            and any(inventory_count(inventory, pick) for pick in ("diamond_pickaxe", "iron_pickaxe", "stone_pickaxe"))):
        # 侦察时新挖的岩石会立即占满空格。等发现要塞或需要补做矿镐，再为目标物品腾位置。
        return None
    if (stage in {"S3", "S4", "S5", "S6"} and dimension in {"overworld", "the_nether"}
            and isinstance(slots, int) and slots <= 2 and (state.get("health") or 0) >= 14
            and not (state.get("executor") or {}).get("safety_active")
            and not (state.get("surface_access") or {}).get("in_water")):
        # 只暂存大宗采矿副产物，保留两组建造材料。空间以存箱后背包实际空格验收。
        item = max(("cobblestone", "cobbled_deepslate", "netherrack", "blackstone", "basalt"),
                   key=lambda name: inventory_count(inventory, name))
        surplus = inventory_count(inventory, item) - 128
        wood = any((name.endswith("_planks") and n >= 8) or (name.endswith(("_log", "_stem")) and n >= 2)
                   for name, n in inventory.items() if isinstance(n, int))
        site = state.get("position") or {}
        discard_blocked = _discard_exit_just_failed(state, ledger)
        if (not discard_blocked and dimension == "the_nether" and slots <= 1 and surplus >= 128 and not inventory_count(inventory, "chest")
                and not state["resource_sites"].get("chests") and all(isinstance(site.get(a), (int, float)) for a in "xz")):
            key = f"supply:discard_rubble:{int(site['x'] // 16)}:{int(site['z'] // 16)}:{item}"
            if not any(a.get("method_key") == key and a.get("status") != "rejected_before_start"
                       for a in ledger.get("action_history", [])):
                return StepSpec("丢出过量石料，为下界的掉落物留出背包空间", "discard_rubble", {"item": item},
                                {"type": "inventory_free_slots", "min": 2}, timeout_s=30, effect_class="replan"), key
        if (surplus >= 128 and all(isinstance(site.get(axis), (int, float)) for axis in "xz")
                and (inventory_count(inventory, "chest") or state["resource_sites"].get("chests") or
                     (wood and (inventory_count(inventory, "crafting_table") or state.get("nearby_crafting_table"))))):
            key = f"supply:store_rubble:{dimension}:{int(site['x'] // 16)}:{int(site['z'] // 16)}:{item}:{surplus // 64}"
            if not ((ledger.get("counters") or {}).get("method_failures") or {}).get(key):
                return StepSpec("把多余的采矿石料存箱，留出目标物品的位置", "store_items",
                                {"item": item, "count": surplus, "range": 5,
                                 "place_if_missing": True, "craft_if_missing": True},
                                {"type": "inventory_free_slots", "min": slots + 2}, timeout_s=100,
                                effect_class="replan"), key
        surface = state.get("surface_access") or {}
        safe_surface = (dimension == "overworld" and state.get("overworld_mining_hostiles") == []
                        and (surface.get("connected_land") or (surface.get("sky_light") or 0) >= 12))
        safe_nether = dimension == "the_nether" and state.get("nether_mining_hostiles") == []
        if (stage in {"S5", "S6"} and slots <= 1 and not ledger.get("stronghold_search")
                and (safe_surface or safe_nether)
                and all(isinstance(site.get(axis), (int, float)) for axis in "xz")
                and sum(inventory_count(inventory, name) for name in ("cobblestone", "cobbled_deepslate", "dirt")) >= 64):
            separate_stacks = {}
            for name in ("granite", "diorite", "andesite", "basalt", "blackstone", "netherrack"):
                count = inventory_count(inventory, name)
                if count:
                    separate_stacks[name] = count
                if len(separate_stacks) >= 4 - slots:
                    break
            area = f"{int(site['x'] // 16)}:{int(site['z'] // 16)}"
            key = f"supply:store_mixed_rubble:{area}"
            failures = (ledger.get("counters") or {}).get("method_failures") or {}
            can_stash = (inventory_count(inventory, "chest") or state["resource_sites"].get("chests") or
                         (wood and (inventory_count(inventory, "crafting_table") or state.get("nearby_crafting_table"))))
            if separate_stacks and can_stash and not failures.get(key):
                free_target = slots + len(separate_stacks)
                return StepSpec("把不同种类的多余石料存箱，为目标掉落物留位置", "store_items",
                                {"items": separate_stacks, "range": 5, "place_if_missing": True, "craft_if_missing": True},
                                {"type": "inventory_free_slots", "min": free_target}, timeout_s=100,
                                effect_class="replan"), key
            if not discard_blocked:
                for item in separate_stacks:
                    key = f"supply:discard_mixed_rubble:{area}:{item}"
                    if not failures.get(key):
                        return StepSpec("腾出一个拾取格，保留其他建造方块", "discard_rubble",
                                        {"item": item, "mixed_reserve": True},
                                        {"type": "inventory_free_slots", "min": slots + 1}, timeout_s=40,
                                        effect_class="replan"), key
    if dimension != "overworld":
        return None
    if stage == "S6" and ledger.get("stronghold_search"):
        return None
    health = state.get("health")
    if not isinstance(health, (int, float)) or health <= 10 or state.get("is_day") is not True:
        return None
    if (state.get("shelter") or {}).get("inside") is True:
        return None
    if isinstance(slots, (int, float)) and slots < 2:
        return None
    sites = state["resource_sites"]
    attempted = ledger.setdefault("supply_sites_attempted", [])
    food = sum(inventory_count(inventory, name) for name in FOOD_ITEMS)
    food_target = FOOD_TARGETS.get(stage, 12)
    if (state.get("food") or 0) < 12 and food:
        return None
    planting = sites.get("oak_planting_site")
    if (stage in {"S1", "S2", "S3"} and planting and inventory_count(inventory, "oak_sapling")
            and (state.get("food") or 0) >= 14 and not (state.get("executor") or {}).get("safety_active")
            and "plant_oak" not in attempted):
        # 各阶段顺手种一棵，人在附近时自然生长。补木仍以实际取得的原木验收。
        attempted.append("plant_oak")
        return StepSpec("在身旁的见天泥土上种一棵橡树，留下可再采的木源", "place_block",
                        {"block": "oak_sapling", **planting}, {"type": "always"}, retries=0, timeout_s=15,
                        effect_class="replan"), "supply:plant_oak"
    if (stage == "S3" and not inventory_count(inventory, "iron_pickaxe") and (state.get("food") or 0) >= 14
            and (state.get("surface_access") or {}).get("connected_land") is True
            and "before_iron_wood" not in attempted and not (state.get("executor") or {}).get("safety_active")):
        logs = inventory_count(inventory, "wood_log")
        boards = sum(int(n) for item, n in inventory.items() if item.endswith("_planks"))
        # 六块木板做盾，其余木料留给井下的工具柄。
        if logs * 4 + boards < 10 and inventory_count(inventory, "stick") < 7:
            attempted.append("before_iron_wood")
            return StepSpec("下矿前在附近补两根原木，备盾牌和镐柄", "mine_collect",
                            {"block": "wood_log", "range": 48, "count": logs + 2, "surface_wood": True},
                            {"type": "inventory", "items": {"wood_log": logs + 2}}, timeout_s=90,
                            effect_class="replan"), "supply:before_iron_wood"
    water = sites.get("water_source")
    if (stage in {"S4", "S5"} and water and inventory_count(inventory, "bucket")
            and not inventory_count(inventory, "water_bucket") and not (state.get("executor") or {}).get("safety_active")):
        key = "water:" + _site_key(water)
        if key not in attempted:
            attempted.append(key)
            del attempted[:-128]
            return StepSpec("从岸边把空桶装满，留作浇铸黑曜石", "fill_water_bucket", {"range": 4},
                            {"type": "inventory", "items": {"water_bucket": 1}}, timeout_s=45, effect_class="replan"), "supply:" + key
    if food < food_target and inventory_count(inventory, "wheat") >= 3:
        if not inventory_count(inventory, "crafting_table"):
            return early_craft(inventory, "crafting_table"), "supply:bread:table"
        amount = min(food_target - food, inventory_count(inventory, "wheat") // 3)
        return StepSpec("将储备麦子制成旅途面包", "craft", {"item": "bread", "count": amount},
                        {"type": "inventory", "items": {"bread": inventory_count(inventory, "bread") + amount}},
                        timeout_s=60, effect_class="replan"), "supply:bread"
    if food < food_target and inventory_count(inventory, "hay_block"):
        amount = min(inventory_count(inventory, "hay_block"), (food_target - food + 2) // 3, 7)
        return StepSpec("将干草储备拆成麦子", "craft", {"item": "wheat", "count": amount * 9},
                        {"type": "inventory", "items": {"wheat": inventory_count(inventory, "wheat") + amount * 9}},
                        timeout_s=60, effect_class="replan"), "supply:wheat"
    if stage == "S5":
        armor = _s5_armor_opportunity(state, ledger)
        if armor:
            return armor
    bed_target = 0 if inventory_count(inventory, "bed") or state.get("nearby_beds") else 1
    targets = {"iron_ingot": 16, "diamond": 3, "iron_pickaxe": 1, "iron_sword": 1,
               "iron_helmet": 1, "iron_chestplate": 1, "iron_leggings": 1, "iron_boots": 1,
               "obsidian": 10}
    candidates = []
    if food < food_target:
        candidates.extend(sites.get("hay") or [])
    if bed_target:
        candidates.extend(sites.get("beds") or [])
    if food < food_target or any(inventory_count(inventory, item) < count for item, count in targets.items()):
        candidates.extend(sites.get("chests") or [])
    fresh = [p for p in candidates if _site_key(p) not in attempted]
    if fresh:
        # 一次机会搜索覆盖当前视野；失败或空箱后回到基础路线，不在同一点空转。
        attempted.extend(_site_key(p) for p in fresh)
        del attempted[:-128]
        return StepSpec("利用村庄床、箱中物资和干草补足旅途储备", "loot_village",
                        {"targets": targets, "bed_count": bed_target, "food_target": food_target,
                         "range": 32, "max_search_steps": 0,
                         "avoid_positions": [p for p in attempted if p not in {_site_key(s) for s in fresh}]},
                        {"type": "always"}, retries=0, timeout_s=250, effect_class="replan"), "supply:village:" + _site_key(fresh[0])
    # 铁傀儡是可替代的取铁机会，仅在有武器、垫脚材料和真实目标时选择。
    blocks = max(inventory_count(inventory, name) for name in ("dirt", "cobblestone", "cobbled_deepslate", "stone", *S2_WOOD_BLOCKS))
    weapon = any(count and name.endswith(("_sword", "_axe")) for name, count in inventory.items())
    if stage in {"S3", "S4", "S5"} and (state.get("food") or 0) >= 12 and inventory_count(inventory, "iron_ingot") < 12 and blocks >= 3 and weapon:
        for golem in sites.get("golems") or []:
            key = f"golem:{state.get('session_id')}:{golem.get('id')}"
            if key in attempted:
                continue
            attempted.append(key)
            return StepSpec("确认三格高台后击打铁傀儡并拾取铁锭", "harvest_iron_golem",
                            {"entity_id": golem["id"]},
                            {"type": "inventory", "items": {"iron_ingot": inventory_count(inventory, "iron_ingot") + 1}},
                            retries=0, timeout_s=180, effect_class="replan"), "supply:" + key
    return None


def _site_key(site: dict) -> str:
    return f"{int(site['x'])},{int(site['y'])},{int(site['z'])}"
