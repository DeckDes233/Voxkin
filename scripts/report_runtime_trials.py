import argparse
import json
import math
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from glob import glob
from pathlib import Path


NAVIGATION_TOOLS = {
    "goto", "explore_mining_site", "strip_mine", "raid_fortress", "nether_travel",
}
STAGE_IDS = tuple(f"S{stage}" for stage in range(7))
BUDGET_REASONS = {
    "budget_actions", "budget_elapsed", "budget_method_attempts", "budget_admission_retries", "preemption_budget",
    "budget_transport_recovery", "budget_no_progress", "budget_recovery_exhausted", "budget_hard_limit",
}
ACTION_EVENTS = {
    "goal_action_started", "goal_action_finished", "goal_action_failed", "action_rejected_before_start",
    "goal_method_condition_missing", "interrupted_action_blocked", "interrupted_action_replanned",
    "goal_action_recovered",
}
COGNITIVE_EVENTS = {
    "cognitive_call_skipped", "cognitive_diagnosis_selected", "cognitive_diagnosis_observed",
    "cognitive_recovery_selected", "cognitive_resume_original", "cognitive_recovery_admission_retried",
    "cognitive_recovery_invalidated",
}
COGNITIVE_EVIDENCE_FIELDS = (
    "layer", "fault", "event_key", "request_id", "diagnosis_request_id", "diagnosis_action_id",
    "action_id", "candidate", "source", "session_id", "revision", "mode", "scope", "goal",
    "reason", "status", "verified",
)
EVIDENCE_EVENTS = ACTION_EVENTS | COGNITIVE_EVENTS | {"goal_done", "goal_action_progress"}
CALL_DETAIL_FIELDS = (
    "request_id", "layer", "fault", "event_key", "provider", "model", "requested_model", "response_model",
    "http_status", "request_sent", "ttft_ms", "elapsed_ms", "candidate_id",
)
ASSESSED_SKILL_OUTCOMES = {"verified", "failed", "blocked", "partial", "condition_unverified", "recovered_without_condition"}


def read_events(database, task_id, started_at, finished_at=math.inf):
    if not database.is_file() or not isinstance(task_id, int) or not isinstance(started_at, (int, float)):
        return None
    # 结果与账本必须来自同一轮关服后的目录，避免读到未来恢复轮的事件。
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("pragma table_info(events)")}
        if not {"id", "task_id", "created_at", "kind", "payload"} <= columns:
            return None
        kinds = sorted(EVIDENCE_EVENTS)
        placeholders = ",".join("?" for _ in kinds)
        rows = connection.execute(
            "select kind, payload, created_at from events where task_id = ? and created_at between ? and ? "
            f"and kind in ({placeholders}) order by id",
            (task_id, started_at, finished_at, *kinds),
        )
        return [(kind, json.loads(payload), when) for kind, payload, when in rows]


def count_outcomes(events):
    if events is None:
        return None
    started = {}
    terminal = {}
    for kind, payload, when in events:
        if kind not in ACTION_EVENTS:
            continue
        action_id = payload.get("action_id")
        if not action_id:
            continue
        if kind == "goal_action_started":
            started.setdefault(action_id, (payload.get("tool"), when))
            continue
        if action_id not in started:
            continue
        if kind == "goal_action_finished":
            outcome = "verified"
        elif kind == "action_rejected_before_start":
            outcome = "rejected_before_start"
        elif kind in {"goal_method_condition_missing", "interrupted_action_blocked", "interrupted_action_replanned"}:
            outcome = "condition_unverified"
        elif kind == "goal_action_failed":
            outcome = payload.get("status") or "failed"
        elif kind == "goal_action_recovered":
            outcome = "recovered_without_condition"
        else:
            continue
        if action_id not in terminal or terminal[action_id][0] != outcome:
            terminal[action_id] = (outcome, when)
    counts = Counter(outcome for outcome, _ in terminal.values())
    failed = counts["failed"] + counts["blocked"] + counts["condition_unverified"]
    accepted = len(started) - counts["rejected_before_start"]
    return {
        "dispatch_ids": len(started),
        "dispatches_not_rejected": accepted,
        "negative_outcomes": failed,
        "outcomes": dict(counts),
        "no_terminal_in_log": len(started) - len(terminal),
        "negative_outcome_rate": failed / accepted if accepted else None,
        "by_skill": skill_performance(started, terminal),
    }


