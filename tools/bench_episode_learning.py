from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class Example:
    stage: str
    tool: str
    target: str
    amount: float
    success: bool
    timestamp: float

    @property
    def categories(self):
        return "stage/" + self.stage, "tool/" + self.tool, "target/" + self.target


def _example(start, result, timestamp):
    # 只预测旧运行器写入的终态。正负标签都来自持久事件，不查会被截断的短期历史。
    stage = start.get("goal_id", "")
    tool = start.get("tool")
    if not isinstance(stage, str) or stage not in {f"stage:s{i}" for i in range(7)}:
        return None, "unsupported"
    if not isinstance(tool, str) or not tool or not isinstance(start.get("arguments", {}), dict):
        return None, "unsupported"
    kind, receipt = result
    if receipt.get("tool") != tool:
        return None, "mismatch"
    if kind == "goal_action_finished" and receipt.get("status") == "succeeded":
        if receipt.get("verified") is False:
            return None, "unverified"
        label = True
    elif kind == "goal_action_failed" and receipt.get("status") in {"failed", "blocked"}:
        label = False
    else:
        return None, "partial_or_other"
    args = start.get("arguments") or {}
    target = args.get("item") or args.get("block")
    target = target if isinstance(target, str) and target.isidentifier() else ""
    count = args.get("count")
    amount = min(max(count, 0), 64) / 64 if type(count) is int else 0.0
    return Example(stage, tool, target, amount, label, timestamp), receipt["status"]


def read_archive(folder: Path):
    uid = (folder / "world/uid.dat").read_bytes()
    if len(uid) != 16:
        raise ValueError("世界 UID 无效")
    db = folder / ".voxkin-studio/data/tasks.db"
    if any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("请使用已停止并完成 SQLite 检查点的存档副本")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        starts, results = {}, defaultdict(list)
        for tid, kind, payload, stamp in conn.execute(
            "select task_id,kind,payload,created_at from events where kind in "
            "('goal_action_started','goal_action_finished','goal_action_recovered','goal_action_failed') order by id"
        ):
            obj = json.loads(payload)
            key = tid, obj.get("action_id")
            if not key[1]:
                continue
            if kind == "goal_action_started":
                if key in starts:
                    raise ValueError("同一任务的动作 ID 重复派发")
                starts[key] = (obj, stamp)
            else:
                results[key].append((kind, obj))
    for key, (start, stamp) in starts.items():
        sample, reason = None, "no_terminal"
        if len(results[key]) == 1:
            sample, reason = _example(start, results[key][0], stamp)
        elif results[key]:
            reason = "conflict"
        yield (uid, *key), (sample, reason)


def dataset(groups):
    owners, seen = {}, {}
    totals = Counter()
    for seed, folder in groups:
        for key, pair in read_archive(folder):
            totals[seed] += 1
            if owners.setdefault(key[0], seed) != seed:
                raise ValueError("同一世界不能同时属于多个种子")
            # 续跑的早期副本可能还没有终态，冲突的终态则整条排除。
            old = seen.get(key)
            if old is None or old[1] == "no_terminal":
                seen[key] = pair
            elif pair[1] != "no_terminal" and old != pair:
                seen[key] = (None, "conflict")
    rows, stats = {}, {}
    for seed in sorted(totals):
        keys = [k for k in seen if owners[k[0]] == seed]
        selected = [seen[k][0] for k in keys if seen[k][0] is not None]
        rows[seed] = sorted(selected, key=lambda r: r.timestamp)
        stats[seed] = dict(worlds=len({k[0] for k in keys}), starts=totals[seed], unique=len(keys),
                           retained=len(selected), positive=sum(r.success for r in selected),
                           labels=dict(Counter(seen[k][1] for k in keys)))
    return rows, stats


def _matrix(rows, vocabulary):
    x = np.zeros((len(rows), len(vocabulary) + 2))
    for i, row in enumerate(rows):
        for value in row.categories:
            if value in vocabulary:
                x[i, vocabulary[value]] = 1
        x[i, -2:] = row.amount, 1.0
    return x


def _sigmoid(logit):
    return 1 / (1 + np.exp(-np.clip(logit, -40, 40)))


def network(train, held, *, replay, init):
    # 每条有效记录只引发一次更新。每次可混入最多八个以往样本。
    vocabulary = {v: i for i, v in enumerate(sorted({k for r in train for k in r.categories}))}
    x = _matrix(train, vocabulary)
    y = np.array([s.success for s in train], dtype=float)
    rng = np.random.default_rng(init)
    w = rng.normal(0, 0.3, size=(x.shape[1], 8))
    v = rng.normal(0, 0.3, size=8)
    b = 0.0
    for i in range(len(x)):
        batch = [i, *rng.choice(i, min(i, replay), replace=False)] if i and replay else [i]
        hidden = np.tanh(x[batch] @ w)
        error = (_sigmoid(hidden @ v + b) - y[batch]) / len(batch)
        w -= 0.08 * x[batch].T @ ((error[:, None] * v) * (1 - hidden**2))
        v -= 0.08 * hidden.T @ error
        b -= 0.08 * error.sum()
    # 此后参数和词表冻结。测试记录不进入回放池。
    return _sigmoid(np.tanh(_matrix(held, vocabulary) @ w) @ v + b)


def compare(train, held):
    if not train or not held:
        raise ValueError("训练和独立测试分别需要有效回执")
    counts, hits = Counter(), Counter()
    for r in train:
        key = r.stage, r.tool
        counts[key] += 1
        hits[key] += r.success
    prior = sum(hits.values()) / len(train)
    keys = [(r.stage, r.tool) for r in held]
    labels = np.array([r.success for r in held], dtype=float)

    def error(pred):
        return float(np.mean((pred - labels) ** 2))

    # 一个简单的按阶段与技能汇总的平滑频率基线。
    table = np.array([(hits[k] + 2 * prior) / (counts[k] + 2) for k in keys])
    report = dict(train=len(train), test=len(held), single_class=len(set(labels)) == 1,
                  unseen_stage_tool=sum(k not in counts for k in keys),
                  constant=error(prior), table=error(table))
    for name, replay in (("online", 0), ("replay", 8)):
        errors = [error(network(train, held, replay=replay, init=i)) for i in range(10)]
        report[name] = dict(mean=float(np.mean(errors)), minimum=min(errors), maximum=max(errors))
    return report


def main():
    parser = argparse.ArgumentParser(description="用不同种子的已关闭世界回放动作结果预测。仅输出汇总，不写入游戏。")
    parser.add_argument("--world", nargs=2, metavar=("SEED", "FOLDER"), action="append", required=True)
    args = parser.parse_args()
    rows, stats = dataset([(str(int(seed)), Path(folder)) for seed, folder in args.world])
    if len(rows) < 2:
        parser.error("至少需要两个不同的实际世界种子")
    folds = {seed: compare(sorted([r for k, data in rows.items() if k != seed for r in data],
                                  key=lambda r: r.timestamp), held) for seed, held in rows.items()}
    means, weighted = {}, {}
    for key in ("constant", "table", "online", "replay"):
        scores = [x[key]["mean"] if isinstance(x[key], dict) else x[key] for x in folds.values()]
        means[key] = float(np.mean(scores))
        weighted[key] = float(np.average(scores, weights=[x["test"] for x in folds.values()]))
    print(json.dumps({"samples": stats, "held_out_seed_brier": folds, "macro_brier": means,
                      "per_action_brier": weighted,
                      "outcome": "terminal_event_only", "promotion": "offline_only"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
