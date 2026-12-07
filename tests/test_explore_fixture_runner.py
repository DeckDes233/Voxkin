from __future__ import annotations

import argparse
from copy import deepcopy

import pytest

from test_run_stage_isolation import run_stage


class FixtureClock:
    elapsed = 0.0

    def time(self):
        return 1000.0 + self.elapsed

    def monotonic(self):
        return self.elapsed

    def sleep(self, duration):
        self.elapsed += duration


class ExploreWire:
    def __init__(self, clock, *, motion, late_dispatch):
        self.clock = clock
        self.motion = motion
        self.late_dispatch = late_dispatch
        self.calls = []
        self.receipts = []
        self.revision = 1
        self.goal = {"goal_id": 17, "status": "active", "intent_revision": 1, "net_direction_blocks": 0}
        self.origin = {"x": 0, "y": 64, "z": 0}
        self.point = dict(self.origin)

    def observation(self):
        self.revision += 1
        return {"alive": True, "session_id": "session-1", "revision": self.revision,
                "dimension": "overworld", "world_id": "copied-world", "position": dict(self.point)}

    def segment(self, direction):
        count = len(self.receipts) + 1
        before = dict(self.point)
        if self.motion:
            self.point["x"] += 3 * direction["x"]
            self.point["z"] += 3 * direction["z"]
        self.receipts.append({
            "action_id": f"action-{count}", "tool": "explore_segment", "status": "partial" if self.motion else "blocked",
            "receipt_confirmed": True, "started_at": self.clock.time(), "resolved_at": self.clock.time(),
            "session_id": "session-1", "baseline_world_id": "copied-world", "dimension": "overworld",
            "revision": self.revision, "baseline_position": before,
            "arguments": {"direction": direction, "intent_revision": self.goal["intent_revision"]},
            "result_data": {"started": True, "reason": "segment_completed" if self.motion else "path_unreachable",
                            "observation": self.observation()},
        })
        self.goal.update(position=dict(self.point), net_direction_blocks=3.0 if self.motion else 0.0,
                         last_segment_reason=self.receipts[-1]["result_data"]["reason"])

    def http(self, url, payload=None, timeout=10.0):
        path = url.removeprefix("http://127.0.0.1:8766")
        self.calls.append((path, deepcopy(payload)))
        if path == "/api/goals/explore":
            if not self.receipts:
                self.goal.update(request_id=payload["request_id"], direction=payload["direction"])
                self.segment(self.goal["direction"])
        elif path == "/api/goals/17/pause" and payload == {}:
            self.goal["status"] = "paused_by_user"
        elif path == "/api/goals/17/direction":
            assert self.goal["status"] == "paused_by_user"
            self.goal.update(direction=payload["direction"], intent_revision=2, net_direction_blocks=0)
        elif path == "/api/goals/17/resume" and payload == {}:
            self.goal["status"] = "active"
            self.segment(self.goal["direction"])
        elif path == "/api/goals/17/cancel" and payload == {}:
            self.goal["status"] = "cancelled"
        elif path == "/api/run/status":
            if self.late_dispatch and self.goal["status"] == "cancelled" and len(self.receipts) == 2:
                self.segment(self.goal["direction"])
                self.receipts[-1]["started_at"] = self.clock.time() + 0.5
            return {"stage": "explore", "task_id": 17, "running": self.goal["status"] == "active",
                    "action_budget": {"used": len(self.receipts)}, "goal": {"action_history": deepcopy(self.receipts)}}
        else:
            assert path == "/api/goals/17" and payload is None
        return deepcopy(self.goal)


@pytest.mark.parametrize("flags", [
    ["--fixture-explore"],
    ["--fixture-explore", "--saved-world-fixture", "--fixture-command", "time set day"],
    ["--fixture-explore", "--saved-world-fixture", "--bridge-entry", "custom.js"],
    ["--fixture-explore", "--saved-world-fixture", "--explore-direction", "north"],
])
def test_explore_fixture_rejects_nonstandard_entry_before_launch(flags, monkeypatch):
    args = run_stage.build_parser().parse_args(flags)
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda self: args)
    monkeypatch.setattr(run_stage, "natural_launch_claim", lambda *_: pytest.fail("不应尝试认领"))
    with pytest.raises(SystemExit):
        run_stage.main()


