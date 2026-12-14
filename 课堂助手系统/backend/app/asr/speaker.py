"""声纹核验：判断一段话是不是老师本人在讲。

课堂里真正难的不是"把话变字"，而是"这句话是谁说的"。老师把麦克风开着，
同学插一句嘴，字幕全算在老师头上，听障学生就会以为那是讲课内容。

三态而不是两态：
- teacher：像课前的老师声纹（10 秒注册）；
- unknown：不像老师，但也不是明显的多人；
- multi：这一段里几个窗口互相都不一样，说明几个人同时在说。

学生通道不需要声纹：进课堂时已经知道是谁了，用登录身份就够。
"""
from __future__ import annotations

import threading
from typing import Any

import numpy as np

from ..config import (SAMPLE_RATE, SPEAKER_MIX_SIM, SPEAKER_MODEL, SPEAKER_SAME,
                      SPEAKER_UNKNOWN_SIM)

# 模型只加载一次（约 0.4 s、38 MB），但一个教室里老师声纹是各自的：
# 所以提取器共享，profile 每个课堂独立，避免 A 班老师被 B 班判成"外人"。
_EXTRACTOR = None
_LOCK = threading.Lock()


def get_extractor(model_path=SPEAKER_MODEL):
    global _EXTRACTOR
    if _EXTRACTOR is None:
        import sherpa_onnx

        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(model_path), num_threads=1, debug=False, provider="cpu"
        )
        _EXTRACTOR = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    return _EXTRACTOR


class SpeakerVerifier:
    def __init__(self, model_path=SPEAKER_MODEL, extractor=None) -> None:
        self.ex = extractor if extractor is not None else get_extractor(model_path)
        self.dim = int(self.ex.dim)
        self.profile: np.ndarray | None = None   # 老师声纹（前几段滑动平均）
        self.samples = 0

    # ------------------------------------------------------------ 向量
    def embed(self, audio: np.ndarray) -> np.ndarray | None:
        if audio is None or audio.size < SAMPLE_RATE * 0.8:
            return None
        with _LOCK:                             # 提取器不是线程安全的，串一下
            stream = self.ex.create_stream()
            stream.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio, dtype=np.float32))
            stream.input_finished()
            if not self.ex.is_ready(stream):
                return None
            vec = np.asarray(self.ex.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 0 else None

    def check(self, audio: np.ndarray) -> dict | None:
        """返回 {same, sim}。第一段当作老师本人，用来建立声纹。"""
        vec = self.embed(audio)
        if vec is None:
            return None
        if self.profile is None:
            self.profile = vec
            self.samples = 1
            return {"same": True, "sim": 1.0, "calibrated": True}

        sim = float(self.profile @ vec)
        # 前几段持续是同一个声音，就把老师声纹稳住，避免第一段杂音带偏
        if self.samples < 3 and sim >= SPEAKER_SAME:
            acc = self.profile * self.samples + vec
            norm = float(np.linalg.norm(acc))
            if norm > 0:
                self.profile = acc / norm
                self.samples += 1
        return {"same": sim >= SPEAKER_SAME, "sim": round(sim, 3), "calibrated": False}

    # ------------------------------------------------------------ 课前注册
    def enroll(self, audio: np.ndarray) -> dict[str, Any]:
        """课前 10 秒注册：整段 + 三段子窗口一起平均，取平均向量更稳。"""
        audio = np.ascontiguousarray(audio, dtype=np.float32).ravel()
        whole = self.embed(audio)
        if whole is None:
            return {"ok": False, "error": "音频太短，请对着麦克风读满 10 秒"}
        vecs = [whole]
        win = audio.size // 3
        for i in range(3):
            part = audio[i * win: (i + 1) * win]
            if part.size >= SAMPLE_RATE * 1.2:
                v = self.embed(part)
                if v is not None:
                    vecs.append(v)
        acc = np.sum(vecs, axis=0)
        norm = float(np.linalg.norm(acc))
        if norm <= 0:
            return {"ok": False, "error": "声纹提取失败，换一段安静环境再试"}
        self.profile = (acc / norm).astype(np.float32)
        self.samples = max(3, len(vecs))
        stability = self._pairwise(vecs)
        return {"ok": True, "windows": len(vecs),
                "stability": round(stability, 3),
                "advice": ("声纹已注册，可以上课。" if stability >= 0.7
                           else "同一句话里音色差别偏大，建议在安静环境重录一次。")}

    def load_profile(self, vec: list[float] | None) -> None:
        if not vec:
            return
        arr = np.asarray(vec, dtype=np.float32).ravel()
        norm = float(np.linalg.norm(arr))
        if norm > 0 and arr.size == self.dim:
            self.profile = arr / norm
            self.samples = 3

    @staticmethod
    def _pairwise(vecs: list[np.ndarray]) -> float:
        if len(vecs) < 2:
            return 1.0
        sims = []
        for i in range(len(vecs)):
            for j in range(i + 1, len(vecs)):
                sims.append(float(vecs[i] @ vecs[j]))
        return float(np.mean(sims)) if sims else 1.0

    def check3(self, audio: np.ndarray) -> dict[str, Any] | None:
        """三态判定：teacher / unknown / multi。"""
        audio = np.ascontiguousarray(audio, dtype=np.float32).ravel()
        vec = self.embed(audio)
        if vec is None:
            return None
        if self.profile is None:
            # 没有课前注册就用第一段兜底（老课堂的兼容路径）
            got = self.check(audio)
            if got:
                got["role"] = "teacher" if got.get("same") else "unknown"
            return got

        sim = float(self.profile @ vec)
        win = audio.size // 3
        parts = [audio[i * win: (i + 1) * win] for i in range(3)]
        vecs = [v for v in (self.embed(p) for p in parts if p.size >= SAMPLE_RATE * 0.8)
                if v is not None]
        stability = self._pairwise(vecs)

        # 逐窗对"老师声纹"打分，比整段一个数更能看出"谁在说"：
        #   三窗都像老师 → 老师；只有部分窗像 → 老师在跟人抢话；
        #   一窗都不像 → 这段没有老师。
        ys = [float(self.profile @ w) for w in vecs]
        if ys:
            near = sum(1 for y in ys if y >= SPEAKER_SAME)
            if near == len(ys):
                role = "teacher"
            elif near >= 1:
                role = "multi"
            else:
                # 整段没有老师：窗与窗之间也不像 → 两个陌生人各说一句
                role = "multi" if stability < SPEAKER_MIX_SIM else "unknown"
        else:
            role = "teacher" if sim >= SPEAKER_SAME else "unknown"
        return {"role": role, "sim": round(sim, 3), "stability": round(stability, 3),
                "same": sim >= SPEAKER_SAME, "calibrated": False}


def load_verifier() -> tuple[SpeakerVerifier | None, str]:
    """加载失败不影响主链路，只是不做声纹标注。"""
    try:
        import sherpa_onnx  # noqa: F401
    except Exception as exc:                        # pragma: no cover
        return None, f"未安装 sherpa-onnx：{exc}"
    if not SPEAKER_MODEL.exists():
        return None, f"缺少声纹模型：{SPEAKER_MODEL.name}"
    try:
        return SpeakerVerifier(), ""
    except Exception as exc:                        # pragma: no cover
        return None, f"声纹模型加载失败：{exc}"
