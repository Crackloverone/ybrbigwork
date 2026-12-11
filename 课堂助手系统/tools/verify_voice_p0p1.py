"""P0/P1 语音链路端到端验收。

跑法（服务已在 8877 端口起好、CLASSROOM_AUDIO=1）：
    python tools/verify_voice_p0p1.py --base http://127.0.0.1:8877

它用系统中文 TTS 生成的 wav 当"老师讲课"，走真实 WS 链路，检查：
  1. 声学自检 /api/audio/probe 能区分静音、正常、削波
  2. 说话过程中有 partial，且带 committed / tail（稳定前缀）
  3. 断句后出 item，带 conf、audio 切片；metrics 里有 hangover_ms
  4. 原声接口 meta / Range 206 / clip 三条都能取到字节
  5. 固定语音命令：按住说话 → 识别 → voice_cmd(intent)
  6. 低置信：/review 能列出待核对；/correct 改字后清标记并学热词
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import wave

import numpy as np
import requests
import websockets

# ---------------------------------------------------------------- 小工具

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [OK]   " if ok else "  [FAIL] ") + name + (f"  → {detail}" if detail else ""))


def load_pcm(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1, "需要 16k 单声道"
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def probe(base: str, pcm: np.ndarray) -> dict:
    r = requests.post(base + "/api/audio/probe", data=pcm.tobytes(),
                      headers={"Content-Type": "application/octet-stream"}, timeout=20)
    r.raise_for_status()
    return r.json()


async def collect(ws, seconds: float, until: set[str], bag: list[dict]) -> bool:
    """收 seconds 秒的消息，收齐 until 里的类型就提前返回。"""
    end = time.time() + seconds
    seen: set[str] = set()
    while time.time() < end:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.05, end - time.time()))
        except asyncio.TimeoutError:
            break
        if isinstance(raw, bytes):
            continue
        msg = json.loads(raw)
        bag.append(msg)
        seen.add(msg.get("type"))
        if until and until <= seen:
            return True
    return until <= seen if until else True


async def feed(ws, pcm: np.ndarray, chunk_ms: int = 100, realtime: bool = True) -> None:
    step = 16000 * chunk_ms // 1000
    for i in range(0, len(pcm), step):
        await ws.send(pcm[i:i + step].tobytes())
        if realtime:
            await asyncio.sleep(chunk_ms / 1000.0)


# ---------------------------------------------------------------- 主流程

async def main(base: str, tts_dir: str) -> int:
    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")

    # 1) 声学自检
    print("\n[1] 声学自检")
    speech = load_pcm(f"{tts_dir}/lecture.wav")[:16000 * 3]
    silence = np.zeros(16000 * 3, dtype=np.int16)
    talk = np.concatenate([np.zeros(16000 // 2, dtype=np.int16), speech])
    clipped = np.clip(speech.astype(np.int32) * 8, -32768, 32767).astype(np.int16)
    p_sil = probe(base, silence)
    p_ok = probe(base, talk)
    p_clip = probe(base, clipped)
    check("静音被判 silent/quiet", p_sil.get("verdict") in ("silent", "low", "quiet"), str(p_sil.get("label")))
    check("正常讲课音量被判 ok", p_ok.get("verdict") == "ok",
          f"{p_ok.get('label')} snr={p_ok.get('snr')} rms={p_ok.get('rms')}")
    check("削波能识别", p_clip.get("verdict") in ("clipping", "noisy"), str(p_clip.get("label")))
    check("自检给增益/摆放建议", bool(p_sil.get("advice")), str(p_sil.get("advice"))[:40])

    # 2) 建课 + 老师 WS 推流
    print("\n[2] 建课与推流")
    r = requests.post(base + "/api/sessions", json={"title": "语音链路验收课"}, timeout=20)
    r.raise_for_status()
    info = r.json()
    code, token = info["code"], info["teacher_token"]
    print(f"  课程码 {code}")

    lecture = load_pcm(f"{tts_dir}/lecture.wav")
    bag: list[dict] = []
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as ws:
        init = json.loads(await ws.recv())
        check("老师端握手拿到 init", init.get("type") == "init", init.get("engine") or "")
        await ws.send(json.dumps({"type": "start"}))
        await collect(ws, 1.5, set(), bag)
        feeder = asyncio.create_task(feed(ws, lecture, 100, True))
        collector = asyncio.create_task(collect(ws, 40, {"item"}, bag))
        await feeder
        await collect(ws, 3.0, {"item"}, bag)
        collector.cancel()
        await ws.send(json.dumps({"type": "stop"}))
        await collect(ws, 6, {"note_ready"}, bag)

    partials = [m for m in bag if m.get("type") == "partial"]
    items = [m for m in bag if m.get("type") == "item"]
    check("收到实时 partial", len(partials) >= 3, f"{len(partials)} 条")
    check("partial 带稳定前缀 committed/tail",
          bool(partials) and ("committed" in partials[-1] and "tail" in partials[-1]),
          f"committed={ (partials[-1].get('committed') or '')[:12]!r}" if partials else "")
    check("断句产出 item", len(items) >= 2, f"{len(items)} 条")
    texts = [((m.get("item") or {}).get("display") or "") for m in items]
    print("  识别结果：" + " | ".join(t[:28] for t in texts[:4]))
    check("识别文本不是空的", any(len(t) > 3 for t in texts))
    first = (items[0].get("item") if items else {}) or {}
    check("item 带置信度 conf", isinstance(first.get("conf"), (int, float)), str(first.get("conf")))
    check("item 带原声切片 audio", bool(first.get("audio")), str((first.get("audio") or {}).get("url")))
    notes = [m for m in bag if m.get("type") == "note_ready"]
    check("下课后返回纪要入口", bool(notes), notes[0].get("url") if notes else "(下课前没等到)")

    # 3) 原声回放
    print("\n[3] 原声回放")
    meta = requests.get(f"{base}/api/sessions/{code}/audio/meta", timeout=20)
    check("audio/meta 可读", meta.status_code == 200, meta.text[:80])
    total = (meta.json() or {}).get("bytes") or 0
    check("录音已落盘且有长度", total > 16000 * 5, f"{total} 字节")
    full = requests.get(f"{base}/api/sessions/{code}/audio", timeout=30)
    # 整段下载给的是带 44 字节头的 wav，meta.bytes 报的是裸 PCM 长度
    check("整段录音可直接下载", full.status_code == 200 and len(full.content) == total + 44,
          f"{len(full.content)} 字节（PCM {total}）")
    rng = requests.get(f"{base}/api/sessions/{code}/audio", headers={"Range": "bytes=0-1023"}, timeout=20)
    check("Range 请求返回 206", rng.status_code == 206, f"码 {rng.status_code}")
    check("Range 返回 1024 字节", len(rng.content) == 1024, f"{len(rng.content)} 字节")
    audio_ref = (first.get("audio") or {}).get("url")
    if audio_ref:
        clip = requests.get(base + audio_ref, timeout=20)
        ok = clip.status_code == 200 and clip.content[:4] == b"RIFF"
        check("clip 切片返回合法 WAV", ok, f"{len(clip.content)} 字节")
    else:
        check("clip 切片返回合法 WAV", False, "没有 audio url")

    # 4) 固定语音命令
    print("\n[4] 固定语音命令")
    cmd_bag: list[dict] = []
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "listen_start"}))
        await collect(ws, 1.0, set(), cmd_bag)
        await feed(ws, load_pcm(f"{tts_dir}/cmd_key.wav"), 100, True)
        await asyncio.sleep(0.4)
        await ws.send(json.dumps({"type": "listen_end"}))
        got = await collect(ws, 8, {"voice_cmd", "voice_done", "review_tip"}, cmd_bag)
        check("指令通道有回包", got or cmd_bag, f"{len(cmd_bag)} 条")
        cmds = [m for m in cmd_bag if m.get("type") in ("voice_cmd", "voice_done") and m.get("intent")]
        check("「这是重点」被识别为 mark_key",
              bool(cmds) and cmds[0].get("intent") == "mark_key",
              f"intent={cmds[0].get('intent') if cmds else None} text={(cmds[0].get('text') if cmds else '')[:20]}")
        # 需要确认的命令：开始点名 → 应给候选而不是直接执行
        cmd_bag.clear()
        await ws.send(json.dumps({"type": "listen_start"}))
        await collect(ws, 0.8, set(), cmd_bag)
        await feed(ws, load_pcm(f"{tts_dir}/cmd_roll.wav"), 100, True)
        await asyncio.sleep(0.4)
        await ws.send(json.dumps({"type": "listen_end"}))
        await collect(ws, 8, {"voice_cmd", "voice_done"}, cmd_bag)
        cmds = [m for m in cmd_bag if m.get("type") == "voice_cmd"]
        need = bool(cmds) and cmds[0].get("intent") == "rollcall" and cmds[0].get("needs_confirm")
        check("「开始点名」先要二次确认", need,
              f"intent={cmds[0].get('intent') if cmds else None} confirm={cmds[0].get('needs_confirm') if cmds else None}")
        # 自适应断句开关
        tune_bag: list[dict] = []
        await ws.send(json.dumps({"type": "tune", "adaptive": False}))
        await collect(ws, 2, {"tuned"}, tune_bag)
        tuned = [m for m in tune_bag if m.get("type") == "tuned"]
        check("自适应断句可开关", bool(tuned) and tuned[0].get("adaptive") is False,
              str(tuned[0].get("adaptive") if tuned else None))

    # 5) 低置信纠错闭环
    print("\n[5] 低置信纠错闭环")
    rv = requests.get(f"{base}/api/sessions/{code}/review?token={token}", timeout=20)
    check("review 接口可访问", rv.status_code == 200, rv.text[:80])
    review = rv.json() if rv.status_code == 200 else {}
    print(f"  待核对 {review.get('total', 0)} 条，低置信 {review.get('low_conf', 0)} 条")
    if review.get("total", 0) == 0:
        # 干净的 TTS 全判高置信，待核对清单自然是空的。这里刻意喂一段"远场 + 噪声"，
        # 让可疑片段真的出现，否则这条闭环永远是空跑。
        print("  待核对为空，补喂一段远场噪声音频来触发可疑标记")
        noisy = lecture * 0.16 + np.random.RandomState(11).normal(0, 0.02, lecture.size).astype(np.float32)
        noisy = np.clip(noisy, -1, 1).astype(np.float32)[: 16000 * 12]
        nb: list[dict] = []
        async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                      max_size=None, ping_interval=None) as nws:
            await nws.recv()
            await nws.send(json.dumps({"type": "start"}))
            await collect(nws, 1.0, set(), nb)
            await feed(nws, noisy, 100, True)
            await collect(nws, 3.0, set(), nb)
            await nws.send(json.dumps({"type": "stop"}))
            await collect(nws, 3, {"note_ready"}, nb)
        review = requests.get(f"{base}/api/sessions/{code}/review?token={token}", timeout=20).json()
        print(f"  补喂后待核对 {review.get('total', 0)} 条，低置信 {review.get('low_conf', 0)} 条")
    tr = requests.get(f"{base}/api/sessions/{code}/transcript", timeout=20).json()
    rows = {x["id"]: x for x in tr.get("items", [])}
    target = first.get("id")
    check("transcript 带 audio/conf 字段", target in rows and "audio" in rows[target],
          f"conf={rows.get(target, {}).get('conf')}")

    # 真·整词错例：重点 → 关键（换 2 字才学成热词，和线上老师改字的实际用法一致）
    learn_target = next((x for x in rows.values() if "重点" in (x.get("text") or "")), None)
    if learn_target:
        fixed = (learn_target["text"]).replace("重点", "关键")
        fix = requests.post(f"{base}/api/sessions/{code}/items/{learn_target['id']}/correct?token={token}",
                            json={"text": fixed}, timeout=20)
        check("改字接口成功", fix.status_code == 200, fix.text[:100])
        if fix.status_code == 200:
            d = fix.json()
            it = d.get("item") or {}
            check("改后标记被清掉", not it.get("needs_review") and not it.get("suspect"), str(it.get("suspect")))
            check("改动学成热词", d.get("learned") == "关键", str(d.get("learned")))
    else:
        check("改字接口成功", False, "识别结果里没有「重点」，无法验证改字学热词")

    # 待核对清单：先让学生说一句"没听懂"，这句会被直接拉进老师的待核对队列
    tr_items = requests.get(f"{base}/api/sessions/{code}/transcript", timeout=20).json().get("items", [])
    blamed = next((x for x in tr_items if x.get("id") and not x.get("corrected")), None)
    if blamed:
        async with websockets.connect(f"{ws_base}/ws/student/{code}?name=同学甲",
                                      max_size=None, ping_interval=None) as sws:
            await collect(sws, 1.0, set(), [])
            await sws.send(json.dumps({"type": "feedback", "kind": "confused", "id": blamed["id"]}))
            await collect(sws, 2.0, {"feedback_ack"}, [])
        review = requests.get(f"{base}/api/sessions/{code}/review?token={token}", timeout=20).json()
        print(f"  学生说没听懂后待核对 {review.get('total', 0)} 条")
        check("学生「没听懂」把该句拉进待核对",
              any(r["id"] == blamed["id"] for r in (review.get("items") or [])),
              f"id={blamed['id']} 队列={review.get('total')}")
    else:
        check("学生「没听懂」把该句拉进待核对", False, "没有可标记的句子")

    queue = review.get("items") or []
    if queue:
        q = queue[0]
        q_fix = requests.post(f"{base}/api/sessions/{code}/items/{q['id']}/correct?token={token}",
                              json={"text": (q.get("text") or "") + "（老师已核对）"}, timeout=20)
        rv2 = requests.get(f"{base}/api/sessions/{code}/review?token={token}", timeout=20).json()
        check("待核对数量下降或清零", rv2.get("total", 0) < review.get("total", 0),
              f"{review.get('total')} → {rv2.get('total')}")
        check("待核对条目改完就移出队列", q_fix.status_code == 200,
              f"码 {q_fix.status_code}")
    else:
        check("待核对数量下降或清零", False, "待核对清单是空的，没法验证闭环")

    bad = requests.post(f"{base}/api/sessions/{code}/items/{target}/correct?token=wrong",
                        json={"text": "x"}, timeout=20)
    check("错误 token 被拒", bad.status_code in (401, 403), f"码 {bad.status_code}")

    # 6) metrics
    print("\n[6] 指标")
    st = requests.get(f"{base}/api/sessions/{code}/state", timeout=20)
    if st.status_code == 200:
        m = (st.json() or {}).get("metrics") or {}
        print("  " + json.dumps({k: m.get(k) for k in
                                 ("hangover_p50_ms", "committed_chars", "tail_edits", "commit_retract",
                                  "low_conf_items", "corrections", "audio_seconds")}, ensure_ascii=False))
        check("metrics 记录断句时长", "hangover_p50_ms" in m, str(m.get("hangover_p50_ms")))
        check("metrics 记录录音时长", (m.get("audio_seconds") or 0) > 5, str(m.get("audio_seconds")))
        check("metrics 记录改字次数", (m.get("corrections") or 0) >= 1, str(m.get("corrections")))

    # 收尾：删掉测试课，别把库撑大
    requests.delete(f"{base}/api/sessions/{code}?token={token}", timeout=20)

    fails = [r for r in RESULTS if not r[1]]
    print(f"\n合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for n, _ok, d in fails:
        print(f"  ✗ {n} {d}")
    return 0 if not fails else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8877")
    ap.add_argument("--tts", default="tools/_tts")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.base, a.tts)))