def skill_performance(started, terminal):
    by_skill = {}
    for action_id, (tool, start) in started.items():
        if not tool:
            continue
        skill = by_skill.setdefault(tool, {"outcomes": Counter(), "elapsed_s": []})
        outcome, end = terminal.get(action_id, ("no_terminal", None))
        skill["outcomes"][outcome] += 1
        if outcome in ASSESSED_SKILL_OUTCOMES and isinstance(start, (float, int)) and isinstance(end, (float, int)):
            elapsed = end - start
            if math.isfinite(elapsed) and elapsed >= 0:
                skill["elapsed_s"].append(elapsed)
    for skill in by_skill.values():
        outcomes = skill["outcomes"]
        assessed = sum(outcomes[key] for key in ASSESSED_SKILL_OUTCOMES)
        durations = skill.pop("elapsed_s")
        skill["assessed"] = assessed
        skill["verified_rate"] = outcomes["verified"] / assessed if assessed else None
        skill["timed"] = len(durations)
        skill["mean_dispatch_to_outcome_s"] = sum(durations) / len(durations) if durations else None
    return by_skill


def route_revisits(snapshots, start):
    seen_actions = set()
    seen_cells = set()
    prior = None
    revisits = 0
    first = None
    samples = 0
    for event in snapshots:
        if event.get("tool") not in NAVIGATION_TOOLS:
            continue
        signal = event.get("state") or []
        action_id = signal[1] if len(signal) > 1 else None
        position = event.get("position") or {}
        values = [position.get(axis) for axis in "xyz"]
        if not action_id or action_id in seen_actions or not all(
            isinstance(value, (int, float)) and math.isfinite(value) for value in values
        ):
            continue
        seen_actions.add(action_id)
        x, y, z = values
        cell = (event.get("dimension"), math.floor(x / 8), math.floor(y / 4), math.floor(z / 8))
        samples += 1
        if cell != prior and cell in seen_cells:
            revisits += 1
            if first is None:
                first = round(event["t"] - start, 3)
        seen_cells.add(cell)
        prior = cell
    return {"dispatch_samples": samples, "revisits": revisits, "first_revisit_observed_s": first}


def _accounting_totals(records):
    result = {"calls": len(records), "outcomes": dict(Counter(record["outcome"] for record in records))}
    for field in ("tokens", "cost_usd", "input_tokens", "output_tokens"):
        values = [record[field] for record in records if isinstance(record[field], (int, float))]
        result[f"{field}_reported"] = sum(values) if values else None
        result[f"{field}_report_count"] = len(values)
    return result


