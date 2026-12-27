from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from voxkin.agent.actions import ActionDispatcher
from voxkin.agent.arbiter import ActionArbiter, ActionTicket
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.player_idle import PlayerIdle
from voxkin.agent.run_manager import RunManager
from voxkin.agent.tasks import TaskStore
from voxkin.audio.sinks import AudioSink, SpeakerUnavailable, build_sink
from voxkin.audio.unavailable import UnavailableSpeaker
from voxkin.audio.capture import Microphone
from voxkin.config import VoxkinConfig
from voxkin.events import EventHub, MetricsStore
from voxkin.llm.base import LLMAdapter, LLMDelta, LLMError
from voxkin.llm.openai_compat import OpenAICompatLLM
from voxkin.memory import MemoryStore, MemoryWriter
from voxkin.pipeline import ConversationPipeline
from voxkin.services import ServiceSpec, ServiceSupervisor
from voxkin.stt.vad import VadSegmenter
from voxkin.stt.whisper import WhisperSTT
from voxkin.tts import build_tts
from voxkin.tts.base import TTSAdapter, TTSError
from voxkin.tts.silent import SilentTTS
from voxkin.voice.loop import VoiceLoop

logger = logging.getLogger("voxkin")


class MissingKeyLLM:
    """未配置凭据时的占位适配器：调用即失败，状态接口如实报告未配置。"""

    def __init__(self, config: VoxkinConfig) -> None:
        self.config = config

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "unconfigured",
            "model": self.config.llm.model,
            "base_url": self.config.llm.base_url,
            "api_key_configured": False,
        }

    async def stream_chat(
        self, messages: Sequence[dict[str, str]], tools: Sequence[dict[str, Any]] | None = None
    ) -> AsyncIterator[LLMDelta]:
        raise LLMError(
            "LLM 未配置：设置环境变量 "
            f"{self.config.llm.api_key_env} 或写入 config/local.yaml 的 llm.api_key"
        )
        yield LLMDelta(kind="done")

    async def close(self) -> None:
        return None


