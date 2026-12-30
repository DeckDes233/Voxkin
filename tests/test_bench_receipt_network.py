import json
from pathlib import Path

import pytest

from tools import bench_receipt_network as net


def entry(index, action, kind=net.START, *, task=1, stamp=None, **extra):
    data = dict(action_id=action, tool="craft", goal_id="stage:s3", session_id="one",
                arguments={"item": "iron_pickaxe", "count": 1})
    data.update(extra)
    return index, task, kind, json.dumps(data), stamp if stamp is not None else index


def failure(index=2, action="a", **kw):
    return entry(index, action, net.FAILURE, status="blocked", **kw)


def test_late_conflict_only_retracts_history_for_subsequent_dispatches():
    samples = net.replay_events([
        entry(1, "a"), failure(), entry(3, "b"), failure(4), entry(5, "c"),
    ])
    assert samples[0]["quality"] == "conflicting_terminals"
    assert samples[0]["label"] is None
    assert samples[1]["features"]["recent_failure"] == 1
    assert samples[2]["features"]["recent_failure"] == 0


def test_prediction_sees_only_prior_settled_actions_in_this_task():
    samples = net.replay_events([
        entry(1, "a"), entry(2, "b"), failure(3), entry(4, "c", stamp=3),
        entry(5, "d", task=2), entry(6, "e"),
    ])
    assert [s["features"]["recent_failure"] for s in samples] == [0, 0, 0, 0, 1]


@pytest.mark.parametrize("row", [
    entry(2, "a", "action_rejected_before_start", tool=None),
    entry(2, "a", net.FAILURE, status="partial"),
    failure(session_id="two"),
    failure(receipt_v1={"started": False}),
    failure(receipt_v1={"started": True, "status": "blocked", "receipt_confirmed": False}),
    failure(receipt_v1={"started": True, "status": "blocked", "receipt_confirmed": True, "action_id": "b"}),
    failure(receipt_v1={"started": True, "status": "succeeded", "receipt_confirmed": True}),
])
def test_unproved_results_are_not_negative_examples(row):
    sample, later = net.replay_events([entry(1, "a"), row, entry(3, "c")])
    assert sample["label"] is None
    assert later["features"]["recent_failure"] == 0
    if row[2] == "action_rejected_before_start":
        assert sample["quality"] == "unstarted"


def test_legacy_and_confirmed_results_use_separate_admission_paths():
    good = {"started": True, "receipt_confirmed": True, "status": "succeeded"}
    rows = [entry(1, "a"), failure(), entry(3, "b"),
            entry(4, "b", net.SUCCESS, status="succeeded", receipt_v1=good)]
    samples = net.replay_events(rows)
    model = net.fit(samples, "1", {"world_ids": ["train"]})
    assert model == net.fit(samples, "1", {"world_ids": ["train"]})
    predictions = net.score_replay(model, samples)
    assert predictions["labelled"] == 2 and predictions["positive"] == 1
    assert 0 <= predictions["brier"]["network"] <= 1
    assert all(net.score(model, stage, "craft") is None for stage in ("stage:s4", "stage:s5", "stage:s6"))
    assert net.score(model, "stage:s3", "craft", "iron_pickaxe", 1) == predictions["rows"][0]["probability"]


def test_summary_filters_diagnostics_and_tracks_both_error_directions():
    rows = [
        dict(label=False, probability=.5, recent_rule=.3, stage="stage:s1", tool="observe",
             detail="private", repeat_failed_target=False),
        dict(label=True, probability=.1, recent_rule=.8, stage="stage:s1", world="private", repeat_failed_target=True),
        dict(label=None, probability=.9, task=123),
    ]
    group = dict(rows=rows, starts=3, unscored=0, quality={}, labelled=2, positive=1, brier={},
                 source={"world_ids": ["private"]})
    header = dict(version=net.VERSION, train_seed="1")
    shadow = net.summary_only(dict(header, seed="2", world="private", java_version="1.21.1",
                                   provisional=True, **group))
    report = net.summary_only(dict(header, by_seed={}, by_action={}, groups={"2": group}))
    assert "private" not in json.dumps([shadow, report])
    assert shadow["provisional"] and shadow["stages"] == {"stage:s1": 2}
    assert shadow["excluding_retries"] == {
        "labelled": 1, "positive": 0, "brier": {"network": .25, "recent_rule": .09},
    }
    assert shadow["excluding_retries_and_observe"]["labelled"] == 0
    assert shadow["excluding_retries_and_observe"]["brier"]["network"] is None
    errors = report["groups"]["2"]["errors_at_half"]
    assert errors["network"] == {"false_positive": 1, "false_negative": 1}
    assert errors["recent_rule"] == {"false_positive": 0, "false_negative": 0}


@pytest.mark.parametrize("identity", [
    {"seed": "1", "uid": "foreign", "version": "1.21.1"},
    {"seed": "2", "uid": "train", "version": "1.21.1"},
    {"seed": "2", "uid": "foreign", "version": "1.20.1"},
    {"seed": "3", "uid": "foreign", "version": "1.21.1"},
])
def test_shadow_rejects_overlap_and_forged_seed_before_scoring(tmp_path, monkeypatch, identity):
    db = tmp_path / ".voxkin-studio/data/tasks.db"
    db.parent.mkdir(parents=True)
    db.touch()
    monkeypatch.setattr(net, "read_identities", lambda *_: [identity])
    model = {"train_seed": "1", "source": {"world_ids": ["train"]}}
    with pytest.raises(ValueError):
        net.shadow_replay(model, db, "2", Path("bridge"))


@pytest.mark.parametrize("uid", [None, "paper:training"])
def test_real_receipt_must_match_world_even_if_dispatch_omits_world(tmp_path, monkeypatch, uid):
    db = tmp_path / ".voxkin-studio/data/tasks.db"
    db.parent.mkdir(parents=True)
    db.touch()
    identity = {"uid": "held", "version": "1.21.1", "seed": "2"}
    model = {"train_seed": "1", "source": {"world_ids": ["training"]}}
    monkeypatch.setattr(net, "read_identities", lambda *_: [identity])
    proof = {"started": True, "receipt_confirmed": True, "status": "blocked", "world_id": uid}
    rows = [entry(1, "a"), failure(receipt_v1=proof)]
    monkeypatch.setattr(net, "read_events", lambda *args, **kwargs: rows)
    with pytest.raises(ValueError, match="世界"):
        net.shadow_replay(model, db, "2", Path("bridge"))


def test_identical_prefix_is_counted_once_and_divergence_rejected(tmp_path, monkeypatch):
    identity = {"seed": "1", "uid": "one", "version": "1.21.1"}
    manifest = tmp_path / "manifest.json"
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    manifest.write_text(json.dumps([dict(identity, folder=str(tmp_path / name)) for name in ("a", "b")]))
    monkeypatch.setattr(net, "read_identities", lambda *_: [identity, identity])
    snapshots = {"a": [entry(1, "a")], "b": [entry(1, "a"), failure()]}
    monkeypatch.setattr(net, "read_events", lambda path: snapshots[path.parents[2].name])
    groups, source = net.load_archives(manifest, ["1"], Path("bridge"))
    assert len(groups["1"]) == 1 and groups["1"][0]["label"] is False
    assert source["1"]["archived_starts"] == 2 and source["1"]["distinct_starts"] == 1
    snapshots["a"][0] = entry(1, "b")
    with pytest.raises(ValueError):
        net.load_archives(manifest, ["1"], Path("bridge"))
