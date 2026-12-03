from copy import deepcopy

from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS
from voxkin.agent.obsidian_return import next_obsidian_waypoint, record_obsidian_trip, restore_obsidian_trip
from voxkin.agent.runner import StepSpec
from voxkin.agent.tasks import TaskStore


def receipt(action, tool, key, position, *, wet=False, dimension="overworld", filled=False):
    obs = {"session_id": "game", "revision": 5, "position": dict(zip("xyz", position)), "alive": True,
           "ready": True, "dimension": dimension, "inventory": {"obsidian": 4, "water_bucket" if filled else "bucket": 1},
           "surface_access": {"in_water": True} if wet else {"sky_light": 0}}
    return {"action_id": str(action), "goal_id": "stage:s5", "method_key": key, "tool": tool,
            "receipt_confirmed": True, "revision": 4, "started_at": action, "session_id": "game", "status": "succeeded",
            "result_data": {"observation": obs}}


def test_verified_workface_uses_witnessed_bank_and_round_trip_legs():
    ledger = {"goal_id": "stage:s5", "stage": "S5"}
    cast = receipt(1, "collect_obsidian", "s5:collect_obsidian", (1, -55, 2), wet=True)
    cast.update(status="blocked", result_detail="动作 collect_obsidian 执行失败: 黑曜石已生成，但没有成功收回水源")
    bank = receipt(2, "collect_obsidian", "s5:collect_obsidian", (1, -54, 4))
    stair = receipt(3, "strip_mine", "s5:water_surface:0:ascent", (2, -48, 10))
    top = receipt(4, "goto", "s5:water_surface:0:exit", (4, -43, 15))
    refill = receipt(5, "collect_obsidian", "s5:collect_obsidian", (11, -40, 18), filled=True)
    for row in (cast, bank, stair, top, refill):
        record_obsidian_trip(ledger, row, row["result_data"])
    trip = ledger["s5_obsidian_trip"]
    assert trip["site"]["y"] == -55 and [p["y"] for p in trip["outward"]] == [-54, -48, -43]
    for start, want in ((refill, -43), (top, -48), (stair, -54), (bank, -54)):
        assert next_obsidian_waypoint(trip, start["result_data"]["observation"])["y"] == want
    blocked = receipt(6, "goto", "s5:obsidian_return:1:2", (1, -50, 8))
    blocked["result_data"]["reason"] = "obsidian_return_unreachable"
    record_obsidian_trip(ledger, blocked, blocked["result_data"])
    assert next_obsidian_waypoint(trip, top["result_data"]["observation"]) is None


def test_old_restore_requires_real_cast_and_only_accepts_verified_exit_targets():
    cast = receipt(1, "collect_obsidian", "s5:collect_obsidian", (0, 0, 0))
    cast["result_data"]["reason"] = "casting_water_not_reclaimed"
    stair = receipt(2, "strip_mine", "s5:water_surface:0:ascent", (0, 6, 6))
    target = {"x": 0, "y": 12, "z": 12}
    events = [{"kind": "goal_action_started", "created_at": 3, "payload": {"action_id": "exit",
               "goal_id": "stage:s5", "session_id": "game", "tool": "goto", "method_key": "s5:water_surface:0:exit",
               "arguments": target}}]
    def restore(rows, journal):
        ledger = {"goal_id": "stage:s5", "stage": "S5", "action_history": rows}
        restore_obsidian_trip(ledger, lambda: journal)
        return ledger.get("s5_obsidian_trip")
    assert restore([cast, stair], events)["outward"][-1]["y"] == 6
    finished = {"kind": "goal_action_finished", "created_at": 4,
                "payload": {"action_id": "exit", "tool": "goto", "status": "succeeded"}}
    assert restore([cast, stair], [*events, finished])["outward"][-1] == target
    for invalid in ("session_id", "dimension", "receipt", "goal", "revision"):
        bad = deepcopy(cast)
        if invalid == "receipt":
            bad["receipt_confirmed"] = False
        elif invalid == "goal":
            bad["goal_id"] = "other"
        else:
            bad["result_data"]["observation"][invalid] = 3 if invalid == "revision" else "other"
        assert restore([bad, stair], events) is None


def test_supervisor_replans_to_fill_only_then_return_and_mine_at_bank(tmp_path):
    cast = receipt(1, "collect_obsidian", "s5:collect_obsidian", (0, 30, 0))
    cast["result_data"]["reason"] = "casting_water_not_reclaimed"
    climb = receipt(2, "strip_mine", "s5:water_surface:0:ascent:30", (1, 36, 6))
    world = {**climb["result_data"]["observation"], "health": 20, "food": 20, "overworld_mining_hostiles": [],
             "surface_access": {"sky_light": 15}, "position": {"x": 6, "y": 39, "z": 10}}
    ledger = {"stage": "S5", "goal_id": "stage:s5", "action_history": [cast, climb]}
    supervisor = GoalSupervisor(GOALS["S5"], TaskStore(tmp_path / "tasks.db"), None, lambda: world)
    supervisor.state = ledger
    req = StepSpec("收集黑曜石", "collect_obsidian", {"count": 6}, {"type": "inventory", "items": {"obsidian": 6}})
    def choose():
        return supervisor._s5_obsidian_site(req, world, "s5:obsidian")[0]
    fill = choose()
    assert fill.arguments["water_only"] and fill.verify["items"] == {"water_bucket": 1}
    world["inventory"] = {"water_bucket": 1, "obsidian": 4, "diamond_pickaxe": 1}
    assert choose().arguments == {"x": 1, "y": 36, "z": 6, "obsidian_return": True}
    world["position"] = {"x": 1, "y": 36, "z": 6}
    assert choose().arguments == {"x": 0, "y": 30, "z": 0, "obsidian_return": True}
    world["position"] = {"x": 0, "y": 30, "z": 0}
    mine = choose()
    assert mine.tool == "collect_obsidian" and mine.arguments["loaded_lava_only"] and mine.arguments["count"] == 6
