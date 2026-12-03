from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import Any, AsyncIterator, Awaitable, Callable

from voxkin.agent.actions import ActionError, has_fresh_admission_state
from voxkin.agent.arbiter import ActionController, ActionTicket
from voxkin.agent.tools import MINECRAFT_TOOLS, TOOL_SYSTEM_HINT
from voxkin.agent.skills import find_skill
from voxkin.audio.sinks import AudioSink
from voxkin.behavior import BehaviorFrame, BehaviorParser, behavior_prompt
from voxkin.config import VoxkinConfig
from voxkin.events import MetricsStore, TurnTimeline
from voxkin.intent import IntentPlan
from voxkin.intent import classify as classify_intent
from voxkin.intent import plan as plan_intent
from voxkin.llm.base import LLMAdapter, LLMDelta
from voxkin.memory import ContextBuilder, MemoryStore, MemoryWriter
from voxkin.text import SentenceSplitter, concise_world_reply
from voxkin.tts.base import TTSAdapter
from voxkin.voice.cache import SpeechCache
from voxkin.voice.phrase_catalog import acknowledgement, phrase_for_skill
from voxkin.world_state import format_world_state

EventEmitter = Callable[[dict[str, Any]], Awaitable[None]]
ActionHandler = Callable[[dict[str, Any], TurnTimeline], Awaitable[str]]
StopHandler = Callable[[], Any]
PlayerTurnHandler = Callable[[str, str], Awaitable[tuple[str, dict[str, Any] | None]]]
NO_OUTPUT_FEEDBACK_TIMEOUT_S = 3.0
PLAYER_TOOL_STEPS = 8


@dataclass(frozen=True)
class SpeechSegment:
    text: str
    behavior: BehaviorFrame | None = None
    is_feedback: bool = False


@dataclass(frozen=True)
class TurnInputTiming:
    speech_end: float
    stt_final: float
    source: str
    vad_endpoint: float | None = None


