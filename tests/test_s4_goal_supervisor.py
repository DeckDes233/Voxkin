from __future__ import annotations

import pytest

from voxkin.agent.actions import ActionError
from voxkin.agent.goal_methods import choose_s4_preflight_action, record_s4_descent_success, s4_method_key
from voxkin.agent.goal_supervisor import GoalSupervisor, choose_s4_resource_action
from voxkin.agent.goals import GOALS, method_for_goal
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult, ActionStatusResult


@pytest.mark.parametrize("backtrack_support", ["unsupported", "up_stair_support"])
def test_s4_relocates_from_unsupported_surface_before_digging_again(backtrack_support):
    stop = {"x": -73, "y": 74, "z": 217}
    state = s4_state(position=dict(stop), surface_access={"sky_light": 15})
    evidence = {"position": stop, "candidates": [{"loaded": True, "reason": "unsupported"} for _ in range(4)]}
    evidence["candidates"][-1]["reason"] = backtrack_support
    ledger = {"s4_safe_route_fallback_pending": True, "s4_last_descent_failure": {"data": evidence}}
    step = choose_s4_resource_action(state, ledger)
    assert step.tool == "explore_mining_site" and step.arguments["avoid_positions"] == [stop]
    assert step.verify == {"type": "s4_surface_relocation", "min_distance": 12}
    moved = s4_state(position={"x": 91.5, "y": 52, "z": 23.3})
    after_resupply = dict(ledger)
    assert choose_s4_resource_action(moved, after_resupply).verify["type"] == "s4_depth_reached"
    assert not after_resupply["s4_safe_route_fallback_pending"]
    assert after_resupply["s4_last_descent_failure"]["data"]["position"] == stop
    evidence["candidates"][0]["reason"] = "hazard"
    assert choose_s4_resource_action(state, ledger).tool == "strip_mine"


def test_s4_relocates_when_every_stair_stop_is_water():
    state = s4_state(y=58)
    evidence = {
        "position": state["position"],
        "candidates": [{"loaded": True, "name": "water", "reason": "hazard"} for _ in range(4)],
    }
    ledger = {"s4_safe_route_fallback_pending": True, "s4_safe_route_fallback_used": True,
              "s4_last_descent_failure": {"data": evidence}}
    step = choose_s4_resource_action(state, ledger)
    assert step.tool == "explore_mining_site"
    assert step.arguments["avoid_positions"] == [state["position"]]
    assert step.verify["type"] == "s4_surface_relocation"


@pytest.mark.parametrize("last_reason", ["up_stair_support", "return_headroom", "unstable_opening"])
def test_s4_replans_from_a_new_site_when_directions_support_return_stairs(tmp_path, last_reason):
    position = {"x": 118, "y": 62, "z": 11}
    state = s4_state(position=position, revision=377, surface_access={"sky_light": 15, "connected_land": True})
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: state)
    supervisor.task_id = task.id
    supervisor.state = {"s4_safe_stair_stops": 1}
    pending = {"action_id": "shore-stair", "method_key": "s4:descend:0:51", "tool": "strip_mine",
               "expected_condition": {"type": "s4_depth_reached", "target_y": 51}, "effect_class": "non_replayable",
               "receipt_confirmed": True, "revision": 373, "session_id": state["session_id"]}
    data = {"phase": "safe_stop", "reason": "no_safe_stair", "position": position, "observation": state,
            "candidates": [{"loaded": True, "reason": "up_stair_support"} for _ in range(4)]}
    data["candidates"][-1]["reason"] = last_reason

    assert supervisor._resolve_interrupted_action(pending, "blocked", state, data)
    step = choose_s4_resource_action(state, supervisor.state)
    assert step.tool == "explore_mining_site"
    assert step.verify["type"] == "s4_surface_relocation" and step.arguments["avoid_positions"] == [position]
    assert step.arguments["connected_route"] and step.arguments["prefer_higher_ground"]
    assert s4_method_key(step, state, supervisor.state) == "s4:relocate_uphill:7:15:0"
    assert supervisor.state["s4_safe_stair_stops"] == 1
    assert supervisor._method_failure_count(pending["method_key"]) == 1
    assert not supervisor.state.get("unresolved_action")
    store.close()


@pytest.mark.asyncio
async def test_s4_recovers_an_observed_return_headroom_stop_after_pickaxe_breaks(tmp_path):
    store, task = make_store_task(tmp_path)
    position = {"x": 81.5, "y": 5, "z": 65.659}
    stopped = s4_state(position=position, revision=858, surface_access={"sky_light": 0, "covered_footing": True},
                       inventory={"apple": 8, "cobblestone": 250, "oak_log": 13, "oak_planks": 3, "stick": 8,
                                  "crafting_table": 1, "furnace": 1, "iron_sword": 1, "water_bucket": 1, "shield": 1})
    current = dict(stopped, revision=859)
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, arguments))
        return ActionResult(action_id, False, status="unknown")

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: current)
    receipt = {
        "phase": "safe_stop", "reason": "no_safe_stair", "position": {"x": 81, "y": 5, "z": 65},
        "candidates": [{"loaded": True, "reason": reason} for reason in
                       ("return_headroom", "return_headroom", "up_stair_support", "return_headroom")],
        "observation": stopped,
    }
    original = {"action_id": "d5ec31a7dbdd", "tool": "strip_mine", "method_key": "s4:descend:6:-6",
                "status": "blocked", "receipt_confirmed": True, "revision": 853, "session_id": stopped["session_id"],
                "expected_condition": {"type": "s4_depth_reached", "target_y": -6}, "result_data": receipt}
    saved = saved_s4_state(supervisor, action_history=[original], status="blocked",
                          unresolved_action={key: original[key] for key in ("action_id", "tool", "status", "receipt_confirmed")},
                          s4_safe_stair_stops=1, s4_safe_route_fallback_used=True, s4_descent_segments=6)
    store.save_goal_state(task.id, saved, task_status="blocked")
    try:
        result = await supervisor.run(task.id, resume=True)
        after = store.load_goal_state(task.id)
        assert result["status"] == "unknown" and calls == [("craft", {"item": "stone_pickaxe", "count": 1})]
        assert after["s4_safe_route_fallback_pending"] and "unresolved_action" not in after
        assert after["s4_safe_stair_stops"] == 1 and after["s4_last_descent_failure"]["action_id"] == original["action_id"]
        next_step = choose_s4_resource_action(current, after)
        assert next_step.tool == "explore_mining_site" and receipt["position"] in next_step.arguments["avoid_positions"]
    finally:
        store.close()


