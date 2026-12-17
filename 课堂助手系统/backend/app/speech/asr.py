"""终极双遍流式语音识别引擎 + MacBERT4CSC 同音错字精校。

架构：
- Pass 1（超低延迟真流式）：sherpa-onnx OnlineRecognizer（独立线程解码，零阻塞事件循环），
  支持 Paraformer 双语流式（默认）与 Zipformer Transducer（支持单流动态热词偏置）。
- Pass 2（高精度异步定稿）：SenseVoice-small（自带标点与 ITN 数字规整），
  叠加课程知识库热词拼音纠错 + MacBERT4CSC 保守同音字精校（仅高置信单字同音替换）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from ..config import (
    CSC_ENABLED,
    MACBERT_CSC_DIR,
    MODELS_DIR,
    PARAFORMER_OFFLINE_DIR,
    SAMPLE_RATE,
    SENSEVOICE_DIR,
)

_TAG_RE = re.compile(r"<\|[^|]*\|>")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _threads() -> int:
    default = min(8, max(2, os.cpu_count() or 4))
    try:
        return max(1, min(16, int(os.environ.get("CLASSROOM_ASR_THREADS", str(default)))))
    except ValueError:
        return default


def _format_hotwords(words: list[str] | None, limit: int = 36) -> str:
    if not words:
        return ""
    out: list[str] = []
    seen: set[str] = set()
    for raw in words:
        w = (raw or "").strip()
        if not (2 <= len(w) <= 10) or w in seen:
            continue
        toks: list[str] = []
        buf = ""
        for ch in w:
            if _CJK_RE.match(ch):
                if buf:
                    toks.append(buf.upper())
                    buf = ""
                toks.append(ch)
            elif ch.isalnum():
                buf += ch
            else:
                if buf:
                    toks.append(buf.upper())
                    buf = ""
        if buf:
            toks.append(buf.upper())
        if len(toks) >= 2:
            seen.add(w)
            out.append(" ".join(toks))
        if len(out) >= limit:
            break
    return "\n".join(out)


class StreamingSegment:
    """单句非阻塞流式识别对象：accept 仅入队，decode 在线程池执行。"""

    def __init__(self, rec: Any | None, hotwords_str: str = "", offline_fallback: Any = None) -> None:
        self.rec = rec
        self.offline = offline_fallback
        self.streaming = rec is not None
        self.hotwords_active = False
        self._lock = threading.Lock()
        self._pending: list[np.ndarray] = []
        self._all: list[np.ndarray] = []
        self.last_text = ""
        if rec is not None:
            if hotwords_str:
                try:
                    self._stream = rec.create_stream(hotwords_str)
                    self.hotwords_active = True
                except Exception:
                    self._stream = rec.create_stream()
            else:
                self._stream = rec.create_stream()
        else:
            self._stream = None

    def accept(self, frame: np.ndarray) -> None:
        with self._lock:
            self._pending.append(frame)
            self._all.append(frame)

    def _run(self, finish: bool) -> str:
        if self._stream is not None and self.rec is not None:
            with self._lock:
                batch = np.concatenate(self._pending) if self._pending else None
                self._pending.clear()
            if batch is not None and batch.size > 0:
                self._stream.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(batch, dtype=np.float32))
            if finish:
                self._stream.accept_waveform(SAMPLE_RATE, np.zeros(int(SAMPLE_RATE * 0.16), dtype=np.float32))
                self._stream.input_finished()
            while self.rec.is_ready(self._stream):
                self.rec.decode_stream(self._stream)
            res = self.rec.get_result(self._stream)
            txt = res if isinstance(res, str) else getattr(res, "text", "")
            self.last_text = (txt or "").strip()
            return self.last_text
        if self.offline is not None:
            with self._lock:
                audio = np.concatenate(self._all) if self._all else np.zeros(0, dtype=np.float32)
            if audio.size > 0:
                self.last_text = self.offline.decode(audio)
            return self.last_text
        return ""

    def partial(self) -> str:
        return self._run(finish=False)

    def final(self) -> str:
        return self._run(finish=True)


class ASREngineManager:
    """管理 Pass 1 流式识别、Pass 2 离线高精度识别（SenseVoice）和 MacBERT4CSC 纠错。"""

    def __init__(self) -> None:
        self.stream_rec: Any = None
        self.stream_kind: str = ""
        self.stream_name: str = ""
        self.stream_hotwords: bool = False
        self.stream_error: str = ""

        self.final_rec: Any = None
        self.final_name: str = ""
        self.final_kind: str = ""
        self.final_error: str = ""
        self._final_lock = threading.Lock()

        self._csc_sess: Any = None
        self._csc_vocab: dict[str, int] = {}
        self._csc_id2tok: list[str] = []
        self._csc_lock = threading.Lock()
        self.csc_ready = False
        self.csc_error = ""

    def warmup_all(self) -> None:
        self._load_streaming()
        self._load_final()
        self._load_csc()

    def _find_streaming(self) -> tuple[str, Path] | None:
        if not MODELS_DIR.exists():
            return None
        pref = (os.environ.get("CLASSROOM_STREAM_MODEL") or "auto").strip().lower()
        para, trans = [], []
        for d in sorted(MODELS_DIR.glob("sherpa-onnx-streaming-*")):
            if not d.is_dir():
                continue
            if (d / "joiner.onnx").exists() and (d / "decoder.onnx").exists():
                trans.append(("transducer", d))
            elif (d / "encoder.int8.onnx").exists() and (d / "decoder.int8.onnx").exists():
                para.append(("paraformer", d))
        if pref == "zipformer":
            return trans[0] if trans else (para[0] if para else None)
        if pref == "paraformer":
            return para[0] if para else (trans[0] if trans else None)
        return para[0] if para else (trans[0] if trans else None)

    def _load_streaming(self) -> None:
        found = self._find_streaming()
        if not found:
            self.stream_error = "未找到流式识别模型"
            return
        kind, d = found
        try:
            import sherpa_onnx

            t0 = time.perf_counter()
            toks = str(d / "tokens.txt")
            if kind == "transducer":
                enc = d / "encoder.int8.onnx" if (d / "encoder.int8.onnx").exists() else d / "encoder.onnx"
                self.stream_rec = sherpa_onnx.OnlineRecognizer.from_transducer(
                    tokens=toks, encoder=str(enc), decoder=str(d / "decoder.onnx"),
                    joiner=str(d / "joiner.onnx"), num_threads=_threads(),
                    sample_rate=SAMPLE_RATE, feature_dim=80,
                    decoding_method="modified_beam_search", max_active_paths=4,
                    modeling_unit="cjkchar", hotwords_score=1.8,
                )
                self.stream_hotwords = True
            else:
                self.stream_rec = sherpa_onnx.OnlineRecognizer.from_paraformer(
                    tokens=toks, encoder=str(d / "encoder.int8.onnx"),
                    decoder=str(d / "decoder.int8.onnx"), num_threads=_threads(),
                    sample_rate=SAMPLE_RATE, feature_dim=80, decoding_method="greedy_search",
                )
                self.stream_hotwords = False
            self.stream_kind = kind
            self.stream_name = f"sherpa-onnx 真流式 / {d.name}"
            # 预热一次消除首句冷启动
            seg = StreamingSegment(self.stream_rec)
            seg.accept(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
            seg.final()
            print(f"[流式ASR] 已就绪 {self.stream_name}（{int((time.perf_counter()-t0)*1000)} ms）")
        except Exception as exc:
            self.stream_error = f"{type(exc).__name__}: {exc}"
            self.stream_rec = None

    def _load_final(self) -> None:
        try:
            import sherpa_onnx

            t0 = time.perf_counter()
            if (SENSEVOICE_DIR / "model.int8.onnx").exists() and (SENSEVOICE_DIR / "tokens.txt").exists():
                self.final_rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(SENSEVOICE_DIR / "model.int8.onnx"),
                    tokens=str(SENSEVOICE_DIR / "tokens.txt"),
                    num_threads=_threads(), language="zh", use_itn=True,
                )
                self.final_kind = "sensevoice"
                self.final_name = "SenseVoice-small（定稿+标点+ITN）"
            elif (PARAFORMER_OFFLINE_DIR / "model.int8.onnx").exists():
                self.final_rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
                    paraformer=str(PARAFORMER_OFFLINE_DIR / "model.int8.onnx"),
                    tokens=str(PARAFORMER_OFFLINE_DIR / "tokens.txt"),
                    num_threads=_threads(), sample_rate=SAMPLE_RATE, feature_dim=80,
                )
                self.final_kind = "paraformer"
                self.final_name = "Paraformer-zh-small（离线定稿）"
            else:
                self.final_error = "未找到定稿 ASR 模型"
                return
            self.decode_offline(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
            print(f"[定稿ASR] 已就绪 {self.final_name}（{int((time.perf_counter()-t0)*1000)} ms）")
        except Exception as exc:
            self.final_error = f"{type(exc).__name__}: {exc}"
            self.final_rec = None

    def _load_csc(self) -> None:
        if not CSC_ENABLED:
            self.csc_error = "已关闭"
            return
        model_path = MACBERT_CSC_DIR / "model.onnx"
        vocab_path = MACBERT_CSC_DIR / "vocab.txt"
        if not (model_path.exists() and vocab_path.exists()):
            self.csc_error = "缺少 macbert4csc-onnx 模型"
            return
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = min(4, _threads())
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self._csc_sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
            lines = vocab_path.read_text("utf-8").splitlines()
            self._csc_id2tok = lines
            self._csc_vocab = {tok: i for i, tok in enumerate(lines)}
            self.csc_ready = True
            print("[中文纠错] MacBERT4CSC ONNX 已就绪")
        except Exception as exc:
            self.csc_error = f"{type(exc).__name__}: {exc}"
            self.csc_ready = False

    def create_stream(self, hotwords: list[str] | None = None) -> StreamingSegment:
        hw = _format_hotwords(hotwords) if self.stream_hotwords else ""
        return StreamingSegment(self.stream_rec, hotwords_str=hw, offline_fallback=self if self.final_rec else None)

    def decode_offline(self, audio: np.ndarray) -> str:
        if self.final_rec is None or audio.size == 0:
            return ""
        pcm = np.ascontiguousarray(audio, dtype=np.float32)
        with self._final_lock:
            s = self.final_rec.create_stream()
            s.accept_waveform(SAMPLE_RATE, pcm)
            self.final_rec.decode_stream(s)
            raw = s.result.text or ""
        return re.sub(r"\s{2,}", " ", _TAG_RE.sub("", raw)).strip()

    def csc_correct(self, text: str, threshold: float = 0.90) -> tuple[str, list[dict[str, Any]]]:
        """保守同音字纠错：仅当置信度 >= 0.90 且新旧汉字同音时替换，零术语误改。"""
        if not self.csc_ready or not text or len(text) < 6 or len(text) > 120:
            return text, []
        try:
            from pypinyin import lazy_pinyin
        except Exception:
            return text, []
        cls_id = self._csc_vocab.get("[CLS]", 101)
        sep_id = self._csc_vocab.get("[SEP]", 102)
        unk_id = self._csc_vocab.get("[UNK]", 100)
        chars = list(text)
        ids = [cls_id] + [self._csc_vocab.get(ch.lower(), unk_id) for ch in chars] + [sep_id]
        arr = np.array([ids], dtype=np.int64)
        mask = np.ones_like(arr, dtype=np.int64)
        types = np.zeros_like(arr, dtype=np.int64)
        feeds = {"input_ids": arr, "attention_mask": mask}
        in_names = {i.name for i in self._csc_sess.get_inputs()}
        if "token_type_ids" in in_names:
            feeds["token_type_ids"] = types
        with self._csc_lock:
            logits = self._csc_sess.run(None, feeds)[0][0]  # [seq, vocab]
        out = list(chars)
        edits: list[dict[str, Any]] = []
        for idx, ch in enumerate(chars):
            if not _CJK_RE.match(ch):
                continue
            vec = logits[idx + 1]
            pred_id = int(np.argmax(vec))
            if pred_id >= len(self._csc_id2tok):
                continue
            pred = self._csc_id2tok[pred_id]
            if pred == ch or len(pred) != 1 or not _CJK_RE.match(pred):
                continue
            # softmax 概率
            m = float(np.max(vec))
            exps = np.exp(vec - m)
            prob = float(exps[pred_id] / np.sum(exps))
            if prob < threshold:
                continue
            if lazy_pinyin(ch) == lazy_pinyin(pred):
                out[idx] = pred
                edits.append({"pos": idx, "old": ch, "new": pred, "prob": round(prob, 3)})
        return "".join(out), edits

    def status(self) -> dict[str, Any]:
        return {
            "streaming": {
                "ready": self.stream_rec is not None,
                "model": self.stream_name,
                "kind": self.stream_kind,
                "hotwords_bias": self.stream_hotwords,
                "error": self.stream_error,
            },
            "final": {
                "ready": self.final_rec is not None,
                "model": self.final_name,
                "kind": self.final_kind,
                "error": self.final_error,
            },
            "csc": {
                "ready": self.csc_ready,
                "model": "MacBERT4CSC-ONNX" if self.csc_ready else "",
                "error": self.csc_error,
            },
        }


ENGINE = ASREngineManager()