def read_cognitive_usage(database, task_id, started_at, finished_at=math.inf):
    if not database.is_file() or not isinstance(task_id, int) or not isinstance(started_at, (int, float)):
        return None
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("pragma table_info(cognitive_calls)")}
        required = {"task_id", "started", "tokens", "cost_usd", "outcome"}
        if not required <= columns:
            return None
        connection.row_factory = sqlite3.Row
        fields = ["started", "tokens", "cost_usd", "outcome"]
        fields += [name if name in columns else f"null as {name}"
                   for name in ("input_tokens", "output_tokens", *CALL_DETAIL_FIELDS)]
        records = list(connection.execute(
            f"select {', '.join(fields)} from cognitive_calls where task_id = ? and started <= ? order by started",
            (task_id, finished_at),
        ))
        outcomes = Counter()
        original_outcomes = Counter()
        recoveries = []
        experience_columns = {row[1] for row in connection.execute("pragma table_info(recovery_experiences)")}
        if {"task_id", "recorded", "outcome", "evidence"} <= experience_columns:
            action_field = "action_id" if "action_id" in experience_columns else "null"
            for outcome, evidence, recorded, action_id in connection.execute(
                f"select outcome, evidence, recorded, {action_field} from recovery_experiences "
                "where task_id = ? and recorded between ? and ? order by recorded",
                (task_id, started_at, finished_at),
            ):
                detail = json.loads(evidence)
                if detail.get("source") == "llm" or detail.get("diagnosis_request_id"):
                    fields = (*COGNITIVE_EVIDENCE_FIELDS, "tool", "resource", "original_action_id",
                              "stock_before", "stock_after", "terminal_revision")
                    recoveries.append({
                        "recorded_at": recorded, "outcome": outcome, "action_id": action_id,
                        **{k: detail[k] for k in fields if k in detail},
                    })
                if detail.get("source") != "llm":
                    continue
                if detail.get("scope") == "original_resource":
                    original_outcomes[outcome] += 1
                else:
                    outcomes["success" if outcome == "action_verified" else outcome] += 1
    within_window = [row for row in records if row["started"] >= started_at]
    return {
        **_accounting_totals(within_window),
        "calls_detail": [dict(row) for row in within_window],
        "task_cumulative": _accounting_totals(records),
        "recovery_evidence": recoveries,
        "llm_recovery_action_outcomes": dict(outcomes),
        "verified_llm_recovery_rate": outcomes["success"] / outcomes.total() if outcomes else None,
        "llm_original_resource_outcomes": dict(original_outcomes),
        "verified_llm_original_resource_rate": (
            original_outcomes["success"] / original_outcomes.total() if original_outcomes else None
        ),
    }


def read_launch(directory):
    path = directory / "launch.json"
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def launch_timestamp(launch):
    value = launch.get("started_at")
    if not isinstance(value, str):
        return None
    # PowerShell 的 ISO 日期可带七位小数，Python 3.10 的 %f 最多接收六位。
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", value)
    fmt = "%Y-%m-%dT%H:%M:%S" + (".%f" if "." in stamp else "") + "%z"
    try:
        return datetime.strptime(stamp, fmt).timestamp()
    except ValueError:
        return None


def stage_ledger_evidence(events):
    if events is None:
        return None, None
    verified = {payload.get("action_id") for kind, payload, _ in events if kind == "goal_action_finished"}
    final = None
    progress = {}
    for kind, payload, stamp in events:
        if kind == "goal_done" and isinstance(payload.get("evidence"), dict):
            observed = payload["evidence"]
            fields = ("session_id", "revision", "position", "dimension", "alive", "health", "food",
                      "inventory", "is_day", "shelter", "nearby_beds")
            final = {"goal_id": payload.get("goal_id"), "recorded_at": stamp,
                     **{field: observed[field] for field in fields if field in observed}}
        if kind != "goal_action_progress":
            continue
        action = payload.get("action_id")
        data = payload.get("data")
        if not action or action not in verified or not isinstance(data, dict):
            continue
        item, amount = data.get("item"), data.get("collected")
        if isinstance(item, str) and item and type(amount) is int and amount > 0:
            key = (action, item)
            progress[key] = max(amount, progress.get(key, 0))
    gains = Counter()
    for (_, item), count in progress.items():
        gains[item] += count
    return final, dict(gains) if gains else None


def stage_accounting(database, task_id, started_at, seconds, monitor, finished_at=math.inf):
    usage = read_cognitive_usage(database, task_id, started_at, finished_at)
    events = read_events(database, task_id, started_at, finished_at)
    final, gains = stage_ledger_evidence(events)
    cognitive_trace = [
        {"event": kind, "recorded_at": when, **{key: payload[key] for key in COGNITIVE_EVIDENCE_FIELDS if key in payload}}
        for kind, payload, when in events or () if kind in COGNITIVE_EVENTS
    ] if events is not None else None
    if usage is not None:
        usage["calls_per_hour"] = usage["calls"] * 3600 / seconds if seconds else None
    local_recoveries = (monitor or {}).get("local_recoveries")
    verified_recoveries = (monitor or {}).get("verified_local_recoveries")
    return {
        "receipts": count_outcomes(events),
        "stage_completion_evidence": final,
        "items_reported_collected_by_verified_actions": gains,
        "autonomy_cumulative": monitor,
        "verified_local_recovery_rate": verified_recoveries / local_recoveries
        if isinstance(verified_recoveries, int) and isinstance(local_recoveries, int) and local_recoveries else None,
        "cognitive_usage_in_window": usage,
        "cognitive_trace": cognitive_trace,
    }


