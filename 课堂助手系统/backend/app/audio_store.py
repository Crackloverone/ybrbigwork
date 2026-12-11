"""原声回放：把老师通道的 16k PCM 落盘，按句切出一小段 WAV 供前端播放。

设计取舍：
- 只存老师通道。学生"按住说话"是私密短句，落盘收益小、隐私风险大。
- 存裸 PCM（`.pcm`）而不是 WAV：进程被强杀时 WAV 头里的长度是错的，
  播放器会以为文件坏了；裸 PCM 在读取时现算头，任何时候都正确。
- 按句切片（默认 6 秒）而不是全量拖动：点一句就听这一句，几百 KB，秒开。
"""
from __future__ import annotations

import io
import os
import re
import struct
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import (
    AUDIO_CLIP_DEFAULT_S,
    AUDIO_DIR,
    AUDIO_ENABLED,
    AUDIO_KEEP_DAYS,
    AUDIO_MAX_MIN,
    SAMPLE_RATE,
)

_SAFE = re.compile(r"[^0-9A-Za-z_\-]")


def safe_code(code: str) -> str:
    return _SAFE.sub("", code or "")[:48]


def pcm_path(code: str) -> Path:
    return AUDIO_DIR / f"{safe_code(code)}.pcm"


def wav_header(data_bytes: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    """44 字节标准 WAV 头：16bit 单声道。"""
    byte_rate = sample_rate * 2
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_bytes, b"WAVE",
        b"fmt ", 16, 1, 1, sample_rate, byte_rate, 2, 16,
        b"data", data_bytes,
    )


class AudioRecorder:
    """一节课一个实例：`write` 由音频循环调用，写盘放在独立线程里排队。"""

    def __init__(self, code: str) -> None:
        self.code = code
        self.path = pcm_path(code)
        self.enabled = AUDIO_ENABLED
        self.start_clock: float | None = None
        self.bytes = 0
        self.dropped = 0
        self.error = ""
        self._fh: Any = None
        self._lock = threading.Lock()
        self._closed = False
        if self.enabled:
            try:
                AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                self._fh = open(self.path, "wb")
            except Exception as exc:                  # noqa: BLE001
                self.enabled = False
                self.error = f"{type(exc).__name__}: {exc}"

    @property
    def seconds(self) -> float:
        return round(self.bytes / (SAMPLE_RATE * 2), 2)

    def write(self, pcm: np.ndarray, clock: float) -> None:
        """clock 是这一块音频在课堂时间轴上的起点。"""
        if not self.enabled or self._closed or pcm.size == 0:
            return
        if self.seconds >= AUDIO_MAX_MIN * 60:
            self.dropped += 1
            return
        if self.start_clock is None:
            self.start_clock = max(0.0, clock)
        data = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        try:
            with self._lock:
                if self._fh is None:
                    return
                self._fh.write(data)
                self.bytes += len(data)
        except Exception as exc:                      # noqa: BLE001
            self.enabled = False
            self.error = f"{type(exc).__name__}: {exc}"

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None

    def meta(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "seconds": self.seconds,
            "bytes": self.bytes,
            "start_clock": round(self.start_clock, 2) if self.start_clock is not None else None,
            "url": f"/api/sessions/{self.code}/audio",
            "error": self.error,
        }

    def clip_ref(self, t0: float, t1: float, code: str) -> dict[str, Any] | None:
        """给一条字幕生成"听原声"的地址；没录音或时间对不上就返回 None。"""
        if not self.enabled or self.start_clock is None or self.bytes <= 0:
            return None
        start = max(0.0, t0 - self.start_clock)
        dur = max(1.5, min(20.0, (t1 - t0) + 0.8))
        if start * SAMPLE_RATE * 2 >= self.bytes:
            return None
        return {
            "t": round(start, 2),
            "dur": round(min(dur, max(1.5, self.seconds - start)), 2),
            "url": f"/api/sessions/{code}/audio/clip?t={start:.2f}&dur={dur:.2f}",
        }


def read_slice(path: Path, start_s: float, dur_s: float) -> bytes:
    """按秒切一段裸 PCM 出来，套上正经 WAV 头。"""
    if not path.exists():
        return b""
    total = path.stat().st_size
    a = max(0, int(start_s * SAMPLE_RATE) * 2)
    b = min(total, a + int(dur_s * SAMPLE_RATE) * 2)
    if b <= a:
        return b""
    with open(path, "rb") as fh:
        fh.seek(a)
        data = fh.read(b - a)
    return wav_header(len(data)) + data


def read_slice_bytes(path: Path, offset: int, length: int) -> bytes:
    if not path.exists():
        return b""
    total = path.stat().st_size
    a = max(0, min(offset, total))
    b = max(a, min(total, a + length))
    with open(path, "rb") as fh:
        fh.seek(a)
        return fh.read(b - a)


def data_len(code: str) -> int:
    p = pcm_path(code)
    return p.stat().st_size if p.exists() else 0


def meta_for(code: str) -> dict[str, Any]:
    p = pcm_path(code)
    n = p.stat().st_size if p.exists() else 0
    return {
        "exists": n > 0,
        "bytes": n,
        "seconds": round(n / (SAMPLE_RATE * 2), 2),
        "url": f"/api/sessions/{code}/audio",
        "clips": f"/api/sessions/{code}/audio/clip",
    }


def delete(code: str) -> None:
    try:
        pcm_path(code).unlink(missing_ok=True)
    except Exception:
        pass


def cleanup(days: int | None = None) -> int:
    """清理过期录音：默认留 7 天，避免一学期下来把磁盘塞满。"""
    if not AUDIO_DIR.exists():
        return 0
    limit = time.time() - (days if days is not None else AUDIO_KEEP_DAYS) * 86400
    removed = 0
    for p in AUDIO_DIR.glob("*.pcm"):
        try:
            if p.stat().st_mtime < limit:
                p.unlink()
                removed += 1
        except Exception:
            continue
    return removed


def streaming_wav(code: str, chunk: int = 256 * 1024):
    """全量回放：先发头，再分块发裸 PCM；头里的长度按实际字节算。"""
    p = pcm_path(code)
    total = p.stat().st_size if p.exists() else 0
    yield wav_header(total)
    if total <= 0:
        return
    with open(p, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            yield block
