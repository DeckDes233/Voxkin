import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace

import numpy as np
import pytest

from tools.bench_episode_learning import Example, dataset, main, network


def snapshot(folder, outcomes, *, uid=b"A" * 16):
    world = folder / "world"
    world.mkdir(parents=True)
    (world / "uid.dat").write_bytes(uid)
    db = folder / ".voxkin-studio/data/tasks.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("create table events (id integer primary key,task_id integer,kind text,payload text,created_at real)")
        for i, status in enumerate(outcomes):
            fields = {"goal_id": "stage:s2", "action_id": str(i), "tool": "craft"}
            start = {**fields, "arguments": {"item": "torch", "count": 4, "x": i}}
            conn.execute("insert into events values (null,1,?,?,?)", ("goal_action_started", json.dumps(start), i))
            if status is None:
                continue
            kind = "goal_action_failed" if status in {"blocked", "failed", "unknown"} else "goal_action_finished"
            result = {**fields, "status": status, "observation": {"x": 20}}
            conn.execute("insert into events values (null,1,?,?,?)", (kind, json.dumps(result), i + 0.1))
    return folder


def test_resume_snapshots_merge_without_history_or_double_credit(tmp_path):
    early = snapshot(tmp_path / "early", ["failed", None])
    final = snapshot(tmp_path / "final", ["failed", "succeeded", "blocked", "partial", "unknown", None])
    data = [("1", early), ("1", final)]
    rows, stats = dataset(data)
    assert dataset(data[::-1]) == (rows, stats)
    assert stats["1"] == dict(worlds=1, starts=8, unique=6, retained=3, positive=1, labels={
        "succeeded": 1, "failed": 1, "blocked": 1, "partial_or_other": 2, "no_terminal": 1,
    })
    assert rows["1"][1] == Example("stage:s2", "craft", "torch", 4 / 64, True, 1)


def test_conflicting_snapshots_are_excluded(tmp_path):
    a = snapshot(tmp_path / "one", ["failed"])
    b = snapshot(tmp_path / "two", ["succeeded"])
    rows, stats = dataset([("1", a), ("1", b), ("1", b)])
    assert not rows["1"]
    assert stats["1"]["labels"] == {"conflict": 1}


def test_same_save_cannot_leak_into_another_fold(tmp_path):
    folder = snapshot(tmp_path / "db", ["blocked"])
    with pytest.raises(ValueError, match="多个种子"):
        dataset([("1", folder), ("2", folder)])


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_do_not_read_uncheckpointed_snapshots(tmp_path, suffix):
    folder = snapshot(tmp_path / "world", ["failed"])
    (folder / (".voxkin-studio/data/tasks.db" + suffix)).touch()
    with pytest.raises(ValueError, match="检查点"):
        dataset([("1", folder)])


@pytest.mark.parametrize("replay", [0, 8])
def test_frozen_network_cannot_learn_from_held_out_labels(replay):
    train = [Example("stage:s2", "craft", "torch", 0.1, bool(i % 2), i) for i in range(12)]
    held = [replace(train[0], tool="new_skill"), train[1]]
    pred = network(train, held, replay=replay, init=8)
    flipped = [replace(r, success=not r.success, timestamp=0) for r in held]
    np.testing.assert_array_equal(pred, network(train, flipped, replay=replay, init=8))
    assert np.all((0 < pred) & (pred < 1))


def test_cli_reports_seed_and_action_averages_separately(tmp_path, monkeypatch, capsys):
    a = snapshot(tmp_path / "a", ["succeeded"])
    b = snapshot(tmp_path / "b", ["succeeded", "failed"], uid=b"B" * 16)
    monkeypatch.setattr(sys, "argv", ["bench", "--world", "1", str(a), "--world", "2", str(b)])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["held_out_seed_brier"]["1"]["single_class"]
    assert report["macro_brier"]["constant"] == pytest.approx(0.375)
    assert report["per_action_brier"]["constant"] == pytest.approx(1.25 / 3)
    assert report["promotion"] == "offline_only"