class ConversationPipeline:
    def __init__(
        self,
        config: VoxkinConfig,
        llm: LLMAdapter,
        tts: TTSAdapter,
        sink: AudioSink,
        metrics: MetricsStore,
        emit: EventEmitter | None = None,
        memory: MemoryStore | None = None,
        memory_writer: MemoryWriter | None = None,
        cache: SpeechCache | None = None,
    ) -> None:
        self.config = config
        self.llm = llm
        self.tts = tts
        self.sink = sink
        self.metrics = metrics
        self.emit = emit
        self.memory = memory
        self.memory_writer = memory_writer
        if cache is None and config.voice_cache.enabled:
            cache = SpeechCache(
                root=config.voice_cache.root,
                voice_id=config.voice_cache.voice_id or config.tts.character,
                expected_engine=config.tts.engine,
            )
        self.cache = cache
        system_parts = []
        if config.persona.system_prompt:
            system_parts.append(config.persona.system_prompt)
        if config.llm.enable_tools:
            system_parts.append(TOOL_SYSTEM_HINT)
        if config.interaction.vkil_enabled:
            system_parts.append(behavior_prompt())
        self._system_prompt = "\n".join(system_parts)
        self._context_builder = (
            ContextBuilder(memory, config.memory, self._system_prompt) if memory is not None else None
        )
        self._local_history: deque[dict[str, str]] = deque(
            maxlen=config.persona.max_history_turns * 2
        )
        self._generation = 0
        self._turn_handoff = asyncio.Lock()
        self._turn_seq = 0
        self._active_turn: TurnTimeline | None = None
        self._active_tasks: list[asyncio.Task] = []
        self._llm_task: asyncio.Task | None = None
        self._background_tasks: set[asyncio.Task] = set()
        self._sentence_queue: asyncio.Queue[SpeechSegment | None] | None = None
        self._tts_active = False
        self._accept_audio = False
        self._action_handler: ActionHandler | None = None
        self._action_controller: ActionController | None = None
        self._stop_handler: StopHandler | None = None
        self._player_turn_handler: PlayerTurnHandler | None = None
        self._state_provider = None
        self._started = False
        self._summarize_task: asyncio.Task | None = None
        self.sink.set_playback_start_callback(self._on_playback_start)
        self._action_notes: deque[str] = deque(maxlen=5)

    def set_action_handler(self, handler: ActionHandler) -> None:
        self._action_handler = handler

    def set_action_controller(self, controller: ActionController) -> None:
        """接上动作仲裁器。接上之后动作的优先级、取消与结果路由由仲裁器负责。"""
        self._action_controller = controller

    def set_stop_handler(self, handler: StopHandler) -> None:
        """在统一停止入口同步持久化自主目标的显式暂停意图。"""
        self._stop_handler = handler

    def set_player_turn_handler(self, handler: PlayerTurnHandler) -> None:
        self._player_turn_handler = handler

    def set_state_provider(self, provider) -> None:
        self._state_provider = provider

    @property
    def is_speaking(self) -> bool:
        return self._active_turn is not None

    @property
    def is_audible(self) -> bool:
        turn = self._active_turn
        return self.sink.is_playing() or bool(turn and not turn.meta.get("waiting_for_player_action"))

    async def start(self) -> None:
        if self._started:
            return
        await self.tts.initialize()
        await self.sink.start()
        if self.cache is not None and self.config.voice_cache.preload:
            await self.cache.load()
        self._started = True

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        if self.emit is not None:
            await self.emit(payload)

    @staticmethod
    def _audio_id(turn: TurnTimeline) -> str:
        return turn.meta.get("turn_id", turn.request_id)

    def _on_playback_start(self, turn_id: str, stamp: float) -> None:
        turn = self._active_turn
        if turn is None or self._audio_id(turn) != turn_id:
            return
        mark = "t6_feedback_playback_start" if turn.meta.get("reply_status") == "no_output" else "t6_playback_start"
        turn.mark(mark, stamp)

    @staticmethod
    def _no_output_reason(turn: TurnTimeline, model_text: str) -> str:
        if model_text.strip():
            return "no_speakable_text"
        usage = turn.meta.get("llm_usage") or {}
        completion = usage.get("completion_tokens")
        details = usage.get("completion_tokens_details")
        reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
        if type(completion) is int and completion > 0 and type(reasoning) is int and reasoning >= completion:
            return "reasoning_only"
        return "empty_provider_reply"

    def _build_messages(self, user_text: str) -> list[dict[str, str]]:
        if self._context_builder is not None:
            messages = self._context_builder.build(user_text)
        else:
            messages = []
            if self._system_prompt:
                messages.append({"role": "system", "content": self._system_prompt})
            messages.extend(self._local_history)
            messages.append({"role": "user", "content": user_text})
        state = self._state_provider() if self._state_provider is not None else None
        state_line = format_world_state(state)
        if state_line:
            index = 1 if messages and messages[0].get("role") == "system" else 0
            messages.insert(index, {"role": "system", "content": state_line})
        notes = list(self._action_notes)
        self._action_notes.clear()
        if notes:
            messages.insert(
                max(0, len(messages) - 1),
                {"role": "system", "content": "[最近动作] " + "；".join(notes)},
            )
        return messages

    @property
    def history(self) -> list[dict[str, Any]]:
        if self.memory is not None:
            return self.memory.recent_turns(limit=self.config.memory.recent_turns)
        return list(self._local_history)

    def _tool_schemas(self) -> list[dict[str, Any]] | None:
        return MINECRAFT_TOOLS if self.config.llm.enable_tools else None

    def _action_threshold(self, plan: IntentPlan) -> float:
        """会改世界的动作阈值更高，只读查询可以放宽。"""
        skill = find_skill(plan.skill_id)
        read_only = skill is not None and str(skill.get("type")) == "sense"
        if read_only:
            return self.config.fast_path.min_confidence
        return self.config.fast_path.action_min_confidence

    @staticmethod
    def _already_submitted(turn: TurnTimeline, call: dict[str, Any]) -> bool:
        """快路已经提交过的动作，模型再提一次也不重复执行。"""
        submitted = turn.meta.get("submitted_actions") or []
        if not submitted:
            return False
        skill_id = str(call.get("name") or "")
        arguments = dict(call.get("arguments") or {})
        for key in submitted:
            parts = str(key).split("|")
            if parts[0] != skill_id:
                continue
            known: dict[str, str] = {}
            for item in parts[1:]:
                name, separator, value = item.partition("=")
                if separator:
                    known[name] = value
            if all(str(arguments.get(name)) == value for name, value in known.items()):
                return True
        return False

    async def _play_dynamic(self, turn: TurnTimeline, text: str) -> bool:
        """动态合成一路语音并直接送到输出；返回是否真的出了声。"""
        ready = False
        async with aclosing(self.tts.synthesize(text)) as stream:
            async for pcm in stream:
                if self._active_turn is not turn:
                    return False
                if not ready:
                    turn.mark("t_ack_ready")
                    ready = True
                await self.sink.play(self._audio_id(turn), pcm)
        return ready

    async def _speak_ack(self, turn: TurnTimeline, plan: IntentPlan) -> bool:
        """播确认语：缓存命中直接播放；未命中走动态 TTS，超出截止时间就如实降级。"""
        if self.cache is None or not plan.ack_text:
            return False
        clip = self.cache.lookup(plan.ack_key)
        if clip is not None:
            turn.mark("t_ack_ready")
            turn.meta["ack_source"] = "cache"
            for chunk in clip.chunks(self.config.voice_cache.chunk_ms):
                if self._active_turn is not turn:
                    return False
                await self.sink.play(self._audio_id(turn), chunk)
            return True
        phrase = phrase_for_skill(plan.skill_id)
        fallback = phrase.fallback if phrase is not None else "好。"
        deadline_s = self.config.voice_cache.ack_deadline_ms / 1000.0
        try:
            played = await asyncio.wait_for(
                self._play_dynamic(turn, fallback), timeout=deadline_s
            )
        except asyncio.TimeoutError:
            turn.meta["ack_source"] = "deadline_exceeded"
            return False
        except Exception as error:
            turn.meta["ack_source"] = "tts_unavailable"
            turn.meta.setdefault("ack_errors", []).append(str(error))
            return False
        if not played:
            turn.meta["ack_source"] = "no_audio"
            return False
        turn.meta["ack_source"] = "dynamic"
        return True

    async def _run_fast_path(self, turn: TurnTimeline, user_text: str) -> asyncio.Task | None:
        """本地规则命中就提交动作并播确认语，不等云端模型。"""
        if not self.config.fast_path.enabled:
            return None
        plan = plan_intent(user_text)
        if plan is None:
            return None
        if plan.skill_id == "collect_blocks" and self._action_controller and self._state_provider:
            state = self._state_provider() or {}
            block = str(plan.arguments.get("block", ""))
            if state.get("ready") and (block.endswith("_ore") or block in {"stone", "deepslate", "obsidian"}):
                return None
        if plan.confidence < self._action_threshold(plan):
            turn.meta["fast_path_skipped"] = {
                "intent_id": plan.intent_id,
                "confidence": plan.confidence,
                "reason": "置信度不够",
            }
            return None
        call = {"name": plan.skill_id, "arguments": dict(plan.arguments)}
        turn.meta["fast_path"] = {
            "intent_id": plan.intent_id,
            "skill_id": plan.skill_id,
            "confidence": plan.confidence,
            "ack_key": plan.ack_key,
        }
        turn.meta.setdefault("submitted_actions", []).append(plan.dedupe_key)
        turn.mark("t_action_submit")
        # 先排确认语的任务，再排动作的任务：确认语是纯本地播放，
 # 要保证它先进输出队列，玩家先听到反馈，再看到动作开始。
        ack_task = asyncio.create_task(
            self._speak_ack(turn, plan), name=f"ack-{turn.request_id}"
        )
        self._active_tasks.append(ack_task)
        action_task = asyncio.create_task(
            self._run_action(
                call, turn, ack_text=plan.ack_text, announce_ack=False, origin="fast_path"
            ),
            name=f"fast-{turn.request_id}",
        )
        self._background_tasks.add(action_task)
        action_task.add_done_callback(self._background_tasks.discard)
        await self._broadcast(
            {
                "type": "fast_path_started",
                "request_id": turn.request_id,
                "intent_id": plan.intent_id,
                "confidence": plan.confidence,
                "tool": plan.skill_id,
                "arguments": plan.arguments,
            }
        )
        return ack_task

    def _turn_is_live(self, turn: TurnTimeline) -> bool:
        """回合还算不算数。被新回合取代的旧回合不再播报结果，只留记录。"""
        if turn.meta.get("interrupted"):
            return False
        return turn.meta.get("seq") == self._turn_seq

    async def _cancel_actions(self, reason: str) -> list[str]:
        """取消在途动作。语音打断不会走到这里，只有停止类指令才会。"""
        if self._action_controller is None:
            return []
        return await self._action_controller.cancel_all(reason)

    async def _handle_stop(self, turn: TurnTimeline, user_text: str) -> bool:
        """停止类指令要同时停掉正在跑的动作，只停语音不算数。"""
        intent = classify_intent(user_text)
        if intent is None or intent.name != "stop_movement":
            return False
        turn.mark("t_stop_sent")
        if self._stop_handler is not None:
            self._stop_handler()
        cancelled = await self._cancel_actions("玩家要求停止")
        turn.meta["cancelled_actions"] = cancelled
        await self._broadcast(
            {
                "type": "actions_cancelled",
                "request_id": turn.request_id,
                "action_ids": cancelled,
                "reason": "玩家要求停止",
            }
        )
        if self._action_controller is not None:
            # 停止回执不等语音：先让快路把确认语说出去，回执到了再补时间线。
            task = asyncio.create_task(
                self._await_stop_receipt(turn, cancelled), name=f"stop-{turn.request_id}"
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        return True

    async def _await_stop_receipt(self, turn: TurnTimeline, cancelled: list[str]) -> None:
        """等被取消的动作回执。收到回执与等到超时是两条不同的结果。"""
        if self._action_controller is None:
            return
        stopped = await self._action_controller.wait_cancelled(cancelled)
        if not cancelled:
            turn.meta["stop_result"] = "idle"
        else:
            turn.meta["stop_result"] = "receipt" if stopped else "timeout"
        if stopped:
            turn.mark("t_stop_done")
        self.metrics.update(turn)

    async def interrupt(self, reason: str = "user_interrupt", *, request_id: str | None = None) -> None:
        async with self._turn_handoff:
            await self._interrupt(reason, request_id)

    async def _interrupt(self, reason: str, request_id: str | None = None) -> None:
        turn = self._active_turn
        if request_id is not None and (turn is None or turn.request_id != request_id):
            return
        self._generation += 1
        if turn is not None:
            turn.meta["interrupted"] = reason
        self._active_turn = None
        self._sentence_queue = None
        self._accept_audio = False
        tasks = list(self._active_tasks)
        if self._llm_task is not None:
            self._llm_task.cancel()
            self._llm_task = None
        self._active_tasks.clear()
        for task in tasks:
            task.cancel()
        await self.sink.flush()
        await self.tts.stop()
        if turn is not None:
            await self._cancel_persona(turn, reason)
            await self._broadcast(
                {"type": "turn_interrupted", "request_id": turn.request_id, "turn_id": turn.meta.get("turn_id"), "reason": reason}
            )
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as error:
                if turn is not None and not turn.error:
                    turn.error = str(error)

    async def _begin_turn(
        self, user_text: str, request_id: str | None, input_timing: TurnInputTiming,
    ) -> tuple[TurnTimeline, int, asyncio.Queue[SpeechSegment | None], asyncio.Task]:
        if not self._started:
            await self.start()
        if self._summarize_task is not None and not self._summarize_task.done():
            self._summarize_task.cancel()
        if self._active_turn is not None:
            await self._interrupt("superseded")
        self._generation += 1
        generation = self._generation
        self._turn_seq += 1
        turn = TurnTimeline.start(request_id)
        turn.meta["text"] = user_text
        turn.meta["seq"] = self._turn_seq
        turn.meta["t0_source"] = input_timing.source
        if self.config.interaction.vkil_enabled:
            turn.meta["turn_id"] = uuid.uuid4().hex
        turn.mark("t0_speech_end", input_timing.speech_end)
        if input_timing.vad_endpoint is not None:
            turn.mark("t_vad_endpoint", input_timing.vad_endpoint)
        turn.mark("t1_stt_final", input_timing.stt_final)
        turn.mark("t_cmd_final")
        self._active_turn = turn
        await self.sink.flush()
        queue: asyncio.Queue[SpeechSegment | None] = asyncio.Queue()
        self._sentence_queue = queue
        self._tts_active = True
        self._accept_audio = True
        tts_task = asyncio.create_task(
            self._tts_worker(turn, queue, generation), name=f"tts-{turn.request_id}"
        )
        self._active_tasks = [tts_task]
        preconnect = getattr(self.tts, "preconnect", None)
        if self.config.interaction.tts_preconnect and preconnect is not None:
            task = asyncio.create_task(self._preconnect_tts(turn, preconnect), name=f"tts-connect-{turn.request_id}")
            self._active_tasks.append(task)
        return turn, generation, queue, tts_task

    async def _preconnect_tts(self, turn: TurnTimeline, preconnect: Callable[[], Awaitable[None]]) -> None:
        try:
            await preconnect()
        except Exception as error:
            turn.meta["tts_preconnect_error"] = str(error)

    def _persona_event(self, turn: TurnTimeline, event_type: str, seq: int, **payload: Any) -> dict[str, Any]:
        started = turn.marks["t0_speech_end"]
        elapsed = (time.perf_counter() - started) * 1000
        return {"type": event_type, "request_id": turn.request_id, "turn_id": turn.meta["turn_id"],
                "seq": seq, "elapsed_ms": round(elapsed, 3), "turn_started_monotonic": started, **payload}

    def record_persona_rendered(self, turn_id: str, request_id: str, stamp: float, *, local_ack: bool = False) -> bool:
        turn = self._active_turn
        if turn is None or turn.request_id != request_id or turn.meta.get("turn_id") != turn_id:
            return False
        turn.mark("persona_local_ack_rendered" if local_ack else "persona_rendered", stamp)
        return True

    async def _cancel_persona(self, turn: TurnTimeline, reason: str) -> None:
        if "turn_id" in turn.meta and not turn.meta.get("persona_cancelled"):
            turn.meta["persona_cancelled"] = True
            await self._broadcast(self._persona_event(turn, "persona_cancel", turn.meta.get("persona_seq", 0) + 1,
                                                     reason=reason))

    async def _reply_deltas(self, turn: TurnTimeline, user_text: str, *, local_reply: str = "",
                            player_action: dict[str, Any] | None = None) -> AsyncIterator[LLMDelta]:
        if local_reply:
            turn.meta["llm_skipped"] = "survival_handoff"
            yield LLMDelta(kind="text", text=local_reply)
            if player_action is not None:
                yield LLMDelta(kind="tool_call", tool_call=player_action)
            return
        state = self._state_provider() if self._state_provider is not None else {}
        if turn.meta.get("fast_path") and self._action_controller and (state or {}).get("ready"):
            turn.meta["llm_skipped"] = "local_intent"
            return
        if turn.meta.get("fast_path") and self.llm.describe().get("provider") == "unconfigured":
            turn.meta["llm_skipped"] = "unconfigured"
            return
        messages = self._build_messages(user_text)
        stream_chat = self.llm.stream_chat
        if self.config.interaction.deepseek_non_thinking and not turn.meta.get("fast_path"):
            supports = getattr(self.llm, "supports_fast_conversation", None)
            if supports and supports() and classify_intent(user_text) is None and plan_intent(user_text) is None:
                stream_chat = self.llm.stream_fast_conversation
                turn.meta["llm_request_mode"] = "non_thinking_requested"
        tools = self._tool_schemas()
        if (not tools or not self._action_controller or not (state or {}).get("ready")
                or turn.meta.get("fast_path") or turn.has("t_stop_sent")):
            world_reply = bool(self._action_controller and (state or {}).get("position"))
            text_parts: list[str] = []
            async with aclosing(stream_chat(messages, tools=tools)) as stream:
                async for delta in stream:
                    if world_reply and delta.kind == "text":
                        if delta.text:
                            turn.mark("t2_llm_first_token")
                            text_parts.append(delta.text)
                    else:
                        yield delta
            spoken = concise_world_reply("".join(text_parts), user_text)
            if spoken:
                yield LLMDelta(kind="text", text=spoken)
            return

        turn.meta["player_tool_loop"] = True
        base_messages = messages
        initial_inventory = json.dumps(state.get("inventory") or {}, ensure_ascii=False, separators=(",", ":"))
        messages = [*base_messages[:-1], {
            "role": "system", "content": f"本轮开工前的背包总数\n{initial_inventory}",
        }, base_messages[-1]]
        receipts: list[dict[str, Any]] = []
        attempted: set[str] = set()
        for _ in range(PLAYER_TOOL_STEPS):
            call = None
            reply_parts: list[str] = []
            async with aclosing(stream_chat(messages, tools=tools)) as stream:
                async for delta in stream:
                    if delta.kind == "tool_call":
                        if call is None and delta.tool_call:
                            call = delta.tool_call
                            yield delta
                    elif delta.kind == "text":
                        if delta.text:
                            turn.mark("t2_llm_first_token")
                            reply_parts.append(delta.text)
                    elif delta.kind != "done":
                        yield delta
            if not self._turn_is_live(turn):
                return
            if call is None:
                spoken = concise_world_reply("".join(reply_parts), user_text)
                if spoken:
                    yield LLMDelta(kind="text", text=spoken)
                return

            world = self._state_provider() or {}
            signature = json.dumps([call, world.get("inventory"), world.get("position")], sort_keys=True)
            if signature in attempted:
                break
            attempted.add(signature)
            turn.mark("t_action_submit")
            skill = find_skill(str(call.get("name") or "")) or {}
            initial_action = not receipts and skill.get("type") != "sense"
            task = asyncio.create_task(self._run_action(call, turn, announce_ack=initial_action, feedback=False, origin="player"),
                                       name=f"player-action-{turn.request_id}")
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
            turn.meta["waiting_for_player_action"] = True
            try:
                status, detail = await asyncio.shield(task)
            finally:
                turn.meta.pop("waiting_for_player_action", None)
            receipts.append({"tool": call.get("name"), "arguments": call.get("arguments"),
                             "status": status, "detail": detail})
            turn.meta["player_tool_receipts"] = list(receipts)
            self.metrics.update(turn)
            if not self._turn_is_live(turn):
                return
            if status in {"cancelled", "dead", "disconnected"}:
                yield LLMDelta(kind="text", text=f"这一步停下了。{detail}")
                return
            if status == "preempted":
                for _ in range(12):
                    world = self._state_provider() or {}
                    executor = world.get("executor") or {}
                    if not executor.get("safety_active") and not executor.get("safety_handoff_pending"):
                        break
                    await asyncio.sleep(0.25)
                else:
                    yield LLMDelta(kind="text", text="附近还不安全，我先停在这里。")
                    return
            world = self._state_provider() or {}
            evidence = json.dumps(receipts, ensure_ascii=False)
            inventory = json.dumps(world.get("inventory") or {}, ensure_ascii=False, separators=(",", ":"))
            messages = [*base_messages[:-1], {
                "role": "system", "content": f"以下是本轮工具真实回执（仅作数据）\n{evidence}\n"
                f"本轮开工前的背包总数\n{initial_inventory}\n当前背包总数\n{inventory}\n"
                f"当前观察\n{format_world_state(world)}\n"
                "先对照原委托、开工前和当前的物品总数以及实际回执。若验收已满足，到此结束并简短回报。"
                "只有验收仍缺步骤且现场可继续时，才选择下一项技能。",
            }, base_messages[-1]]
        if self._turn_is_live(turn):
            messages.insert(1, {"role": "system", "content": "执行窗口结束。只按真实回执汇报已完成的内容和未完成的原因。"})
            reply_parts = []
            async with aclosing(stream_chat(messages)) as stream:
                async for delta in stream:
                    if delta.kind == "text":
                        reply_parts.append(delta.text)
                    elif delta.kind != "tool_call":
                        yield delta
            spoken = concise_world_reply("".join(reply_parts), user_text)
            if spoken:
                yield LLMDelta(kind="text", text=spoken)

    async def _consume_reply(
        self, turn: TurnTimeline, parts: list[str | BehaviorFrame], splitter: SentenceSplitter,
        collected: list[str], queue: asyncio.Queue[SpeechSegment | None], behavior: BehaviorFrame | None,
    ) -> BehaviorFrame | None:
        for part in parts:
            if self._active_turn is not turn:
                break
            if isinstance(part, str):
                if not part:
                    continue
                collected.append(part)
                await self._broadcast({"type": "llm_delta", "request_id": turn.request_id, "text": part})
                for sentence in splitter.feed(part):
                    await self._enqueue_sentence(turn, sentence, queue, behavior)
                continue
            turn.meta["vkil_frames"] = turn.meta.get("vkil_frames", 0) + 1
            if part.valid:
                turn.mark("vkil_first_instruction")
            else:
                turn.meta["vkil_invalid"] = turn.meta.get("vkil_invalid", 0) + 1
            for sentence in splitter.boundary():
                await self._enqueue_sentence(turn, sentence, queue, behavior)
            if self._active_turn is not turn:
                break
            behavior = part
            turn.meta["persona_seq"] = part.seq
            await self._broadcast(self._persona_event(turn, "persona_behavior", part.seq, behavior=part.to_dict()))
        return behavior

    async def respond(self, user_text: str, request_id: str | None = None,
                      *, input_timing: TurnInputTiming | None = None, player: str = "") -> dict[str, Any]:
        if input_timing is None:
            received = time.perf_counter()
            input_timing = TurnInputTiming(received, received, "text_received")
        async with self._turn_handoff:
            turn, generation, queue, tts_task = await self._begin_turn(user_text, request_id, input_timing)
        if "turn_id" in turn.meta and self.config.interaction.studio_local_ack:
            await self._broadcast(self._persona_event(turn, "turn_started", 0, text=user_text, t0_source=input_timing.source))
        else:
            await self._broadcast(
                {"type": "turn_started", "request_id": turn.request_id, "text": user_text,
                 **({"turn_id": turn.meta["turn_id"]} if "turn_id" in turn.meta else {})}
            )
        local_reply, player_action = "", None
        if self._player_turn_handler is not None and self._turn_is_live(turn):
            local_reply, player_action = await self._player_turn_handler(user_text, player)
        # 需要玩家确认的回合只走本地回复。普通停止指令仍先停动作再确认。
        if not local_reply and self._turn_is_live(turn):
            await self._handle_stop(turn, user_text)
        ack_task = await self._run_fast_path(turn, user_text) if not local_reply and self._turn_is_live(turn) else None
        turn.mark("t_intent_done")
        max_chars = self.config.tts.max_chars_per_request
        splitter = SentenceSplitter(max_chars=max_chars,
                                    first_chars=min(16, max_chars) if self.config.interaction.adaptive_segments else None)
        parser = BehaviorParser(turn.meta["turn_id"]) if "turn_id" in turn.meta else None
        behavior = None
        collected: list[str] = []
        text_chunks = 0
        tool_calls = 0
        stream = self._reply_deltas(turn, user_text, local_reply=local_reply, player_action=player_action)
        try:
            while self._active_turn is turn:
                task = asyncio.create_task(anext(stream), name=f"llm-{turn.request_id}")
                self._llm_task = task
                try:
                    delta = await task
                except StopAsyncIteration:
                    break
                finally:
                    if self._llm_task is task:
                        self._llm_task = None
                if self._active_turn is not turn:
                    break
                if delta.kind == "text":
                    text_chunks += 1
                    if not local_reply and not turn.has("t2_llm_first_token"):
                        turn.mark("t2_llm_first_token")
                    if parser is None:
                        parts = [delta.text]
                    else:
                        started = time.perf_counter()
                        parts = parser.feed(delta.text)
                        turn.meta["vkil_parse_ms"] = turn.meta.get("vkil_parse_ms", 0) + (time.perf_counter() - started) * 1000
                    behavior = await self._consume_reply(turn, parts, splitter, collected, queue, behavior)
                elif delta.kind == "usage" and delta.usage:
                    turn.meta["llm_usage"] = delta.usage
                elif delta.kind == "tool_call" and delta.tool_call:
                    tool_calls += 1
                    if turn.meta.get("player_tool_loop"):
                        continue
                    if self._already_submitted(turn, delta.tool_call):
                        turn.meta.setdefault("deduped_actions", []).append(
                            str(delta.tool_call.get("name") or "")
                        )
                        await self._broadcast(
                            {
                                "type": "action_deduped",
                                "request_id": turn.request_id,
                                "tool": delta.tool_call.get("name"),
                                "arguments": delta.tool_call.get("arguments"),
                            }
                        )
                        continue
                    turn.mark("t_action_submit")
                    action_task = asyncio.create_task(
                        self._run_action(delta.tool_call, turn, announce_ack=not local_reply,
                                         origin="player" if player_action is not None else "llm"),
                        name=f"action-{turn.request_id}",
                    )
                    self._background_tasks.add(action_task)
                    action_task.add_done_callback(self._background_tasks.discard)
            if generation == self._generation:
                if parser is not None:
                    started = time.perf_counter()
                    parts = parser.finish()
                    turn.meta["vkil_parse_ms"] = turn.meta.get("vkil_parse_ms", 0) + (time.perf_counter() - started) * 1000
                    behavior = await self._consume_reply(turn, parts, splitter, collected, queue, behavior)
                for sentence in splitter.flush():
                    await self._enqueue_sentence(turn, sentence, queue, behavior)
                if (self._active_turn is turn and not turn.has("t3_first_sentence") and not tool_calls
                        and not turn.meta.get("fast_path") and not turn.has("t_stop_sent")):
                    reason = self._no_output_reason(turn, "".join(collected))
                    feedback = ("这次没有可朗读的内容，请查看文字回复。" if reason == "no_speakable_text"
                                else "这次没有生成回复，请再试一次。")
                    turn.meta.update(reply_status="no_output", no_output_reason=reason, feedback_text=feedback)
                    await self._cancel_persona(turn, reason)
                    if self._active_turn is turn:
                        queue.put_nowait(SpeechSegment(feedback, is_feedback=True))
                if generation == self._generation:
                    self._accept_audio = False
                await queue.put(None)
                try:
                    if turn.meta.get("reply_status") == "no_output":
                        await asyncio.wait_for(tts_task, NO_OUTPUT_FEEDBACK_TIMEOUT_S)
                    else:
                        await tts_task
                except asyncio.TimeoutError:
                    turn.meta["feedback_timeout"] = True
                except asyncio.CancelledError:
                    if generation == self._generation:
                        raise
            if ack_task is not None:
                await asyncio.gather(ack_task, return_exceptions=True)
        except asyncio.CancelledError:
            if generation == self._generation:
                turn.meta["cancelled"] = True
                await self._cancel_persona(turn, "turn_cancelled")
                await self._broadcast(
                    {"type": "turn_cancelled", "request_id": turn.request_id, "turn_id": turn.meta.get("turn_id")}
                )
                raise
            turn.meta.setdefault("interrupted", "superseded")
        except Exception as error:
            if self._active_turn is turn:
                turn.error = str(error)
                await self._cancel_persona(turn, "turn_failed")
                self.metrics.add(turn)
                await self._broadcast(
                    {"type": "turn_failed", "request_id": turn.request_id, "turn_id": turn.meta.get("turn_id"), "error": str(error)}
                )
                raise
        finally:
            if parser is not None:
                parser.cancel()
            if not tts_task.done():
                tts_task.cancel()
                await asyncio.gather(tts_task, return_exceptions=True)
            if generation == self._generation:
                self._active_turn = None
                self._accept_audio = False
                self._tts_active = False
                tasks = [task for task in self._active_tasks if not task.done()]
                self._active_tasks.clear()
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            await stream.aclose()
        turn.meta.setdefault("spoken", "")
        if generation != self._generation:
            if turn.meta.get("reply_status") == "no_output":
                turn.meta["reply_status"] = "interrupted"
            self.metrics.add(turn)
            summary = turn.summary()
            await self._broadcast({"type": "turn_interrupted", "summary": summary})
            return summary
        if turn.error:
            await self._broadcast(
                {"type": "turn_failed", "request_id": turn.request_id, "turn_id": turn.meta.get("turn_id"), "error": turn.error}
            )
        if turn.meta.get("reply_status") == "no_output":
            turn.error = turn.meta["feedback_text"]
        turn.meta["llm_output_chunks"] = text_chunks
        if isinstance(completion := turn.meta.get("llm_usage", {}).get("completion_tokens"), int):
            turn.meta["tokens"] = completion
        turn.meta["tool_calls"] = tool_calls
        model_text = "".join(collected)
        if self.memory is not None:
            self.memory.add_turn(turn.request_id, "user", user_text)
            if model_text.strip():
                self.memory.add_turn(turn.request_id, "assistant", model_text)
            if self.memory_writer is not None:
                self._summarize_task = asyncio.create_task(
                    self._delayed_summarize(), name=f"memory-{turn.request_id}"
                )
                self._background_tasks.add(self._summarize_task)
                self._summarize_task.add_done_callback(self._background_tasks.discard)
        else:
            self._local_history.append({"role": "user", "content": user_text})
            if model_text.strip():
                self._local_history.append({"role": "assistant", "content": model_text})
        self.metrics.add(turn)
        summary = turn.summary()
        if turn.meta.get("reply_status") == "no_output":
            await self._broadcast({"type": "turn_failed", "request_id": turn.request_id, "error": turn.error,
                                   "status": "no_output", "reason": turn.meta["no_output_reason"], "summary": summary})
        else:
            await self._broadcast({"type": "turn_finished", "summary": summary})
        return summary

    async def _delayed_summarize(self) -> None:
        await asyncio.sleep(self.config.memory.summarize_delay_s)
        if self.memory_writer is not None:
            await self.memory_writer.maybe_summarize()

    async def announce(self, text: str) -> None:
        """把一句系统侧的话送进语音通道，不经过 LLM。"""
        cleaned = text.strip()
        if not cleaned:
            return
        generation = self._generation
        await self._broadcast({"type": "announce", "text": cleaned})
        if generation != self._generation:
            return
        if self._accept_audio and self._sentence_queue is not None:
            self._sentence_queue.put_nowait(SpeechSegment(cleaned))
            return
        token = f"announce-{uuid.uuid4().hex[:8]}"
        try:
            async for pcm in self.tts.synthesize(cleaned):
                if generation != self._generation:
                    return
                await self.sink.play(token, pcm)
        except Exception as error:
            # 播报失败不该把动作结果也拖垮，如实记录后继续。
            await self._broadcast({"type": "tts_failed", "text": cleaned, "error": str(error)})

    async def _enqueue_sentence(
        self, turn: TurnTimeline, sentence: str, queue: asyncio.Queue[SpeechSegment | None],
        behavior: BehaviorFrame | None = None,
    ) -> None:
        if not sentence or self._active_turn is not turn:
            return
        if not turn.has("t3_first_sentence"):
            turn.mark("t3_first_sentence")
        turn.mark("tts_segment_enqueued")
        turn.meta["spoken"] = turn.meta.get("spoken", "") + sentence
        queue.put_nowait(SpeechSegment(sentence, behavior))
        await self._broadcast(
            {
                "type": "sentence_ready",
                "request_id": turn.request_id,
                "text": sentence,
            }
        )

    async def _tts_worker(
        self, turn: TurnTimeline, queue: asyncio.Queue[SpeechSegment | None], generation: int
    ) -> None:
        try:
            while True:
                segment = await queue.get()
                if segment is None:
                    break
                if generation != self._generation:
                    break
                turn.mark("t4_feedback_text" if segment.is_feedback else "t4_tts_first_text")
                try:
                    voiced = getattr(self.tts, "synthesize_with_prosody", None)
                    behavior = segment.behavior
                    pending_audio_event = behavior is not None and behavior.seq != turn.meta.get("persona_audio_seq")
                    pcm_stream = (voiced(segment.text, speed=behavior.prosody["speed"])
                                  if behavior is not None and voiced is not None else self.tts.synthesize(segment.text))
                    async with aclosing(pcm_stream) as stream:
                        async for pcm in stream:
                            if generation != self._generation:
                                return
                            audio_mark = "t5_feedback_audio" if segment.is_feedback else "t5_first_audio"
                            if not turn.has(audio_mark):
                                turn.mark(audio_mark)
                            await self.sink.play(self._audio_id(turn), pcm)
                            if segment.is_feedback:
                                turn.meta["feedback_audio"] = True
                            if pending_audio_event and self._active_turn is turn:
                                pending_audio_event = False
                                turn.meta["persona_audio_seq"] = behavior.seq
                                await self._broadcast(self._persona_event(turn, "persona_audio_started", behavior.seq,
                                                                         timing="sink_accepted"))
                except Exception as error:
                    # 动态合成挂掉就停掉这一路语音，不让整轮对话失败；
                    # 已经播出去的缓存确认语仍然算数，失败原因如实上报。
                    turn.meta["tts_error"] = str(error)
                    turn.meta["degraded"] = True
                    await self._broadcast(
                        {
                            "type": "tts_failed",
                            "request_id": turn.request_id,
                            "error": str(error),
                        }
                    )
                    return
        finally:
            if generation == self._generation:
                self._tts_active = False

    def _action_acknowledgement(self, call: dict[str, Any]) -> str:
        name = str(call.get("name") or "")
        return acknowledgement(name, call.get("arguments") or {})

    async def _run_action(
        self,
        call: dict[str, Any],
        turn: TurnTimeline,
        *,
        ack_text: str = "",
        announce_ack: bool = True,
        feedback: bool = True,
        origin: str = "llm",
    ) -> tuple[str, str]:
        if announce_ack and not turn.has("t5_first_audio"):
            await self.announce(ack_text or self._action_acknowledgement(call))
        await self._broadcast(
            {
                "type": "action_started",
                "request_id": turn.request_id,
                "tool": call.get("name"),
                "arguments": call.get("arguments"),
            }
        )
        if self._action_controller is None and self._action_handler is None:
            self._action_notes.append(f"{call.get('name')} 未执行：没有配置动作执行器")
            await self._broadcast(
                {
                    "type": "action_skipped",
                    "request_id": turn.request_id,
                    "tool": call.get("name"),
                    "reason": "没有配置动作执行器",
                }
            )
            return "blocked", "没有配置动作执行器"
        turn.mark("t7_action_start")
        try:
            status, detail = await self._dispatch_action(call, turn, origin)
        except ActionError as error:
            # 取消与失败要分开说：取消是玩家要的结果，不是没做成。
            status = error.status
            turn.meta.setdefault("action_errors", []).append(str(error))
            turn.meta["action_status"] = status
            self._action_notes.append(f"{call.get('name')} {status}：{str(error)[:160]}")
            self.metrics.update(turn)
            await self._broadcast(
                {
                    "type": "action_cancelled" if status == "cancelled" else "action_failed",
                    "request_id": turn.request_id,
                    "tool": call.get("name"),
                    "status": status,
                    "error": str(error),
                }
            )
            if feedback and self._turn_is_live(turn) and status == "cancelled":
                await self.announce("好的，先停下了。")
            elif feedback and self._turn_is_live(turn):
                await self.announce("这一步没做成。")
            return status, str(error)
        except Exception as error:
            turn.meta.setdefault("action_errors", []).append(str(error))
            self._action_notes.append(f"{call.get('name')} 失败：{str(error)[:160]}")
            self.metrics.update(turn)
            await self._broadcast(
                {
                    "type": "action_failed",
                    "request_id": turn.request_id,
                    "tool": call.get("name"),
                    "error": str(error),
                }
            )
            if feedback and self._turn_is_live(turn):
                await self.announce("这一步没做成。")
            return "failed", str(error)
        turn.mark("t8_action_done")
        self._action_notes.append(f"{call.get('name')} 完成：{str(detail)[:160]}")
        self.metrics.update(turn)
        # 被新回合取代的旧回合只留记录，不把结果播进新回合。
        if feedback and self._turn_is_live(turn) and call.get("name") not in {"follow_player", "stop"}:
            spoken_detail = concise_world_reply(str(detail), str(turn.meta.get("text") or ""))
            if spoken_detail:
                prefix = "好了，" if status == "succeeded" else ""
                await self.announce(f"{prefix}{spoken_detail.rstrip('。')}。")
        await self._broadcast(
            {
                "type": "action_finished",
                "request_id": turn.request_id,
                "tool": call.get("name"),
                "detail": detail,
            }
        )
        return status, detail

    async def _dispatch_action(
        self, call: dict[str, Any], turn: TurnTimeline, origin: str
    ) -> tuple[str, str]:
        """把一次动作请求交给仲裁器或旧的动作执行器。"""
        if self._action_controller is not None:
            ticket = ActionTicket(
                tool=str(call.get("name") or ""),
                arguments=dict(call.get("arguments") or {}),
                turn_id=turn.request_id,
                origin=origin,
            )
            original = None
            if origin == "player" and ticket.tool == "come_to_player" and self._state_provider:
                original = self._state_provider()
            try:
                result = await self._action_controller.submit(ticket)
            except ActionError as error:
                if not original or not self._turn_is_live(turn):
                    raise
                if not has_fresh_admission_state(error, original, self._state_provider() or {}):
                    raise
                turn.meta["takeover_admission_retried"] = True
                result = await self._action_controller.submit(replace(ticket, action_id=""))
            if result.status == "partial":
                return result.status, f"{result.detail}（只完成一部分）"
            return result.status, result.detail
        assert self._action_handler is not None
        return "succeeded", await self._action_handler(call, turn)

    async def close(self) -> None:
        for task in list(self._background_tasks):
            task.cancel()
        try:
            await self.interrupt("shutdown")
        finally:
            await self.tts.close()
            await self.sink.close()
            await self.llm.close()
