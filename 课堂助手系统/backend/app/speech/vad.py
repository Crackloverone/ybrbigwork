"""Silero 神经 VAD + 280ms 音频前卷环形缓存（模型缺失自动退化自适应能量 VAD）。"""
from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from ..config import FRAME_MS, PREROLL_MS, SAMPLE_RATE, SILERO_VAD_MODEL

SILERO_WIN = 512


class EnergyVAD:
    kind = "energy"

    def __init__(self) -> None:
        self.noise = 0.004
        self.threshold = 0.009

    def is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        if rms < self.threshold:
            self.noise = 0.98 * self.noise + 0.02 * rms
            self.threshold = max(0.006, self.noise * 2.4)
        return rms >= self.threshold

    def reset(self) -> None:
        pass


class SileroVAD:
    kind = "silero"

    def __init__(self, model_path: Path = SILERO_VAD_MODEL, threshold: float = 0.42) -> None:
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(model_path)
        cfg.silero_vad.threshold = threshold
        cfg.silero_vad.min_silence_duration = 0.16
        cfg.silero_vad.min_speech_duration = 0.08
        cfg.silero_vad.window_size = SILERO_WIN
        cfg.sample_rate = SAMPLE_RATE
        self._vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=15)
        self._buf = np.zeros(0, dtype=np.float32)
        self._speech = False
        self.noise = 0.004

    def is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        self._buf = np.concatenate((self._buf, frame)) if self._buf.size else frame
        while self._buf.size >= SILERO_WIN:
            win = np.ascontiguousarray(self._buf[:SILERO_WIN], dtype=np.float32)
            self._buf = self._buf[SILERO_WIN:]
            self._vad.accept_waveform(win)
            while not self._vad.empty():
                self._vad.pop()
            self._speech = bool(self._vad.is_speech_detected())
        if not self._speech:
            self.noise = 0.98 * self.noise + 0.02 * rms
        return False if rms < 0.0018 else self._speech

    def reset(self) -> None:
        try:
            self._vad.reset()
        except Exception:
            pass
        self._buf = np.zeros(0, dtype=np.float32)
        self._speech = False


class PreRollBuffer:
    """保留语音起音前 280ms 音频，杜绝首字清辅音被截断。"""

    def __init__(self, max_ms: int = PREROLL_MS) -> None:
        self._q: deque[np.ndarray] = deque(maxlen=max(1, max_ms // FRAME_MS))

    def push(self, frame: np.ndarray) -> None:
        self._q.append(frame)

    def drain(self) -> list[np.ndarray]:
        out = list(self._q)
        self._q.clear()
        return out

    def clear(self) -> None:
        self._q.clear()


_INFO: dict[str, Any] = {"kind": "energy", "neural": False, "model": "", "reason": "未初始化"}


def create_vad() -> Any:
    global _INFO
    if SILERO_VAD_MODEL.exists():
        try:
            v = SileroVAD(SILERO_VAD_MODEL)
            _INFO = {"kind": "silero", "neural": True, "model": SILERO_VAD_MODEL.name, "reason": ""}
            return v
        except Exception as exc:
            _INFO = {"kind": "energy", "neural": False, "model": "", "reason": str(exc)}
    else:
        _INFO = {"kind": "energy", "neural": False, "model": "", "reason": "缺少 silero_vad.onnx"}
    return EnergyVAD()


def vad_status() -> dict[str, Any]:
    if _INFO["reason"] == "未初始化":
        create_vad()
    return dict(_INFO)
