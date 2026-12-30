from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
import subprocess


VERSION = "voxkin-receipt-network-1"
STAGES = frozenset(f"stage:s{i}" for i in range(5))
START = "goal_action_started"
SUCCESS = "goal_action_finished"
FAILURE = "goal_action_failed"
OUTCOMES = frozenset({
    SUCCESS, FAILURE, "goal_action_recovered", "goal_method_condition_missing",
    "action_rejected_before_start", "goal_action_terminal_failure_replanned",
    "interrupted_action_blocked", "interrupted_action_replanned",
})
METRICS = ("network", "recent_rule", "constant")
INIT, HIDDEN, UPDATES, RATE, L2 = 42, 8, 704, 0.45, 0.01


def features(stage, tool, target, count, history):
    # 历史按同一任务的对账事件顺序排列，仅包含当前派发之前的已知结果。
    previous = history[-1] if history else None
    same_tool = next((entry for entry in reversed(history) if entry[0] == tool), None)
    values = {
        "stage/" + stage: 0.25,
        "tool/" + tool: 0.25,
        "amount": min(max(count, 0), 64) / 128,
        "recent_failure": float(bool(previous and not previous[2])),
        "same_tool_failure": float(bool(same_tool and not same_tool[2])),
        "repeat_failed_target": float(bool(previous and not previous[2] and previous[:2] == (tool, target))),
        "failure_fraction": sum(not ok for _, _, ok in history[-4:]) / 4,
    }
    if target:
        values["target/" + target] = 0.25
    return values


def predict(model, values):
    active = [values.get(name, 0.0) for name in model["vocabulary"]]
    hidden = [math.tanh(bias + sum(w * value for w, value in zip(row, active)))
              for row, bias in zip(model["input_weights"], model["hidden_bias"])]
    logit = model["output_bias"] + sum(w * value for w, value in zip(model["output_weights"], hidden))
    return 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, logit))))


def score(model, stage, tool, target="", count=0, history=()):
    if stage not in model["seen_stages"] or not isinstance(tool, str) or not tool:
        return None
    if any(type(ok) is not bool for _, _, ok in history):
        raise ValueError("历史必须使用已对账的布尔结果")
    target = target if isinstance(target, str) and target.isidentifier() else ""
    count = count if type(count) is int else 0
    return predict(model, features(stage, tool, target, count, history))


