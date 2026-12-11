"""课堂听讲助手 · 预演评测（可复跑）

做什么：
1. 用本机 TTS 生成一份 14 句的合成课堂（5 个"讲者"音色/语速），只用于链路压测，不冒充真人数据；
2. 离线算 CER：干净 / SNR 10dB / SNR 5dB 三种条件，逐句对比参考文本；
3. 实时跑一遍真实 WebSocket 链路（100ms 一块，1.0 倍速），量端到端首字延迟、句末到上屏延迟；
4. 拉课后笔记，算关键信息完整率（老师明确讲过的定义/考点/作业有没有进笔记）；
5. 结果写到 docs/评测/ 下的 JSON 与 Markdown。

跑法（服务已在 8000 端口运行）：
    python tools/eval_run.py
可选：
    python tools/eval_run.py --skip-latency   # 只算 CER，不跑实时链路
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
sys.path.insert(0, str(PROJECT / "backend"))

from app.asr.sherpa_engine import SherpaEngine  # noqa: E402
from app.config import SAMPLE_RATE  # noqa: E402

BASE = "http://127.0.0.1:8000"
WS = "ws://127.0.0.1:8000"
SCRIPT_JSON = HERE / "eval_script.json"
TTS_PS1 = HERE / "tts_eval.ps1"
OUT_DIR = PROJECT / "docs" / "评测"
CACHE = Path(tempfile.gettempdir()) / "classroom_eval_audio"

PUNCT = re.compile(r"[，,。.！!？?；;：:、\s“”\"'（）()《》<>·—-]+")


def norm(text: str) -> str:
    return PUNCT.sub("", (text or "").lower())


def lev(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str) -> tuple[float, int, int]:
    r, h = norm(ref), norm(hyp)
    if not r:
        return 0.0, 0, 0
    d = lev(r, h)
    return d / len(r), d, len(r)


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1:
            raise ValueError(f"{path.name} 不是 16k 单声道")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def add_noise(audio: np.ndarray, snr_db: float, rng: random.Random) -> np.ndarray:
    active = audio[np.abs(audio) > 0.01]
    if active.size == 0:
        return audio
    sig = float(np.sqrt(np.mean(active ** 2)))
    noise_rms = sig / (10 ** (snr_db / 20))
    noise = np.random.default_rng(rng.randint(0, 10 ** 6)).normal(0, noise_rms, audio.size).astype(np.float32)
    return audio + noise


def speech_bounds(audio: np.ndarray) -> tuple[int, int]:
    """能量法找首/末发声样本，和 pipeline 的 VAD 口径接近。"""
    frame = 320
    rms = []
    for i in range(0, audio.size - frame + 1, frame):
        seg = audio[i:i + frame]
        rms.append(float(np.sqrt(np.mean(seg ** 2) + 1e-12)))
    if not rms:
        return 0, audio.size
    noise = 0.004
    thr = max(0.006, noise * 2.4)
    voiced = [i for i, v in enumerate(rms) if v >= thr]
    if not voiced:
        return 0, audio.size
    start = voiced[0] * frame
    end = min(audio.size, (voiced[-1] + 1) * frame)
    return start, end


def api(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {"detail": str(e)}
        return e.code, body


def tts(script: dict, outdir: Path) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    segs = script["lecture"]["segments"]
    missing = [v["id"] for v in script["voices"]
               if not all((outdir / f"{v['id']}_{s['id']}.wav").exists() for s in segs)]
    if not missing:
        print(f"[TTS] 复用缓存 {outdir}")
        return
    print(f"[TTS] 生成合成课堂音频（{len(missing)} 个音色，每个单独进程）…")
    # 必须用 PowerShell 7：Windows PowerShell 5.1 只认 Huihui，康康/瑶瑶会报"未安装"
    shell = "pwsh" if shutil.which("pwsh") else "powershell"
    for vid in missing:
        cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(TTS_PS1), "-Script", str(SCRIPT_JSON),
               "-OutDir", str(outdir), "-OnlyVoice", vid]
        subprocess.run(cmd, check=True)
    print("[TTS] 完成")


def eval_cer(script: dict, audio_dir: Path) -> list[dict]:
    engine = SherpaEngine()
    rng = random.Random(20261209)
    results = []
    for cond, snr in (("clean", None), ("snr10", 10.0), ("snr5", 5.0)):
        total_dist = total_len = 0
        per_seg = []
        for v in script["voices"]:
            for seg in script["lecture"]["segments"]:
                audio = read_wav(audio_dir / f"{v['id']}_{seg['id']}.wav")
                if snr is not None:
                    audio = add_noise(audio, snr, rng)
                hyp = engine.decode(audio)
                c, d, n = cer(seg["text"], hyp)
                total_dist += d
                total_len += n
                per_seg.append({"voice": v["id"], "seg": seg["id"], "cer": round(c, 4),
                                "ref": seg["text"], "hyp": hyp})
        results.append({
            "condition": cond,
            "snr_db": snr,
            "cer": round(total_dist / total_len, 4) if total_len else 0,
            "chars": total_len,
            "wrong_chars": total_dist,
            "segments": per_seg,
        })
        print(f"[CER] {cond}: {total_dist}/{total_len} = {total_dist / max(1, total_len):.2%}")
    return results


async def run_latency(script: dict, audio_dir: Path) -> dict:
    from websockets.asyncio.client import connect

    status, created = api("/api/sessions", "POST", {"title": "评测 · 梯度下降"})
    code, token = created.get("code"), created.get("teacher_token")
    if not code:
        raise RuntimeError(f"建课失败：{created}")

    voice = script["voices"][0]
    seg_rows: list[dict] = []
    partials: list[tuple[float, str]] = []
    items: list[tuple[float, dict]] = []
    done = asyncio.Event()

    async def recv_loop(ws) -> None:
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=8)
            except asyncio.TimeoutError:
                done.set()
                return
            except Exception:
                done.set()
                return
            if isinstance(raw, bytes):
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            t = time.perf_counter()
            if msg.get("type") == "partial" and (msg.get("text") or "").strip():
                partials.append((t, msg["text"]))
            elif msg.get("type") == "item" and msg.get("item"):
                items.append((t, msg["item"]))
            elif msg.get("type") == "status" and msg.get("ended"):
                done.set()
                return

    try:
        async with connect(f"{WS}/ws/teacher/{code}?token={token}", open_timeout=8) as ws:
            await ws.recv()                     # init
            await ws.send(json.dumps({"type": "start"}))
            recv = asyncio.create_task(recv_loop(ws))
            t0 = time.perf_counter()
            sent_sec = 0.0
            chunk = SAMPLE_RATE // 10           # 100ms，与浏览器 worklet 一致
            for seg in script["lecture"]["segments"]:
                audio = read_wav(audio_dir / f"{voice['id']}_{seg['id']}.wav")
                onset, end = speech_bounds(audio)
                n_chunks = math.ceil(audio.size / chunk)
                onset_wall = end_wall = None
                for k in range(n_chunks):
                    part = audio[k * chunk:(k + 1) * chunk]
                    if part.size < chunk:
                        part = np.pad(part, (0, chunk - part.size))
                    # 按 1.0 倍速发：睡到"这一块应该播完"的时刻
                    target = t0 + sent_sec + (k + 1) * 0.1
                    delay = target - time.perf_counter()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    pcm = np.clip(part, -1, 1)
                    await ws.send((pcm * 32767).astype(np.int16).tobytes())
                    now = time.perf_counter()
                    if onset_wall is None and (k + 1) * chunk > onset:
                        onset_wall = now
                    if end_wall is None and (k + 1) * chunk >= end:
                        end_wall = now
                # 句间必须真发 1s 静音：只 sleep 不发音频，VAD 收不到静音帧就不会收句
                sent_sec += audio.size / SAMPLE_RATE
                for k in range(10):
                    target = t0 + sent_sec + (k + 1) * 0.1
                    delay = target - time.perf_counter()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    await ws.send(np.zeros(chunk, dtype=np.int16).tobytes())
                sent_sec += 1.0
                seg_rows.append({"seg": seg["id"], "onset_wall": onset_wall, "end_wall": end_wall,
                                 "onset_sec": onset / SAMPLE_RATE, "dur": audio.size / SAMPLE_RATE})

            await ws.send(json.dumps({"type": "stop"}))
            try:
                await asyncio.wait_for(done.wait(), timeout=4)
            except asyncio.TimeoutError:
                pass
            recv.cancel()
    finally:
        status, state = api(f"/api/sessions/{code}")
        note_status, note_text = 0, ""
        try:
            with urllib.request.urlopen(BASE + f"/api/sessions/{code}/note", timeout=5) as r:
                note_status, note_text = r.status, r.read().decode()
        except Exception:
            pass
        api(f"/api/sessions/{code}?token={token}", "DELETE")

    # 逐句配首字：找该句开始之后、下句开始之前的第一个非空 partial
    first_char = []
    for i, row in enumerate(seg_rows):
        lo = row["onset_wall"]
        hi = seg_rows[i + 1]["onset_wall"] if i + 1 < len(seg_rows) else row["end_wall"] + 3
        cand = [t for t, _ in partials if t >= lo and t <= hi]
        first_char.append(round((min(cand) - lo) * 1000) if cand else None)

    # 逐句配 item：按内容相似度认领，不假设"一句一条"（VAD 仍可能把一句切成两段）
    seen = set()
    item_rows = []
    for t, it in items:
        if it.get("id") in seen:
            continue
        seen.add(it.get("id"))
        item_rows.append((t, it))

    def overlap(a: str, b: str) -> float:
        sa, sb = set(norm(a)), set(norm(b))
        if not sa or not sb:
            return 0.0
        return len(sa & sb) / len(sa | sb)

    sentence = []
    for row, seg in zip(seg_rows, script["lecture"]["segments"]):
        lo, hi = row["onset_wall"], row["end_wall"] + 2.0
        # 一句可能被 VAD 按停顿拆成多条；取这段窗口里最后一条上屏的时刻，
        # 代表"这句话的内容终于全部看到"。窗口外不会有下句的条目（句间有 1s 静音）。
        cand = [t for t, _ in item_rows if lo <= t <= hi]
        sentence.append(round((max(cand) - row["end_wall"]) * 1000) if cand else None)

    split_ratio = round(len(item_rows) / max(1, len(seg_rows)), 2)

    def pct(vals: list, p: float) -> int:
        xs = sorted(v for v in vals if isinstance(v, (int, float)))
        if not xs:
            return 0
        return int(xs[min(len(xs) - 1, int(len(xs) * p))])

    metrics = (state or {}).get("metrics") or {}
    return {
        "code": code,
        "segments": seg_rows,
        "first_char_ms": first_char,
        "sentence_ms": sentence,
        "first_char_p50": pct(first_char, 0.5),
        "first_char_p90": pct(first_char, 0.9),
        "sentence_p50": pct(sentence, 0.5),
        "sentence_p90": pct(sentence, 0.9),
        "server_latency_p50": metrics.get("latency_p50_ms"),
        "server_latency_p90": metrics.get("latency_p90_ms"),
        "server_first_char_p50": metrics.get("first_char_p50_ms"),
        "server_first_char_p90": metrics.get("first_char_p90_ms"),
        "items": len(item_rows),
        "item_events": [{"at_ms": round((t - t0) * 1000),
                         "text": it.get("text"),
                         "redacted": bool(it.get("redacted"))}
                        for t, it in item_rows],
        "items_per_sentence": split_ratio,
        "note": note_text if note_status == 200 else "",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-latency", action="store_true")
    ap.add_argument("--latency-only", action="store_true",
                    help="复用上次 CER，只重跑实时链路")
    args = ap.parse_args()

    script = json.loads(SCRIPT_JSON.read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tts(script, CACHE)
    if args.latency_only and (OUT_DIR / "预演结果.json").exists():
        cers = json.loads((OUT_DIR / "预演结果.json").read_text(encoding="utf-8"))["cer"]
        print("[CER] 复用上次结果")
    else:
        cers = eval_cer(script, CACHE)

    lat = None
    if not args.skip_latency:
        print("[实时] 走一遍真实 WebSocket 链路…")
        lat = asyncio.run(run_latency(script, CACHE))

    recall = None
    if lat and lat.get("note"):
        note = lat["note"]
        hits, miss = [], []
        for phrase in script["lecture"]["key_phrases"]:
            (hits if phrase in note else miss).append(phrase)
        recall = {"hit": len(hits), "total": len(hits) + len(miss),
                  "rate": round(len(hits) / max(1, len(hits) + len(miss)), 3),
                  "miss": miss}
    privacy = None
    if lat and lat.get("note"):
        privacy = {"name_leaked": "张三" in lat["note"],
                   "score_leaked": "五十八" in lat["note"] or "58" in lat["note"]}

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "engine": "sherpa-onnx paraformer-zh-small（离线，CPU）",
        "scope": "合成语音预演（非真人课堂）",
        "voices": len(script["voices"]),
        "segments_per_voice": len(script["lecture"]["segments"]),
        "cer": cers,
        "latency": {k: v for k, v in (lat or {}).items() if k != "note"},
        "key_recall": recall,
        "privacy": privacy,
    }
    (OUT_DIR / "预演结果.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Markdown 摘要
    lines = [
        "# 课堂听讲助手 · 预演评测结果",
        "",
        f"- 生成时间：{payload['generated_at']}",
        f"- 范围：{payload['scope']}；{payload['voices']} 个合成讲者 × {payload['segments_per_voice']} 句",
        f"- 识别：{payload['engine']}",
        "",
        "## 识别准确率（CER，字级编辑距离）",
        "",
        "| 条件 | 错字 / 总字数 | CER |",
        "| --- | --- | --- |",
    ]
    for c in cers:
        lines.append(f"| {c['condition']} | {c['wrong_chars']} / {c['chars']} | {c['cer']:.2%} |")
    if lat:
        lines += [
            "",
            "## 延迟（真实 WebSocket，100ms 一块，1.0 倍速）",
            "",
            "| 指标 | P50 | P90 |",
            "| --- | --- | --- |",
            f"| 端到端首字（句首音频发出 → 第一个字上屏） | {lat['first_char_p50']} ms | {lat['first_char_p90']} ms |",
            f"| 句末到该句内容全部上屏（含 430ms 静音收尾，可能拆成多条） | {lat['sentence_p50']} ms | {lat['sentence_p90']} ms |",
            f"| 服务端收尾判定后解码（不含静音等待） | {lat['server_latency_p50']} ms | {lat['server_latency_p90']} ms |",
            "",
            f"- 拆条：14 句共产生 {lat['items']} 条（平均 {lat['items_per_sentence']} 条/句，VAD 会在较大停顿处断句）",
        ]
    if recall:
        lines += ["", "## 关键信息完整率（课后笔记人工口径的自动化近似）", "",
                  f"- 命中 {recall['hit']}/{recall['total']}（{recall['rate']:.0%}）",
                  f"- 未命中：{'、'.join(recall['miss']) if recall['miss'] else '无'}"]
    if privacy:
        lines += ["", "## 隐私过滤", "",
                  f"- 姓名是否漏进笔记：{'是' if privacy['name_leaked'] else '否'}",
                  f"- 分数是否漏进笔记：{'是' if privacy['score_leaked'] else '否'}"]
    lines += ["", "> 这是合成语音预演，用于证明链路与指标可测；真人 5 人 × 20 分钟课堂数据仍在采集清单里。"]
    (OUT_DIR / "预演报告.md").write_text("\n".join(lines), encoding="utf-8")

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