def summarize_event_trial(kind, report_path, entries):
    database = report_path.parent / "core" / "data" / "tasks.db"
    launch = launch_timestamp(read_launch(report_path.parent))
    stable = next((entry for entry in entries if entry["event"] == "cleanup"), {})
    checkpoints = []
    for entry in entries:
        if entry["event"] != "stage_result":
            continue
        status = entry["status"]
        goal = status.get("goal") or {}
        stage, task_id = entry["stage"], status.get("task_id")
        samples = [
            row for row in entries
            if row["event"] == "goal" and row.get("stage") == stage and row.get("task") == task_id
            and row["t"] <= entry["t"]
        ]
        seconds = round(entry["t"] - samples[0]["t"], 3) if samples else None
        created = goal.get("created_at")
        if launch is not None:
            started_at = max(launch, created) if isinstance(created, (int, float)) else launch
            finished_at = launch + entry["t"]
            boundary = "launch_and_task"
        else:
            # 旧报告只有最后一次工作协程的起点；跨次恢复的早期动作可能缺失。
            started_at = status.get("started_at")
            finished_at = math.inf
            boundary = "worker_start_only"
        checkpoints.append({
            "stage": stage, "task_id": task_id, "done": status.get("stage_complete") is True,
            "status": status.get("goal_status"), "reason": goal.get("block_reason") or None,
            "actions_cumulative": (status.get("action_budget") or {}).get("used"),
            "seconds_sampled": seconds,
            "stage_time_basis": "first_observation_to_terminal",
            "accounting_from": boundary,
            "navigation_cells": route_revisits(samples, samples[0]["t"]) if samples else None,
            **stage_accounting(database, task_id, started_at, seconds, goal.get("autonomy"), finished_at),
        })
    return {
        "trial": report_path.parent.name, "cohort": kind, "source": report_path.as_posix(),
        "report_format": "event_log", "elapsed_basis": "runner_through_cleanup", "gameplay_elapsed_s": None,
        "elapsed_s": stable.get("t"), "clean_shutdown": stable.get("clean"),
        "last_observed_s": entries[-1].get("t") if entries else None,
        "java_exit": stable.get("java_exit"), "paper_started": any(row["event"] == "paper_ready" for row in entries),
        "harness_error": any(row["event"] == "error" for row in entries), "stages": checkpoints,
    }


def stage_database(report_path, summary, launch):
    directory = report_path.parent
    relative = summary.get("task_database")
    if isinstance(relative, str) and relative:
        return directory / relative
    target = launch.get("target")
    if isinstance(target, str) and target:
        return Path(target) / ".voxkin-studio" / "data" / "tasks.db"
    if directory.name == "registry" and directory.parent.name == "runs":
        return directory.parent.parent / "data" / "tasks.db"
    return directory / "core" / "data" / "tasks.db"


def match_goal_task(database, stage, goal):
    created = goal.get("created_at")
    if not database.is_file() or not isinstance(created, (int, float)):
        return None
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        tables = {row[0] for row in connection.execute("select name from sqlite_master where type = 'table'")}
        if not {"tasks", "goal_states"} <= tables:
            return None
        matches = []
        for task_id, payload in connection.execute(
            "select tasks.id, goal_states.payload from tasks join goal_states on tasks.id = goal_states.task_id "
            "where tasks.stage = ?", (stage,),
        ):
            saved = json.loads(payload)
            if saved.get("created_at") == created and saved.get("stage") == stage:
                matches.append(task_id)
    return matches[0] if len(matches) == 1 else None


