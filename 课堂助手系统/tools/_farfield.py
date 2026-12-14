"""远场 × 噪声九宫格评测（仿真）。

真实课堂录音需要现场采集，本脚本用"距离低通 + 反向平方衰减 + 指数衰减混响 + 定 SNR 白噪"
合成 1/3/5 米 × 安静/55dB/70dB 九个条件，量 CER 相对干净音频的退化。
局限：这是仿真远场，不等于真实麦克风在真实教室的录得信号，报告里必须如实标注。
"""
import sys, wave, json, re
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.asr.sherpa_engine import SherpaEngine  # noqa: E402

SR = 16000
TTS = Path(__file__).parent / "_tts"


def rd(p):
    with wave.open(str(p)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    return a


def norm(s):
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)


def cer(hyp, ref):
    h, r = norm(hyp), norm(ref)
    d = [[0] * (len(r) + 1) for _ in range(len(h) + 1)]
    for i in range(len(h) + 1):
        d[i][0] = i
    for j in range(len(r) + 1):
        d[0][j] = j
    for i in range(1, len(h) + 1):
        for j in range(1, len(r) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (h[i - 1] != r[j - 1]))
    return d[len(h)][len(r)] / max(1, len(r))


def lowpass(x, fc):
    """频域一阶低通：模拟距离带来的高频衰减。"""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X = X / np.sqrt(1 + (f / fc) ** 2)
    return np.fft.irfft(X, len(x)).astype(np.float32)


def reverb(x, rt60):
    """指数衰减 IR 卷积：简化混响，不做早期反射。"""
    n = int(SR * rt60)
    t = np.arange(n) / SR
    ir = (np.random.randn(n) * np.exp(-6.9 * t / rt60)).astype(np.float32)
    ir[0] = 1.0
    ir /= np.sqrt((ir ** 2).sum())
    y = np.convolve(x, ir)[: len(x)].astype(np.float32)
    return y


def add_noise(x, snr_db, seed=0):
    rng = np.random.default_rng(seed)
    n = rng.standard_normal(len(x)).astype(np.float32)
    ps, pn = (x ** 2).mean(), (n ** 2).mean()
    target = ps / (10 ** (snr_db / 10))
    n *= np.sqrt(target / max(pn, 1e-12))
    return (x + n).astype(np.float32)


def rms_norm(x):
    r = np.sqrt((x ** 2).mean()) + 1e-9
    return (x / r * 0.06).astype(np.float32)   # 归一到统一电平，只比较"信号质量"不比音量


COND = {  # 距离 → (低通截止, RT60, 直达声衰减后归一)
    1: (7600, 0.18),
    3: (5200, 0.38),
    5: (3600, 0.60),
}
NOISE = {"安静": 35.0, "55dB": 10.0, "70dB": -5.0}

src = rd(TTS / "eval_lecture.wav")
gt = (TTS / "eval_lecture.txt").read_text(encoding="utf-8").strip()
eng = SherpaEngine()
base = eng
SEG = 12 * SR

def decode_all(audio):
    return "".join(eng.decode(audio[i:i + SEG]) for i in range(0, len(audio), SEG))


clean_cer = cer(decode_all(src), gt)
print(f"干净基线 CER = {clean_cer*100:.1f}%\n")

rows = []
print(f"{'距离':>4} {'噪声':>5} {'SNR':>5} {'CER':>6} {'退化':>6}  识别样例")
for dist, (fc, rt60) in COND.items():
    for noise, snr in NOISE.items():
        x = lowpass(src, fc)
        x = reverb(x, rt60)
        x = add_noise(x, snr, seed=dist * 10 + int(snr))
        x = rms_norm(x)
        hyp = decode_all(x)
        c = cer(hyp, gt)
        rows.append({"dist_m": dist, "noise": noise, "snr_db": snr,
                     "cer": round(c * 100, 1), "delta": round((c - clean_cer) * 100, 1),
                     "sample": hyp[:26]})
        print(f"{dist:>3}m {noise:>5} {snr:>4}dB {c*100:>5.1f}% {(c-clean_cer)*100:>+5.1f}pt  {hyp[:26]}")

out = Path(__file__).parent / "_farfield.json"
out.write_text(json.dumps({"clean_cer": round(clean_cer * 100, 1),
                            "method": "仿真：低通+指数混响+定SNR白噪，非真实录音",
                            "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n已写入 {out}")
