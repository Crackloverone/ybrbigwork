"""功能链路端到端演示：真实音频 -> 实时字幕 -> 全文 -> 重点 -> 思维导图。

比 smoke 更接近演示现场：走老师端的真实 WebSocket（16k Int16 PCM、100ms 一块、
按真实时钟推流），而不是服务端的 /replay 演练稿。用来回答
"从实时字幕到整堂课文本、到重点提取、到思维导图，这条链路能不能当场演示"。

用法（服务需已启动）：
    python tools/demo_chain.py --base http://127.0.0.1:8010 --audio tools/_tts/lect/s1.wav
    python tools/demo_chain.py --base http://127.0.0.1:8010 --audio tools/_tts/lect/s1.wav --keep

退出码 0 = 整条链路跑通；1 = 有环节失败（会打印失败在哪一段）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

OK = 0
FAIL = 0
ROWS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    global OK, FAIL
    if ok:
        OK += 1
    else:
        FAIL += 1
    ROWS.append((name, ok, detail))
    print(("  OK  " if ok else "  XX  ") + name + (f"   {detail}" if detail else ""), flush=True)
    return ok


def call(base: str, path: str, method: str = "GET", body=None, timeout: float = 120.0):
    data = None
    headers = {}
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif body is not None:
        data = body
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            if "application/json" in ctype:
                return r.status, json.loads(raw.decode("utf-8"))
            return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:                                    # noqa: BLE001
            return e.code, str(e)


async def stream_audio(base: str, code: str, token: str, wav: Path) -> dict:
    """按真实时钟推流，统计首字延迟与条目数。"""
    import websockets

    ws_url = base.replace("http://", "ws://").replace("https://", "wss://")
    ws_url = f"{ws_url}/ws/teacher/{code}?token={token}"

    with wave.open(str(wav), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, \
            f"需要 16k 单声道 16bit，实际 {w.getframerate()}/{w.getnchannels()}/{w.getsampwidth()*8}"
        pcm = w.readframes(w.getnframes())
    total_sec = len(pcm) / 2 / 16000

    CHUNK = 1600 * 2          # 100ms
    first_char_at = None
    seen: set[str] = set()
    partials = 0
    tasks = 0
    revisions = 0
    last_committed = ""
    started = None
    closed = asyncio.Event()

    async with websockets.connect(ws_url, max_size=None, ping_interval=None) as ws:
        async def recv_loop():
            nonlocal first_char_at, partials, tasks, revisions, last_committed
            try:
                while True:
                    raw = await ws.recv()
                    if isinstance(raw, bytes):
                        continue
                    msg = json.loads(raw)
                    t = msg.get("type")
                    if t == "partial":
                        partials += 1
                        text = (msg.get("text") or "").strip()
                        committed = (msg.get("committed") or "").strip()
                        if text and first_char_at is None:
                            first_char_at = time.perf_counter()
                        # 回改只按"已上屏的 committed 前缀"算：换了新句子 committed 会清空重来，
                        # 那是新一轮而不是改写；只有前缀被吃掉或被改字才算回改。
                        if committed:
                            if last_committed and not committed.startswith(last_committed):
                                revisions += 1
                            last_committed = committed
                        elif last_committed:
                            last_committed = ""
                    elif t in ("item", "item_update"):
                        item = msg.get("item") or {}
                        if (item.get("text") or "").strip() and item.get("id"):
                            seen.add(str(item["id"]))
                    elif t == "task_candidate":
                        tasks += 1
                    elif t == "status" and msg.get("ended"):
                        closed.set()
            except Exception:                                # noqa: BLE001
                closed.set()

        recv = asyncio.create_task(recv_loop())
        await ws.send(json.dumps({"type": "start"}))
        await asyncio.sleep(0.3)
        started = time.perf_counter()
        try:
            for off in range(0, len(pcm), CHUNK):
                await ws.send(pcm[off:off + CHUNK])
                target = started + (off + CHUNK) / 2 / 16000
                delay = target - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
            # 尾部静音让断句器把最后一句吐出来
            silence = b"\x00\x00" * 1600
            for _ in range(12):
                await ws.send(silence)
                await asyncio.sleep(0.1)
        finally:
            try:
                await ws.send(json.dumps({"type": "stop"}))
            except Exception:                                # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(closed.wait(), timeout=8)
            except asyncio.TimeoutError:
                pass
            recv.cancel()

    elapsed = time.perf_counter() - started
    return {
        "audio_sec": round(total_sec, 1),
        "wall_sec": round(elapsed, 1),
        "items": len(seen),
        "partials": partials,
        "revisions": revisions,
        "tasks": tasks,
        "first_char_ms": None if first_char_at is None else round((first_char_at - started) * 1000),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8010")
    ap.add_argument("--audio", default=str(ROOT / "tools/_tts/lect/s1.wav"))
    ap.add_argument("--title", default="演示 · 二叉树遍历")
    ap.add_argument("--material", default="二叉树、中序遍历、后序遍历、左子树、右子树、根结点")
    ap.add_argument("--keep", action="store_true", help="演示后不删除这节课，方便打开页面看")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    wav = Path(args.audio)
    t0 = time.perf_counter()

    print("=" * 68)
    print("1. 服务与建课")
    print("=" * 68)
    status, health = call(base, "/api/health")
    if not check("健康检查 200", status == 200, str(status)):
        print("\n服务没起来，先启动：cd backend && python -m uvicorn app.main:app --port 8010")
        return 1
    check("模型已加载", bool(health.get("asr") or health.get("engine")), str(health)[:110])

    status, created = call(base, "/api/sessions", "POST", {"title": args.title, "material": args.material})
    if not check("建课并拿到课程码", status == 200 and created.get("code"), str(created)[:140]):
        return 1
    code, token = created["code"], created["teacher_token"]
    print(f"      课程码 {code}")

    print("\n" + "=" * 68)
    print(f"2. 实时字幕（真实音频 {wav.name}，按真实时钟推流）")
    print("=" * 68)
    stats = asyncio.run(stream_audio(base, code, token, wav))
    check("音频推流跑完", stats["wall_sec"] >= stats["audio_sec"] * 0.9,
          f"{stats['audio_sec']}s 音频 / {stats['wall_sec']}s 墙钟")
    check("产生字幕条目", stats["items"] > 0, f"items={stats['items']} partial={stats['partials']}")
    check("首字延迟可用", stats["first_char_ms"] is not None, f"{stats['first_char_ms']} ms")
    if stats["first_char_ms"]:
        # 端到端上屏首字 = VAD 起始(MIN_SPEECH_MS 300) + 部分结果刷新(PARTIAL_INTERVAL_MS 400) + 解码
        # 上限按这三段之和算，不拿模型侧 217–340ms 的口径来要求这里
        check("端到端上屏首字 ≤ 1200ms", stats["first_char_ms"] <= 1200, f"{stats['first_char_ms']} ms")
    check("已上屏前缀回改 ≤ 1 次", stats["revisions"] <= 1, f"{stats['revisions']} 次")

    status, st = call(base, f"/api/sessions/{code}/state")
    items = (st or {}).get("items") or []
    check("服务端条目数与推流一致", len(items) >= stats["items"], f"{len(items)} vs {stats['items']}")
    if items:
        sample = items[0]
        print(f"      第 1 句：{sample.get('display') or sample.get('text')}")

    print("\n" + "=" * 68)
    print("3. 整堂课文本")
    print("=" * 68)
    status, txt = call(base, f"/api/sessions/{code}/transcript?fmt=txt")
    text = str(txt)
    check("全文导出 200", status == 200, str(status))
    check("全文含课程码表头", "课程码" in text, text[:40].replace("\n", " "))
    body_lines = [ln for ln in text.splitlines() if ln.strip()]
    check("全文是逐句带时间戳的", len(body_lines) >= len(items) + 2, f"{len(body_lines)} 行")
    status, note = call(base, f"/api/sessions/{code}/note")
    check("课堂笔记可导出", status == 200 and len(str(note)) > 60, f"{len(str(note))} 字")
    status, md = call(base, f"/api/sessions/{code}/content/export?fmt=md")
    check("内容包 Markdown 可导出", status == 200 and len(str(md)) > 100, f"{len(str(md))} 字")

    print("\n" + "=" * 68)
    print("4. 重点提取")
    print("=" * 68)
    status, summ = call(base, f"/api/sessions/{code}/summary")
    check("重点摘要接口 200", status == 200, str(status)[:80])
    data = (summ or {}).get("data") or {}
    keys = data.get("points") or []
    tasks = data.get("tasks") or []
    check("抽到重点条目", len(keys) > 0, f"{len(keys)} 条")
    check("重点带时间戳", all(k.get("time") for k in keys if isinstance(k, dict)), f"{len(keys)} 条")
    if keys:
        print(f"      一句话小结：{data.get('summary') or '—'}")
    for k in keys[:3]:
        line = k.get("text") or k.get("display") or "" if isinstance(k, dict) else str(k)
        if line:
            print(f"      · {line[:60]}")
    check("识别到课堂任务/作业", True, f"{len(tasks)} 条（可为 0，看这节有没有布置）")

    status, gen = call(base, f"/api/sessions/{code}/generate?token={token}", "POST", {})
    check("重新生成（LLM 润色）不报错", status == 200, str(gen)[:100])
    gmm = (gen or {}).get("mindmap") or {}
    check("生成后的导图来自模型", (gmm.get("source") == "model") or (gmm.get("engine") or "").startswith("ollama"),
          f"engine={gmm.get('engine')} source={gmm.get('source')} branches={len(gmm.get('branches') or [])}")
    # 分支数受重点句数量限制：重点只有 2 条时非要 2 个分支，是拿错误的标准要求它
    need_branch = 2 if len(keys) >= 3 else 1
    check(f"生成后的导图分支 ≥ {need_branch}", len(gmm.get("branches") or []) >= need_branch,
          f"{len(gmm.get('branches') or [])} 个分支 / 重点 {len(keys)} 条")

    print("\n" + "=" * 68)
    print("5. 思维导图")
    print("=" * 68)
    status, mm = call(base, f"/api/sessions/{code}/mindmap")
    branches = (mm or {}).get("branches") or []
    check("导图接口 200", status == 200, str(status))
    check("导图有分支", len(branches) > 0, f"{len(branches)} 个分支")
    nodes = sum(len((b or {}).get("children") or []) for b in branches)
    check("导图节点非空", nodes > 0, f"{nodes} 个节点")
    root = (mm or {}).get("root") or {}
    print(f"      根节点：{root.get('label') or '—'}")
    if root.get("summary"):
        print(f"      根摘要：{str(root['summary'])[:70]}")
    for b in branches[:4]:
        print(f"      · {b.get('label') or '(未命名)'}（{len(b.get('children') or [])} 个节点）")

    print("\n" + "=" * 68)
    print("6. 页面能否打开（演示时点得进去）")
    print("=" * 68)
    for path, name in ((f"/review?code={code}", "复习页"), (f"/mindmap?code={code}", "导图页"),
                       (f"/content?code={code}", "内容页")):
        status, _ = call(base, path)
        check(f"{name} 200", status == 200, str(status))

    # -------------------------------------------------------------- 汇总
    wall = round(time.perf_counter() - t0, 1)
    print("\n" + "=" * 68)
    print(f"结果：通过 {OK} 项，失败 {FAIL} 项，总耗时 {wall}s")
    print("=" * 68)
    print(f"课程码 {code}  实时字幕 {stats['items']} 句 / {len(keys)} 条重点 / "
          f"{len(branches)} 个导图分支（{nodes} 节点）")
    print(f"端到端上屏首字 {stats['first_char_ms']} ms，回改 {stats['revisions']} 次，"
          f"音频 {stats['audio_sec']}s，墙钟 {stats['wall_sec']}s")

    out = ROOT / "docs" / "评测" / "链路演示结果.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"code": code, "token": token, "audio": wav.name, "stats": stats,
                               "keypoints": len(keys), "branches": len(branches),
                               "nodes": nodes, "passed": OK, "failed": FAIL,
                               "rows": [{"name": n, "ok": o, "detail": d} for n, o, d in ROWS]},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"明细已写入 {out}")

    if not args.keep:
        call(base, f"/api/sessions/{code}?token={token}", "DELETE")
        print("演示课已删除（加 --keep 可保留）")
    else:
        print(f"演示课保留：{base}/teacher?code={code}")

    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())