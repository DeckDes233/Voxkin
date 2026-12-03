from __future__ import annotations

import re

TERMINATORS = set("。！？!?…；;")
SOFT_BREAKS = set("，,、")
CLOSERS = set("”’」』）)】]》\"'")
EMOJI_PATTERN = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff\ufe0f\u200d]"
)

_COORD_REQUEST = re.compile(r"(?:报|说|发|给|告诉|问|看|查).{0,8}坐标|坐标.{0,5}(?:多少|在哪|呢|吗|给我|发我|告诉我|[？?])|^(?:你的)?坐标[。！!]*$", re.I)
_NO_COORD = re.compile(r"(?:别|不要|不用|无需|不必).{0,8}坐标")
_STATUS_REQUEST = re.compile(r"(?:你(?:的)?|背包).{0,8}(?:血量|饥饿|状态|有什么|有啥|多少|几[块根个])|(?:看|查|说).{0,5}(?:背包|血量|饥饿|状态)")
_POSITION_REQUEST = re.compile(r"你(?:离我多远|(?:现在)?(?:在|到)(?:哪[儿里]?|哪里)|的位置)")
_WORLD_SENTENCES = re.compile(r"(?<=[。！？!?；;])")
_BEHAVIOR_HEADER = re.compile(r"^\s*(?:\[B\d{2}\]\s*)*")
_SELF_LOCATION = re.compile(r"^(?:我(?:现在|目前)?(?:位于|在)|现在(?:位于|在)|(?:就)?在你).{0,8}(?:主世界|下界|末地|旁边|附近|林子)|^我(?:现在|目前)?的?坐标")
_SELF_STATUS = re.compile(r"^(?:我(?:现在|目前)?(?:的)?\s*|现在\s*)?(?:背包(?:里|中|是|有|没)|血量|饥饿(?:值|度)?|手持|天气|第\s*\d+\s*天)")
_NUMBER = r"[+\-−]?\s*\d+(?:\.\d+)?"
_THREE_NUMBERS = rf"{_NUMBER}\s*[,，、]\s*{_NUMBER}\s*[,，、]\s*{_NUMBER}"
_COORD_TRIPLE = re.compile(rf"坐标\s*(?:[：:=]|是|为)?\s*[（(]?\s*{_THREE_NUMBERS}\s*[）)]?|[（(]\s*{_THREE_NUMBERS}\s*[）)]")
_COORD_AXES = re.compile(rf"\bX\s*[:：=]?\s*{_NUMBER}[\s,，、]+Y\s*[:：=]?\s*{_NUMBER}[\s,，、]+Z\s*[:：=]?\s*{_NUMBER}", re.I)


def concise_world_reply(text: str, request: str) -> str:
    """世界观察用于规划，语音只保留玩家询问或完成任务所需的信息。"""
    coordinates = bool(_COORD_REQUEST.search(request) and not _NO_COORD.search(request))
    position = coordinates or bool(_POSITION_REQUEST.search(request))
    status = bool(_STATUS_REQUEST.search(request))
    spoken = []
    for sentence in _WORLD_SENTENCES.split(text):
        header = _BEHAVIOR_HEADER.match(sentence).group()
        phrase = sentence[len(header):]
        redundant = (not position and _SELF_LOCATION.search(phrase)) or (not status and _SELF_STATUS.search(phrase))
        if not coordinates:
            phrase = _COORD_AXES.sub("", _COORD_TRIPLE.sub("", phrase))
            phrase = re.sub(r"[，,]{2,}", "，", phrase)
            phrase = re.sub(r"[，,]\s*([。！？!?])", r"\1", phrase)
        if redundant:
            # 状态和下一步可能在同一句里，只保留后面的任务说明。
            _, *clauses = re.split(r"[，,]", phrase)
            phrase = "，".join(clause for clause in clauses
                             if clause.lstrip().startswith(("我先", "我去", "我已经", "接下来", "还需要")))
        if any(char.isalnum() for char in phrase):
            spoken.append(header + phrase)
        elif "[B" in header:
            spoken.append(header)
    return "".join(spoken)


class SpokenTextFilter:
    """把模型增量文本转换为可朗读文本，剔除工具调用、代码块与格式符号。"""

    _OPEN = re.compile(r"`|<action>")

    def __init__(self) -> None:
        self._buffer = ""
        self._code_width = 0
        self._ticks = 0
        self._in_action = False

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buffer += delta
        return self._drain(final=False)

    def flush(self) -> str:
        return self._drain(final=True)

    def _drain(self, final: bool) -> str:
        text, self._buffer = self._buffer, ""
        out: list[str] = []
        index = 0
        length = len(text)
        while index < length:
            if self._in_action:
                end = text.find("</action>", index)
                if end < 0:
                    if not final:
                        self._buffer = self._marker_tail(text[index:], "</action>")
                    break
                self._in_action = False
                index = end + len("</action>")
                continue
            if self._ticks or text[index] == "`":
                while index < length and text[index] == "`":
                    self._ticks += 1
                    index += 1
                if index == length and not final:
                    break
                if self._code_width == 0:
                    self._code_width = self._ticks
                elif self._ticks == self._code_width or self._code_width >= 3 and self._ticks >= self._code_width:
                    self._code_width = 0
                self._ticks = 0
                continue
            if self._code_width:
                tick = text.find("`", index)
                if tick < 0:
                    break
                index = tick
                continue
            marker = self._OPEN.search(text, index)
            if marker is None:
                rest = text[index:]
                self._buffer = "" if final else self._marker_tail(rest, "<action>")
                out.append(rest[:len(rest) - len(self._buffer)])
                break
            out.append(text[index:marker.start()])
            self._in_action = marker.group() == "<action>"
            index = marker.end() if self._in_action else marker.start()
        if final:
            self._code_width = self._ticks = 0
            self._in_action = False
        return "".join(out)

    @staticmethod
    def _marker_tail(text: str, marker: str) -> str:
        for size in range(min(len(text), len(marker) - 1), 0, -1):
            if text.endswith(marker[:size]):
                return marker[:size]
        return ""


