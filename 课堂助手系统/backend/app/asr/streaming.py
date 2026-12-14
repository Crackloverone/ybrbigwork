"""流式识别适配层。

现状：离线包只带 paraformer 离线权重，所以默认走 `PrefixSegmentStream`
（整段前缀解码，靠"稳定前缀提交"把回改压下去）。

装真流式模型即自动升级：把 `sherpa-onnx-streaming-*` 目录放进 models/，
启动时自动识别并改用 `OnlineSegmentStream`（sherpa OnlineRecognizer，
逐帧喂、逐帧出字，首字延迟不再受"攒够一段"限制），业务代码一行都不用改。

判定顺序：
1) models/sherpa-onnx-streaming-zipformer*/ 有 encoder/decoder/joiner → 流式 transducer
2) models/sherpa-onnx-streaming-paraformer*/ 有 model.onnx + tokens.txt → 流式 paraformer
3) 否则退回离线前缀解码
"""
from __future__ import annotations

import glob
import os
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from ..config import MODELS_DIR, SAMPLE_RATE


def find_streaming_model(root: Path | None = None) -> tuple[str, Path] | None:
    """扫一遍模型目录，返回 (类型, 目录)；没装真流式模型就返回 None。"""
    root = Path(root or MODELS_DIR)
    if not root.exists():
        return None
    for d in sorted(root.glob("sherpa-onnx-streaming-*")):
        if not d.is_dir():
            continue
        if all((d / f).exists() for f in ("encoder.onnx", "decoder.onnx", "joiner.onnx")):
            return ("transducer", d)
        if all((d / f).exists() for f in ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx")):
            return ("transducer", d)
        # 流式 paraformer：encoder+decoder 双文件（区别于离线版的单个 model.onnx）
        if all((d / f).exists() for f in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")):
            return ("paraformer", d)
        if (d / "model.onnx").exists() and (d / "tokens.txt").exists():
            return ("paraformer", d)
    return None


class PrefixSegmentStream:
    """离线模型的前缀解码流：音频一直攒，每 240ms 拿整段再解一次。

    这不是真流式，但配"稳定前缀提交"后，已上屏的字不再跳，体验接近流式。
    """

    streaming = False

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.parts: list[np.ndarray] = []
        self.size = 0
        self.last_text = ""
        self.last_detail: dict[str, Any] = {}

    def accept(self, frame: np.ndarray) -> None:
        self.parts.append(frame)
        self.size += frame.size

    def _audio(self) -> np.ndarray:
        return np.concatenate(self.parts) if self.parts else np.zeros(0, dtype=np.float32)

    def detail(self) -> dict[str, Any]:
        audio = self._audio()
        if audio.size == 0 or self.engine is None:
            return {"text": "", "tokens": [], "energies": []}
        try:
            fn = getattr(self.engine, "decode_detail", None)
            data = fn(audio) if fn else {"text": self.engine.decode(audio), "tokens": [], "energies": []}
        except Exception:
            return {"text": "", "tokens": [], "energies": []}
        self.last_detail = data
        self.last_text = (data.get("text") or "").strip()
        return data

    def final(self) -> dict[str, Any]:
        return self.detail()

    def audio(self) -> np.ndarray:
        return self._audio()


class OnlineSegmentStream:
    """真流式：逐帧喂给 sherpa OnlineRecognizer，随时取当前结果。"""

    streaming = True

    def __init__(self, recognizer: Any) -> None:
        self.rec = recognizer
        self.stream = recognizer.create_stream()
        self.parts: list[np.ndarray] = []
        self.last_text = ""

    def accept(self, frame: np.ndarray) -> None:
        self.parts.append(frame)
        self.stream.accept_waveform(SAMPLE_RATE, frame)
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)

    def detail(self) -> dict[str, Any]:
        text = ""
        try:
            res = self.rec.get_result(self.stream)
            # 不同 sherpa-onnx 版本这里返回 str 或带 .text 的对象，都要兼容
            text = res if isinstance(res, str) else getattr(res, "text", "")
            text = (text or "").strip()
        except Exception:
            text = self.last_text
        self.last_text = text
        return {"text": text, "tokens": [], "energies": []}

    def final(self) -> dict[str, Any]:
        self.stream.input_finished()
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)
        return self.detail()

    def audio(self) -> np.ndarray:
        return np.concatenate(self.parts) if self.parts else np.zeros(0, dtype=np.float32)


