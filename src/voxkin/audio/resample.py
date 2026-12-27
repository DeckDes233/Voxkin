from __future__ import annotations

import numpy as np


class PCMResampler:
    """将同一段单声道 PCM 转为目标采样率，保留分块之间的采样位置。"""

    def __init__(self, source_rate: int, target_rate: int) -> None:
        self.source_rate = source_rate
        self.target_rate = target_rate
        self._input_count = 0
        self._output_count = 0
        self._last_sample: int | None = None

    def feed(self, pcm: np.ndarray) -> np.ndarray:
        if self.source_rate == self.target_rate or not pcm.size:
            return pcm
        start = self._input_count
        self._input_count += pcm.size
        end = round(self._input_count * self.target_rate / self.source_rate)
        samples = pcm
        if self._last_sample is not None:
            samples = np.concatenate((np.array([self._last_sample], dtype=np.int16), pcm))
            start -= 1
        self._last_sample = int(pcm[-1])
        # 输出样本中心相对源样本右边界定位。按累计时长舍入后，所需插值点
        # 至多跨到上一个源样本，可直接出声，无需等待下一块或补发尾音。
        indices = np.arange(self._output_count, end, dtype=np.int64)
        self._output_count = end
        scale = 2 * self.target_rate
        positions = np.maximum((2 * indices + 1) * self.source_rate - scale, 0)
        left, fraction = np.divmod(positions, scale)
        left -= start
        right = np.minimum(left + 1, samples.size - 1)
        first = samples[left].astype(np.int32)
        second = samples[right].astype(np.int32)
        return (first + (second - first) * fraction / scale).astype(np.int16)


def resample_pcm(pcm: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    return PCMResampler(source_rate, target_rate).feed(pcm)
