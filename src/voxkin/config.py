from __future__ import annotations

import math
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, get_type_hints

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "voxkin.yaml"
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "config" / "voxkin.example.yaml"
LOCAL_CONFIG_PATH = PROJECT_ROOT / "config" / "local.yaml"


@dataclass
class LLMConfig:
    provider: str = "openai_compat"
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    api_key_env: str = "DEEPSEEK_API_KEY"
    temperature: float = 0.7
    max_tokens: int = 512
    timeout_s: float = 60.0
    stream: bool = True
    include_stream_usage: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    enable_tools: bool = True
    reuse_connections: bool = False

    def resolve_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        return os.environ.get(self.api_key_env, "")


@dataclass
class TTSConfig:
    engine: str = "gpt_sovits"
    character: str = "Theresa"
    base_url: str = "http://127.0.0.1:9880"
    model_dir: str = "models/Theresa"
    genie_data_dir: str = ""
    reference_audio: str = "models/reference/xiaote.wav"
    reference_text: str = ""
    text_lang: str = "zh"
    prompt_lang: str = "zh"
    language: str = "zh"
    sample_rate: int = 32000
    max_chars_per_request: int = 40
    timeout_s: float = 120.0
    manage_service: bool = False
    start_command: list[str] = field(default_factory=list)
    working_dir: str = ""
    health_url: str = "http://127.0.0.1:9880/openapi.json"
    parallel_infer: bool | None = None


@dataclass
class STTConfig:
    engine: str = "faster_whisper"
    model: str = "small"
    device: str = "cpu"
    compute_type: str = "int8"
    language: str = "zh"
    beam_size: int = 1
    vad_threshold: float = 0.5
    vad_min_speech_ms: int = 320
    vad_min_silence_ms: int = 640
    sample_rate: int = 16000
    max_utterance_s: float = 20.0
    to_simplified: bool = True
    input_gain: float = 1.0
    local_files_only: bool = False
    hallucination_filter: bool = True
    playback_cooldown_s: float = 1.5
    input_device: str = ""
    barge_in: bool = False


@dataclass
class AudioConfig:
    output: str = "speaker"
    device: str = ""
    volume: float = 1.0
    minecraft_audio_dir: str = ""
    wav_dir: str = "data/audio_out"
    segment_lead_s: float = 0.05


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class PersonaConfig:
    name: str = "DeepSeek-chan"
    system_prompt: str = ""
    max_history_turns: int = 12


@dataclass
class MemoryConfig:
    enabled: bool = True
    db_path: str = "data/voxkin.db"
    session_id: str = "minecraft"
    summarize_threshold: int = 8
    summary_max_chars: int = 200
    retrieve_limit: int = 5
    recent_turns: int = 8
    context_token_budget: int = 900
    summarize_delay_s: float = 10.0


@dataclass
class VoiceCacheConfig:
    """预合成确认语缓存。关闭后管线退回纯动态 TTS。"""

    enabled: bool = True
    root: str = "work/voice_cache"
    voice_id: str = ""
    preload: bool = True
    ack_deadline_ms: int = 400
    chunk_ms: int = 200


@dataclass
class FastPathConfig:
    """本地意图快路：命中就提交动作并播确认语，不等云端模型。"""

    enabled: bool = True
    min_confidence: float = 0.75
    action_min_confidence: float = 0.9


@dataclass
class BrainConfig:
    enabled: bool = True
    timeout_s: float = 4.0
    result_ttl_s: float = 60.0
    fast_json: bool = True
    interrupts_enabled: bool = True
    max_calls_per_task: int = 24
    max_reported_tokens: int | None = None
    max_reported_cost_usd: float | None = None
    interrupt_cooldown_s: float = 30.0
    max_calls_per_fault: int = 2


@dataclass
class InteractionConfig:
    vkil_enabled: bool = False
    studio_local_ack: bool = False
    adaptive_segments: bool = False
    tts_preconnect: bool = False
    deepseek_non_thinking: bool = False
    player_idle_enabled: bool = False