def natural_chain_evidence(summary, record, checkpoints, evidence, planned):
    if summary.get("world_start") != "natural" or tuple(planned) != STAGE_IDS:
        return None
    after = evidence.get("checkout_after") or {}
    commit = evidence.get("commit")
    initial = record.get("initial_observation") or {}
    ids = [row["task_id"] for row in checkpoints]
    records_in_order = tuple(row["stage"] for row in checkpoints) == STAGE_IDS
    def has_acceptance(stage):
        proof = stage.get("stage_completion_evidence") or {}
        return (
            stage["acceptance_confirmed"] and proof.get("goal_id") == f"stage:{stage['stage'].lower()}"
            and bool(proof.get("session_id")) and type(proof.get("revision")) is int
        )

    stage_proofs = all(has_acceptance(row) for row in checkpoints)
    checks = {
        "isolated": summary.get("isolated") is True,
        "one_run": len(summary["records"]) == 1,
        "paper_1_21_1": evidence.get("minecraft_version") == "1.21.1" and evidence.get("paper_ready_from_log") is True,
        "clean_checkout": isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) is not None
        and commit == after.get("commit") and evidence.get("worktree_clean") is True
        and after.get("worktree_clean") is True and evidence.get("standard_bridge_entry") is True,
        "empty_spawn_inventory": initial.get("alive") is True and initial.get("inventory") == {},
        "ordered_stages_with_distinct_tasks": records_in_order and all(type(task) is int and task > 0 for task in ids)
        and len(set(ids)) == len(STAGE_IDS),
        "recorded_stage_acceptance": records_in_order and stage_proofs,
        "paper_save": evidence.get("paper_exit_code") == 0 and evidence.get("paper_saved_all_dimensions") is True
        and summary.get("cleanup_errors") == [],
    }
    return {"complete_evidence": all(checks.values()), "checks": checks}


