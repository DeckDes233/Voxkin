from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass


VERSION = 1


def _rows(columns: str, rows: list[tuple]) -> dict[str, dict]:
    keys = columns.split()
    records = {row[0]: dict(zip(keys, row, strict=True)) for row in rows}
    if len(records) != len(rows):
        raise ValueError("行为注册表含有重复 ID")
    return records


_EMOTIONS = _rows("id label color", [
    ("neutral", "平静", "#8090a0"), ("attentive", "专注", "#46798d"), ("surprised", "惊讶", "#b77129"),
    ("gentle", "温柔", "#a86680"), ("curious", "好奇", "#8566af"), ("happy", "开心", "#5b8953"),
    ("weary", "疲倦", "#6a758a"),
])
_EXPRESSIONS = _rows("id label face", [
    ("neutral", "自然", "•‿•"), ("focused", "凝神", "•–•"), ("wide_eyes", "睁大眼", "○o○"),
    ("soft_smile", "浅笑", "◡‿◡"), ("raised_brow", "挑眉", "•_ó"), ("smile", "微笑", "^‿^"),
    ("tired", "垂眼", "－_－"),
])
_MOTIONS = _rows("id label animation duration_ms", [
    ("still", "静止", "none", 1000), ("listen", "侧耳", "tilt", 1400), ("startle", "抬头", "lift", 700),
    ("slow_nod", "轻点头", "nod", 1600), ("head_tilt", "歪头", "tilt", 1100),
    ("nod", "点头", "nod", 750), ("sigh", "垂头", "dip", 1500),
])
_PROSODIES = _rows("id speed pitch volume pause_ms style", [
    ("plain", 1.0, 1.0, 1.0, 0, "neutral"), ("steady", 0.98, 1.0, 1.0, 40, "attentive"),
    ("bright", 1.06, 1.08, 1.0, 20, "bright"), ("soft", 0.93, 0.98, 0.90, 90, "soft"),
    ("inquiring", 0.98, 1.05, 1.0, 50, "curious"), ("quiet", 0.92, 0.94, 0.90, 100, "weary"),
])
_BEHAVIORS = _rows("id name label emotion expression motion prosody priority interruptible blend_ms", [
    ("B00", "neutral", "平静", "neutral", "neutral", "still", "plain", 10, True, 80),
    ("B01", "listen", "认真倾听", "attentive", "focused", "listen", "steady", 20, True, 90),
    ("B02", "surprise", "惊讶", "surprised", "wide_eyes", "startle", "bright", 25, True, 60),
    ("B03", "reassure", "温柔安慰", "gentle", "soft_smile", "slow_nod", "soft", 20, True, 100),
    ("B04", "consider", "疑惑思考", "curious", "raised_brow", "head_tilt", "inquiring", 20, True, 120),
    ("B05", "agree", "开心赞同", "happy", "smile", "nod", "bright", 20, True, 80),
    ("B06", "sigh", "无奈叹息", "weary", "tired", "sigh", "quiet", 20, True, 140),
])
# 同一轮内反复安慰或倾听时轮换已配好的姿态，重播时仍能复现。
_BEHAVIORS["B01"]["alternate_motion"] = "still"
_BEHAVIORS["B03"]["alternate_motion"] = "listen"
# 简写只映射到已注册的表现；运动、优先级和合成参数由 Core 决定。
_ALIASES = {"H": {"behavior": "B05", "motion": "N"}}
_HEADER = re.compile(r"(B[0-9]{2})(?::(-?[0-9]+))?(?:@([1-9][0-9]{0,8}))?$")
_ALIAS = re.compile(r"([A-Z])(-?[0-9]+),([A-Z])(?:@([1-9][0-9]{0,8}))?$")
_SPECIAL = re.compile(r"[\[\]<>()`\\]")


def registry_snapshot() -> dict:
    return deepcopy({"version": VERSION, "emotions": _EMOTIONS, "expressions": _EXPRESSIONS,
                     "motions": _MOTIONS, "prosodies": _PROSODIES, "behaviors": _BEHAVIORS, "aliases": _ALIASES})


def behavior_prompt() -> str:
    dictionary = " ".join(f"[{key}]{row['label']}" for key, row in _BEHAVIORS.items())
    return "可在说话前或语气变化时选用一个表演标记，然后直接说自然语言。无需标记时直接回答。" + dictionary


@dataclass(frozen=True)
class BehaviorFrame:
    turn_id: str
    seq: int
    behavior_id: str
    intensity: int
    valid: bool
    reason: str
    variant: int = 0

    @property
    def prosody(self) -> dict:
        profile = _PROSODIES[_BEHAVIORS[self.behavior_id]["prosody"]].copy()
        scale = self.intensity / 5
        for key in ("speed", "pitch", "volume"):
            profile[key] = round(1.0 + (profile[key] - 1.0) * scale, 3)
        profile["pause_ms"] = round(profile["pause_ms"] * scale)
        return profile

    def to_dict(self) -> dict:
        behavior = _BEHAVIORS[self.behavior_id]
        motion = behavior["alternate_motion"] if self.variant else behavior["motion"]
        return {**behavior, "version": VERSION, "turn_id": self.turn_id, "seq": self.seq,
                "behavior_id": self.behavior_id, "intensity": self.intensity, "valid": self.valid,
                "reason": self.reason, "motion": motion, "variant": self.variant, "prosody": self.prosody}


