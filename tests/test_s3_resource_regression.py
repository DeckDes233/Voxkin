import pytest

from voxkin.agent.goal_methods import choose_early_action, choose_s3_preflight_action, choose_s3_resource_action


def test_s3_leaves_a_confirmed_small_pocket_by_a_short_stair():
    state = _s3_state({"stone_pickaxe": 1})
    state["surface_access"] = {"connected_land": True, "sky_light": 15}
    entry = {"tool": "explore_mining_site", "arguments": {"connected_route": True},
             "status": "blocked", "receipt_confirmed": True, "result_data": {
                 "relocation": {"origin": dict(state["position"]), "attempted_positions": []}}}
    ledger = {"s3_low_oxygen_relocation_required": True, "s3_relocation_failed": True, "action_history": [entry]}
    step = choose_s3_resource_action(state, ledger)
    assert step.tool == "strip_mine" and step.arguments == {"rise": 2}
    entry["result_data"]["relocation"]["attempted_positions"].append(dict(state["position"]))
    assert choose_s3_resource_action(state, ledger).arguments["connected_route"]


def test_s3_tries_a_dry_surface_relocation_after_a_confirmed_unsupported_iron_stair():
    state = _s3_state({"stone_pickaxe": 1})
    state.update(session_id="paper", revision=221, ready=True, alive=True,
                 surface_access={"dry_footing": True, "sky_light": 14})
    data = {"reason": "no_safe_stair", "observation": state,
            "candidates": [{"reason": "unsupported", "loaded": True, "name": "air"}] * 4}
    stair = {"action_id": "stair", "tool": "strip_mine", "arguments": {"target": "iron_ore"},
             "status": "blocked", "receipt_confirmed": True, "session_id": "paper", "revision": 217,
             "result_data": data}
    ledger = {"s3_ore_no_progress": 1, "s3_ore_expose_used": 1, "action_history": [stair],
              "last_s3_mining_failure": {"action_id": "stair", "data": data}}
    step = choose_s3_resource_action(state, ledger)
    assert step.tool == "explore_mining_site" and step.verify["type"] == "s3_mining_relocation"
    assert step.arguments == {"min_distance": 16, "avoid_positions": [], "surface_route": True,
                              "connected_route": True, "allow_supported_drop": True}

    ended = {**state, "revision": 225}
    ledger["action_history"].append({
        **stair, "action_id": "attempted", "tool": step.tool, "arguments": step.arguments, "revision": 221,
        "expected_condition": step.verify, "result_data": {"relocation": {"origin": state["position"]},
                                                          "observation": ended},
    })
    assert choose_s3_resource_action(ended, ledger).tool == "strip_mine"
    assert choose_s3_resource_action({**state, "session_id": "other"}, ledger).tool == "strip_mine"


def _s3_state(inventory: dict[str, int]) -> dict:
    return {
        "dimension": "overworld",
        "position": {"x": -33.5, "y": 73.9, "z": 130.5},
        "health": 20,
        "food": 18,
        "is_day": True,
        "inventory": inventory,
        "shelter": {
            "position": {"x": -34, "y": 72, "z": 130},
            "size": 4,
            "inside": False,
            "sealed": False,
        },
        "executor": {"safety_active": False},
    }


def test_s3_recovers_known_iron_from_its_safe_furnace_before_mining_more():
    state = _s3_state({"raw_iron": 1, "stone_pickaxe": 1})
    state.update(session_id="paper", nearby_owned_furnace=True, nearby_owned_furnace_work={
        "item": "raw_iron", "count": 8, "position": {"x": -65, "y": 63, "z": 27},
    })
    step = choose_s3_resource_action(state, {})
    assert step.tool == "smelt_batch" and step.arguments["recover_owned"] is True
    assert step.verify["items"] == {"iron_ingot": 1}
    assert choose_s3_preflight_action(state, {}) == (False, step)
    method = step.verify["furnace_recovery_method"]
    assert choose_s3_resource_action(state, {"counters": {"attempts": {method: 1}}}).tool == "mine_collect"
    assert choose_s3_resource_action({**state, "nearby_owned_furnace": False}, {}).tool == "mine_collect"


