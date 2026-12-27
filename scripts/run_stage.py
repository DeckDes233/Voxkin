# 在固定 seed 的评测服务器上重复跑一个阶段，统计成功率与用时。
# 用法：.\.venv\Scripts\python.exe scripts\run_stage.py --stage S0 --runs 10
# 脚本重置评测世界、重启 Paper、按难度设置世界规则，然后通过 /api/run/start
# 触发阶段并轮询 /api/run/status。自然自适应连跑由 Studio 的连续生存入口调度。
# 每次运行的原始 JSONL 留在 runs/，
# 汇总写到 runs/registry/。

from __future__ import annotations

import argparse
import copy
import hashlib
import math
import re
import sqlite3
import json
import os
import shutil
import secrets
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from statistics import median
from urllib.parse import urlsplit

import yaml

from voxkin.agent.goals import HARD_GOAL_BUDGET_REASONS, hard_goal_budget_exhausted, is_goal_budget_paused

ROOT = Path(__file__).resolve().parent.parent
DESCRIPTION = "在固定 seed 的评测服务器上重复跑一个阶段，统计成功率与用时"
_ENV_JAVA = os.environ.get("MINECRAFT_RUNTIME_JAVA", "").strip()
DEFAULT_JAVA = (
    Path(_ENV_JAVA)
    if _ENV_JAVA
    else Path.home() / "AppData/Roaming/.minecraft/runtime/java-runtime-delta/bin/java.exe"
)
DEFAULT_NODE = os.environ.get("VOXKIN_NODE", "").strip() or shutil.which("node") or "node"
PROTECTED_SERVER_NAMES = {"server", "eval_server", "runtime", "craft_test_server"}
ISOLATED_GAME_PORT = 25666
ISOLATED_RCON_PORT = 25676
ISOLATED_STUDIO_PORT = 8766
BRIDGE_RESTART_BASE_BACKOFF_S = 0.5
BRIDGE_RESTART_MAX_BACKOFF_S = 5.0
NATURAL_CLAIM = "natural_stage_run"
STAGE_FINISH_GRACE_S = 30.0
STAGE_STOP_TIMEOUT_S = 15.0
SURVIVAL_STATUS_PATH = "/api/run/status?view=survival"
SURVIVAL_STAGES = tuple(f"S{i}" for i in range(7))
EXPLORE_FIXTURE_STAGE = "G2-Explore"
EXPLORE_DIRECTIONS = {
    "east": {"x": 1, "z": 0}, "west": {"x": -1, "z": 0},
    "north": {"x": 0, "z": -1}, "south": {"x": 0, "z": 1},
}
EXPLORE_CANCEL_WATCH_S = 6.0
_bridge_poll_deadline: ContextVar[float] = ContextVar("bridge_poll_deadline", default=math.inf)


def _bridge_poll_remaining() -> float:
    deadline = _bridge_poll_deadline.get()
    return deadline if deadline == math.inf else deadline - time.monotonic()


def rcon(host: str, port: int, password: str, command: str, timeout: float = 10.0) -> str:
    """发送一条 RCON 命令并返回文本输出。"""

    with socket.create_connection((host, port), timeout=timeout) as sock:
        def send(request_id: int, kind: int, body: str) -> None:
            payload = struct.pack("<ii", request_id, kind) + body.encode("utf-8") + b"\x00\x00"
            sock.sendall(struct.pack("<i", len(payload)) + payload)

        def read_exact(size: int) -> bytearray:
            data = bytearray()
            while len(data) < size:
                chunk = sock.recv(size - len(data))
                if not chunk:
                    raise OSError("RCON 响应未传完就关闭了连接")
                data.extend(chunk)
            return data

        def read() -> tuple[int, int, str]:
            length = struct.unpack("<i", read_exact(4))[0]
            if length < 10:
                raise OSError("RCON 响应长度无效")
            data = read_exact(length)
            request_id, kind = struct.unpack_from("<ii", data)
            return request_id, kind, data[8:-2].decode("utf-8", errors="replace")

        send(1, 3, password)
        read()
        send(2, 2, command)
        return read()[2]


def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_json(url: str, payload: dict | None = None, timeout: float = 10.0) -> dict:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    deadline = time.monotonic() + timeout
    last_error: Exception = TimeoutError("Studio 请求达到时限")
    # 写请求的响应丢失时，服务端可能已接收动作。只重试读取。
    attempts = 3 if payload is None else 1
    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with urllib.request.urlopen(request, timeout=remaining) as response:
                raw = response.read().decode("utf-8")
            if time.monotonic() > deadline:
                raise TimeoutError("Studio 响应超过请求时限")
            return json.loads(raw) if raw else {}
        except (OSError, json.JSONDecodeError) as error:
            last_error = error
            if attempt + 1 < attempts:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))
    raise last_error


def log_dir(args: argparse.Namespace | None = None) -> Path:
    isolated_dir = getattr(args, "isolated_studio_dir", None) if args else None
    target = Path(isolated_dir) / "logs" if isolated_dir else ROOT / "work/logs"
    target.mkdir(parents=True, exist_ok=True)
    return target


def studio_endpoint(studio: str) -> tuple[str, int]:
    parsed = urlsplit(studio)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SystemExit("Studio 地址必须是有效的 http(s) URL")
    return parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def rooted_path(value: Path) -> Path:
    expanded = value.expanduser()
    return expanded if expanded.is_absolute() else ROOT / expanded


def validate_isolated_paths(source: Path, target: Path) -> tuple[Path, Path]:
    mc_root = (ROOT / "work/mc").resolve()
    resolved_source = rooted_path(source).resolve()
    resolved_target = rooted_path(target).resolve()
    if not resolved_target.is_relative_to(mc_root) or resolved_target == mc_root:
        raise SystemExit("隔离目标必须位于仓库 work/mc/ 目录内")
    protected = [mc_root / name for name in PROTECTED_SERVER_NAMES]
    if any(resolved_target == item or item in resolved_target.parents for item in protected):
        raise SystemExit("隔离目标不能是受保护的原始服务器目录或其子目录")
    if resolved_source == resolved_target:
        raise SystemExit("隔离目标必须与源服务器不同")
    if resolved_target.is_relative_to(resolved_source) or resolved_source.is_relative_to(resolved_target):
        raise SystemExit("隔离源与目标不能互相包含")
    if not resolved_source.is_dir() or resolved_source == mc_root:
        raise SystemExit("显式指定的源服务器目录不存在")
    if resolved_target.exists():
        raise SystemExit("隔离目标已存在；为避免覆盖，不会继续")
    return resolved_source, resolved_target


def validate_isolated_ports(game_port: int, rcon_port: int, studio_port: int) -> None:
    ports = (game_port, rcon_port, studio_port)
    if any(port < 1 or port > 65535 for port in ports):
        raise SystemExit("隔离模式端口必须在 1-65535 范围内")
    if len(set(ports)) != len(ports):
        raise SystemExit("隔离服务器、RCON 与 Studio 必须使用三个不同端口")
    if set(ports) & {25565, 25566, 25576, 8765}:
        raise SystemExit("隔离端口不能复用常规 Minecraft、评测、RCON 或 Studio 端口")
    for port in ports:
        if port_open("127.0.0.1", port):
            raise SystemExit(f"隔离端口 {port} 已被占用")


