"""课堂听讲助手 · 后端入口（FastAPI + WebSocket 双通道）。"""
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

SESSIONS: dict[str, Session] = {}
ENGINE: Any = None
ENGINE_ERROR: str = ""
VERIFIER: Any = None
SPEAKER_ERROR: str = ""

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ENGINE, ENGINE_ERROR, VERIFIER, SPEAKER_ERROR
    accounts.bootstrap_admin()
    for session in persistence.load_all():
        SESSIONS[session.code] = session
    if SESSIONS:
        print(f"[落盘] 已恢复 {len(SESSIONS)} 节历史课堂")
    ENGINE, ENGINE_ERROR = asr.load_engine()
    if ENGINE:
        print(f"[ASR] 已加载 {ENGINE.name}（{ENGINE.load_ms} ms）")
    else:
        print(f"[ASR] 未就绪，进入演练模式：{ENGINE_ERROR}")
    stream_info = asr_stream.warmup()
    if stream_info.get("streaming"):
        print(f"[流式] {stream_info.get('model')}")
    else:
        print(f"[流式] {stream_info.get('reason')}")
    removed = audio_store.cleanup()
    if removed:
        print(f"[录音] 清理过期音频 {removed} 个")
    if SPEAKER_ENABLED:
        VERIFIER, SPEAKER_ERROR = load_verifier()
        print(f"[声纹] {'已就绪' if VERIFIER else '未启用：' + SPEAKER_ERROR}")
    saver = asyncio.create_task(_autosave())
    yield
    saver.cancel()
    for session in list(SESSIONS.values()):
        if not session.dirty:
            continue
        try:
            row = persistence.encode(session)
            await asyncio.to_thread(persistence.write, row)
        except Exception:                             # noqa: BLE001
            pass


app = FastAPI(title="课堂听讲助手", lifespan=lifespan)


# ------------------------------------------------------------------ 页面
@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "login.html"))


@app.get("/login")
async def login_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "login.html"))


@app.get("/portal")
async def portal_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "portal.html"))


@app.get("/gallery")
async def gallery_page() -> FileResponse:
    """液态玻璃设计系统的组件样例页：只用于定稿风格，不接业务数据。"""
    return FileResponse(str(WEB_DIR / "gallery.html"))


@app.get("/content")
async def content_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "content.html"))


@app.get("/teacher")
async def teacher_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "teacher.html"))


@app.get("/student")
async def student_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "student.html"))


@app.get("/mindmap")
async def mindmap_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "mindmap.html"))


@app.get("/review")
async def review_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "review.html"))


app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")


# ------------------------------------------------------------------ 账号与班级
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