@dataclass
class VoxkinConfig:
    llm: LLMConfig = field(default_factory=LLMConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    persona: PersonaConfig = field(default_factory=PersonaConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    voice_cache: VoiceCacheConfig = field(default_factory=VoiceCacheConfig)
    fast_path: FastPathConfig = field(default_factory=FastPathConfig)
    brain: BrainConfig = field(default_factory=BrainConfig)
    interaction: InteractionConfig = field(default_factory=InteractionConfig)

    def validate(self) -> None:
        for section in fields(self):
            config = getattr(self, section.name)
            for setting in fields(config):
                if type(setting.default) is bool and type(getattr(config, setting.name)) is not bool:
                    raise ValueError(f"{section.name}.{setting.name} 必须是布尔值")
        command = self.tts.start_command
        if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command):
            raise ValueError("tts.start_command 必须是字符串列表")
        if self.tts.manage_service and (not command or not command[0].strip()):
            raise ValueError("tts.manage_service 开启时必须配置 tts.start_command")
        for section, config in (("stt", self.stt), ("tts", self.tts)):
            if type(config.sample_rate) is not int or config.sample_rate <= 0:
                raise ValueError(f"{section}.sample_rate 必须是正整数")
        if self.stt.sample_rate != 16000:
            raise ValueError("stt.sample_rate 必须为 16000，Whisper 只接受 16 kHz 语音")
        for name in ("recent_turns", "retrieve_limit", "context_token_budget",
                     "summarize_threshold", "summary_max_chars"):
            value = getattr(self.memory, name)
            minimum = 1 if name in {"summarize_threshold", "summary_max_chars"} else 0
            if type(value) is not int or value < minimum:
                raise ValueError(f"memory.{name} 必须是大于等于 {minimum} 的整数")
        if type(self.tts.max_chars_per_request) is not int or self.tts.max_chars_per_request < 1:
            raise ValueError("tts.max_chars_per_request 必须是正整数")
        if self.llm.provider not in {"openai_compat", "scripted"}:
            raise ValueError(f"未知的 LLM provider: {self.llm.provider}")
        if self.tts.parallel_infer is not None and type(self.tts.parallel_infer) is not bool:
            raise ValueError("tts.parallel_infer 必须是布尔值或 null")
        if self.tts.engine not in {"genie", "gpt_sovits", "silent"}:
            raise ValueError(f"未知的 TTS engine: {self.tts.engine}")
        if self.audio.output not in {"speaker", "wav_dir", "minecraft_file", "websocket"}:
            raise ValueError(f"未知的音频输出: {self.audio.output}")
        if self.audio.output == "minecraft_file" and not self.audio.minecraft_audio_dir:
            raise ValueError("minecraft_file 输出必须配置 minecraft_audio_dir")
        if self.memory.enabled and not self.memory.db_path:
            raise ValueError("memory.enabled 开启时必须配置 memory.db_path")
        if self.voice_cache.enabled and not self.voice_cache.root:
            raise ValueError("voice_cache.enabled 开启时必须配置 voice_cache.root")
        if self.voice_cache.ack_deadline_ms <= 0:
            raise ValueError("voice_cache.ack_deadline_ms 必须为正数")
        for name in ("min_confidence", "action_min_confidence"):
            confidence = getattr(self.fast_path, name)
            if type(confidence) not in (int, float) or not 0 < confidence <= 1:
                raise ValueError(f"fast_path.{name} 必须在 (0, 1] 范围内")
        for name in ("timeout_s", "result_ttl_s"):
            value = getattr(self.brain, name)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"brain.{name} 必须为有限正数")
        for name in ("max_calls_per_task", "max_calls_per_fault", "max_reported_tokens"):
            value = getattr(self.brain, name)
            if name == "max_reported_tokens" and value is None:
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"brain.{name} 必须为非负整数")
        for name in ("interrupt_cooldown_s", "max_reported_cost_usd"):
            value = getattr(self.brain, name)
            if name == "max_reported_cost_usd" and value is None:
                continue
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"brain.{name} 必须为有限非负数")


def _build(cls: type, data: Any, section: str = "配置") -> Any:
    if data is None:
        return cls()
    if not is_dataclass(cls):
        return data
    if not isinstance(data, dict):
        raise ValueError(f"{section} 必须是 YAML 映射")
    hints = get_type_hints(cls)
    kwargs = {}
    for item in fields(cls):
        if item.name in data:
            value = data[item.name]
            item_type = hints.get(item.name, item.type)
            if is_dataclass(item_type):
                kwargs[item.name] = _build(item_type, value, item.name)
            else:
                kwargs[item.name] = value
    return cls(**kwargs)


def _merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _read_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} 顶层必须是 YAML 映射")
    return data


def load_config(path: Path | str | None = None, with_local: bool = True) -> VoxkinConfig:
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    data: dict = {}
    if target.exists():
        data = _read_yaml(target)
    elif path is not None:
        raise FileNotFoundError(f"配置文件不存在: {target}")
    if with_local and LOCAL_CONFIG_PATH.exists():
        local = _read_yaml(LOCAL_CONFIG_PATH)
        data = _merge(data, local)
    config = _build(VoxkinConfig, data)
    config.validate()
    return config


def _write_yaml(path: Path, payload: dict) -> None:
    contents = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(contents)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_config(config: VoxkinConfig, path: Path | str | None = None) -> Path:
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    payload = asdict(config)
    del payload["llm"]["api_key"], payload["llm"]["headers"]
    _write_yaml(target, payload)
    return target


def update_config_file(path: Path, changes: dict) -> list[str]:
    # 只更新所选主文件的普通字段，保留原文件已有的字段，机器覆盖仍由 load_config 读取。
    if not isinstance(changes, dict):
        raise ValueError("配置须按段落提交")
    stored = _read_yaml(path)
    current = _build(VoxkinConfig, stored)
    changed = []
    for section, values in changes.items():
        if section not in vars(current) or not isinstance(values, dict):
            raise ValueError(f"无效配置段落: {section}")
        target = getattr(current, section)
        for key, value in values.items():
            if key not in vars(target):
                raise ValueError(f"未知配置键: {section}.{key}")
            if section == "llm" and key in ("api_key", "headers"):
                raise ValueError(f"请在私有配置文件中管理 llm.{key}")
            old = getattr(target, key)
            if old != value or type(old) is not type(value):
                changed.append(f"{section}.{key}")
            setattr(target, key, value)
    current.validate()
    if changed:
        _write_yaml(path, _merge(stored, changes))
    return changed
