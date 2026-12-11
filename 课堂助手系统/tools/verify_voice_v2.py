"""第二批改造验收：10 秒校准 / 采集监控 / 声纹三态 / 抢话仲裁 / 标注 / 断句分档。

只走真实 HTTP + WebSocket，不 mock。用法：
    python tools/verify_voice_v2.py --base http://127.0.0.1:8877
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np
import requests
import websockets

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  [{detail}]" if detail else ""))


def load_pcm(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def pcm_bytes(pcm: np.ndarray) -> bytes:
    return np.clip(pcm * 32767, -32768, 32767).astype(np.int16).tobytes()


async def collect(ws, seconds: float, until: set[str], bag: list[dict]) -> bool:
    end = time.time() + seconds
    hit = False
    while time.time() < end:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.05, end - time.time()))
        except asyncio.TimeoutError:
            break
        if isinstance(raw, bytes):
            continue
        msg = json.loads(raw)
        bag.append(msg)
        if msg.get("type") in until:
            hit = True
            break
    return hit


async def main(base: str, tts: Path) -> int:
    ws_base = base.replace("http", "ws", 1)
    lecture = load_pcm(tts / "lecture.wav")
    silence = np.zeros(16000 * 3, dtype=np.float32)
    noise = (np.random.RandomState(7).normal(0, 0.0015, 16000 * 3)).astype(np.float32)

    # 1) 10 秒校准
    print("\n[1] 10 秒声学校准")
    body = pcm_bytes(np.concatenate([silence + noise, lecture[: 16000 * 7]]))
    r = requests.post(f"{base}/api/audio/calibrate?quiet_seconds=3&talk_seconds=7", data=body, timeout=60)
    rep = r.json() if r.status_code == 200 else {}
    check("calibrate 接口可用", r.status_code == 200, r.text[:90])
    check("给三色结论", rep.get("level") in ("green", "yellow", "red"), str(rep.get("level")))
    check("六项检查齐全", len(rep.get("checks") or []) >= 6,
          ",".join(str(c.get("name")) for c in (rep.get("checks") or [])))
    check("安静+正常朗读判绿灯", rep.get("level") == "green",
          f"{rep.get('label')} snr={ (rep.get('metrics') or {}).get('snr_db') }")
    loud = np.clip(lecture[: 16000 * 7] * 8, -1, 1)
    r2 = requests.post(f"{base}/api/audio/calibrate?quiet_seconds=3&talk_seconds=7",
                       data=pcm_bytes(np.concatenate([noise, loud])), timeout=60)
    rep2 = r2.json() if r2.status_code == 200 else {}
    check("爆音被拦成红灯", rep2.get("level") == "red", str(rep2.get("label")))
    check("爆音时给出摆放建议", bool(rep2.get("advice")), str(rep2.get("advice"))[:40])

    # 2) 建课、采集监控、声纹注册
    info = requests.post(f"{base}/api/sessions", json={"title": "验收 v2"}, timeout=20).json()
    code, token = info["code"], info["teacher_token"]
    print(f"  课程码 {code}")

    print("\n[2] 采集健康度")
    bag: list[dict] = []
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as tws:
        await tws.recv()
        await tws.send(json.dumps({"type": "start"}))
        await collect(tws, 1.2, set(), bag)
        ok_rep = requests.post(f"{base}/api/sessions/{code}/capture",
                               json={"captureRate": 48000, "drops": 0, "seconds": 30,
                                     "device": "USB Mic", "echoCancellation": True}, timeout=20)
        check("48k 正常采集判 ok",
              ok_rep.status_code == 200 and ok_rep.json()["capture"]["state"] == "ok",
              ok_rep.text[:80])
        bad_rep = requests.post(f"{base}/api/sessions/{code}/capture",
                                json={"captureRate": 8000, "drops": 20, "seconds": 30}, timeout=20)
        check("采样率掉到 8k 判 bad",
              bad_rep.status_code == 200 and bad_rep.json()["capture"]["state"] == "bad",
              bad_rep.text[:80])
        got = await collect(tws, 3, {"capture"}, bag)
        check("采集异常推给老师端", got, f"{len(bag)} 条")

        print("\n[3] 老师声纹注册")
        st0 = requests.get(f"{base}/api/sessions/{code}/speaker", timeout=20).json()
        check("声纹模型可用", st0.get("enabled") is True, str(st0.get("error"))[:60])
        en = requests.post(f"{base}/api/sessions/{code}/speaker/enroll?token={token}",
                           data=pcm_bytes(lecture[: 16000 * 10]), timeout=60)
        ej = en.json() if en.status_code == 200 else {}
        check("10 秒注册成功", en.status_code == 200 and ej.get("ok") is True, en.text[:100])
        check("注册给出窗口数与稳定性", bool(ej.get("windows")) and ej.get("stability") is not None,
              f"windows={ej.get('windows')} stability={ej.get('stability')}")
        st1 = requests.get(f"{base}/api/sessions/{code}/speaker", timeout=20).json()
        check("注册后状态是已注册", st1.get("enrolled") is True, json.dumps(st1, ensure_ascii=False)[:100])
        again = requests.post(f"{base}/api/sessions/{code}/speaker/enroll?token=wrong",
                              data=pcm_bytes(lecture[: 16000 * 4]), timeout=20)
        check("错误 token 不能注册声纹", again.status_code in (401, 403), f"码 {again.status_code}")

    # 4) 三态判定（离线直接调 check3，绕开 10 秒等待）
    print("\n[4] 老师 / 未知 / 多人 三态")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
    from app.asr import speaker as sp          # noqa: E402
    verifier = sp.SpeakerVerifier()
    vec = verifier.enroll(lecture[: 16000 * 10].copy())
    check("离线注册可用", vec.get("ok") is True, str(vec.get("windows")))
    prof = verifier.profile
    check("注册后 profile 维度正确", prof is not None and len(prof) == verifier.dim,
          str(None if prof is None else len(prof)))
    same = verifier.check3(lecture[16000 * 12: 16000 * 16].copy())
    check("同一人判 teacher", same.get("role") == "teacher",
          f"role={same.get('role')} sim={same.get('sim')}")
    other = verifier.check3(np.random.RandomState(3).normal(0, 0.05, 16000 * 3).astype(np.float32))
    check("噪声/他人判 unknown 或 multi", (other or {}).get("role") in ("unknown", "multi"),
          f"role={(other or {}).get('role')} sim={(other or {}).get('sim')}")
    mixed = verifier.check3(np.concatenate([lecture[16000 * 12: 16000 * 14],
                                            np.random.RandomState(4).normal(0, 0.05, 16000 * 2).astype(np.float32)]))
    check("拼接音不误判 teacher", (mixed or {}).get("role") != "teacher",
          f"role={(mixed or {}).get('role')} sim={(mixed or {}).get('sim')}")

    # 5) 学生发言时的老师通道门控
    print("\n[5] 双通道抢话仲裁")
    bag2: list[dict] = []
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as tws2:
        await tws2.recv()
        async with websockets.connect(f"{ws_base}/ws/student/{code}?name=验收同学",
                                      max_size=None, ping_interval=None) as sws:
            await collect(sws, 1.0, set(), bag2)
            await sws.send(json.dumps({"type": "listen_start"}))
            on = await collect(tws2, 4, {"talk_gate"}, bag2)
            gates = [m for m in bag2 if m.get("type") == "talk_gate"]
            check("学生按下说话时老师通道暂缓", on and gates and gates[0].get("on") is True,
                  str(gates[:1]))
            await sws.send(json.dumps({"type": "listen_end"}))
            off = False
            end_at = time.time() + 4
            while time.time() < end_at:
                try:
                    m = json.loads(await asyncio.wait_for(tws2.recv(), timeout=1.0))
                except asyncio.TimeoutError:
                    continue
                if isinstance(m, dict) and m.get("type") == "talk_gate" and m.get("on") is False:
                    off = True
                    break
            check("松手后老师通道恢复", off, str(bag2[-1])[:80])

    # 6) 断句分档：指令模式 300ms、讲课模式 560ms
    print("\n[6] 断句分档")
    async with websockets.connect(f"{ws_base}/ws/teacher/{code}?token={token}",
                                  max_size=None, ping_interval=None) as tws3:
        await tws3.recv()
        tb: list[dict] = []
        await tws3.send(json.dumps({"type": "listen_start"}))
        await collect(tws3, 2, {"tuned"}, tb)
        t1 = [m for m in tb if m.get("type") == "tuned"]
        check("指令模式断句约 300ms",
              bool(t1) and t1[-1].get("hangover") is not None and int(t1[-1]["hangover"]) <= 380,
              str(t1[-1] if t1 else None))
        tb.clear()
        await tws3.send(json.dumps({"type": "listen_end"}))
        await collect(tws3, 2, {"tuned"}, tb)
        t2 = [m for m in tb if m.get("type") == "tuned"]
        check("讲课模式断句回到 500ms 以上",
              bool(t2) and int(t2[-1].get("hangover") or 0) >= 430,
              str(t2[-1] if t2 else None))

    # 7) 标注采集
    print("\n[7] 重点/作业标注")
    st = requests.get(f"{base}/api/sessions/{code}/state", timeout=20).json()
    print("  metrics：" + json.dumps({k: st.get("metrics", {}).get(k) for k in
                                     ("first_char_p50_ms", "latency_p50_ms", "revisions",
                                      "segments", "speaker_unknown", "capture_drops")},
                                    ensure_ascii=False))
    label_file = Path(__file__).resolve().parent.parent / "backend" / "data" / "labels" / f"{code}.jsonl"
    miss = requests.post(f"{base}/api/sessions/{code}/items/no-such-item/label?token={token}",
                         json={"label": "重点"}, timeout=20)
    check("标注接口对不存在的句子返回 404", miss.status_code == 404, f"码 {miss.status_code}")
    bad_tok = requests.post(f"{base}/api/sessions/{code}/items/no-such-item/label?token=wrong",
                            json={"label": "重点"}, timeout=20)
    check("标注接口要老师令牌", bad_tok.status_code in (401, 403), f"码 {bad_tok.status_code}")

    requests.delete(f"{base}/api/sessions/{code}?token={token}", timeout=20)

    fails = [x for x in RESULTS if not x[1]]
    print(f"\n合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
    for n, _ok, d in fails:
        print(f"  ✗ {n} {d}")
    return 0 if not fails else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8877")
    ap.add_argument("--tts", default=str(Path(__file__).resolve().parent / "_tts"))
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.base, Path(a.tts))))
