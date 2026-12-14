# -*- coding: utf-8 -*-
"""两种识别模式对比：离线前缀 vs 真流式。

指标：CER（字错率）、首字延迟、回改次数、术语召回率、RTF。
"""
import json
import re
import sys
import time
import wave

import numpy as np

sys.path.insert(0, r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\backend")

from app.asr import streaming
from app.asr.sherpa_engine import SherpaEngine

WAV = r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\tools\_tts\eval_lecture.wav"
REF = r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\tools\_tts\eval_lecture.txt"
TERMS = ["二叉树", "前序遍历", "中序遍历", "后序遍历", "根节点", "左子树", "右子树", "考试"]


def norm(s):
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", s or "")


def cer(ref, hyp):
    r, h = norm(ref), norm(hyp)
    d = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        d[i][0] = i
    for j in range(len(h) + 1):
        d[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1,
                          d[i - 1][j - 1] + (0 if r[i - 1] == h[j - 1] else 1))
    return d[len(r)][len(h)] / max(1, len(r))


def load(path):
    with wave.open(path, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def term_recall(hyp):
    got = [t for t in TERMS if t in (hyp or "")]
    return len(got), got


ref = open(REF, encoding="utf-8").read().strip()
pcm = load(WAV)
print(f"音频 {len(pcm)/16000:.1f}s | 参考 {len(norm(ref))} 字")

out = {}

# ---------- A 离线前缀解码（现状）
# paraformer 对超长音频会报 reshape 错，按 12 秒切段再拼
eng = SherpaEngine()
t0 = time.perf_counter()
seg = 12 * 16000
hyp_off = "".join(eng.decode(pcm[i:i + seg]) for i in range(0, len(pcm), seg))
t_off = time.perf_counter() - t0
out["offline"] = {
    "hyp": hyp_off, "cer": round(cer(ref, hyp_off), 4),
    "terms": term_recall(hyp_off), "rtf": round(t_off / (len(pcm) / 16000), 3),
}
print(f"\n[A 离线] CER={out['offline']['cer']:.1%} 术语={out['offline']['terms'][0]}/{len(TERMS)} RTF={out['offline']['rtf']}")
print("   " + hyp_off[:100])

# ---------- B 真流式（逐帧，不 sleep，按音频时间轴记首字）
factory = streaming.online_factory()
if not factory.available:
    print("\n[B 流式] 不可用:", factory.error)
    sys.exit(0)
stream = factory.new_stream()
step = 1600
first_at = None
texts = []
for i in range(0, len(pcm), step):
    stream.accept(pcm[i:i + step])
    d = stream.detail()
    t = (d.get("text") or "").strip()
    texts.append(t)
    if first_at is None and t:
        first_at = (i + step) / 16000.0
final = (stream.final().get("text") or "").strip()


def common_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


rev = sum(1 for a, b in zip(texts, texts[1:]) if a and b and common_prefix(a, b) < len(a))
out["stream"] = {
    "hyp": final, "cer": round(cer(ref, final), 4), "terms": term_recall(final),
    "first_char_s": round(first_at or 0, 3), "revise": rev,
}
print(f"\n[B 流式] CER={out['stream']['cer']:.1%} 术语={out['stream']['terms'][0]}/{len(TERMS)} "
      f"首字={out['stream']['first_char_s']*1000:.0f}ms 回改={rev}")
print("   " + final[:100])

# ---------- C 流式 + 热词（paraformer 不支持解码热词，走系统已有的后处理纠错）
hot = r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\tools\_tts\hotwords.txt"
with open(hot, "w", encoding="utf-8") as f:
    f.write("\n".join(TERMS) + "\n")
try:
    import sherpa_onnx
    from app.config import MODELS_DIR
    from app import textproc
    d = factory.model_dir
    if (d / "joiner.onnx").exists():
        rec_h = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(d / "tokens.txt"), encoder=str(d / "encoder.onnx"),
            decoder=str(d / "decoder.onnx"), joiner=str(d / "joiner.onnx"),
            num_threads=4, sample_rate=16000, feature_dim=80,
            decoding_method="modified_beam_search", max_active_paths=8,
            hotwords_file=hot, hotwords_score=2.0, modeling_unit="cjkchar",
        )
        s2 = rec_h.create_stream()
        for i in range(0, len(pcm), step):
            s2.accept_waveform(16000, pcm[i:i + step])
            while rec_h.is_ready(s2):
                rec_h.decode_stream(s2)
        s2.input_finished()
        while rec_h.is_ready(s2):
            rec_h.decode_stream(s2)
        hyp_h = str(rec_h.get_result(s2)).strip()
    else:
        # 流式 paraformer：解码期没有热词接口，用系统里的热词后处理兜底
        hyp_h = textproc.correct_with_hotwords(final, TERMS)
    out["stream_hot"] = {"hyp": hyp_h, "cer": round(cer(ref, hyp_h), 4), "terms": term_recall(hyp_h),
                         "mode": "decode" if (d / "joiner.onnx").exists() else "post"}
    print(f"\n[C 流式+热词({out['stream_hot']['mode']})] CER={out['stream_hot']['cer']:.1%} "
          f"术语={out['stream_hot']['terms'][0]}/{len(TERMS)}")
    print("   " + hyp_h[:100])
except Exception as exc:                                  # noqa: BLE001
    print("\n[C 流式+热词] 失败:", exc)

with open(r"D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\tools\_asr_cmp.json", "w", encoding="utf-8") as f:
    json.dump({"ref": ref, **out}, f, ensure_ascii=False, indent=1)
print("\n结果已写入 tools/_asr_cmp.json")

