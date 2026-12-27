from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any, Callable

from aiohttp import WSMsgType, web

from voxkin.agent.actions import ActionError
from voxkin.agent.tasks import at_buried_camp_floor
from voxkin.bridge.protocol import ActionProgress, ActionResult, ActionStatusResult, parse_chat, safety_holds_executor
from voxkin.runtime import Runtime
from voxkin.studio_dashboard import action_data, navigation_data


logger = logging.getLogger("voxkin")
MAX_SHELTER_RESTORE_REQUESTS = 2


def _dimension_family(value: Any) -> str:
    return {
        "overworld": "overworld",
        "minecraft:overworld": "overworld",
        "the_nether": "the_nether",
        "minecraft:the_nether": "the_nether",
        "nether": "the_nether",
        "the_end": "the_end",
        "minecraft:the_end": "the_end",
        "end": "the_end",
    }.get(str(value or "").strip().lower(), "")


def _shelter_anchor(shelter: Any) -> dict[str, Any] | None:
    if not isinstance(shelter, dict) or not isinstance(shelter.get("position"), dict):
        return None
    position: dict[str, int] = {}
    for axis in "xyz":
        value = shelter["position"].get(axis)
        if isinstance(value, bool):
            return None
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(numeric) or not numeric.is_integer():
            return None
        if axis == "y":
            if not -64 <= numeric <= 320:
                return None
        elif abs(numeric) > 30_000_000:
            return None
        position[axis] = int(numeric)
    raw_size = shelter.get("size")
    if isinstance(raw_size, bool):
        return None
    try:
        numeric_size = float(raw_size)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric_size) or not numeric_size.is_integer():
        return None
    size = int(numeric_size)
    if size not in {3, 4, 5}:
        return None
    return {"position": position, "size": size}


def _shelter_context(shelter: Any) -> dict[str, Any] | None:
    anchor = _shelter_anchor(shelter)
    if anchor is None or not isinstance(shelter.get("sealed"), bool) or not isinstance(shelter.get("inside"), bool):
        return None
    return anchor


def _camp_recovery_binding(hint: dict[str, Any], state: dict[str, Any]) -> dict[str, str] | None:
    world, session = hint.get("flood_world_id"), state.get("session_id")
    existing = _shelter_anchor(state.get("shelter"))
    if (not isinstance(world, str) or not world or world != state.get("world_id")
            or not isinstance(session, str) or not session or session == world
            or hint.get("size") != 3 or hint.get("dimension") != "overworld"
            or _dimension_family(state.get("dimension")) != "overworld" or state.get("alive") is not True
            or not at_buried_camp_floor(state.get("position"), hint["position"])
            or (existing is not None and existing != {"position": hint["position"], "size": hint["size"]})):
        return None
    return {"world_id": world, "session_id": session, "goal_id": "stage:s5"}


def _cold_water_occupied(state: dict[str, Any]) -> bool:
    access = state.get("surface_access")
    return (state.get("ready") is False and isinstance(access, dict) and access.get("in_water") is True
            and safety_holds_executor(state))


def _outside_camp_world(hint: dict[str, Any], state: dict[str, Any]) -> bool:
    known_camp_world = hint.get("flood_world_id")
    dimension = _dimension_family(state.get("dimension"))
    world = state.get("world_id")
    return bool(known_camp_world and dimension and (
        dimension != hint["dimension"]
        or (isinstance(world, str) and world.strip() and world != state.get("session_id") and world != known_camp_world)
    ))


