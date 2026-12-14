# -*- coding: utf-8 -*-
"""验证真流式模型：首字延迟、回改次数、RTF。"""
import sys
import time
import wave

import numpy as np

sys.path.insert(0, r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\backend")

from app.asr import streaming

WAV = sys.argv[1] if len(sys.argv) > 1 else r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\tools\_tts\lecture.wav"


def load_pcm(path):
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


pcm = load_pcm(WAV)
factory = streaming.online_factory()
print("流式可用:", factory.available, "|", factory.name, "| 加载", factory.load_ms, "ms", "| 错误", factory.error or "无")
if not factory.available:
    sys.exit(1)

stream = factory.new_stream()
step = 1600  # 100ms
texts = []
first_char_ms = None
t0 = time.perf_counter()
for i in range(0, len(pcm), step):
    frame = pcm[i:i + step]
    stream.accept(frame)
    d = stream.detail()
    t = (d.get("text") or "").strip()
    texts.append(t)
    if first_char_ms is None and t:
        first_char_ms = int((time.perf_counter() - t0) * 1000)
    time.sleep(0.1)  # 模拟实时节奏，便于和线上口径对比
final = (stream.final().get("text") or "").strip()
elapsed = time.perf_counter() - t0

# 回改统计：相邻文本 a->b，若 b 不再以 a 为前缀（前面已上屏的字被改掉），记一次
def common_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


revise = 0
for a, b in zip(texts, texts[1:]):
    if a and b and common_prefix(a, b) < len(a):
        revise += 1

print(f"音频时长 {len(pcm)/16000:.1f}s")
print(f"首字延迟 {first_char_ms} ms")
print(f"回改次数 {revise}")
print(f"最终文本: {final[:120]}")
print(f"RTF {(time.perf_counter()-t0 - len(pcm)/16000)/ (len(pcm)/16000):.2f}（含真实播放等待，仅供参考）")