@pytest.mark.parametrize(
    "motion,late_dispatch,expected_status",
    [(True, False, "done"), (False, False, "movement_unverified"), (True, True, "cancel_unverified")],
)
def test_explore_fixture_reports_controls_movement_and_postcancel_dispatch_separately(
        motion, late_dispatch, expected_status, monkeypatch):
    clock = FixtureClock()
    wire = ExploreWire(clock, motion=motion, late_dispatch=late_dispatch)
    args = argparse.Namespace(
        studio="http://127.0.0.1:8766", saved_world_fixture=True, isolated_mode=True,
        _natural_run_token="test-owner", stage_timeout=1.0, difficulty="normal",
        explore_direction="east", explore_redirect="north",
    )
    monkeypatch.setattr(run_stage, "http_json", wire.http)
    monkeypatch.setattr(run_stage, "natural_observation", lambda *_: wire.observation())
    monkeypatch.setattr(run_stage, "time", clock)

    result = run_stage.run_explore_fixture(args, 1)

    assert result["status"] == expected_status and result["ok"] is (expected_status == "done")
    assert result["controls_verified"] is not late_dispatch
    assert result["movement_verified"] is motion
    assert [call for call in wire.calls if call[1] is not None] == [
        ("/api/goals/explore", result["request"]), ("/api/goals/explore", result["request"]),
        ("/api/goals/17/pause", {}), ("/api/goals/17/direction", {"direction": {"x": 0, "z": -1}}),
        ("/api/goals/17/resume", {}), ("/api/goals/17/cancel", {}),
    ]
    assert result["initial_leg"]["dispatched_action_ids"] == ["action-1"]
    assert result["redirected_leg"]["dispatched_action_ids"] == ["action-2"]
    assert result["redirected_leg"]["receipts"][0]["direction_projection_blocks"] == (3.0 if motion else 0.0)
    assert result["after_cancel"]["new_action_ids"] == (["action-3"] if late_dispatch else [])


def test_explore_fixture_rejects_foreign_or_unstarted_observation():
    wire = ExploreWire(FixtureClock(), motion=True, late_dispatch=False)
    wire.goal["direction"] = {"x": 1, "z": 0}
    wire.segment(wire.goal["direction"])
    row = wire.receipts[0]
    original = row["result_data"]
    assert run_stage._explore_progress_row(row)["direction_projection_blocks"] == 3.0
    for invalid in ({"started": False}, {"observation": {**original["observation"], "session_id": "foreign"}}):
        assert run_stage._explore_progress_row({**row, "result_data": {**original, **invalid}})[
            "direction_projection_blocks"
        ] is None


def test_run_once_routes_g2_through_standard_owned_startup(monkeypatch):
    calls = []
    args = argparse.Namespace(fixture_explore=True, saved_world_fixture=True, isolated_mode=True,
                              _natural_run_token="token", studio="loopback")
    process = object()
    monkeypatch.setattr(run_stage, "ensure_runtime_marker_allows_launch", lambda token: calls.append(token))
    monkeypatch.setattr(run_stage, "ensure_studio", lambda _args: calls.append("studio"))
    monkeypatch.setattr(run_stage, "ensure_bridge", lambda _args: calls.append("bridge"))
    monkeypatch.setattr(run_stage, "stop_server", lambda _args: calls.append("stop"))
    monkeypatch.setattr(run_stage, "start_server", lambda _args: calls.append("start") or process)
    monkeypatch.setattr(run_stage, "wait_for_bridge", lambda studio, **kw: calls.append(studio) or True)
    monkeypatch.setattr(run_stage, "run_explore_fixture", lambda runtime, index: (runtime._isolated_server_process, index))

    assert run_stage.run_once(args, 1) == (process, 1)
    assert calls == ["token", "studio", "bridge", "stop", "start", "loopback"]
