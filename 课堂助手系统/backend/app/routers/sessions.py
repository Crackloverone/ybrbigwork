"""课堂会话：建课、状态、字幕条目、签到、课件、回放、全文。

负责：陈子轩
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


@router.post("/api/sessions/{code}/attendance")
async def session_attendance(code: str, token: str = Query(""),
                             payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    name = str(payload.get("name") or "").strip()[:12]
    status = str(payload.get("status") or "present")
    view = session.mark_attendance(name, status, str(payload.get("note") or ""))
    if not view:
        raise HTTPException(400, "这位同学不在本次点名名单里")
    student = next((m for m in session.members.values() if m.get("name") == name), {})
    if student.get("student_id"):
        features.mark_attendance(code, student.get("student_id") or "",
                                 name, status, str(payload.get("note") or ""),
                                 session.owner_id or "")
    await session.broadcast_all({"type": "rollcall", "rollcall": view})
    return {"ok": True, "rollcall": view}


@router.post("/api/sessions/{code}/leave")
async def session_leave(code: str, request: Request,
                       payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """学生请假：只允许本班成员，按登录名标记为请假，不广播给其他学生。"""
    user = _user(request)
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以请假")
    member = next((m for m in session.members.values()
                   if m.get("student_id") == user["id"]), None)
    name = (member or {}).get("name") or user["display_name"][:12]
    view = session.mark_attendance(name, "leave", str((payload or {}).get("note") or ""))
    if not view:
        raise HTTPException(400, "你不在本次点名名单里")
    features.mark_attendance(code, user["id"], name, "leave",
                             str((payload or {}).get("note") or ""), user["id"])
    await session.broadcast_teachers({"type": "rollcall", "rollcall": view})
    return {"ok": True, "rollcall": view}


@router.post("/api/sessions/{code}/join-ticket")
async def session_join_ticket(code: str, request: Request) -> dict[str, Any]:
    """学生从班级进入课次时换一张短票；课程码页面仍然兼容老的直接加入。"""
    user = _user(request)
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以领取进课票")
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if not session.class_id:
        return {"ticket": "", "name": user["display_name"], "legacy": True}
    detail = _class_for(user, session.class_id)
    member = next((m for m in detail["members"] if m["id"] == user["id"]), None)
    if not member:
        raise HTTPException(403, "你不在这个班级里")
    name = (member.get("display_name") or member.get("username") or "").strip()[:12]
    # 与课堂里实际使用的名字对齐（重名时课堂会在名字后加后缀）
    actual = next((n for n, m in session.members.items() if m.get("student_id") == user["id"]), name)
    ticket = accounts.issue_join_ticket(code, user["id"], actual)
    return {"ticket": ticket, "name": actual, "class_id": session.class_id,
            "course_id": session.course_id}


@router.get("/api/sessions/{code}/review")
async def review_queue(code: str, token: str = Query("")) -> dict[str, Any]:
    """待核对清单：低置信句 + 有可疑片段的句，老师过一遍就能把错字清掉。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    rows = [it for it in session.items if it.get("needs_review") and not it.get("corrected")]
    rows.sort(key=lambda x: (x.get("conf") or 1.0))
    return {
        "type": "review",
        "total": len(rows),
        "low_conf": sum(1 for it in session.items if it.get("low_conf")),
        "corrected": session.metrics.get("corrections", 0),
        "items": rows[:60],
    }