def test_s4_confirmed_horizontal_interrupt_replans_from_safe_observation(tmp_path):
    state = s4_state(y=58, revision=23)
    receipt = dict(state, revision=22, ready=False)
    store = TaskStore(tmp_path / "tasks.db")
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: state)
    action = {
        "action_id": "old-tunnel", "tool": "strip_mine", "method_key": "s4:ore_horizontal_fallback",
        "status": "preempted", "receipt_confirmed": True, "expected_condition": {"type": "always"},
        "revision": 20, "session_id": state["session_id"],
        "result_data": {
            "observation": receipt, "preempt_cause": "safety_priority",
            "safety_interruption": {"event": "hostile_nearby", "safety_action_id": "real-reflex",
                                    "position": receipt["position"]},
        },
    }
    supervisor.state = {"action_history": [action]}
    assert supervisor._recover_s4_interrupted_mining(action, state)
    step = choose_s4_resource_action(state, supervisor.state)
    assert step.tool == "explore_mining_site" and step.verify["type"] == "s4_threat_relocation"
    assert action["status"] == "preempted"
    action["result_data"]["observation"] = dict(receipt, session_id="foreign-session")
    assert not supervisor._recover_s4_interrupted_mining(action, state)
    store.close()


def test_old_failed_surface_tunnel_only_resumes_after_confirmed_terminal_observation(tmp_path):
    state = s4_state(y=74, surface_access={"sky_light": 15})
    supervisor = GoalSupervisor(GOALS["S4"], TaskStore(tmp_path / "tasks.db"), None, lambda: state)
    entry = {"action_id": "old-tunnel", "tool": "strip_mine", "status": "failed", "receipt_confirmed": True}
    history = {**entry, "method_key": "s4:ore_horizontal_fallback", "session_id": state["session_id"],
               "revision": state["revision"] - 1, "result_data": {"observation": state}}
    supervisor.state = {"action_history": [history], "s4_safe_route_fallback_pending": True,
                        "s4_last_descent_failure": {"data": {"position": state["position"],
                        "candidates": [{"loaded": True, "reason": "unsupported"} for _ in range(4)]}}}
    assert supervisor._recover_s4_surface_fallback(entry, state)
    history["revision"] = state["revision"]
    assert not supervisor._recover_s4_surface_fallback(entry, state)


def test_s4_confirmed_horizontal_hazard_changes_mining_site(tmp_path):
    state = s4_state(y=55, revision=23, surface_access={"sky_light": 0})
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: state)
    supervisor.task_id = task.id
    supervisor.state = {"s4_safe_route_fallback_pending": True}
    pending = {"action_id": "wet-tunnel", "method_key": "s4:ore_horizontal_fallback", "tool": "strip_mine",
               "expected_condition": {"type": "always"}, "effect_class": "non_replayable",
               "receipt_confirmed": True, "revision": 21, "session_id": state["session_id"]}
    data = {"reason": "hazard", "phase": "safe_stop", "observation": state}
    assert supervisor._resolve_interrupted_action(pending, "failed", state, data)
    next_step = choose_s4_resource_action(state, supervisor.state)
    assert next_step.tool == "explore_mining_site" and next_step.verify["type"] == "s4_surface_relocation"
    assert next_step.arguments["avoid_positions"] == [state["position"]]
    assert not supervisor.state.get("unresolved_action")
    assert supervisor._method_failure_count(pending["method_key"]) == 1
    assert supervisor._resolve_interrupted_action(pending, "failed", state, data)
    assert supervisor._method_failure_count(pending["method_key"]) == 1
    store.close()


def test_s4_horizontal_success_returns_to_descent_once(tmp_path):
    state = s4_state(y=71, revision=21)
    store = TaskStore(tmp_path / "tasks.db")
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: state)
    supervisor.state = {"s4_safe_route_fallback_pending": True}
    pending = {"action_id": "surface-tunnel", "method_key": "s4:ore_horizontal_fallback",
               "tool": "strip_mine", "session_id": state["session_id"], "revision": 20,
               "receipt_confirmed": True}
    for _ in range(2):
        supervisor._record_s4_action_outcomes(pending, "succeeded", state, {"observation": state})
    assert supervisor.state["s4_safe_route_fallback_used"]
    assert not supervisor.state["s4_safe_route_fallback_pending"]
    assert supervisor.state["s4_terminal_action_events"]["surface-tunnel"].count("horizontal_fallback") == 1
    assert choose_s4_resource_action(state, supervisor.state).verify["type"] == "s4_depth_reached"
    store.close()


@pytest.mark.parametrize("diamonds,health,retreat", [(2, 20, True), (3, 16, True), (3, 20, False)])
def test_s4_preempted_diamond_collection_relocates_after_stall_or_injury(tmp_path, diamonds, health, retreat):
    state = s4_state(revision=21, inventory={"diamond": diamonds}, health=health)
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: state)
    supervisor.task_id = task.id
    supervisor.state = saved_s4_state(supervisor)
    row = {"action_id": "interrupted-diamonds", "tool": "mine_collect", "arguments": {"block": "diamond_ore"},
           "status": "preempted", "receipt_confirmed": True, "session_id": state["session_id"], "revision": 20,
           "baseline_health": 20, "baseline_diamond_count": 2,
           "result_data": {"observation": state, "preempt_cause": "safety_priority",
                           "safety_interruption": {"event": "hostile_nearby", "safety_action_id": "reflex"}}}

    assert supervisor._recover_s4_mining_threat(row) is retreat
    if retreat:
        assert supervisor.state["s4_threat_position"] == state["position"]
    if retreat and diamonds < 3:
        assert choose_s4_resource_action(state, supervisor.state).tool == "explore_mining_site"
    store.close()


