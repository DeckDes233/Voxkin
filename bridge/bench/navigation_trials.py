from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from aiohttp import WSMsgType, web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import run_stage as paper

ACTOR = "NavFixture"
LEADER = "NavTarget"
HOST = "127.0.0.1"
OVERWORLD = "minecraft:overworld"
NETHER = "minecraft:the_nether"
Y = 212


@dataclass(frozen=True)
class Scene:
    name: str
    start: tuple[float, ...] = (0.5, Y, 0.5)
    goal: tuple[int, ...] = (26, Y, 0)
    blocks: tuple[str, ...] = ()
    dimension: str = OVERWORLD
    event: str = ""
    blocked: bool = False


STAIRS = (
    "fill 9 212 -2 32 212 2 stone", "fill 8 212 -2 8 212 2 oak_stairs[facing=east]",
    "fill 15 213 -2 32 213 2 stone", "fill 14 213 -2 14 213 2 oak_stairs[facing=east]",
)
SCENES = (
    Scene("straight"),
    Scene("small_obstacle", blocks=("fill 9 212 -1 10 213 1 stone",)),
    Scene("stairs_up", goal=(26, 214, 0), blocks=STAIRS),
    Scene("stairs_down", start=(26.5, 214, 0.5), goal=(0, Y, 0), blocks=STAIRS),
    Scene("narrow_tunnel", blocks=("fill -1 212 -1 28 214 1 stone", "fill -1 212 0 28 213 0 air")),
    Scene("water_detour", blocks=("fill 8 210 -2 13 210 2 stone", "fill 8 211 -2 13 211 2 water")),
    Scene("large_building", blocks=("fill 8 212 -3 19 217 5 stone",)),
    Scene("equal_routes", blocks=("fill 10 212 -4 12 214 4 stone",)),
    Scene("dynamic_wall", event="wall"),
    Scene("moving_target", start=(2.5, Y, 0.5), event="follow"),
    Scene("sealed_goal", goal=(26, Y, 0), blocks=("fill 23 211 -3 29 216 3 bedrock",), blocked=True),
    Scene("alternating_target", start=(8.5, Y, 0.5), event="alternate"),
    Scene("nether_level_run", goal=(17, Y, 0), dimension=NETHER),
    Scene("relocate_pickup", event="ore", blocks=("setblock 1 212 0 iron_ore", "setblock 0 212 1 deepslate_diamond_ore",
                                                "setblock 1 214 0 stone", "setblock 0 214 1 stone")),
)