@router.get("/api/sessions")
async def list_sessions(token: str = Query("")) -> dict[str, Any]:
    """课堂库：本机上过的所有课。带任意一位老师令牌时才返回各课的令牌，避免学生拿到控制权。"""
    reveal = bool(token) and any(s.teacher_token == token for s in SESSIONS.values())
    rows = []
    for s in sorted(SESSIONS.values(), key=lambda x: -x.updated_at):
        row = {
            "code": s.code,
            "title": s.title,
            "status": s.status,
            "clock": round(s.clock, 1),
            "created_at": s.created_at,
            "updated_at": s.updated_at,
            "items": len(s.items),
            "keypoints": sum(1 for i in s.items if i.get("importance", 0) >= 2),
            "terms": len(s.glossary),
            "members": len(s.members),
            "courseware": len(s.courseware or []),
            "hotwords": len(s.hotwords),
            "token": s.teacher_token if reveal else None,
        }
        rows.append(row)
    return {"sessions": rows, "total": len(rows), "reveal": reveal}


@router.delete("/api/sessions/{code}")
async def delete_session(code: str, token: str = Query("")) -> dict[str, Any]:
    """从课程库删掉一节课（连同库里的记录）。只认这节课自己的教师令牌。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    SESSIONS.pop(code, None)
    persistence.delete(code)
    audio_store.delete(code)
    return {"ok": True, "code": code}


@router.post("/api/sessions/{code}/courseware")
async def import_courseware(code: str, request: Request,
                            name: str = Query("课件.pptx"),
                            token: str = Query("")) -> dict[str, Any]:
    """导入一份课件：解析成"每页标题 + 要点"，顺手生成热词。

    原文件不落盘，只留每页的文字摘要：一个班的课件通常几十兆，
    存进库既没必要也会把快照撑大。
    """
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    raw = await request.body()
    if not raw:
        raise HTTPException(400, "没有收到文件内容")
    try:
        pages = parse_courseware(name, raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.courseware = pages
    learned = extract_hotwords(pages_text(pages))
    before = len(session.hotwords)
    session.hotwords = merge_hotwords(session.hotwords, learned)
    session.touch()
    await session.broadcast_all({"type": "hotwords", "hotwords": session.hotwords})
    return {
        "ok": True,
        "name": name,
        "page_count": len(pages),
        "pages": [{"index": p["index"], "title": p["title"], "points": p["points"]} for p in pages],
        "hotwords": session.hotwords,
        "hotwords_added": len(session.hotwords) - before,
    }


@router.get("/api/sessions/{code}/courseware")
async def get_courseware(code: str) -> dict[str, Any]:
    """已经导入的课件页；老师端刷新后靠它恢复页列表。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return {
        "pages": [{"index": p["index"], "title": p["title"], "points": p["points"]}
                  for p in (session.courseware or [])],
        "count": len(session.courseware or []),
    }