@pytest.mark.parametrize("distance,expected", [(3, False), (12, True)])
def test_s4_cancelled_tunnel_replans_only_after_verified_displacement(tmp_path, distance, expected):
    state = s4_state(y=71, revision=21)
    current = dict(state, session_id="after-restart")
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: current)
    supervisor.task_id = task.id
    origin = dict(state["position"], z=state["position"]["z"] - distance)
    pending = {"action_id": "interrupted", "tool": "strip_mine", "method_key": "s4:ore_horizontal_fallback",
               "session_id": state["session_id"], "revision": 20, "receipt_confirmed": True, "status": "cancelled",
               "effect_class": "non_replayable", "result_data": {"observation": state}}
    supervisor.state = supervisor._new_state()
    supervisor.state.update({"s4_safe_route_fallback_pending": True, "s4_last_descent_failure": {"data": {"position": origin}},
                             "pending_action": pending})
    assert supervisor._reconcile_unknown_pending(pending, current, supervisor.state["recovery"]) is expected
    if expected:
        assert supervisor.state["action_history"][-1]["status"] == "cancelled"
        assert not supervisor.state["s4_safe_route_fallback_pending"]
    store.close()


@pytest.mark.parametrize("saved_y,expected", [(36, True), (40, False)])
def test_cancelled_s4_descent_replans_from_matching_saved_position(tmp_path, saved_y, expected):
    terminal = s4_state(y=36.77, revision=21)
    current = s4_state(y=saved_y, revision=8, session_id="after-restart")
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: current)
    supervisor.task_id = task.id
    pending = {"action_id": "cancelled-shaft", "method_key": "s4:descend:8:28",
               "tool": "strip_mine", "session_id": terminal["session_id"], "revision": 20,
               "receipt_confirmed": True, "status": "cancelled", "effect_class": "non_replayable",
               "expected_condition": {"type": "s4_depth_reached", "target_y": 28},
               "result_data": {"observation": terminal}}
    supervisor.state = saved_s4_state(supervisor, pending_action=pending, s4_descent_segments=8)

    assert supervisor._reconcile_unknown_pending(pending, current, supervisor.state["recovery"]) is expected
    assert supervisor.state["s4_descent_segments"] == 8
    if expected:
        assert supervisor.state["pending_action"] is None
        assert supervisor.state["action_history"][-1]["status"] == "cancelled"
    store.close()


@pytest.mark.parametrize("matches_position,expected", [(True, True), (False, False)])
def test_player_preempted_s4_descent_recovers_only_at_the_confirmed_stop(tmp_path, matches_position, expected):
    terminal = s4_state(y=38, revision=21)
    current = s4_state(y=37 if matches_position else 42, revision=48, surface_access={"covered_footing": True})
    store, task = make_store_task(tmp_path)
    supervisor = GoalSupervisor(GOALS["S4"], store, None, lambda: current)
    supervisor.task_id = task.id
    interrupted = {"action_id": "player-stopped-shaft", "tool": "strip_mine", "status": "preempted",
                   "receipt_confirmed": True}
    history = {**interrupted, "method_key": "s4:descend:6:36", "session_id": terminal["session_id"], "revision": 20,
               "expected_condition": {"type": "s4_depth_reached", "target_y": 36},
               "result_data": {"preempt_cause": "player_priority", "observation": terminal}}
    supervisor.state = saved_s4_state(supervisor, unresolved_action=interrupted, action_history=[history], s4_descent_segments=6)

    assert supervisor._recover_s4_interrupted_mining(interrupted, current) is expected
    assert supervisor.state["s4_descent_segments"] == 6
    assert supervisor.state["action_history"][0]["status"] == "preempted"
    store.close()


def s4_state(*, y: float = 59.9, revision: int = 20, **updates) -> dict:
    state = {
        "ready": True,
        "alive": True,
        "health": 20,
        "food": 18,
        "dimension": "overworld",
        "position": {"x": -10.0, "y": y, "z": 159.0},
        "session_id": "s4-session",
        "revision": revision,
        "is_day": False,
        "shelter": {
            "inside": False,
            "sealed": True,
            "size": 4,
            "position": {"x": -10.0, "y": 64.0, "z": 159.0},
        },
        "inventory": {
            "crafting_table": 1,
            "iron_pickaxe": 1,
            "stick": 2,
            "porkchop": 2,
        },
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 1},
    }
    state.update(updates)
    return state


def test_s4_uses_last_two_sticks_underground_for_a_replacement_iron_pickaxe():
    state = s4_state(y=-12, inventory={"crafting_table": 1, "stick": 2, "iron_ingot": 3, "porkchop": 4})
    _, step = choose_s4_preflight_action(state, {})
    assert step.tool == "craft" and step.arguments["item"] == "iron_pickaxe"


def test_s4_does_not_admit_food_while_low_health_and_a_mining_hostile_is_nearby():
    state = s4_state(y=-13, health=8, food=16, inventory={"iron_pickaxe": 1, "cooked_porkchop": 2},
                     overworld_mining_hostiles=[{"name": "蜘蛛", "distance": 3.4}])
    ledger = {"s4_threat_position": state["position"]}
    assert choose_s4_preflight_action(state, ledger) == (False, None)
    assert "本地安全控制" in ledger["s4_preflight_wait_reason"]

    state["shelter"] = {"inside": True, "sealed": True}
    _, eat = choose_s4_preflight_action(state, ledger)
    assert eat.tool == "eat_if_hungry"

    state.update(shelter={"inside": False}, overworld_mining_hostiles=[])
    _, eat = choose_s4_preflight_action(state, ledger)
    assert eat.tool == "eat_if_hungry"


def test_s4_waits_when_the_hunting_window_is_closed_but_the_sky_is_still_light():
    state = s4_state(y=65, time=12342, is_day=True, inventory={"mutton": 1, "iron_pickaxe": 1}, shelter={"inside": False})
    ledger = {}
    assert choose_s4_preflight_action(state, ledger) == (False, None)
    assert ledger["s4_preflight_wait_reason"]
    state["time"] = 1400
    _, step = choose_s4_preflight_action(state, ledger)
    assert step.tool == "hunt_animal"


def test_s4_collects_handles_near_home_before_first_descent():
    state = s4_state(y=47, is_day=True, inventory={"crafting_table": 1, "iron_pickaxe": 1, "porkchop": 4})
    ledger = {"stage": "S4", "s4_food_reserve_ready": True}
    ready, step = choose_s4_preflight_action(state, ledger)
    assert not ready and step.tool == "goto" and step.arguments["y"] > 47
    for changes in ({"s4_descent_segments": 1}, {"counters": {"actions": 6}}):
        assert choose_s4_preflight_action(state, {**ledger, **changes}) == (True, None)
    state["position"]["y"] = -12
    assert choose_s4_preflight_action(state, ledger) == (True, None)