class BridgeEndpoint:
    def __init__(self, runtime: Runtime, start_turn: Callable[..., asyncio.Task],
                 log_turn_error: Callable[[asyncio.Task], None]) -> None:
        self.runtime = runtime
        self._start_turn = start_turn
        self._log_turn_error = log_turn_error
        self._navigation: tuple[str, str, float, dict] | None = None

    def studio_world(self, state: dict) -> dict:
        cached = self._navigation
        if cached is None:
            return state
        session, dimension, received, data = cached
        inline = state.get("navigation") or {}
        inline_stamp = inline.get("sampled_at_ms") if isinstance(inline, dict) else None
        if (state.get("session_id") == session and state.get("dimension") == dimension
                and state.get("alive") is not False and state.get("ready") is True
                and time.monotonic() - received < 4
                and (not isinstance(inline_stamp, (float, int)) or data["sampled_at_ms"] > inline_stamp)):
            return {**state, "navigation": data}
        return state

    async def _publish_navigation(self, envelope: dict) -> None:
        world = self.runtime.dispatcher.state_snapshot(max_age_s=15)
        session, dimension = envelope.get("session_id"), envelope.get("dimension")
        if (not isinstance(session, str) or not session or session != world.get("session_id")
                or not isinstance(dimension, str) or not dimension or dimension != world.get("dimension")
                or world.get("ready") is not True or world.get("alive") is False):
            return
        data = navigation_data(envelope.get("data"))
        if data is None:
            return
        previous = self._navigation
        if (previous is not None and previous[:2] == (session, dimension)
                and data["sampled_at_ms"] <= previous[3]["sampled_at_ms"]):
            return
        # 仅 Studio 消费高频寻路帧，调度器仍以原有 world state 进行动作准入和验收。
        self._navigation = session, dimension, time.monotonic(), data
        await self.runtime.hub.publish({
            "type": "bridge_navigation", "session_id": session, "dimension": dimension, "data": data,
        })

    async def serve(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        name = request.query.get("name", "mineflayer")

        async def send(payload: dict[str, Any]) -> None:
            if ws.closed:
                raise ConnectionError("Minecraft 桥接连接已关闭")
            await ws.send_str(json.dumps(payload, ensure_ascii=False))

        try:
            self.runtime.dispatcher.attach(send, name)
        except ActionError as error:
            await ws.send_str(json.dumps({"type": "error", "error": str(error)}, ensure_ascii=False))
            await ws.close()
            return ws
        manager = getattr(self.runtime, "run_manager", None)
        player_idle = getattr(self.runtime, "player_idle", None)
        survival_activity: bool | None = None

        async def send_survival_activity() -> None:
            nonlocal survival_activity
            if player_idle is None:
                return
            running = bool(getattr(manager, "running", False) or player_idle.driving_survival)
            if running != survival_activity:
                await send({"type": "survival_activity", "running": running})
                survival_activity = running

        hint_provider = getattr(manager, "shelter_restore_hint", None)
        shelter_hint = hint_provider() if callable(hint_provider) else None
        shelter_restore = {
            "hint": shelter_hint,
            "attempted": False,
            "awaiting_state": False,
            "session_id": "",
            "revision": None,
            "camp_world_id": None,
            "requests_sent": 0,
            "retry_limit_warned": False,
        }
        retired_sessions: set[str] = set()

        async def request_shelter_restore(session_id: str, revision: int, frame: dict[str, Any]) -> bool:
            hint = shelter_restore["hint"]
            if hint is None or shelter_restore["requests_sent"] >= MAX_SHELTER_RESTORE_REQUESTS:
                return False
            binding = _camp_recovery_binding(hint, frame)
            if shelter_restore["camp_world_id"] and binding is None:
                return False
            shelter_restore.update(
                {
                    "awaiting_state": True,
                    "session_id": session_id,
                    "revision": revision,
                    "camp_world_id": binding["world_id"] if binding else None,
                    "requests_sent": shelter_restore["requests_sent"] + 1,
                }
            )
            self.runtime.dispatcher.set_readiness_hold(True)
            self.runtime.dispatcher.invalidate_state({"ready": False})
            request = {
                "type": "state_request",
                "shelter": {"position": dict(hint["position"]), "size": int(hint["size"])},
            }
            if binding:
                request["camp_recovery"] = binding
            await send(request)
            return True

        try:
            await send({"type": "welcome", "name": name, "protocol": 1})
            await send_survival_activity()
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(message.data)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                kind = data.get("type")
                if kind in {"death", "respawn"}:
                    manager = getattr(self.runtime, "run_manager", None)
                    accepts = getattr(manager, "accepts_lifecycle", None)
                    lifecycle_id = str(data.get("lifecycle_id") or (data.get("data") or {}).get("lifecycle_id") or "")
                    if lifecycle_id and accepts is not None and not accepts(kind, lifecycle_id):
                        # 重传仍需应答，不能让旧死亡包打断重生后已准入的新动作。
                        await send({"type": "lifecycle_ack", "event_type": kind, "lifecycle_id": lifecycle_id})
                        continue
                if kind == "chat":
                    chat = parse_chat(data)
                    self._start_turn(chat["text"], player=chat["player"])
                elif kind == "player_greeting":
                    if not self.runtime.pipeline.is_speaking:
                        greeting = asyncio.create_task(self.runtime.pipeline.announce("你好，我是沃心。我先在附近看看。"))
                        greeting.add_done_callback(self._log_turn_error)
                elif kind == "action_result":
                    result = ActionResult.from_message(data)
                    self.runtime.dispatcher.resolve(result)
                    on_action_result = getattr(manager, "on_action_result", None)
                    if callable(on_action_result):
                        on_action_result(result)
                    # 这是 Bridge 的回执，阶段验收仍以调度器入账为准。
                    await self.runtime.hub.publish({
                        "type": "bridge_action_result", "action_id": result.action_id,
                        "tool": result.skill_id, "status": result.status, "detail": result.detail[:240],
                        "data": action_data(result.data),
                    })
                    manager = getattr(self.runtime, "run_manager", None)
                    if manager is not None:
                        manager.on_state_update(self.runtime.dispatcher.state_snapshot())
                    await send_survival_activity()
                elif kind == "action_status_result":
                    self.runtime.dispatcher.resolve_action_status(ActionStatusResult.from_message(data))
                elif kind == "death":
                    lifecycle_id = str(data.get("lifecycle_id") or "")
                    state = {
                        **dict(self.runtime.dispatcher.latest_state),
                        **dict(data.get("data") or {}),
                    }
                    state["lifecycle_id"] = str(data.get("lifecycle_id") or state.get("lifecycle_id") or "")
                    state["alive"] = False
                    state["ready"] = False
                    self.runtime.dispatcher.invalidate_state(state)
                    action_ids = self.runtime.dispatcher.fail_pending(
                        "dead", "Minecraft 角色死亡，动作中止"
                    )
                    manager = getattr(self.runtime, "run_manager", None)
                    if manager is not None:
                        manager.on_death({**state, "interrupted_actions": action_ids})
                    arbiter = getattr(self.runtime, "arbiter", None)
                    if arbiter is not None:
                        await arbiter.cancel_all("玩家角色死亡")
                    await self.runtime.hub.publish(
                        {"type": "player_death", **state, "interrupted_actions": action_ids}
                    )
                    if lifecycle_id:
                        await send({"type": "lifecycle_ack", "event_type": "death", "lifecycle_id": lifecycle_id})
                elif kind == "respawn":
                    lifecycle_id = str(data.get("lifecycle_id") or "")
                    state = dict(data.get("data") or {})
                    state["lifecycle_id"] = str(data.get("lifecycle_id") or state.get("lifecycle_id") or "")
                    state["alive"] = True
                    current_state = dict(self.runtime.dispatcher.latest_state)
                    if current_state:
                        state.setdefault("session_id", current_state.get("session_id", ""))
                        state.setdefault("revision", current_state.get("revision"))
                    state["ready"] = False
                    self.runtime.dispatcher.invalidate_state(state)
                    manager = getattr(self.runtime, "run_manager", None)
                    if manager is not None:
                        manager.on_respawn(state)
                    await self.runtime.hub.publish({"type": "player_respawn", **state})
                    if lifecycle_id:
                        await send({"type": "lifecycle_ack", "event_type": "respawn", "lifecycle_id": lifecycle_id})
                elif kind == "world_unavailable":
                    manager = getattr(self.runtime, "run_manager", None)
                    if manager is not None:
                        manager.on_bridge_unavailable(str(data.get("reason") or "Minecraft world connection lost"))
                    self.runtime.dispatcher.invalidate_state({"ready": False})
                    self.runtime.dispatcher.fail_pending(
                        "disconnected", "Minecraft world connection lost"
                    )
                    arbiter = getattr(self.runtime, "arbiter", None)
                    if arbiter is not None:
                        await arbiter.cancel_all("Minecraft world connection lost")
                    await self.runtime.hub.publish(
                        {"type": "bridge_world_unavailable", "reason": data.get("reason", "")}
                    )
                elif kind == "action_progress":
                    progress = ActionProgress.from_message(data)
                    accepted = self.runtime.dispatcher.on_progress(progress)
                    manager = getattr(self.runtime, "run_manager", None)
                    if accepted and manager is not None:
                        manager.on_action_progress(
                            {
                                "action_id": progress.action_id,
                                "session_id": progress.session_id,
                                "state_revision": progress.state_revision,
                                "executor_epoch": progress.executor_epoch,
                                "phase": progress.phase,
                                "detail": progress.detail,
                                "progress": progress.progress,
                                "data": progress.data,
                            }
                        )
                    await self.runtime.hub.publish(
                        {
                            "type": "action_progress",
                            "action_id": progress.action_id,
                            "skill_id": progress.skill_id,
                            "session_id": progress.session_id,
                            "state_revision": progress.state_revision,
                            "executor_epoch": progress.executor_epoch,
                            "phase": progress.phase,
                            "detail": progress.detail,
                            "progress": progress.progress,
                            "data": progress.data,
                            "accepted": accepted,
                        }
                    )
                elif kind == "reflex_event":
                    event = str(data.get("event") or "")
                    if event not in {
                        "damage",
                        "low_health",
                        "low_oxygen",
                        "end_knockback",
                        "critical_hunger",
                        "hostile_nearby",
                    }:
                        await send({"type": "error", "error": "未知安全事件"})
                        continue
                    payload = data.get("data")
                    if not isinstance(payload, dict):
                        await send({"type": "error", "error": "安全事件缺少结构化 data"})
                        continue
                    accepted = False
                    manager = getattr(self.runtime, "run_manager", None)
                    if manager is not None:
                        accepted = manager.on_reflex_event({"event": event, "data": payload})
                    await self.runtime.hub.publish(
                        {"type": "reflex_event", "event": event, "accepted": accepted}
                    )
                elif kind == "hello":
                    self.runtime.dispatcher.bridge_name = str(data.get("bridge", name))
                    await send({"type": "welcome", "name": self.runtime.dispatcher.bridge_name})
                elif kind == "navigation":
                    await self._publish_navigation(data)
                elif kind == "state":
                    incoming_state = data.get("data", {})
                    if not isinstance(incoming_state, dict):
                        continue
                    incoming_session = str(incoming_state.get("session_id") or "")
                    if incoming_session and incoming_session in retired_sessions:
                        continue
                    previous_session = str(self.runtime.dispatcher.latest_state.get("session_id") or "")
                    accepted = self.runtime.dispatcher.update_state(incoming_state)
                    if accepted and previous_session and incoming_session and previous_session != incoming_session:
                        retired_sessions.add(previous_session)
                    state = self.runtime.dispatcher.state_snapshot()
                    on_state_update = getattr(manager, "on_state_update", None)
                    allow_resume = True
                    hint = shelter_restore["hint"]
                    cold_camp = (
                        hint is not None and _cold_water_occupied(incoming_state)
                        and _camp_recovery_binding(hint, incoming_state) is not None
                    )
                    if shelter_restore["awaiting_state"]:
                        try:
                            revision = int(incoming_state.get("revision"))
                        except (TypeError, ValueError):
                            revision = None
                        incoming_dimension = _dimension_family(incoming_state.get("dimension"))
                        camp_world = shelter_restore["camp_world_id"]
                        geometry = _shelter_context(incoming_state.get("shelter"))
                        fresh_context = (
                            accepted
                            and incoming_state.get("ready") is True
                            and bool(incoming_dimension)
                            and revision is not None
                            and geometry is not None
                            and (camp_world is None or (
                                incoming_state.get("world_id") == camp_world
                                and incoming_state.get("alive") is True and incoming_dimension == hint["dimension"]
                                and geometry == {"position": hint["position"], "size": hint["size"]}
                            ))
                        )
                        same_session = incoming_session == shelter_restore["session_id"]
                        fresh_revision = (
                            revision is not None
                            and revision > int(shelter_restore["revision"])
                        )
                        executor = incoming_state.get("executor")
                        if (camp_world is not None and accepted and _outside_camp_world(hint, incoming_state)
                                and incoming_state.get("ready") is True and incoming_state.get("alive") is True
                                and isinstance(executor, dict) and executor.get("safety_active") is False
                                and not safety_holds_executor(incoming_state) and not executor.get("active_action_id")):
                            # 新世界可以接普通指令，原世界的恢复仍要由同源观察验收。
                            shelter_restore.update(
                                awaiting_state=False, attempted=False, camp_world_id=None, session_id="", revision=None,
                            )
                            self.runtime.dispatcher.set_readiness_hold(False)
                            state = self.runtime.dispatcher.state_snapshot()
                            allow_resume = False
                        elif same_session and fresh_revision and fresh_context:
                            shelter_restore["awaiting_state"] = False
                            self.runtime.dispatcher.set_readiness_hold(False)
                            state = self.runtime.dispatcher.state_snapshot()
                        elif (not same_session and incoming_session and accepted
                              and (incoming_state.get("ready") is True or cold_camp)):
                            retired_sessions.add(shelter_restore["session_id"])
                            if camp_world is None and (
                                fresh_context or (incoming_dimension and incoming_dimension != hint["dimension"])
                            ):
                                shelter_restore["awaiting_state"] = False
                                self.runtime.dispatcher.set_readiness_hold(False)
                                state = self.runtime.dispatcher.state_snapshot()
                            elif revision is not None and await request_shelter_restore(incoming_session, revision, incoming_state):
                                state = {**dict(incoming_state), "ready": False}
                                allow_resume = False
                            else:
                                if camp_world is None:
                                    shelter_restore["session_id"] = incoming_session
                                    shelter_restore["revision"] = revision
                                self.runtime.dispatcher.set_readiness_hold(True)
                                self.runtime.dispatcher.invalidate_state({"ready": False})
                                state = {**dict(incoming_state), "ready": False}
                                allow_resume = False
                                if (not shelter_restore["retry_limit_warned"] and (
                                    camp_world is None or shelter_restore["requests_sent"] >= MAX_SHELTER_RESTORE_REQUESTS
                                )):
                                    logger.warning(
                                        "庇护所上下文请求达到连接重试上限；等待当前 Bridge session 的新鲜几何状态",
                                        extra={"session_id": incoming_session},
                                    )
                                    shelter_restore["retry_limit_warned"] = True
                        elif (
                            same_session
                            and accepted
                            and incoming_state.get("ready") is True
                            and fresh_revision
                            and incoming_dimension
                            and incoming_dimension != hint["dimension"]
                            and camp_world is None
                        ):
                            shelter_restore["awaiting_state"] = False
                            self.runtime.dispatcher.set_readiness_hold(False)
                            state = self.runtime.dispatcher.state_snapshot()
                        elif (
                            same_session
                            and accepted
                            and incoming_state.get("ready") is True
                            and fresh_revision
                            and incoming_dimension == hint["dimension"]
                            and shelter_restore["requests_sent"] < MAX_SHELTER_RESTORE_REQUESTS
                            and await request_shelter_restore(incoming_session, revision, incoming_state)
                        ):
                            state = {**dict(incoming_state), "ready": False}
                            allow_resume = False
                        elif (
                            same_session
                            and fresh_revision
                            and accepted
                            and incoming_state.get("ready") is True
                            and incoming_dimension == hint["dimension"]
                        ):
                            shelter_restore["revision"] = revision
                            self.runtime.dispatcher.set_readiness_hold(True)
                            self.runtime.dispatcher.invalidate_state({"ready": False})
                            state = {**dict(incoming_state), "ready": False}
                            allow_resume = False
                            if not shelter_restore["retry_limit_warned"]:
                                logger.warning(
                                    "庇护所上下文请求达到连接重试上限；等待当前 Bridge session 的新鲜几何状态",
                                    extra={"session_id": incoming_session},
                                )
                                shelter_restore["retry_limit_warned"] = True
                        else:
                            self.runtime.dispatcher.invalidate_state({"ready": False})
                            state = {**dict(incoming_state), "ready": False}
                            allow_resume = False
                    elif (
                        hint is not None
                        and not shelter_restore["attempted"]
                        and accepted
                        and (state.get("ready") is True or cold_camp)
                        and (not hint.get("flood_world_id") or (
                            state.get("world_id") == hint["flood_world_id"]
                            and _dimension_family(state.get("dimension")) == hint["dimension"]
                        ))
                    ):
                        shelter_restore["attempted"] = True
                        current_context = _shelter_anchor(state.get("shelter"))
                        try:
                            revision = int(state.get("revision"))
                        except (TypeError, ValueError):
                            revision = None
                        session_id = str(state.get("session_id") or "")
                        same_dimension = _dimension_family(state.get("dimension")) == hint["dimension"]
                        if (
                            (current_context is None or cold_camp)
                            and same_dimension
                            and session_id
                            and revision is not None
                            and await request_shelter_restore(session_id, revision, incoming_state)
                        ):
                            state = {**dict(state), "ready": False}
                            allow_resume = False
                    if (allow_resume and hint is not None and _outside_camp_world(hint, state)
                            and callable(hint_provider) and hint_provider() == hint):
                        # 这个活动目标仍属于旧世界。后续异址状态只发布到界面，不能触发自动恢复。
                        allow_resume = False
                    if allow_resume and callable(on_state_update):
                        on_state_update(state)
                    await send_survival_activity()
                    await self.runtime.hub.publish(
                        {"type": "bridge_state", "data": self.studio_world(state)}
                    )
        except Exception:
            logger.exception("Minecraft 桥接 WebSocket 处理失败: %s", name)
            raise
        finally:
            logger.info(
                "Minecraft 桥接 WebSocket 已关闭: name=%s close_code=%s exception=%r",
                name,
                ws.close_code,
                ws.exception(),
            )
            arbiter = getattr(self.runtime, "arbiter", None)
            manager = getattr(self.runtime, "run_manager", None)
            on_unavailable = getattr(manager, "on_bridge_unavailable", None)
            self.runtime.dispatcher.invalidate_state({"ready": False})
            try:
                if callable(on_unavailable):
                    on_unavailable("Minecraft bridge websocket closed")
                if arbiter is not None:
                    await arbiter.cancel_all("Minecraft bridge disconnected")
            finally:
                self.runtime.dispatcher.detach(send)
                self._navigation = None
                await self.runtime.hub.publish({"type": "bridge_disconnected"})
        return ws
