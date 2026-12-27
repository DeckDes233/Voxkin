from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from voxkin.config import BrainConfig


def _cognitive_label(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_:.@/-]{1,128}", value) else None


def at_buried_camp_floor(position: Any, shelter_position: dict[str, int]) -> bool:
    if not isinstance(position, dict):
        return False
    for axis in "xyz":
        value = position.get(axis)
        expected = shelter_position[axis] + (1 if axis == "y" else 0)
        if (type(value) not in {int, float} or (type(value) is float and not math.isfinite(value))
                or math.floor(value) != expected):
            return False
    return True


def _flooded_shelter_world(
    row: sqlite3.Row, payload: dict[str, Any], latest: dict[str, Any], hint: dict[str, Any]
) -> str | None:
    if (not row["latest_task"] or row["stage"] != "S5" or payload.get("goal_id") != "stage:s5"
            or hint["size"] != 3 or hint["dimension"] != "overworld"
            or payload.get("pending_action") is not None):
        return None
    status = payload.get("status")
    stopping = row["status"] == "cancelled" and status == "paused_by_user"
    if not stopping and (row["status"] not in {"active", "blocked", "disconnected", "waiting"}
                         or status not in {"active", "blocked", "disconnected", "waiting", "recovering"}):
        return None
    if payload.get("block_reason") == "direction_change":
        return None

    world, session = latest.get("world_id"), latest.get("session_id")
    if (not isinstance(world, str) or not world.strip() or not isinstance(session, str) or not session
            or world == session or type(latest.get("revision")) is not int):
        return None

    def matches(observation: Any) -> bool:
        if not isinstance(observation, dict):
            return False
        shelter = observation.get("shelter")
        return (
            observation.get("world_id") == world and observation.get("session_id") == session
            and observation.get("dimension") in ("overworld", "minecraft:overworld")
            and observation.get("alive") is True and at_buried_camp_floor(observation.get("position"), hint["position"])
            and isinstance(shelter, dict) and shelter.get("position") == hint["position"] and shelter.get("size") == 3
            and shelter.get("sealed") is False
        )

    access = latest.get("surface_access")
    if not matches(latest) or (isinstance(access, dict) and access.get("in_water") is not True):
        return None
    history = payload.get("action_history") or []
    exit_index = next(
        (i for i in range(len(history) - 1, -1, -1) if history[i].get("tool") == "leave_shelter"), None
    )
    if exit_index is None:
        return None
    previous_revision = -1
    # 关闭时的观察可能精简了水况，沿同一会话的已确认动作回执核对水从何处进入、是否已脱离。
    for i, action in enumerate(history[exit_index:]):
        exiting = i == 0
        result = action.get("result_data") or {}
        end = result.get("observation")
        revision = action.get("revision")
        if (action.get("receipt_confirmed") is not True or action.get("goal_id") != "stage:s5"
                or action.get("session_id") != session or action.get("baseline_world_id") != world
                or action.get("dimension") not in ("overworld", "minecraft:overworld")
                or type(revision) is not int or revision < previous_revision
                or not at_buried_camp_floor(action.get("baseline_position"), hint["position"])
                or not matches(end) or type(end.get("revision")) is not int or end["revision"] <= revision
                or not isinstance(end.get("surface_access"), dict) or end["surface_access"].get("in_water") is not True):
            return None
        action_status = action.get("status")
        if exiting:
            if (action_status not in {"failed", "blocked"} or result.get("started") is not True
                    or latest["revision"] < end["revision"]):
                return None
        elif (action.get("tool") != "swim_out"
              or action_status not in {"failed", "blocked", "rejected_before_start"}):
            return None
        previous_revision = end["revision"]
    return world


@dataclass(frozen=True)
class Task:
    id: int
    objective: str
    stage: str
    status: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class Step:
    id: int
    task_id: int
    position: int
    description: str
    tool: str
    arguments: dict[str, Any]
    status: str
    result: str