class Bridge:
    def __init__(self) -> None:
        self.ws: web.WebSocketResponse | None = None
        self.state: dict = {}
        self.results: dict[str, asyncio.Future] = {}

    async def endpoint(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        if self.ws is not None and not self.ws.closed:
            raise web.HTTPConflict()
        await ws.prepare(request)
        self.ws = ws
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                packet = message.json()
                if packet.get("type") == "hello":
                    await ws.send_json({"type": "welcome", "name": "navigation-fixture"})
                    await ws.send_json({"type": "survival_activity", "running": True})
                elif packet.get("type") == "state":
                    self.state = packet["data"]
                elif packet.get("type") == "action_result":
                    result = self.results.get(packet.get("action_id"))
                    if result and not result.done():
                        result.set_result(packet)
                elif packet.get("type") in {"death", "respawn"}:
                    await ws.send_json({"type": "lifecycle_ack", "event_type": packet["type"],
                                        "lifecycle_id": packet.get("lifecycle_id")})
        finally:
            self.ws = None
        return ws

    async def ready(self, predicate, timeout: float = 40) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.state.get("ready") and predicate(self.state):
                return self.state
            if self.ws is not None and not self.ws.closed:
                await asyncio.wait_for(self.ws.send_json({"type": "state_request"}), timeout=1)
            await asyncio.sleep(0.25)
        raise asyncio.TimeoutError("Bridge 等待世界/脚位观察超时")

    async def action(self, identifier: str, tool: str, arguments: dict, timeout: float = 20) -> dict:
        if self.ws is None or self.ws.closed:
            return {"status": "disconnected"}
        self.results[identifier] = result = asyncio.get_running_loop().create_future()
        try:
            await self.ws.send_json({"type": "action", "action_id": identifier, "tool": tool,
                                     "arguments": arguments, "timeout_s": timeout, "session_id": self.state["session_id"]})
            return await asyncio.wait_for(result, timeout=timeout + 2)
        except asyncio.TimeoutError:
            if self.ws is not None and not self.ws.closed:
                await self.ws.send_json({"type": "action_cancel", "action_id": identifier})
            return {"status": "fixture_receipt_timeout"}
        finally:
            self.results.pop(identifier, None)


def stamp() -> int:
    return round(time.time() * 1000)


def position(value: dict) -> tuple[float, ...]:
    return tuple(value[axis] for axis in "xyz")


def prepare_fixture_server(args: argparse.Namespace) -> None:
    paper.validate_isolated_ports(args.isolate_port, args.isolate_rcon_port, args.isolate_studio_port)
    source, target = paper.validate_isolated_paths(args.isolate_from, args.isolate_target)
    if not all((source / name).is_file() for name in ("paper.jar", "eula.txt", "server.properties")):
        raise SystemExit("隔离模板缺少已同意 EULA 的 Paper 安装")
    args.natural_seed = paper.read_natural_seed(source, args.node)
    target.mkdir(parents=True)
    for name in ("paper.jar", "eula.txt", "cache", "libraries", "versions"):
        entry = source / name
        if entry.is_dir():
            shutil.copytree(entry, target / name)
        elif entry.is_file():
            shutil.copy2(entry, target / name)
    (target / "server.properties").touch()
    args.rcon_password = secrets.token_urlsafe(24)
    args.server_dir = str(target)
    args.port = args.isolate_port
    args.rcon_port = args.isolate_rcon_port
    args.isolated_mode = True
    paper.configure_server_properties(target, args.port, args.rcon_port, args.rcon_password, natural_seed=args.natural_seed)
    with (target / "server.properties").open("a", encoding="utf-8") as properties:
        properties.write("level-type=minecraft:flat\nview-distance=6\nsimulation-distance=6\n")


def wait_for_paper(args: argparse.Namespace, process: subprocess.Popen) -> str:
    deadline = time.monotonic() + args.server_timeout
    console = Path(args.server_dir) / "logs/run_stage_console.log"
    prefix = "This server is running Paper version "
    while time.monotonic() < deadline and process.poll() is None:
        try:
            response = paper.rcon(HOST, args.rcon_port, args.rcon_password, "list", timeout=2)
            banner = next((line.split(prefix, 1)[1] for line in console.read_text(
                encoding="utf-8", errors="replace").splitlines() if prefix in line), None)
        except OSError:
            time.sleep(0.5)
            continue
        if response and banner:
            return "Paper " + banner
        time.sleep(0.5)
    raise RuntimeError("Paper 游戏端口已开放，但未同时收到启动版本和 RCON 回执")


def paper_ore_inventory(args: argparse.Namespace) -> dict:
    # 用服务器存盘的背包验收，避免 RCON 文字渲染的引号和格式差异。
    identity = UUID(bytes=hashlib.md5(f"OfflinePlayer:{ACTOR}".encode()).digest(), version=3)
    path = (Path(args.server_dir) / "world/playerdata" / f"{identity}.dat").resolve()
    script = (
        "const fs=require('node:fs'),nbt=require('prismarine-nbt');"
        "nbt.parse(fs.readFileSync(process.argv[1])).then(r=>{"
        "const ore={diamond:0,raw_iron:0};"
        "for(const slot of nbt.simplify(r.parsed).Inventory??[]){"
        "const item=slot.id?.replace(/^minecraft:/,'');"
        "if(Object.hasOwn(ore,item))ore[item]+=slot.count??slot.Count;"
        "}process.stdout.write(JSON.stringify(ore));"
        "}).catch(error=>{console.error(error.message);process.exitCode=1});"
    )
    raw = subprocess.check_output([args.node, "-e", script, str(path)], cwd=args.checkout / "bridge", text=True, timeout=15)
    return json.loads(raw)


def traces(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", errors="replace") as lines:
        return [json.loads(line.split(" NAV_TRACE ", 1)[1]) for line in lines if " NAV_TRACE " in line]


def metrics(frames: list[dict], before: list[float], after: list[float], start: int, counter_start=None) -> dict:
    if len(frames) < 2:
        return {"samples": len(frames), "source": "insufficient_trace"}
    angles = [frame["yaw_rad"] for frame in frames if frame["yaw_rad"] is not None]
    resultant = math.hypot(sum(map(math.cos, angles)), sum(map(math.sin, angles))) / len(angles) if angles else None
    elapsed = (frames[-1]["sampled_at_ms"] - frames[0]["sampled_at_ms"]) / 1000
    first = counter_start if counter_start is not None else frames[0]
    counter = lambda key: frames[-1][key] - first[key]
    stationary = sum(not frame["horizontal_movement"] for frame in frames[:-1])
    vectors = [(b["position"]["x"] - a["position"]["x"], b["position"]["z"] - a["position"]["z"])
               for a, b in zip(frames, frames[1:]) if a["position_discontinuities"] == b["position_discontinuities"]]
    directions = [(x, z) for x, z in vectors if math.hypot(x, z) > 0.06]
    reversals = sum(x1 * x2 + z1 * z2 < -0.5 * math.hypot(x1, z1) * math.hypot(x2, z2)
                    for (x1, z1), (x2, z2) in zip(directions, directions[1:]))
    livelock = next((frame["sampled_at_ms"] for frame in frames if frame["livelock"]), None)
    return {
        "source": "Bridge physics frames", "samples": len(frames), "elapsed_s": elapsed,
        "yaw_circular_variance": max(0, 1 - resultant) if resultant is not None else None,
        "yaw_sweep_deg": math.degrees(sum(abs(math.remainder(b - a, math.tau)) for a, b in zip(angles, angles[1:]))),
        "yaw_largest_step_deg": math.degrees(max(
            (abs(math.remainder(b - a, math.tau)) for a, b in zip(angles, angles[1:])), default=0)),
        "movement_continuity": 1 - stationary / (len(frames) - 1),
        "sampled_idle_s": stationary * elapsed / (len(frames) - 1),
        "effective_speed_blocks_s": math.dist(before, after) / elapsed if elapsed else None,
        "distance_walked": counter("distance_walked"), "replans": counter("replans"), "failures": counter("failures"),
        "backtracking": reversals, "revisits": counter("revisits"),
        "goal_updates": counter("goal_updates"), "path_updates": counter("path_updates"),
        "first_livelock_s": (livelock - start) / 1000 if livelock is not None else None,
        "position_discontinuities": counter("position_discontinuities"),
    }


async def visit(harness: Bridge, args: argparse.Namespace, scene: Scene, trial: int) -> dict:
    async def world(command: str) -> str:
        return await asyncio.to_thread(paper.rcon, HOST, args.rcon_port, args.rcon_password, command)

    async def fixture(command: str) -> str:
        reply = await world(f"execute in {scene.dimension} run {command}")
        if any(error in reply for error in ("not loaded", "out of this world", "Unknown or incomplete",
                                             "No player was found", "No entity was found")):
            raise RuntimeError(f"{command}: {reply}")
        return reply

    async def feet() -> list[float]:
        reply = await world(f"data get entity {ACTOR} Pos")
        values = re.findall(r"(-?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?)d", reply)
        if len(values) != 3:
            raise ValueError(f"Paper 未返回预期的角色坐标：{reply}")
        return list(map(float, values))

    for command in ("forceload add -16 -16 47 15",
                    "fill 38 211 -2 43 211 2 stone",
                    f"tp {ACTOR} 40.5 {Y} 0.5 0 0",
                    f"execute if entity {LEADER} run tp {LEADER} 41.5 {Y} 0.5",
                    "fill -4 211 -7 34 218 7 air",
                    "fill -4 211 -7 34 211 7 stone",
                    *scene.blocks):
        await fixture(command)
    if scene.event == "ore":
        await world(f"clear {ACTOR}")
        await world(f"give {ACTOR} minecraft:iron_pickaxe 1")
    start_position = scene.start
    await fixture(f"tp {ACTOR} {' '.join(map(str, start_position))} 0 0")
    await harness.ready(lambda state: state["dimension"].removeprefix("minecraft:") ==
                        scene.dimension.removeprefix("minecraft:") and state.get("position") and
                        math.dist(position(state["position"]), start_position) < 0.25, 15)
    await asyncio.sleep(0.2)
    before = await feet()
    start = stamp()
    action_id = f"nav-{trial}-{scene.name}-{uuid4().hex[:6]}"
    marker: dict = {}
    if scene.event in {"follow", "alternate"}:
        lead_start = 12.5 if scene.event == "follow" else 5.5
        await fixture(f"tp {LEADER} {lead_start} {Y} 0.5")
        await asyncio.sleep(0.3)
        start = stamp()
        receipt = await harness.action(action_id, "follow_player", {"player": LEADER, "distance": 2})
        if receipt.get("status") == "succeeded":
            targets = [14.5, 16.5, 18.5, 20.5, 20.7, 20.5, 20.7] if scene.event == "follow" else [11.5, 5.5] * 4
            for x in targets:
                await asyncio.sleep(0.55 if scene.event == "follow" else 0.8)
                await fixture(f"tp {LEADER} {x} {Y} 0.5")
            last = targets[-1]
            await asyncio.sleep(2)
            marker["target_x"] = last
        await harness.action(action_id + "-stop", "stop", {})
    elif scene.event == "ore":
        receipt = await harness.action(action_id, "explore_mining_site", {"connected_route": True, "min_distance": 8})
        marker["ore_pickup"] = (receipt.get("data") or {}).get("ore_pickup")
    else:
        x, y, z = scene.goal
        task = asyncio.create_task(harness.action(action_id, "goto", {
            "x": x, "y": y, "z": z, "dry_only": True, "nether_safe": scene.dimension == NETHER,
        }))
        if scene.event == "wall":
            while not task.done() and stamp() - start < 6000:
                current = await feet()
                if current[0] >= 3:
                    await fixture("fill 16 212 -2 16 213 2 stone")
                    marker["wall_placed_at_ms"] = stamp()
                    break
                await asyncio.sleep(0.1)
        receipt = await task
    end = stamp()
    after = await feet()
    status = receipt.get("status")
    if scene.event in {"follow", "alternate"}:
        passed = status == "succeeded" and "target_x" in marker and math.dist(after, (marker["target_x"], Y, 0.5)) <= 2.85
    elif scene.event == "ore":
        marker["relocation_verified"] = status == "succeeded" and math.hypot(after[0] - before[0], after[2] - before[2]) >= 8
        passed = None
    elif scene.blocked:
        passed = status in {"failed", "blocked"} and math.dist(after, scene.goal) > 2.75
    else:
        passed = status == "succeeded" and math.dist(after, scene.goal) <= 2.75
        if scene.event == "wall":
            passed = passed and "wall_placed_at_ms" in marker
    print(f"{trial} {scene.name}: {status}, accepted={passed}, Paper {after}", flush=True)
    return {"scene": scene.name, "action_id": action_id, "start_ms": start, "end_ms": end,
            "before_paper": before, "after_paper": after, "receipt_status": status,
            "receipt_detail": receipt.get("detail"), "accepted": passed, **marker}


async def benchmark(args: argparse.Namespace, folder: Path, revision: str, scenes: list[Scene]) -> list[dict]:
    harness = Bridge()
    app = web.Application()
    app.router.add_get("/ws/bridge", harness.endpoint)
    runner = web.AppRunner(app, shutdown_timeout=1)
    await runner.setup()
    logs = folder / f"{revision}-bridge.log"
    process = leader = None
    outcomes = []
    with logs.open("xb") as stream:
        try:
            await web.TCPSite(runner, HOST, args.isolate_studio_port).start()
            env = dict(os.environ, MC_HOST=HOST, MC_PORT=str(args.port), MC_VERSION="1.21.1",
                       MC_USERNAME=ACTOR, MC_AUTH="offline", VOXKIN_NAV_TRACE="1", VOXKIN_INDEPENDENT="0",
                       VOXKIN_WS=f"ws://{HOST}:{args.isolate_studio_port}/ws/bridge")
            process = subprocess.Popen([args.node, *args.node_arg, "bridge/minecraft_bridge.js"],
                                       cwd=args.checkout, env=env, stdout=stream, stderr=subprocess.STDOUT)
            await harness.ready(lambda state: True, 55)
            probe = await harness.action("navigation-fixture-probe", "inventory", {}, 5)
            if probe.get("status") != "succeeded":
                raise RuntimeError(f"未收到真实 Bridge 探测回执：{probe.get('status')}")
            if any(scene.event in {"follow", "alternate"} for scene in scenes):
                client = ("import mineflayer from 'mineflayer'; "
                          "import {applyProtocol767ItemFormat} from './protocol_767.js'; "
                          "applyProtocol767ItemFormat(); const bot=mineflayer.createBot({host:'127.0.0.1',"
                          "port:Number(process.env.MC_PORT),username:'NavTarget',auth:'offline',version:'1.21.1'});"
                          "bot.on('end',()=>process.exit(0));")
                leader = subprocess.Popen([args.node, *args.node_arg, "--input-type=module", "-e", client],
                                          cwd=Path(args.checkout) / "bridge",
                                          env=env, stdout=stream, stderr=subprocess.STDOUT)
                await harness.ready(lambda state: LEADER in [p["name"] for p in state.get("players", [])])
            with (folder / "receipts.jsonl").open("x", encoding="utf-8", buffering=1) as receipts:
                for trial, scene in enumerate(scenes, 1):
                    try:
                        outcome = await visit(harness, args, scene, trial)
                    except (asyncio.TimeoutError, OSError, RuntimeError, ValueError) as error:
                        print(f"{trial} {scene.name}: fixture error ({type(error).__name__}) {error}", flush=True)
                        outcome = {"scene": scene.name, "accepted": None, "fixture_error": str(error)}
                    outcomes.append(outcome)
                    receipts.write(json.dumps(outcome, ensure_ascii=False) + "\n")
                    if process.poll() is not None:
                        break
        finally:
            paper.stop_process(leader)
            paper.stop_process(process)
            if harness.ws is not None:
                await harness.ws.close()
            await runner.cleanup()
    frames = traces(logs)
    for outcome in outcomes:
        if "start_ms" not in outcome:
            continue
        start, end = outcome["start_ms"], outcome["end_ms"]
        samples = [frame for frame in frames if start <= frame["sampled_at_ms"] <= end]
        first = next((frame for frame in reversed(frames) if start - 200 <= frame["sampled_at_ms"] < start), None)
        outcome["metrics"] = metrics(samples, outcome["before_paper"], outcome["after_paper"], start, first)
        with (folder / f"{outcome['scene']}-trace.jsonl").open("x", encoding="utf-8") as stream:
            for sample in samples:
                stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
    return outcomes


def main() -> None:
    parser = argparse.ArgumentParser(description="使用真实 Paper 和 Bridge 执行独立导航场景。")
    parser.add_argument("--template", dest="isolate_from", type=Path, required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--active-marker", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--java", required=True)
    parser.add_argument("--node", default=paper.DEFAULT_NODE)
    parser.add_argument("--node-arg", action="append", default=[])
    parser.add_argument("--game-port", dest="isolate_port", type=int, required=True)
    parser.add_argument("--rcon-port", dest="isolate_rcon_port", type=int, required=True)
    parser.add_argument("--fixture-port", dest="isolate_studio_port", type=int, required=True)
    parser.add_argument("--scene", action="append", default=[], choices=[scene.name for scene in SCENES])
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.id):
        parser.error("id 只接受字母、数字、下划线和短横线")
    active = json.loads(args.active_marker.read_text(encoding="utf-8-sig"))
    if not isinstance(active, dict) or any(active.get(flag) is True for flag in
                                           ("cleanup_pending", "runtime_blocked", "runtime_active")):
        raise SystemExit("主项目 marker 尚未允许独立实机运行")
    requested = {args.isolate_port, args.isolate_rcon_port, args.isolate_studio_port}
    claim = active.get("natural_stage_run") or {}
    if requested & set((claim.get("ports") or {}).values()):
        raise SystemExit("主项目 marker 已预留本次要求的端口")
    status = subprocess.check_output(["git", "status", "--porcelain", "--", "bridge"], cwd=args.checkout, text=True)
    if status.strip():
        raise SystemExit("受检 Bridge 必须来自可辨认的提交；请先提交")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=args.checkout, text=True).strip()
    args.host = HOST
    args.natural_start = True
    args.isolate_target = ROOT / "work/mc" / f"navigation-{args.id}"
    args.server_timeout = 75
    folder = ROOT / "work" / "navigation" / args.id
    folder.mkdir(parents=True, exist_ok=False)
    scenes = [scene for scene in SCENES if not args.scene or scene.name in args.scene]
    with paper.natural_launch_claim(args):
        prepare_fixture_server(args)
        try:
            process = paper.start_server(args)
            version = wait_for_paper(args, process)
            if "Paper" not in version or not re.search(r"\b1\.21\.1(?:\b|[-_])(?!(?:\.\d))", version):
                raise RuntimeError(f"需要 Paper Java 1.21.1：{version}")
            args.difficulty = "peaceful"
            paper.apply_world_rules(args)
            paper.rcon(HOST, args.rcon_port, args.rcon_password, "gamerule doDaylightCycle false")
            report = {"trial_id": args.id, "test_type": "paper_bridge_injected_navigation",
                      "model": None, "commit": revision, "minecraft": version, "seed": args.natural_seed,
                      "scenes": asyncio.run(benchmark(args, folder, revision, scenes))}
        finally:
            if getattr(args, "_isolated_server_process", None) is not None:
                try:
                    paper.stop_server(args)
                    args._isolated_server_process.wait(timeout=20)
                except (OSError, SystemExit, subprocess.TimeoutExpired):
                    args._cleanup_errors = ["Paper 尚未退出"]
                    raise
        for scene in report["scenes"]:
            if scene["scene"] == "relocate_pickup" and "relocation_verified" in scene:
                scene["paper_ore_inventory"] = paper_ore_inventory(args)
                scene["accepted"] = scene["relocation_verified"] and all(scene["paper_ore_inventory"].values())
                print(f"relocate_pickup saved inventory: {scene['paper_ore_inventory']}, accepted={scene['accepted']}", flush=True)
        (folder / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(folder / "summary.json", flush=True)


if __name__ == "__main__":
    main()
