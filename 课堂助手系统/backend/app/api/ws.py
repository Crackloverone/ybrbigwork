"""统一认证实时课堂 WebSocket 通道：老师实时推流/指令/控场 + 学生实时三行字幕/签到/低声私密提问。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import numpy as np
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from ..config import SAMPLE_RATE
from ..core.security import user_from_token
from ..db import db_conn, jloads, new_id
from ..intelligence import capture, synthesizer, text_nlp
from ..speech.asr import ENGINE
from ..speech.pipeline import ROOMS, TeacherAudioPipeline

router = APIRouter()


def _verify_membership(class_id: str, teacher_id: str, user: dict[str, Any]) -> str | None:
    """校验课堂进入权限，返回 'teacher' 或 'student'，无权返回 None。"""
    if user["role"] == "admin" or (user["role"] == "teacher" and user["id"] == teacher_id):
        return "teacher"
    if user["role"] == "student":
        with db_conn() as conn:
            ok = conn.execute(
                "SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                (class_id, user["id"]),
            ).fetchone()
        return "student" if ok else None
    return None


def _load_recent_items(session_id: str, is_teacher: bool) -> list[dict[str, Any]]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM transcript_items WHERE session_id=? ORDER BY seq DESC LIMIT 80", (session_id,)
        ).fetchall()
    rows.reverse()
    out = []
    for r in rows:
        redacted = bool(r["redacted"])
        out.append({
            "id": r["id"], "seq": r["seq"], "t0": r["t0"], "t1": r["t1"],
            "time": text_nlp.fmt_time(r["t0"]), "speaker": r["speaker"],
            "text": "（该句涉及个人信息，已按隐私策略过滤）" if (redacted and not is_teacher) else r["text"],
            "bullet": "" if (redacted and not is_teacher) else r["bullet"],
            "kinds": jloads(r["kinds_json"], []), "importance": r["importance"],
            "conf": r["conf"], "rescore": r["rescore"], "redacted": redacted,
            "corrected": bool(r["corrected"]), "suspect": jloads(r["suspect_json"], []),
            "kb_hit": jloads(r["kb_hit_json"], {}),
        })
    return out


def _load_tasks(session_id: str, is_teacher: bool) -> list[dict[str, Any]]:
    with db_conn() as conn:
        sql = "SELECT * FROM captured_tasks WHERE session_id=? ORDER BY created_at DESC LIMIT 30" if is_teacher \
            else "SELECT * FROM captured_tasks WHERE session_id=? AND status='published' ORDER BY created_at DESC LIMIT 20"
        rows = conn.execute(sql, (session_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["targets"] = jloads(d.get("targets_json"), [])
        d["anchor_time"] = text_nlp.fmt_time(d.get("anchor_t0", 0))
        out.append(d)
    return out


@router.websocket("/ws/classroom/{code}")
async def ws_classroom(ws: WebSocket, code: str, token: str = Query("")) -> None:
    await ws.accept()
    user = user_from_token(token)
    if not user:
        await ws.send_json({"type": "error", "message": "登录状态已失效，请重新登录"})
        await ws.close(code=4401)
        return
    room = ROOMS.get(code)
    if not room:
        await ws.send_json({"type": "error", "message": "课堂不存在"})
        await ws.close(code=4404)
        return
    role = _verify_membership(room.class_id, room.teacher_id, user)
    if not role:
        await ws.send_json({"type": "error", "message": "你不属于该班级，无法进入课堂"})
        await ws.close(code=4403)
        return

    is_teacher = role == "teacher"
    if is_teacher:
        room.teacher_sockets.add(ws)
        if room.pipeline is None:
            room.pipeline = TeacherAudioPipeline(room)
    else:
        old = room.student_sockets.get(user["id"])
        if old and old is not ws:
            try:
                await old.close(code=4409)
            except Exception:
                pass
        room.student_sockets[user["id"]] = ws
        room.online_students[user["id"]] = {
            "id": user["id"], "name": user["display_name"], "hand": False, "invited": False,
        }
        # 确保后加入班级的学生也出现在考勤名单中
        with db_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO attendance_records (id, session_id, class_id, student_id, student_name, status, note, checked_at) "
                "VALUES (?, ?, ?, ?, ?, 'absent', '', NULL)",
                (new_id("at"), room.session_id, room.class_id, user["id"], user["display_name"]),
            )

    await ws.send_json({
        "type": "init",
        "role": role,
        "user": user,
        "session": {
            "id": room.session_id, "code": room.code, "title": room.title, "kind": room.kind,
            "class_id": room.class_id, "course_id": room.course_id,
            "status": room.status, "checkin_open": room.checkin_open,
            "recording": room.recording, "clock": round(room.clock, 1),
            "hotwords": room.hotwords,
        },
        "items": _load_recent_items(room.session_id, is_teacher),
        "tasks": _load_tasks(room.session_id, is_teacher),
        "attendance": room.attendance_snapshot(),
        "online_students": list(room.online_students.values()),
        "quiz": room.active_quiz,
        "announces": room.announces[-5:],
        "feedback": room.feedback_counts,
        "metrics": room.metrics_summary(),
        "asr": ENGINE.status(),
        "voiceprint": room.voice_guard.status_dict(),
    })
    await room.broadcast_all({"type": "online", "online_students": list(room.online_students.values())})

    voice_buf: list[np.ndarray] = []
    voice_mode: str = ""   # "" | "cmd" | "enroll" | "student_ask" | "student_speak"

    try:
        while True:
            msg = await ws.receive()
            if msg.get("bytes"):
                pcm = np.frombuffer(msg["bytes"], dtype=np.int16).astype(np.float32) / 32768.0
                if voice_mode:
                    voice_buf.append(pcm)
                    continue
                if is_teacher and room.pipeline and (room.live_owner is None or room.live_owner is ws):
                    room.pipeline.push(pcm)
                continue
            if not msg.get("text"):
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")

            # ---------------- 教师端指令 ----------------
            if is_teacher:
                if kind == "start":
                    room.live_owner = ws
                    if room.pipeline is None:
                        room.pipeline = TeacherAudioPipeline(room)
                    await room.pipeline.start()
                elif kind == "pause":
                    if room.live_owner is ws:
                        room.live_owner = None
                    if room.pipeline:
                        await room.pipeline.pause()
                elif kind == "stop":
                    if room.live_owner is ws:
                        room.live_owner = None
                    if room.pipeline:
                        await room.pipeline.stop()
                elif kind == "toggle_recording":
                    room.recording = bool(data.get("on", True))
                    room.persist_state()
                    await room.broadcast_all({"type": "recording", "on": room.recording})
                elif kind == "toggle_fast":
                    if room.pipeline:
                        room.pipeline.fast_mode = bool(data.get("fast", True))
                        await ws.send_json({"type": "fast_mode", "fast": room.pipeline.fast_mode})
                elif kind == "toggle_checkin":
                    room.checkin_open = bool(data.get("open", True))
                    room.persist_state()
                    await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
                elif kind == "mark_attendance":
                    sid = str(data.get("student_id") or "")
                    st = str(data.get("status") or "present")
                    if sid and st in ("present", "late", "leave", "absent"):
                        with db_conn() as conn:
                            conn.execute(
                                "UPDATE attendance_records SET status=?, checked_at=? WHERE session_id=? AND student_id=?",
                                (st, time.time() if st in ("present", "late") else None, room.session_id, sid),
                            )
                        await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
                elif kind == "announce":
                    txt = str(data.get("text") or "").strip()[:120]
                    if txt:
                        item = {"id": new_id("an"), "text": txt, "time": text_nlp.fmt_time(room.clock)}
                        room.announces.append(item)
                        await room.broadcast_all({"type": "announce", "item": item})
                elif kind == "start_quiz":
                    q = str(data.get("question") or "").strip()[:100]
                    opts = [str(o).strip()[:30] for o in (data.get("options") or []) if str(o).strip()][:4]
                    if q and len(opts) >= 2:
                        room.active_quiz = {
                            "id": new_id("qz"), "question": q, "options": opts,
                            "votes": {}, "counts": [0] * len(opts), "open": True, "correct": None,
                        }
                        await room.broadcast_all({"type": "quiz", "quiz": room.active_quiz})
                elif kind == "close_quiz":
                    if room.active_quiz:
                        room.active_quiz["open"] = False
                        corr = data.get("correct")
                        if isinstance(corr, int) and 0 <= corr < len(room.active_quiz["options"]):
                            room.active_quiz["correct"] = corr
                        await room.broadcast_all({"type": "quiz", "quiz": room.active_quiz})
                elif kind == "invite_student":
                    uid = str(data.get("student_id") or "")
                    on = bool(data.get("on", True))
                    if uid in room.online_students:
                        room.online_students[uid]["invited"] = on
                        if not on:
                            room.online_students[uid]["hand"] = False
                        await room.broadcast_all({"type": "online", "online_students": list(room.online_students.values())})
                elif kind == "voice_cmd_start":
                    voice_buf, voice_mode = [], "cmd"
                elif kind == "voice_cmd_end":
                    voice_mode = ""
                    audio = np.concatenate(voice_buf) if voice_buf else np.zeros(0, dtype=np.float32)
                    voice_buf = []
                    spoken = await asyncio.to_thread(ENGINE.decode_offline, audio) if audio.size > SAMPLE_RATE * 0.2 else ""
                    await _handle_teacher_voice_cmd(room, ws, spoken)
                elif kind == "enroll_start":
                    voice_buf, voice_mode = [], "enroll"
                elif kind == "enroll_end":
                    voice_mode = ""
                    audio = np.concatenate(voice_buf) if voice_buf else np.zeros(0, dtype=np.float32)
                    voice_buf = []
                    res = await asyncio.to_thread(room.voice_guard.enroll, audio)
                    await ws.send_json({"type": "enroll_result", "voiceprint": room.voice_guard.status_dict(), **res})
                elif kind == "refresh_voiceprint":
                    room.voice_guard.reload_from_db()
                    await room.broadcast_teachers({"type": "voiceprint", "voiceprint": room.voice_guard.status_dict()})
                elif kind == "compose_task":
                    raw = str(data.get("text") or "").strip()[:200]
                    if raw:
                        task = room.create_captured_task(raw, "", room.clock)
                        if task:
                            await room.broadcast_teachers({"type": "task_captured", "task": task})
                            if room.pipeline:
                                asyncio.create_task(room.pipeline._polish_task_async(task["id"], task["kind"], task["raw_text"], task["due_text"]))
                        else:
                            await ws.send_json({"type": "toast", "message": "未识别出作业/随堂练/点名意图，请包含动作词（如布置作业、随堂练习）"})
                elif kind == "ping":
                    await ws.send_json({"type": "pong", "clock": round(room.clock, 1)})

            # ---------------- 学生端指令 ----------------
            else:
                if kind == "checkin":
                    if not room.checkin_open:
                        await ws.send_json({"type": "toast", "message": "当前签到未开放或已结束"})
                        continue
                    with db_conn() as conn:
                        conn.execute(
                            "UPDATE attendance_records SET status='present', checked_at=? WHERE session_id=? AND student_id=?",
                            (time.time(), room.session_id, user["id"]),
                        )
                    await ws.send_json({"type": "checkin_ok", "status": "present"})
                    await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
                elif kind == "leave":
                    note = str(data.get("note") or "课堂请假")[:40]
                    with db_conn() as conn:
                        conn.execute(
                            "UPDATE attendance_records SET status='leave', note=? WHERE session_id=? AND student_id=?",
                            (note, room.session_id, user["id"]),
                        )
                    await ws.send_json({"type": "checkin_ok", "status": "leave"})
                    await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
                elif kind == "feedback":
                    fk = str(data.get("kind") or "")
                    if fk in room.feedback_counts:
                        room.feedback_counts[fk] += 1
                        await room.broadcast_all({"type": "feedback", "feedback": room.feedback_counts, "by": user["display_name"], "kind": fk})
                elif kind == "raise_hand":
                    on = bool(data.get("on", True))
                    if user["id"] in room.online_students:
                        room.online_students[user["id"]]["hand"] = on
                        await room.broadcast_all({"type": "online", "online_students": list(room.online_students.values())})
                elif kind == "vote":
                    idx = data.get("index")
                    if room.active_quiz and room.active_quiz["open"] and isinstance(idx, int) and 0 <= idx < len(room.active_quiz["options"]):
                        room.active_quiz["votes"][user["id"]] = idx
                        counts = [0] * len(room.active_quiz["options"])
                        for v in room.active_quiz["votes"].values():
                            counts[v] += 1
                        room.active_quiz["counts"] = counts
                        await room.broadcast_all({"type": "quiz", "quiz": room.active_quiz})
                elif kind == "ask_text":
                    q = str(data.get("text") or "").strip()[:160]
                    if q:
                        ans = await asyncio.to_thread(synthesizer.answer_student_question, room.session_id, room.course_id, q)
                        await ws.send_json({"type": "private_answer", "question": q, **ans})
                elif kind == "student_voice_start":
                    voice_buf = []
                    invited = (room.online_students.get(user["id"]) or {}).get("invited", False)
                    voice_mode = "student_speak" if (invited and data.get("public")) else "student_ask"
                    room.talk_gate_until = time.perf_counter() + 30.0
                elif kind == "student_voice_end":
                    mode_now = voice_mode
                    voice_mode = ""
                    room.talk_gate_until = time.perf_counter() + 0.45
                    audio = np.concatenate(voice_buf) if voice_buf else np.zeros(0, dtype=np.float32)
                    voice_buf = []
                    spoken = await asyncio.to_thread(ENGINE.decode_offline, audio) if audio.size > SAMPLE_RATE * 0.25 else ""
                    if not spoken:
                        await ws.send_json({"type": "toast", "message": "没听清，请靠近麦克风再试一次"})
                        continue
                    if mode_now == "student_speak":
                        item = room.save_item(f"{user['display_name']}：{spoken}", room.clock, room.clock + 2.0, speaker="生")
                        if item:
                            await room.broadcast_item(item)
                    else:
                        ans = await asyncio.to_thread(synthesizer.answer_student_question, room.session_id, room.course_id, spoken)
                        await ws.send_json({"type": "private_answer", "question": spoken, **ans})
                elif kind == "ping":
                    await ws.send_json({"type": "pong", "clock": round(room.clock, 1)})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if is_teacher:
            room.teacher_sockets.discard(ws)
            if room.live_owner is ws:
                room.live_owner = None
                if room.status == "live" and room.pipeline:
                    await room.pipeline.pause()
        else:
            if room.student_sockets.get(user["id"]) is ws:
                room.student_sockets.pop(user["id"], None)
                room.online_students.pop(user["id"], None)
                await room.broadcast_all({"type": "online", "online_students": list(room.online_students.values())})


async def _handle_teacher_voice_cmd(room: Any, ws: WebSocket, spoken: str) -> None:
    if not spoken:
        await ws.send_json({"type": "voice_cmd_result", "ok": False, "text": "", "message": "没听清指令，请重试"})
        return
    if any(k in spoken for k in ("重点", "标记", "划重点")):
        with db_conn() as conn:
            last = conn.execute("SELECT id, text FROM transcript_items WHERE session_id=? ORDER BY seq DESC LIMIT 1", (room.session_id,)).fetchone()
            if last:
                conn.execute("UPDATE transcript_items SET importance=3 WHERE id=?", (last["id"],))
        await ws.send_json({"type": "voice_cmd_result", "ok": True, "text": spoken, "message": "已将上一句标为最高重要度重点"})
    elif any(k in spoken for k in ("点名", "签到")):
        room.checkin_open = True
        room.persist_state()
        await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
        await ws.send_json({"type": "voice_cmd_result", "ok": True, "text": spoken, "message": "已为全班开启实时签到"})
    elif any(k in spoken for k in ("作业", "练习", "随堂")):
        task = room.create_captured_task(spoken, "", room.clock)
        if task:
            await room.broadcast_teachers({"type": "task_captured", "task": task})
            if room.pipeline:
                asyncio.create_task(room.pipeline._polish_task_async(task["id"], task["kind"], task["raw_text"], task["due_text"]))
            await ws.send_json({"type": "voice_cmd_result", "ok": True, "text": spoken, "message": "已生成待确认任务卡，请核对后发布"})
        else:
            await ws.send_json({"type": "voice_cmd_result", "ok": False, "text": spoken, "message": "已识别语音，请说清作业或练习具体内容"})
    elif "停记" in spoken or "不记录" in spoken:
        room.recording = False
        room.persist_state()
        await room.broadcast_all({"type": "recording", "on": False})
        await ws.send_json({"type": "voice_cmd_result", "ok": True, "text": spoken, "message": "已切换为不记录模式（字幕照常）"})
    elif "恢复记录" in spoken:
        room.recording = True
        room.persist_state()
        await room.broadcast_all({"type": "recording", "on": True})
        await ws.send_json({"type": "voice_cmd_result", "ok": True, "text": spoken, "message": "已恢复课堂记录"})
    else:
        await ws.send_json({"type": "voice_cmd_result", "ok": False, "text": spoken, "message": f"听到「{spoken}」；支持指令：这是重点 / 开启签到 / 布置作业… / 停止记录"})
