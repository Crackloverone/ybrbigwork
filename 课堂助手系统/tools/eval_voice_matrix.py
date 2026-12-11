"""远场 × 噪声 对比评测：1/3/5 米 × 安静/55dB/70dB。

真课堂录音需要 5 位同学各 20 分钟，课程项目里退一步做"可控仿真"：
用同一段合成讲课音频，按距离衰减 + 合成混响 + 噪声混入，再走真实 WS 链路，
测 CER、首字延迟、句末上屏、回改次数，写出 CSV 和 Markdown 表。

用法（服务已在 8877 起来、CLASSROOM_AUDIO=0 即可）：
    python tools/eval_voice_matrix.py --base http://127.0.0.1:8877
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import sys
import time
import wave
from pathlib import Path

import numpy as np
import requests
import websockets

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
OUT_DIR = PROJECT / "docs" / "评测"
SR = 16000

# 与 tools/_tts/matrix.wav 一一对应的参考文本（TTS 合成时用的原文）
REF_TEXT = ("同学们好，今天我们讲三个重点。语音识别的核心是声学模型和语言模型。"
            "这里是重点，考试会考。")

DISTANCES = [(1, "1m"), (3, "3m"), (5, "5m")]
NOISES = [(None, "安静"), (10.0, "55dB"), (-3.0, "70dB")]   # 数值是信噪比 dB


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data.astype(np.float32) / 32768.0


def reverb(pcm: np.ndarray, rt60: float) -> np.ndarray:
    """合成混响：指数衰减脉冲响应，房间越大尾巴越长。"""
    if rt60 <= 0.05:
        return pcm
    n = int(SR * rt60)
    t = np.arange(n) / SR
    ir = np.exp(-6.9 * t / rt60)
    # 前几个早期反射，位置随房间大小变
    for delay_ms, gain in ((12, 0.5), (23, 0.35), (37, 0.22), (51, 0.15)):
        idx = int(SR * delay_ms / 1000 * (1 + rt60))
        if idx < n:
            ir[idx] += gain
    ir = ir / np.sqrt(np.sum(ir ** 2) + 1e-9)
    wet = np.convolve(pcm, ir.astype(np.float32))[: pcm.size]
    return (0.75 * pcm + 0.45 * wet).astype(np.float32)


def add_noise(pcm: np.ndarray, snr_db: float | None, rng: np.random.RandomState) -> np.ndarray:
    if snr_db is None:
        # 安静教室：只剩一点点底噪（约 45dB SNR）
        snr_db = 45.0
    # 粉红噪声近似：白噪声一阶低通，更像空调/人声底噪
    white = rng.normal(0, 1, pcm.size).astype(np.float32)
    pink = np.copy(white)
    for i in range(1, pink.size):
        pink[i] = 0.98 * pink[i - 1] + 0.02 * white[i]
    ps = float(np.mean(pcm ** 2) + 1e-12)
    pn = float(np.mean(pink ** 2) + 1e-12)
    target = ps / (10 ** (snr_db / 10.0))
    pink *= math.sqrt(target / pn)
    return np.clip(pcm + pink, -1.0, 1.0).astype(np.float32)


def far_field(pcm: np.ndarray, meters: float) -> np.ndarray:
    """距离衰减：1 米为 0dB，按平方反比，另外加房间混响。"""
    gain = 1.0 / max(1.0, meters)
    rt60 = {1: 0.30, 3: 0.55, 5: 0.85}.get(int(meters), 0.6)
    out = reverb(pcm * gain, rt60)
    peak = float(np.abs(out).max())
    if peak > 0.98:                         # 别把仿真做爆音，爆音是单独一项校准
        out = out / peak * 0.98
    return out


def norm(text: str) -> str:
    """去标点/空白，并把单个阿拉伯数字折成中文数字，避免 ITN 后"3 个"与"三个"算错。"""
    drop = set("，。！？、；：,.!?;: \n\t“”‘’()（）")
    digits = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四",
              "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}
    out = []
    for ch in str(text or ""):
        if ch in drop:
            continue
        out.append(digits.get(ch, ch))
    return "".join(out)


def cer(ref: str, hyp: str) -> float:
    """编辑距离 / 参考长度。"""
    r, h = norm(ref), norm(hyp)
    if not r:
        return 0.0
    prev = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        cur = [i]
        for j, hc in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(r)


async def feed(ws, pcm: np.ndarray, chunk_ms: int = 100) -> None:
    step = SR * chunk_ms // 1000
    i16 = np.clip(pcm * 32767, -32768, 32767).astype(np.int16)
    for i in range(0, i16.size, step):
        await ws.send(i16[i:i + step].tobytes())
        await asyncio.sleep(chunk_ms / 1000.0)


async def run_one(base: str, ws_base: str, pcm: np.ndarray, label: str) -> dict:
    info = requests.post(base + "/api/sessions", json={"title": f"评测 {label}"}, timeout=20).json()
    code, token = info["code"], info["teacher_token"]
    items: list[str] = []
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "start"}))
        await asyncio.sleep(0.3)
        feeder = asyncio.create_task(feed(ws, pcm))
        while not feeder.done():
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.3)
            except asyncio.TimeoutError:
                continue
            if isinstance(raw, bytes):
                continue
            msg = json.loads(raw)
            if msg.get("type") == "item":
                items.append((msg.get("item") or {}).get("display") or "")
        await asyncio.sleep(2.5)
        await ws.send(json.dumps({"type": "stop"}))
        await asyncio.sleep(0.3)

    st = requests.get(f"{base}/api/sessions/{code}/state", timeout=20).json()
    m = st.get("metrics") or {}
    hyp = "".join(items)
    res = {
        "条件": label,
        "CER": round(cer(REF_TEXT, hyp), 4),
        "首字P50ms": m.get("first_char_p50_ms", 0),
        "首字P95ms": m.get("first_char_p95_ms", 0),
        "句末P50ms": m.get("latency_p50_ms", 0),
        "句末P95ms": m.get("latency_p95_ms", 0),
        "回改次数": m.get("revisions", 0),
        "句数": m.get("segments", len(items)),
        "低置信句": m.get("low_conf_items", 0),
        "静音判定": m.get("hangover_p50_ms", 0),
        "识别文本": hyp[:120],
    }
    requests.delete(f"{base}/api/sessions/{code}?token={token}", timeout=20)
    return res


def ablation(pcm: np.ndarray) -> list[dict]:
    """消融：原始解码 / 加热词纠错 / 再加 ITN，看 CER 各降多少。"""
    sys.path.insert(0, str(PROJECT / "backend"))
    from app import textproc                      # noqa: E402
    from app.asr.sherpa_engine import SherpaEngine  # noqa: E402
    from app.config import MODELS_DIR            # noqa: E402

    eng = SherpaEngine(MODELS_DIR / "sherpa-onnx-paraformer-zh-small-2024-03-09")
    eng.load()
    hot = ["语音识别", "声学模型", "语言模型", "端到端", "训练数据", "真实课堂"]
    raw = eng.decode(pcm)
    corrected = textproc.correct_with_hotwords(textproc.clean_display(raw), hot)
    itn = textproc.itn(corrected)
    return [
        {"变体": "原始解码", "CER": round(cer(REF_TEXT, raw), 4), "示例": raw[:60]},
        {"变体": "+热词纠错", "CER": round(cer(REF_TEXT, corrected), 4), "示例": corrected[:60]},
        {"变体": "+ITN", "CER": round(cer(REF_TEXT, itn), 4), "示例": itn[:60]},
    ]


async def main(base: str, tts: Path, limit_s: float) -> int:
    ws_base = base.replace("http", "ws", 1)
    clean = load_wav(tts)[: int(SR * limit_s)]
    rows: list[dict] = []
    print(f"评测音频 {clean.size / SR:.1f}s，{len(DISTANCES)} 距离 × {len(NOISES)} 噪声\n")
    for meters, dlabel in DISTANCES:
        for snr, nlabel in NOISES:
            rng = np.random.RandomState(20261210 + int(meters * 10) + int((snr or 0) * 10))
            pcm = add_noise(far_field(clean, meters), snr, rng)
            row = await run_one(base, ws_base, pcm, f"{dlabel}/{nlabel}")
            rows.append(row)
            print(f"  {row['条件']:<10} CER {row['CER']:.1%}  首字 {row['首字P50ms']}ms  "
                  f"句末 {row['句末P50ms']}ms  回改 {row['回改次数']}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = OUT_DIR / "语音矩阵结果.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    print("\n消融（同一段 1 米干净音频，离线解码三次）：")
    abl = ablation(clean)
    for a in abl:
        print(f"  {a['变体']:<8} CER {a['CER']:.1%}")

    lines = ["| 条件 | CER | 首字 P50 | 首字 P95 | 句末 P50 | 句末 P95 | 回改 | 句数 | 低置信 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['条件']} | {r['CER']:.1%} | {r['首字P50ms']}ms | {r['首字P95ms']}ms | "
                     f"{r['句末P50ms']}ms | {r['句末P95ms']}ms | {r['回改次数']} | {r['句数']} | {r['低置信句']} |")
    lines += ["", "| 消融变体 | CER | 说明 |", "| --- | --- | --- |"]
    for a in abl:
        lines.append(f"| {a['变体']} | {a['CER']:.1%} | {a['示例']} |")
    (OUT_DIR / "语音矩阵结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n结果：{csv_path} 与 语音矩阵结果.md")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8877")
    ap.add_argument("--tts", default=str(HERE / "_tts" / "matrix.wav"))
    ap.add_argument("--seconds", type=float, default=30.0)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.base, Path(a.tts), a.seconds)))


