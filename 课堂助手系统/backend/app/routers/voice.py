"""语音链路：声学校准、采集健康度、声纹注册、原声回放、纠错、语音命令。

负责：许展骏
路由由 main.py 拆出，路径与行为保持不变。
"""
from __future__ import annotations

from fastapi import (APIRouter, Body, HTTPException, Query, Request, WebSocket,
                     WebSocketDisconnect)
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from typing import Any

from .. import deps
from ..deps import *                                     # noqa: F401,F403
from ..deps import (_apply_voice_cmd, _attach_homework_assignment, _bearer,  # noqa: F401
                    _class_for, _course_for, _ensure_recorder, _finalize_attendance,
                    _generate_after_class, _refuse_student, _teacher, _user, new_code)

router = APIRouter()


@router.post("/api/audio/calibrate")
async def audio_calibrate(request: Request, quiet_seconds: float = Query(PROBE_SECONDS_QUIET),
                          talk_seconds: float = Query(PROBE_SECONDS_TALK),
                          ec: int | None = Query(None)) -> dict[str, Any]:
    """10 秒校准：body = 安静段 PCM ‖ 朗读段 PCM（都是 16k 单声道 Int16）。

    安静段测本底噪声，朗读段测音量/削波/啸叫，合起来给绿黄红三态。
    不需要登录、不落盘、不识别——老师敢在上课前点。
    """
    body = await request.body()
    q_bytes = int(max(0.0, min(10.0, quiet_seconds)) * SAMPLE_RATE * 2)
    q_bytes += q_bytes % 2
    if len(body) < q_bytes + 3200:
        raise HTTPException(400, "音频太短：请先安静 3 秒，再朗读一句话")
    quiet = np.frombuffer(body[:q_bytes], dtype=np.int16).astype(np.float32) / 32768.0
    talk = np.frombuffer(body[q_bytes:][: int(talk_seconds * SAMPLE_RATE * 2) // 2 * 2],
                         dtype=np.int16).astype(np.float32) / 32768.0
    report = audio_health.calibrate(quiet, talk, ec=None if ec is None else bool(ec))
    report["bytes"] = len(body)
    return report


@router.post("/api/audio/probe")
async def audio_probe(request: Request, seconds: float = Query(PROBE_SECONDS)) -> dict[str, Any]:
    """声学自检：浏览器发 3 秒 16k 单声道 PCM，回一份"能不能上课"的报告。

    不需要登录：上课前在登录页/工作台都可能用它；也不落盘、不识别，纯信号处理。
    """
    body = await request.body()
    if len(body) < 3200:
        raise HTTPException(400, "音频太短，请靠近麦克风说一句话再试")
    cap = int(SAMPLE_RATE * 2 * max(1.0, min(10.0, seconds + 2)))
    body = body[:cap]
    pcm = np.frombuffer(body[: len(body) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    report = audio_health.analyze(pcm)
    report["bytes"] = len(body)
    return report


@router.post("/api/sessions/{code}/speaker/enroll")
async def speaker_enroll(code: str, request: Request, token: str = Query("")) -> dict[str, Any]:
    """课前注册老师声纹：body 是 10 秒 16k 单声道 Int16 PCM，不落盘。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if deps.VERIFIER is None:
        raise HTTPException(400, deps.SPEAKER_ERROR or "声纹模型不可用")
    body = await request.body()
    if len(body) < SAMPLE_RATE * 2 * 3:
        raise HTTPException(400, "录音太短：请按住读满 10 秒")
    pcm = np.frombuffer(body[: len(body) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    pcm = pcm[: SAMPLE_RATE * 12]
    got = await asyncio.to_thread(deps.VERIFIER.enroll, pcm)
    if not got.get("ok"):
        raise HTTPException(400, got.get("error") or "注册失败")
    session.teacher_profile = [round(float(x), 5) for x in (deps.VERIFIER.profile if deps.VERIFIER.profile is not None else [])]
    session.touch()
    # 正在上课的这条通道也要立刻用上新声纹
    session.speaker_role = "teacher"
    return {"ok": True, "seconds": round(pcm.size / SAMPLE_RATE, 1),
            "windows": got.get("windows"), "stability": got.get("stability"),
            "advice": got.get("advice")}


@router.get("/api/sessions/{code}/speaker")
async def speaker_status(code: str) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return {"enabled": deps.VERIFIER is not None, "error": deps.SPEAKER_ERROR,
            "enrolled": bool(session.teacher_profile),
            "role": session.speaker_role or "unknown",
            "unknown": session.metrics.get("speaker_unknown", 0),
            "multi": session.metrics.get("speaker_multi", 0),
            "checked": session.metrics.get("voice_checked", 0)}


@router.post("/api/sessions/{code}/capture")
async def capture_report(code: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """浏览器上报采集健康度：采样率、丢帧率、设备、三个开关。

    采集出的问题（换设备、采样率掉到 44.1k、丢块）比模型多，必须让老师看得见。
    """
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    rate = int(payload.get("captureRate") or 0)
    drops = int(payload.get("drops") or 0)
    seconds = float(payload.get("seconds") or 0)
    drop_rate = round(drops / max(1.0, seconds / 0.1), 4)   # 100ms 一块
    state = "ok"
    if rate and rate < 16000:
        state = "bad"
    elif drop_rate > 0.02:
        state = "bad"
    elif drop_rate > 0.005 or (rate and rate not in (44100, 48000)):
        state = "warn"
    session.capture = {
        "captureRate": rate, "drops": drops, "seconds": seconds,
        "drop_rate": drop_rate, "device": str(payload.get("device") or "")[:60],
        "echoCancellation": bool(payload.get("echoCancellation")),
        "noiseSuppression": bool(payload.get("noiseSuppression")),
        "autoGainControl": bool(payload.get("autoGainControl")),
        "state": state, "at": time.time(),
    }
    session.metrics["capture_drops"] = drops
    await session.broadcast_teachers({"type": "capture", "capture": session.capture})
    return {"ok": True, "capture": session.capture}


@router.post("/api/sessions/{code}/items/{item_id}/label")
async def label_item(code: str, item_id: str, payload: dict[str, Any] = Body(...),
                     token: str = Query("")) -> dict[str, Any]:
    """老师给一句标"这是重点 / 这是作业 / 这是闲话"，落成标注文件做误差分析。

    课上点一下不算负担，但攒下来就是一份真实的课堂标注集。
    """
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    item = session.find_item(item_id)
    if not item:
        raise HTTPException(404, "这句话不存在")
    label = str(payload.get("label") or "").strip()[:20]
    if not label:
        raise HTTPException(400, "label 不能为空")
    row = {
        "code": code, "item": item_id, "label": label,
        "pred_kinds": item.get("kinds") or [], "pred_importance": item.get("importance", 0),
        "conf": item.get("conf"), "text": item.get("text") or "",
        "t0": item.get("t0"), "t1": item.get("t1"), "at": time.time(),
    }
    path = DATA_DIR / "labels"
    path.mkdir(parents=True, exist_ok=True)
    with (path / f"{code}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    item["label"] = label
    item["labeled_at"] = row["at"]
    session.touch()
    return {"ok": True, "label": label, "file": f"labels/{code}.jsonl"}


@router.get("/api/sessions/{code}/audio/meta")
async def session_audio_meta(code: str) -> dict[str, Any]:
    if code not in SESSIONS:
        raise HTTPException(404, "课堂不存在")
    rec = getattr(SESSIONS[code], "audio_rec", None)
    meta = rec.meta() if rec is not None else audio_store.meta_for(code)
    meta["exists"] = bool(meta.get("bytes"))
    return meta


@router.get("/api/sessions/{code}/audio")
async def session_audio(code: str, request: Request):
    """整节课原声：支持 Range，浏览器可以拖动进度条。"""
    if code not in SESSIONS:
        raise HTTPException(404, "课堂不存在")
    total_data = audio_store.data_len(code)
    if total_data <= 0:
        raise HTTPException(404, "这节课没有录音")
    total = total_data + 44
    rng = request.headers.get("range") or ""
    if rng.startswith("bytes="):
        try:
            spec = rng.split("=", 1)[1].split(",")[0]
            a_s, _, b_s = spec.partition("-")
            start = int(a_s) if a_s else 0
            end = int(b_s) if b_s else total - 1
        except ValueError:
            start, end = 0, total - 1
        start = max(0, min(start, total - 1))
        end = max(start, min(end, total - 1))
        if start < 44:
            head = audio_store.wav_header(total_data)[start:min(44, end + 1)]
            body_start = max(0, start - 44)
            body_len = (end - start + 1) - len(head)
            body = audio_store.read_slice_bytes(audio_store.pcm_path(code), body_start, body_len)
            content = head + body
        else:
            content = audio_store.read_slice_bytes(
                audio_store.pcm_path(code), start - 44, end - start + 1)
        return Response(content=content, status_code=206, media_type="audio/wav", headers={
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(len(content)),
            "Cache-Control": "no-store",
        })
    return StreamingResponse(audio_store.streaming_wav(code), media_type="audio/wav", headers={
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    })


@router.get("/api/sessions/{code}/audio/clip")
async def session_audio_clip(code: str, t: float = Query(0.0), dur: float = Query(6.0)):
    """点一句听原声：只切这一小段，几十到几百 KB，秒开。"""
    if code not in SESSIONS:
        raise HTTPException(404, "课堂不存在")
    dur = max(0.8, min(20.0, dur))
    data = audio_store.read_slice(audio_store.pcm_path(code), max(0.0, t), dur)
    if not data:
        raise HTTPException(404, "这段没有录音")
    return Response(content=data, media_type="audio/wav",
                    headers={"Cache-Control": "max-age=600"})


@router.post("/api/sessions/{code}/items/{item_id}/correct")
async def correct_item_rest(code: str, item_id: str, token: str = Query(""),
                            payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """下课后在内容页改字：和上课时老师改字走同一套"学成热词"逻辑。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    new_text = str(payload.get("text") or "").strip()
    if not new_text:
        raise HTTPException(400, "内容不能为空")
    item, learned = session.correct_item(item_id, new_text)
    if not item:
        raise HTTPException(400, "这句话没有变化，或条目不存在")
    item["conf"] = 0.99
    item["low_conf"] = False
    item["suspect"] = []
    item["needs_review"] = False
    item["corrected"] = True
    session.touch()
    await session.broadcast_item(item, update=True, reason="correct")
    return {"ok": True, "item": item, "learned": learned}


@router.get("/api/sessions/{code}/item/{item_id}")
async def session_item(code: str, item_id: str) -> dict[str, Any]:
    """回放定位：任务卡只带锚点 id，学生按需取回那一句，不把整节课塞进卡片。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    item = session.find_item(item_id)
    if not item:
        raise HTTPException(404, "这一句已经不在课堂里了")
    return session.public_item(item)