def configure_server_properties(
    server_dir: Path, game_port: int, rcon_port: int, password: str, *, natural_seed: str | None = None
) -> None:
    path = server_dir / "server.properties"
    if not path.is_file():
        raise SystemExit("源服务器缺少 server.properties，无法安全配置隔离端口")
    values = {
        "server-port": str(game_port),
        "server-ip": "127.0.0.1",
        "enable-rcon": "true",
        "rcon.port": str(rcon_port),
        "rcon.password": password,
        "rcon.ip": "127.0.0.1",
    }
    if natural_seed is not None:
        values.update({"level-name": "world", "level-seed": natural_seed, "gamemode": "survival",
                       "difficulty": "normal", "enable-command-block": "false", "hardcore": "false",
                       "online-mode": "false"})
    lines = [] if natural_seed is not None else path.read_text(encoding="utf-8").splitlines()
    updated: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = line.partition("=")[0].strip()
        if key in values:
            if key not in seen:
                updated.append(f"{key}={values[key]}")
                seen.add(key)
        else:
            updated.append(line)
    for key, value in values.items():
        if key not in seen:
            updated.append(f"{key}={value}")
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def read_natural_seed(source: Path, node: str) -> str:
    properties = dict(line.split("=", 1) for line in
                      (source / "server.properties").read_text(encoding="utf-8").splitlines() if "=" in line)
    name = properties.get("level-name", "world").strip()
    if not name or Path(name).name != name or name in {".", ".."}:
        raise SystemExit("源服务器的 level-name 必须是单一目录名")
    level = source / name / "level.dat"
    if not level.is_file():
        seed = properties.get("level-seed", "").strip()
        if not seed:
            raise SystemExit("源服务器没有世界种子，需有效 level.dat 或 level-seed")
        return seed
    script = (
        "const nbt=require('prismarine-nbt');"
        "nbt.parse(require('fs').readFileSync(process.argv[1])).then(result=>{"
        "const seed=nbt.simplify(result.parsed).Data?.WorldGenSettings?.seed;"
        "if(seed==null)process.exitCode=1;else process.stdout.write(String(seed));"
        "}).catch(()=>{process.exitCode=1});"
    )
    try:
        result = subprocess.run([node, "-e", script, str(level)], cwd=ROOT / "bridge",
                                capture_output=True, text=True, check=True, timeout=15,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        seed = result.stdout.strip()
        if seed != str(int(seed)) or not -(2**63) <= int(seed) < 2**63:
            raise ValueError
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SystemExit("无法读取源世界的实际种子；检查 level.dat 与 bridge 的 npm 依赖") from None
    return seed


def create_isolated_studio_config(
    studio_dir: Path, studio_port: int, runtime_dir: Path | None = None, *,
    natural: bool = False, player_idle: bool = False,
) -> Path:
    source = ROOT / "config/voxkin.yaml"
    if natural and not source.is_file():
        source = ROOT / "config/voxkin.example.yaml"
    if not source.is_file():
        raise SystemExit("找不到隔离 Studio 的基础配置")
    config = copy.deepcopy(yaml.safe_load(source.read_text(encoding="utf-8")) or {})
    if not isinstance(config, dict):
        raise SystemExit("config/voxkin.yaml 格式无效")
    llm = config.setdefault("llm", {})
    if isinstance(llm, dict):
        llm.pop("api_key", None)
        llm.pop("headers", None)
    server = config.setdefault("server", {})
    server.update({"host": "127.0.0.1", "port": studio_port})
    memory = config.setdefault("memory", {})
    memory["enabled"] = False
    audio = config.setdefault("audio", {})
    if isinstance(audio, dict):
        audio["output"] = "wav_dir"
        audio["wav_dir"] = str(((runtime_dir or studio_dir) / "audio_out").resolve())
    tts = config.get("tts", {})
    if natural:
        tts = {"engine": "silent", "manage_service": False}
        config["tts"] = tts
    if player_idle:
        config.setdefault("interaction", {})["player_idle_enabled"] = True
    if isinstance(tts, dict):
        reference = tts.get("reference_audio")
        if reference and not Path(reference).is_absolute():
            tts["reference_audio"] = str((ROOT / reference).resolve())
    studio_dir.mkdir(parents=True, exist_ok=True)
    target = studio_dir / "voxkin.yaml"
    target.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target



def _latest_survival_plan_contains(connection: sqlite3.Connection, stage: str, task_id: int) -> bool:
    if not any(column[1] == "updated_at" for column in connection.execute("PRAGMA table_info(tasks)")):
        return False
    latest = connection.execute(
        "SELECT tasks.id, tasks.stage, goal_states.payload FROM tasks "
        "LEFT JOIN goal_states ON goal_states.task_id = tasks.id "
        "WHERE tasks.status NOT IN ('queued', 'queue_cancelled') "
        "ORDER BY tasks.updated_at DESC, tasks.id DESC LIMIT 1"
    ).fetchone()
    if latest is None:
        return False
    latest_id, latest_stage, payload = latest
    try:
        goal = json.loads(payload) if payload is not None else None
    except (TypeError, json.JSONDecodeError):
        return False
    if (not isinstance(goal, dict) or latest_stage not in SURVIVAL_STAGES
            or goal.get("goal_id") != f"stage:{latest_stage.lower()}"):
        return False
    plan = goal.get("survival_plan")
    if not isinstance(plan, dict) or plan.get("start_stage") not in SURVIVAL_STAGES:
        return False
    tasks = plan.get("tasks")
    if not isinstance(tasks, dict):
        return False
    active_id = tasks.get(latest_stage, latest_id)
    if type(active_id) is not int or active_id != latest_id:
        return False
    planned_id = tasks.get(stage, latest_id if stage == latest_stage else None)
    return type(planned_id) is int and planned_id == task_id


def continuation_manifest(server: Path, task_id: int, *, natural: bool = False) -> dict:
    db = server / ".voxkin-studio/data/tasks.db"
    world = server / "world"
    if not db.is_file() or not world.is_dir() or not (world / "level.dat").is_file():
        raise SystemExit("续跑来源缺少世界或任务数据库")
    if natural:
        dimensions = ("world", "world_nether", "world_the_end")
        if db.resolve() != db or any(db.with_name(db.name + suffix).exists() for suffix in ("-wal", "-journal")):
            raise SystemExit("自然续跑数据库必须在来源内且已完成检查点")
        if any((server / name).resolve() != server / name or not (server / name / "level.dat").is_file()
               for name in dimensions):
            raise SystemExit("自然续跑来源缺少三界存档")
        if not any(path.is_file() for path in (world / "playerdata").glob("*.dat")):
            raise SystemExit("自然续跑来源缺少玩家存档")
    connection = sqlite3.connect(db.resolve().as_uri() + ("?mode=ro&immutable=1" if natural else "?mode=ro"), uri=True)
    try:
        row = connection.execute("SELECT stage, status FROM tasks WHERE id=?", (task_id,)).fetchone()
        goal_row = connection.execute("SELECT payload FROM goal_states WHERE task_id=?", (task_id,)).fetchone()
        stages = {f"S{i}" for i in range(7)} if natural else {"S3"}
        if not row or row[0] not in stages or not goal_row:
            raise SystemExit("续跑 task 必须是来源中已有的阶段目标")
        goal = json.loads(goal_row[0])
        budget_mode = (goal.get("budget") or {}).get("mode", "acceptance")
        resumable = {"paused_by_user", "disconnected", "preempted", "recovering", "waiting"}
        if natural:
            resumable.add("active")
            block_reason = goal.get("block_reason")
            if (row[1] == "blocked" and goal.get("status") == "blocked" and block_reason
                    and block_reason not in HARD_GOAL_BUDGET_REASONS):
                # 路况或方法挂起可经同一任务重新核验。动作和时限上限单独校验。
                resumable.add("blocked")
            pending = goal.get("pending_action")
            if (row[1] == "failed" and goal.get("status") == "failed"
                    and (goal.get("recovery") or {}).get("reason") == "supervisor_failure"
                    and isinstance(pending, dict) and pending.get("action_id") and pending.get("tool")
                    and pending.get("effect_class") == "replan"):
                # 调度器抛错前已持久化的可重规划动作，由同一 resume API 继续对账。
                resumable.add("failed")
        valid_task = row[1] in resumable or (row[1] == "cancelled" and goal.get("status") == "paused_by_user")
        if (goal.get("goal_id") != f"stage:{row[0].lower()}" or goal.get("status") not in resumable
                or (natural and (not valid_task or hard_goal_budget_exhausted(goal)))):
            raise SystemExit("目标状态不允许隔离续跑")
        if natural:
            current_task = connection.execute("SELECT max(id) FROM tasks").fetchone()[0]
            if current_task != task_id and (budget_mode != "adaptive" or
                                            not _latest_survival_plan_contains(connection, row[0], task_id)):
                raise SystemExit("自然续跑必须使用该世界最后一个任务，或由最新自适应生存计划确认同一任务")
        if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit("续跑任务数据库校验失败")
    finally:
        connection.close()
    def digest(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    files = {}
    for root in (server / "world", server / "world_nether", server / "world_the_end"):
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if natural and (path.is_symlink() or path.resolve() != path):
                    raise SystemExit("自然续跑存档不能引用来源之外的文件")
                if path.is_file() and path.name != "session.lock":
                    files[path.relative_to(server).as_posix()] = digest(path)
    files[".voxkin-studio/data/tasks.db"] = digest(db)
    return {"task_id": task_id, "task_status": row[1], "goal_status": goal.get("status"),
            "deadline_at": goal.get("deadline_at"), "counters": goal.get("counters"),
            "pending_action": goal.get("pending_action"), "files": files,
            **({"stage": row[0], "budget_mode": budget_mode,
                "action_budget": goal.get("budget"), "autonomy_dispatches": (goal.get("autonomy") or {}).get("dispatches", 0),
                "hard_deadline_at": (goal.get("autonomy") or {}).get("hard_deadline_at"),
                "autonomy_reason": (goal.get("autonomy") or {}).get("reason"),
                "autonomy_phase": (goal.get("autonomy") or {}).get("phase"),
                "unresolved_action": goal.get("unresolved_action"),
                "paused_at": goal.get("paused_at", goal.get("updated_at"))} if natural else {})}


def paper_saved_all_dimensions(source: Path) -> bool:
    latest = source / "logs/latest.log"
    log_path = latest if latest.is_file() else source / "logs/run_stage_console.log"
    if not log_path.is_file():
        return False
    try:
        messages = []
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.search(r"\[Server thread/INFO\]: (.*)", line)
            if match:
                messages.append(match[1])
    except OSError:
        return False
    saved: set[str] = set()
    stopping = False
    for message in messages:
        if message.startswith(("Done (", "Starting minecraft server version ")):
            stopping = False
            saved.clear()
        elif message == "Stopping server":
            stopping = True
            saved.clear()
        elif stopping and message.startswith("ThreadedAnvilChunkStorage"):
            if message.endswith("All dimensions are saved"):
                saved.update(("world", "DIM-1", "DIM1"))
            match = re.fullmatch(r"ThreadedAnvilChunkStorage \(([^)]+)\): All chunks are saved", message)
            if match:
                saved.add(match[1])
    return {"world", "DIM-1", "DIM1"} <= saved


def validate_natural_resume_source(args: argparse.Namespace) -> None:
    source, _ = validate_isolated_paths(Path(args.isolate_from), Path(args.isolate_target))
    if args.output is not None and args.output.resolve().is_relative_to(source):
        raise SystemExit("自然续跑汇总不能写入来源目录")
    if not (source / ".voxkin-studio/data/tasks.db").is_file():
        raise SystemExit("自然续跑来源缺少同目录 .voxkin-studio/data/tasks.db")
    validate_closed_world(source)
    manifest = continuation_manifest(source, args.natural_resume, natural=True)
    mode = manifest["budget_mode"]
    from voxkin.agent.goals import goal_for_stage

    goal = goal_for_stage(manifest["stage"], budget_mode=mode) if mode in {"acceptance", "adaptive"} else None
    action_key = "hard_actions" if mode == "adaptive" else "max_actions"
    action_limit = (manifest["action_budget"] or {}).get(action_key, getattr(goal.budget, action_key) if goal else None)
    counters = manifest["counters"] or {}
    used = (counters.get("actions", 0), manifest["autonomy_dispatches"])
    deadline = manifest["hard_deadline_at"] if mode == "adaptive" else manifest["deadline_at"]
    paused = is_goal_budget_paused(
        manifest["goal_status"], manifest.get("autonomy_reason"), manifest.get("autonomy_phase"),
        unresolved_action=manifest.get("unresolved_action"),
    )
    stopped = manifest["paused_at"] if paused else time.time()
    if (goal is None or type(action_limit) is not int or not all(type(n) is int and 0 <= n < action_limit for n in used)
            or not all(type(value) in (int, float) and math.isfinite(value) for value in (deadline, stopped))
            or deadline <= stopped):
        raise SystemExit("自然续跑目标没有可用的剩余预算")
    args._source_continuation_manifest = manifest
    args._planned_resume_task_id = args.natural_resume
    args.budget_mode = mode
    args.stage = manifest["stage"]


def validate_closed_world(source: Path) -> None:
    if not (source / "server.properties").is_file():
        raise SystemExit("自然续跑来源缺少 server.properties")
    properties = dict(line.split("=", 1) for line in (source / "server.properties").read_text(encoding="utf-8").splitlines()
                      if "=" in line and not line.startswith("#"))
    required = {"level-name": "world", "gamemode": "survival", "difficulty": "normal", "enable-command-block": "false"}
    if any(properties.get(key) != value for key, value in required.items()):
        raise SystemExit("自然续跑来源必须是 world、survival、normal 且关闭命令方块")
    for key, host_key in (("server-port", "server-ip"), ("rcon.port", "rcon.ip")):
        value = properties.get(key, "")
        if not value.isdecimal() or not 0 < int(value) < 65536:
            raise SystemExit("自然续跑来源的 Paper 端口配置无效")
        if port_open(properties.get(host_key) or "127.0.0.1", int(value)):
            raise SystemExit("自然续跑来源的 Paper 端口仍在监听")
    if not paper_saved_all_dimensions(source):
        raise SystemExit("自然续跑来源的最新 Paper 日志缺少正常关服及三界存盘记录")
    if any(not (source / name / "level.dat").is_file() for name in ("world", "world_nether", "world_the_end")):
        raise SystemExit("来源缺少三界存档")


def uses_natural_harness(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "natural_start", False) or getattr(args, "natural_resume", None)
                or getattr(args, "saved_world_fixture", False))


def uses_survival_scheduler(args: argparse.Namespace) -> bool:
    return getattr(args, "budget_mode", "acceptance") == "adaptive" and (
        getattr(args, "natural_resume", None) is not None
        or (getattr(args, "natural_start", False) and getattr(args, "chain_s0_s6", False))
    )


def validate_continuation_source(args: argparse.Namespace) -> None:
    source = rooted_path(Path(args.isolate_from)).resolve()
    if (source / ".voxkin-studio/data/tasks.db-wal").exists():
        raise SystemExit("续跑来源存在 SQLite WAL；先停止并确认数据库完成检查点")
    properties = (source / "server.properties").read_text(encoding="utf-8").splitlines()
    for line in properties:
        if line.startswith("server-port="):
            if port_open("127.0.0.1", int(line.split("=", 1)[1])):
                raise SystemExit("续跑来源服务器端口仍被占用，拒绝复制")
            break
    args._source_continuation_manifest = continuation_manifest(source, args.continue_task)

def prepare_isolated(args: argparse.Namespace) -> None:
    source_value = getattr(args, "isolate_from", None)
    target_value = getattr(args, "isolate_target", None)
    if not source_value or not target_value:
        raise SystemExit("隔离模式必须同时指定 --isolate-from 和 --isolate-target")
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("隔离评测只允许连接本机服务器")
    game_port = getattr(args, "isolate_port", ISOLATED_GAME_PORT)
    rcon_port = getattr(args, "isolate_rcon_port", ISOLATED_RCON_PORT)
    studio_port = getattr(args, "isolate_studio_port", ISOLATED_STUDIO_PORT)
    validate_isolated_ports(game_port, rcon_port, studio_port)
    source, target = validate_isolated_paths(Path(source_value), Path(target_value))
    if not (source / "paper.jar").is_file():
        raise SystemExit("指定的源目录不是完整 Paper 服务端目录")
    if not (source / "server.properties").is_file():
        raise SystemExit("源服务器缺少 server.properties，无法安全配置隔离端口")
    natural = getattr(args, "natural_start", False)
    natural_resume = getattr(args, "natural_resume", None)
    saved_world_fixture = getattr(args, "saved_world_fixture", False)
    if saved_world_fixture:
        if args.output is not None and args.output.resolve().is_relative_to(source):
            raise SystemExit("故障复现汇总不能写入来源目录")
        validate_closed_world(source)
    seed = read_natural_seed(source, getattr(args, "node", DEFAULT_NODE)) if natural or saved_world_fixture else None
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(f".{target.name}.preparing-{secrets.token_hex(6)}")
    try:
        if uses_natural_harness(args):
            # 复制 Paper 启动文件；存档复现带三界，只有真正续跑才带同一任务账本。
            allowed = {"paper.jar", "server.properties", "eula.txt", "cache", "libraries", "versions"}
            if natural_resume or saved_world_fixture:
                allowed.update(("world", "world_nether", "world_the_end"))
                size = (source / ".voxkin-studio/data/tasks.db").stat().st_size if natural_resume else 0
                for name in allowed:
                    path = source / name
                    contents = path.rglob("*") if path.is_dir() else (path,)
                    for entry in contents:
                        if entry.is_file():
                            size += entry.stat().st_size
                if shutil.disk_usage(target.parent).free <= size:
                    raise SystemExit("自然续跑目标磁盘空间不足以复制存档")
            shutil.copytree(source, staging, ignore=lambda folder, names:
                            set(names) - allowed if Path(folder) == source else {"session.lock"} & set(names))
            if natural_resume:
                db = Path(".voxkin-studio/data/tasks.db")
                (staging / db).parent.mkdir(parents=True)
                shutil.copy2(source / db, staging / db)
        else:
            shutil.copytree(source, staging)
        if args.rcon_password == "voxkin":
            args.rcon_password = secrets.token_urlsafe(24)
        resume_id = natural_resume or getattr(args, "continue_task", None)
        if resume_id:
            copied = continuation_manifest(staging, resume_id, natural=bool(natural_resume))
            current = continuation_manifest(source, resume_id, natural=bool(natural_resume))
            if copied != args._source_continuation_manifest or current != args._source_continuation_manifest:
                raise SystemExit("续跑复制前后来源或副本不一致")
        staging_studio_dir = staging / ".voxkin-studio"
        create_isolated_studio_config(staging_studio_dir, studio_port, target / ".voxkin-studio",
                                      natural=uses_natural_harness(args), player_idle=uses_survival_scheduler(args))
        configure_server_properties(staging, game_port, rcon_port, args.rcon_password, natural_seed=seed)
        staging.rename(target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    studio_dir = target / ".voxkin-studio"
    config_path = studio_dir / "voxkin.yaml"
    args.server_dir = str(target)
    args.port = game_port
    args.rcon_port = rcon_port
    args.studio = f"http://127.0.0.1:{studio_port}"
    args.isolated_mode = True
    args.isolated_studio_dir = studio_dir
    args.isolated_config_path = config_path
    if seed is not None:
        args.natural_seed = seed
    print(f"隔离评测副本已准备: {target}", flush=True)


def studio_launch_command(python: Path, config_path: Path) -> list[str]:
    bootstrap = (
        "import runpy,sys; from pathlib import Path; "
        "sys.path.insert(0,str(Path(sys.argv[2]).resolve().parent.parent/'src')); "
        "runpy.run_path(sys.argv[2])['serve_isolated_studio'](Path(sys.argv[1]))"
    )
    return [str(python), "-c", bootstrap, str(config_path), str(Path(__file__).resolve())]


def isolated_studio_environment(source: dict[str, str], brain_config: Path | None = None) -> dict[str, str]:
    env = dict(source)
    env.pop("VOXKIN_ISOLATED_BRAIN_CONFIG", None)
    if brain_config is None:
        for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
            env.pop(key, None)
    else:
        env["VOXKIN_ISOLATED_BRAIN_CONFIG"] = str(brain_config)
    env["PYTHONUTF8"] = "1"
    return env


def read_isolated_studio_config(config_path: Path):
    from voxkin.config import BrainConfig, LLMConfig, _build, load_config

    config = load_config(config_path, with_local=False)
    private_path = os.environ.get("VOXKIN_ISOLATED_BRAIN_CONFIG")
    if not private_path:
        config.llm.api_key = ""
        config.llm.api_key_env = ""
        return config
    try:
        private = yaml.safe_load(Path(private_path).read_text(encoding="utf-8"))
        if not isinstance(private, dict) or not isinstance(private.get("llm"), dict):
            raise ValueError
        config.llm = _build(LLMConfig, private["llm"])
        if "brain" in private:
            if not isinstance(private["brain"], dict):
                raise ValueError
            config.brain = _build(BrainConfig, private["brain"])
        config.validate()
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise SystemExit("无法载入私有 LLM/brain 配置；核对 YAML 结构与字段") from None
    return config


def serve_isolated_studio(config_path: Path) -> None:
    import asyncio
    import voxkin.__main__ as app

    config = read_isolated_studio_config(config_path)
    app.DEFAULT_CONFIG_PATH = config_path
    os.chdir(config_path.parent)
    asyncio.run(app.run_serve(config))


def node_version(node: str) -> str:
    """返回桥接使用的 Node 版本，评测记录里必须能追到具体运行时。"""
    try:
        completed = subprocess.run(
            [node, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError as error:
        raise SystemExit(f"找不到 Node 可执行文件 {node}: {error}") from error
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout).strip()
        raise SystemExit(f"Node 不可用 {node}: {message}")
    return completed.stdout.strip()


def bridge_command(args: argparse.Namespace) -> list[str]:
    node_args = list(getattr(args, "node_args", []) or [])
    entry = getattr(args, "bridge_entry", None)
    return [getattr(args, "node", DEFAULT_NODE), *node_args, str(entry or "bridge/minecraft_bridge.js")]


def _owned_bridge_processes(args: argparse.Namespace) -> list[subprocess.Popen[bytes]]:
    processes = getattr(args, "_owned_bridge_processes", None)
    if processes is None:
        processes = []
        args._owned_bridge_processes = processes
    return processes


def _bridge_restart_history(args: argparse.Namespace) -> list[dict]:
    history = getattr(args, "_bridge_restart_history", None)
    if history is None:
        history = []
        args._bridge_restart_history = history
    return history


def _remember_owned_bridge_session(args: argparse.Namespace, info: dict) -> None:
    process = getattr(args, "_bridge_process", None)
    owned = getattr(args, "_owned_bridge_processes", [])
    if process is None or process.poll() is not None or not any(item is process for item in owned):
        return
    if not info.get("connected"):
        return
    state = info.get("state") or {}
    session_id = str(state.get("session_id") or "")
    if session_id:
        sessions = getattr(args, "_owned_bridge_session_ids", None)
        if sessions is None:
            sessions = {}
            args._owned_bridge_session_ids = sessions
        sessions[id(process)] = session_id


def _launch_bridge(args: argparse.Namespace) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env["MC_PORT"] = str(args.port)
    env["MC_HOST"] = args.host
    env["VOXKIN_INDEPENDENT"] = "1"
    if getattr(args, "isolated_mode", False) and getattr(args, "server_dir", None):
        # Paper 的主世界 UID 随存档复制，在同一种子的其他世界里仍有不同的身份。
        env.pop("VOXKIN_WORLD_ID", None)
        env.pop("VOXKIN_PAPER_UID_FILE", None)
        server_dir = Path(args.server_dir)
        properties_file = server_dir / "server.properties"
        lines = properties_file.read_text(encoding="utf-8").splitlines() if properties_file.is_file() else ()
        properties = dict(line.split("=", 1) for line in lines if "=" in line)
        level = properties.get("level-name", "world").strip()
        if level and Path(level).name == level and level not in {".", ".."}:
            uid = server_dir / level / "uid.dat"
            env["VOXKIN_PAPER_UID_FILE"] = str(uid.resolve())
            if uid.is_file() and uid.stat().st_size == 16:
                env["VOXKIN_WORLD_ID"] = "paper:" + uid.read_bytes().hex()
    env["PYTHONUTF8"] = "1"
    if getattr(args, "isolated_mode", False):
        studio_host, studio_port = studio_endpoint(args.studio)
        env["VOXKIN_WS"] = f"ws://{studio_host}:{studio_port}/ws/bridge"
    logs = log_dir(args)
    # 自有进程已经校验过相同的 Node，重启时无需另起版本探针。
    if getattr(args, "_bridge_process", None) is None:
        node = getattr(args, "node", DEFAULT_NODE)
        print(f"bridge 运行时: {node} ({node_version(node)})", flush=True)
    command = bridge_command(args)
    with (logs / "bridge.out.log").open("ab") as out, (logs / "bridge.err.log").open("ab") as err:
        if _bridge_poll_remaining() <= 0:
            raise TimeoutError("阶段剩余时间不足，跳过 Bridge 重启")
        process = subprocess.Popen(
            command,
            cwd=str(ROOT),
            stdout=out,
            stderr=err,
            env=env,
        )
    if getattr(args, "isolated_mode", False):
        _owned_bridge_processes(args).append(process)
        args._bridge_process = process
        starts = getattr(args, "_bridge_process_started_at", None)
        if starts is None:
            starts = {}
            args._bridge_process_started_at = starts
        starts[id(process)] = time.time()
    return process


def _status_allows_bridge_restart(
    args: argparse.Namespace,
    status: dict,
    phase: str,
) -> bool:
    if status.get("explicit_stop"):
        return False
    survival = status.get("survival")
    if uses_survival_scheduler(args) and isinstance(survival, dict):
        if survival.get("phase") == "complete":
            return False
        if survival.get("phase") == "survival_paused" and survival.get("survival_requested") is False:
            chosen = getattr(args, "natural_resume", None)
            return (phase == "startup_wait" and chosen is not None
                    and chosen == getattr(args, "_planned_resume_task_id", None))
        return survival.get("survival_requested") is True or survival.get("phase") == "waiting"
    if is_schema2_goal_status(status):
        goal_status = str((status.get("goal") or {}).get("status") or "")
        if goal_status in GOAL_RECOVERABLE_STATUSES:
            return True
        if goal_status == "paused_by_user" and phase == "startup_wait":
            planned = getattr(args, "_planned_resume_task_id", None)
            try:
                return planned is not None and int(planned) == int(status.get("task_id"))
            except (TypeError, ValueError):
                return False
        return False
    return bool(status.get("running"))


def _current_run_status(args: argparse.Namespace) -> dict:
    path = SURVIVAL_STATUS_PATH if uses_survival_scheduler(args) else "/api/run/status"
    try:
        status = http_json(f"{args.studio}{path}", timeout=5.0)
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return {}
    return status if isinstance(status, dict) else {}


def restart_exited_owned_bridge(
    args: argparse.Namespace,
    status: dict,
    phase: str,
    *,
    bridge_info: dict | None = None,
) -> bool:
    """只重启本运行器拥有且异常退出的隔离 Bridge。"""
    if not getattr(args, "isolated_mode", False) or _bridge_poll_remaining() <= 0:
        return False
    process = getattr(args, "_bridge_process", None)
    owned = _owned_bridge_processes(args)
    if process is None or not any(item is process for item in owned):
        return False
    exitcode = process.poll()
    if exitcode is None:
        _remember_owned_bridge_session(args, bridge_state(args.studio) if bridge_info is None else bridge_info)
        return False
    observed = getattr(args, "_observed_bridge_exits", None)
    if observed is None:
        observed = set()
        args._observed_bridge_exits = observed
    if id(process) in observed:
        return False

    used = int(getattr(args, "_bridge_restarts_used", 0))
    budget = max(0, int(getattr(args, "bridge_restarts", 0) or 0))
    attempt = used + 1
    starts = getattr(args, "_bridge_process_started_at", {})
    now = time.time()
    event = {
        "event": "bridge_process_exit",
        "phase": phase,
        "pid": getattr(process, "pid", None),
        "exitcode": exitcode,
        "exitcode_hex": f"0x{(int(exitcode) & 0xFFFFFFFF):08X}"
        if isinstance(exitcode, int) else None,
        "restart_attempt": None,
        "attempts_used": used,
        "attempt_limit": budget,
        "exit_time": now,
        "uptime_s": round(max(0.0, now - starts[id(process)]), 3)
        if id(process) in starts else None,
        "restarted": False,
    }
    history = _bridge_restart_history(args)
    if getattr(args, "_stage_stop_requested", False):
        observed.add(id(process))
        event["decision"] = "explicit_stop"
    elif isinstance(exitcode, int) and (exitcode & 0xFFFFFFFF) in {0xC0000005, 0x80000003}:
        observed.add(id(process))
        event["decision"] = "native_exit_no_retry"
        args._bridge_restart_blocked = event
    elif not _status_allows_bridge_restart(args, status, phase):
        observed.add(id(process))
        event["decision"] = "goal_not_recoverable"
    else:
        if bridge_info is None:
            bridge_info = bridge_state(args.studio)
        if "connected" not in bridge_info:
            waiting = getattr(args, "_bridge_disconnect_wait_logged", None)
            if waiting is None:
                waiting = set()
                args._bridge_disconnect_wait_logged = waiting
            if id(process) not in waiting:
                waiting.add(id(process))
                event["decision"] = "bridge_disconnect_not_observed"
                history.append(event)
                print(json.dumps({"bridge_restart": event}, ensure_ascii=False), flush=True)
            return False
        if bridge_info.get("connected"):
            state = bridge_info.get("state") or {}
            connected_session = str(state.get("session_id") or "")
            sessions = getattr(args, "_owned_bridge_session_ids", {})
            previous_session = str(sessions.get(id(process)) or "")
            if previous_session and connected_session == previous_session:
                waiting = getattr(args, "_bridge_disconnect_wait_logged", None)
                if waiting is None:
                    waiting = set()
                    args._bridge_disconnect_wait_logged = waiting
                if id(process) not in waiting:
                    waiting.add(id(process))
                    event["decision"] = "old_session_still_connected"
                    event["connected_session_id"] = connected_session
                    history.append(event)
                    print(json.dumps({"bridge_restart": event}, ensure_ascii=False), flush=True)
                return False
            observed.add(id(process))
            event["decision"] = "bridge_session_already_connected"
            event["connected_session_id"] = connected_session
        else:
            observed.add(id(process))
            if used >= budget:
                event["decision"] = "restart_budget_exhausted"
                args._bridge_restart_blocked = event
            else:
                delay = min(
                    BRIDGE_RESTART_BASE_BACKOFF_S * (2 ** used),
                    BRIDGE_RESTART_MAX_BACKOFF_S,
                )
                event["backoff_s"] = delay
                can_wait = delay < _bridge_poll_remaining()
                if can_wait:
                    time.sleep(delay)
                if not can_wait or _bridge_poll_remaining() <= 0:
                    event["decision"] = "stage_deadline_before_restart"
                else:
                    event["decision"] = "restart_scheduled"
                    attempted_at = time.time()
                    try:
                        replacement = _launch_bridge(args)
                    except OSError as error:
                        if isinstance(error, TimeoutError) and _bridge_poll_remaining() <= 0:
                            event["decision"] = "stage_deadline_before_restart"
                        else:
                            event["decision"] = "restart_launch_failed"
                            event["error"] = str(error)
                            args._bridge_restart_blocked = event
                    else:
                        event["restarted"] = True
                        event["restart_time"] = time.time()
                        event["replacement_pid"] = getattr(replacement, "pid", None)
                    if event["decision"] != "stage_deadline_before_restart":
                        args._bridge_restarts_used = attempt
                        event["restart_attempt"] = attempt
                        event["restart_attempt_time"] = attempted_at
    history.append(event)
    print(json.dumps({"bridge_restart": event}, ensure_ascii=False), flush=True)
    return bool(event["restarted"])


def _cleanup_error_record(resource: str, error: BaseException) -> dict[str, str]:
    return {
        "resource": resource,
        "error_type": type(error).__name__,
        "message": str(error),
    }


def stop_owned_bridge_processes(args: argparse.Namespace) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    seen: set[int] = set()
    for process in reversed(list(_owned_bridge_processes(args))):
        if id(process) in seen:
            continue
        seen.add(id(process))
        resource = "Bridge owned process"
        try:
            pid = getattr(process, "pid", None)
            if pid is not None:
                resource = f"Bridge pid={pid}"
            stop_process(process)
        except BaseException as error:
            errors.append(_cleanup_error_record(resource, error))
    return errors


def bridge_restart_failure_detail(event: dict) -> str:
    exitcode = event.get("exitcode_hex") or event.get("exitcode")
    decision = event.get("decision") or "unknown"
    return f"Bridge 进程退出且无法恢复（exitcode={exitcode}，{decision}）"


def ensure_studio(args: argparse.Namespace) -> subprocess.Popen[bytes] | None:
    """Studio 没起来就自己拉起来，评测脚本不依赖外部会话。"""
    studio_host, studio_port = studio_endpoint(args.studio)
    if port_open(studio_host, studio_port):
        if getattr(args, "isolated_mode", False):
            owned = getattr(args, "_studio_process", None)
            if owned is not None and owned.poll() is None:
                return owned
            raise SystemExit("隔离 Studio 端口已被占用；拒绝复用其他运行时")
        try:
            http_json(f"{args.studio}/api/status", timeout=5.0)
            return None
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            pass
    isolated = getattr(args, "isolated_mode", False)
    python = Path(sys.executable) if isolated else ROOT / ".venv/Scripts/python.exe"
    if not python.exists():
        raise SystemExit(f"找不到 {python}，先安装依赖")
    env = (
        isolated_studio_environment(os.environ, getattr(args, "brain_config", None))
        if isolated
        else {**os.environ, "PYTHONUTF8": "1"}
    )
    logs = log_dir(args)
    command = (
        studio_launch_command(python, Path(args.isolated_config_path))
        if isolated
        else [str(python), "-m", "voxkin", "serve"]
    )
    cwd = Path(args.isolated_studio_dir) if isolated else ROOT
    out = (logs / "studio.out.log").open("ab")
    err = (logs / "studio.err.log").open("ab")
    process = subprocess.Popen(
        command,
        cwd=str(cwd),
        stdout=out,
        stderr=err,
        env=env,
        **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if isolated else {}),
    )
    if isolated:
        args._studio_process = process
    deadline = time.time() + 90
    while time.time() < deadline:
        if port_open(studio_host, studio_port):
            print("studio 已启动")
            return process
        if process.poll() is not None:
            raise SystemExit("Studio 启动失败，见 work/logs/studio.err.log")
        time.sleep(1.0)
    raise SystemExit(f"Studio 没有在超时内监听 {studio_port}")


def ensure_bridge(args: argparse.Namespace) -> subprocess.Popen[bytes] | None:
    """桥接没连上就自己拉起来。"""
    initial_info = bridge_state(args.studio)
    _remember_owned_bridge_session(args, initial_info)
    current = getattr(args, "_bridge_process", None)
    owned = getattr(args, "_owned_bridge_processes", [])
    if current is not None and any(item is current for item in owned) and current.poll() is not None:
        restart_exited_owned_bridge(args, _current_run_status(args), "startup_wait")
        process = getattr(args, "_bridge_process", current)
    elif initial_info.get("connected"):
        return None
    else:
        process = _launch_bridge(args)
    deadline = time.time() + 30
    while time.time() < deadline:
        info = bridge_state(args.studio)
        _remember_owned_bridge_session(args, info)
        current = getattr(args, "_bridge_process", None)
        if current is not None and current.poll() is not None:
            if restart_exited_owned_bridge(args, _current_run_status(args), "startup_wait"):
                continue
            if getattr(args, "_bridge_restart_blocked", None) is not None:
                return current
            time.sleep(1.0)
            continue
        if info.get("connected"):
            print("bridge 已连接")
            return getattr(args, "_bridge_process", process)
        time.sleep(1.0)
    return getattr(args, "_bridge_process", process)


def stop_server(args: argparse.Namespace) -> None:
    process = None
    if getattr(args, "isolated_mode", False):
        server_dir = Path(args.server_dir).resolve()
        mc_root = (ROOT / "work/mc").resolve()
        protected = [mc_root / name for name in PROTECTED_SERVER_NAMES]
        if not server_dir.is_relative_to(mc_root) or any(
            server_dir == item or item in server_dir.parents for item in protected
        ):
            raise SystemExit("隔离模式拒绝停止 work/mc/ 外部或受保护的服务器")
        process = getattr(args, "_isolated_server_process", None)
        if process is None or process.poll() is not None:
            if port_open(args.host, args.port):
                raise SystemExit("隔离游戏端口已有非本脚本启动的监听者；拒绝发送 RCON")
            return
    if port_open(args.host, args.port):
        try:
            rcon(args.host, args.rcon_port, args.rcon_password, "stop")
        except OSError as error:
            print(f"[warn] RCON 停止失败: {error}")
    deadline = time.monotonic() + args.server_timeout
    while (remaining := deadline - time.monotonic()) > 0:
        if not port_open(args.host, args.port):
            if process is not None:
                # Paper 会先关闭游戏端口，退出前仍可能继续保存世界。
                try:
                    process.wait(timeout=max(0.0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    break
            return
        time.sleep(min(1.0, remaining))
    raise SystemExit("评测服务器没有在超时内停止")


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def reset_world(server_dir: Path, isolated: bool = False) -> None:
    resolved = server_dir.resolve()
    mc_root = (ROOT / "work/mc").resolve()
    protected = [mc_root / name for name in PROTECTED_SERVER_NAMES]
    if isolated and (not resolved.is_relative_to(mc_root) or any(
        resolved == item or item in resolved.parents for item in protected
    )):
        raise SystemExit(f"拒绝重置非隔离服务器世界: {resolved}")
    for name in ("world", "world_nether", "world_the_end"):
        target = server_dir / name
        if not target.exists():
            continue

        def on_error(func, path, _info):
            try:
                os.chmod(path, 0o666)
                func(path)
            except OSError:
                pass

        # 服务器刚停时可能还在写盘，删不掉就重试几次。
        for _ in range(6):
            try:
                shutil.rmtree(target, onerror=on_error)
                break
            except OSError:
                time.sleep(1.0)
        if target.exists():
            raise SystemExit(f"无法删除世界目录: {target}")


def start_server(args: argparse.Namespace) -> subprocess.Popen[bytes]:
    ensure_runtime_marker_allows_launch(getattr(args, "_natural_run_token", None))
    server_dir = Path(args.server_dir).resolve()
    log_dir = server_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "run_stage_console.log").open("ab")
    process = subprocess.Popen(
        [str(args.java), "-Xms1G", "-Xmx2G", "-jar", "paper.jar", "--nogui"],
        cwd=str(server_dir),
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    if uses_natural_harness(args):
        args._isolated_server_process = process
    deadline = time.time() + args.server_timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise SystemExit("评测服务器启动失败，见 logs/run_stage_console.log")
        if port_open(args.host, args.port):
            time.sleep(3.0)
            return process
        time.sleep(1.0)
    process.terminate()
    raise SystemExit("评测服务器没有在超时内监听端口")


def apply_world_rules(args: argparse.Namespace) -> None:
    commands = (
        f"difficulty {args.difficulty}",
        f"gamerule doMobSpawning {'false' if args.difficulty == 'peaceful' else 'true'}",
        "gamerule keepInventory false",
        "gamerule doDaylightCycle true",
        "time set day",
    )
    # RCON 监听比游戏端口晚一点，连接不上就重试。
    deadline = time.time() + args.server_timeout
    for command in commands:
        last_error: Exception | None = None
        while time.time() < deadline:
            try:
                rcon(args.host, args.rcon_port, args.rcon_password, command)
                last_error = None
                break
            except OSError as error:
                last_error = error
                time.sleep(2.0)
        if last_error is not None:
            raise SystemExit(f"RCON 命令执行失败: {command} ({last_error})")


def runtime_marker_path() -> Path:
    return ROOT / "work/refactor_validation_20261027/active_progress.json"


def read_runtime_marker() -> dict:
    path = runtime_marker_path()
    if not path.exists():
        return {}
    try:
        marker = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(marker, dict):
            raise ValueError
    except (OSError, ValueError):
        raise SystemExit("无法核对实机 progress marker，停止启动 Paper") from None
    return marker


def ensure_runtime_marker_allows_launch(owner_token: str | None = None, *, marker: dict | None = None) -> None:
    marker = read_runtime_marker() if marker is None else marker
    if marker.get("cleanup_pending") is True:
        raise SystemExit("实机 progress marker 为 cleanup_pending，先完成现有运行的清理")
    if marker.get("runtime_blocked") is True:
        raise SystemExit("实机 progress marker 为 runtime_blocked，待确认环境恢复并更新 marker 后再运行")
    if marker.get("runtime_active") is True:
        raise SystemExit("实机 progress marker 仍标记运行中，拒绝另起 Paper")
    if owner_token and NATURAL_CLAIM not in marker:
        raise SystemExit("本次自然生存运行认领已丢失，拒绝继续启动")
    if NATURAL_CLAIM in marker:
        claim = marker[NATURAL_CLAIM]
        if not (isinstance(claim, dict) and owner_token and claim.get("token") == owner_token
                and claim.get("pid") == os.getpid()):
            raise SystemExit("已有自然生存运行认领；先核对进程和端口，确认清理后再启动")


def write_runtime_marker(marker: dict) -> None:
    path = runtime_marker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(marker, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def natural_launch_claim(args: argparse.Namespace):
    # 与 quickstart_player 共用同一个字节锁，覆盖检查、认领、运行和正常释放。
    lock_path = ROOT / "work/quickstart_player/launch.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("另一条 Voxkin 启动命令正在运行，请稍候") from None
        marker = read_runtime_marker()
        ensure_runtime_marker_allows_launch(marker=marker)
        token = secrets.token_hex(16)
        claim = {"pid": os.getpid(), "token": token, "started_at": time.time(),
                 "target": str(rooted_path(Path(args.isolate_target)).resolve()),
                 "ports": {"game": args.isolate_port, "rcon": args.isolate_rcon_port,
                           "studio": args.isolate_studio_port}}
        marker[NATURAL_CLAIM] = claim
        write_runtime_marker(marker)
        args._natural_run_token = token
        try:
            yield
        finally:
            if getattr(args, "_cleanup_errors", None):
                print("[warn] 保留自然生存运行认领，进程清理尚未确认", file=sys.stderr, flush=True)
            else:
                primary = sys.exc_info()[1]
                try:
                    release_natural_claim(args, claim)
                except (OSError, SystemExit, subprocess.TimeoutExpired) as error:
                    if primary is None:
                        raise SystemExit(f"保留自然生存运行认领：{error}") from None
                    print(f"[warn] 保留自然生存运行认领：{error}", file=sys.stderr, flush=True)


def release_natural_claim(args: argparse.Namespace, claim: dict) -> None:
    process = getattr(args, "_isolated_server_process", None)
    if process is not None and process.poll() is None:
        process.wait(timeout=20)
    owned = [process, getattr(args, "_studio_process", None), *_owned_bridge_processes(args)]
    if any(child is not None and child.poll() is None for child in owned):
        raise SystemExit("仍有本次运行的子进程存活")
    if getattr(args, "isolated_mode", False) and any(
        port_open("127.0.0.1", port) for port in claim["ports"].values()
    ):
        raise SystemExit("仍有本次运行端口在监听")
    marker = read_runtime_marker()
    current = marker.get(NATURAL_CLAIM)
    if not isinstance(current, dict) or current.get("token") != claim["token"]:
        raise SystemExit("运行认领已变化，未清除 marker")
    marker.pop(NATURAL_CLAIM)
    write_runtime_marker(marker)


def bridge_state(studio: str) -> dict:
    timeout = min(5.0, _bridge_poll_remaining())
    if timeout <= 0:
        return {}
    try:
        return http_json(f"{studio}/api/bridge/state", timeout=timeout)
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return {}


def natural_observation(studio: str) -> dict | None:
    frame = bridge_state(studio)
    age = frame.get("age_s")
    state = frame.get("state") or {}
    if (frame.get("connected") is not True or frame.get("ready") is not True
            or state.get("ready") is not True or not state.get("session_id")
            or not isinstance(age, (int, float)) or not 0 <= age < 15):
        return None
    fields = ("session_id", "revision", "alive", "position", "dimension", "health",
              "food", "inventory", "time", "is_day")
    return {**{field: state.get(field) for field in fields}, "captured_at": time.time(), "age_s": age}


GOAL_RECOVERABLE_STATUSES = {
    "active", "waiting", "recovering", "dead", "disconnected", "unknown", "preempted",
}
GOAL_TERMINAL_STATUSES = {"blocked", "paused_by_user", "cancelled", "failed"}


def is_schema2_goal_status(status: dict) -> bool:
    goal = status.get("goal")
    if not isinstance(goal, dict):
        return False
    try:
        return int(goal.get("schema_version", 0)) >= 2
    except (TypeError, ValueError):
        return False


def goal_budget_exhausted(status: dict, now: float | None = None) -> tuple[bool, str]:
    """读取 Supervisor 持久化的动作/时间预算，不使用兼容游标。"""
    if not is_schema2_goal_status(status):
        return False, ""
    action_budget = status.get("action_budget") or {}
    if action_budget.get("mode", ((status.get("goal") or {}).get("budget") or {}).get("mode")) == "adaptive":
        # 自主阶段在软窗口边界评估进展、局部恢复和升级。终态由监督器持久化后统一读取。
        return False, ""
    try:
        used = int(action_budget.get("used", 0) or 0)
        limit = int(action_budget.get("limit", 0) or 0)
    except (TypeError, ValueError):
        used, limit = 0, 0
    if limit > 0 and used >= limit:
        return True, "目标动作预算耗尽"
    deadline_at = action_budget.get("deadline_at")
    if deadline_at is None:
        deadline_at = (status.get("goal") or {}).get("deadline_at")
    try:
        deadline = float(deadline_at)
    except (TypeError, ValueError):
        deadline = 0.0
    current = time.time() if now is None else float(now)
    if deadline > 0 and current >= deadline:
        return True, "目标执行时长预算耗尽"
    return False, ""


def _goal_recovery_signature(status: dict) -> tuple:
    goal = status.get("goal") or {}
    pending = goal.get("pending_action") or {}
    recovery = goal.get("recovery") or {}
    return (
        str(goal.get("status") or ""),
        str(recovery.get("reason") or ""),
        bool(recovery.get("needs_reconcile")),
        str(pending.get("action_id") or ""),
        str(pending.get("status") or ""),
    )


def _goal_recovery_record(status: dict, event: str) -> dict:
    goal = status.get("goal") or {}
    return {
        "ts": time.time(),
        "event": event,
        "task_id": status.get("task_id"),
        "goal_id": goal.get("goal_id"),
        "goal_status": goal.get("status"),
        "block_reason": goal.get("block_reason") or status.get("blocked_reason") or "",
        "recovery": goal.get("recovery") or {},
        "pending_action": goal.get("pending_action"),
        "action_budget": status.get("action_budget") or {},
    }


def _request_stage_stop_once(args: argparse.Namespace) -> None:
    if getattr(args, "_run_stop_sent", False):
        return
    args._run_stop_sent = True
    args._stage_stop_requested = True
    try:
        # 轮询耗尽后仍给这一次停止请求独立的时限。
        http_json(f"{args.studio}/api/run/stop", {}, timeout=STAGE_STOP_TIMEOUT_S)
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        pass


def wait_for_stage_result(args: argparse.Namespace, stage: str, timeout_s: float) -> tuple[dict, list[dict], dict]:
    """等待 GoalSupervisor 的可恢复状态，并保留每次状态变化记录。"""
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    token = _bridge_poll_deadline.set(deadline)
    try:
        return _poll_stage_result(args, stage, deadline)
    finally:
        _bridge_poll_deadline.reset(token)


def _poll_stage_result(args: argparse.Namespace, stage: str, deadline: float) -> tuple[dict, list[dict], dict]:
    status_url = f"{args.studio}/api/run/status"
    poll_interval = max(0.0, float(getattr(args, "poll_interval_s", 2.0)))
    recovery_history: list[dict] = []
    last_signature: tuple | None = None
    was_recovering = False
    last_status: dict = {}

    def record_resolution(status: dict, event: str) -> None:
        nonlocal was_recovering, last_signature
        if not was_recovering:
            return
        record = _goal_recovery_record(status, event)
        recovery_history.append(record)
        print(json.dumps({"stage": stage, "recovery": record}, ensure_ascii=False), flush=True)
        was_recovering = False
        last_signature = None

    while (remaining := deadline - time.monotonic()) > 0:
        try:
            status = http_json(status_url, timeout=min(15.0, remaining))
        except (OSError, json.JSONDecodeError):
            time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
            continue
        last_status = status
        restart_exited_owned_bridge(args, status, "stage_poll")

        goal = status.get("goal") if isinstance(status.get("goal"), dict) else {}
        goal_status = str(goal.get("status") or "")
        if is_schema2_goal_status(status) and goal_status == "done":
            record_resolution(status, "goal_completed_after_recovery")
            return status.get("result") or {
                "ok": True,
                "status": "done",
                "goal_id": goal.get("goal_id"),
                "detail": goal.get("detail") or "持久化目标已完成",
            }, recovery_history, status

        restart_block = getattr(args, "_bridge_restart_blocked", None)
        if restart_block is not None:
            # 已断线且执行器已退出时保留可恢复状态，不能冒充玩家请求停止。
            if status.get("running") or goal_status != "disconnected":
                _request_stage_stop_once(args)
            record = _goal_recovery_record(status, "bridge_restart_blocked")
            record["bridge_restart"] = restart_block
            recovery_history.append(record)
            print(json.dumps({"stage": stage, "recovery": record}, ensure_ascii=False), flush=True)
            was_recovering = False
            last_signature = None
            return {
                "ok": False,
                "status": "blocked",
                "goal_id": goal.get("goal_id"),
                "detail": bridge_restart_failure_detail(restart_block),
            }, recovery_history, status

        if status.get("running"):
            if was_recovering:
                record = _goal_recovery_record(status, "worker_resumed")
                recovery_history.append(record)
                print(json.dumps({"stage": stage, "recovery": record}, ensure_ascii=False), flush=True)
                was_recovering = False
                last_signature = None
            time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
            continue

        # Legacy TaskRunner 保持线性结果契约；只有 schema 2 目标状态需要等待自动恢复。
        if not is_schema2_goal_status(status):
            record_resolution(status, "recovery_ended_without_goal_state")
            return status.get("result") or {
                "ok": False,
                "status": "stopped",
                "detail": "阶段执行器停止但没有结果",
            }, recovery_history, status

        exhausted, reason = goal_budget_exhausted(status)
        if exhausted:
            record_resolution(status, "goal_budget_exhausted")
            return {
                "ok": False,
                "status": "blocked",
                "detail": reason,
                "goal_id": goal.get("goal_id"),
            }, recovery_history, status
        if goal_status in GOAL_TERMINAL_STATUSES:
            record_resolution(status, "goal_terminal_after_recovery")
            return status.get("result") or {
                "ok": False,
                "status": goal_status,
                "goal_id": goal.get("goal_id"),
                "detail": goal.get("block_reason") or status.get("blocked_reason") or goal_status,
            }, recovery_history, status
        if goal_status not in GOAL_RECOVERABLE_STATUSES:
            record_resolution(status, "goal_status_not_recoverable")
            return {
                "ok": False,
                "status": goal_status or "stopped",
                "goal_id": goal.get("goal_id"),
                "detail": goal.get("block_reason") or f"未知 GoalSupervisor 终态: {goal_status}",
            }, recovery_history, status

        signature = _goal_recovery_signature(status)
        if signature != last_signature:
            record = _goal_recovery_record(status, "worker_interrupted")
            record["bridge"] = bridge_state(args.studio)
            recovery_history.append(record)
            print(json.dumps({"stage": stage, "recovery": record}, ensure_ascii=False), flush=True)
            last_signature = signature
        was_recovering = True
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))

    # 阶段超时是运行器明确设置的墙钟预算；只停止当前阶段，并返回此前收集的恢复记录。
    _request_stage_stop_once(args)
    record_resolution(last_status, "stage_timeout")
    return {
        "ok": False,
        "status": "timeout",
        "detail": "阶段超时",
    }, recovery_history, last_status


def studio_bridge_ready(studio: str) -> bool:
    return bool(bridge_state(studio).get("connected"))


def wait_for_bridge(
    studio: str,
    timeout: float = 120.0,
    args: argparse.Namespace | None = None,
) -> bool:
    """服务器重启后桥接会自动重连，等它带着新状态帧回来再开始阶段。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = bridge_state(studio)
        if args is not None:
            _remember_owned_bridge_session(args, info)
            current = getattr(args, "_bridge_process", None)
            if current is not None and current.poll() is not None:
                if restart_exited_owned_bridge(args, _current_run_status(args), "startup_wait"):
                    continue
                if getattr(args, "_bridge_restart_blocked", None) is not None:
                    return False
                time.sleep(2.0)
                continue
        state = info.get("state") or {}
        try:
            health = float(state.get("health"))
        except (TypeError, ValueError):
            health = 0.0
        if (
            info.get("connected") is True
            and info.get("ready") is True
            and state.get("ready") is True
            and state.get("alive") is True
            and health > 0
            and float(info.get("age_s", 99)) < 15
        ):
            return True
        time.sleep(2.0)
    return False


def prepare_fault_fixture(args: argparse.Namespace) -> list[dict]:
    commands = getattr(args, "fixture_command", ())
    if not commands:
        return []
    server = getattr(args, "_isolated_server_process", None)
    if (not getattr(args, "saved_world_fixture", False) or not getattr(args, "isolated_mode", False)
            or not getattr(args, "_natural_run_token", None) or server is None or server.poll() is not None):
        raise SystemExit("故障布置只允许本次运行自有的隔离存档副本")
    journal = []
    for command in commands:
        response = rcon(args.host, args.rcon_port, args.rcon_password, command)
        journal.append({"command": command, "paper_response": response, "recorded_at": time.time()})
    return journal


def _survival_stage_record(
    stage: str, row: dict, manager: dict, outer_timeout: float | None, *, resume_id: int | None,
    observed_done_at: float | None,
) -> dict:
    goal = manager.get("goal") or {}
    result = manager.get("result") or {}
    complete = (row["status"] == "done" and row.get("stage_complete") is True
                and (resume_id is None or row["task_id"] == resume_id))
    return {
        "stage": stage,
        "task_id": row["task_id"],
        "status": row["status"],
        "goal_status": row["status"],
        "goal_id": goal.get("goal_id"),
        "ok": complete,
        "stage_complete": complete,
        "detail": row.get("detail") or row.get("block_reason"),
        "block_reason": row.get("block_reason"),
        "actions": row.get("actions"),
        "duration_s": row.get("elapsed_s"),
        "outer_timeout_s": outer_timeout,
        "stage_started_at": row.get("started_at"),
        "goal_finished_at": row.get("finished_at"),
        # Core 先保存任务完成状态，再写入 goal_done，报告窗口需要包含这条回执。
        "stage_finished_at": observed_done_at if complete else row.get("finished_at"),
        "steps_done": result.get("steps_done", result.get("method_index", result.get("cursor"))),
        "steps_total": result.get("steps_total"),
        "final_goal_state": goal,
        "final_observation": goal.get("last_observation"),
    }


def run_adaptive_survival(args: argparse.Namespace, index: int, initial_observation: dict | None) -> dict:
    stages = stages_for(args)
    budgets = {stage: stage_outer_timeout(args, stage) for stage in stages}
    required = set(stages)
    resume_id = getattr(args, "natural_resume", None)
    started_at = time.monotonic()
    poll_interval = max(0.0, float(getattr(args, "poll_interval_s", 2.0)))
    reconnect_timeout = float(getattr(args, "server_timeout", 120.0))
    http_json(f"{args.studio}/api/run/survival/start", {"task_id": resume_id} if resume_id else {}, timeout=15.0)

    current_goals: dict[str, dict] = {}
    managers_by_task: dict[int, dict] = {}
    observed_done_at: dict[int, float] = {}
    history: list[dict] = []
    last_state: dict = {}
    hard_budget_reason = ""
    disconnected_at: float | None = None
    while time.monotonic() - started_at < sum(budgets.values()):
        status = _current_run_status(args)
        survival = status.get("survival")
        valid_status = isinstance(survival, dict) and isinstance(survival.get("goals"), dict)
        if valid_status:
            sampled_at = time.time()
            goals = {
                stage: goal for stage, goal in survival["goals"].items()
                if stage in SURVIVAL_STAGES and isinstance(goal, dict) and type(goal.get("task_id")) is int
                and goal["task_id"] > 0 and isinstance(goal.get("status"), str)
            }
            for stage in survival.get("required_stages") or ():
                if stage not in SURVIVAL_STAGES or stage in required:
                    continue
                required.add(stage)
                goal = goals.get(stage) or {}
                if goal.get("status") != "done" or goal.get("stage_complete") is not True:
                    budgets[stage] = stage_outer_timeout(args, stage)
            for stage, goal in goals.items():
                if stage in required:
                    current_goals[stage] = goal
                    if goal["status"] == "done" and goal.get("stage_complete") is True:
                        observed_done_at.setdefault(goal["task_id"], sampled_at)
                    if status.get("task_id") == goal["task_id"] and status.get("stage") == stage:
                        managers_by_task[goal["task_id"]] = status

            phase = survival.get("phase")
            requested = survival.get("survival_requested")
            state = {
                "phase": phase,
                "survival_requested": requested,
                "survival_stage": survival.get("survival_stage"),
                "survival_task_id": survival.get("survival_task_id"),
                "goals": {stage: {key: goal.get(key) for key in ("task_id", "status", "block_reason", "stage_complete")}
                          for stage, goal in current_goals.items()},
            }
            if state != last_state:
                history.append({"ts": sampled_at, **state})
                print(json.dumps({"survival": history[-1]}, ensure_ascii=False), flush=True)
                last_state = state

            if phase == "complete":
                complete = all((goal := goals.get(stage) or {}).get("status") == "done"
                               and goal.get("stage_complete") is True for stage in required)
                original_task = not resume_id or (goals.get(stages[0]) or {}).get("task_id") == resume_id
                outcome, detail = ("done", "已完成连续生存目标") if complete and original_task else (
                    "invalid_survival_result", "连续生存结束时缺少原任务验收回执")
                break
            exhausted = next((goal for stage, goal in sorted(goals.items())
                              if stage in required and goal["status"] == "blocked"
                              and goal.get("block_reason") in HARD_GOAL_BUDGET_REASONS), None)
            if exhausted is not None:
                hard_budget_reason = exhausted["block_reason"]
                outcome, detail = "blocked", exhausted.get("detail") or "阶段目标的累计动作或时限预算已用完"
                break
            if phase == "survival_paused" and requested is False:
                outcome, detail = "stopped", "玩家已停止连续生存"
                break

        bridge = bridge_state(args.studio)
        restarted = valid_status and restart_exited_owned_bridge(args, status, "survival_poll", bridge_info=bridge)
        restart_block = getattr(args, "_bridge_restart_blocked", None)
        if restart_block is not None:
            outcome, detail = "bridge_unavailable", bridge_restart_failure_detail(restart_block)
            break
        now = time.monotonic()
        if restarted or (valid_status and bridge.get("connected") is True):
            disconnected_at = None
        elif disconnected_at is None:
            disconnected_at = now
        elif now - disconnected_at >= reconnect_timeout:
            outcome = "bridge_unavailable" if valid_status else "studio_unavailable"
            detail = "Minecraft 桥接未能重连" if valid_status else "未能读取连续生存状态"
            break
        time.sleep(min(poll_interval, max(0.0, sum(budgets.values()) - (now - started_at))))
    else:
        _request_stage_stop_once(args)
        outcome, detail = "timeout", "连续生存达到运行器墙钟上限"

    stage_records = [
        _survival_stage_record(stage, current_goals[stage], managers_by_task.get(current_goals[stage]["task_id"], {}),
                               budgets.get(stage), resume_id=resume_id if stage == stages[0] else None,
                               observed_done_at=observed_done_at.get(current_goals[stage]["task_id"]))
        for stage in sorted(current_goals)
    ]
    record = {
        "index": index,
        "stage": "→".join(stages) + ("（自然续跑）" if resume_id else ""),
        "difficulty": args.difficulty,
        "status": outcome,
        "ok": outcome == "done",
        "paper_started": True,
        "duration_s": round(time.monotonic() - started_at, 1),
        "detail": detail,
        **({"block_reason": hard_budget_reason} if hard_budget_reason else {}),
        "stages": stage_records,
        "outer_timeout_s": sum(budgets.values()),
        "initial_observation": initial_observation,
        "required_stages": sorted(required),
        "stages_not_started": sorted(required - current_goals.keys()),
        "survival_history": history,
    }
    print(f"[{time.strftime('%H:%M:%S')}] [{index}/{args.runs}] {detail}", flush=True)
    return record


def _explore_progress_row(row: dict) -> dict:
    data = row.get("result_data") or {}
    observation = data.get("observation") or {}
    before = row.get("baseline_position") or {}
    after = observation.get("position") or {}
    direction = (row.get("arguments") or {}).get("direction") or {}
    revision = observation.get("revision")
    baseline_revision = row.get("revision")
    projection = None
    if (row.get("receipt_confirmed") is True and data.get("started") is True
            and observation.get("session_id") == row.get("session_id") and row.get("session_id")
            and (row.get("baseline_world_id") is None or row["baseline_world_id"] == observation.get("world_id"))
            and observation.get("dimension") == row.get("dimension") and row.get("dimension")
            and type(revision) is int and type(baseline_revision) is int and revision > baseline_revision
            and all(type(point.get(axis)) in (int, float) and math.isfinite(point[axis])
                    for point in (before, after, direction) for axis in "xz")):
        projection = round(sum((after[axis] - before[axis]) * direction[axis] for axis in "xz"), 3)
    return {
        **{key: row.get(key) for key in ("action_id", "status", "receipt_confirmed", "started_at", "resolved_at")},
        "started": data.get("started"), "reason": data.get("reason"),
        "baseline": {"position": before, "session_id": row.get("session_id"), "revision": baseline_revision},
        "terminal": {"position": after, "session_id": observation.get("session_id"), "revision": revision},
        "direction_projection_blocks": projection,
        "observed": data.get("observed"), "effects": data.get("effects"),
    }


def _explore_run_rows(status: dict, goal_id: int) -> list[dict]:
    if status.get("task_id") != goal_id or status.get("stage") != "explore" or not isinstance(status.get("goal"), dict):
        raise RuntimeError("运行状态未指向当前探索目标")
    rows = list(status["goal"].get("action_history") or ())
    if pending := status.get("pending_action"):
        rows.append(pending)
    return rows


def _wait_explore_leg(studio: str, url: str, goal_id: int, intent_revision: int, timeout: float) -> dict:
    end = time.monotonic() + timeout
    while True:
        goal = http_json(url, timeout=4.0)
        status = http_json(f"{studio}/api/run/status", timeout=4.0)
        rows = [row for row in _explore_run_rows(status, goal_id)
                if row.get("tool") == "explore_segment"
                and (row.get("arguments") or {}).get("intent_revision") == intent_revision]
        receipts = [_explore_progress_row(row) for row in rows if row.get("resolved_at") is not None]
        verified = (goal.get("goal_id") == goal_id and goal.get("intent_revision") == intent_revision
                    and goal.get("net_direction_blocks", 0) >= 1
                    and any(receipt["status"] in {"succeeded", "partial"}
                            and (receipt["direction_projection_blocks"] or 0) >= 1 for receipt in receipts))
        remaining = end - time.monotonic()
        if verified or remaining <= 0 or goal.get("status") in {"blocked", "cancelled", "done", "failed"}:
            return {
                "goal": goal, "dispatched_action_ids": [row["action_id"] for row in rows],
                "receipts": receipts, "movement_verified": verified, "observation": natural_observation(studio),
            }
        time.sleep(min(0.5, remaining))


def _watch_explore_cancel(studio: str, url: str, goal_id: int, cancelled_at: float) -> dict:
    end = time.monotonic() + EXPLORE_CANCEL_WATCH_S
    samples: list[dict] = []
    baseline_ids: set[str] | None = None
    new_ids: set[str] = set()
    revisions: set[tuple[str, int]] = set()
    while True:
        goal = http_json(url, timeout=4.0)
        status = http_json(f"{studio}/api/run/status", timeout=4.0)
        rows = _explore_run_rows(status, goal_id)
        ids = {row["action_id"] for row in rows}
        if baseline_ids is None:
            baseline_ids = ids
        new_ids.update(ids - baseline_ids)
        new_ids.update(row["action_id"] for row in rows
                       if type(row.get("started_at")) in (int, float) and row["started_at"] > cancelled_at)
        observation = natural_observation(studio) or {}
        if observation.get("alive") is True and type(observation.get("revision")) is int:
            revisions.add((observation["session_id"], observation["revision"]))
        samples.append({
            "sampled_at": time.time(), "goal_id": goal.get("goal_id"),
            "goal_status": goal.get("status"), "running": status.get("running"),
            "pending_action_id": (status.get("pending_action") or {}).get("action_id"),
            "actions_used": (status.get("action_budget") or {}).get("used"), "observation": observation,
        })
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1.0, remaining))
    return {
        "verified": not new_ids and len(revisions) >= 2 and len({item[0] for item in revisions}) == 1
        and all(sample["goal_id"] == goal_id and sample["goal_status"] == "cancelled" and sample["running"] is False
                for sample in samples)
        and samples[-1]["pending_action_id"] is None,
        "new_action_ids": sorted(new_ids), "samples": samples,
        "receipts": [_explore_progress_row(row) for row in rows
                     if row.get("tool") == "explore_segment" and row.get("resolved_at") is not None],
    }


def run_explore_fixture(args: argparse.Namespace, index: int) -> dict:
    if (not getattr(args, "saved_world_fixture", False) or not getattr(args, "isolated_mode", False)
            or not getattr(args, "_natural_run_token", None)):
        raise RuntimeError("探索验收只能使用已认领的隔离存档副本")
    studio = args.studio
    timeout = args.stage_timeout if args.stage_timeout is not None else 95.0
    started = time.monotonic()
    direction = EXPLORE_DIRECTIONS[args.explore_direction]
    redirect = EXPLORE_DIRECTIONS[args.explore_redirect]
    initial = natural_observation(studio)
    request = {
        "request_id": f"fixture-explore-{secrets.token_hex(8)}", "mode": "directional",
        "direction": direction, "allow_detours": True, "risk_policy": "survival", "return_anchor": "start",
        "stop_policy": "player_cancel_or_resource_limit", "max_segments": 120,
        "max_elapsed_s": min(21600, max(1, 2 * timeout + 60)),
    }
    record = {
        "index": index, "stage": EXPLORE_FIXTURE_STAGE, "difficulty": args.difficulty,
        "paper_started": True, "request": request, "redirect": redirect, "leg_timeout_s": timeout,
        "initial_observation": initial, "controls_verified": False, "movement_verified": False,
        "status": "fixture_unverified", "ok": False,
    }
    operations: dict[str, dict] = {}
    record["operations"] = operations
    url = ""
    try:
        if initial is None or initial.get("alive") is not True or not initial.get("position"):
            raise RuntimeError("探索开始前缺少存活且位置已确认的 Bridge 观察")
        create_url = f"{studio}/api/goals/explore"
        created = operations["create"] = http_json(create_url, request, timeout=8.0)
        goal_id = created.get("goal_id")
        if type(goal_id) is not int or goal_id <= 0:
            raise RuntimeError("创建探索未返回有效目标 ID")
        url = f"{studio}/api/goals/{goal_id}"
        operations["duplicate_create"] = http_json(create_url, request, timeout=8.0)
        queried = operations["query"] = http_json(url, timeout=4.0)
        if (any(result.get("goal_id") != goal_id or result.get("request_id") != request["request_id"]
                for result in operations.values()) or queried.get("direction") != direction
                or type(queried.get("intent_revision")) is not int):
            raise RuntimeError("创建、重复创建或查询未保留同一探索目标和主方向")
        intent_revision = queried["intent_revision"]
        record["initial_leg"] = _wait_explore_leg(studio, url, goal_id, intent_revision, timeout)
        paused = operations["pause"] = http_json(f"{url}/pause", {}, timeout=8.0)
        changed = operations["direction"] = http_json(f"{url}/direction", {"direction": redirect}, timeout=8.0)
        if (paused.get("status") != "paused_by_user" or changed.get("status") != "paused_by_user"
                or changed.get("direction") != redirect or changed.get("intent_revision") != intent_revision + 1):
            raise RuntimeError("暂停或改向未保留同一探索目标的可恢复状态")
        resumed = operations["resume"] = http_json(f"{url}/resume", {}, timeout=8.0)
        if (resumed.get("status") not in GOAL_RECOVERABLE_STATUSES
                or resumed.get("direction") != redirect or resumed.get("intent_revision") != intent_revision + 1):
            raise RuntimeError("恢复未启动已改向的探索目标")
        record["redirected_leg"] = _wait_explore_leg(studio, url, goal_id, intent_revision + 1, timeout)
        stopped = operations["cancel"] = http_json(f"{url}/cancel", {}, timeout=8.0)
        if stopped.get("status") != "cancelled" or any(result.get("goal_id") != goal_id for result in operations.values()):
            raise RuntimeError("探索生命周期未在同一目标上完成取消")
        watch = record["after_cancel"] = _watch_explore_cancel(studio, url, goal_id, time.time())
        record["controls_verified"] = watch["verified"]
        record["movement_verified"] = (record["initial_leg"]["movement_verified"]
                                       and record["redirected_leg"]["movement_verified"])
        if not record["controls_verified"]:
            record.update(status="cancel_unverified", detail="未证实取消后保持终态且没有新派发")
        elif not record["movement_verified"]:
            record.update(status="movement_unverified", detail="探索控制已验证，两段方向上的实际净推进证据不足")
        else:
            record.update(status="done", ok=True, detail="同一探索目标完成生命周期，两段净推进及取消后无派发均已核验")
    except (OSError, ValueError, RuntimeError) as error:
        record["detail"] = str(error)
    finally:
        if url and (operations.get("cancel") or {}).get("status") != "cancelled":
            try:
                record["cleanup_cancel"] = http_json(f"{url}/cancel", {}, timeout=8.0)
            except (OSError, ValueError):
                record["cleanup_cancel"] = {"status": "unverified"}
    record["duration_s"] = round(time.monotonic() - started, 1)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    return record


def run_once(args: argparse.Namespace, index: int) -> dict:
    ensure_runtime_marker_allows_launch(getattr(args, "_natural_run_token", None))
    ensure_studio(args)
    ensure_bridge(args)
    restart_block = getattr(args, "_bridge_restart_blocked", None)
    if restart_block is not None:
        return {
            "index": index,
            "stage": EXPLORE_FIXTURE_STAGE if getattr(args, "fixture_explore", False) else args.stage,
            "difficulty": args.difficulty,
            "ok": False,
            "status": "blocked",
            "paper_started": False,
            "duration_s": 0.0,
            "steps_done": 0,
            "steps_total": 0,
            "detail": bridge_restart_failure_detail(restart_block),
        }
    stop_server(args)
    natural_resume = getattr(args, "natural_resume", None)
    natural = uses_natural_harness(args)
    if not getattr(args, "continue_task", None) and not natural:
        reset_world(Path(args.server_dir).resolve(), isolated=getattr(args, "isolated_mode", False))
    process = start_server(args)
    if getattr(args, "isolated_mode", False):
        args._isolated_server_process = process
    if not getattr(args, "continue_task", None) and not natural:
        apply_world_rules(args)
    if getattr(args, "isolated_mode", False):
        args._isolated_server_started = True
    if not wait_for_bridge(args.studio, args=args):
        print(f"[{index}/{args.runs}] 桥接没有连上评测服务器")
        restart_block = getattr(args, "_bridge_restart_blocked", None)
        return {
            "index": index,
            "stage": EXPLORE_FIXTURE_STAGE if getattr(args, "fixture_explore", False) else args.stage,
            "difficulty": args.difficulty,
            "ok": False,
            "status": "blocked" if restart_block is not None else "bridge_unavailable",
            "paper_started": True,
            "duration_s": 0.0,
            "steps_done": 0,
            "steps_total": 0,
            "detail": bridge_restart_failure_detail(restart_block)
            if restart_block is not None else "桥接未连接",
        }
    if getattr(args, "fixture_explore", False):
        return run_explore_fixture(args, index)
    if uses_survival_scheduler(args):
        return run_adaptive_survival(args, index, natural_observation(args.studio))
    fixture_setup = prepare_fault_fixture(args)
    stages = stages_for(args)
    stage_records = []
    initial_observation = natural_observation(args.studio) if natural else None
    total_started = time.time()
    night = 0
    for stage in stages:
        stage_label = stage
        if stage == "M3_SLEEP":
            night += 1
            stage_label = f"M3_SLEEP_{night}"
            rcon(args.host, args.rcon_port, args.rcon_password, "time set night")
            rcon(args.host, args.rcon_port, args.rcon_password, "weather clear")
        started = time.time()
        resume_id = (natural_resume or getattr(args, "continue_task", None)) if not stage_records else None
        if resume_id:
            http_json(f"{args.studio}/api/run/resume", {"task_id": resume_id}, timeout=15.0)
        else:
            payload = {"stage": stage}
            if getattr(args, "budget_mode", "acceptance") == "adaptive" and stage in {f"S{i}" for i in range(7)}:
                payload["budget_mode"] = "adaptive"
            http_json(f"{args.studio}/api/run/start", payload, timeout=15.0)
        outer_timeout = stage_outer_timeout(args, stage)
        result, recovery_history, final_status = wait_for_stage_result(args, stage, outer_timeout)
        finished = time.time()
        final_goal = final_status.get("goal") if isinstance(final_status.get("goal"), dict) else {}
        accepted = bool(result.get("ok")) and (not natural or final_status.get("stage_complete") is True)
        detail = result.get("detail")
        if natural and result.get("ok") and not accepted:
            detail = "运行结果缺少阶段验收确认"
        stage_records.append({
            "stage": stage_label,
            **({"outer_timeout_s": outer_timeout, "final_observation": natural_observation(args.studio)} if natural else {}),
            "ok": accepted and (not natural_resume or not resume_id or final_status.get("task_id") == resume_id),
            "duration_s": round(finished - started, 1),
            "stage_started_at": started,
            "stage_finished_at": finished,
            "task_id": final_status.get("task_id"),
            "status": result.get("status"),
            "steps_done": result.get("steps_done", result.get("method_index", result.get("cursor"))),
            "steps_total": result.get("steps_total"),
            "detail": detail,
            "goal_id": final_goal.get("goal_id"),
            "goal_status": final_goal.get("status"),
            "goal_method_index": final_goal.get("method_index"),
            "stage_complete": final_status.get("stage_complete"),
            "final_goal_state": final_goal,
            "recovery_history": recovery_history,
        })
        print(json.dumps(stage_records[-1], ensure_ascii=False), flush=True)
        if not stage_records[-1]["ok"]:
            break
    result = stage_records[-1] if stage_records else {"ok": False, "detail": "没有执行阶段"}
    started = total_started
    duration = time.time() - started
    record = {
        "index": index,
        "stage": (
            "→".join(stages) + "（自然续跑）"
            if natural_resume
            else "S3→S4（续跑）"
            if getattr(args, "continue_task", None)
            else "S0→S1→S2→S3→S4"
            if getattr(args, "chain_s0_s4", False)
            else "S0→S1→S2→S3→S4→S5→S6"
            if getattr(args, "chain_s0_s6", False)
            else "S0→S1→S2→三夜"
            if getattr(args, "chain_survival", False)
            else args.stage
        ),
        "difficulty": args.difficulty,
        "ok": all(item["ok"] for item in stage_records),
        "paper_started": True,
        "duration_s": round(duration, 1),
        "steps_done": result.get("steps_done"),
        "steps_total": result.get("steps_total"),
        "detail": result.get("detail"),
        "stages": stage_records,
        **({"fixture_setup": fixture_setup} if fixture_setup else {}),
        **({
            "initial_observation": initial_observation,
            "stages_not_started": list(stages[len(stage_records):]),
        } if natural else {}),
    }
    print(
        f"[{time.strftime('%H:%M:%S')}] [{index}/{args.runs}] "
        f"{'通过' if record['ok'] else '失败'} "
        f"{record['duration_s']}s {record['steps_done']}/{record['steps_total']} {record['detail']}",
        flush=True,
    )
    return record


def stages_for(args: argparse.Namespace) -> tuple[str, ...]:
    if getattr(args, "fixture_explore", False):
        return (EXPLORE_FIXTURE_STAGE,)
    if getattr(args, "natural_resume", None):
        return SURVIVAL_STAGES[SURVIVAL_STAGES.index(args._source_continuation_manifest["stage"]):]
    if getattr(args, "continue_task", None):
        return ("S3", "S4")
    if getattr(args, "chain_s0_s6", False):
        return SURVIVAL_STAGES
    if getattr(args, "chain_s0_s4", False):
        return tuple(f"S{stage}" for stage in range(5))
    return (
        ("S0", "S1", "S2", "M3_SHELTER", "M3_SLEEP", "M3_SLEEP", "M3_SLEEP", "M3_EXIT")
        if getattr(args, "chain_survival", False)
        else (args.stage,)
    )


def configure_isolated_run(args: argparse.Namespace) -> None:
    args.runs = 1
    if uses_natural_harness(args):
        return
    if getattr(args, "chain_s0_s6", False):
        args.stage_timeout = max(args.stage_timeout, 3600.0)
    elif getattr(args, "chain_survival", False):
        args.stage_timeout = max(args.stage_timeout, 2700.0)


def stage_outer_timeout(args: argparse.Namespace, stage: str) -> float:
    if getattr(args, "natural_resume", None) and stage == args._source_continuation_manifest["stage"]:
        manifest = args._source_continuation_manifest
        deadline = manifest["hard_deadline_at"] if args.budget_mode == "adaptive" else manifest["deadline_at"]
        paused = is_goal_budget_paused(
            manifest["goal_status"], manifest.get("autonomy_reason"), manifest.get("autonomy_phase"),
            unresolved_action=manifest.get("unresolved_action"),
        )
        stopped = manifest["paused_at"] if paused else time.time()
        timeout = max(0.0, deadline - stopped) + STAGE_FINISH_GRACE_S
        return min(timeout, args.stage_timeout) if args.stage_timeout is not None else timeout
    if args.stage_timeout is not None:
        return args.stage_timeout
    from voxkin.agent.goals import goal_for_stage

    mode = args.budget_mode
    budget = goal_for_stage(stage, budget_mode=mode).budget
    wall = budget.hard_elapsed_s if mode == "adaptive" else budget.max_elapsed_s
    return wall + STAGE_FINISH_GRACE_S


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--budget-mode", choices=("acceptance", "adaptive"), default="acceptance",
                        help="正式验收使用固定预算；adaptive 交由监督器按进展恢复并执行任务硬上限。")
    parser.add_argument("--stage", default="S0", help="阶段名，对应 agent.plans.PLANS")
    parser.add_argument("--runs", type=int, default=10, help="重复次数")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25566, help="评测服务器端口")
    parser.add_argument("--rcon-port", type=int, default=25576)
    parser.add_argument("--rcon-password", default="voxkin")
    parser.add_argument("--server-dir", default=str(ROOT / "work/mc/eval_server"))
    parser.add_argument("--studio", default="http://127.0.0.1:8765")
    parser.add_argument("--difficulty", default="normal", choices=["peaceful", "easy", "normal", "hard"])
    parser.add_argument("--stage-timeout", type=float, default=None,
                        help="单次阶段外层超时（秒）；探索验收中是每个方向的观察时限，默认 95 秒")
    parser.add_argument("--server-timeout", type=float, default=120.0, help="服务器启停超时（秒）")
    parser.add_argument("--java", default=str(DEFAULT_JAVA))
    parser.add_argument(
        "--node",
        default=DEFAULT_NODE,
        help="桥接使用的 Node 可执行文件，也可用 VOXKIN_NODE 指定",
    )
    parser.add_argument(
        "--node-arg",
        action="append",
        default=[],
        dest="node_args",
        help="只传给 Bridge 的 Node 参数；可重复指定，例如 --node-arg=--jitless",
    )
    parser.add_argument("--bridge-entry", help="隔离评测使用的 Bridge 入口，仅允许 work/ 下的独立副本")
    parser.add_argument(
        "--bridge-restarts",
        type=int,
        default=0,
        help="隔离模式下 runner-owned Bridge 的意外退出重启次数；默认 0",
    )
    parser.add_argument("--continue-task", type=int, help="仅隔离模式：恢复复制的 S3 task，验收后继续 S4")
    parser.add_argument("--isolate-from", help="隔离评测的源服务器目录；启用后只运行副本")
    parser.add_argument("--isolate-target", help="新隔离副本路径，必须位于 work/mc/ 且不存在")
    parser.add_argument("--natural-start", action="store_true",
                        help="仅隔离模式：继承种子、生成全新三界和空背包，不注入时间、天气或物品")
    parser.add_argument("--natural-resume", type=int, metavar="TASK_ID",
                        help="仅隔离模式：复制已正常关闭的自然世界，从原阶段任务和剩余预算继续至 S6")
    parser.add_argument("--saved-world-fixture", action="store_true",
                        help="仅隔离模式：复制已正常保存的三界和玩家状态，以新账本执行指定阶段的故障复现")
    parser.add_argument("--fixture-explore", action="store_true",
                        help="仅存档复现：用真实探索 API 验收创建、暂停、改向、恢复与取消")
    parser.add_argument("--explore-direction", choices=tuple(EXPLORE_DIRECTIONS), default="east",
                        help="探索验收的初始方向（默认 east）")
    parser.add_argument("--explore-redirect", choices=tuple(EXPLORE_DIRECTIONS), default="north",
                        help="探索验收改向后的方向（默认 north）")
    parser.add_argument("--fixture-command", action="append", default=[],
                        help="仅存档复现：Bridge 就绪后、建新任务前执行一次复制世界的 Paper 布置指令，可重复")
    parser.add_argument("--brain-config", type=Path,
                        help="仅隔离模式：Studio 子进程读取外部私有 YAML 的 llm 和 brain")
    parser.add_argument("--isolate-port", type=int, default=ISOLATED_GAME_PORT)
    parser.add_argument("--isolate-rcon-port", type=int, default=ISOLATED_RCON_PORT)
    parser.add_argument("--isolate-studio-port", type=int, default=ISOLATED_STUDIO_PORT)
    parser.add_argument("--chain-survival", action="store_true", help="同一世界连续执行 S0→S1→S2")
    parser.add_argument(
        "--chain-s0-s4",
        action="store_true",
        help="仅隔离模式：同一世界从 S0 连续执行到 S4；任一阶段失败即停止",
    )
    parser.add_argument(
        "--chain-s0-s6",
        action="store_true",
        help="仅隔离模式：同一世界从 S0 连续执行到 S6；自然自适应模式由连续生存入口调度",
    )
    parser.add_argument("--output", type=Path, default=None, help="汇总 JSON 输出路径")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    natural_resume = getattr(args, "natural_resume", None)
    saved_world_fixture = getattr(args, "saved_world_fixture", False)
    commands = getattr(args, "fixture_command", ())
    if getattr(args, "fixture_explore", False):
        if not saved_world_fixture:
            raise SystemExit("--fixture-explore 必须与 --saved-world-fixture 同时使用")
        if commands or args.bridge_entry or args.stage != "S0":
            raise SystemExit("探索验收只使用标准 Bridge 和已保存的世界，不执行布置指令或 G1 阶段")
        if args.explore_direction == args.explore_redirect:
            raise SystemExit("探索验收的初始方向与改向后的方向必须不同")
    if commands and (not saved_world_fixture or len(commands) > 32
                     or any(not command.strip() or len(command) > 1024
                            or any(ord(char) < 32 for char in command) for command in commands)):
        raise SystemExit("故障布置需要存档复现模式，每轮最多 32 条非空的单行指令")

    if saved_world_fixture:
        if (args.natural_start or natural_resume is not None
                or args.continue_task is not None or args.chain_survival or args.chain_s0_s4 or args.chain_s0_s6):
            raise SystemExit("存档复现只能运行单个阶段，不能与自然开局或续跑混用")
        if not (args.isolate_from and args.isolate_target) or args.stage not in {f"S{i}" for i in range(7)}:
            raise SystemExit("存档复现要求隔离来源、目标和 S0–S6 中的单个阶段")
        if args.difficulty != "normal":
            raise SystemExit("存档复现使用 normal 难度")
        if args.stage_timeout is not None and (not math.isfinite(args.stage_timeout) or args.stage_timeout <= 0):
            raise SystemExit("阶段等待时限必须是有限正数")
    elif natural_resume is not None:
        if natural_resume < 1 or not (args.isolate_from and args.isolate_target):
            raise SystemExit("--natural-resume 必须指定正 task ID 和隔离来源/目标")
        if args.natural_start or args.continue_task is not None or args.chain_survival or args.chain_s0_s4 or args.chain_s0_s6:
            raise SystemExit("--natural-resume 不能与新世界、其他续跑或连跑选项混用")
        if args.stage != "S0" or args.difficulty != "normal":
            raise SystemExit("--natural-resume 的阶段及难度由原任务和世界决定")
        if args.stage_timeout is not None and (not math.isfinite(args.stage_timeout) or args.stage_timeout <= 0):
            raise SystemExit("--stage-timeout 必须是有限正数")
    elif getattr(args, "natural_start", False):
        if not (args.isolate_from and args.isolate_target):
            raise SystemExit("--natural-start 必须指定 --isolate-from 和 --isolate-target")
        if args.continue_task is not None or args.chain_survival or args.stage not in {f"S{i}" for i in range(7)}:
            raise SystemExit("--natural-start 不支持旧任务续跑或强制三夜等脚本")
        if args.difficulty != "normal":
            raise SystemExit("--natural-start 使用 normal 难度")
        if args.stage_timeout is not None and (not math.isfinite(args.stage_timeout) or args.stage_timeout <= 0):
            raise SystemExit("--stage-timeout 必须是有限正数")
    elif getattr(args, "stage_timeout", None) is None:
        args.stage_timeout = 900.0
    if getattr(args, "brain_config", None):
        if not (args.isolate_from and args.isolate_target):
            raise SystemExit("--brain-config 只允许隔离评测")
        args.brain_config = rooted_path(args.brain_config).resolve()
        if not args.brain_config.is_file():
            raise SystemExit("--brain-config 必须指向已存在的私有 YAML")

    if getattr(args, "bridge_entry", None):
        if not (args.isolate_from and args.isolate_target):
            raise SystemExit("--bridge-entry 只允许隔离评测")
        entry = rooted_path(Path(args.bridge_entry)).resolve()
        if not entry.is_relative_to((ROOT / "work").resolve()) or not entry.is_file():
            raise SystemExit("--bridge-entry 必须是 work/ 下已存在的文件")
        args.bridge_entry = str(entry)

    if getattr(args, "continue_task", None) is not None:
        if args.continue_task < 1 or not (args.isolate_from and args.isolate_target):
            raise SystemExit("--continue-task 必须指定正 task ID 和隔离来源/目标")
        if args.chain_s0_s4 or args.chain_s0_s6 or args.chain_survival:
            raise SystemExit("--continue-task 不能与新世界连跑选项混用")
        validate_continuation_source(args)
        args._planned_resume_task_id = args.continue_task
    if args.chain_s0_s6 and not (args.isolate_from and args.isolate_target):
        raise SystemExit("S0→S6 全流程只允许在新建隔离服务器副本中运行")
    if args.chain_s0_s4 and not (args.isolate_from and args.isolate_target):
        raise SystemExit("S0→S4 连跑只允许在新建隔离服务器副本中运行")
    if args.bridge_restarts < 0:
        raise SystemExit("--bridge-restarts 不能小于 0")
    if uses_natural_harness(args):
        with natural_launch_claim(args):
            if natural_resume is not None:
                validate_natural_resume_source(args)
            return run_configured_stages(args)
    return run_configured_stages(args)


def checkout_snapshot() -> dict:
    def git(*args: str) -> str | None:
        try:
            line = subprocess.run(
                ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
        return line.stdout.strip()

    commit = git("rev-parse", "HEAD")
    status = git("status", "--porcelain") if commit else None
    return {"commit": commit, "worktree_clean": status == "" if status is not None else None}


def package_version(manifest: Path) -> str | None:
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = payload.get("version") if isinstance(payload, dict) else None
    return version if isinstance(version, str) else None


def natural_trial_evidence(args: argparse.Namespace, started_at: float, before: dict) -> dict:
    server = Path(args.server_dir)
    log = server / "logs/run_stage_console.log"
    try:
        contents = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        contents = ""
    version_line = re.search(r"\[bootstrap\] Loading Paper (\S+) .*?for Minecraft (\S+)", contents)
    build, version = version_line.groups() if version_line else (None, None)
    process = getattr(args, "_isolated_server_process", None)
    return {
        "trial_id": server.name,
        "started_at": started_at,
        "finished_at": time.time(),
        **before,
        "checkout_after": checkout_snapshot(),
        "standard_bridge_entry": not bool(getattr(args, "bridge_entry", None)),
        "paper_build": build,
        "minecraft_version": version,
        "paper_ready_from_log": bool(re.search(r"Done \([0-9.]+s\)! For help", contents)),
        "paper_exit_code": process.poll() if process is not None else None,
        "paper_saved_all_dimensions": paper_saved_all_dimensions(server),
        "bridge_version": package_version(ROOT / "bridge/package.json"),
        "mineflayer_version": package_version(ROOT / "bridge/node_modules/mineflayer/package.json"),
        "brain_configured": bool(getattr(args, "brain_config", None)),
        "planned_stages": list(stages_for(args)),
    }


def run_configured_stages(args: argparse.Namespace) -> int:
    natural = uses_natural_harness(args)
    started_at = time.time()
    before = checkout_snapshot() if natural else {}
    if args.isolate_from or args.isolate_target:
        prepare_isolated(args)
        configure_isolated_run(args)

    studio_process = None
    records: list[dict] = []
    cleanup_errors: list[dict[str, str]] = []
    try:
        studio_process = ensure_studio(args)
        ensure_bridge(args)
        for index in range(1, args.runs + 1):
            records.append(run_once(args, index))
    finally:
        primary_error = sys.exc_info()[1]
        if getattr(args, "isolated_mode", False):
            if getattr(args, "_isolated_server_process", None) is not None:
                try:
                    stop_server(args)
                except BaseException as error:
                    cleanup_errors.append(_cleanup_error_record("Paper server", error))
            try:
                cleanup_errors.extend(stop_owned_bridge_processes(args))
            except BaseException as error:
                cleanup_errors.append(_cleanup_error_record("Bridge owned processes", error))
            try:
                stop_process(studio_process or getattr(args, "_studio_process", None))
            except BaseException as error:
                cleanup_errors.append(_cleanup_error_record("Studio", error))
        if cleanup_errors:
            args._cleanup_errors = list(cleanup_errors)
            for error in cleanup_errors:
                print(
                    f"[warn] 隔离资源清理失败: {json.dumps(error, ensure_ascii=False)}",
                    file=sys.stderr,
                    flush=True,
                )
            if primary_error is not None:
                try:
                    primary_error.cleanup_errors = list(cleanup_errors)
                except BaseException:
                    pass

    passed = [item for item in records if item["ok"]]
    durations = sorted(item["duration_s"] for item in passed)
    summary = {
        "stage": (
            EXPLORE_FIXTURE_STAGE
            if getattr(args, "fixture_explore", False)
            else "→".join(stages_for(args)) + "（自然续跑）"
            if getattr(args, "natural_resume", None)
            else "S3→S4（续跑）"
            if getattr(args, "continue_task", None)
            else "S0→S1→S2→S3→S4→S5→S6"
            if getattr(args, "chain_s0_s6", False)
            else "S0→S1→S2→S3→S4"
            if getattr(args, "chain_s0_s4", False)
            else "S0→S1→S2→三夜"
            if getattr(args, "chain_survival", False)
            else args.stage
        ),
        "difficulty": args.difficulty,
        "isolated": getattr(args, "isolated_mode", False),
        "budget_mode": getattr(args, "budget_mode", "acceptance"),
        **({"world_start": "natural", "world_seed": args.natural_seed}
           if getattr(args, "natural_start", False) else {}),
        **({
            "world_start": "saved_world_fixture",
            "world_seed": args.natural_seed,
            "fixture_source": str(rooted_path(Path(args.isolate_from)).resolve()),
        } if getattr(args, "saved_world_fixture", False) else {}),
        "node": {
            "path": args.node,
            "args": list(args.node_args),
            "version": node_version(args.node),
            "bridge_entry": str(getattr(args, "bridge_entry", None) or "bridge/minecraft_bridge.js"),
        },
        "bridge_restart_budget": args.bridge_restarts,
        "bridge_restart_history": list(getattr(args, "_bridge_restart_history", [])),
        "cleanup_errors": list(cleanup_errors),
        "runs": len(records),
        "passed": len(passed),
        "success_rate": round(len(passed) / len(records), 3) if records else 0.0,
        "p50_s": median(durations) if durations else None,
        "min_s": durations[0] if durations else None,
        "max_s": durations[-1] if durations else None,
        "records": records,
        **({"evidence": natural_trial_evidence(args, started_at, before)} if natural else {}),
    }
    if natural and records and "required_stages" in records[0]:
        summary["evidence"]["planned_stages"] = records[0]["required_stages"]
    natural_resume = getattr(args, "natural_resume", None)
    resume_id = natural_resume or getattr(args, "continue_task", None)
    if resume_id:
        source = rooted_path(Path(args.isolate_from)).resolve()
        source_after = continuation_manifest(source, resume_id, natural=bool(natural_resume))
        summary["continuation"] = {
            "source": str(source),
            "target": str(Path(args.server_dir).resolve()),
            "source_before": args._source_continuation_manifest,
            "source_unchanged": source_after == args._source_continuation_manifest,
            **({"mode": "natural", "resumed_task_id": resume_id} if natural_resume else {}),
        }
    registry = (
        Path(args.isolated_studio_dir) / "runs/registry"
        if getattr(args, "isolated_mode", False)
        else ROOT / "runs/registry"
    )
    registry.mkdir(parents=True, exist_ok=True)
    report_name = EXPLORE_FIXTURE_STAGE if getattr(args, "fixture_explore", False) else args.stage
    target = args.output.resolve() if args.output is not None else registry / f"{report_name}-{int(time.time())}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    database = registry.parent.parent / "data" / "tasks.db"
    if database.is_file():
        # 在同一盘上保留相对路径，便于连同账本一并搬走；Windows 跨盘没有相对路径。
        same_drive = database.resolve().drive.lower() == target.drive.lower()
        summary["task_database"] = Path(os.path.relpath(database, target.parent)).as_posix() if same_drive else database.as_posix()
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\n{summary['stage']} {args.difficulty}: {summary['passed']}/{summary['runs']} "
        f"通过，P50 {summary['p50_s']}s，汇总写入 {target}"
    )
    return 0 if summary["passed"] == summary["runs"] and not cleanup_errors else 1


if __name__ == "__main__":
    sys.exit(main())