class TaskStore:
    """通关任务的持久化：任务、步骤与事件，重启后可继续。"""

    def __init__(self, path: Path | str = "data/tasks.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path))
        self._connection.row_factory = sqlite3.Row

    def initialize(self) -> None:
        self._connection.executescript(
            """
            create table if not exists tasks (
                id integer primary key autoincrement,
                objective text not null,
                stage text not null default 'S0',
                status text not null default 'active',
                created_at real not null,
                updated_at real not null
            );
            create table if not exists steps (
                id integer primary key autoincrement,
                task_id integer not null,
                position integer not null,
                description text not null,
                tool text not null default '',
                arguments text not null default '{}',
                status text not null default 'pending',
                result text not null default ''
            );
            create table if not exists events (
                id integer primary key autoincrement,
                task_id integer not null,
                kind text not null,
                payload text not null default '{}',
                created_at real not null
            );
            create index if not exists tasks_dashboard_stage on tasks(stage, updated_at, id);
            create index if not exists events_dashboard_task on events(task_id, id);
            create index if not exists events_dashboard_cognitive on events(task_id, id)
                where kind glob 'cognitive_*';
            create index if not exists events_goal_task_id on events (task_id)
                where kind = 'goal_event';
            create index if not exists events_action_outcome on events (task_id, json_extract(payload, '$.action_id'))
                where kind in ('goal_action_finished', 'goal_action_recovered');
            create table if not exists checkpoints (
                task_id integer primary key,
                cursor integer not null default 0,
                payload text not null default '{}',
                updated_at real not null
            );
            create table if not exists goal_states (
                task_id integer primary key,
                payload text not null,
                updated_at real not null
            );
            create index if not exists goal_states_pending_action
                on goal_states(case when json_valid(payload) then json_extract(payload, '$.pending_action.action_id') end);
            create table if not exists cognitive_calls (
                request_id text primary key, task_id integer not null, layer text not null,
                fault text not null, event_key text not null, started real not null,
                outcome text not null, tokens integer, cost_usd real,
                input_tokens integer, output_tokens integer,
                provider text, requested_model text, model text, http_status integer,
                ttft_ms real, elapsed_ms real, candidate_id text
            );
            create index if not exists cognitive_task_calls on cognitive_calls(task_id, fault, started);
            create table if not exists recovery_experiences (
                task_id integer not null, action_id text not null, outcome text not null,
                version integer not null, context text not null, candidate text not null,
                evidence text not null, recorded real not null, expires real not null,
                primary key(task_id, action_id, outcome)
            );
            create index if not exists recovery_context on recovery_experiences(context, version, expires);
            create index if not exists waiting_runs on tasks(id) where status='queued';
            create table if not exists run_queue_control (
                id integer primary key check(id=1), paused integer not null default 0, owner_id integer
            );
            insert or ignore into run_queue_control(id) values(1);
            create table if not exists run_queue_requests (request_id text primary key, task_id integer not null);
            create table if not exists goal_requests (
                scope text not null, request_id text not null, task_id integer not null,
                primary key(scope, request_id)
            );
            """
        )
        additions = {"input_tokens": "integer", "output_tokens": "integer", "provider": "text",
                     "requested_model": "text", "model": "text", "http_status": "integer",
                     "ttft_ms": "real", "elapsed_ms": "real", "candidate_id": "text"}
        with self._connection:
            self._connection.execute("begin immediate")
            columns = {row["name"] for row in self._connection.execute("pragma table_info(cognitive_calls)")}
            for column, sql_type in additions.items():
                if column not in columns:
                    self._connection.execute(f"alter table cognitive_calls add column {column} {sql_type}")

    @contextmanager
    def _cognitive_transaction(self):
        # 模型是可选工作；其他进程在写账本时立即走本地，别在事件循环里等 SQLite 的锁。
        previous = self._connection.execute("pragma busy_timeout").fetchone()[0]
        self._connection.execute("pragma busy_timeout=0")
        try:
            with self._connection:
                self._connection.execute("begin immediate")
                yield
        finally:
            self._connection.execute(f"pragma busy_timeout={int(previous)}")

    def admit_cognitive_call(self, task_id: int, request_id: str, layer: str, fault: str, event_key: str,
                             config: BrainConfig, *, identity: dict | None = None) -> str:
        now = time.time()
        identity = identity or {}
        # 同一数据库中并发的入口共用调用上限；未知用量不能被当作零成本放行下一次调用。
        with self._cognitive_transaction():
            totals = self.cognitive_usage(task_id)
            if totals["calls"] >= config.max_calls_per_task:
                return "call_limit"
            if config.max_reported_tokens is not None and (totals["unknown_tokens"] or totals["reported_tokens"] >= config.max_reported_tokens):
                return "token_limit_or_unknown"
            if config.max_reported_cost_usd is not None and (totals["unknown_cost"] or totals["reported_cost_usd"] >= config.max_reported_cost_usd):
                return "cost_limit_or_unknown"
            if layer == "L2":
                row = self._connection.execute(
                    "select count(*),max(started),max(event_key=?) from cognitive_calls where task_id=? and fault=?",
                    (event_key, task_id, fault)).fetchone()
                if row[2]:
                    return "duplicate"
                if row[0] >= config.max_calls_per_fault:
                    return "circuit_open"
                if row[1] is not None and now - row[1] < config.interrupt_cooldown_s:
                    return "cooldown"
            self._connection.execute(
                "insert into cognitive_calls(request_id,task_id,layer,fault,event_key,started,outcome,provider,requested_model) "
                "values(?,?,?,?,?,?,'started',?,?)",
                (request_id, task_id, layer, fault, event_key, now,
                 _cognitive_label(identity.get("provider")), _cognitive_label(identity.get("requested_model"))),
            )
        return "admitted"

    def finish_cognitive_call(self, request_id: str, outcome: str, usage: dict) -> None:
        def count(key):
            n = usage.get(key)
            return n if type(n) is int and 0 <= n < 2**62 else None
        tokens, cost = count("total_tokens"), usage.get("cost_usd")
        input_tokens, output_tokens = count("prompt_tokens"), count("completion_tokens")
        if tokens is None and input_tokens is not None and output_tokens is not None:
            tokens = input_tokens + output_tokens

        def duration(key):
            value = usage.get(key)
            return float(value) if type(value) in (float, int) and 0 <= value <= sys.float_info.max else None

        cost = float(cost) if type(cost) in (float, int) and 0 <= cost <= sys.float_info.max else None
        status = usage.get("http_status")
        status = status if type(status) is int and 100 <= status <= 599 else None
        with self._cognitive_transaction():
            self._connection.execute(
                "update cognitive_calls set outcome=?,tokens=?,cost_usd=?,input_tokens=?,output_tokens=?,model=?,"
                "http_status=?,ttft_ms=?,elapsed_ms=?,candidate_id=? where request_id=?",
                (outcome, tokens, cost, input_tokens, output_tokens, _cognitive_label(usage.get("model")),
                 status, duration("ttft_ms"), duration("elapsed_ms"), _cognitive_label(usage.get("candidate_id")), request_id),
            )

    def cognitive_usage(self, task_id: int) -> dict:
        usage = {"calls": 0, "reported_tokens": 0, "unknown_tokens": 0, "reported_cost_usd": 0.0, "unknown_cost": 0}
        rows = self._connection.execute("select tokens,cost_usd from cognitive_calls where task_id=?", (task_id,))
        # 模型汇报的累计 token 可能超过 SQLite 的 64 位整数上限。
        for tokens, cost in rows:
            usage["calls"] += 1
            usage["reported_tokens"] += tokens or 0
            usage["unknown_tokens"] += tokens is None
            usage["reported_cost_usd"] += cost or 0
            usage["unknown_cost"] += cost is None
        return usage

    def record_experience(self, task_id: int, action_id: str, outcome: str, version: int,
                          context: str, candidate: str, evidence: dict, ttl_s: float, *, terminal: bool = False) -> None:
        now = time.time()
        values = (task_id, action_id, outcome, version, context, candidate, json.dumps(evidence, ensure_ascii=False), now, now + ttl_s)
        with self._connection:
            if terminal:
                # 重启后再次收到回执时，同一次恢复只能保留第一份原目标结论。
                self._connection.execute(
                    "insert or ignore into recovery_experiences select ?,?,?,?,?,?,?,?,? "
                    "where not exists (select 1 from recovery_experiences where task_id=? and action_id=? and version=? "
                    "and outcome in ('success','failure'))", (*values, task_id, action_id, version),
                )
            else:
                self._connection.execute("insert or ignore into recovery_experiences values (?,?,?,?,?,?,?,?,?)", values)

    def recovery_experiences(self, context: str, version: int, limit: int = 20) -> list[dict]:
        rows = self._connection.execute(
            "select * from recovery_experiences where context=? and version=? and expires>? "
            "order by recorded desc limit ?", (context, version, time.time(), limit))
        return [{**dict(row), "evidence": json.loads(row["evidence"])} for row in rows]

    def create_task(self, objective: str, stage: str = "S0", *, initial_goal_state: dict[str, Any] | None = None,
                    queued: bool = False, request_id: str | None = None) -> Task:
        now = time.time()
        with self._connection:
            if request_id is not None:
                self._connection.execute("begin immediate")
                scope = "run_queue" if queued else stage
                task = self.find_requested_task(request_id, scope=scope)
                if task is not None:
                    stored = self.load_goal_state(task.id) or {}
                    initial = initial_goal_state or {}
                    old_key = (stored.get("budget") or {}).get("mode") if queued else stored.get("request")
                    new_key = (initial.get("budget") or {}).get("mode") if queued else initial.get("request")
                    if task.stage != stage or old_key != new_key:
                        raise ValueError("request_id 已用于另一项任务")
                    return task
            cursor = self._connection.execute(
                "insert into tasks (objective, stage, status, created_at, updated_at) "
                "values (?, ?, ?, ?, ?)",
                (objective, stage, "queued" if queued else "active", now, now),
            )
            if request_id is not None:
                if queued:
                    self._connection.execute("insert into run_queue_requests values(?,?)", (request_id, cursor.lastrowid))
                else:
                    self._connection.execute("insert into goal_requests values(?,?,?)", (stage, request_id, cursor.lastrowid))
            if initial_goal_state is not None:
                self._connection.execute(
                    "insert into goal_states (task_id, payload, updated_at) values (?, ?, ?)",
                    (cursor.lastrowid, json.dumps(initial_goal_state, ensure_ascii=False), now),
                )
        return self.get_task(int(cursor.lastrowid))

    def find_requested_task(self, request_id: str, *, scope: str = "run_queue") -> Task | None:
        if scope == "run_queue":
            row = self._connection.execute("select task_id from run_queue_requests where request_id=?", (request_id,)).fetchone()
        else:
            row = self._connection.execute(
                "select task_id from goal_requests where scope=? and request_id=?", (scope, request_id)
            ).fetchone()
        return self.get_task(row[0]) if row else None

    def has_queued_runs(self) -> bool:
        return self._connection.execute("select 1 from tasks where status='queued' limit 1").fetchone() is not None

    def run_queue(self) -> dict:
        paused = self._connection.execute("select paused from run_queue_control where id=1").fetchone()[0]
        rows = self._connection.execute("select id,stage,objective,created_at from tasks where status='queued' order by id")
        return {"paused": bool(paused), "tasks": [dict(r) for r in rows]}

    def pause_run_queue(self, paused: bool) -> None:
        with self._connection:
            self._connection.execute("update run_queue_control set paused=? where id=1", (int(paused),))

    def running_queue_owner(self) -> int | None:
        row = self._connection.execute("select owner_id from run_queue_control where id=1 and paused=0").fetchone()
        return row[0] if row else None

    def cancel_queued_run(self, task_id: int) -> None:
        with self._connection:
            self._connection.execute("begin immediate")
            task = self.get_task(task_id)
            if task.status == "queue_cancelled":
                return
            if task.status != "queued":
                raise ValueError("只有等待调度的任务可以退出队列")
            self._set_queued_status(task.id, "queue_cancelled")

    def _set_queued_status(self, task_id: int, status: str) -> None:
        now = time.time()
        self._connection.execute("update tasks set status=?,updated_at=? where id=?", (status, now, task_id))
        goal = self.load_goal_state(task_id)
        if goal is not None:
            goal["status"] = status
            self._connection.execute("update goal_states set payload=?,updated_at=? where task_id=?",
                                     (json.dumps(goal, ensure_ascii=False), now, task_id))

    def claim_queued_run(self) -> Task | None:
        with self._connection:
            self._connection.execute("begin immediate")
            gate = self._connection.execute("select paused, t.status from run_queue_control q left join tasks t on t.id=q.owner_id where q.id=1").fetchone()
            if gate[0] or gate[1] not in {None, "done", "blocked", "failed", "cancelled"}:
                return None
            row = self._connection.execute("select id from tasks where status='queued' order by id limit 1").fetchone()
            if not row:
                return None
            self._set_queued_status(row[0], "active")
            self._connection.execute("update run_queue_control set owner_id=? where id=1", (row[0],))
        return self.get_task(row[0])

    def get_task(self, task_id: int) -> Task:
        row = self._connection.execute("select * from tasks where id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务不存在: {task_id}")
        return Task(
            id=row["id"],
            objective=row["objective"],
            stage=row["stage"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def latest_active(self) -> Task | None:
        row = self._connection.execute(
            "select * from tasks where status = 'active' order by id desc limit 1"
        ).fetchone()
        if row is None:
            return None
        return Task(
            id=row["id"],
            objective=row["objective"],
            stage=row["stage"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def latest_task(self, *, dispatched_only: bool = False, stage: str | None = None) -> Task | None:
        clauses = []
        if dispatched_only:
            clauses.append("status not in ('queued','queue_cancelled')")
        if stage is not None:
            clauses.append("stage=?")
        where = " where " + " and ".join(clauses) if clauses else ""
        row = self._connection.execute(
            "select id from tasks" + where + " order by updated_at desc, id desc limit 1",
            (stage,) if stage is not None else (),
        ).fetchone()
        return self.get_task(row[0]) if row else None

    def latest_resumable(self) -> Task | None:
        row = self._connection.execute(
            "select * from tasks where status in ('active', 'cancelled', 'blocked', 'failed', 'dead', 'disconnected', 'unknown') "
            "order by case status when 'active' then 0 else 1 end, updated_at desc, id desc limit 1"
        ).fetchone()
        if row is None:
            return None
        return Task(
            id=row["id"],
            objective=row["objective"],
            stage=row["stage"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def latest_shelter_hint(self) -> dict[str, Any] | None:
        """从最近的目标观察中找可校验的庇护所坐标提示。"""
        rows = self._connection.execute(
            "select goal_states.payload, tasks.stage, tasks.status, "
            "goal_states.task_id = (select max(id) from tasks) as latest_task "
            "from goal_states left join tasks on tasks.id = goal_states.task_id "
            "order by goal_states.updated_at desc, goal_states.task_id desc"
        ).fetchall()
        dimensions = {
            "overworld": "overworld",
            "minecraft:overworld": "overworld",
            "the_nether": "the_nether",
            "minecraft:the_nether": "the_nether",
            "nether": "the_nether",
            "the_end": "the_end",
            "minecraft:the_end": "the_end",
            "end": "the_end",
        }
        for row in rows:
            payload = json.loads(row["payload"])
            observation = payload.get("last_observation")
            if not isinstance(observation, dict):
                continue
            latest = observation
            # 建棚回执可能在下一次规划观察之前触发暂停。恢复时采用同一会话中更新的实测棚址。
            for action in reversed(payload.get("action_history") or []):
                if action.get("tool") != "make_shelter" or action.get("receipt_confirmed") is not True:
                    continue
                end = (action.get("result_data") or {}).get("observation") or {}
                if (end.get("session_id") and end["session_id"] == observation.get("session_id") == action.get("session_id")
                        and isinstance(observation.get("revision"), int) and isinstance(end.get("revision"), int)
                        and isinstance(action.get("revision"), int) and end["revision"] > max(observation["revision"], action["revision"])
                        and (end.get("shelter") or {}).get("position")):
                    observation = end
                    break
            dimension = dimensions.get(str(observation.get("dimension") or "").strip().lower())
            shelter = observation.get("shelter")
            if not dimension or not isinstance(shelter, dict):
                continue
            position = shelter.get("position")
            if not isinstance(position, dict):
                continue
            coordinates: dict[str, int] = {}
            valid = True
            for axis in "xyz":
                value = position.get(axis)
                if isinstance(value, bool):
                    valid = False
                    break
                try:
                    numeric = float(value)
                except (TypeError, ValueError):
                    valid = False
                    break
                if not math.isfinite(numeric) or not numeric.is_integer():
                    valid = False
                    break
                if axis == "y":
                    if not -64 <= numeric <= 320:
                        valid = False
                        break
                elif abs(numeric) > 30_000_000:
                    valid = False
                    break
                coordinates[axis] = int(numeric)
            raw_size = shelter.get("size")
            if isinstance(raw_size, bool):
                continue
            try:
                numeric_size = float(raw_size)
            except (TypeError, ValueError):
                continue
            if not valid or not math.isfinite(numeric_size) or not numeric_size.is_integer():
                continue
            size = int(numeric_size)
            if size not in {3, 4, 5}:
                continue
            hint = {"position": coordinates, "size": size, "dimension": dimension}
            flood_world = _flooded_shelter_world(row, payload, latest, hint)
            if flood_world is not None:
                hint["flood_world_id"] = flood_world
            return hint
        return None

    def set_status(self, task_id: int, status: str, stage: str | None = None) -> None:
        if stage is None:
            self._connection.execute(
                "update tasks set status = ?, updated_at = ? where id = ?",
                (status, time.time(), task_id),
            )
        else:
            self._connection.execute(
                "update tasks set status = ?, stage = ?, updated_at = ? where id = ?",
                (status, stage, time.time(), task_id),
            )
        self._connection.commit()

    def add_step(
        self,
        task_id: int,
        position: int,
        description: str,
        tool: str = "",
        arguments: dict[str, Any] | None = None,
    ) -> Step:
        cursor = self._connection.execute(
            "insert into steps (task_id, position, description, tool, arguments) "
            "values (?, ?, ?, ?, ?)",
            (task_id, position, description, tool, json.dumps(arguments or {}, ensure_ascii=False)),
        )
        self._connection.commit()
        return self.get_step(int(cursor.lastrowid))

    def get_step(self, step_id: int) -> Step:
        row = self._connection.execute("select * from steps where id = ?", (step_id,)).fetchone()
        if row is None:
            raise KeyError(f"步骤不存在: {step_id}")
        return Step(
            id=row["id"],
            task_id=row["task_id"],
            position=row["position"],
            description=row["description"],
            tool=row["tool"],
            arguments=json.loads(row["arguments"]),
            status=row["status"],
            result=row["result"],
        )

    def finish_step(self, step_id: int, status: str, result: str = "") -> None:
        self._connection.execute(
            "update steps set status = ?, result = ? where id = ?",
            (status, result, step_id),
        )
        self._connection.commit()

    def steps(self, task_id: int) -> list[Step]:
        rows = self._connection.execute(
            "select id from steps where task_id = ? order by position, id", (task_id,)
        ).fetchall()
        return [self.get_step(row["id"]) for row in rows]

    def save_checkpoint(
        self, task_id: int, cursor: int, payload: dict[str, Any] | None = None
    ) -> None:
        self._connection.execute(
            "insert into checkpoints (task_id, cursor, payload, updated_at) "
            "values (?, ?, ?, ?) on conflict(task_id) do update set "
            "cursor = excluded.cursor, payload = excluded.payload, updated_at = excluded.updated_at",
            (task_id, cursor, json.dumps(payload or {}, ensure_ascii=False), time.time()),
        )
        self._connection.commit()

    def load_checkpoint(self, task_id: int) -> dict[str, Any] | None:
        row = self._connection.execute(
            "select * from checkpoints where task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return {"cursor": row["cursor"], "payload": json.loads(row["payload"])}

    def resume_cursor(self, task_id: int) -> int:
        checkpoint = self.load_checkpoint(task_id)
        return int(checkpoint["cursor"]) if checkpoint else 0

    def save_goal_state(self, task_id: int, payload: dict[str, Any], *, task_status: str | None = None,
                        action_outcome: tuple[str, dict] | None = None, action_started: dict | None = None) -> bool:
        if action_started is not None:
            action_id = action_started.get("action_id")
            pending = payload.get("pending_action")
            if (action_outcome or not action_id or not isinstance(pending, dict)
                    or pending.get("action_id") != action_id or payload.get("status") != "active"):
                raise ValueError("派发事件与在途动作不符")
        return self._persist_goal(task_id, payload, task_status, action_outcome, action_started)

    def _persist_goal(self, task_id: int, payload: dict[str, Any], task_status: str | None,
                      action_outcome: tuple[str, dict] | None = None, action_started: dict | None = None) -> bool:
        now = time.time()
        with self._connection:
            if action_outcome:
                # 同一回执的效果和去重记录一起提交。重复事务不能覆盖已推进的账本。
                self._connection.execute("begin immediate")
                action_id = action_outcome[1].get("action_id")
                if action_id and self.has_action_outcome(task_id, action_id):
                    return False
            self._connection.execute(
                "insert into goal_states (task_id, payload, updated_at) values (?, ?, ?) "
                "on conflict(task_id) do update set payload=excluded.payload, updated_at=excluded.updated_at",
                (task_id, json.dumps(payload, ensure_ascii=False), now),
            )
            if task_status is not None:
                self._connection.execute(
                    "update tasks set status=?, updated_at=? where id=? and status<>?",
                    (task_status, now, task_id, task_status),
                )
            for event, evidence in (payload.get("verified_goal_events") or {}).items():
                if not self.has_event(task_id, "goal_event", event):
                    self._connection.execute(
                        "insert into events (task_id,kind,payload,created_at) values (?,'goal_event',?,?)",
                        (task_id, json.dumps({"event": event, **evidence}, ensure_ascii=False), now),
                    )
            if action_started is not None:
                self._connection.execute(
                    "insert into events (task_id,kind,payload,created_at) values (?,'goal_action_started',?,?)",
                    (task_id, json.dumps(action_started, ensure_ascii=False), now),
                )
            if action_outcome:
                kind, evidence = action_outcome
                if evidence.get("action_id"):
                    self._connection.execute("insert into events (task_id,kind,payload,created_at) values (?,?,?,?)",
                                             (task_id, kind, json.dumps(evidence, ensure_ascii=False), now))
        return True

    def has_action_outcome(self, task_id: int, action_id: str) -> bool:
        return self._connection.execute(
            "select 1 from events where task_id=? and kind in ('goal_action_finished', 'goal_action_recovered') "
            "and json_extract(payload,'$.action_id')=? limit 1", (task_id, action_id),
        ).fetchone() is not None

    def task_with_pending_action(self, action_id: str) -> int | None:
        row = self._connection.execute(
            "select task_id from goal_states where "
            "(case when json_valid(payload) then json_extract(payload, '$.pending_action.action_id') end)=?",
            (action_id,),
        ).fetchone()
        return int(row[0]) if row else None

    def last_death_observation(self, task_id: int) -> dict[str, Any]:
        row = self._connection.execute(
            "select payload from events where task_id=? and kind='player_death' order by id desc limit 1",
            (task_id,),
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def load_goal_state(self, task_id: int) -> dict[str, Any] | None:
        row = self._connection.execute(
            "select payload from goal_states where task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload"])

    def latest_s5_portal_checkpoint(self, excluding_task: int) -> tuple[int, dict[str, Any]] | None:
        rows = self._connection.execute(
            "select goal_states.task_id, payload from goal_states join tasks on tasks.id = goal_states.task_id "
            "where tasks.stage = 'S5' and goal_states.task_id != ? order by goal_states.updated_at desc, goal_states.task_id desc",
            (excluding_task,),
        )
        for row in rows:
            checkpoint = json.loads(row["payload"]).get("s5_portal_checkpoint")
            if isinstance(checkpoint, dict) and checkpoint.get("schema_version") == 1:
                return int(row["task_id"]), checkpoint
        return None

    def complete_goal(self, task_id: int, payload: dict[str, Any]) -> None:
        """在同一 SQLite 事务中提交目标终态和任务终态。"""
        self._persist_goal(task_id, payload, "done")

    def log_event(self, task_id: int, kind: str, payload: dict[str, Any] | None = None) -> None:
        self._connection.execute(
            "insert into events (task_id, kind, payload, created_at) values (?, ?, ?, ?)",
            (task_id, kind, json.dumps(payload or {}, ensure_ascii=False), time.time()),
        )
        self._connection.commit()

    def events(self, task_id: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            "select * from events where task_id = ? order by id desc limit ?",
            (task_id, limit),
        ).fetchall()
        return [
            {
                "kind": row["kind"],
                "payload": json.loads(row["payload"]),
                "created_at": row["created_at"],
            }
            for row in reversed(rows)
        ]

    def completed_goal_events(self, task_id: int) -> set[str]:
        rows = self._connection.execute(
            "select payload from events where task_id = ? and kind = 'goal_event'",
            (task_id,),
        )
        completed = set()
        for row in rows:
            value = (json.loads(row["payload"]) or {}).get("event")
            if value:
                completed.add(str(value))
        return completed

    def has_event(self, task_id: int, kind: str, event: str) -> bool:
        rows = self._connection.execute(
            "select payload from events where task_id = ? and kind = ? order by id desc",
            (task_id, kind),
        )
        return any(json.loads(row["payload"]).get("event") == event for row in rows)

    def dashboard_stage_task(self, stage: str, current: int | None) -> dict | None:
        row = self._connection.execute(
            "select id, stage, status, created_at, updated_at from tasks "
            "where id=? and stage=?", (current, stage),
        ).fetchone()
        if row is None:
            row = self._connection.execute(
                "select id, stage, status, created_at, updated_at from tasks "
                "where stage=? and status not in ('queued','queue_cancelled') "
                "order by updated_at desc, id desc limit 1", (stage,),
            ).fetchone()
        if row is None:
            return None
        view = dict(row)
        # 只取看板需要的字段，避免发送整个动作历史。
        goal = self._connection.execute(
            "select json_extract(payload,'$.status') status, "
            "json_extract(payload,'$.detail') detail, json_extract(payload,'$.block_reason') reason, "
            "json_extract(payload,'$.autonomy.phase') phase, "
            "json_extract(payload,'$.night_required') night_required, "
            "json_extract(payload,'$.sleep_confirmed') sleep_confirmed, "
            "json_extract(payload,'$.guarded_night_confirmed') guarded_night_confirmed, "
            "case when json_extract(payload,'$.status')='done' "
            "then json_extract(payload,'$.last_observation') end last_observation "
            "from goal_states where task_id=?", (view["id"],),
        ).fetchone()
        view["last_observation"] = None
        if goal:
            view.update({key: goal[key] for key in ("status", "detail", "reason", "phase") if goal[key] is not None})
            if goal["last_observation"]:
                view["last_observation"] = json.loads(goal["last_observation"])
            for key in ("night_required", "sleep_confirmed", "guarded_night_confirmed"):
                if goal[key] is not None:
                    view[key] = bool(goal[key])
        return view

    def dashboard_events(self, task_id: int, *, limit: int, cognitive: bool = False,
                         request_id: str | None = None) -> list[dict]:
        extra = "and kind glob 'cognitive_*' " if cognitive else ""
        values: tuple = (task_id,)
        if request_id is not None:
            extra += "and json_extract(payload, '$.request_id')=? "
            values += (request_id,)
        rows = self._connection.execute(
            "select id, task_id, kind, payload, created_at from events where task_id=? "
            + extra + "order by id desc limit ?", (*values, limit),
        ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in reversed(rows)]

    def dashboard_calls(self, task_id: int, limit: int = 8) -> list[dict]:
        rows = self._connection.execute(
            "select * from cognitive_calls where task_id=? order by started desc, request_id desc limit ?",
            (task_id, limit),
        ).fetchall()
        # 兼容旧账本以及提供者没有回传的字段。
        keys = ("request_id", "layer", "fault", "event_key", "started", "outcome", "tokens", "cost_usd",
                "input_tokens", "output_tokens", "provider", "requested_model", "model", "http_status",
                "ttft_ms", "elapsed_ms", "candidate_id")
        return [{key: row.get(key) for key in keys} for row in map(dict, rows)]

    def dashboard_resource_outcomes(self, task_id: int, request_id: str, limit: int = 8) -> list[dict]:
        rows = self._connection.execute(
            "select action_id, outcome, evidence from recovery_experiences where task_id=? "
            "and outcome in ('success','failure') "
            "and json_extract(evidence, '$.scope')='original_resource' "
            "and json_extract(evidence, '$.request_id')=? order by recorded desc limit ?",
            (task_id, request_id, limit),
        ).fetchall()
        return [{**dict(row), "evidence": json.loads(row["evidence"])} for row in rows]

    def close(self) -> None:
        self._connection.close()
