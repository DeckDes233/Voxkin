import json
import sqlite3
from contextlib import closing

from scripts.report_runtime_trials import read_cognitive_usage, report_paths, summarize_cohort, summarize_trial, summarize_trials


def test_report_includes_actions_before_automatic_resume_but_excludes_the_source_world(tmp_path):
    launch = {"started_at": "1970-01-01T08:01:40.0000000+08:00"}
    (tmp_path / "launch.json").write_text(json.dumps(launch))
    folder = tmp_path / "core" / "data"
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "tasks.db")) as db:
        db.execute("create table events(id integer primary key, task_id integer, created_at real, kind text, payload text)")
        for task, when in [(6, 50), (6, 102), (6, 120), (7, 110), (7, 135)]:
            db.execute("insert into events(task_id,created_at,kind,payload) values(?,?,?,?)",
                       (task, when, "goal_action_started", json.dumps({"action_id": f"{task}/{when}"})))
        db.commit()
    entries = [{
        "event": "stage_result", "stage": stage, "t": elapsed,
        "status": {"task_id": task, "started_at": last_worker, "goal": {"created_at": created}},
    } for stage, elapsed, task, last_worker, created in [("S5", 30, 6, 119, 40), ("S6", 50, 7, 134, 130)]]
    report = tmp_path / "result.json"
    report.write_text(json.dumps(entries))
    checkpoints = summarize_trial("continuation", report)["stages"]
    assert [row["accounting_from"] for row in checkpoints] == ["launch_and_task"] * 2
    assert [row["receipts"]["dispatch_ids"] for row in checkpoints] == [2, 1]

    (tmp_path / "launch.json").unlink()
    legacy = summarize_trial("historical", report)["stages"][0]
    assert legacy["accounting_from"] == "worker_start_only"
    assert legacy["receipts"]["dispatch_ids"] == 1