def test_s4_reserves_handles_at_the_shallow_mine_exit_before_first_descent():
    state = s4_state(position={"x": 63.5, "y": 55, "z": 75.5}, is_day=True,
                     shelter={"inside": False, "size": 4, "position": {"x": 50, "y": 66, "z": 41}},
                     inventory={"crafting_table": 1, "iron_pickaxe": 1, "mutton": 6},
                     surface_access={"sky_light": 0, "exit": {"x": 63, "y": 65, "z": 75}})
    ledger = {"s4_food_reserve_ready": True}
    ready, step = choose_s4_preflight_action(state, ledger)
    assert not ready and step.tool == "goto" and step.arguments == {"x": 63, "y": 65, "z": 75}
    assert choose_s4_preflight_action(state, {**ledger, "s4_descent_segments": 1}) == (True, None)


def test_s4_uses_the_observed_exit_before_a_distant_shelter():
    state = s4_state(position={"x": 118.5, "y": 42, "z": 12.5}, is_day=False,
                     shelter={"inside": False, "size": 4, "position": {"x": 9, "y": 69, "z": 152}},
                     inventory={"iron_pickaxe": 1, "stick": 1, "porkchop": 3},
                     surface_access={"sky_light": 0, "exit": {"x": 118, "y": 63, "z": 12}})
    ledger = {}
    ready, step = choose_s4_preflight_action(state, ledger)
    assert not ready and step.tool == "goto" and step.arguments == {"x": 118, "y": 48, "z": 12}
    state["position"]["y"] = 55
    ready, step = choose_s4_preflight_action(state, ledger)
    assert not ready and step is None and ledger.get("s4_preflight_wait_reason")


def test_s4_keeps_mining_in_a_confirmed_dark_shaft_above_the_shelter():
    state = s4_state(y=66, is_day=True, surface_access={"sky_light": 0, "exit": None})
    state["inventory"]["stick"] = 1
    ledger = {"s4_food_reserve_ready": True, "s4_descent_segments": 2}
    assert choose_s4_preflight_action(state, ledger) == (True, None)
    state["surface_access"].update(sky_light=15, connected_land=True)
    _, step = choose_s4_preflight_action(state, ledger)
    assert step.tool == "mine_collect" and step.arguments["block"].endswith("_log")


def test_s4_recounts_provisions_before_leaving_after_respawn():
    state = s4_state(is_day=True, time=2000, food=20, inventory={"stone_pickaxe": 1},
                     surface_access={"sky_light": 15, "connected_land": True})
    ledger = {"s4_food_reserve_ready": True, "counters": {"actions": 59}}
    _, step = choose_s4_preflight_action(state, ledger)
    assert step.tool == "hunt_animal"
    assert not ledger.get("s4_food_reserve_ready")
    assert ledger["counters"]["actions"] == 59


def test_s4_retraces_only_a_confirmed_nearby_stair_to_replace_its_pick():
    state = s4_state(y=66, is_day=True, surface_access={"sky_light": 0}, inventory={"crafting_table": 1, "porkchop": 4})
    start = {"x": -10.5, "y": 78, "z": 169.3}
    action = {"session_id": state["session_id"], "revision": state["revision"] - 1, "receipt_confirmed": True,
              "tool": "strip_mine", "method_key": "s4:descend:1:66", "expected_condition": {"type": "s4_depth_reached", "target_y": 66},
              "arguments": {"shaft": 12, "length": 0}, "baseline_position": start, "baseline_connected_land": True}
    ledger = {}
    assert record_s4_descent_success(ledger, action, state, "succeeded")
    _, step = choose_s4_preflight_action(state, ledger)
    assert step.arguments == {"x": -11, "y": 78, "z": 169, "dry_only": True}
    key = s4_method_key(step, state, ledger)
    state["is_day"] = False
    assert choose_s4_preflight_action(state, ledger) == (False, None)
    state["is_day"] = True
    ledger["counters"] = {"method_failures": {key: 1}}
    _, fallback = choose_s4_preflight_action(state, ledger)
    assert not fallback.arguments.get("dry_only")
    ledger["counters"] = {}
    state["position"]["x"] += 20
    _, distant = choose_s4_preflight_action(state, ledger)
    assert not distant.arguments.get("dry_only")


def test_s4_replans_a_supply_ascent_after_a_creeper_stops_mining(tmp_path):
    state = s4_state(y=68, inventory={"stick": 1}, is_day=True)
    row = {"action_id": "ascent", "tool": "strip_mine", "status": "failed", "receipt_confirmed": True,
           "session_id": state["session_id"], "revision": state["revision"] - 1,
           "expected_condition": {"type": "min_height", "y": 70},
           "result_data": {"reason": "nearby_hostiles", "observation": state}}
    supervisor = GoalSupervisor(GOALS["S4"], TaskStore(tmp_path / "task.db"), None, lambda: state)
    supervisor.state = {}
    assert supervisor._recover_s4_mining_threat(row)
    assert choose_s4_preflight_action(state, supervisor.state) == (True, None)
    retreat = choose_s4_resource_action(state, supervisor.state)
    assert retreat.verify["type"] == "s4_threat_relocation"
    assert retreat.arguments["avoid_positions"] == [state["position"]]
    assert not supervisor._recover_s4_mining_threat({**row, "receipt_confirmed": False})


def test_s4_rebinds_a_retreat_only_after_moving_to_a_new_threat(tmp_path):
    state = s4_state(y=65)
    end = state["position"]
    origin = {**end, "x": end["x"] - 12}
    supervisor = GoalSupervisor(GOALS["S4"], TaskStore(tmp_path / "task.db"), None, lambda: state)
    supervisor.state = {"s4_threat_position": origin}
    data = {"observation": state, "relocation": {"origin": origin}}
    row = {"action_id": "second-creeper", "tool": "explore_mining_site", "status": "blocked",
           "session_id": state["session_id"], "revision": state["revision"] - 1, "receipt_confirmed": True,
           "expected_condition": {"type": "s4_threat_relocation"}, "result_data": data,
           "result_detail": "动作 explore_mining_site 执行失败: 附近有敌对生物，先处理生存恢复"}
    assert supervisor._recover_s4_mining_threat(row)
    assert supervisor.state["s4_threat_position"] == end
    row["result_detail"] = ""
    data["reason"] = "nearby_hostiles"
    assert supervisor._recover_s4_mining_threat(row)
    data["relocation"]["origin"] = {**end, "z": end["z"] - 1}
    assert not supervisor._recover_s4_mining_threat(row)