def summarize_stage_runs(kind, report_path, summary):
    launch = read_launch(report_path.parent)
    launch_time = launch_timestamp(launch)
    database = stage_database(report_path, summary, launch)
    records = summary["records"]
    name = launch.get("trial") or (report_path.parent.name if report_path.name == "stage_summary.json" else report_path.stem)
    errors = summary.get("cleanup_errors")
    isolated = summary.get("world_start") == "natural" or summary.get("isolated") is True or bool(launch.get("target"))
    evidence = summary.get("evidence") or {}
    java_exit = evidence.get("paper_exit_code")
    clean_shutdown = not errors if isolated and isinstance(errors, list) else None
    if type(java_exit) is int and (java_exit != 0 or evidence.get("paper_saved_all_dimensions") is False):
        clean_shutdown = False
    for index, record in enumerate(records, 1):
        checkpoints = []
        rows = record.get("stages") or []
        duration = record.get("duration_s")
        flat_record = "stages" not in record and record.get("stage") in STAGE_IDS and (
            record.get("ok") is True or isinstance(duration, (int, float)) and duration > 0
        )
        for row in [record] if flat_record else rows:
            stage = row["stage"]
            if stage not in STAGE_IDS:
                continue
            goal = row.get("final_goal_state") or {}
            task_id = row.get("task_id")
            if not isinstance(task_id, int):
                task_id = match_goal_task(database, stage, goal)
            seconds = row.get("duration_s")
            created, submitted = goal.get("created_at"), row.get("stage_started_at")
            start = max((value for value in (created, submitted, launch_time) if isinstance(value, (int, float))), default=None)
            finish = row.get("stage_finished_at")
            if not isinstance(finish, (int, float)):
                # 旧汇总有带时间戳的最终目标。动作终态和认知验收先于此状态保存。
                finish = goal.get("updated_at")
            checkpoints.append({
                "stage": stage, "task_id": task_id, "done": row.get("stage_complete", row.get("ok")) is True,
                "acceptance_confirmed": row.get("stage_complete") is True,
                "status": row.get("goal_status") or row.get("status"), "runner_status": row.get("status"),
                "reason": goal.get("block_reason") or (row.get("detail") if row.get("ok") is False else None),
                "actions_cumulative": (goal.get("counters") or {}).get("actions"),
                "started_at": submitted,
                "finished_at": finish,
                "final_observation": row.get("final_observation"),
                "seconds_sampled": seconds, "stage_time_basis": "legacy_run_duration" if flat_record else "stage_request_to_terminal",
                "accounting_from": ("stage_request_and_task" if isinstance(submitted, (int, float)) else
                                    "launch_and_task" if launch_time is not None else "task_created"),
                "navigation_cells": None,
                **stage_accounting(database, task_id, start, seconds, goal.get("autonomy"),
                                   finish if isinstance(finish, (int, float)) else math.inf),
            })
        planned = evidence.get("planned_stages") or [stage for stage in STAGE_IDS if stage in str(summary.get("stage") or "").split("→")]
        reached = {row["stage"] for row in checkpoints}
        yield {
            "trial": f"{name}#{index}" if len(records) > 1 else evidence.get("trial_id") or name,
            "cohort": kind, "source": report_path.as_posix(),
            "world_seed": summary.get("world_seed"),
            "world_start": summary.get("world_start"),
            "budget_mode": summary.get("budget_mode"),
            "run_evidence": evidence or None,
            "fixture_setup": record.get("fixture_setup"),
            "initial_observation": record.get("initial_observation"),
            "stages_not_started": [stage for stage in planned if stage not in reached],
            "natural_chain_evidence": natural_chain_evidence(summary, record, checkpoints, evidence, planned),
            "report_format": "stage_summary", "elapsed_basis": None,
            "gameplay_elapsed_s": duration if rows else None,
            "elapsed_s": None, "clean_shutdown": clean_shutdown,
            "last_observed_s": None, "java_exit": java_exit,
            "paper_started": True if rows or flat_record else record.get("paper_started"),
            "harness_error": True if record.get("status") == "bridge_unavailable" else None,
            "runner_detail": record.get("detail"),
            "stages": checkpoints,
        }


def summarize_trials(kind, report_path):
    payload = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if isinstance(payload, list):
        yield summarize_event_trial(kind, report_path, payload)
    elif isinstance(payload, dict) and isinstance(payload.get("records"), list):
        yield from summarize_stage_runs(kind, report_path, payload)
    else:
        raise ValueError(f"无法识别运行结果格式：{report_path}")


def summarize_trial(kind, report_path):
    trial, = summarize_trials(kind, report_path)
    return trial


def summarize_cohort(trials):
    attempted = Counter()
    completed = Counter()
    complete_runs = 0
    measured_seconds = Counter()
    measured_progress = Counter()
    clean_durations = []
    for trial in trials:
        if trial["clean_shutdown"] is True and isinstance(trial["elapsed_s"], (float, int)):
            clean_durations.append(trial["elapsed_s"])
        stage_ids = set()
        for stage in trial["stages"]:
            attempted[stage["stage"]] += 1
            if stage["done"]:
                stage_ids.add(stage["stage"])
                completed[stage["stage"]] += 1
            if stage["seconds_sampled"] is not None:
                basis = stage["stage_time_basis"]
                measured_progress[basis] += int(stage["done"])
                measured_seconds[basis] += stage["seconds_sampled"]
        complete_runs += stage_ids == set(STAGE_IDS)
    stage_timings = {
        basis: {"spanned_stage_seconds": round(seconds, 3),
                "milestones_per_sampled_hour": measured_progress[basis] * 3600 / seconds if seconds else None}
        for basis, seconds in measured_seconds.items()
    }
    totals = next(iter(stage_timings.values())) if len(stage_timings) == 1 else {}
    return {
        "runs": len(trials), "paper_starts": sum(trial["paper_started"] is True for trial in trials),
        "paper_start_observations": sum(trial["paper_started"] is not None for trial in trials),
        "clean_shutdowns": sum(trial["clean_shutdown"] is True for trial in trials),
        "cleanup_observations": sum(trial["clean_shutdown"] is not None for trial in trials),
        "runner_clean_seconds_total": round(sum(clean_durations), 3) if clean_durations else None,
        "longest_clean_runner_seconds": max(clean_durations, default=None),
        "stages": {stage: {"entered": attempted[stage], "passed": completed[stage]} for stage in STAGE_IDS},
        "all_stages_in_one_trial": complete_runs,
        "milestones_per_sampled_hour": totals.get("milestones_per_sampled_hour"),
        "spanned_stage_seconds": totals.get("spanned_stage_seconds"),
        "stage_timings": stage_timings,
    }