def test_standard_summary_uses_exact_goal_match_and_excludes_later_receipts(tmp_path):
    world = tmp_path / "world"
    database = world / ".voxkin-studio" / "data" / "tasks.db"
    database.parent.mkdir(parents=True)
    goal = {"stage": "S5", "created_at": 101.25, "updated_at": 122.5, "counters": {"actions": 2}}
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            create table tasks(id integer primary key, stage text, created_at real);
            create table goal_states(task_id integer primary key, payload text);
            create table events(id integer primary key, task_id integer, created_at real, kind text, payload text);
        """)
        db.executemany("insert into tasks values(?,?,?)", [(2, "S5", 101.1), (3, "S5", 101.2), (4, "S4", 101.2)])
        db.executemany("insert into goal_states values(?,?)", [
            (2, json.dumps({**goal, "created_at": 101.250001})), (3, json.dumps(goal)),
            (4, json.dumps({**goal, "stage": "S4"})),
        ])
        db.executemany("insert into events(task_id,created_at,kind,payload) values(?,?,?,?)", [
            (2, 110, "goal_action_started", '{"action_id":"different-task"}'),
            (3, 110, "goal_action_started", '{"action_id":"live"}'),
            (3, 117, "goal_action_finished", '{"action_id":"live"}'),
            (3, 128, "goal_action_started", '{"action_id":"after-resume"}'),
        ])
        db.commit()
    folder = tmp_path / "archived"
    folder.mkdir()
    (folder / "launch.json").write_text(json.dumps({"target": str(world)}))
    report = folder / "stage_summary.json"
    report.write_text(json.dumps({"world_start": "natural", "cleanup_errors": [], "records": [{
        "duration_s": 22.0,
        "stages": [{"stage": "S5", "stage_complete": False, "duration_s": 21.6, "final_goal_state": goal}],
    }]}))
    assert report_paths(folder) == [report]
    trial = summarize_trial("adaptive", report)
    assert trial["gameplay_elapsed_s"] == 22
    assert trial["elapsed_s"] is trial["java_exit"] is None
    assert trial["clean_shutdown"] is True
    stage = trial["stages"][0]
    assert stage["task_id"] == 3
    assert stage["navigation_cells"] is None
    assert stage["receipts"]["outcomes"] == {"verified": 1}
    assert stage["receipts"]["dispatch_ids"] == 1
    assert stage["stage_time_basis"] == "stage_request_to_terminal"
    assert summarize_cohort([trial])["runner_clean_seconds_total"] is None

    old_report = tmp_path / "result.json"
    old_report.write_text(json.dumps([
        {"event": "goal", "stage": "S5", "task": 8, "t": 3.5},
        {"event": "stage_result", "stage": "S5", "status": {"task_id": 8, "stage_complete": True}, "t": 9.5},
    ]))
    combined = summarize_cohort([trial, summarize_trial("adaptive", old_report)])
    assert combined["milestones_per_sampled_hour"] is None
    assert combined["spanned_stage_seconds"] is None
    assert combined["stage_timings"] == {
        "first_observation_to_terminal": {"spanned_stage_seconds": 6.0, "milestones_per_sampled_hour": 600.0},
        "stage_request_to_terminal": {"spanned_stage_seconds": 21.6, "milestones_per_sampled_hour": 0.0},
    }


def test_registry_handles_multiple_records_with_explicit_task_and_unmeasured_start(tmp_path):
    registry = tmp_path / "runs" / "registry"
    registry.mkdir(parents=True)
    database = tmp_path / "data" / "tasks.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as db:
        db.execute("create table events(id integer primary key, task_id int, created_at real, kind text, payload text)")
        db.execute("insert into events values(1,8,108,'goal_action_started','{\"action_id\":\"r1\"}')")
        db.commit()
    report = registry / "S0-12345.json"
    report.write_text(json.dumps({"task_database": "../../data/tasks.db", "records": [
        {"duration_s": 9, "stages": [{
            "stage": "S0", "duration_s": 9, "stage_started_at": 100, "stage_finished_at": 109,
            "task_id": 8, "stage_complete": True,
        }]},
        {"duration_s": 0, "stage": "S0", "status": "bridge_unavailable", "ok": False},
    ]}))
    assert report_paths(registry) == report_paths(tmp_path) == [report]
    first, second = summarize_trials("registry", report)
    assert first["trial"] == "S0-12345#1"
    assert first["stages"][0]["receipts"]["dispatch_ids"] == 1
    assert second["trial"] == "S0-12345#2"
    assert second["elapsed_s"] is second["gameplay_elapsed_s"] is second["paper_started"] is None
    assert second["stages"] == []
    assert summarize_cohort([first, second])["stages"]["S0"] == {"entered": 1, "passed": 1}


def test_report_preserves_historical_action_rates_and_counts_verified_original_resource_separately(tmp_path):
    database = tmp_path / "tasks.db"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            create table cognitive_calls(task_id int, started real, tokens int, cost_usd real, outcome text);
            create table recovery_experiences(task_id int, recorded real, outcome text, evidence text);
        """)
        db.execute("insert into cognitive_calls values(4,20,200,0,'completed')")
        db.executemany("insert into recovery_experiences values(?,?,?,?)", [
            (4, 10, "success", '{"source":"llm"}'),
            (4, 20, "action_verified", '{"source":"llm","scope":"action"}'),
            (4, 24, "failure", '{"source":"llm","scope":"original_resource"}'),
            (4, 26, "success", '{"source":"local","scope":"original_resource"}'),
            (4, 27, "success", '{"source":"llm","scope":"original_resource"}'),
        ])
        db.commit()
    usage = read_cognitive_usage(database, 4, 9, 25)
    assert usage["calls"] == 1 and usage["tokens_reported"] == 200 and usage["cost_usd_reported"] == 0
    assert usage["llm_recovery_action_outcomes"] == {"success": 2}
    assert usage["llm_original_resource_outcomes"] == {"failure": 1}
    assert usage["verified_llm_recovery_rate"] == 1 and usage["verified_llm_original_resource_rate"] == 0
    assert read_cognitive_usage(database, 4, 8, 15)["verified_llm_original_resource_rate"] is None


