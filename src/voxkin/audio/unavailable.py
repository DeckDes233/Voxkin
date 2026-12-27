from __future__ import annotations

import numpy as np

from voxkin.audio.sinks import AudioSink


class UnavailableSpeaker(AudioSink):
    """让无声卡的主机继续执行指令，绝不报告播放了音频。"""

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason

    async def start(self) -> None:
        pass

    async def play(self, turn_id: str, pcm: np.ndarray) -> None:
        raise RuntimeError("扬声器未就绪")

    async def flush(self) -> None:
        pass

    async def close(self) -> None:
        pass

    def describe(self) -> dict:
        return {"output": "speaker", "adapter_ready": False, "reason": self.reason}