def test_s4_hunts_above_the_observed_local_exit_even_when_the_shelter_is_lower():
    exit_point = {"x": -60, "y": 72, "z": 202}
    state = s4_state(position={"x": -59.5, "y": 66, "z": 202.5}, time=2000, is_day=True,
                     shelter={"position": {"x": 34, "y": 63, "z": 76}, "size": 4, "inside": False},
                     inventory={"iron_pickaxe": 1, "mutton": 1}, surface_access={"sky_light": 0, "exit": exit_point})
    _, step = choose_s4_preflight_action(state, {})
    assert step.tool == "goto" and step.arguments == exit_point


def observation(state: dict) -> dict:
    return {
        **state,
        "position": dict(state["position"]),
        "inventory": dict(state["inventory"]),
        "executor": dict(state["executor"]),
    }


def saved_s4_state(supervisor: GoalSupervisor, **updates) -> dict:
    state = supervisor._new_state()
    state.update({"s4_food_reserve_ready": True, "s4_diamond_no_progress": 1})
    state.update(updates)
    return state


def make_store_task(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", "S4")
    return store, task


def test_s4_metadata_keeps_diamond_pickaxe_acceptance_and_selects_resource_strategy():
    assert GOALS["S4"].acceptance == {
        "type": "inventory",
        "items": {"diamond_pickaxe": 1},
    }
    assert GOALS["S4"].method_id == "s4_diamond_adaptive"
    assert method_for_goal(GOALS["S4"]).strategy == "s4_resource_reconciliation"


def test_s4_final_depth_segment_clamps_shaft_to_one_for_fractional_y():
    state = s4_state(y=-55.5)

    step = choose_s4_resource_action(state, {"s4_diamond_no_progress": 1})

    assert step is not None
    assert step.tool == "strip_mine"
    assert step.arguments["shaft"] == 1
    assert step.verify == {"type": "s4_depth_reached", "target_y": -56}


def test_s4_descends_before_searching_for_diamonds_on_the_surface():
    step = choose_s4_resource_action(s4_state(y=74), {})
    assert step.tool == "strip_mine"
    assert step.verify == {"type": "s4_depth_reached", "target_y": 62}


def test_s4_uses_a_table_still_present_after_reconnecting_underground():
    state = s4_state(y=-10, nearby_crafting_table=True, inventory={"diamond": 3, "stick": 3})
    ready, preparation = choose_s4_preflight_action(state, {})
    assert ready and preparation is None
    assert choose_s4_resource_action(state, {}).arguments == {"item": "diamond_pickaxe", "count": 1}


@pytest.mark.parametrize(("food_item", "hunt_target"), [("porkchop", 2), ("apple", 1)])
def test_s4_food_hunt_uses_the_inventory_total_as_its_count_target(food_item, hunt_target):
    state = s4_state(
        is_day=True,
        inventory={
            "crafting_table": 1,
            "iron_pickaxe": 1,
            "stick": 2,
            food_item: 1,
        },
    )

    complete, step = choose_s4_preflight_action(state, {})

    assert complete is False
    assert step is not None
    assert step.tool == "hunt_animal"
    assert step.arguments["count"] == hunt_target
    assert step.verify["count"] == 2


def test_s4_rebuilds_a_missing_stone_pickaxe_from_cobbled_deepslate():
    state = s4_state(
        y=-20,
        inventory={
            "crafting_table": 1,
            "stick": 4,
            "porkchop": 2,
            "cobbled_deepslate": 3,
            "furnace": 1,
        },
    )

    complete, step = choose_s4_preflight_action(state, {"s4_food_reserve_ready": True})

    assert complete is False
    assert step is not None
    assert step.tool == "craft"
    assert step.arguments == {"item": "stone_pickaxe", "count": 1}


def test_s4_propagates_safe_wait_when_missing_stone_pickaxe_requires_nighttime_wood():
    state = s4_state(
        y=-20,
        is_day=False,
        inventory={
            "crafting_table": 1,
            "stick": 4,
            "porkchop": 2,
            "furnace": 1,
        },
    )
    goal_state = {"s4_food_reserve_ready": True}

    complete, step = choose_s4_preflight_action(state, goal_state)

    assert complete is False
    assert step is None
    assert goal_state.get("s4_preflight_wait_reason")
    assert "s4_preflight_block_reason" not in goal_state


def test_s4_can_retry_nighttime_bed_admission_until_a_physical_failure():
    state = s4_state(y=74, is_day=False, day=0, resource_sites={"sleep_bed": {"x": 4, "y": 72, "z": 3}},
                     inventory={"iron_pickaxe": 1, "crafting_table": 1, "porkchop": 4})
    ledger = {"s4_food_reserve_ready": True}
    for _ in range(2):
        _, step = choose_s4_preflight_action(state, ledger)
        assert step.tool == "sleep_safe"
        assert step.arguments["range"] == 32
    ledger["counters"] = {"method_failures": {"wood_sleep:day0": 1}}
    _, step = choose_s4_preflight_action(state, ledger)
    assert step is None and ledger["s4_preflight_wait_reason"]


def test_s4_mines_deepslate_when_stone_pickaxe_repair_needs_more_stone():
    state = s4_state(
        y=-20,
        inventory={
            "crafting_table": 1,
            "stick": 4,
            "porkchop": 2,
            "wooden_pickaxe": 1,
            "cobbled_deepslate": 1,
            "furnace": 1,
        },
    )

    complete, step = choose_s4_preflight_action(state, {"s4_food_reserve_ready": True})

    assert complete is False
    assert step is not None
    assert step.tool == "mine_collect"
    assert step.arguments == {"block": "deepslate", "count": 3, "range": 48}
    assert step.verify == {"type": "inventory", "items": {"cobbled_deepslate": 3}}


def test_s4_uses_cobbled_deepslate_for_furnace_and_planks_for_iron_fuel():
    mixed_stone_state = s4_state(
        y=-20,
        inventory={
            "crafting_table": 1,
            "stone_pickaxe": 1,
            "stick": 4,
            "porkchop": 2,
            "cobblestone": 4,
            "cobbled_deepslate": 4,
            "raw_iron": 3,
        },
    )
    complete, mixed_stone_step = choose_s4_preflight_action(
        mixed_stone_state, {"s4_food_reserve_ready": True}
    )
    assert complete is False
    assert mixed_stone_step is not None
    assert mixed_stone_step.tool == "mine_collect"
    assert mixed_stone_step.arguments == {"block": "deepslate", "count": 8, "range": 48}
    assert mixed_stone_step.verify == {
        "type": "inventory",
        "items": {"cobbled_deepslate": 8},
    }

    furnace_state = s4_state(
        y=-20,
        inventory={
            "crafting_table": 1,
            "stone_pickaxe": 1,
            "stick": 4,
            "porkchop": 2,
            "cobbled_deepslate": 8,
            "raw_iron": 3,
        },
    )
    complete, furnace_step = choose_s4_preflight_action(
        furnace_state, {"s4_food_reserve_ready": True}
    )
    assert complete is False
    assert furnace_step is not None
    assert furnace_step.tool == "craft"
    assert furnace_step.arguments == {"item": "furnace", "count": 1}

    fuel_state = s4_state(
        inventory={
            "crafting_table": 1,
            "stone_pickaxe": 1,
            "stick": 4,
            "porkchop": 2,
            "furnace": 1,
            "raw_iron": 3,
            "oak_planks": 1,
        },
    )
    complete, fuel_step = choose_s4_preflight_action(fuel_state, {"s4_food_reserve_ready": True})
    assert complete is False
    assert fuel_step is not None
    assert fuel_step.tool == "smelt_batch"
    assert fuel_step.arguments == {
        "item": "raw_iron",
        "count": 1,
        "output": "iron_ingot",
        "fuel": "oak_planks",
    }
    assert fuel_step.verify == {"type": "inventory", "items": {"iron_ingot": 1}}
    fuel_state["inventory"].pop("furnace")
    fuel_state["nearby_owned_furnace"] = True
    assert choose_s4_preflight_action(fuel_state, {"s4_food_reserve_ready": True}) == (False, fuel_step)


@pytest.mark.asyncio
async def test_supervisor_crafts_existing_diamonds_without_food_or_day_gates(tmp_path):
    store, task = make_store_task(tmp_path)
    state = s4_state(
        y=64,
        dimension="the_nether",
        health=4,
        food=0,
        is_day=False,
        shelter={
            "inside": True,
            "sealed": True,
            "size": 4,
            "position": {"x": -10.0, "y": 64.0, "z": 159.0},
        },
        inventory={
            "crafting_table": 1,
            "stick": 2,
            "diamond": 3,
        },
    )
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments)))
        assert tool == "craft"
        state["inventory"]["diamond_pickaxe"] = 1
        state["revision"] += 1
        return ActionResult(
            action_id,
            True,
            status="succeeded",
            data={"observation": observation(state)},
        )

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, supervisor._new_state())
    store.set_status(task.id, "active")

    result = await supervisor.run(task.id, resume=True)

    assert result["status"] == "done"
    assert calls == [("craft", {"item": "diamond_pickaxe", "count": 1})]
    store.close()


