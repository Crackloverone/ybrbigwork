"""声纹三态阈值标定：用 3 个中文 TTS 音色 × 3 段语料，量类内/类间相似度，扫阈值求 EER。

说明：TTS 音色只有 3 个，类间样本偏少，且合成音比真人更"干净"，
结论只能作为"阈值是否明显失真"的下限校验，真人课堂仍需复测。
"""
import sys, json, wave
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.asr.speaker import SpeakerVerifier  # noqa: E402

D = Path(__file__).parent / "_tts" / "spk"
SR = 16000


def rd(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        n, sr, ch = w.getnframes(), w.getframerate(), w.getnchannels()
        a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    if ch == 2:
        a = a.reshape(-1, 2).mean(1).astype(np.float32)
    if sr != SR:
        idx = np.linspace(0, len(a) - 1, int(len(a) * SR / sr))
        a = np.interp(idx, np.arange(len(a)), a).astype(np.float32)
    return a.astype(np.float32)


def cos(a, b):
    return float(a @ b)


v = SpeakerVerifier()
spk = {}
for p in sorted(D.glob("*.wav")):
    who = p.stem.split("_")[0]
    vec = v.embed(rd(p))
    if vec is None:
        print(f"跳过 {p.name}（太短或提取失败）")
        continue
    spk.setdefault(who, []).append(vec)

names = sorted(spk)
print("音色：", {k: len(x) for k, x in spk.items()})

intra, inter = [], []
for i, a in enumerate(names):
    for x in range(len(spk[a])):
        for y in range(x + 1, len(spk[a])):
            intra.append(cos(spk[a][x], spk[a][y]))
    for b in names[i + 1:]:
        for x in spk[a]:
            for y in spk[b]:
                inter.append(cos(x, y))


def stat(xs):
    xs = np.asarray(xs)
    return {"n": len(xs), "min": round(float(xs.min()), 3),
            "mean": round(float(xs.mean()), 3), "max": round(float(xs.max()), 3),
            "p5": round(float(np.percentile(xs, 5)), 3),
            "p95": round(float(np.percentile(xs, 95)), 3)}


si, se = stat(intra), stat(inter)
print(f"\n类内(同音色) {si}\n类间(异音色) {se}")

rows = []
for t in np.arange(0.30, 0.951, 0.01):
    frr = sum(1 for x in intra if x < t) / len(intra)      # 同一人被判"不像"
    far = sum(1 for x in inter if x >= t) / len(inter)     # 不同人被判"像"
    rows.append((round(float(t), 2), round(frr * 100, 1), round(far * 100, 1),
                 round(abs(frr - far) * 100, 1)))
best = min(rows, key=lambda r: r[3])
print(f"\nEER 最优点：阈值 {best[0]}  FRR={best[1]}%  FAR={best[2]}%")
print("\n阈值扫描（每 0.05）：")
for r in rows:
    if abs(round(r[0] * 20) - r[0] * 20) < 1e-6:
        print(f"  {r[0]:.2f}  FRR={r[1]:>5}%  FAR={r[2]:>5}%")

# ---- 混音段：模拟两人抢话，看稳定性是否掉下来
if all(k in spk for k in ("huihui", "kangkang")):
    h, k = rd(D / "huihui_0.wav"), rd(D / "kangkang_0.wav")
    n = min(len(h), len(k))
    hop = 800  # 50ms 交替
    mix = np.concatenate([(h if (i // hop) % 2 == 0 else k)[i:i + hop] for i in range(0, n, hop)])
    same2 = rd(D / "huihui_1.wav")
    solo = np.concatenate([h, same2])   # 同一人连续说两句

def stability(aud):
    win = len(aud) // 3
    vs = [v.embed(aud[i * win:(i + 1) * win]) for i in range(3)]
    vs = [x for x in vs if x is not None]
    s = []
    for i in range(len(vs)):
        for j in range(i + 1, len(vs)):
            s.append(cos(vs[i], vs[j]))
    return round(float(np.mean(s)), 3) if s else 1.0


if all(k in spk for k in ("huihui", "kangkang")):
    st_mix, st_solo = stability(mix), stability(solo)
    print(f"\n稳定性：混音段(两人抢话)={st_mix}  单人连说两句={st_solo}")

cur = {"SAME": 0.60, "MIX": 0.42, "UNKNOWN": 0.48}
sug = {"SAME": best[0],
       "UNKNOWN": round(float(np.percentile(inter, 90)), 2),
       "MIX": 0.50}
print(f"\n当前 {cur}\n建议 {sug}")
print(f"判定：当前 SAME=0.60 → 类间 FAR={sum(1 for x in inter if x >= 0.60)/len(inter)*100:.1f}%"
      f"，类内 FRR={sum(1 for x in intra if x < 0.60)/len(intra)*100:.1f}%")

out = Path(__file__).parent / "_spk_calib.json"
out.write_text(json.dumps({"intra": si, "inter": se, "eer": best, "current": cur,
                           "suggest": sug,
                           "stability": {"mix": st_mix, "solo": st_solo}
                           if all(k in spk for k in ("huihui", "kangkang")) else {}},
                          ensure_ascii=False, indent=2), encoding="utf-8")
print(f"已写入 {out}")