def test_chain_evidence_requires_exact_checkout_and_all_ledger_acceptances(tmp_path):
    from scripts.report_runtime_trials import STAGE_IDS, natural_chain_evidence

    commit = "a" * 40
    summary = {"world_start": "natural", "isolated": True, "records": [{}], "cleanup_errors": []}
    initial = {"initial_observation": {"inventory": {}, "alive": True}}
    evidence = {
        "minecraft_version": "1.21.1", "paper_ready_from_log": True,
        "commit": commit, "worktree_clean": True,
        "checkout_after": {"commit": commit, "worktree_clean": True}, "standard_bridge_entry": True,
        "paper_exit_code": 0, "paper_saved_all_dimensions": True,
    }
    stages = [
        {"done": True, "acceptance_confirmed": True, "stage": stage, "task_id": index,
         "stage_completion_evidence": {"goal_id": f"stage:{stage.lower()}", "session_id": "bridge-session", "revision": index}}
        for index, stage in enumerate(STAGE_IDS, 1)
    ]
    assert natural_chain_evidence(summary, initial, stages, evidence, STAGE_IDS)["complete_evidence"]
    assert not natural_chain_evidence(summary, initial, stages[:-1], evidence, STAGE_IDS)["complete_evidence"]

    stages[-1]["stage_completion_evidence"] = None
    changed = {**evidence, "checkout_after": {"commit": "b" * 40, "worktree_clean": True}}
    checks = natural_chain_evidence(summary, initial, stages, changed, STAGE_IDS)
    assert not checks["checks"]["recorded_stage_acceptance"]
    assert not checks["checks"]["clean_checkout"]
    assert natural_chain_evidence({"world_start": "fixture"}, initial, stages, evidence, STAGE_IDS) is None


def test_stage_ledger_only_counts_distinct_verified_collection_progress():
    from scripts.report_runtime_trials import stage_ledger_evidence

    events = [
        ("goal_action_progress", {"action_id": "a", "data": {"item": "coal", "collected": 1}}, 1),
        ("goal_action_progress", {"action_id": "a", "data": {"item": "coal", "collected": 2}}, 2),
        ("goal_action_progress", {"action_id": "b", "data": {"item": "coal", "collected": 4}}, 3),
        ("goal_action_finished", {"action_id": "a"}, 4),
        ("goal_done", {"goal_id": "stage:s3", "evidence": {"inventory": {"coal": 2}, "revision": 14}}, 5),
    ]
    result, gains = stage_ledger_evidence(events)
    assert result == {"goal_id": "stage:s3", "recorded_at": 5, "revision": 14, "inventory": {"coal": 2}}
    assert gains == {"coal": 2}
    assert stage_ledger_evidence(None) == (None, None)


def test_report_preserves_diagnosis_links_without_attributing_local_moves_to_llm(tmp_path):
    from scripts.report_runtime_trials import stage_accounting

    database = tmp_path / "tasks.db"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            create table events(id integer primary key, task_id int, created_at real, kind text, payload text);
            create table cognitive_calls(task_id int, started real, tokens int, cost_usd real, outcome text, request_id text);
            create table recovery_experiences(task_id int, recorded real, outcome text, evidence text, action_id text);
        """)
        db.execute("insert into cognitive_calls values(4,20,30,null,'completed','request')")
        payload = {"request_id": "request", "verified": True, "action_id": "probe", "snapshot": {"unneeded": "data"}}
        db.execute("insert into events values(1,4,21,'cognitive_diagnosis_observed',?)", (json.dumps(payload),))
        evidence = {"source": "local", "diagnosis_request_id": "request", "scope": "action"}
        db.execute("insert into recovery_experiences values(4,23,'action_verified',?,'move')", (json.dumps(evidence),))
        db.commit()

    observed = stage_accounting(database, 4, 10, 20, {}, 30)
    assert observed["cognitive_trace"] == [{
        "event": "cognitive_diagnosis_observed", "recorded_at": 21,
        "request_id": "request", "action_id": "probe", "verified": True,
    }]
    calls = observed["cognitive_usage_in_window"]
    assert calls["calls_detail"][0]["request_id"] == "request"
    assert calls["llm_recovery_action_outcomes"] == {}
    assert calls["recovery_evidence"] == [{
        "recorded_at": 23, "outcome": "action_verified", "action_id": "move", **evidence,
    }]