@pytest.mark.asyncio
async def test_supervisor_records_only_fresh_verified_descent_then_searches_diamonds(tmp_path):
    store, task = make_store_task(tmp_path)
    state = s4_state(y=26)
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments), action_id))
        if tool == "strip_mine":
            state["position"]["y"] = 14.0
            state["revision"] += 1
            return ActionResult(
                action_id,
                True,
                status="succeeded",
                data={"observation": observation(state)},
            )
        assert tool == "mine_collect"
        raise ActionError(
            "Bridge 在钻石采集期间断开",
            status="unknown",
            action_id=action_id,
            receipt_confirmed=False,
        )

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, saved_s4_state(supervisor))
    store.set_status(task.id, "active")

    result = await supervisor.run(task.id, resume=True)

    assert result["status"] == "unknown"
    saved = store.load_goal_state(task.id)
    assert [call[0] for call in calls] == ["strip_mine", "mine_collect"]
    assert calls[0][1]["shaft"] == 12
    assert saved["s4_descent_segments"] == 1
    assert saved["s4_diamond_no_progress"] == 0
    assert saved["counters"]["method_failures"].get("s4:descend:0:14", 0) == 0
    assert saved["pending_action"]["tool"] == "mine_collect"
    assert saved["pending_action"]["baseline_diamond_count"] == 0
    store.close()


@pytest.mark.parametrize(("y", "reported_stock", "next_tool"), [
    (6, 1, "strip_mine"),
    (-56, 1, "explore_mining_site"),
    (6, 2, "mine_collect"),
])
@pytest.mark.asyncio
async def test_supervisor_replans_guarded_diamond_search_from_verified_partial_stock(tmp_path, y, reported_stock, next_tool):
    store, task = make_store_task(tmp_path)
    state = s4_state(y=y, surface_access={"sky_light": 0, "covered_footing": True})
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments)))
        if len(calls) == 1:
            state["inventory"]["diamond"] = 1
            state["revision"] += 1
            raise ActionError("矿口没有更多安全路线", action_id=action_id, receipt_confirmed=True, data={
                "observation": observation(state),
                "resource_search": {
                    "resource": "diamond_ore", "local_routes_exhausted": True, "inventory_count": reported_stock,
                },
            })
        raise ActionError("结束测试观察", status="unknown", action_id=action_id)

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, supervisor._new_state())
    store.set_status(task.id, "active")

    result = await supervisor.run(task.id, resume=True)
    assert result["status"] == "unknown"
    assert [tool for tool, _ in calls] == ["mine_collect", next_tool]
    assert calls[0][1]["dry_ore_approach"] is True
    if next_tool == "strip_mine":
        assert calls[1][1]["shaft"] == 12
    elif next_tool == "explore_mining_site":
        assert calls[1][1]["connected_route"] is True
        assert calls[1][1]["avoid_positions"] == [state["position"]]
    last = store.load_goal_state(task.id)["s4_last_diamond_search"]
    assert last["observed"] == 1
    assert last["local_routes_exhausted"] is (reported_stock == 1)
    store.close()


