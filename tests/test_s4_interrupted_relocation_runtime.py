from __future__ import annotations

import asyncio
import time

import pytest

from test_s4_interrupted_relocation import BLOCKED_CANDIDATE, ORIGINAL_STOP, saved_trace
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import goal_for_stage
from voxkin.agent.progress_budget import observe_progress
from voxkin.agent.progress_monitor import initialize_monitor
from voxkin.agent.s4_horizontal_recovery import S4_HORIZONTAL_HAZARD
from voxkin.agent.s4_surface_renewal import S4_SURFACE_RENEWAL
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    "valid", "no_swim_reconciliation", "already_paid_action", "outside_action_window", "hard_deadline",
    "no_supported_ascent", "no_paid_incident", "stale_retry", "stale_cap", "stale_after_stop", "started", "unknown",
])
async def test_n08_only_reuses_the_last_paid_action_after_verified_water_recovery(tmp_path, mode):
    snapshot, trace, events = saved_trace()
    snapshot["inventory"].update({"crafting_table": 1, "iron_sword": 1, "shield": 1, "mutton": 7,
                                  "stick": 9, "cobblestone": 64})
    snapshot.update(shelter={"inside": False}, on_fire=False, food=19)
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S4", stage="S4")
    calls, sent_at = [], []

    async def dispatch(tool, args, timeout, *, action_id, **kwargs):
        calls.append((tool, args))
        sent_at.append(store.load_goal_state(task.id))
        if mode == "unknown":
            return ActionResult(action_id, False, status="unknown")
        if (mode == "stale_cap" or len(calls) == 1 and mode in {"stale_retry", "stale_after_stop", "started"}):
            snapshot["revision"] += 1
            if mode == "stale_after_stop":
                runtime.stop("user_stop")
            return ActionResult(action_id, False, status="blocked", data={
                "started": mode == "started", "observation": dict(snapshot),
                "admission": {"started": False, "retryable": True, "source": "bridge", "reason": "stale_observation"},
            })
        success_call = 2 if mode == "stale_retry" else 1
        if len(calls) == success_call:
            snapshot.update(position={"x": 54.5, "y": 64, "z": 227.5}, revision=snapshot["revision"] + 2,
                            surface_access={"sky_light": 0, "covered_footing": True, "settled_dry_footing": True,
                                            "exit": {"x": 54, "y": 70, "z": 227}})
            return ActionResult(action_id, True, status="succeeded", data={"observation": dict(snapshot)})
        return ActionResult(action_id, False, status="unknown")

    runtime = GoalRuntime(goal_for_stage("S4", budget_mode="adaptive"), store, dispatch, lambda: snapshot)
    checkpoint = runtime._new_state()
    initialize_monitor(checkpoint)
    observe_progress(checkpoint, snapshot, time.time())
    checkpoint.update(status="blocked", block_reason="budget_recovery_exhausted", s4_food_reserve_ready=True,
                      deadline_at=time.time() - 30, s4_safe_route_fallback_pending=True,
                      s4_horizontal_stop=ORIGINAL_STOP, s4_descent_segments=4, action_history=trace["action_history"])
    checkpoint[S4_HORIZONTAL_HAZARD] = trace[S4_HORIZONTAL_HAZARD]
    checkpoint["counters"]["actions"] = 32
    checkpoint["progress_watchdog"]["action_limit"] = 33
    monitor = checkpoint["autonomy"]
    monitor.update(phase="SUSPENDED", reason="budget_recovery_exhausted", review_reason="s4_verified_horizontal_retreat",
                   s4_horizontal_recovery_incident="hazard", escalations=2, local_recoveries=1, dispatches=41)
    if mode == "already_paid_action":
        monitor["s4_interrupted_relocation_proofs"] = ["dry-route"]
    elif mode == "outside_action_window":
        checkpoint["progress_watchdog"]["action_limit"] = 32
    elif mode == "hard_deadline":
        monitor["hard_deadline_at"] = time.time() - 1
    elif mode == "no_swim_reconciliation":
        events[0]["payload"]["verified"] = False
    elif mode == "no_supported_ascent":
        snapshot["overworld_mining_exits"].pop("retreat")
    elif mode == "no_paid_incident":
        monitor["s4_horizontal_recovery_incident"] = "another"
    store.save_goal_state(task.id, checkpoint, task_status="blocked")
    for event in events:
        store.log_event(task.id, event["kind"], event["payload"])

    result = await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)

    saved = store.load_goal_state(task.id)
    assert saved["autonomy"]["hard_deadline_at"] == monitor["hard_deadline_at"]
    assert saved["autonomy"]["local_recoveries"] == 1 and saved["autonomy"]["escalations"] == 2
    assert saved["s4_descent_segments"] == 4
    assert saved["action_history"][0]["action_id"] == "dry-route" and saved["action_history"][0]["status"] == "failed"
    if mode in {"valid", "stale_retry"}:
        assert result["status"] == "unknown"
        assert calls == [("strip_mine", {"rise": 8, "direction": "south"})] * (2 if mode == "stale_retry" else 1) + [
            ("strip_mine", {"rise": 6, "direction": "south"}),
        ]
        assert sent_at[0]["counters"]["actions"] == 33 and sent_at[0]["deadline_at"] == checkpoint["deadline_at"]
        assert sent_at[0]["progress_watchdog"]["action_limit"] == 33
        assert sent_at[0]["autonomy"]["s4_interrupted_relocation_proofs"] == ["dry-route"]
        assert S4_SURFACE_RENEWAL not in sent_at[0]
        assert saved[S4_SURFACE_RENEWAL]["highest_y"] == 64 and saved[S4_SURFACE_RENEWAL]["start_y"] == 56
        assert saved[S4_SURFACE_RENEWAL]["avoid_mining_landings"] == [ORIGINAL_STOP, BLOCKED_CANDIDATE]
        assert saved["autonomy"]["dispatches"] == (44 if mode == "stale_retry" else 43)
        assert saved["counters"]["actions"] == 34
        if mode == "stale_retry":
            assert sent_at[1]["counters"]["actions"] == 33 and sent_at[1]["deadline_at"] == checkpoint["deadline_at"]
            rejected = saved["action_history"][2]
            assert rejected["status"] == "rejected_before_start" and rejected["s4_interrupted_relocation_reservation_released"]
    elif mode in {"stale_cap", "stale_after_stop", "started", "unknown"}:
        expected_calls = 3 if mode == "stale_cap" else 1
        released = mode in {"stale_cap", "stale_after_stop"}
        assert len(calls) == expected_calls
        assert saved["autonomy"]["s4_interrupted_relocation_proofs"] == ([] if released else ["dry-route"])
        assert saved["counters"]["actions"] == (32 if released else 33)
        assert saved["autonomy"]["dispatches"] == 41 + expected_calls
        assert saved["deadline_at"] == checkpoint["deadline_at"]
        assert S4_SURFACE_RENEWAL not in saved
        if mode == "stale_cap":
            assert result["status"] == "blocked" and saved["block_reason"] == "budget_admission_retries"
            assert list(saved["counters"]["admission_retries"].values()) == [3]
            await asyncio.wait_for(runtime.run(task.id, resume=True), timeout=3)
            assert len(calls) == expected_calls
    else:
        assert result["status"] == "blocked" and calls == []
        assert saved["counters"]["actions"] == 32 and saved["autonomy"]["dispatches"] == 41
        assert S4_SURFACE_RENEWAL not in saved
        if mode != "no_paid_incident":
            assert saved["deadline_at"] == checkpoint["deadline_at"]
    store.close()