class OnlineFactory:
    """真流式模型的加载器：只在检测到模型时才初始化，失败不影响离线主链路。"""

    def __init__(self) -> None:
        self.kind: str | None = None
        self.model_dir: Path | None = None
        self.rec: Any = None
        self.error = ""
        self.load_ms = 0
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.rec is not None

    @property
    def name(self) -> str:
        if self.available and self.model_dir:
            return f"sherpa-onnx 真流式 / {self.model_dir.name}"
        return ""

    def load(self) -> bool:
        found = find_streaming_model(MODELS_DIR)
        if not found:
            return False
        kind, d = found
        try:
            import sherpa_onnx

            t0 = time.perf_counter()
            tokens = str(d / "tokens.txt")
            if kind == "transducer":
                enc = d / "encoder.int8.onnx"
                if not enc.exists():
                    enc = d / "encoder.onnx"
                self.rec = sherpa_onnx.OnlineRecognizer.from_transducer(
                    tokens=tokens,
                    encoder=str(enc),
                    decoder=str(d / "decoder.onnx"),
                    joiner=str(d / "joiner.onnx"),
                    num_threads=min(8, max(2, (os.cpu_count() or 4))),
                    sample_rate=SAMPLE_RATE,
                    feature_dim=80,
                    decoding_method="greedy_search",
                )
            else:
                enc = d / "encoder.int8.onnx"
                dec = d / "decoder.int8.onnx"
                if not dec.exists():
                    # 老式离线 paraformer 只有一个 model.onnx，交给 sherpa 的单文件入口
                    self.rec = sherpa_onnx.OnlineRecognizer.from_paraformer(
                        tokens=tokens,
                        paraformer=str(d / "model.onnx"),
                        num_threads=min(8, max(2, (os.cpu_count() or 4))),
                        sample_rate=SAMPLE_RATE,
                        feature_dim=80,
                        decoding_method="greedy_search",
                    )
                else:
                    self.rec = sherpa_onnx.OnlineRecognizer.from_paraformer(
                        tokens=tokens,
                        encoder=str(enc),
                        decoder=str(dec),
                        num_threads=min(8, max(2, (os.cpu_count() or 4))),
                        sample_rate=SAMPLE_RATE,
                        feature_dim=80,
                        decoding_method="greedy_search",
                    )
            self.kind, self.model_dir = kind, d
            self.load_ms = int((time.perf_counter() - t0) * 1000)
            return True
        except Exception as exc:                     # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.rec = None
            return False

    def new_stream(self) -> OnlineSegmentStream | None:
        if not self.available:
            return None
        try:
            return OnlineSegmentStream(self.rec)
        except Exception:
            return None


_ONLINE: OnlineFactory | None = None


def online_factory() -> OnlineFactory:
    global _ONLINE
    if _ONLINE is None:
        _ONLINE = OnlineFactory()
        _ONLINE.load()
    return _ONLINE


def make_stream(engine: Any) -> Any:
    """为一段语音创建一个流对象：有真流式模型就用，没有就前缀解码。"""
    online = online_factory()
    if online.available:
        s = online.new_stream()
        if s is not None:
            return s
    return PrefixSegmentStream(engine)


def engine_label(engine: Any) -> str:
    online = online_factory()
    if online.available:
        return online.name
    return getattr(engine, "name", "offline")


def warmup() -> dict[str, Any]:
    """启动时预热：真流式模型也跑一遍空音频，避免第一句卡在分配上。"""
    online = online_factory()
    if not online.available:
        return {"streaming": False, "reason": "未安装流式模型，使用离线前缀解码"}
    try:
        s = online.new_stream()
        if s is not None:
            s.accept(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
            s.final()
        return {"streaming": True, "model": online.name, "load_ms": online.load_ms}
    except Exception as exc:                          # noqa: BLE001
        return {"streaming": False, "reason": f"{type(exc).__name__}: {exc}"}