class BehaviorParser:
    def __init__(self, turn_id: str, *, max_header_chars: int = 32, max_frames: int = 32) -> None:
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("控制帧需要所属的回合 ID")
        if type(max_header_chars) is not int or not 4 <= max_header_chars <= 128:
            raise ValueError("控制头限制须在 4–128 个字符之间")
        if type(max_frames) is not int or not 1 <= max_frames <= 256:
            raise ValueError("每回合控制帧上限须在 1–256 之间")
        self.turn_id = turn_id
        self.max_header_chars = max_header_chars
        self.max_frames = max_frames
        self._header = ""
        self._discarding = False
        self._closed = False
        self._sequence = 0
        self._expected = 1
        self._variations: dict[str, int] = {}
        self._code_ticks = 0
        self._ticks = 0
        self._action = False
        self._tail = ""
        self._escaped = False
        self._link_depth = 0

    def _frame(self, behavior: str = "B00", intensity: int = 5, reason: str = "") -> BehaviorFrame | None:
        if self._sequence > self.max_frames:
            return None
        if self._sequence == self.max_frames:
            behavior, intensity, reason = "B00", 5, "frame_limit"
        self._sequence += 1
        variant = self._variations.get(behavior, 0)
        if "alternate_motion" in _BEHAVIORS[behavior]:
            self._variations[behavior] = 1 - variant
        return BehaviorFrame(self.turn_id, self._sequence, behavior, intensity, not reason, reason, variant)

    def _decode(self, head: str) -> BehaviorFrame | None:
        if self._sequence > self.max_frames:
            return None
        match = _HEADER.fullmatch(head)
        if match:
            behavior, intensity, explicit = match.groups()
            if behavior not in _BEHAVIORS:
                return self._frame(reason="unknown_opcode")
        else:
            match = _ALIAS.fullmatch(head)
            if not match:
                reason = "conflict" if "," in head else "invalid_syntax"
                return self._frame(reason=reason)
            code, intensity, motion, explicit = match.groups()
            alias = _ALIASES.get(code)
            if not alias or motion != alias["motion"]:
                return self._frame(reason="conflict" if alias or code == "B" else "unknown_opcode")
            behavior = alias["behavior"]
        if intensity is not None and len(intensity) != 1:
            return self._frame(reason="invalid_parameter")
        if explicit and int(explicit) != self._expected:
            return self._frame(reason="old_sequence" if int(explicit) < self._expected else "sequence_gap")
        self._expected += 1
        return self._frame(behavior, int(intensity) if intensity is not None else 5)

    def _literal(self, char: str) -> bool:
        # 代码、Markdown 链接目的地和旧动作标签中的字符原样交给原文本管线。
        if self._action:
            self._tail = (self._tail + char)[-9:]
            if self._tail.endswith("</action>"):
                self._action = False
                self._tail = ""
            return True
        if char == "`" and not self._escaped and not self._link_depth:
            self._ticks += 1
            self._tail = ""
            return True
        if self._ticks:
            if not self._code_ticks:
                self._code_ticks = self._ticks
            elif self._ticks == self._code_ticks or self._code_ticks >= 3 and self._ticks >= self._code_ticks:
                self._code_ticks = 0
            self._ticks = 0
        if self._code_ticks:
            return True
        escaped = self._escaped
        self._escaped = char == "\\" and not escaped
        if self._link_depth:
            if not escaped:
                self._link_depth += int(char == "(") - int(char == ")")
            self._tail = ""
            return True
        if char == "(" and self._tail.endswith("]") and not escaped:
            self._link_depth = 1
        self._tail = (self._tail + char)[-8:]
        if self._tail.endswith("<action>"):
            self._action = True
        return escaped

    def feed(self, text: str) -> list[str | BehaviorFrame]:
        if self._closed or not text:
            return []
        if (not self._header and not self._discarding and not self._ticks and not self._escaped
                and not self._action and not self._link_depth and not _SPECIAL.search(text)):
            self._tail = (self._tail + text[-8:])[-8:]
            return [text]
        out: list[str | BehaviorFrame] = []
        plain: list[str] = []

        def emit(frame: BehaviorFrame | None) -> None:
            if frame is None:
                return
            if plain:
                out.append("".join(plain))
                plain.clear()
            out.append(frame)

        for char in text:
            if self._discarding:
                if char == "]":
                    self._discarding = False
                    continue
                if char.isascii() and char not in "[\r\n":
                    continue
                self._discarding = False
            if self._header:
                if self._header == "[" and char in ("B", *_ALIASES):
                    self._header += char
                    continue
                if self._header == "[" or (len(self._header) == 2 and char.isalpha()):
                    plain.append(self._header)
                    self._header = ""
                elif char == "]":
                    emit(self._decode(self._header[1:]))
                    self._header = ""
                    continue
                elif char == "[" or not char.isascii() or char in "\r\n":
                    emit(self._frame(reason="truncated"))
                    self._header = ""
                elif len(self._header) - 1 >= self.max_header_chars:
                    emit(self._frame(reason="header_too_long"))
                    self._header = ""
                    self._discarding = True
                    continue
                else:
                    self._header += char
                    continue
            if not self._literal(char) and char == "[":
                self._header = "["
            else:
                plain.append(char)
        if plain:
            out.append("".join(plain))
        return out

    def finish(self) -> list[str | BehaviorFrame]:
        if self._closed:
            return []
        self._closed = True
        if self._header == "[":
            return ["["]
        if self._header:
            frame = self._frame(reason="truncated")
            return [frame] if frame is not None else []
        return []

    def cancel(self) -> None:
        self._closed = True
        self._header = ""