@pytest.mark.parametrize(
    ("planks", "logs", "missing"),
    [(2, 1, 4), (1, 2, 5)],
)
def test_s3_plank_craft_count_is_desired_output_quantity(planks: int, logs: int, missing: int):
    state = _s3_state(
        {
            "porkchop": 4,
            "crafting_table": 1,
            "stone_pickaxe": 1,
            "stick": 3,
            "oak_planks": planks,
            "oak_log": logs,
        }
    )

    ready, step = choose_s3_preflight_action(state, {})

    assert ready is False
    assert step is not None
    assert step.tool == "craft"
    assert step.arguments == {"item": "oak_planks", "count": missing}
    assert step.verify == {"type": "inventory", "items": {"oak_planks": 6}}


def test_s3_stick_craft_count_is_desired_output_quantity():
    state = _s3_state(
        {
            "porkchop": 4,
            "crafting_table": 1,
            "stone_pickaxe": 1,
            "oak_planks": 6,
        }
    )

    ready, step = choose_s3_preflight_action(state, {})

    assert ready is False
    assert step is not None
    assert step.tool == "craft"
    assert step.arguments == {"item": "stick", "count": 3}
    assert step.verify == {"type": "inventory", "items": {"stick": 3}}


def test_s3_can_smelt_at_owned_furnace_without_adding_one_to_inventory():
    state = _s3_state({"raw_iron": 10, "crafting_table": 1, "stone_pickaxe": 1, "stone_sword": 1,
                       "oak_planks": 6, "stick": 3, "mutton": 4, "coal": 4, "cobblestone": 8})
    state["nearby_owned_furnace"] = True
    assert choose_s3_preflight_action(state, {}) == (True, None)
    assert choose_s3_resource_action(state, {}).tool == "smelt_batch"
    assert choose_early_action("S1", state).verify["items"] == {"furnace": 1}
    assert "furnace" not in state["inventory"]


def test_s3_night_shift_can_use_the_saved_mine_inventory_without_returning_to_surface():
    state = _s3_state({"raw_iron": 12, "furnace": 1, "stick": 5, "oak_planks": 4,
                       "wooden_pickaxe": 1, "cobblestone": 105, "mutton": 6})
    state.update(is_day=False, resource_sites={}, collection_within_reach=True,
                 position={"x": -41, "y": 46, "z": 127})
    ledger = {}

    def choose():
        ready, step = choose_s3_preflight_action(state, ledger)
        return choose_s3_resource_action(state, ledger) if ready else step

    assert choose().arguments == {"block": "coal_ore", "count": 16, "minimum_count": 1,
                                  "range": 48, "within_reach": True}
    ledger["s3_coal_search_attempted"] = True
    assert choose() is None
    assert "夜间" in ledger["s3_preflight_wait_reason"]
    state["inventory"]["iron_pickaxe"] = 1
    assert choose().arguments == {"block": "coal_ore", "count": 1, "range": 12, "local_vein": True}
    ledger["counters"] = {"attempts": {"s3:nearby_coal": 1}}
    assert choose() is None
    del state["inventory"]["iron_pickaxe"]
    state["inventory"]["coal"] = 1
    assert choose().arguments == {"item": "raw_iron", "count": 8, "output": "iron_ingot", "fuel": "coal"}
    state["inventory"].update(raw_iron=4, iron_ingot=8, coal=0)
    assert choose().arguments["item"] == "crafting_table"
    state["inventory"].update(crafting_table=1, oak_planks=0)
    for item, ingots, sticks in [("iron_pickaxe", 3, 2), ("iron_sword", 2, 1), ("bucket", 3, 0)]:
        assert choose().arguments["item"] == item
        state["inventory"][item] = 1
        state["inventory"]["iron_ingot"] -= ingots
        state["inventory"]["stick"] -= sticks
    assert choose() is None and "夜间" in ledger["s3_preflight_wait_reason"]


