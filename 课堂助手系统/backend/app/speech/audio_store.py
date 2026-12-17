"""课堂原声录制与回放：裸 PCM 落盘，支持 HTTP 206 Range 整课拖动与按句秒切 WAV。"""
from __future__ import annotations

import re
import struct
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from ..config import AUDIO_DIR, AUDIO_KEEP_DAYS, AUDIO_MAX_MINUTES, AUDIO_RECORD_ENABLED, SAMPLE_RATE

_SAFE = re.compile(r"[^0-9A-Za-z_\-]")


def pcm_path(code: str) -> Path:
    return AUDIO_DIR / f"{_SAFE.sub('', code or '')[:48]}.pcm"


def wav_header(data_bytes: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_bytes, b"WAVE",
        b"fmt ", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16,
        b"data", data_bytes,
    )


def data_len(code: str) -> int:
    p = pcm_path(code)
    return p.stat().st_size if p.exists() else 0


def audio_meta(code: str) -> dict[str, Any]:
    n = data_len(code)
    return {
        "exists": n > 0,
        "bytes": n,
        "seconds": round(n / (SAMPLE_RATE * 2), 2) if n > 0 else 0.0,
        "url": f"/api/sessions/{code}/audio",
    }


def read_slice_bytes(path: Path, offset: int, length: int) -> bytes:
    if not path.exists():
        return b""
    total = path.stat().st_size
    a = max(0, min(offset, total))
    b = max(a, min(total, a + length))
    with open(path, "rb") as fh:
        fh.seek(a)
        return fh.read(b - a)


def read_wav_clip(code: str, start_s: float, dur_s: float) -> bytes:
    p = pcm_path(code)
    if not p.exists():
        return b""
    total = p.stat().st_size
    a = max(0, int(start_s * SAMPLE_RATE) * 2)
    b = min(total, a + int(dur_s * SAMPLE_RATE) * 2)
    if b <= a:
        return b""
    with open(p, "rb") as fh:
        fh.seek(a)
        raw = fh.read(b - a)
    return wav_header(len(raw)) + raw


def stream_wav(code: str, chunk_bytes: int = 65536) -> Iterator[bytes]:
    p = pcm_path(code)
    if not p.exists():
        return
    total = p.stat().st_size
    yield wav_header(total)
    with open(p, "rb") as fh:
        while True:
            buf = fh.read(chunk_bytes)
            if not buf:
                break
            yield buf


def cleanup_expired() -> int:
    if not AUDIO_DIR.exists():
        return 0
    cutoff = time.time() - AUDIO_KEEP_DAYS * 86400
    removed = 0
    for p in AUDIO_DIR.glob("*.pcm"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed


class AudioRecorder:
    def __init__(self, code: str) -> None:
        self.code = code
        self.path = pcm_path(code)
        self.enabled = AUDIO_RECORD_ENABLED
        self.bytes = 0
        self._lock = threading.Lock()
        self._fh: Any = None
        if self.enabled:
            try:
                AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                self._fh = open(self.path, "ab")
                self.bytes = self.path.stat().st_size if self.path.exists() else 0
            except OSError:
                self.enabled = False

    def write(self, pcm: np.ndarray) -> None:
        if not self.enabled or pcm.size == 0 or self.bytes >= AUDIO_MAX_MINUTES * 60 * SAMPLE_RATE * 2:
            return
        raw = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        with self._lock:
            if self._fh is not None:
                self._fh.write(raw)
                self.bytes += len(raw)

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
