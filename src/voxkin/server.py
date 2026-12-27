from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import time
import uuid
from pathlib import Path

from aiohttp import WSMsgType, web

from voxkin.audio.capture import Microphone
from voxkin.audio.wav import arrays_to_wav_bytes
from voxkin.audio.websocket import WebSocketAudioSink
from voxkin.behavior import registry_snapshot
from voxkin.bridge.socket import BridgeEndpoint
from voxkin.config import update_config_file
from voxkin.explore_routes import ExploreRoutes
from voxkin.logging_setup import tail_log
from voxkin.runtime import Runtime
from voxkin.services import ServiceError

STATIC_DIR = Path(__file__).with_name("studio")
logger = logging.getLogger("voxkin")

class StudioServer:
    def __init__(self, runtime: Runtime, config_path: Path) -> None:
        self.runtime = runtime
        self.config_path = config_path
        self.started_at = time.monotonic()
        self.bridge = BridgeEndpoint(runtime, self._start_turn, self._log_turn_error)

    def _start_turn(self, text: str, request_id: str | None = None, *, player: str = "") -> asyncio.Task:
        pipeline = self.runtime.pipeline
        prepare_stop = getattr(pipeline, "prepare_game_stop", None)
        stop_epoch = prepare_stop(text) if callable(prepare_stop) else None
        stop = {"stop_epoch": stop_epoch} if stop_epoch is not None else {}
        task = asyncio.create_task(pipeline.respond(text, request_id, player=player, **stop))
        task.add_done_callback(self._log_turn_error)
        return task

    @staticmethod
    def _log_turn_error(task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning("对话回合失败：%s", error)

    def build(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/static/{name}", self.static_file)
        app.router.add_get("/api/status", self.status)
        app.router.add_get("/api/bridge/state", self.bridge_state)
        app.router.add_post("/api/say", self.say)
        app.router.add_post("/api/interrupt", self.interrupt)
        app.router.add_post("/api/tts", self.tts)
        app.router.add_post("/api/stt", self.stt)
        app.router.add_get("/api/metrics", self.metrics)
        app.router.add_get("/api/persona/registry", self.persona_registry)
        app.router.add_get("/api/logs", self.logs)
        app.router.add_get("/api/audio/devices", self.audio_devices)
        app.router.add_get("/api/services", self.services)
        app.router.add_post("/api/services/{name}/{action}", self.service_action)
        app.router.add_get("/api/mic", self.mic_status)
        app.router.add_post("/api/mic/start", self.mic_start)
        app.router.add_post("/api/mic/stop", self.mic_stop)
        app.router.add_get("/api/run/status", self.run_status)
        ExploreRoutes(getattr(self.runtime, "run_manager", None)).register(app.router)
        app.router.add_post("/api/run/start", self.run_start)
        app.router.add_post("/api/run/survival/start", self.run_survival_start)
        app.router.add_post("/api/run/resume", self.run_resume)
        app.router.add_post("/api/run/stop", self.run_stop)
        app.router.add_get("/api/run/queue", self.run_queue_status)
        app.router.add_post("/api/run/queue", self.run_enqueue)
        app.router.add_post("/api/run/queue/resume", self.run_queue_resume)
        app.router.add_delete("/api/run/queue/{task_id}", self.run_queue_cancel)
        app.router.add_post("/api/config", self.update_config)
        app.router.add_post("/api/llm/test", self.llm_test)
        app.router.add_get("/ws", self.websocket)
        app.router.add_get("/ws/bridge", self.bridge.serve)
        app.router.add_get("/ws/audio", self.audio_socket)
        return app

    async def index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def persona_registry(self, request: web.Request) -> web.Response:
        return web.json_response({
            "enabled": self.runtime.config.interaction.vkil_enabled,
            "local_ack_behavior_id": "B01" if self.runtime.config.interaction.studio_local_ack else None,
            "registry": registry_snapshot(),
            "capabilities": {"studio": "2d_semantic_avatar", "fabric": "pcm_audio_only",
                             "render_receipt": "visible_double_request_animation_frame"},
        })

    async def static_file(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        target = (STATIC_DIR / name).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(target)

    async def status(self, request: web.Request) -> web.Response:
        studio = request.query.get("view") == "studio"
        payload = self.runtime.status(studio=True) if studio else self.runtime.status()
        payload["uptime_s"] = round(time.monotonic() - self.started_at, 1)
        if studio:
            return web.json_response(payload)
        payload["config_path"] = str(self.config_path)
        payload["mic"] = self.runtime.mic_status()
        return web.json_response(payload)

    async def bridge_state(self, request: web.Request) -> web.Response:
        """桥接最近一帧世界状态；用来判断 bot 是否已经进世界。"""
        dispatcher = self.runtime.dispatcher
        state = dispatcher.state_snapshot()
        age = dispatcher.state_age_s()
        return web.json_response(
            {
                "connected": dispatcher.connected,
                "ready": (
                    dispatcher.connected
                    and state.get("ready") is True
                    and state.get("alive") is not False
                    and bool(state.get("position"))
                ),
                "age_s": age if math.isfinite(age) else None,
                "state": self.bridge.studio_world(state),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def say(self, request: web.Request) -> web.Response:
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text="text 不能为空")
        request_id = uuid.uuid4().hex[:12]
        wait = bool(body.get("wait"))
        turn = self._start_turn(text, request_id)
        if wait:
            summary = await turn
            return web.json_response({"request_id": request_id, "summary": summary})
        return web.json_response({"request_id": request_id, "accepted": True})

    async def interrupt(self, request: web.Request) -> web.Response:
        await self.runtime.pipeline.interrupt("manual")
        return web.json_response({"interrupted": True})

    async def tts(self, request: web.Request) -> web.Response:
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text="text 不能为空")
        started = time.perf_counter()
        chunks = []
        first_audio: float | None = None
        async for pcm in self.runtime.tts.synthesize(text):
            if first_audio is None:
                first_audio = time.perf_counter()
            chunks.append(pcm)
        payload = arrays_to_wav_bytes(chunks, self.runtime.tts.sample_rate)
        return web.Response(
            body=payload,
            content_type="audio/wav",
            headers={
                "X-First-Audio-Ms": str(round(((first_audio or started) - started) * 1000, 1)),
                "X-Total-Ms": str(round((time.perf_counter() - started) * 1000, 1)),
            },
        )

    async def stt(self, request: web.Request) -> web.Response:
        reader = await request.multipart()
        field = await reader.next()
        if field is None or field.name != "file":
            raise web.HTTPBadRequest(text="需要 multipart 字段 file")
        import soundfile as sf

        data = await field.read()
        try:
            audio, rate = sf.read(io.BytesIO(data), dtype="float32")
        except (sf.SoundFileError, ValueError) as error:
            raise web.HTTPBadRequest(text="无法读取录音文件，请上传有效的音频") from error
        if not audio.size:
            raise web.HTTPBadRequest(text="录音文件不含音频样本")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if rate != 16000:
            raise web.HTTPBadRequest(text=f"采样率必须为 16000，收到 {rate}")
        started = time.perf_counter()
        text = await asyncio.to_thread(self.runtime.stt.transcribe, audio)
        return web.json_response(
            {
                "text": text,
                "stt_ms": round((time.perf_counter() - started) * 1000, 1),
            }
        )

    async def metrics(self, request: web.Request) -> web.Response:
        limit = int(request.query.get("limit", "20"))
        return web.json_response(
            {
                "aggregate": self.runtime.metrics.aggregate(),
                "recent": self.runtime.metrics.recent(limit),
            }
        )

    async def logs(self, request: web.Request) -> web.Response:
        lines = int(request.query.get("lines", "200"))
        return web.json_response({"lines": tail_log(lines)})

    async def mic_status(self, request: web.Request) -> web.Response:
        return web.json_response(self.runtime.mic_status())

    async def mic_start(self, request: web.Request) -> web.Response:
        return web.json_response(await self.runtime.start_mic())

    async def mic_stop(self, request: web.Request) -> web.Response:
        return web.json_response(await self.runtime.stop_mic())

    async def run_status(self, request: web.Request) -> web.Response:
        manager = self.runtime.run_manager
        if manager is None:
            return web.json_response({"running": False})
        view = request.query.get("view")
        if view == "dashboard":
            payload = manager.status(studio=True, dashboard=True)
            idle = getattr(self.runtime, "player_idle", None)
            payload["player_control"] = idle.status() if idle is not None else None
            arbiter = getattr(self.runtime, "arbiter", None)
            if arbiter is not None:
                executor = arbiter.status()
                active = executor.get("current")
                payload["bridge_action"] = next(
                    (action for action in executor.get("actions", []) if action["action_id"] == active), None
                )
            return web.json_response(payload, headers={"Cache-Control": "no-store"})
        if view == "survival":
            payload = manager.status()
            idle = getattr(self.runtime, "player_idle", None)
            payload["survival"] = idle.status() if idle is not None else None
            return web.json_response(payload, headers={"Cache-Control": "no-store"})
        if view == "studio":
            return web.json_response(manager.status(studio=True))
        return web.json_response(manager.status())

    async def run_start(self, request: web.Request) -> web.Response:
        manager = self.runtime.run_manager
        if manager is None:
            raise web.HTTPServiceUnavailable(text="没有可用的任务执行器")
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError as error:
            raise web.HTTPBadRequest(text="启动参数必须是有效的 JSON") from error
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="启动参数必须是 JSON 对象")
        stage = str(body.get("stage") or "S0")
        try:
            if "budget_mode" in body:
                mode = body["budget_mode"]
                if mode not in ("acceptance", "adaptive"):
                    raise ValueError("budget_mode 必须是 acceptance 或 adaptive")
                status = await manager.start(stage, budget_mode=mode)
            else:
                status = await manager.start(stage)
        except (KeyError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return web.json_response(status)

    async def run_resume(self, request: web.Request) -> web.Response:
        manager = self.runtime.run_manager
        if manager is None:
            raise web.HTTPServiceUnavailable(text="没有可用的任务执行器")
        dispatcher = self.runtime.dispatcher
        state = dispatcher.state_snapshot()
        age = dispatcher.state_age_s()
        position = state.get("position") or {}
        valid_position = all(
            isinstance(position.get(axis), (int, float))
            and math.isfinite(float(position[axis]))
            for axis in "xyz"
        )
        try:
            health = float(state.get("health"))
        except (TypeError, ValueError):
            health = 0.0
        if (
            not dispatcher.connected
            or not valid_position
            or state.get("alive") is not True
            or not math.isfinite(health)
            or health <= 0
            or age is None
            or age > 15
        ):
            raise web.HTTPConflict(text="Minecraft 桥接未就绪或状态帧已过期，暂时不能恢复任务")
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError as error:
            raise web.HTTPBadRequest(text="续跑参数必须是有效的 JSON") from error
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="续跑参数必须是 JSON 对象")
        task_id = body.get("task_id")
        if task_id is not None and (type(task_id) is not int or not 0 < task_id <= 2**63 - 1):
            raise web.HTTPBadRequest(text="任务 ID 必须是有效的正整数")
        try:
            status = await manager.resume(task_id)
        except (KeyError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return web.json_response(status)

    async def run_survival_start(self, request: web.Request) -> web.Response:
        player_idle = self.runtime.player_idle
        if player_idle is None:
            raise web.HTTPServiceUnavailable(text="当前服务未开启玩家版自主生存")
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError as error:
            raise web.HTTPBadRequest(text="自主生存启动参数必须是有效的 JSON") from error
        if not isinstance(body, dict) or ("task_id" in body and
                (type(body["task_id"]) is not int or body["task_id"] <= 0)):
            raise web.HTTPBadRequest(text="任务 ID 必须是正整数")
        try:
            resume = {"task_id": body["task_id"]} if "task_id" in body else {}
            status = await player_idle.start_survival(**resume)
        except KeyError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from error
        return web.json_response(status, status=202)

    async def run_stop(self, request: web.Request) -> web.Response:
        manager = self.runtime.run_manager
        if manager is None:
            raise web.HTTPServiceUnavailable(text="没有可用的任务执行器")
        invalidate = getattr(getattr(self.runtime, "pipeline", None), "invalidate_game_action_submissions", None)
        if callable(invalidate):
            invalidate()
        player_idle = getattr(self.runtime, "player_idle", None)
        if player_idle is not None:
            player_idle.stop_survival()
        return web.json_response(await manager.stop())

    def _queue_manager(self):
        manager = self.runtime.run_manager
        if manager is None:
            raise web.HTTPServiceUnavailable(text="没有可用的任务执行器")
        return manager

    async def run_queue_status(self, request: web.Request) -> web.Response:
        return web.json_response(self._queue_manager().queue_status())

    async def run_enqueue(self, request: web.Request) -> web.Response:
        manager = self._queue_manager()
        try:
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("stage"), str):
                raise ValueError("入队需要明确指定 stage")
            result = manager.enqueue(body["stage"], budget_mode=body.get("budget_mode", "acceptance"),
                                     request_id=body.get("request_id"))
        except (TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return web.json_response(result)

    async def run_queue_resume(self, request: web.Request) -> web.Response:
        return web.json_response(self._queue_manager().resume_queue())

    async def run_queue_cancel(self, request: web.Request) -> web.Response:
        manager = self._queue_manager()
        try:
            task_id = int(request.match_info["task_id"])
        except ValueError as error:
            raise web.HTTPBadRequest(text="task_id 必须是整数") from error
        try:
            return web.json_response(manager.cancel_queued(task_id))
        except KeyError as error:
            raise web.HTTPNotFound(text="任务不存在") from error
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from error

    async def services(self, request: web.Request) -> web.Response:
        return web.json_response(await self.runtime.services_status())

    async def service_action(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        action = request.match_info["action"]
        try:
            if action == "start":
                result = await self.runtime.supervisor.start(name)
            elif action == "stop":
                result = await self.runtime.supervisor.stop(name)
            elif action == "restart":
                result = await self.runtime.supervisor.restart(name)
            else:
                raise web.HTTPBadRequest(text=f"未知动作: {action}")
        except ServiceError as error:
            raise web.HTTPConflict(text=str(error))
        return web.json_response(result)

    async def audio_devices(self, request: web.Request) -> web.Response:
        devices = await asyncio.to_thread(Microphone.list_devices)
        return web.json_response({"input": devices})

    async def llm_test(self, request: web.Request) -> web.Response:
        from voxkin.llm.base import LLMError
        from voxkin.llm.openai_compat import OpenAICompatLLM, TimedLLMProbe

        if not isinstance(self.runtime.llm, OpenAICompatLLM):
            raise web.HTTPConflict(text="当前没有配置可用的 LLM 凭据")
        probe = TimedLLMProbe(self.runtime.llm)
        try:
            result = await probe.run([{"role": "user", "content": "用一句话打个招呼"}])
        except LLMError as error:
            raise web.HTTPBadGateway(text=str(error))
        return web.json_response(result)

    async def update_config(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            changed = update_config_file(self.config_path, body)
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        return web.json_response({"saved": True, "changed": changed, "restart_required": changed})

    async def audio_socket(self, request: web.Request) -> web.StreamResponse:
        sink = self.runtime.pipeline.sink
        if not isinstance(sink, WebSocketAudioSink):
            raise web.HTTPConflict(text="当前音频输出不是 websocket，请把 audio.output 改为 websocket")
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=4096)
        await ws.prepare(request)

        async def send(payload: bytes | str) -> None:
            if ws.closed:
                raise ConnectionError("音频连接已关闭")
            if isinstance(payload, bytes):
                await ws.send_bytes(payload)
            else:
                await ws.send_str(payload)

        await send(
            json.dumps(
                {
                    "type": "welcome",
                    "sample_rate": sink.sample_rate,
                    "channels": 1,
                    "format": "s16le",
                }
            )
        )
        transport = request.transport
        sink.attach(send, disconnect=transport.close if transport is not None else None)
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                if message.data == "ping":
                    await send("pong")
                    continue
                try:
                    acknowledgement = json.loads(message.data)
                except ValueError:
                    continue
                if isinstance(acknowledgement, dict):
                    sink.acknowledge(send, acknowledgement)
        finally:
            sink.detach(send)
        return ws

    async def websocket(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        queue = self.runtime.hub.subscribe()
        render_offers: dict[tuple[str, str, int, str], tuple[float, float | None]] = {}

        def render_key(payload: dict) -> tuple[str, str, int] | None:
            turn_id, request_id, seq = payload.get("turn_id"), payload.get("request_id"), payload.get("seq")
            if (isinstance(turn_id, (str, int)) and not isinstance(turn_id, bool) and isinstance(request_id, str)
                    and 0 < len(request_id) <= 128 and len(str(turn_id)) <= 128 and type(seq) is int and seq >= 0):
                return str(turn_id), request_id, seq
            return None

        async def forward_events() -> None:
            while not ws.closed:
                payload = await queue.get()
                event = payload.get("type")
                key = render_key(payload)
                local_ack = event == "turn_started" and self.runtime.config.interaction.studio_local_ack
                if (event == "persona_behavior" or local_ack) and key is not None:
                    stamp = time.perf_counter()
                    origin = payload.get("turn_started_monotonic")
                    kind = "persona_local_ack_rendered" if local_ack else "persona_rendered"
                    render_offers[(*key, kind)] = stamp, origin if type(origin) in (int, float) and 0 < origin <= stamp else None
                    if len(render_offers) > 64:
                        del render_offers[next(iter(render_offers))]
                elif event == "persona_cancel" and key is not None:
                    for offer in [offer for offer in render_offers if offer[:2] == key[:2]]:
                        del render_offers[offer]
                await ws.send_str(json.dumps(payload, ensure_ascii=False))

        async def read_commands() -> None:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    command = json.loads(message.data)
                except (ValueError, TypeError):
                    continue
                if not isinstance(command, dict):
                    continue
                kind = command.get("type")
                if not isinstance(kind, str):
                    continue
                if kind == "say":
                    text = command.get("text")
                    if isinstance(text, str) and (text := text.strip()):
                        self._start_turn(text)
                elif kind == "interrupt":
                    await self.runtime.pipeline.interrupt("ws_command")
                elif kind in {"persona_rendered", "persona_local_ack_rendered"}:
                    key = render_key(command)
                    render_ms = command.get("render_ms")
                    if (key is None or command.get("visibility") != "visible" or type(render_ms) not in (float, int)
                            or not 0 <= render_ms <= 10000):
                        continue
                    offer = render_offers.pop((*key, kind), None)
                    stamp = time.perf_counter()
                    if offer is None or stamp - offer[0] > 10:
                        continue
                    offered_at, origin = offer
                    local_ack = kind == "persona_local_ack_rendered"
                    flags = {"local_ack": True} if local_ack else {}
                    marked_active_turn = self.runtime.pipeline.record_persona_rendered(command["turn_id"], key[1], stamp, **flags)
                    metric = "studio_local_ack_ms" if local_ack else "ttfm_ack_ms"
                    await self.runtime.hub.publish({
                        "type": kind, "turn_id": command["turn_id"], "request_id": key[1], "seq": key[2],
                        "render_ms": round(render_ms, 1), "server_monotonic": stamp,
                        "render_ack_ms": round((stamp - offered_at) * 1000, 1),
                        metric: round((stamp - origin) * 1000, 1) if origin is not None else None,
                        "marked_active_turn": bool(marked_active_turn),
                        "basis": "studio_visible_double_raf_ack",
                    })

        tasks = {asyncio.create_task(forward_events()), asyncio.create_task(read_commands())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except ConnectionError:
            # 浏览器关闭时，仍在转发的 WebSocket 可以先收到连接重置。
            pass
        finally:
            self.runtime.hub.unsubscribe(queue)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return ws