@app.post("/api/auth/register")
async def auth_register(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return accounts.register(str(payload.get("username") or ""),
                                 str(payload.get("password") or ""),
                                 str(payload.get("role") or "student"),
                                 str(payload.get("display_name") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/auth/login")
async def auth_login(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    got = accounts.login(str(payload.get("username") or ""), str(payload.get("password") or ""))
    if not got:
        raise HTTPException(401, "用户名或密码不对")
    return got


@app.get("/api/auth/me")
async def auth_me(request: Request) -> dict[str, Any]:
    return {"user": _user(request)}


@app.post("/api/auth/logout")
async def auth_logout(request: Request) -> dict[str, Any]:
    accounts.logout(_bearer(request))
    return {"ok": True}


@app.post("/api/auth/password")
async def auth_password(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    try:
        accounts.change_password(user["id"], str(payload.get("old") or ""),
                                 str(payload.get("new") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.get("/api/classes")
async def classes_list(request: Request) -> dict[str, Any]:
    user = _user(request)
    return {"classes": accounts.list_classes(user["id"], user["role"])}


@app.post("/api/classes")
async def classes_create(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    try:
        return accounts.create_class(
            user["id"], str(payload.get("name") or ""),
            str(payload.get("term") or ""),
            str(payload.get("join_mode") or "open"),
            str(payload.get("description") or ""),
            payload.get("invite_expires_at"),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/classes/join")
async def classes_join(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以加入班级")
    try:
        got = accounts.join_class(user["id"], str(payload.get("invite_code") or ""))
        if got.get("pending"):
            return got
        features.notify([got["teacher_id"]], "join", "有新同学加入班级",
                        f"{user['display_name']} 加入了 {got['name']}", f"/portal?class={got['id']}")
        features.audit(user["id"], "join_class", got["id"], got["name"])
        return got
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/classes/{class_id}/join-mode")
async def class_join_mode(class_id: str, request: Request,
                          payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        accounts.update_class(class_id, user["id"],
                              str(payload.get("join_mode") or ""),
                              str(payload.get("description") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "class_settings", class_id, str(payload.get("join_mode") or ""))
    return {"ok": True}


@app.post("/api/classes/{class_id}/invite")
async def class_invite(class_id: str, request: Request,
                       payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        got = accounts.rotate_invite(class_id, user["id"],
                                     int((payload or {}).get("expires_days") or 0))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "rotate_invite", class_id, got["invite_code"])
    return got


@app.post("/api/classes/{class_id}/requests/{request_id}")
async def class_decide_request(class_id: str, request_id: str, request: Request,
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        got = accounts.decide_join_request(class_id, request_id, user["id"],
                                           bool(payload.get("approve")))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "decide_join", class_id, f"{request_id} {got['status']}")
    if got["status"] == "approved":
        features.notify([got["student_id"]], "join", "班级申请已通过",
                        "老师已经通过你的加入申请，可以进班看课表了", f"/portal?class={class_id}")
    return got


@app.delete("/api/classes/{class_id}/members/{student_id}")
async def class_remove_member(class_id: str, student_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        accounts.remove_member(class_id, student_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "remove_member", class_id, student_id)
    return {"ok": True}


@app.post("/api/classes/{class_id}/leave")
async def class_leave(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以退班")
    _class_for(user, class_id)
    accounts.leave_class(class_id, user["id"])
    features.audit(user["id"], "leave_class", class_id, "")
    return {"ok": True}


@app.post("/api/classes/{class_id}/archive")
async def class_archive(class_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        accounts.archive_class(class_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "archive_class", class_id, "")
    return {"ok": True}


@app.get("/api/classes/{class_id}")
async def class_detail(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    return _class_for(user, class_id)


@app.post("/api/classes/{class_id}/courses")
async def course_create(class_id: str, request: Request,
                        payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        return accounts.create_course(class_id, user["id"], str(payload.get("name") or ""),
                                      payload.get("schedule") or [])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/classes/{class_id}/dashboard")
async def class_dashboard(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    detail = _class_for(user, class_id)
    data = accounts.dashboard("class", class_id)
    data["class"] = detail
    if user["role"] in {"teacher", "admin"}:
        data["students"] = features.class_student_stats(class_id)
        data["recent_attendance"] = features.attendance_recent(class_id)
    data["plans"] = features.list_plans(class_id, limit=30)
    return data


@app.get("/api/courses/{course_id}")
async def course_detail(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    course = _course_for(user, course_id)
    course["sessions"] = accounts.course_sessions(course_id)
    return course


@app.delete("/api/courses/{course_id}/knowledge/{doc_id}")
async def knowledge_delete(course_id: str, doc_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _course_for(user, course_id)
    try:
        accounts.delete_knowledge(course_id, doc_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.post("/api/courses/{course_id}/knowledge/{doc_id}/reindex")
async def knowledge_reindex(course_id: str, doc_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _course_for(user, course_id)
    try:
        return accounts.reindex_knowledge(course_id, doc_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/courses/{course_id}/dashboard")
async def course_dashboard(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    _course_for(user, course_id)
    data = accounts.dashboard("course", course_id)
    if user["role"] in {"teacher", "admin"}:
        course = accounts.get_course(course_id, user["id"], user["role"])
        if course:
            data["students"] = features.class_student_stats(course["class_id"])
    return data


# ------------------------------------------------ 作业 / 随堂测 / 考试
@app.get("/api/classes/{class_id}/assignments")
async def assignments_list(class_id: str, request: Request,
                           course_id: str = Query("")) -> dict[str, Any]:
    user = _user(request)
    _class_for(user, class_id)
    return {"assignments": features.list_assignments(user["id"], user["role"], class_id, course_id)}


@app.post("/api/classes/{class_id}/assignments")
async def assignment_create(class_id: str, request: Request,
                            payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    detail = _class_for(user, class_id)
    if detail["teacher_id"] != user["id"]:
        raise HTTPException(403, "只有班级创建者可以发布任务")
    kind = str(payload.get("kind") or "homework")
    if kind not in features.ASSIGNMENT_KIND:
        raise HTTPException(400, "任务类型不正确")
    course_id = str(payload.get("course_id") or "")
    if course_id:
        course = accounts.get_course(course_id, user["id"], user["role"])
        if not course or course["class_id"] != class_id:
            raise HTTPException(400, "课程不属于这个班级")
    try:
        got = features.create_assignment(
            class_id, course_id, str(payload.get("session_code") or ""), kind,
            str(payload.get("title") or ""), str(payload.get("content") or ""),
            payload.get("due_at"), user["id"], payload.get("questions") or [],
            bool(payload.get("allow_late")), str(payload.get("status") or "published"),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return got


@app.get("/api/assignments/{assignment_id}")
async def assignment_detail(assignment_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    got = features.get_assignment(assignment_id, user["id"], user["role"])
    if not got:
        raise HTTPException(404, "任务不存在或没有权限")
    return got


@app.post("/api/assignments/{assignment_id}/submit")
async def assignment_submit(assignment_id: str, request: Request,
                            payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以提交")
    try:
        return features.submit_assignment(
            assignment_id, user["id"], payload.get("answers") or {},
            str(payload.get("content") or ""), str(payload.get("attachment_name") or ""),
            str(payload.get("attachment_path") or ""),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/assignments/{assignment_id}/submissions")
async def assignment_submissions(assignment_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    try:
        return {"items": features.list_submissions(assignment_id, user["id"])}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/assignments/{assignment_id}/grade")
async def assignment_grade(assignment_id: str, request: Request,
                           payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    try:
        return features.grade_submission(assignment_id, str(payload.get("student_id") or ""),
                                         user["id"], float(payload.get("score") or 0),
                                         str(payload.get("feedback") or ""))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/assignments/{assignment_id}/submissions.csv")
async def assignment_submissions_csv(assignment_id: str, request: Request) -> PlainTextResponse:
    user = _teacher(request)
    try:
        body = features.assignment_csv(assignment_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return PlainTextResponse("\ufeff" + body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename={assignment_id}.csv"})


@app.get("/api/classes/{class_id}/students")
async def class_students(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] not in {"teacher", "admin"}:
        raise HTTPException(403, "只有教师可以查看学生数据")
    _class_for(user, class_id)
    return {"students": features.class_student_stats(class_id),
            "recent_attendance": features.attendance_recent(class_id)}


# ------------------------------------------------ 课表 / 排课
@app.get("/api/classes/{class_id}/plans")
async def plans_list(class_id: str, request: Request,
                     course_id: str = Query("")) -> dict[str, Any]:
    user = _user(request)
    _class_for(user, class_id)
    return {"plans": features.list_plans(class_id, course_id)}


@app.post("/api/classes/{class_id}/plans")
async def plan_create(class_id: str, request: Request,
                      payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    detail = _class_for(user, class_id)
    if detail["teacher_id"] != user["id"]:
        raise HTTPException(403, "只有班级创建者可以排课")
    course_id = str(payload.get("course_id") or "")
    try:
        got = features.create_plan(class_id, course_id, str(payload.get("title") or ""),
                                   payload.get("scheduled_at"),
                                   int(payload.get("duration_min") or 45),
                                   str(payload.get("room") or ""), user["id"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    features.notify(features.class_member_ids(class_id), "schedule", "课程表更新",
                    f"{got['title']} · {features.due_label(got.get('scheduled_at'))}", f"/portal?class={class_id}")
    return got


@app.delete("/api/plans/{plan_id}")
async def plan_delete(plan_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    try:
        features.delete_plan(plan_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.get("/api/notifications")
async def notifications_list(request: Request, limit: int = Query(50)) -> dict[str, Any]:
    user = _user(request)
    return features.list_notifications(user["id"], limit)


@app.post("/api/notifications/read")
async def notifications_read(request: Request,
                             payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    user = _user(request)
    ids = (payload or {}).get("ids")
    features.mark_notifications(user["id"], [str(i) for i in ids] if isinstance(ids, list) else None)
    return {"ok": True}


@app.get("/api/courses/{course_id}/knowledge")
async def knowledge_list(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    _course_for(user, course_id)
    return {"docs": accounts.list_knowledge(course_id)}


@app.post("/api/courses/{course_id}/knowledge")
async def knowledge_upload(course_id: str, request: Request,
                           name: str = Query("知识库.txt")) -> dict[str, Any]:
    user = _teacher(request)
    _course_for(user, course_id)
    raw = await request.body()
    if not raw:
        raise HTTPException(400, "没有收到文件内容")
    title = name.strip()[:80] or "知识库"
    try:
        if (name or "").lower().endswith((".txt", ".md")):
            content = raw.decode("utf-8", "replace")
        else:
            pages = parse_courseware(name, raw)
            content = pages_text(pages)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    try:
        return accounts.add_knowledge(course_id, title, content, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/courses/{course_id}/sessions")
async def course_start_session(course_id: str, request: Request,
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """老师选课程后开一节课；签到可选，课次同时写进课程档案。"""
    user = _teacher(request)
    course = _course_for(user, course_id)
    class_id = course["class_id"]
    detail = _class_for(user, class_id)
    kind = "exam" if str(payload.get("kind") or "") == "exam" else "lecture"
    title = (str(payload.get("title") or "").strip()[:40]
             or f"{course['name']} · {'考试' if kind == 'exam' else '上课'}")
    code = new_code()
    session = Session(code=code, title=title, teacher_token=secrets.token_urlsafe(12))
    session.class_id = class_id
    session.class_name = detail["name"]
    session.course_id = course_id
    session.course_name = course["name"]
    session.session_type = kind
    session.owner_id = user["id"]
    # 班级花名册先放进课堂（离线状态），老师一开签到就能点到全班，而不是只点已进页面的人
    for m in detail["members"]:
        name = (m.get("display_name") or m.get("username") or "").strip()[:12]
        if not name:
            continue
        if name in session.members:
            name = (name + "·" + (m.get("username") or "")[-2:])[:12]
        session.members[name] = {
            "name": name, "online": False, "hand": False, "invited": False,
            "joined": time.time(), "spoken": 0, "asked": 0,
            "student_id": m.get("id"), "username": m.get("username"),
        }
    session.attendance_open = bool(payload.get("checkin"))
    if session.attendance_open and session.members:
        session.start_rollcall(targets=list(session.members), open_attendance=True)
    SESSIONS[code] = session
    accounts.create_course_session(course_id, kind, title, code)
    plan_id = str(payload.get("plan_id") or "")
    if plan_id:
        try:
            features.attach_plan_session(plan_id, code)
        except Exception:
            pass
    try:
        await asyncio.to_thread(persistence.save, session)
        session.dirty = False
    except Exception as exc:                          # noqa: BLE001
        print(f"[落盘] 建课保存失败：{exc}")
    features.notify(features.class_member_ids(class_id), "class_start",
                    f"{'考试' if kind == 'exam' else '上课'}开始：{title}",
                    f"进入课堂签到：课程码 {code}", f"/portal?class={class_id}")
    await session.broadcast_all({"type": "status", "live": False, "paused": False})
    return {
        "code": code, "title": title, "teacher_token": session.teacher_token,
        "teacher_url": f"/teacher?code={code}&token={session.teacher_token}",
        "class_id": class_id, "course_id": course_id,
        "attendance_open": session.attendance_open,
        "rollcall": session.rollcall_view(),
    }


@app.post("/api/sessions/{code}/attendance")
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


@app.post("/api/sessions/{code}/leave")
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


@app.post("/api/sessions/{code}/join-ticket")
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


@app.get("/api/admin/overview")
async def admin_overview(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    with accounts.connect() as conn:
        users = conn.execute("SELECT role, COUNT(*) AS n FROM users GROUP BY role").fetchall()
        classes = conn.execute("SELECT COUNT(*) FROM classes").fetchone()[0]
        courses = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
        docs = conn.execute("SELECT COUNT(*) FROM knowledge_docs").fetchone()[0]
    return {"users": {r["role"]: r["n"] for r in users},
            "classes": classes, "courses": courses,
            "knowledge_docs": docs, "sessions": len(SESSIONS),
            "active_sessions": sum(1 for s in SESSIONS.values() if s.status == "live")}


@app.get("/api/admin/users")
async def admin_users(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    with accounts.connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    return {"users": [accounts._public_user(r) | {"created_at": r["created_at"]} for r in rows]}


@app.get("/api/admin/classes")
async def admin_classes(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    return {"classes": accounts.list_classes(user["id"], "admin")}


@app.post("/api/admin/users")
async def admin_create_user(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以操作")
    try:
        return features.admin_create_user(
            user["id"], str(payload.get("username") or ""), str(payload.get("password") or ""),
            str(payload.get("role") or "student"), str(payload.get("display_name") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/admin/users/{user_id}")
async def admin_update_user(user_id: str, request: Request,
                            payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以操作")
    try:
        return features.admin_update_user(
            user["id"], user_id, str(payload.get("status") or ""),
            str(payload.get("role") or ""), str(payload.get("display_name") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/admin/audit")
async def admin_audit(request: Request, limit: int = Query(100)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    return {"items": features.audit_rows(limit)}


@app.get("/api/admin/backup")
async def admin_backup(request: Request) -> FileResponse:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以备份")
    features.audit(user["id"], "backup", str(accounts.DB_PATH), "")
    return FileResponse(str(accounts.DB_PATH), media_type="application/octet-stream",
                        filename=f"classroom-backup-{time.strftime('%Y%m%d-%H%M')}.db")


# ------------------------------------------------------------------ API
@app.get("/api/health")
async def health() -> dict[str, Any]:
    online = asr_stream.online_factory()
    return {
        "ok": True,
        "engine": ENGINE.name if ENGINE else None,
        "engine_error": ENGINE_ERROR,
        "streaming": {
            "ready": online.available,
            "model": online.name,
            "kind": online.kind,
            "error": online.error,
            "fallback": "离线前缀解码 + 稳定前缀提交",
        },
        "speaker": VERIFIER is not None,
        "speaker_error": SPEAKER_ERROR,
        "sessions": len(SESSIONS),
        "store": persistence.stats(),
        "audio": {"enabled": AUDIO_ENABLED, "dir": str(audio_store.AUDIO_DIR)},
        "polish": {"enabled": OLLAMA_ENABLED, "model": OLLAMA_MODEL if OLLAMA_ENABLED else "local"},
        "translate": {"enabled": TRANSLATE_ENABLED, "model": TRANSLATE_MODEL if TRANSLATE_ENABLED else "off",
                      "langs": ["en", "ja"]},
        "llm": api_llm.status(),
    }


@app.post("/api/audio/calibrate")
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


@app.post("/api/audio/probe")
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


@app.post("/api/sessions/{code}/speaker/enroll")
async def speaker_enroll(code: str, request: Request, token: str = Query("")) -> dict[str, Any]:
    """课前注册老师声纹：body 是 10 秒 16k 单声道 Int16 PCM，不落盘。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if VERIFIER is None:
        raise HTTPException(400, SPEAKER_ERROR or "声纹模型不可用")
    body = await request.body()
    if len(body) < SAMPLE_RATE * 2 * 3:
        raise HTTPException(400, "录音太短：请按住读满 10 秒")
    pcm = np.frombuffer(body[: len(body) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    pcm = pcm[: SAMPLE_RATE * 12]
    got = await asyncio.to_thread(VERIFIER.enroll, pcm)
    if not got.get("ok"):
        raise HTTPException(400, got.get("error") or "注册失败")
    session.teacher_profile = [round(float(x), 5) for x in (VERIFIER.profile if VERIFIER.profile is not None else [])]
    session.touch()
    # 正在上课的这条通道也要立刻用上新声纹
    session.speaker_role = "teacher"
    return {"ok": True, "seconds": round(pcm.size / SAMPLE_RATE, 1),
            "windows": got.get("windows"), "stability": got.get("stability"),
            "advice": got.get("advice")}


@app.get("/api/sessions/{code}/speaker")
async def speaker_status(code: str) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return {"enabled": VERIFIER is not None, "error": SPEAKER_ERROR,
            "enrolled": bool(session.teacher_profile),
            "role": session.speaker_role or "unknown",
            "unknown": session.metrics.get("speaker_unknown", 0),
            "multi": session.metrics.get("speaker_multi", 0),
            "checked": session.metrics.get("voice_checked", 0)}


@app.post("/api/sessions/{code}/capture")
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


@app.post("/api/sessions/{code}/items/{item_id}/label")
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


@app.get("/api/sessions/{code}/audio/meta")
async def session_audio_meta(code: str) -> dict[str, Any]:
    if code not in SESSIONS:
        raise HTTPException(404, "课堂不存在")
    rec = getattr(SESSIONS[code], "audio_rec", None)
    meta = rec.meta() if rec is not None else audio_store.meta_for(code)
    meta["exists"] = bool(meta.get("bytes"))
    return meta


@app.get("/api/sessions/{code}/audio")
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


@app.get("/api/sessions/{code}/audio/clip")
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


@app.post("/api/sessions/{code}/items/{item_id}/correct")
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


@app.get("/api/sessions/{code}/review")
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


@app.get("/api/sessions")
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


@app.delete("/api/sessions/{code}")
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


@app.post("/api/sessions/{code}/courseware")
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


@app.get("/api/sessions/{code}/courseware")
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


@app.get("/api/sessions/{code}/tail")
async def session_tail(code: str, seconds: float = 60) -> dict[str, Any]:
    """最近 N 秒的字幕（学生"回看刚才那句"用，不依赖 WebSocket 重连）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.tail_payload(seconds)


@app.get("/api/sessions/{code}/item/{item_id}")
async def session_item(code: str, item_id: str) -> dict[str, Any]:
    """回放定位：任务卡只带锚点 id，学生按需取回那一句，不把整节课塞进卡片。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    item = session.find_item(item_id)
    if not item:
        raise HTTPException(404, "这一句已经不在课堂里了")
    return session.public_item(item)


@app.get("/api/sessions/{code}/calendar")
async def session_calendar(code: str, week: str = Query(""), token: str = Query("")) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    include_pending = bool(token and token == session.teacher_token)
    return session.calendar_payload(week=week, include_pending=include_pending)


@app.get("/api/sessions/{code}/access")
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


@app.get("/api/sessions/{code}/summary")
async def session_summary(code: str) -> dict[str, Any]:
    """课后重点摘要：知识库匹配 + 模型润色；模型还没跑完时先给规则兜底。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if not session.ai_summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
    data = dict(session.ai_summary or {})
    data["ready"] = bool(session.ai_summary)
    return {"type": "summary", "code": code, "title": session.title,
            "status": session.status, "data": data}


@app.get("/api/sessions/{code}/mindmap")
async def session_mindmap(code: str, ai: int = 0) -> dict[str, Any]:
    """当前课堂的思维导图：默认规则版；ai=1 返回课后模型版（没有就用规则版兜底）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if ai:
        if not session.ai_mindmap:
            ai_content.generate_mindmap(session, session.course_id, allow_model=False)
        data = dict(session.ai_mindmap or {})
        data["ready"] = bool(session.ai_mindmap)
        data["type"] = "mindmap"
        data["code"] = code
        data["title"] = session.title
        data["stats"] = {"branches": len(data.get("branches") or []),
                         "points": sum(len(b.get("children") or []) for b in data.get("branches") or [])}
        return data
    return session.mindmap_payload()


@app.post("/api/sessions/{code}/generate")
async def session_generate(code: str, token: str = Query(""),
                           payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """老师手动重跑课后摘要/导图；知识库优先，模型不可用自动退回规则版。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    allow_model = True if payload is None else bool(payload.get("model", True))
    result = await asyncio.to_thread(ai_content.generate_all, session,
                                     session.course_id, allow_model)
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, **result}


@app.post("/api/sessions/{code}/summary/edit")
async def session_summary_edit(code: str, token: str = Query(""),
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """教师修正摘要和要点；模型只是助手，最终文字老师说了算。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if not session.ai_summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
    data = dict(session.ai_summary or {})
    summary = str(payload.get("summary") or data.get("summary") or "").strip()[:800]
    points = []
    for p in (payload.get("points") or data.get("points") or [])[:12]:
        if isinstance(p, dict):
            text = str(p.get("text") or "").strip()[:120]
            if text:
                points.append({"text": text, "time": p.get("time") or "", "id": p.get("id")})
        elif str(p).strip():
            points.append({"text": str(p).strip()[:120], "time": "", "id": None})
    data.update({"summary": summary, "points": points, "source": "teacher",
                 "engine": "manual", "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    session.ai_summary = data
    session.touch()
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, "summary": data}


@app.post("/api/sessions/{code}/mindmap/edit")
async def session_mindmap_edit(code: str, token: str = Query(""),
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if not session.ai_mindmap:
        ai_content.generate_mindmap(session, session.course_id, allow_model=False)
    data = dict(session.ai_mindmap or {})
    if isinstance(payload.get("root"), dict):
        root_label = str(payload["root"].get("label") or "").strip()[:30]
        root_summary = str(payload["root"].get("summary") or "").strip()[:160]
        data["root"] = {"label": root_label or (data.get("root") or {}).get("label", session.title),
                        "summary": root_summary}
    elif str(payload.get("root") or "").strip():
        data["root"] = {"label": str(payload["root"]).strip()[:30],
                        "summary": (data.get("root") or {}).get("summary", "")}
    branches = []
    for b in (payload.get("branches") or data.get("branches") or [])[:8]:
        if not isinstance(b, dict):
            continue
        label = str(b.get("label") or "").strip()[:20]
        children = []
        for c in (b.get("children") or [])[:10]:
            text = str((c or {}).get("text") if isinstance(c, dict) else c).strip()[:100]
            if text:
                children.append({"text": text, "time": (c or {}).get("time", "") if isinstance(c, dict) else ""})
        if label and children:
            branches.append({"label": label, "children": children})
    data.update({"branches": branches, "source": "teacher", "engine": "manual",
                 "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    session.ai_mindmap = data
    session.touch()
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, "mindmap": data}


@app.get("/api/sessions/{code}/content/export")
async def content_export(code: str, fmt: str = Query("md")) -> Any:
    """把摘要、要点、导图、任务和全文收成一份可带走的文稿。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    summary = dict(session.ai_summary or {})
    if not summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
        summary = dict(session.ai_summary or {})
    mind = dict(session.ai_mindmap or {})
    if not mind:
        ai_content.generate_mindmap(session, session.course_id, allow_model=False)
        mind = dict(session.ai_mindmap or {})
    points = summary.get("points") or []
    lines = [f"# {session.title}", f"课程：{session.course_name or '—'}　班级：{session.class_name or '—'}",
             f"时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime(session.created_at))}", "",
             "## 课堂回顾", str(summary.get("summary") or ""), "", "## 本节重点"]
    for i, p in enumerate(points, 1):
        t = p.get("time") or ""
        lines.append(f"{i}. {('[' + str(t) + '] ') if t else ''}{p.get('text') or ''}")
    lines += ["", "## 思维导图", f"**{(mind.get('root') or {}).get('label') or session.title}**"]
    for b in mind.get("branches") or []:
        lines.append(f"### {b.get('label') or ''}")
        for c in b.get("children") or []:
            lines.append(f"- {c.get('text') or ''}")
    tasks = (session.closing or {}).get("tasks") or []
    if tasks:
        lines += ["", "## 任务清单"]
        for t in tasks:
            lines.append(f"- [{t.get('kind') or '任务'}] {t.get('text') or ''}")
    lines += ["", "## 课程全记录"]
    for r in session.transcript_rows():
        lines.append(f"- [{r.get('time') or r.get('t') or ''}] {r.get('text') or ''}")
    body = "\n".join(lines)
    if fmt == "html":
        esc = html_lib.escape(body)
        return PlainTextResponse(
            f"<!doctype html><meta charset='utf-8'><title>{html_lib.escape(session.title)}</title>"
            f"<style>body{{max-width:900px;margin:40px auto;font:16px/1.8 -apple-system,Segoe UI,sans-serif;color:#172033}}"
            f"pre{{white-space:pre-wrap}}</style><pre>{esc}</pre>",
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f"inline; filename=class-{code}.html"},
        )
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=class-{code}.md"})


@app.get("/api/sessions/{code}/closing")
async def session_closing(code: str, fmt: str = Query("json")) -> Any:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if fmt == "md":
        return PlainTextResponse(session.closing_markdown(), media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f"attachment; filename=closing-{code}.md"})
    closing = session.ensure_closing()
    return {"type": "closing", "closing": closing, "markdown": session.closing_markdown()} if closing \
        else {"type": "closing", "closing": None}


@app.get("/api/sessions/{code}/llm/config")
async def llm_config(code: str, token: str = Query("")) -> dict[str, Any]:
    """返回模型设置（绝不返回 API Key，只回是否已设置）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    return api_llm.public_config()


@app.post("/api/sessions/{code}/llm/config")
async def llm_config_save(code: str, token: str = Query(""),
                          payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """保存本机模型设置：auto 本地优先、ollama 只用本地、api 只用远程。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    try:
        return api_llm.save_config(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/sessions/{code}/llm/test")
async def llm_test(code: str, token: str = Query(""),
                   payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """测试 API 能否连通；可以带未保存的地址/模型/Key，方便边填边测。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    cfg = api_llm.load_config()
    for key in ("mode", "base_url", "model"):
        if payload and key in payload:
            cfg[key] = payload[key]
    if payload and str(payload.get("api_key") or "").strip():
        cfg["api_key"] = str(payload["api_key"]).strip()
    cfg = api_llm._clean(cfg)
    return api_llm.test_connection(cfg)


@app.get("/api/sessions/{code}/transcript")
async def session_transcript(code: str, fmt: str = "json", q: str = Query(""),
                             only_key: int = Query(0)) -> Any:
    """整节课的全文（从开始到现在的每一句），学生端"全文"面板和存档都用它。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if fmt == "txt":
        body = session.transcript_text()
        return PlainTextResponse(body, headers={
            "Content-Disposition": f"attachment; filename=transcript-{code}.txt"})
    payload = session.transcript_payload()
    rows = payload.get("items") or []
    keyword = (q or "").strip().lower()
    if keyword:
        rows = [r for r in rows if keyword in str(r.get("text") or "").lower()
                or keyword in str(r.get("bullet") or "").lower()]
    if only_key:
        rows = [r for r in rows if int(r.get("importance") or 0) >= 1]
    return {**payload, "items": rows, "total": len(rows), "query": keyword,
            "only_key": bool(only_key)}


@app.get("/api/sessions/{code}/marks")
async def session_marks(code: str, name: str = "同学") -> dict[str, Any]:
    """某个学生自己收藏的句子；不广播，别人看不到。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.marks_payload((name or "同学").strip()[:12])


@app.post("/api/sessions/{code}/marks")
async def set_mark(code: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.toggle_mark(str(payload.get("name") or "同学").strip()[:12],
                               str(payload.get("id") or ""),
                               bool(payload.get("on")))


@app.get("/api/sessions/{code}/my-note")
async def my_note(code: str, name: str = "同学") -> PlainTextResponse:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return PlainTextResponse(session.personal_note((name or "同学").strip()[:12]), media_type="text/markdown; charset=utf-8")


@app.post("/api/sessions")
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


@app.get("/api/sessions/{code}")
async def get_session(code: str, request: Request) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        # 4 位码可枚举：查不到就记一笔，超了直接 429，别让脚本把 9000 个码跑一遍
        if not guard.lookup_ok(client_ip(request)):
            raise HTTPException(429, "查课程码太频繁，请稍后再试")
        raise HTTPException(404, "课堂不存在")
    return session.snapshot()


@app.get("/api/sessions/{code}/explain")
async def explain_item(code: str, item: str = Query(...), name: str = Query("")) -> dict[str, Any]:
    """逐句解释：学生点某一条字幕，只回给他一个人。

    不调用大模型：用已经讲过的内容、术语表和课件绑定拼出一份"这句话在讲什么"，
    每条结论都带时间锚点，宁可少说也不编。
    """
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    data = session.explain(item.strip())
    if not data:
        raise HTTPException(404, "这一句已经不在课堂里了")
    return data


@app.get("/api/sessions/{code}/note")
async def get_note(code: str) -> PlainTextResponse:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return PlainTextResponse(session.note_markdown(), media_type="text/markdown; charset=utf-8")


@app.get("/api/sessions/{code}/attendance.csv")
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


@app.get("/api/sessions/{code}/state")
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


@app.post("/api/sessions/{code}/hotwords")
async def set_hotwords(code: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    material = payload.get("material") or ""
    session.hotwords = extract_hotwords(material)
    await session.broadcast_all({"type": "hotwords", "hotwords": session.hotwords})
    return {"hotwords": session.hotwords}


@app.post("/api/sessions/{code}/replay")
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


# ------------------------------------------------------------------ 老师通道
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


VOICE_PENDING: dict[str, dict[str, Any]] = {}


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


@app.websocket("/ws/teacher/{code}")
async def ws_teacher(ws: WebSocket, code: str, token: str = Query("")) -> None:
    session = SESSIONS.get(code)
    if not session or session.teacher_token != token:
        await ws.close(code=4403)
        return
    await ws.accept()
    session.teacher_clients.append(ws)
    # 老师端刷新/重连时，上一路麦克风已经断了：状态改回暂停，别让学生端以为还在讲。
    # 但如果另一条老师连接正在推流（助教看屏/第二块屏），不能因为多开一个页面就把课上停了。
    if session.status == "live" and session.live_owner is None:
        session.status = "paused"
        await session.broadcast_all({"type": "status", "live": False, "paused": True})
    # 声纹按"连接"建：共享提取器，但老师声纹每个课堂/每次连接各自重建
    channel = TeacherChannel(session, ENGINE, SpeakerVerifier() if VERIFIER else None)
    if channel.verifier is not None and session.teacher_profile:
        # 课前注册过的老师声纹，重连/换页面都直接用，不用每节课重录
        channel.verifier.load_profile(session.teacher_profile)
    await ws.send_json({
        "type": "init",
        "role": "teacher",
        "engine": ENGINE.name if ENGINE else None,
        "engine_error": ENGINE_ERROR,
        "speaker": VERIFIER is not None,
        "snapshot": session.snapshot(),
        "hotwords": session.hotwords,
        "items": session.items,
        "metrics": session.metrics_summary(),
        "roster": session.roster_payload(),
        "announces": session.announces[-3:],
        "wall": session.wall[-20:],
        "quiz": session.quiz_view(),
        "slide": session.slide,
        "homework": session.homework[-5:],
        "tasks": session.tasks[-20:],
        "classworks": session.classworks[-5:],
        "rollcall": session.rollcall_view(),
        "lang": session.lang,
        "closing": session.ensure_closing(),
        "digest": session.digest,
        "feedback": session.feedback_stats(),
        "recording": session.recording,
        "slide_stats": session.slide_stats,
        "courseware": [{"index": p["index"], "title": p["title"], "points": p["points"]}
                       for p in (session.courseware or [])],
    })
    try:
        cmd_buf: list[np.ndarray] = []
        listening = False
        enroll_buf: list[np.ndarray] = []
        enrolling = False
        while True:
            msg = await ws.receive()
            if msg.get("bytes"):
                raw = np.frombuffer(msg["bytes"], dtype=np.int16).astype(np.float32) / 32768.0
                if listening:
                    # 老师说指令时，音频不进字幕通道，避免"开始上课"被识别成讲课内容
                    cmd_buf.append(raw)
                    continue
                if enrolling:
                    enroll_buf.append(raw)
                    continue
                # 只认正在推流的那一路麦克风：第二个老师页面（看屏/助教）不能把音频混进来
                if session.live_owner is not None and session.live_owner is not ws:
                    continue
                channel.push(raw)
                continue
            if not msg.get("text"):
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")
            if kind == "listen_start":
                cmd_buf = []
                listening = True
                channel.set_mode("command")          # 指令只有两三个字，断句放宽到 300ms
                await ws.send_json({"type": "cmd_listening", "on": True,
                                    "hints": voice_cmd.HINTS})
                # 把实际用的断句时长回给前端：界面上的"指令 300ms / 讲课 560ms"要能被看到
                await ws.send_json({"type": "tuned", "hangover": channel.base_hangover,
                                    "partial": channel.partial_interval, "mode": "command",
                                    "adaptive": channel.adaptive})
            elif kind == "listen_end":
                listening = False
                channel.set_mode("lecture")
                await ws.send_json({"type": "tuned", "hangover": channel.base_hangover,
                                    "partial": channel.partial_interval, "mode": "lecture",
                                    "adaptive": channel.adaptive})
                audio = np.concatenate(cmd_buf) if cmd_buf else np.zeros(0, dtype=np.float32)
                cmd_buf = []
                text = ""
                if ENGINE is not None and audio.size > SAMPLE_RATE * 0.2:
                    try:
                        text = await asyncio.to_thread(ENGINE.decode, audio)
                    except Exception:
                        text = ""
                text = (text or "").strip()
                if not text:
                    await ws.send_json({"type": "voice_cmd", "intent": "unknown", "conf": 0.0,
                                        "text": "", "hints": "没听清，靠近麦克风再说一次。"
                                                           + voice_cmd.HINTS})
                    continue
                result = voice_cmd.classify(text)
                if result["intent"] in ("confirm", "cancel"):
                    pending = VOICE_PENDING.pop(code, None)
                    if not pending:
                        await ws.send_json({"type": "voice_cmd", "intent": result["intent"],
                                            "text": text, "hints": "现在没有待确认的命令。"})
                        continue
                    if result["intent"] == "cancel":
                        await ws.send_json({"type": "voice_done", "ok": False,
                                            "message": "已取消上一条命令", "text": text})
                        continue
                    done = await _apply_voice_cmd(session, channel, ws, pending["result"])
                    done["text"] = text
                    await ws.send_json(done)
                    continue
                if result["intent"] == "unknown":
                    await ws.send_json(voice_cmd.as_payload(result))
                    continue
                if result["needs_confirm"]:
                    pid = secrets.token_hex(3)
                    VOICE_PENDING[code] = {"id": pid, "result": result}
                    await ws.send_json(voice_cmd.as_payload(result, pid))
                    continue
                done = await _apply_voice_cmd(session, channel, ws, result)
                await ws.send_json(done)
            elif kind == "voice_run":
                # 点按钮等同于说一句：仍然走同一套确认逻辑，避免两套行为
                forced = (data.get("intent") or "").strip()
                spoken = (data.get("text") or "").strip()
                if forced in voice_cmd.COMMANDS:
                    std, _words, confirm, desc = voice_cmd.COMMANDS[forced]
                    result = {"intent": forced, "conf": 1.0, "label": std,
                              "needs_confirm": confirm, "text": spoken, "desc": desc}
                    if result["needs_confirm"]:
                        pid = secrets.token_hex(3)
                        VOICE_PENDING[code] = {"id": pid, "result": result}
                        await ws.send_json(voice_cmd.as_payload(result, pid))
                    else:
                        await ws.send_json(await _apply_voice_cmd(session, channel, ws, result))
            elif kind == "voice_confirm":
                pending = VOICE_PENDING.pop(code, None)
                if not pending:
                    await ws.send_json({"type": "voice_done", "ok": False,
                                        "message": "没有待确认的命令"})
                else:
                    mentioned = (data.get("text") or "").strip()
                    if mentioned and pending["result"].get("intent") == "homework":
                        pending["result"]["text"] = mentioned
                    await ws.send_json(await _apply_voice_cmd(session, channel, ws,
                                                              pending["result"]))
            elif kind == "voice_cancel":
                VOICE_PENDING.pop(code, None)
                await ws.send_json({"type": "voice_done", "ok": False, "message": "已取消"})
            elif kind == "enroll_start":
                enroll_buf = []
                enrolling = True
                await ws.send_json({"type": "enroll", "on": True,
                                    "hint": "请对着麦克风连续朗读 10 秒，中间不要停。"})
            elif kind == "enroll_end":
                enrolling = False
                audio = np.concatenate(enroll_buf) if enroll_buf else np.zeros(0, dtype=np.float32)
                enroll_buf = []
                if channel.verifier is None:
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": SPEAKER_ERROR or "声纹模型不可用"})
                    continue
                if audio.size < SAMPLE_RATE * 3:
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": "只收到很短的音频，请读满 10 秒"})
                    continue
                try:
                    got = await asyncio.to_thread(channel.verifier.enroll, audio[: SAMPLE_RATE * 12])
                except Exception as exc:                       # noqa: BLE001
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": f"声纹注册失败：{exc}"})
                    continue
                if got.get("ok"):
                    session.teacher_profile = [round(float(x), 5) for x in (channel.verifier.profile or [])]
                    session.touch()
                await ws.send_json({"type": "enroll_done", **got,
                                    "seconds": round(audio.size / SAMPLE_RATE, 1)})
            elif kind == "start":
                # 已经有人在推流时，这一页只能看，不能抢麦
                if session.live_owner is not None and session.live_owner is not ws and session.status == "live":
                    await ws.send_json({"type": "error", "message": "另一个老师窗口正在推流，这一页只能观看"})
                    continue
                session.live_owner = ws
                _ensure_recorder(session)
                if channel.task is None or channel.task.done():
                    await channel.start()
                else:
                    session.status = "live"
                    await session.broadcast_all({"type": "status", "live": True})
            elif kind == "pause":
                if session.live_owner is ws:
                    session.live_owner = None
                session.status = "paused"
                await session.broadcast_all({"type": "status", "live": False, "paused": True})
            elif kind == "stop":
                if session.live_owner is ws:
                    session.live_owner = None
                await channel.stop()
                rec = getattr(session, "audio_rec", None)
                if rec is not None:
                    rec.close()
                if session.class_id:
                    _finalize_attendance(session)
                    accounts.end_course_session(code)
                    asyncio.create_task(_generate_after_class(session))
                await ws.send_json({"type": "note_ready", "url": f"/api/sessions/{code}/note"})
            elif kind == "hotwords":
                session.hotwords = extract_hotwords(data.get("material", ""))
                await ws.send_json({"type": "hotwords", "hotwords": session.hotwords})
            elif kind == "announce":
                # 老师一句话推到全班屏幕，字幕流里也会留一条
                atext = (data.get("text") or "").strip()[:80]
                if atext:
                    a = {"id": f"a{len(session.announces) + 1}", "text": atext,
                         "t": round(session.clock, 1), "ts": time.time()}
                    session.announces.append(a)
                    await session.broadcast_all({"type": "announce", "item": a})
                    await ws.send_json({"type": "announce_ok", "item": a})
            elif kind == "invite":
                target = (data.get("name") or "").strip()
                if target:
                    session.set_invited(target, True)
                    await session.broadcast_all(session.roster_payload())
                    target_ws = session.students.get(target)
                    if target_ws:
                        await target_ws.send_json({"type": "invited", "on": True, "by": "老师"})
                    await session.broadcast_teachers({"type": "student_activity", "student": target,
                                                      "intent": "invited"})
            elif kind == "uninvite":
                target = (data.get("name") or "").strip()
                if target:
                    session.set_invited(target, False)
                    await session.broadcast_all(session.roster_payload())
                    target_ws = session.students.get(target)
                    if target_ws:
                        await target_ws.send_json({"type": "invited", "on": False})
            elif kind == "clear_hands":
                for m in session.members.values():
                    m["hand"] = False
                    m["invited"] = False
                await session.broadcast_all(session.roster_payload())
            elif kind == "resolve_question":
                qid = data.get("id")
                for q in session.wall:
                    if q["id"] == qid:
                        q["resolved"] = True
                        await session.broadcast_all({"type": "wall", "action": "resolve", "id": qid})
                        break
            elif kind == "start_quiz":
                # 随堂测：老师出一道单选题，学生手机点一下，票数实时回报
                question = (data.get("question") or "").strip()[:80]
                options = [o.strip()[:20] for o in (data.get("options") or []) if str(o).strip()][:4]
                if question and len(options) >= 2:
                    session.start_quiz(question, options)
                    await session.broadcast_all({"type": "quiz", "action": "open", "quiz": session.quiz_view()})
            elif kind == "close_quiz":
                raw = data.get("correct")
                correct = None
                if isinstance(raw, int) and raw >= 0:
                    correct = raw
                elif isinstance(raw, str) and raw.isdigit():
                    correct = int(raw)
                view = session.close_quiz(correct)
                if view:
                    await session.broadcast_all({"type": "quiz", "action": "close", "quiz": view})
            elif kind == "set_slide":
                title = (data.get("title") or "").strip()
                raw_points = data.get("points")
                if isinstance(raw_points, (list, tuple)):
                    points = [str(p).strip() for p in raw_points if str(p).strip()]
                else:
                    points = [p.strip() for p in str(raw_points or "").split("\n") if p.strip()]
                try:
                    index = int(data.get("index") or 1)
                except (TypeError, ValueError):
                    index = 1
                if title or points:
                    slide = session.set_slide(title, points, index)
                    await session.broadcast_all({"type": "slide", "slide": slide})
                    digest = session.push_digest(force=True)
                    if digest:
                        await session.broadcast_all(digest)
            elif kind == "correct_item":
                # 老师点一句错字就地改，改动的那一小段学成热词，回灌到纠错表
                iid = (data.get("id") or "").strip()
                new_text = (data.get("text") or "").strip()
                if iid and new_text:
                    item, learned = session.correct_item(iid, new_text)
                    if item:
                        await session.broadcast_item(item, update=True, reason="correct")
                        await session.broadcast_teachers({"type": "correct_ok", "id": item["id"],
                                                          "text": item["bullet"] or item["text"],
                                                          "learned": learned,
                                                          "hotwords": session.hotwords})
            elif kind == "homework":
                text = (data.get("text") or "").strip()
                if text:
                    due = (data.get("due") or "").strip()
                    hw = session.assign_homework(
                        text, due, due_date=classwork.extract_due_date(due or text))
                    _attach_homework_assignment(session, hw)
                    await session.broadcast_all({"type": "homework", "item": hw})
            elif kind == "publish_task":
                # 语音待办只有走到这里才真正发到学生端
                result = session.publish_task(
                    (data.get("id") or "").strip(),
                    (data.get("text") or "").strip(),
                    (data.get("due") or "").strip(),
                )
                if result:
                    task = result["task"]
                    if result["kind"] == "homework":
                        _attach_homework_assignment(session, result["item"])
                        await session.broadcast_all({"type": "homework", "item": result["item"]})
                    elif result["kind"] == "quiz":
                        await session.broadcast_all({"type": "classwork", "item": result["item"]})
                    elif result["kind"] == "rollcall":
                        await session.broadcast_all({"type": "rollcall",
                                                      "rollcall": session.rollcall_view()})
                        await session.broadcast_all(session.roster_payload())
                    await session.broadcast_teachers({"type": "task_update", "action": "publish",
                                                      "task": task})
            elif kind == "ignore_task":
                task = session.ignore_task((data.get("id") or "").strip())
                if task:
                    await session.broadcast_teachers({"type": "task_update", "action": "ignore",
                                                      "task": task})
            elif kind == "compose_task":
                # 手动补一条：同样走"识别类型 → 润色 → 待确认"，和语音路径共用一套
                text = (data.get("text") or "").strip()[:160]
                forced = (data.get("kind") or "").strip()
                task = classwork.create_candidate(
                    session, text, kind=forced if forced in classwork.KIND_LABEL else None,
                    source="manual")
                if task:
                    await session.broadcast_teachers({"type": "task_candidate", "task": task})
                    asyncio.create_task(classwork.refine(session, task["id"]))
                else:
                    await ws.send_json({"type": "error", "message": "没看出这是作业、随堂测还是点名，换一种说法或指定类型。"})
            elif kind == "repolish_task":
                task = session.find_task((data.get("id") or "").strip())
                if task and task["status"] == "pending":
                    task["polish_state"] = "doing"
                    await session.broadcast_teachers({"type": "task_update", "action": "repolish",
                                                      "task": task})
                    asyncio.create_task(classwork.refine(session, task["id"]))
            elif kind == "start_rollcall":
                raw_targets = data.get("targets")
                targets = [str(n).strip() for n in raw_targets] if isinstance(raw_targets, list) else None
                roll = session.start_rollcall(targets)
                await session.broadcast_all({"type": "rollcall", "rollcall": session.rollcall_view()})
                await session.broadcast_all(session.roster_payload())
                await session.broadcast_teachers({"type": "rollcall", "rollcall": roll})
            elif kind == "close_rollcall":
                view = session.close_rollcall()
                if view:
                    await session.broadcast_all({"type": "rollcall", "rollcall": view})
            elif kind == "mark_present":
                name = (data.get("name") or "").strip()
                if name and session.rollcall:
                    view = session.check_in(name, session.rollcall["id"])
                    if view:
                        member = next((m for m in session.members.values() if m.get("name") == name), {})
                        if member.get("student_id"):
                            features.mark_attendance(session.code, member["student_id"], name, "present",
                                                     "", session.owner_id or "")
                        await session.broadcast_all({"type": "rollcall", "rollcall": view})
                        await session.broadcast_all(session.roster_payload())
            elif kind == "mark_attendance":
                name = (data.get("name") or "").strip()
                status = (data.get("status") or "present").strip()
                if name:
                    view = session.mark_attendance(name, status, str(data.get("note") or ""))
                    if view:
                        member = next((m for m in session.members.values() if m.get("name") == name), {})
                        if member.get("student_id"):
                            features.mark_attendance(session.code, member["student_id"], name,
                                                     status, str(data.get("note") or ""),
                                                     session.owner_id or "")
                        await session.broadcast_all({"type": "rollcall", "rollcall": view})
                        await session.broadcast_teachers({"type": "rollcall", "rollcall": view})
            elif kind == "set_lang":
                lang = (data.get("lang") or "off").strip()
                if lang not in ("off", "en", "ja"):
                    lang = "off"
                session.lang = lang
                await session.broadcast_all({"type": "lang", "lang": lang})
                if lang != "off":
                    translate.prefetch(session, limit=6)
                    await session.broadcast_teachers({
                        "type": "answer",
                        "text": f"多语言字幕：{translate.language_label(lang)}；已有句子会在后台补译。"})
            elif kind == "record":
                payload = session.set_recording(bool(data.get("on")))
                await session.broadcast_all({**payload, "by": "老师"})
            elif kind == "tune":
                payload = channel.tune(data.get("hangover"), data.get("partial"),
                                       bool(data.get("fast")), data.get("adaptive"),
                                       data.get("mode"))
                await ws.send_json(payload)
            elif kind == "ping":
                await ws.send_json({"type": "pong", "clock": round(session.clock, 1)})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        channel._alive = False
        if channel.task:
            channel.task.cancel()
        if channel.verify_task:
            channel.verify_task.cancel()
        if ws in session.teacher_clients:
            session.teacher_clients.remove(ws)
        if session.live_owner is ws:
            session.live_owner = None
            if session.status == "live":
                session.status = "paused"
                # 老师的麦克风断了，学生端必须立刻知道，而不是继续等永远不会来的字幕
                try:
                    await session.broadcast_all({"type": "status", "live": False, "paused": True})
                except Exception:
                    pass


# ------------------------------------------------------------------ 学生通道
async def _refuse_student(ws: WebSocket, close_code: int, kind: str, message: str) -> None:
    """先握手再拒：浏览器只有先连上，才收得到关闭码和原因，不会只看到一个 1006。"""
    try:
        await ws.send_json({"type": "join_error", "code": kind, "message": message})
    except Exception:
        pass
    await ws.close(code=close_code)


@app.websocket("/ws/student/{code}")
async def ws_student(ws: WebSocket, code: str, name: str = Query(""),
                     ticket: str = Query("")) -> None:
    await ws.accept()
    session = SESSIONS.get(code)
    if not session:
        await _refuse_student(ws, 4404, "nocode", "这个课程码对应的课堂不存在了，请让老师再给一个码。")
        return
    name = (name or "").strip()[:12]
    if session.class_id:
        # 班级课次必须带学生账号换来的进课票；只有老的“课程码即课堂”还允许直接填名字
        info = accounts.verify_join_ticket(ticket, code)
        if not info:
            await _refuse_student(ws, 4403, "class_ticket", "请从班级工作台进入这节课，不能只凭课程码加入。")
            return
        name = str(info["name"])[:12]
    if not name:
        # 没填名字不进课堂：否则花名册和考勤里会出现一串"同学"，分不清是谁
        await _refuse_student(ws, 4400, "name_required", "请先填写姓名再加入课堂。")
        return
    ip = client_ip(ws)
    is_new = name not in session.members
    online = sum(1 for m in session.members.values() if m.get("online"))
    if is_new and len(session.members) >= SESSION_MAX_MEMBERS:
        await _refuse_student(ws, 4429, "full", "这堂课的花名册已满，请联系老师。")
        return
    if is_new and online >= SESSION_MAX_ONLINE:
        await _refuse_student(ws, 4429, "full", "这堂课在线人数已满，请稍后再进。")
        return
    ok, why = guard.join_ok(ip, code, name)
    if not ok:
        await _refuse_student(ws, 4429, "rate", why)
        return
    # 同名重复进入（学生刷新页面最常见）：先踢掉旧连接，否则旧连接的 finally 会把新连接一起清掉
    old = session.students.get(name)
    if old is not None and old is not ws:
        try:
            await old.close(code=4409)
        except Exception:
            pass
    session.students[name] = ws
    session.join(name)
    await ws.send_json({
        "type": "init",
        "role": "student",
        "name": name,
        "snapshot": session.snapshot(),
        "items": [session.public_item(it) for it in session.items],
        "glossary": session.glossary,
        "todos": session.todos,
        "questions": session.questions,
        "wall": session.wall,
        "announces": session.announces[-3:],
        "roster": session.roster_payload(),
        "quiz": session.quiz_view(),
        "slide": session.slide,
        "homework": session.homework[-5:],
        "classworks": session.classworks[-5:],
        "rollcall": session.rollcall_view(name),
        "lang": session.lang,
        "closing": session.ensure_closing(),
        "status": session.status,
        "digest": session.digest,
        "feedback": session.feedback_stats(),
        "recording": session.recording,
        "hotwords": session.hotwords,
    })
    await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "join"})
    await session.broadcast_teachers(session.roster_payload())
    await session.broadcast_students(session.roster_payload())

    buffer: list[np.ndarray] = []
    public_mode = False
    try:
        while True:
            msg = await ws.receive()
            if msg.get("bytes"):
                buffer.append(np.frombuffer(msg["bytes"], dtype=np.int16).astype(np.float32) / 32768.0)
                continue
            if not msg.get("text"):
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")

            if kind == "listen_start":
                buffer = []
                public_mode = bool(data.get("speak")) and (session.members.get(name) or {}).get("invited", False)
                # 抢话仲裁：学生一按住说话，老师通道先闭嘴（学生手机外放会被老师麦收进去）
                session.talk_gate_until = time.perf_counter() + 3600     # 先挂住，松手再按尾巴收
                await session.broadcast_teachers({"type": "talk_gate", "on": True, "by": name})
            elif kind == "listen_end":
                session.talk_gate_until = time.perf_counter() + TALK_GATE_TAIL_MS / 1000.0
                await session.broadcast_teachers({"type": "talk_gate", "on": False, "by": name})
                audio = np.concatenate(buffer) if buffer else np.zeros(0, dtype=np.float32)
                buffer = []
                text = ""
                if ENGINE is not None and audio.size > SAMPLE_RATE * 0.25:
                    text = await asyncio.to_thread(ENGINE.decode, audio)
                if public_mode:
                    # 被老师点名后，这一段就是全班都能看到的"同学发言"
                    public_mode = False
                    if text.strip():
                        item = build_item(session, text.strip(), session.clock, session.clock + 2, "生",
                                          record_question=False)
                        if item:
                            member = session.members.get(name)
                            if member:
                                member["spoken"] += 1
                            await session.broadcast_item(item)
                            await session.broadcast_teachers(session.roster_payload())
                    else:
                        await ws.send_json({"type": "answer", "text": "没听清，再说一次。"})
                elif not text.strip():
                    await ws.send_json({"type": "answer", "text": "没听清，靠近麦克风再说一次，或者用下面的按钮。"})
                else:
                    payload = await handle_command(session, name, ENGINE, text.strip())
                    await ws.send_json(payload)
                    await session.broadcast_teachers({
                        "type": "student_activity", "student": name,
                        "intent": payload.get("intent") or "command",
                    })
            elif kind == "vote":
                try:
                    idx = int(data.get("index", -1))
                except (TypeError, ValueError):
                    idx = -1
                view = session.cast_vote(name, idx)
                if view:
                    await session.broadcast_all({"type": "quiz", "action": "update", "quiz": view,
                                                 "voter": name})
            elif kind == "checkin":
                view = session.check_in(name, (data.get("id") or "").strip())
                if view:
                    member = next((m for m in session.members.values() if m.get("name") == name), {})
                    if member.get("student_id"):
                        features.mark_attendance(session.code, member["student_id"], name, "present",
                                                 "", member["student_id"])
                    await ws.send_json({"type": "checkin_ack", "rollcall": view, "name": name})
                    await session.broadcast_all({"type": "rollcall", "rollcall": session.rollcall_view()})
                    await session.broadcast_all(session.roster_payload())
                else:
                    await ws.send_json({"type": "answer", "text": "这次点名不包含你，或点名已经结束。"})
            elif kind == "leave":
                view = session.mark_attendance(name, "leave", str(data.get("note") or "")[:40])
                if view:
                    member = next((m for m in session.members.values() if m.get("name") == name), {})
                    if member.get("student_id"):
                        features.mark_attendance(session.code, member["student_id"], name, "leave",
                                                 str(data.get("note") or ""), member["student_id"])
                    await ws.send_json({"type": "checkin_ack", "rollcall": view, "name": name})
                    await session.broadcast_teachers({"type": "rollcall", "rollcall": view})
                else:
                    await ws.send_json({"type": "answer", "text": "这次点名还没有开始，暂时不能请假。"})
            elif kind == "feedback":
                # 不出声的反馈：懂了 / 没懂 / 再说一遍，一点就回，不用举手也不用说话
                fkind = (data.get("kind") or "").strip()
                fid = (data.get("id") or "").strip() or None
                stats = session.add_feedback(name, fkind, fid)
                if stats:
                    await ws.send_json({"type": "feedback_ack", "kind": fkind,
                                        "stats": stats["stats"]})
                    await session.broadcast_all({"type": "feedback", "stats": stats["stats"]})
                    alert = stats.get("alert")
                    if alert:
                        await session.broadcast_teachers({"type": "feedback_alert",
                                                          "kind": "confused", **alert})
                # 学生说"没听懂"的那句，直接进老师的待核对清单：
                # 学生听不清往往就是这句识别错了，比任何置信度都准的线索。
                if fkind == "confused" and fid:
                    blamed = session.find_item(fid)
                    if blamed and not blamed.get("corrected"):
                        blamed["needs_review"] = True
                        blamed["student_confused"] = blamed.get("student_confused", 0) + 1
                        session.touch()
                        await session.broadcast_teachers({
                            "type": "review_tip", "id": fid,
                            "text": blamed.get("display") or blamed.get("text") or "",
                            "by": name})
            elif kind in ("raise_hand", "lower_hand"):
                session.set_hand(name, kind == "raise_hand")
                await session.broadcast_all(session.roster_payload())
                await session.broadcast_teachers({
                    "type": "student_activity", "student": name,
                    "intent": "raise_hand" if kind == "raise_hand" else "lower_hand",
                })
            elif kind == "public_question":
                qtext = (data.get("text") or "").strip()[:120]
                if qtext:
                    q = {"id": f"w{len(session.wall) + 1}", "name": name, "text": qtext,
                         "t": round(session.clock, 1), "resolved": False}
                    session.wall.append(q)
                    member = session.members.get(name)
                    if member:
                        member["asked"] += 1
                    await session.broadcast_all({"type": "wall", "action": "add", "item": q})
                    await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "ask"})
                    await session.broadcast_teachers(session.roster_payload())
            elif kind == "command":
                text = (data.get("text") or "").strip()
                payload = await handle_command(session, name, ENGINE, text)
                await ws.send_json(payload)
            elif kind == "mark":
                last = session.last_meaningful()
                q = session.add_question((last["display"] if last else "课堂标记")[:60], source="student")
                await ws.send_json({"type": "answer", "text": f"已加入疑问清单：{q['text']}", "anchor": last["id"] if last else None})
                await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "mark"})
            elif kind == "sync":
                await ws.send_json({"type": "sync_state", "snapshot": session.snapshot(),
                                    "items": [session.public_item(it) for it in session.items],
                                    "todos": session.todos,
                                    "glossary": session.glossary, "questions": session.questions,
                                    "digest": session.digest, "feedback": session.feedback_stats(),
                                    "classworks": session.classworks[-5:],
                                    "rollcall": session.rollcall_view(name),
                                    "lang": session.lang,
                                    "closing": session.ensure_closing(),
                                    "recording": session.recording})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        guard.release(ip, code, name)
        if session.students.get(name) is ws:
            session.students.pop(name, None)
            session.leave(name)
            await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "leave"})
            await session.broadcast_teachers(session.roster_payload())
            await session.broadcast_students(session.roster_payload())


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)
