from __future__ import annotations

import math
from typing import Any

from voxkin.agent.goals import GOALS
from voxkin.agent.tasks import TaskStore


def fields(source: Any, *keys: str) -> dict:
    return {key: source[key] for key in keys if key in source} if isinstance(source, dict) else {}


def action_data(data: Any) -> dict:
    projected = fields(data, "item", "dropped", "inventory_free_slots", "left_drop_site", "output",
                       "count", "produced", "smelted", "crafted", "furnace_batches", "reason",
                       "position", "target", "distance", "progress", "phase", "expected_revision",
                       "requested_revision")
    if isinstance(data, dict) and isinstance(data.get("admission"), dict):
        projected["admission"] = fields(data["admission"], "started", "retryable", "reason")
    return projected


def navigation_data(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None

    def number(value: Any) -> bool:
        return type(value) in (int, float) and -1e15 < value < 1e15 and math.isfinite(value)

    def point(value: Any) -> dict | None:
        if isinstance(value, dict) and all(number(value.get(axis)) for axis in "xyz"):
            return {axis: value[axis] for axis in "xyz"}
        return None

    position = point(data.get("position"))
    stamp = data.get("sampled_at_ms")
    if not position or not number(stamp) or stamp <= 0:
        return None
    projected: dict[str, Any] = {
        "position": position, "sampled_at_ms": stamp, "target": point(data.get("target")),
        "livelock": data.get("livelock") if type(data.get("livelock")) is bool else None,
    }
    for key in ("yaw_rad", "pitch_rad", "travel_yaw_rad", "replans", "failures", "revisits",
                "distance_walked", "distance_to_target"):
        value = data.get(key)
        projected[key] = value if number(value) else None
    for key in ("mode", "path_status", "path_reset_reason"):
        value = data.get(key)
        projected[key] = value[:120] if isinstance(value, str) else None
    for key in ("path", "recent_positions"):
        raw = data.get(key)
        projected[key] = [coord for entry in raw[:160] if (coord := point(entry))] if isinstance(raw, list) else None
    return projected


def _observation(state: Any) -> dict:
    return fields(state, "session_id", "revision", "position", "dimension", "inventory",
                  "food", "health", "alive", "is_day", "shelter", "nearby_beds")


def _event(row: dict) -> dict:
    payload = fields(row["payload"], "action_id", "request_id", "task_id", "goal_id", "tool", "method_key",
                     "status", "detail", "reason", "condition", "fault", "layer", "event", "event_key",
                     "interrupt", "source", "candidate", "candidates", "mode", "verified", "scope", "cursor",
                     "session_id", "revision", "provider", "model", "http_status", "elapsed_ms", "ttft_ms",
                     "diagnosis_request_id", "diagnosis_action_id", "phase", "progress")
    payload.update(fields(row["payload"], "arguments"))
    data = action_data(row["payload"].get("data"))
    if data:
        payload["data"] = data
    if row["kind"] in {"goal_done", "goal_event"}:
        payload["evidence"] = _observation(row["payload"].get("evidence"))
    return {**row, "payload": payload}


def _stage_rows(store: TaskStore, task_id: int | None) -> list[dict]:
    stages = []
    for stage, spec in GOALS.items():
        task = store.dashboard_stage_task(stage, task_id)
        row: dict[str, Any] = {"id": stage, "title": spec.title, "acceptance": spec.acceptance, "task": None}
        if task is not None:
            observation = task.pop("last_observation")
            row["task"] = task
            if task["status"] == "done":
                row["evidence"] = {
                    "observation": _observation(observation),
                    "events": sorted(store.completed_goal_events(task["id"])),
                    **fields(task, "night_required", "sleep_confirmed", "guarded_night_confirmed"),
                }
        stages.append(row)
    return stages


def task_dashboard(store: TaskStore, task_id: int | None, goal: dict | None) -> dict:
    goal = goal or {}
    pending = fields(goal.get("pending_action"), "action_id", "tool", "status", "started_at", "arguments",
                     "budget_phase", "expected_condition")
    history = goal.get("action_history") or []
    checkpoint = goal.get("cognitive_checkpoint")
    diagnosis_attempt = fields(checkpoint, "diagnosis_attempt").get("diagnosis_attempt")
    def receipt(row: dict) -> dict:
        return {
            **fields(row, "action_id", "tool", "status", "started_at", "resolved_at",
                     "result_detail", "receipt_confirmed"),
            "data": action_data(row.get("result_data")),
        }
    last_action = receipt(history[-1]) if history else None
    maintenance = [receipt(row) for row in history if row.get("tool") in {
        "discard_rubble", "discard_junk", "craft", "craft_bed", "craft_with_table", "smelt", "smelt_batch",
    }][-8:]
    events = store.dashboard_events(task_id, limit=48) if task_id is not None else []
    cognitive_events = store.dashboard_events(task_id, limit=16, cognitive=True) if task_id is not None else []
    calls = store.dashboard_calls(task_id) if task_id is not None else []
    latest_request_events = (
        store.dashboard_events(task_id, limit=16, request_id=calls[0]["request_id"])
        if task_id is not None and calls else []
    )
    resource_outcomes = (
        store.dashboard_resource_outcomes(task_id, calls[0]["request_id"])
        if task_id is not None and calls else []
    )
    return {
        "stages": _stage_rows(store, task_id),
        "action": pending or None,
        "last_action": last_action,
        "maintenance": maintenance,
        "events": [_event(row) for row in events],
        "cognitive": {
            "signal": goal.get("cognitive_signal"),
            "review_reason": (goal.get("autonomy") or {}).get("review_reason"),
            "calls": calls,
            "usage": store.cognitive_usage(task_id) if task_id is not None else None,
            "events": [_event(row) for row in cognitive_events],
            "latest_request_events": [_event(row) for row in latest_request_events],
            "original_resource_outcomes": [
                {**fields(row, "action_id", "outcome"),
                 "evidence": fields(row["evidence"], "scope", "request_id", "event_key", "resource",
                                    "original_action_id", "original_status", "stock_before", "stock_after",
                                    "terminal_revision")}
                for row in resource_outcomes
            ],
            "checkpoint": fields(checkpoint, "event", "event_key", "fault",
                                 "candidate", "source", "mode", "request_id", "original_goal"),
            "diagnosis_attempt": fields(diagnosis_attempt, "event_key", "request_id", "candidate", "source"),
        },
    }
