"""识别引擎：sherpa-onnx 本地离线中文模型（不联网、不出设备）。"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import numpy as np

from ..config import MODELS_DIR, SAMPLE_RATE

DEFAULT_MODEL = "sherpa-onnx-paraformer-zh-small-2024-03-09"


class SherpaEngine:
    name = "sherpa-onnx / paraformer-zh-small"
    streaming = False

    def __init__(self, model_dir: Path | None = None, num_threads: int | None = None):
        self.model_dir = Path(model_dir or (MODELS_DIR / DEFAULT_MODEL))
        # 识别是纯 CPU 推理：线程给足（最多 8），首句更快，长句也不排队
        self.num_threads = num_threads or min(8, max(2, os.cpu_count() or 4))
        self._lock = threading.Lock()
        self._rec = None
        self.load_ms = 0
        self.warmup_ms = 0
        self.load()

    def load(self) -> None:
        import sherpa_onnx

        model = self.model_dir / "model.int8.onnx"
        tokens = self.model_dir / "tokens.txt"
        if not model.exists() or not tokens.exists():
            raise FileNotFoundError(f"模型不完整：{self.model_dir} 需要 model.int8.onnx 与 tokens.txt")
        t0 = time.perf_counter()
        # 有 ITN 规则就把"百分之二十 → 20%"交给 sherpa 内置 FST；没有就走 textproc.itn 兜底
        fsts = [str(p) for p in self.model_dir.glob("*.fst")]
        self._rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=str(model),
            tokens=str(tokens),
            num_threads=self.num_threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=80,
            decoding_method="greedy_search",
            rule_fsts=",".join(fsts) if fsts else "",
        )
        self.load_ms = int((time.perf_counter() - t0) * 1000)
        self.warmup()

    def warmup(self) -> None:
        """先空跑一次：把 onnx 的首次分配摊在启动阶段，别让学生等第一句。"""
        try:
            t0 = time.perf_counter()
            self.decode(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
            self.warmup_ms = int((time.perf_counter() - t0) * 1000)
        except Exception:
            self.warmup_ms = 0

    def decode(self, audio: np.ndarray) -> str:
        if self._rec is None or audio.size == 0:
            return ""
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        with self._lock:
            stream = self._rec.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio)
            self._rec.decode_stream(stream)
            return (stream.result.text or "").strip()

    def decode_detail(self, audio: np.ndarray) -> dict:
        """带 token 时间戳的解码：拿不到 softmax 概率，就用"每个字那一段的音频能量"当旁证。

        返回 text/tokens/energies（已按本句中位数归一，1.0 表示正常，<0.42 表示这句
        这个字明显含糊或太小声），供低置信下划线使用。
        """
        empty = {"text": "", "tokens": [], "energies": [], "durations": []}
        if self._rec is None or audio.size == 0:
            return empty
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        with self._lock:
            stream = self._rec.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio)
            self._rec.decode_stream(stream)
            res = stream.result
        text = (res.text or "").strip()
        tokens = list(getattr(res, "tokens", []) or [])
        times = list(getattr(res, "timestamps", []) or [])
        durs = list(getattr(res, "durations", []) or [])
        if not tokens or not text:
            return {"text": text, "tokens": tokens, "energies": [], "durations": durs}

        raw: list[float] = []
        for i in range(len(tokens)):
            start = float(times[i]) if i < len(times) else 0.0
            if i < len(durs) and durs[i]:
                span = float(durs[i])
            elif i + 1 < len(times):
                span = max(0.06, float(times[i + 1]) - start)
            else:
                span = 0.25
            a = int(max(0, start) * SAMPLE_RATE)
            b = int(min(audio.size / SAMPLE_RATE, start + max(0.06, span)) * SAMPLE_RATE)
            seg = audio[a:b] if b > a else audio[max(0, a - 160): max(0, a) + 160]
            raw.append(float(np.sqrt((seg * seg).mean() + 1e-12)) if seg.size else 0.0)
        pos = sorted(v for v in raw if v > 1e-5)
        median = pos[len(pos) // 2] if pos else 0.0
        energies = [round(min(2.0, v / median), 3) if median > 1e-6 else 1.0 for v in raw]
        return {"text": text, "tokens": tokens, "energies": energies,
                "durations": [round(float(d), 3) for d in durs[: len(tokens)]]}