class SpokenTextNormalizer:
    def normalize(self, text: str) -> str:
        result = EMOJI_PATTERN.sub("", text).replace("__", "")
        result = result.replace("*", "").replace("#", "")
        result = result.replace("\r", " ").replace("\n", " ")
        result = re.sub(r"[ \t]+", " ", result)
        return result


class SentenceSplitter:
    """按标点切分增量文本，保证首句尽快可用。"""

    def __init__(self, max_chars: int = 36, min_chars: int = 2, *, first_chars: int | None = None) -> None:
        self.max_chars = max_chars
        self.min_chars = min_chars
        self._first_chars = first_chars
        self._adaptive = first_chars is not None
        self._buffer = ""
        self._filter = SpokenTextFilter()
        self._normalizer = SpokenTextNormalizer()

    def feed(self, delta: str) -> list[str]:
        cleaned = self._normalizer.normalize(self._filter.feed(delta))
        if cleaned:
            self._buffer += cleaned
        return self._extract(final=False)

    def flush(self) -> list[str]:
        cleaned = self._normalizer.normalize(self._filter.flush())
        if cleaned:
            self._buffer += cleaned
        return self.boundary()

    def boundary(self) -> list[str]:
        sentences = self._extract(final=True)
        remainder = self._buffer.strip()
        self._buffer = ""
        if remainder and self._is_speakable(remainder):
            sentences.append(remainder)
            self._first_chars = None
        return sentences

    def _extract(self, final: bool) -> list[str]:
        sentences: list[str] = []
        while True:
            cut = self._find_terminator(self._buffer)
            if self._adaptive:
                limit = self._first_chars or self.max_chars
                if (cut is None or cut > limit) and len(self._buffer) > limit:
                    cut = self._find_soft_break(self._buffer, limit)
                if not cut:
                    break
            if cut is None:
                break
            if not final and not self._adaptive and cut >= len(self._buffer):
                break
            chunk = self._buffer[:cut]
            self._buffer = self._buffer[cut:]
            chunk = chunk.strip()
            if self._is_speakable(chunk):
                sentences.append(chunk)
                self._first_chars = None
        while len(self._buffer) > (limit := self._first_chars or self.max_chars):
            cut = self._find_soft_break(self._buffer, limit)
            if not cut:
                break
            chunk = self._buffer[:cut]
            self._buffer = self._buffer[cut:]
            chunk = chunk.strip()
            if self._is_speakable(chunk):
                sentences.append(chunk)
                self._first_chars = None
        return sentences

    def _find_terminator(self, text: str) -> int | None:
        index = 0
        length = len(text)
        while index < length:
            char = text[index]
            if char in TERMINATORS:
                end = index + 1
                while end < length and text[end] in TERMINATORS:
                    end += 1
                while end < length and text[end] in CLOSERS:
                    end += 1
                return end
            if char == ".":
                previous = text[index - 1] if index > 0 else ""
                following = text[index + 1] if index + 1 < length else ""
                if not previous.isdigit() and not following.isdigit():
                    if following == "" or following.isspace() or following in CLOSERS:
                        return index + 1
            if char == "\n":
                return index + 1
            index += 1
        return None

    def _find_soft_break(self, text: str, limit: int) -> int:
        window_start = max(self.min_chars, int(limit * 0.5))
        for index in range(limit, window_start - 1, -1):
            if index - 1 < len(text) and (text[index - 1] in SOFT_BREAKS or
                                         self._adaptive and text[index - 1].isspace()):
                return index
        if self._adaptive and text[limit - 1].isascii() and text[limit - 1].isalnum():
            if text[limit].isascii() and text[limit].isalnum():
                # 拆英文单词会损害发音；在后续字界或硬上限切开。
                for index in range(limit, min(len(text), self.max_chars)):
                    if not (text[index].isascii() and text[index].isalnum()):
                        return index + 1
                return min(len(text), self.max_chars) if len(text) >= self.max_chars else 0
        return limit

    def _is_speakable(self, text: str) -> bool:
        stripped = text.strip()
        if len(stripped) < self.min_chars:
            return False
        return any(char.isalnum() for char in stripped)
