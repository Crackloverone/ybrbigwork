"""抽取准确率评测：5 段课堂语料（4.4 分钟）上的作业 F1 与重点句召回。

两层口径：
  A 文本层：直接喂人工转写文本，量规则+模型能做到的上限（P/R/F1）
  B 端到端：先过离线 ASR 再抽取，量识别误差累积后还剩多少召回

说明：语料是 TTS 合成的仿真课堂（含定义/考点/作业/例子/题外话五类），
不是真人课堂录音；gold 为人工逐句标注，脚本内硬编码，可复现。
"""
import sys, wave, json, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app import textproc, classwork  # noqa: E402
from app.asr.sherpa_engine import SherpaEngine  # noqa: E402

D = Path(__file__).parent / "_tts" / "lect"

# 人工标注（二审版：定义/公式与作业单列，定义句算重点）
GOLD = {
    "s1": {"hw": [11], "key": [2, 7, 11]},
    "s2": {"hw": [8], "key": [3, 4, 6]},
    "s3": {"hw": [8], "key": [5, 6]},
    "s4": {"hw": [8], "key": [2, 5, 6]},
    "s5": {"hw": [6], "key": [4, 5, 9]},
}

SENT = re.compile(r"[。！？；]+")


def split(text):
    return [s.strip() for s in SENT.split(text) if s.strip()]


def rd(p):
    with wave.open(str(p)) as w:
        return w.getnframes() / w.getframerate(), (
            __import__("numpy").frombuffer(w.readframes(w.getnframes()), dtype="int16")
            .astype("float32") / 32768.0)


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return round(p * 100, 1), round(r * 100, 1), round(f * 100, 1)


tp_hw = fp_hw = fn_hw = 0
tp_key = fp_key = fn_key = 0
detail = []

for seg, g in GOLD.items():
    text = (D / f"{seg}.txt").read_text(encoding="utf-8").strip()
    sents = split(text)
    hits_hw, hits_key = [], []
    for i, s in enumerate(sents, 1):
        kinds, score = textproc.classify(s)
        is_hw = "homework" in kinds
        is_key = score >= 2

        if is_hw:
            hits_hw.append(i)
        if is_key:
            hits_key.append(i)
    g_hw, g_key = set(g["hw"]), set(g["key"])
    tp_hw += len(g_hw & set(hits_hw)); fp_hw += len(set(hits_hw) - g_hw); fn_hw += len(g_hw - set(hits_hw))
    tp_key += len(g_key & set(hits_key)); fp_key += len(set(hits_key) - g_key); fn_key += len(g_key - set(hits_key))
    detail.append({"seg": seg, "sentences": len(sents), "hw_hit": hits_hw, "hw_gold": g["hw"],
                   "key_hit": hits_key, "key_gold": g["key"]})

p, r, f = prf(tp_hw, fp_hw, fn_hw)
pk, rk, fk = prf(tp_key, fp_key, fn_key)
print("A 文本层（规则上限）")
print(f"  作业抽取  P={p}%  R={r}%  F1={f}%   (TP={tp_hw} FP={fp_hw} FN={fn_hw})")
print(f"  重点句(摘要候选)  P={pk}%  R={rk}%  F1={fk}%   (TP={tp_key} FP={fp_key} FN={fn_key})")
for d in detail:
    print(f"    {d['seg']}: {d['sentences']} 句  作业命中{d['hw_hit']}/标注{d['hw_gold']}"
          f"  重点命中{d['key_hit']}/标注{d['key_gold']}")

# ---- B 端到端：ASR 后再抽取（整段文本，检查作业是否还能抓到）
eng = SherpaEngine()
e2e = []
for seg in GOLD:
    dur, pcm = rd(D / f"{seg}.wav")
    step = 12 * 16000
    hyp = "".join(eng.decode(pcm[i:i + step]) for i in range(0, len(pcm), step))
    kinds_all, _ = textproc.classify(hyp)
    has_hw = "homework" in kinds_all or classwork.detect_kind(hyp)[0] == "homework"
    hw_gold_n = len(GOLD[seg]["hw"])
    # 逐句找 homework 关键词句子数
    hw_sent = sum(1 for s in re.split(r"[，。！？]", hyp) if "作业" in s)
    e2e.append({"seg": seg, "dur_s": round(dur, 1), "asr_hw": has_hw,
                "hw_sentences": hw_sent, "hw_gold": hw_gold_n, "text": hyp[:60]})
    print(f"    {seg}: {dur:.0f}s  整段含作业={has_hw}  作业句粗计={hw_sent}/{hw_gold_n}")

rec = sum(1 for e in e2e if e["asr_hw"]) / len(e2e)
print(f"\nB 端到端：作业「是否出现」召回 {rec*100:.0f}%（{sum(1 for e in e2e if e['asr_hw'])}/{len(e2e)} 段）")

out = Path(__file__).parent / "_extract_eval.json"
out.write_text(json.dumps({"text_layer": {"hw": {"P": p, "R": r, "F1": f},
                                          "key": {"P": pk, "R": rk, "F1": fk}},
                           "detail": detail, "e2e": e2e}, ensure_ascii=False, indent=2),
              encoding="utf-8")
print(f"已写入 {out}")


