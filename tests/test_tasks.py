from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from voxkin.agent.tasks import TaskStore


def test_start_event_and_pending_action_commit_together(tmp_path):
    store = TaskStore(tmp_path / "start.db")
    store.initialize()
    try:
        task = store.create_task("采石", "S1").id
        store.set_status(task, "paused")
        initial = {"status": "paused", "pending_action": None}
        store.save_goal_state(task, initial)
        event = {"action_id": "craft", "revision": 117}
        active = {"status": "active", "pending_action": event}
        with pytest.raises(ValueError):
            store.save_goal_state(task, active, action_started={"action_id": "another"})
        with sqlite3.connect(store.path) as db:
            db.execute("create trigger reject_start before insert on events when new.kind='goal_action_started' "
                       "begin select raise(abort, 'test'); end")
        with pytest.raises(sqlite3.IntegrityError):
            store.save_goal_state(task, active, task_status="active", action_started=event)
        assert store.load_goal_state(task) == initial
        assert store.get_task(task).status == "paused" and not store.events(task)
        with sqlite3.connect(store.path) as db:
            db.execute("drop trigger reject_start")
        store.save_goal_state(task, active, task_status="active", action_started=event)
        assert store.load_goal_state(task) == active and store.get_task(task).status == "active"
        assert [(row["kind"], row["payload"]) for row in store.events(task)] == [("goal_action_started", event)]
        assert not store.has_action_outcome(task, "craft")
    finally:
        store.close()


def test_action_outcome_is_atomic_with_goal_snapshot_and_unique_by_action(tmp_path):
    store = TaskStore(tmp_path / "outcome.db")
    store.initialize()
    try:
        task = store.create_task("采石", "S1").id
        store.save_goal_state(task, {"pending_action": "mine"})
        event = ("goal_action_finished", {"action_id": "mine", "reconciled": True})
        with sqlite3.connect(store.path) as db:
            db.execute("create trigger reject_event before insert on events begin select raise(abort, 'test'); end")
        with pytest.raises(sqlite3.IntegrityError):
            store.save_goal_state(task, {"pending_action": None}, action_outcome=event)
        assert store.load_goal_state(task)["pending_action"] == "mine" and not store.has_action_outcome(task, "mine")
        with sqlite3.connect(store.path) as db:
            db.execute("drop trigger reject_event")
        store.save_goal_state(task, {"pending_action": None}, action_outcome=event)
        store.save_goal_state(task, {"pending_action": None}, action_outcome=("goal_action_recovered", event[1]))
        assert [entry["kind"] for entry in store.events(task)] == ["goal_action_finished"]
    finally:
        store.close()