@dataclass
class Runtime:
    config: VoxkinConfig
    llm: LLMAdapter
    tts: TTSAdapter
    sink: AudioSink
    stt: WhisperSTT
    vad: VadSegmenter
    metrics: MetricsStore
    hub: EventHub
    dispatcher: ActionDispatcher
    pipeline: ConversationPipeline
    supervisor: ServiceSupervisor
    arbiter: ActionArbiter | None = None
    memory: MemoryStore | None = None
    run_manager: RunManager | None = None
    player_idle: PlayerIdle | None = None
    player_idle_task: asyncio.Task | None = None
    voice_loop: VoiceLoop | None = None
    voice_task: asyncio.Task | None = None
    mic_state: str = "stopped"
    last_mic_reply: str = ""

    @classmethod
    async def create(cls, config: VoxkinConfig) -> "Runtime":
        hub = EventHub()
        metrics = MetricsStore()
        if config.llm.resolve_api_key():
            llm: LLMAdapter = OpenAICompatLLM(config.llm)
        else:
            llm = MissingKeyLLM(config)
        tts = build_tts(config.tts)
        if config.audio.output == "minecraft_file":
            sink = build_sink(
                "minecraft_file",
                directory=config.audio.minecraft_audio_dir,
                lead_s=config.audio.segment_lead_s,
            )
        elif config.audio.output == "wav_dir":
            sink = build_sink("wav_dir", directory=config.audio.wav_dir)
        elif config.audio.output == "websocket":
            sink = build_sink("websocket", sample_rate=32000)
        else:
            sink = build_sink(
                "speaker",
                sample_rate=48000,
                device=config.audio.device,
                volume=config.audio.volume,
            )
        dispatcher = ActionDispatcher(require_protocol=True)
        arbiter = ActionArbiter(dispatcher, on_event=hub.publish)

        async def dispatch_task(
            tool: str,
            arguments: dict[str, Any],
            timeout_s: float | None = None,
            *,
            action_id: str = "",
            goal_id: str = "",
            intent_id: str = "",
            origin: str = "goal",
        ) -> Any:
            """目标方法也经统一准入，并把 action_id 与目标关联交给 Bridge。"""
            ticket = ActionTicket(
                tool=tool,
                arguments=dict(arguments or {}),
                origin=origin,
                timeout_s=float(timeout_s or 0.0),
                action_id=action_id,
                goal_id=goal_id,
                intent_id=intent_id,
            )
            return await arbiter.submit(ticket)
        store: MemoryStore | None = None
        writer: MemoryWriter | None = None
        if config.memory.enabled:
            store = MemoryStore(config.memory)
            store.initialize()
            if isinstance(llm, OpenAICompatLLM):
                writer = MemoryWriter(store, llm, config.memory)
        player_idle: PlayerIdle | None = None

        async def publish_turn(event: dict[str, Any]) -> None:
            await hub.publish(event)
            if event.get("type") == "turn_started":
                await dispatcher.player_attention()

        pipeline = ConversationPipeline(
            config=config,
            llm=llm,
            tts=tts,
            sink=sink,
            metrics=metrics,
            emit=publish_turn,
            memory=store,
            memory_writer=writer,
        )

        pipeline.set_action_controller(arbiter)
        pipeline.set_state_provider(dispatcher.state_snapshot)
        task_store = TaskStore(Path("data") / "tasks.db")
        task_store.initialize()

        async def report_run(message: str) -> None:
            if player_idle is None or not player_idle.owns_run or player_idle.status()["survival_stage"] == "S6":
                await pipeline.announce(message)

        run_manager = RunManager(
            dispatch=dispatch_task,
            state_provider=dispatcher.state_snapshot,
            announce=report_run,
            store=task_store,
            action_status=dispatcher.action_status,
            state_age_provider=dispatcher.state_age_s,
            cancel_actions=arbiter.cancel_all,
            cancel_action=arbiter.cancel,
            brain_factory=(lambda: DecisionBrain(llm, config.brain))
            if config.brain.enabled and isinstance(llm, OpenAICompatLLM) else None,
            interrupts_enabled=config.brain.interrupts_enabled,
        )
        if config.interaction.player_idle_enabled:
            player_idle = PlayerIdle(arbiter, run_manager, dispatcher.state_snapshot, dispatcher.state_age_s)
            pipeline.set_player_turn_handler(player_idle.player_turn)

        def latch_game_stop() -> None:
            if player_idle is not None:
                player_idle.stop_survival()
            run_manager.request_stop()

        async def on_explore_started() -> None:
            if player_idle is not None:
                await player_idle.player_interaction(takeover=True)

        pipeline.set_stop_handler(latch_game_stop)
        pipeline.set_goal_manager(run_manager, on_explore_started=on_explore_started)
        supervisor = ServiceSupervisor(Path("logs") / "services")
        if config.tts.manage_service:
            supervisor.register(
                ServiceSpec(
                    name="tts",
                    command=list(config.tts.start_command),
                    cwd=config.tts.working_dir or str(Path.cwd()),
                    health_url=config.tts.health_url,
                )
            )
        runtime = cls(
            config=config,
            llm=llm,
            tts=tts,
            sink=sink,
            stt=WhisperSTT(config.stt),
            vad=VadSegmenter.from_config(config.stt),
            metrics=metrics,
            hub=hub,
            dispatcher=dispatcher,
            arbiter=arbiter,
            pipeline=pipeline,
            supervisor=supervisor,
            memory=store,
            run_manager=run_manager,
            player_idle=player_idle,
        )
        return runtime

    async def services_status(self) -> dict[str, Any]:
        return await self.supervisor.status()

    async def _on_mic_status(self, kind: str, payload: dict[str, Any]) -> None:
        if kind == "transcript":
            await self.hub.publish({"type": "mic_transcript", **payload})
        elif kind == "reply":
            summary = payload["summary"]
            self.last_mic_reply = summary["meta"].get("spoken", "")
            await self.hub.publish({"type": "mic_reply", "summary": summary})
        elif kind == "ready":
            await self.hub.publish({"type": "mic_status", "state": "ready"})
        elif kind == "speech_start":
            await self.hub.publish({"type": "mic_speech_start"})
            await self.dispatcher.player_attention()
        elif kind == "barge_in":
            await self.hub.publish({"type": "mic_barge_in"})

    def mic_status(self) -> dict[str, Any]:
        loop = self.voice_loop
        return {
            "state": self.mic_state,
            "running": self.voice_task is not None and not self.voice_task.done(),
            "last_transcript": loop.last_transcript if loop is not None else "",
            "last_reply": self.last_mic_reply,
            "last_stt_ms": loop.last_stt_ms if loop is not None else None,
            "barge_in": self.config.stt.barge_in,
        }

    async def start_mic(self) -> dict[str, Any]:
        if self.voice_task is not None and not self.voice_task.done():
            return self.mic_status()
        self.voice_loop = VoiceLoop(
            pipeline=self.pipeline,
            stt=self.stt,
            vad=VadSegmenter.from_config(self.config.stt),
            microphone=Microphone(
                sample_rate=self.config.stt.sample_rate, device=self.config.stt.input_device
            ),
            emit=self.hub.publish,
            barge_in=self.config.stt.barge_in,
            gain=self.config.stt.input_gain,
            playback_cooldown_s=self.config.stt.playback_cooldown_s,
            on_status=self._on_mic_status,
        )
        self.mic_state = "starting"
        self.voice_task = asyncio.create_task(self._run_mic(), name="voxkin-mic")
        return self.mic_status()

    async def _run_mic(self) -> None:
        try:
            self.mic_state = "running"
            await self.voice_loop.run()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.mic_state = f"error: {error}"
            await self.hub.publish({"type": "mic_error", "error": str(error)})
            raise
        finally:
            if self.mic_state == "running" or self.mic_state == "starting":
                self.mic_state = "stopped"

    async def stop_mic(self) -> dict[str, Any]:
        if self.voice_loop is not None:
            self.voice_loop.stop()
        task = self.voice_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.voice_task = None
        self.mic_state = "stopped"
        return self.mic_status()

    async def start(self) -> None:
        try:
            try:
                await self.pipeline.start()
            except TTSError as error:
                await self._disable_synthesis(str(error))
                await self.pipeline.start()
        except SpeakerUnavailable as error:
            # 仅在打开设备失败时降级。无声卡的主机仍然需要 Studio 和自主任务。
            logger.warning("扬声器不可用，已关闭语音输出 %s", error)
            await self.sink.close()
            self.sink = self.pipeline.sink = UnavailableSpeaker(str(error))
            self.pipeline.cache = None
            await self._disable_synthesis(f"扬声器不可用 {error}")
            await self.pipeline.start()
        if self.player_idle is not None and self.player_idle_task is None:
            self.player_idle_task = asyncio.create_task(self.player_idle.run(), name="player-idle")

    async def _disable_synthesis(self, reason: str) -> None:
        await self.tts.close()
        self.tts = self.pipeline.tts = SilentTTS(reason=reason)

    def status(self, *, studio: bool = False) -> dict[str, Any]:
        cache = self.pipeline.cache
        engines = {
            "llm": self.llm.describe(),
            "tts": self.tts.describe(),
            "stt": self.stt.describe(),
            "audio": self.sink.describe(),
            "voice_cache": cache.describe() if cache is not None else {"enabled": False},
            "speaking": self.pipeline.is_speaking,
            "persona": self.config.persona.name,
        }
        if studio:
            return engines
        return {
            **engines,
            "metrics": self.metrics.aggregate(),
            "fast_path": {
                "enabled": self.config.fast_path.enabled,
                "min_confidence": self.config.fast_path.min_confidence,
                "action_min_confidence": self.config.fast_path.action_min_confidence,
            },
            "bridge": {
                "connected": self.dispatcher.connected,
                "name": self.dispatcher.bridge_name,
                "pending_actions": self.dispatcher.pending_count,
            },
            "arbiter": self.arbiter.status() if self.arbiter is not None else {"enabled": False},
            "run": self.run_manager.status() if self.run_manager is not None else {"running": False},
            "player_idle": self.player_idle.status() if self.player_idle is not None else {"enabled": False},
            "memory": self.memory.counts() if self.memory is not None else {"enabled": False},
            "project_root": str(Path.cwd()),
        }

    async def close(self) -> None:
        # 按原顺序关停。单个组件失败时，其余所有者仍要释放各自资源。
        async with AsyncExitStack() as cleanup:
            if self.memory is not None:
                cleanup.callback(self.memory.close)
            cleanup.push_async_callback(self.supervisor.close)
            cleanup.push_async_callback(self.pipeline.close)
            if self.run_manager is not None:
                cleanup.push_async_callback(self.run_manager.close)
            cleanup.push_async_callback(self._stop_idle)
            await self.stop_mic()

    async def _stop_idle(self) -> None:
        if self.player_idle_task is not None:
            self.player_idle_task.cancel()
            await asyncio.gather(self.player_idle_task, return_exceptions=True)
            self.player_idle_task = None