def summarize_resume(trials, before, after):
    source, current = trials[before], trials[after]
    previous = {(row["stage"], row["task_id"]): row for row in source["stages"]}
    results = []
    for row in current["stages"]:
        matched = previous.get((row["stage"], row["task_id"]))
        if row["task_id"] is None or not matched:
            continue
        used_before = matched["actions_cumulative"]
        used_after = row["actions_cumulative"]
        if not isinstance(used_before, int) or not isinstance(used_after, int):
            continue
        results.append({
            "stage": row["stage"], "task": row["task_id"], "previous_reason": matched["reason"],
            "previous_budget_exhausted": matched["reason"] in BUDGET_REASONS,
            "actions_delta": used_after - used_before, "entered_execution": used_after > used_before,
            "accepted_after_resume": row["done"],
        })
    return {"before": before, "after": after, "matched_stages": results}


def report_paths(path):
    if not path.is_dir():
        return [path]
    for name in ("result.json", "stage_summary.json"):
        candidate = path / name
        if candidate.is_file():
            return [candidate]
    for directory in (path / ".voxkin-studio" / "runs" / "registry", path / "runs" / "registry", path):
        if directory.name == "registry":
            reports = sorted(directory.glob("*.json"))
            if reports:
                return reports
    return [path / "result.json"]


def main():
    parser = argparse.ArgumentParser(description="只读汇总无头 Paper 结果与同次 SQLite 账本。")
    parser.add_argument("--run", action="append", required=True, metavar="COHORT=PATH_OR_GLOB")
    parser.add_argument("--resume", action="append", default=[], metavar="BEFORE=AFTER")
    parser.add_argument("--skip-missing", action="store_true", help="记录被排除的缺失结果，便于批次中混有启动前失败。")
    options = parser.parse_args()
    trials = {}
    skipped = []
    for value in options.run:
        cohort, separator, pattern = value.partition("=")
        paths = sorted(glob(pattern)) if separator else []
        if not cohort or not paths:
            parser.error(f"找不到分组的运行记录：{value}")
        for result in (report for path in map(Path, paths) for report in report_paths(path)):
            if not result.is_file():
                if options.skip_missing:
                    skipped.append({"cohort": cohort, "source": result.as_posix(), "reason": "missing_result"})
                    continue
                parser.error(f"缺少运行结果：{result}")
            try:
                for trial in summarize_trials(cohort, result):
                    if trial["trial"] in trials:
                        parser.error(f"重复的运行目录名：{trial['trial']}")
                    trials[trial["trial"]] = trial
            except ValueError as error:
                parser.error(str(error))
    comparisons = []
    for value in options.resume:
        before, _, after = value.partition("=")
        if before not in trials or after not in trials:
            parser.error(f"恢复对照两端须已传入：{value}")
        comparisons.append(summarize_resume(trials, before, after))
    cohorts = sorted({trial["cohort"] for trial in trials.values()})
    print(json.dumps({
        "cohorts": {kind: summarize_cohort([t for t in trials.values() if t["cohort"] == kind]) for kind in cohorts},
        "trials": list(trials.values()), "resume_comparisons": comparisons, "skipped": skipped,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