def read_events(db, *, live=False):
    db = db.resolve(strict=True)
    if not live and any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("历史训练和评估需要关服且无待合并日志的 SQLite 库")
    uri = db.as_uri() + ("?mode=ro" if live else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
        connection.execute("pragma query_only=on")
        return connection.execute("select id,task_id,kind,payload,created_at from events order by id").fetchall()


@dataclass(frozen=True)
class Event:
    event: int
    task: int
    kind: str
    payload: dict
    stamp: float


@dataclass(frozen=True)
class Request:
    stage: str
    tool: str
    target: str
    count: int


def request(payload):
    stage, tool, arguments = payload.get("goal_id"), payload.get("tool"), payload.get("arguments", {})
    if stage not in STAGES or not isinstance(tool, str) or not tool or type(arguments) is not dict:
        return None
    target = arguments.get("item") or arguments.get("block")
    count = arguments.get("count")
    return Request(stage, tool, target if isinstance(target, str) and target.isidentifier() else "",
                   count if type(count) is int else 0)


def terminal(start, req, end):
    payload = end.payload
    if end.event <= start.event or end.stamp < start.stamp:
        return None, "terminal_order_or_tool_mismatch"
    if end.kind == "action_rejected_before_start":
        signed = payload.get("receipt_v1")
        if payload.get("started") is True or (isinstance(signed, dict) and signed.get("started") is True):
            return None, "conflicting_terminals"
        return None, "unstarted"
    if payload.get("tool") != req.tool:
        return None, "terminal_order_or_tool_mismatch"
    status = payload.get("status")
    evidence = payload.get("receipt_v1", {})
    layers = (payload, payload.get("data"), payload.get("result_data"), evidence)
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        admission = layer.get("admission")
        if layer.get("started") is False or (isinstance(admission, dict) and admission.get("started") is False):
            return None, "unstarted"
        if layer.get("verified") is False or layer.get("receipt_confirmed") is False:
            return None, "unconfirmed"
        for field in ("action_id", "goal_id", "tool", "session_id", "world_id"):
            if start.payload.get(field) is not None and field in layer and layer[field] != start.payload[field]:
                return None, "terminal_identity_mismatch"
    if "receipt_v1" in payload and (
        not isinstance(evidence, dict)
        or evidence.get("receipt_confirmed") is not True
        or evidence.get("started") is not True
        or evidence.get("status") != status
    ):
        return None, "unconfirmed"
    if end.kind == SUCCESS and status == "succeeded":
        return True, "success"
    if end.kind == FAILURE and status in {"failed", "blocked"}:
        return False, status
    return None, "partial_or_other"


def replay_events(rows):
    starts, ended_before_start = {}, set()
    history, output = defaultdict(dict), []
    for event, task, kind, raw, stamp in rows:
        if kind != START and kind not in OUTCOMES:
            continue
        payload = json.loads(raw)
        action = payload.get("action_id")
        if not action:
            if kind == START:
                raise ValueError("派发缺少动作 ID")
            continue
        key = task, action
        row = Event(event, task, kind, payload, stamp)
        if kind == START:
            if key in starts:
                raise ValueError("同一动作多次派发")
            req = request(row.payload)
            sample = {"event": row.event, "task": row.task, "stage": row.payload.get("goal_id"),
                      "tool": row.payload.get("tool"), "label": None, "quality": "unsupported"}
            output.append(sample)
            starts[key] = (row, req, sample)
            if req is None:
                continue
            # 当前帧只看已收到的回执，同时要求回执时间戳严格早于派发时间。
            known = [entry for stamp, entry in history[task].values() if stamp < row.stamp]
            quality = "terminal_order_or_tool_mismatch" if key in ended_before_start else "pending"
            sample.update(target=req.target, count=req.count, quality=quality,
                          features=features(req.stage, req.tool, req.target, req.count, known))
            continue
        if key not in starts:
            ended_before_start.add(key)
            continue
        start, req, sample = starts[key]
        if req is None:
            continue
        if sample["quality"] != "pending":
            # 冲突出现后从此刻起撤销该历史。已经生成的预测保留当时已知的信息。
            sample.update(label=None, quality="conflicting_terminals")
            sample.pop("terminal_event", None)
            sample.pop("detail", None)
            history[task].pop(action, None)
            continue
        label, quality = terminal(start, req, row)
        sample.update(label=label, quality=quality)
        if label is not None:
            detail = row.payload.get("detail") or row.payload.get("reason")
            sample.update(terminal_event=row.event, detail=detail if isinstance(detail, str) else "")
            history[task][action] = (row.stamp, (req.tool, req.target, label))
    return output


IDENTITY_PROBE = """
const fs = require("node:fs"), path = require("node:path");
const { bridge, folders } = JSON.parse(fs.readFileSync(0, "utf8"));
const nbt = require(require.resolve("prismarine-nbt", { paths: [bridge] }));
(async () => {
  const result = [];
  for (const folder of folders) {
    const world = path.join(folder, "world");
    const parsed = await nbt.parse(fs.readFileSync(path.join(world, "level.dat")));
    const data = nbt.simplify(parsed.parsed).Data;
    const uid = fs.readFileSync(path.join(world, "uid.dat"));
    if (uid.length !== 16) throw new Error("Invalid world UID");
    result.push({ uid: uid.toString("hex"), seed: String(data.WorldGenSettings.seed), version: data.Version.Name });
  }
  process.stdout.write(JSON.stringify(result));
})().catch(err => { console.error(err.message); process.exitCode = 1; });
"""


def read_identities(folders, bridge):
    probe_input = {"bridge": str(bridge.resolve(strict=True)), "folders": list(map(str, folders))}
    result = subprocess.run(["node", "-e", IDENTITY_PROBE], input=json.dumps(probe_input), encoding="utf8",
                            capture_output=True, check=True, timeout=60)
    return json.loads(result.stdout)


def check_receipt_world(events, uid):
    # 旧账本缺少世界字段，只能靠存档来源追溯。新回执不得来自旁边的其他世界。
    expected = "paper:" + uid
    for _, _, kind, raw, _ in events:
        if kind != START and kind not in OUTCOMES:
            continue
        data = json.loads(raw)
        if data.get("world_id") not in (None, expected):
            raise ValueError("派发或终态与存档世界不一致")
        if "receipt_v1" in data:
            proof = data["receipt_v1"]
            if not isinstance(proof, dict) or proof.get("world_id") != expected:
                raise ValueError("回执缺少本局世界标识或与存档世界不一致")


def load_archives(manifest, selected, bridge):
    worlds = json.loads(manifest.read_text(encoding="utf-8-sig"))
    worlds = [world for world in worlds if str(world["seed"]) in selected]
    if {str(world["seed"]) for world in worlds} != set(selected):
        raise ValueError("清单缺少指定种子的存档")
    folders = [Path(world["folder"]).resolve(strict=True) for world in worlds]
    identities = read_identities(folders, bridge)
    chains, action_owners, starts = {}, {}, Counter()
    for world, folder, identity in zip(worlds, folders, identities, strict=True):
        seed, uid = str(world["seed"]), world["uid"]
        if identity != {"uid": uid, "seed": seed, "version": "1.21.1"} or world["version"] != "1.21.1":
            raise ValueError("level.dat 与清单声明的世界、种子或版本不符")
        events = read_events(folder / ".voxkin-studio/data/tasks.db")
        check_receipt_world(events, uid)
        for _, _, kind, raw, _ in events:
            if kind == START:
                starts[seed] += 1
                action = json.loads(raw).get("action_id")
                if action and action_owners.setdefault(action, uid) != uid:
                    raise ValueError("同一动作 ID 出现在多个世界")
        other_seed, previous = chains.get(uid, (seed, []))
        shared = min(len(previous), len(events))
        if other_seed != seed or previous[:shared] != events[:shared]:
            raise ValueError("续跑存档必须来自同一种子和同一事件前缀")
        if len(events) >= len(previous):
            chains[uid] = seed, events

    archives = {seed: [] for seed in selected}
    source = {seed: {"snapshots": sum(str(w["seed"]) == seed for w in worlds), "worlds": 0,
                     "archived_starts": starts[seed], "distinct_starts": 0, "world_ids": []} for seed in selected}
    for uid, (seed, events) in sorted(chains.items()):
        rows = replay_events(events)
        source[seed]["worlds"] += 1
        source[seed]["world_ids"].append(uid)
        source[seed]["distinct_starts"] += len(rows)
        archives[seed].extend(dict(row, world=uid) for row in rows)
    return archives, source


def fit(samples, seed, source):
    import numpy as np

    labelled = [sample for sample in samples if sample["label"] is not None]
    vocabulary = sorted({key for sample in labelled for key in sample["features"]})
    x = np.array([[sample["features"].get(key, 0.0) for key in vocabulary] for sample in labelled])
    y = np.array([sample["label"] for sample in labelled], dtype=float)
    if set(y) != {0.0, 1.0}:
        raise ValueError("训练需要成功与失败两类真实回执")
    rng = np.random.default_rng(INIT)
    weights = rng.normal(0, 1.0 / math.sqrt(len(vocabulary)), (len(vocabulary), HIDDEN))
    bias = np.zeros(HIDDEN)
    output = rng.normal(0, 1.0 / math.sqrt(HIDDEN), HIDDEN)
    output_bias = math.log((y.sum() + 1) / (len(y) - y.sum() + 1))
    for _ in range(UPDATES):
        hidden = np.tanh(x @ weights + bias)
        logits = np.clip(hidden @ output + output_bias, -40.0, 40.0)
        error = (1.0 / (1.0 + np.exp(-logits)) - y) / len(y)
        hidden_error = error[:, None] * output * (1.0 - hidden**2)
        weights -= RATE * (x.T @ hidden_error + L2 * weights)
        bias -= RATE * hidden_error.sum(axis=0)
        output -= RATE * (hidden.T @ error + L2 * output)
        output_bias -= RATE * error.sum()
    base = float(y.mean())
    recent = {}
    for failure in (0, 1):
        matches = [sample["label"] for sample in labelled if sample["features"]["recent_failure"] == failure]
        recent[str(failure)] = (sum(matches) + 2 * base) / (len(matches) + 2)
    return dict(version=VERSION, purpose="offline_action_receipt_prediction", train_seed=seed,
                source=source, quality=dict(Counter(sample["quality"] for sample in samples)),
                train_size=len(y), positive=int(y.sum()), vocabulary=vocabulary, constant=base, recent_rule=recent,
                seen_stages=sorted({sample["stage"] for sample in labelled}),
                input_weights=weights.T.tolist(), hidden_bias=bias.tolist(),
                output_weights=output.tolist(), output_bias=float(output_bias),
                optimizer=dict(initialization_seed=INIT, hidden_tanh_units=HIDDEN, updates=UPDATES, rate=RATE, l2=L2))


def score_replay(model, samples):
    scored = []
    keys = set(model["vocabulary"])
    for sample in samples:
        row = {key: value for key, value in sample.items() if key != "features"}
        values = sample.get("features")
        if values is not None and sample["stage"] in model["seen_stages"]:
            row["probability"] = predict(model, values)
            row["recent_rule"] = model["recent_rule"][str(int(values["recent_failure"]))]
            row["recent_failure"] = bool(values["recent_failure"])
            row["repeat_failed_target"] = bool(values["repeat_failed_target"])
            row["novel_features"] = sorted(values.keys() - keys)
        scored.append(row)
    labelled = [row for row in scored if row["label"] is not None and "probability" in row]
    metrics = {}
    for method, key in (("network", "probability"), ("recent_rule", "recent_rule"), ("constant", "")):
        metrics[method] = (sum((row.get(key, model["constant"]) - row["label"])**2 for row in labelled) / len(labelled)
                           if labelled else None)
    return dict(starts=len(scored), unscored=sum("probability" not in row for row in scored),
                quality=dict(Counter(row["quality"] for row in scored)), labelled=len(labelled),
                positive=sum(row["label"] for row in labelled), brier=metrics, rows=scored)


def evaluate(model, archives, source):
    groups = {seed: dict(score_replay(model, rows), source=source[seed]) for seed, rows in archives.items()}
    if any(not group["labelled"] for group in groups.values()):
        raise ValueError("每个留出种子都需要可评分的有效回执")
    total = sum(group["labelled"] for group in groups.values())
    return dict(version=VERSION, purpose=model["purpose"], train_seed=model["train_seed"], groups=groups,
                by_seed={name: sum(g["brier"][name] for g in groups.values()) / len(groups) for name in METRICS},
                by_action={name: sum(g["brier"][name] * g["labelled"] for g in groups.values()) / total for name in METRICS})


def shadow_replay(model, db, seed, bridge, *, live=False):
    db = db.resolve(strict=True)
    folder = db.parents[2]
    if db.relative_to(folder) != Path(".voxkin-studio/data/tasks.db"):
        raise ValueError("任务库必须位于该局存档的 .voxkin-studio/data/tasks.db")
    identity, = read_identities([folder], bridge)
    if identity["seed"] != seed or identity["version"] != "1.21.1":
        raise ValueError("影子测试的 level.dat 种子或 Java 版本不符")
    if identity["seed"] == model["train_seed"] or identity["uid"] in model["source"]["world_ids"]:
        raise ValueError("影子测试与训练种子或世界重合")
    events = read_events(db, live=live)
    check_receipt_world(events, identity["uid"])
    report = score_replay(model, replay_events(events))
    if live and [identity] != read_identities([folder], bridge):
        raise ValueError("影子评分过程中更换了世界")
    return dict(version=VERSION, train_seed=model["train_seed"], seed=seed, world=identity["uid"],
                java_version=identity["version"], provisional=live, **report)


def summary_only(result):
    # 只导出固定字段。任务 ID、UID、原始提示与地点详情都留在本地。
    def aggregate(group):
        output = {k: group[k] for k in ("starts", "unscored", "quality", "labelled", "positive", "brier")}
        known = [r for r in group["rows"] if r["label"] is not None and "probability" in r]
        output["stages"] = dict(Counter(r["stage"] for r in known))
        # 同一任务中，上次已知失败后再次请求同技能和目标物会让指标偏乐观。
        # 这里只做分层统计，不合并动作，也不假设两次尝试的地形或坐标相同。
        other = [r for r in known if not r["repeat_failed_target"]]
        for subset_name, subset in (
            ("excluding_retries", other),
            ("excluding_retries_and_observe", [r for r in other if r["tool"] != "observe"]),
        ):
            output[subset_name] = {
                "labelled": len(subset),
                "positive": sum(r["label"] for r in subset),
                "brier": {
                    name: sum((r[key] - r["label"])**2 for r in subset) / len(subset) if subset else None
                    for name, key in (("network", "probability"), ("recent_rule", "recent_rule"))
                },
            }
        output["errors_at_half"] = {
            name: {
                "false_positive": sum(r[key] >= 0.5 and not r["label"] for r in known),
                "false_negative": sum(r[key] < 0.5 and r["label"] for r in known),
            }
            for name, key in (("network", "probability"), ("recent_rule", "recent_rule"))
        }
        return output

    header = {k: result[k] for k in ("version", "train_seed")}
    if "groups" not in result:
        return dict(header, seed=result["seed"], java_version=result["java_version"],
                    provisional=result["provisional"], **aggregate(result))
    return dict(header, by_seed=result["by_seed"], by_action=result["by_action"],
                groups={seed: aggregate(group) for seed, group in result["groups"].items()})


def write_result(result, out):
    output = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if out is None:
        print(output, end="")
    else:
        with out.open("x", encoding="utf8") as file:
            file.write(output)


def main():
    parser = argparse.ArgumentParser(description="训练并只读回放一个只对动作回执评分的小型神经网络")
    commands = parser.add_subparsers(dest="command", required=True)
    train = commands.add_parser("train")
    train.add_argument("manifest", type=Path)
    train.add_argument("--seed", type=int, required=True)
    test = commands.add_parser("evaluate")
    test.add_argument("manifest", type=Path)
    test.add_argument("--held", type=int, nargs=3, required=True)
    shadow = commands.add_parser("score-db")
    shadow.add_argument("db", type=Path)
    shadow.add_argument("--seed", type=int, required=True)
    shadow.add_argument("--live", action="store_true")
    for command in (test, shadow):
        command.add_argument("--model", type=Path, required=True)
        command.add_argument("--summary-only", action="store_true", help="只输出汇总，不含任务、世界标识和逐条详情")
    for command in (train, test, shadow):
        command.add_argument("--bridge", type=Path, default=Path("bridge"))
        command.add_argument("--out", type=Path)
    args = parser.parse_args()

    if args.command == "train":
        seed = str(args.seed)
        archives, source = load_archives(args.manifest, [seed], args.bridge)
        model = fit(archives[seed], seed, source[seed])
        write_result(model, args.out)
        return
    model = json.loads(args.model.read_text(encoding="utf-8"))
    if model["version"] != VERSION:
        parser.error("权重版本不匹配")
    if args.command == "evaluate":
        selected = [str(seed) for seed in args.held]
        if len(set(selected)) != 3 or model["train_seed"] in selected:
            parser.error("必须提供三个不同且不参与训练的种子")
        archives, source = load_archives(args.manifest, selected, args.bridge)
        if any(set(group["world_ids"]) & set(model["source"]["world_ids"]) for group in source.values()):
            parser.error("测试世界与训练世界重合")
        result = evaluate(model, archives, source)
    else:
        result = shadow_replay(model, args.db, str(args.seed), args.bridge, live=args.live)
    write_result(summary_only(result) if args.summary_only else result, args.out)


if __name__ == "__main__":
    main()