def test_task_lifecycle(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("独立通关 Minecraft", stage="S0")
    assert task.status == "active"
    assert store.latest_active() == task
    store.set_status(task.id, "paused", stage="S1")
    assert store.get_task(task.id).stage == "S1"
    assert store.latest_active() is None
    store.set_status(task.id, "active")
    assert store.latest_active() is not None
    store.set_status(task.id, "cancelled")
    assert store.latest_resumable() == store.get_task(task.id)
    assert store.latest_task() == store.get_task(task.id)
    store.close()


def test_latest_task_returns_none_for_empty_store(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    assert store.latest_task() is None
    store.close()


def test_respawn_dispatch_rolls_back_both_statuses_on_write_failure(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("复活后重做铁镐", stage="S3")
    before = {"status": "dead", "pending_respawn": {"revision": 2}}
    store.save_goal_state(task.id, before, task_status="dead")
    with sqlite3.connect(store.path) as connection:
        connection.execute("create trigger fail_resume before update on tasks when new.status='active' "
                           "begin select raise(abort, 'test-write-error'); end")
    with pytest.raises(sqlite3.IntegrityError, match="test-write-error"):
        store.save_goal_state(task.id, {"status": "active", "pending_action": {"revision": 9}}, task_status="active")
    assert store.load_goal_state(task.id) == before
    assert store.get_task(task.id).status == "dead"
    store.close()


def test_steps_and_events(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("S0")
    step = store.add_step(task.id, 1, "收集木头", tool="collect_blocks", arguments={"block": "oak_log"})
    assert step.status == "pending"
    assert step.arguments == {"block": "oak_log"}
    store.finish_step(step.id, "done", "挖到 3 个橡木")
    assert store.steps(task.id)[0].status == "done"
    store.log_event(task.id, "stage_complete", {"stage": "S0"})
    store.log_event(task.id, "goal_event", {"event": "ender_dragon_killed"})
    events = store.events(task.id)
    assert events[-2]["kind"] == "stage_complete"
    assert events[-2]["payload"] == {"stage": "S0"}
    assert store.has_event(task.id, "goal_event", "ender_dragon_killed")
    assert not store.has_event(task.id, "goal_event", "other_event")
    store.close()


def test_completed_goal_events_from_an_existing_database(tmp_path: Path) -> None:
    path = tmp_path / "tasks.db"
    with sqlite3.connect(path) as legacy:
        legacy.execute(
            "create table events (id integer primary key autoincrement, task_id integer not null, "
            "kind text not null, payload text not null default '{}', created_at real not null)"
        )
        insert = "insert into events (task_id, kind, payload, created_at) values (?, ?, ?, 0)"
        legacy.executemany(
            insert,
            [
                (1, "goal_event", '{"event":"ender_dragon_killed","evidence":"dragon_health_zero"}'),
                (1, "goal_event", '{"event":"ender_dragon_killed"}'),
                (1, "goal_event", "{}"),
                (1, "goal_action_progress", '{"event":"progress"}'),
                (2, "goal_event", '{"event":"other_task"}'),
            ],
        )
    legacy.close()

    store = TaskStore(path)
    store.initialize()
    assert store.completed_goal_events(1) == {"ender_dragon_killed"}
    store.log_event(1, "goal_event", {"event": "new_observation"})
    assert store.completed_goal_events(1) == {"ender_dragon_killed", "new_observation"}
    assert store.completed_goal_events(2) == {"other_task"}
    assert store.completed_goal_events(3) == set()
    store.close()


def test_latest_shelter_hint_can_come_from_completed_s2_and_skips_invalid_newer_context(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    s2 = store.create_task("准备过夜", stage="S2")
    store.save_goal_state(
        s2.id,
        {
            "status": "done",
            "last_observation": {
                "dimension": "minecraft:overworld",
                "shelter": {
                    "position": {"x": -34, "y": 72, "z": 130},
                    "size": 4,
                    "sealed": True,
                    "inside": True,
                },
            },
        },
    )
    store.set_status(s2.id, "done")

    s3 = store.create_task("铁装、盾与空桶", stage="S3")
    store.save_goal_state(
        s3.id,
        {
            "status": "active",
            "last_observation": {
                "dimension": "overworld",
                "shelter": {
                    "position": {"x": 1, "y": float("nan"), "z": 3},
                    "size": 4,
                    "sealed": True,
                    "inside": True,
                },
            },
        },
    )

    assert store.latest_shelter_hint() == {
        "position": {"x": -34, "y": 72, "z": 130},
        "size": 4,
        "dimension": "overworld",
    }
    store.close()


def test_shelter_restore_reads_the_new_site_from_a_confirmed_build_receipt(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create_task("准备过夜", stage="S2")
    old = {"position": {"x": -40, "y": 74, "z": 144}, "size": 4}
    new = {"position": {"x": -59, "y": 69, "z": 157}, "size": 4}
    world = {"dimension": "overworld", "session_id": "paper", "revision": 64, "shelter": old}
    end = {**world, "revision": 70, "shelter": new}
    action = {"tool": "make_shelter", "session_id": "paper", "revision": 65,
              "result_data": {"observation": end}, "receipt_confirmed": True}
    for confirmed, session, expected in [(True, "paper", new), (False, "paper", old), (True, "other", old)]:
        row = {**action, "receipt_confirmed": confirmed, "session_id": session}
        store.save_goal_state(task.id, {"last_observation": world, "action_history": [row]})
        assert store.latest_shelter_hint() == {**expected, "dimension": "overworld"}
    store.close()


def flooded_shelter_history() -> tuple[dict, dict]:
    anchor = {"position": {"x": -45, "y": 59, "z": 8}, "size": 3, "dimension": "overworld"}
    session, world_id = "run12-session", "paper:0123456789abcdef0123456789abcdef"
    feet = {"x": -44.7, "y": 60.2, "z": 8.5}
    latest = {"position": feet, "revision": 192, "world_id": world_id, "session_id": session,
              "dimension": "overworld", "alive": True, "shelter": {**anchor, "sealed": False, "inside": False}}
    actions = [
        {"tool": tool, "status": status, "goal_id": "stage:s5", "session_id": session, "revision": revision,
         "baseline_world_id": world_id, "dimension": "overworld", "baseline_position": feet,
         "receipt_confirmed": True,
         "result_data": {"started": status != "rejected_before_start",
                         "observation": {**latest, "revision": end, "surface_access": {"in_water": True}}}}
        for tool, status, revision, end in (
            ("leave_shelter", "blocked", 140, 145),
            ("swim_out", "rejected_before_start", 145, 154),
            ("swim_out", "failed", 192, 203),
        )
    ]
    return anchor, {"goal_id": "stage:s5", "status": "paused_by_user", "last_observation": latest,
                    "pending_action": None, "action_history": actions, "budget": {"actions_used": 114}}


@pytest.mark.parametrize(("task_status", "goal_status"), [("cancelled", "paused_by_user"), ("active", "waiting")])
def test_flooded_shelter_hint_survives_same_world_interruption_without_changing_budget(
    tmp_path: Path, task_status: str, goal_status: str
) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        task = store.create_task("建立下界入口", stage="S5")
        anchor, state = flooded_shelter_history()
        state["status"] = goal_status
        store.save_goal_state(task.id, state, task_status=task_status)
        assert store.latest_shelter_hint() == {**anchor, "flood_world_id": state["last_observation"]["world_id"]}
        assert store.load_goal_state(task.id) == state
        assert store.get_task(task.id).status == task_status
    finally:
        store.close()


@pytest.mark.parametrize(
    "case",
    ["unconfirmed", "never_started", "left_successfully", "left_dry", "recovered_afterwards", "resealed",
     "moved_afterwards", "other_session", "other_world", "different_dimension", "fallback_world",
     "unverified_position", "completed", "ordinary_pause", "unrelated_stage", "historical_task"],
)
def test_flooded_shelter_hint_does_not_authorize_unproven_or_historical_recovery(tmp_path: Path, case: str) -> None:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    try:
        task = store.create_task("建立下界入口", stage="S4" if case == "unrelated_stage" else "S5")
        anchor, state = flooded_shelter_history()
        exit_action, *later = state["action_history"]
        final = later[-1]["result_data"]["observation"]
        if case == "unconfirmed":
            exit_action["receipt_confirmed"] = False
        elif case == "never_started":
            exit_action["result_data"]["started"] = False
        elif case == "left_successfully":
            exit_action["status"] = "succeeded"
        elif case == "left_dry":
            exit_action["result_data"]["observation"]["surface_access"] = {"dry_footing": True}
        elif case == "recovered_afterwards":
            final["surface_access"] = {"dry_footing": True}
        elif case == "resealed":
            final["shelter"] = {**final["shelter"], "sealed": True}
        elif case == "moved_afterwards":
            final["position"] = {"x": -42, "y": 63, "z": 8}
        elif case == "other_session":
            final["session_id"] = "retired-session"
        elif case == "other_world":
            final["world_id"] = "paper:somewhere-else"
        elif case == "different_dimension":
            final["dimension"] = "the_nether"
        elif case == "fallback_world":
            state["last_observation"]["world_id"] = state["last_observation"]["session_id"]
        elif case == "unverified_position":
            state["last_observation"]["position"] = {"x": -45, "y": 62.9, "z": 8}
        elif case == "completed":
            state["status"] = "done"
        elif case == "ordinary_pause":
            state["action_history"] = []
        elif case == "historical_task":
            store.create_task("新的求生任务", stage="S5")
        store.save_goal_state(task.id, state, task_status="done" if case == "completed" else "cancelled")
        assert store.latest_shelter_hint() == anchor
    finally:
        store.close()