def _night_work_state() -> dict:
    state = _s3_state({"raw_iron": 3, "coal": 3, "furnace": 1, "crafting_table": 1,
                       "oak_planks": 4, "stick": 5, "mutton": 3, "stone_pickaxe": 1})
    state.update(
        position={"x": -35.643913544872255, "y": 70, "z": 122.500114337676},
        is_day=False, health=16, food=16, ready=True, alive=True, on_fire=False,
        overworld_mining_hostiles=[], collection_within_reach=True,
        executor={"safety_active": False, "safety_handoff_pending": False},
        surface_access={"sky_light": 0, "exit": {"x": -36, "y": 77, "z": 122}, "stationary_work": ["placement"]},
    )
    return state


def test_s3_night_dry_station_turns_the_available_raw_iron_into_one_pickaxe_before_seeking_wood():
    state = _night_work_state()
    ledger = {}
    ready, smelt = choose_s3_preflight_action(state, ledger)
    assert ready is False
    assert smelt.tool == "smelt_batch"
    assert smelt.arguments == {"item": "raw_iron", "output": "iron_ingot", "fuel": "coal", "count": 3, "stationary": True}
    assert smelt.verify["items"] == {"iron_ingot": 3}
    assert smelt.retries == 0

    state["inventory"].update(raw_iron=0, coal=2, iron_ingot=3)
    ready, craft = choose_s3_preflight_action(state, ledger)
    assert ready is False
    assert (craft.tool, craft.arguments) == ("craft", {"item": "iron_pickaxe", "count": 1, "stationary": True})
    assert craft.verify["items"] == {"iron_pickaxe": 1}

    state["inventory"].update(iron_ingot=0, stick=3, iron_pickaxe=1)
    assert choose_s3_preflight_action(state, ledger) == (False, None)
    assert "出口下方" in ledger["s3_preflight_wait_reason"]


@pytest.mark.parametrize("reason", ["feet", "burning", "hostile", "handoff", "fuel", "pickaxe"])
def test_s3_station_rejects_unsound_night_work(reason):
    state = _night_work_state()
    if reason == "feet":
        state["surface_access"].pop("stationary_work")
    elif reason == "burning":
        state["on_fire"] = True
    elif reason == "hostile":
        state["overworld_mining_hostiles"] = [{"name": "skeleton", "distance": 7}]
    elif reason == "handoff":
        state["executor"]["safety_handoff_pending"] = True
    elif reason == "fuel":
        # 一块煤可炼当前三块，之后的六块就只能消耗应留给盾牌的木板。
        state["inventory"]["coal"] = 1
    else:
        state["inventory"].pop("stone_pickaxe")
    _, step = choose_s3_preflight_action(state, {})
    assert step is None or step.arguments.get("stationary") is not True


def test_s3_station_does_not_repeat_confirmed_failed_or_interrupted_work_on_observation_changes():
    state = _night_work_state()
    _, first = choose_s3_preflight_action(state, {})
    key = first.verify["stationary_method"]
    for ledger in [
        {"counters": {"attempts": {key: 1}}},
        {"action_history": [{"method_key": key, "status": "preempted", "receipt_confirmed": True}]},
    ]:
        state.update(revision=21, session_id="new-connection", time=22500)
        assert choose_s3_preflight_action(state, ledger) == (False, None)
    state["position"]["z"] += 1
    _, different_site = choose_s3_preflight_action(state, ledger)
    assert different_site.verify["stationary_method"] != key


def test_s3_packs_fuel_before_leaving_daylight_and_uses_hunger_gate():
    state = _s3_state({"stone_pickaxe": 1, "crafting_table": 1, "stick": 3,
                       "oak_planks": 6, "porkchop": 4})
    state.update(resource_sites={}, collection_within_reach=True)
    assert choose_s3_preflight_action(state, {})[1].arguments == {
        "block": "wood_log", "count": 2, "range": 64, "within_reach": True,
    }
    ledger = {"counters": {"attempts": {"s3:surface_fuel_wood": 1}}}
    assert choose_s3_preflight_action(state, ledger) == (True, None)
    state["inventory"]["coal"] = 2
    assert choose_s3_preflight_action(state, {}) == (True, None)
    state.update(food=9)
    assert choose_s3_preflight_action(state, {})[1].tool == "eat_if_hungry"
