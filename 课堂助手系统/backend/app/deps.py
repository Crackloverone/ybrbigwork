"""共享状态与公共依赖：路由模块从这里取课堂表、引擎、声纹和权限校验。

只在 main.py 的 lifespan 里赋值，路由里一律 deps.X 访问，避免 import 到旧值。
"""
from __future__ import annotations

import asyncio
import html as html_lib
import json
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any

import numpy as np
from fastapi import (Body, FastAPI, HTTPException, Query, Request,
                     WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import (accounts, ai_content, api_llm, asr, audio_health, audio_store,
               classwork, knowledge, persistence, platform_features as features,
               translate, voice_cmd)
from .asr.speaker import SpeakerVerifier, load_verifier
from .asr import streaming as asr_stream
from .config import (AUDIO_ENABLED, DATA_DIR, OLLAMA_ENABLED, OLLAMA_MODEL, PROBE_SECONDS,
                     PROBE_SECONDS_QUIET, PROBE_SECONDS_TALK,
                     SAMPLE_RATE, SESSION_MAX_MEMBERS, SESSION_MAX_ONLINE, SPEAKER_ENABLED,
                     TALK_GATE_TAIL_MS, TRANSLATE_ENABLED, TRANSLATE_MODEL, WEB_DIR)
from .courseware import (extract_hotwords, merge_hotwords, pages_text,
                         parse_courseware)
from .pipeline import TeacherChannel, build_item, handle_command
from .ratelimit import client_ip, guard
from .store import Session


# ------------------------------------------------------------------ 共享状态
SESSIONS: dict[str, Session] = {}
ENGINE: Any = None
ENGINE_ERROR: str = ""
VERIFIER: Any = None
SPEAKER_ERROR: str = ""
VOICE_PENDING: dict[str, dict[str, Any]] = {}

AUTOSAVE_INTERVAL = 2.0


async def _autosave() -> None:
    """每两秒把有改动的课堂写进 SQLite：字幕链路不等磁盘，进程被杀也最多丢两秒。

    先在事件循环里 encode 成字符串（拍快照），再交给线程写盘：
    跨线程只传不可变字符串，不会和正在追加条目的协程抢同一个 list。
    """
    while True:
        await asyncio.sleep(AUTOSAVE_INTERVAL)
        for session in list(SESSIONS.values()):
            if not session.dirty:
                continue
            try:
                row = persistence.encode(session)
            except Exception as exc:                  # noqa: BLE001
                print(f"[落盘] 课堂 {session.code} 快照失败：{exc}")
                continue
            session.dirty = False
            try:
                await asyncio.to_thread(persistence.write, row)
            except Exception as exc:                  # noqa: BLE001
                session.dirty = True
                print(f"[落盘] 课堂 {session.code} 保存失败：{exc}")

def new_code() -> str:
    while True:
        code = f"{secrets.randbelow(9000) + 1000}"
        if code not in SESSIONS:
            return code

def _bearer(request: Request) -> str:
    raw = request.headers.get("authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return (request.query_params.get("token") or "").strip()

def _user(request: Request) -> dict[str, Any]:
    user = accounts.user_from_token(_bearer(request))
    if not user:
        raise HTTPException(401, "请先登录")
    return user

def _teacher(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "teacher":
        raise HTTPException(403, "只有教师可以执行这个操作")
    return user

def _class_for(user: dict[str, Any], class_id: str) -> dict[str, Any]:
    detail = accounts.get_class(class_id, user["id"], user["role"])
    if not detail:
        raise HTTPException(404, "班级不存在或你没有访问权限")
    return detail

def _course_for(user: dict[str, Any], course_id: str) -> dict[str, Any]:
    course = accounts.get_course(course_id, user["id"], user["role"])
    if not course:
        raise HTTPException(404, "课程不存在或你没有访问权限")
    return course

def _finalize_attendance(session: Session) -> None:
    """下课时把点名结果落库：已签到的算到课，未签到的记缺勤。"""
    roll = session.rollcall
    if not roll:
        return
    statuses = dict(roll.get("status") or {})
    for name in roll.get("targets") or []:
        if name in statuses:
            continue
        statuses[name] = "present" if name in (roll.get("checked") or {}) else "absent"
    for name, status in statuses.items():
        member = next((m for m in session.members.values() if m.get("name") == name), {})
        if not member.get("student_id"):
            continue
        try:
            features.mark_attendance(session.code, member["student_id"], name, status,
                                     (roll.get("notes") or {}).get(name, ""),
                                     session.owner_id or "")
        except Exception as exc:                      # noqa: BLE001
            print(f"[考勤] {session.code} 落库失败：{exc}")

def _attach_homework_assignment(session: Session, hw: dict[str, Any]) -> dict[str, Any]:
    """作业发布时同步生成可提交的平台任务；老课堂（无班级）保持原来的纯卡片。"""
    if not session.class_id or hw.get("assignment_id"):
        return hw
    try:
        got = features.assignment_from_homework(session, hw, session.owner_id or "")
        hw["assignment_id"] = got.get("id") or ""
    except Exception as exc:                          # noqa: BLE001
        print(f"[作业] {session.code} 生成平台任务失败：{exc}")
    return hw

async def _generate_after_class(session: Session) -> None:
    """下课后台生成重点摘要/导图；失败也不影响 closing 纪要。"""
    try:
        await asyncio.to_thread(ai_content.generate_all, session, session.course_id, True)
        await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                     "mindmap": session.ai_mindmap})
    except Exception as exc:                          # noqa: BLE001
        print(f"[AI内容] 课次 {session.code} 生成失败：{exc}")

def _ensure_recorder(session: Session) -> Any:
    """一节课一个录音器：已经在录就复用，关过就重开一个新文件。"""
    rec = getattr(session, "audio_rec", None)
    if rec is None or getattr(rec, "_closed", False):
        rec = audio_store.AudioRecorder(session.code)
        session.audio_rec = rec
    return rec

async def _apply_voice_cmd(session: Session, channel: TeacherChannel, ws: WebSocket,
                           result: dict[str, Any]) -> dict[str, Any]:
    """执行一条教师语音命令。副作用动作由调用方先确认，这里只管落地。"""
    intent = result.get("intent") or ""
    text = result.get("text") or ""
    label = result.get("label") or ""
    base = {"type": "voice_done", "intent": intent, "label": label, "text": text}

    if intent in ("record_stop", "record_start"):
        on = intent == "record_start"
        payload = session.set_recording(on)
        await session.broadcast_all({**payload, "by": "老师"})
        return {**base, "ok": True, "message": "已停止记录（字幕照常）" if not on else "已恢复记录"}

    if intent == "replay_last":
        last = session.last_meaningful()
        if not last:
            return {**base, "ok": False, "message": "还没讲到可以回看的内容"}
        await ws.send_json({"type": "replay", "item": last})
        return {**base, "ok": True, "message": f"已回看 {last['time']} 那一句"}

    if intent == "explain":
        last = session.last_meaningful()
        if not last:
            return {**base, "ok": False, "message": "还没有可以解释的句子"}
        ans = knowledge.answer_question(last.get("text") or "", session.items, session.glossary)
        await ws.send_json({"type": "answer", "text": ans["text"], "anchor": last["id"]})
        return {**base, "ok": True, "message": "已用本节课内容解释"}

    if intent == "mark_key":
        last = session.last_meaningful()
        if not last:
            return {**base, "ok": False, "message": "还没有可以标记的句子"}
        last["importance"] = 3
        last["teacher_marked"] = True
        last["kinds"] = sorted(set((last.get("kinds") or []) + ["emphasis"]))
        session.touch()
        await session.broadcast_item(last, update=True, reason="mark")
        return {**base, "ok": True, "message": f"已标为重点：{last.get('bullet') or last.get('text')}"}

    if intent == "homework":
        body = voice_cmd.homework_text(text)
        if not body:
            return {**base, "ok": False, "message": "没听清作业内容，再说一次或在工作台补录"}
        task = classwork.create_candidate(session, body, kind="homework", source="voice")
        if task:
            await session.broadcast_teachers({"type": "task_candidate", "task": task})
            asyncio.create_task(classwork.refine(session, task["id"]))
        return {**base, "ok": bool(task), "message": "作业候选已生成，点「发布」才发给学生"}

    if intent == "rollcall":
        roll = session.start_rollcall()
        await session.broadcast_all({"type": "rollcall", "rollcall": session.rollcall_view()})
        await session.broadcast_all(session.roster_payload())
        await session.broadcast_teachers({"type": "rollcall", "rollcall": roll})
        return {**base, "ok": True, "message": f"已发起点名，共 {len(roll.get('targets') or [])} 人"}

    if intent in ("next_slide", "prev_slide"):
        pages = session.courseware or []
        if not pages:
            return {**base, "ok": False, "message": "这节课还没导入课件"}
        cur = int((session.slide or {}).get("index") or 1)
        step = 1 if intent == "next_slide" else -1
        idx = max(1, min(len(pages), cur + step))
        page = pages[idx - 1]
        slide = session.set_slide(page.get("title") or f"第 {idx} 页",
                                 page.get("points") or [], idx)
        await session.broadcast_all({"type": "slide", "slide": slide})
        return {**base, "ok": True, "message": f"已翻到第 {idx} 页"}

    if intent == "font_bigger":
        await session.broadcast_all({"type": "ui", "action": "font_up", "by": "老师"})
        return {**base, "ok": True, "message": "学生端字幕已放大一档"}

    if intent == "start_class":
        if session.live_owner is not None and session.live_owner is not ws:
            return {**base, "ok": False, "message": "另一个窗口正在推流"}
        session.live_owner = ws
        _ensure_recorder(session)
        if channel.task is None or channel.task.done():
            await channel.start()
        return {**base, "ok": True, "message": "已开始上课"}

    if intent == "end_class":
        if session.live_owner is ws:
            session.live_owner = None
        await channel.stop()
        if session.class_id:
            _finalize_attendance(session)
            accounts.end_course_session(session.code)
            asyncio.create_task(_generate_after_class(session))
        return {**base, "ok": True, "message": "已下课，正在生成纪要与导图"}

    return {**base, "ok": False, "message": "这条命令还没接上动作"}

async def _refuse_student(ws: WebSocket, close_code: int, kind: str, message: str) -> None:
    """先握手再拒：浏览器只有先连上，才收得到关闭码和原因，不会只看到一个 1006。"""
    try:
        await ws.send_json({"type": "join_error", "code": kind, "message": message})
    except Exception:
        pass
    await ws.close(code=close_code)
