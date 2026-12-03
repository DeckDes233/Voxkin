import json
import sqlite3
from contextlib import closing

from scripts.report_runtime_trials import count_outcomes, read_events


def test_skill_history_distinguishes_real_goal_outcomes_from_rejections_and_missing_receipts(tmp_path):
    database = tmp_path / "tasks.db"
    with closing(sqlite3.connect(database)) as db:
        db.execute("create table events(id integer primary key, task_id integer, created_at real, kind text, payload text)")
        for when, kind, action, extra in [
            (10, "goal_action_started", "ok", {"tool": "mine_collect"}),
            (11, "goal_action_started", "ok", {"tool": "mine_collect"}),
            (14, "goal_action_finished", "ok", {"reconciled": True, "status": "preempted"}),
            (20, "goal_action_finished", "ok", {"reconciled": True, "status": "preempted"}),
            (20, "goal_action_started", "fail", {"tool": "mine_collect"}),
            (26, "goal_action_failed", "fail", {"status": "partial"}),
            (30, "goal_action_started", "rev", {"tool": "mine_collect"}),
            (35, "action_rejected_before_start", "rev", {}),
            (37, "goal_action_started", "unknown", {"tool": "mine_collect"}),
            (39, "goal_action_started", "recovered", {"tool": "raid_fortress"}),
            (42, "goal_action_recovered", "recovered", {"verified": False, "status": "partial"}),
            (46, "goal_action_started", "clock", {"tool": "craft"}),
            (45, "goal_action_finished", "clock", {}),
            (48, "goal_action_started", "outside", {"tool": "eat"}),
            (65, "goal_action_finished", "outside", {}),
        ]:
            db.execute("insert into events(task_id,created_at,kind,payload) values(17,?,?,?)",
                       (when, kind, json.dumps({"action_id": action, **extra})))
        db.commit()
    receipts = count_outcomes(read_events(database, 17, 9, 50))
    assert receipts["dispatch_ids"] == 7
    skills = receipts["by_skill"]
    assert skills["mine_collect"] == {
        "outcomes": {"verified": 1, "partial": 1, "rejected_before_start": 1, "no_terminal": 1},
        "assessed": 2, "verified_rate": 0.5, "timed": 2, "mean_dispatch_to_outcome_s": 5.0,
    }
    assert skills["raid_fortress"]["verified_rate"] == 0
    assert skills["raid_fortress"]["outcomes"] == {"recovered_without_condition": 1}
    assert skills["eat"]["verified_rate"] is None
    assert skills["craft"]["verified_rate"] == 1
    assert skills["craft"]["mean_dispatch_to_outcome_s"] is None


def test_missing_historical_event_schema_has_unknown_skill_history(tmp_path):
    database = tmp_path / "tasks.db"
    with closing(sqlite3.connect(database)) as db:
        db.execute("create table events(id integer primary key, kind text)")
        db.commit()
    assert count_outcomes(read_events(database, 1, 0)) is None