@pytest.mark.parametrize("diamonds_gained", [0, 1])
@pytest.mark.asyncio
async def test_s4_crafts_a_stone_pickaxe_after_a_confirmed_diamond_opening_tool_stop(tmp_path, diamonds_gained):
    store, task = make_store_task(tmp_path)
    state = s4_state(y=-12, surface_access={"sky_light": 0, "covered_footing": True})
    state["inventory"]["cobbled_deepslate"] = 8
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments)))
        state["revision"] += 1
        if len(calls) == 1:
            state["inventory"]["diamond"] = diamonds_gained
            raise ActionError("钻矿开口需要补充普通镐", status="blocked", action_id=action_id,
                              receipt_confirmed=True, data={
                "observation": observation(state),
                "phase": "safe_stop",
                "reason": "diamond_pickaxe_needs_durability",
            })
        if tool == "craft":
            assert arguments == {"item": "stone_pickaxe", "count": 1}
            state["inventory"]["stone_pickaxe"] = 1
            state["inventory"]["stick"] -= 2
            return ActionResult(action_id, True, status="succeeded", data={"observation": observation(state)})
        raise ActionError("结束测试观察", status="unknown", action_id=action_id)

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, supervisor._new_state())
    store.set_status(task.id, "active")
    result = await supervisor.run(task.id, resume=True)

    assert result["status"] == "unknown"
    assert [tool for tool, _ in calls] == ["mine_collect", "craft", "mine_collect"]
    assert all(args["dry_ore_approach"] for tool, args in calls if tool == "mine_collect")
    assert state["inventory"]["diamond"] == diamonds_gained
    assert state["inventory"]["iron_pickaxe"] == 1
    searches = [event["payload"]["method_key"] for event in store.events(task.id)
                if event["kind"] == "goal_action_started" and event["payload"]["tool"] == "mine_collect"]
    assert len(searches) == 2 and searches[0] != searches[1]
    store.close()


@pytest.mark.parametrize("ground", ["same", "moved", "ledge", "ledge_blocked"])
@pytest.mark.asyncio
async def test_s4_replenishment_uses_local_iron_evidence_to_change_search_or_site(tmp_path, ground):
    store, task = make_store_task(tmp_path)
    on_ledge = ground.startswith("ledge")
    state = s4_state(
        position={"x": -72.47, "y": 74, "z": 217.5},
        surface_access={"sky_light": 15, "dry_footing": True, "connected_land": not on_ledge},
        inventory={"diamond": 1, "stone_pickaxe": 1, "raw_iron": 1, "stick": 4, "crafting_table": 1,
                   "furnace": 1, "coal": 2, "cooked_porkchop": 6},
    )
    failed = [{"x": -77, "y": 67, "z": 221}, {"x": -78, "y": 68, "z": 222}]
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments)))
        state["revision"] += 1
        if len(calls) == 1:
            origin = state["position"]
            state["position"] = {"x": -70.50, "y": 75, "z": 219.70}
            end = observation(state)
            if ground == "moved":
                state["position"] = {"x": -57.50, "y": 75, "z": 219.70}
                state["revision"] += 1
            raise ActionError("找不到可用的采铁脚位", status="blocked", action_id=action_id, receipt_confirmed=True, data={
                "reason": "ore_route_stalled", "collected": 0, "observation": end,
                "resource_search": {"resource": "iron_ore", "origin": origin, "range": 64, "attempted": 512,
                                    "route_scans": 6, "inventory_count": 1, "failed_positions": failed},
            })
        if tool == "explore_mining_site":
            origin = dict(state["position"])
            result = {"origin": origin, "attempted_positions": []}
            if ground == "ledge_blocked":
                raise ActionError("未找到有支撑的干路", status="blocked", action_id=action_id, receipt_confirmed=True,
                                  data={"relocation": result, "observation": observation(state)})
            state["position"] = {"x": -87.5, "y": 72, "z": 217.5}
            state["surface_access"]["connected_land"] = True
            result["destination"] = state["position"]
            return ActionResult(action_id, True, status="succeeded",
                                data={"relocation": result, "observation": observation(state)})
        if tool == "mine_collect":
            state["inventory"]["raw_iron"] = 3
            return ActionResult(action_id, True, status="succeeded", data={"observation": observation(state)})
        raise ActionError("结束测试观察", status="unknown", action_id=action_id)

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, saved_s4_state(supervisor))
    store.set_status(task.id, "active")
    result = await supervisor.run(task.id, resume=True)

    assert result["status"] == "unknown"
    relocation_tools = ["explore_mining_site"] if on_ledge else []
    assert [tool for tool, _ in calls] == ["mine_collect", *relocation_tools, "mine_collect", "smelt_batch"]
    original = calls[0][1]
    assert original == {"block": "iron_ore", "count": 3, "range": 64}
    if on_ledge:
        assert calls[1][1] == {"min_distance": 12, "avoid_positions": failed, "connected_route": True,
                               "surface_route": True, "allow_supported_drop": True}
    assert calls[-2][1] == ({**original, "avoid_positions": failed} if ground in {"same", "ledge_blocked"} else original)
    assert state["inventory"]["raw_iron"] == 3
    store.close()


@pytest.mark.asyncio
async def test_supervisor_routes_confirmed_safe_stop_once_and_counts_physical_failure(tmp_path):
    store, task = make_store_task(tmp_path)
    state = s4_state()
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments), action_id))
        state["revision"] += 1
        data = {"observation": observation(state)}
        if tool == "strip_mine" and arguments.get("shaft") is not False:
            data.update(
                {
                    "phase": "safe_stop",
                    "reason": "no_safe_stair",
                    "position": dict(state["position"]),
                    "target_y": -56,
                    "candidates": [],
                }
            )
            return ActionResult(action_id, False, status="blocked", data=data)
        return ActionResult(
            action_id,
            False,
            status="blocked",
            detail="横向路径未找到矿石",
            data=data,
        )

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    store.save_goal_state(task.id, saved_s4_state(supervisor))
    store.set_status(task.id, "active")

    result = await supervisor.run(task.id, resume=True)

    saved = store.load_goal_state(task.id)
    assert result["status"] == "blocked"
    assert [call[0] for call in calls] == ["strip_mine", "strip_mine"]
    assert calls[1][1]["shaft"] is False
    assert calls[1][1]["length"] == 12
    assert saved["s4_safe_stair_stops"] == 1
    assert saved["s4_safe_route_fallback_pending"] is True
    assert saved.get("s4_safe_route_fallback_used") is not True
    assert saved["counters"]["attempts"]["s4:descend:0:47"] == 1
    assert saved["counters"]["method_failures"]["s4:descend:0:47"] == 1
    assert saved["action_history"][0]["action_id"] == calls[0][2]
    assert saved["action_history"][0]["result_data"]["reason"] == "no_safe_stair"
    store.close()