@router.get("/api/sessions/{code}/tail")
async def session_tail(code: str, seconds: float = 60) -> dict[str, Any]:
    """最近 N 秒的字幕（学生"回看刚才那句"用，不依赖 WebSocket 重连）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.tail_payload(seconds)


@router.get("/api/sessions/{code}/calendar")
async def session_calendar(code: str, week: str = Query(""), token: str = Query("")) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    include_pending = bool(token and token == session.teacher_token)
    return session.calendar_payload(week=week, include_pending=include_pending)


@router.get("/api/sessions/{code}/access")
async def session_access(code: str, request: Request) -> dict[str, Any]:
    """教师从工作台打开历史课时，换取本课教师令牌（只给这节课的创建者）。"""
    user = _user(request)
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.owner_id and session.owner_id != user["id"]:
        raise HTTPException(403, "只有这节课的创建者可以操作")
    if user["role"] not in {"teacher", "admin"}:
        raise HTTPException(403, "只有教师可以操作")
    return {"token": session.teacher_token}


@router.post("/api/sessions")
async def create_session(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    title = (payload.get("title") or "未命名课堂").strip()[:40]
    material = payload.get("material") or ""
    code = new_code()
    session = Session(code=code, title=title, teacher_token=secrets.token_urlsafe(12))
    session.hotwords = extract_hotwords(material)
    SESSIONS[code] = session
    # 建课立刻落盘：哪怕刚建完就断电，课程码也还在，不会出现"码发出去却查无此课"
    try:
        await asyncio.to_thread(persistence.save, session)
        session.dirty = False
    except Exception as exc:                          # noqa: BLE001
        print(f"[落盘] 建课保存失败：{exc}")
    return {
        "code": code,
        "title": session.title,
        "teacher_token": session.teacher_token,
        "teacher_url": f"/teacher?code={code}&token={session.teacher_token}",
        "student_url": f"/student?code={code}",
        "hotwords": session.hotwords,
    }


@router.get("/api/sessions/{code}")
async def get_session(code: str, request: Request) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        # 4 位码可枚举：查不到就记一笔，超了直接 429，别让脚本把 9000 个码跑一遍
        if not guard.lookup_ok(client_ip(request)):
            raise HTTPException(429, "查课程码太频繁，请稍后再试")
        raise HTTPException(404, "课堂不存在")
    return session.snapshot()


@router.get("/api/sessions/{code}/attendance.csv")
async def attendance_csv(code: str) -> PlainTextResponse:
    """出勤表直接给 Excel 用，带 BOM 防止中文乱码。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    rows = session.attendance_rows()
    lines = ["姓名,签到时间,点名状态,发言次数,提问次数,首次进入"]
    for r in rows:
        state = "已到" if r["checked"] else ("未到" if session.rollcall and r["name"] in (session.rollcall.get("targets") or []) else "未点名")
        lines.append(f"{r['name']},{r['check_time'] or '-'},{state},{r['spoken']},{r['asked']},{r['join']}")
    return PlainTextResponse("\ufeff" + "\n".join(lines), media_type="text/csv; charset=utf-8")


@router.get("/api/sessions/{code}/state")
async def get_state(code: str) -> dict[str, Any]:
    """页面冷启动时的兜底：即使 WebSocket 还没连上，也能先把已有内容铺满。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return {
        "snapshot": session.snapshot(),
        "metrics": session.metrics_summary(),
        "items": [session.public_item(it) for it in session.items],
        "glossary": session.glossary,
        "todos": session.todos,
        "questions": session.questions,
        "hotwords": session.hotwords,
        "classworks": session.classworks[-5:],
        "rollcall": session.rollcall_view(),
        "lang": session.lang,
        "closing": session.ensure_closing(),
        "courseware": [{"index": p["index"], "title": p["title"], "points": p["points"]}
                       for p in (session.courseware or [])],
    }


@router.post("/api/sessions/{code}/replay")
async def replay(code: str, token: str = Query("")) -> dict[str, Any]:
    """用内置课稿演练整条链路（不含麦克风，正式演示请说话）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")

    data = json.loads((DATA_DIR / "demo_lecture.json").read_text(encoding="utf-8"))

    async def run() -> None:
        session.status = "rehearsal"
        await session.broadcast_all({"type": "status", "live": True, "rehearsal": True})
        t = 0.0
        for seg in data["segments"]:
            await asyncio.sleep(0.9)
            item = build_item(session, seg["text"], t, t + seg.get("dur", 4), "师")
            t += seg.get("dur", 4)
            session.clock = t
            if item:
                session.bind_item(item)
                await session.broadcast_item(item)
                for term in item.get("new_terms") or []:
                    await session.broadcast_all({"type": "term", "term": term})
                digest = session.push_digest(force=True)
                if digest:
                    await session.broadcast_all(digest)
                if item["importance"] >= 2 or item["redacted"]:
                    await session.broadcast_all({"type": "clock", "clock": round(t, 1)})
        session.status = "ended"
        session.ensure_closing()
        if session.class_id:
            _finalize_attendance(session)
            accounts.end_course_session(code)
            asyncio.create_task(_generate_after_class(session))
        await session.broadcast_all({"type": "status", "live": False, "clock": t})
        if session.closing:
            await session.broadcast_all({"type": "closing", "closing": session.closing})

    asyncio.create_task(run())
    return {"ok": True, "segments": len(data["segments"])}