@pytest.mark.asyncio
async def test_supervisor_tunnels_sideways_after_returning_to_the_same_unsupported_ledge(tmp_path):
    store, task = make_store_task(tmp_path)
    ledge = {"x": -73, "y": 26, "z": 335}
    state = s4_state(position=dict(ledge), surface_access={"sky_light": 0})
    calls = []

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, arguments))
        state["revision"] += 1
        state["position"]["x"] += 8
        state["inventory"]["diamond_pickaxe"] = 1
        return ActionResult(action_id, True, status="succeeded", data={"observation": observation(state)})

    supervisor = GoalSupervisor(GOALS["S4"], store, dispatch, lambda: state)
    evidence = {"position": ledge, "candidates": [{"loaded": True, "reason": "unsupported"} for _ in range(4)]}
    store.save_goal_state(task.id, saved_s4_state(
        supervisor, s4_safe_route_fallback_pending=True,
        s4_last_descent_failure={"data": evidence}, s4_surface_stops=[ledge],
    ))
    store.set_status(task.id, "active")

    result = await supervisor.run(task.id, resume=True)

    assert result["status"] == "done"
    assert calls == [("strip_mine", {"direction": "east", "length": 8, "branches": 0, "torchInterval": 0})]
    store.close()


@pytest.mark.asyncio
async def test_resume_reconciles_known_safe_stop_without_double_counting_or_replaying(tmp_path):
    store, task = make_store_task(tmp_path)
    state = s4_state()
    state["revision"] = 21
    calls = []
    safe_stop_data = {
        "phase": "safe_stop",
        "reason": "no_safe_stair",
        "position": dict(state["position"]),
        "target_y": -56,
        "candidates": [],
        "observation": observation(state),
    }

    async def dispatch(tool, arguments, timeout_s=0.0, action_id="", **kwargs):
        calls.append((tool, dict(arguments), action_id))
        raise ActionError(
            "横向路线结果未知",
            status="unknown",
            action_id=action_id,
            receipt_confirmed=False,
        )

    async def action_status(action_id):
        if action_id == "known-descent":
            return ActionStatusResult(
                action_id, "blocked", "没有安全阶梯", safe_stop_data
            )
        return ActionStatusResult(action_id, "unknown", "没有终态回执")

    supervisor = GoalSupervisor(
        GOALS["S4"], store, dispatch, lambda: state, action_status=action_status
    )
    saved = saved_s4_state(supervisor)
    saved.update(
        {
            "status": "disconnected",
            "pending_action": {
                "action_id": "known-descent",
                "goal_id": "stage:s4",
                "method_id": "s4_diamond_adaptive",
                "method_key": "s4:descend:0:-56",
                "tool": "strip_mine",
                "arguments": {"shaft": 12, "length": 1},
                "expected_condition": {"type": "s4_depth_reached", "target_y": -56},
                "effect_class": "non_replayable",
                "session_id": "s4-session",
                "revision": 20,
                "status": "disconnected",
                "receipt_confirmed": False,
                "result_data": {},
            },
            "recovery": {
                "needs_reconcile": True,
                "reason": "bridge_disconnected",
                "baseline_session_id": "s4-session",
                "baseline_revision": 20,
            },
        }
    )
    store.save_goal_state(task.id, saved)
    store.set_status(task.id, "disconnected")

    first = await supervisor.run(task.id, resume=True)

    assert first["status"] == "unknown"
    after_first = store.load_goal_state(task.id)
    assert after_first["s4_safe_stair_stops"] == 1
    assert after_first["counters"]["method_failures"]["s4:descend:0:-56"] == 1
    assert after_first["pending_action"]["method_key"] == "s4:ore_horizontal_fallback"
    assert len([item for item in after_first["action_history"] if item.get("action_id") == "known-descent"]) == 1

    state["revision"] = 22
    second = await supervisor.run(task.id, resume=True)
    after_second = store.load_goal_state(task.id)

    assert second["status"] == "blocked"
    assert after_second["s4_safe_stair_stops"] == 1
    assert after_second["counters"]["method_failures"]["s4:descend:0:-56"] == 1
    assert len([item for item in after_second["action_history"] if item.get("action_id") == "known-descent"]) == 1
    assert len(calls) == 1
    store.close()


@pytest.mark.parametrize("terminal_status", ["unknown", "partial"])
@pytest.mark.asyncio
async def test_nonreplayable_unknown_or_partial_descent_never_advances_segment(
    tmp_path, terminal_status
):
    store, task = make_store_task(tmp_path)
    state = s4_state(y=-56.0, revision=21)
    dispatches = []

    async def dispatch(*args, **kwargs):
        dispatches.append(args)
        raise AssertionError("non-replayable action must not be reissued")

    async def action_status(action_id):
        data = {"observation": observation(state)}
        return ActionStatusResult(action_id, terminal_status, "终态不提供可重放证据", data)

    supervisor = GoalSupervisor(
        GOALS["S4"], store, dispatch, lambda: state, action_status=action_status
    )
    saved = saved_s4_state(supervisor)
    saved.update(
        {
            "status": "unknown",
            "pending_action": {
                "action_id": f"descent-{terminal_status}",
                "goal_id": "stage:s4",
                "method_id": "s4_diamond_adaptive",
                "method_key": "s4:descend:0:-56",
                "tool": "strip_mine",
                "arguments": {"shaft": 12, "length": 1},
                "expected_condition": {"type": "s4_depth_reached", "target_y": -56},
                "effect_class": "non_replayable",
                "session_id": "s4-session",
                "revision": 20,
                "status": "unknown",
                "receipt_confirmed": False,
            },
            "recovery": {
                "needs_reconcile": True,
                "reason": "bridge_disconnected",
                "baseline_session_id": "s4-session",
                "baseline_revision": 20,
            },
        }
    )
    store.save_goal_state(task.id, saved)
    store.set_status(task.id, "unknown")

    result = await supervisor.run(task.id, resume=True)

    after = store.load_goal_state(task.id)
    assert result["status"] == "blocked"
    assert after.get("s4_descent_segments", 0) == 0
    assert after["unresolved_action"]["action_id"] == f"descent-{terminal_status}"
    assert after["unresolved_action"]["status"] == terminal_status
    assert after["unresolved_action"]["receipt_confirmed"] is (terminal_status == "partial")
    assert after["counters"]["attempts"].get("s4:descend:0:-56", 0) == 0
    assert dispatches == []

    resumed = await supervisor.run(task.id, resume=True)

    assert resumed["status"] == "blocked"
    assert dispatches == []
    store.close()
