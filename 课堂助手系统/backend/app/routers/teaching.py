"""班级、课程、作业、教学计划、通知：教学管理与数据底座。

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


@router.get("/api/classes")
async def classes_list(request: Request) -> dict[str, Any]:
    user = _user(request)
    return {"classes": accounts.list_classes(user["id"], user["role"])}


@router.post("/api/classes")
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


@router.post("/api/classes/join")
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


@router.post("/api/classes/{class_id}/join-mode")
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


@router.post("/api/classes/{class_id}/invite")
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


@router.post("/api/classes/{class_id}/requests/{request_id}")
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


@router.delete("/api/classes/{class_id}/members/{student_id}")
async def class_remove_member(class_id: str, student_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        accounts.remove_member(class_id, student_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "remove_member", class_id, student_id)
    return {"ok": True}


@router.post("/api/classes/{class_id}/leave")
async def class_leave(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "student":
        raise HTTPException(403, "只有学生可以退班")
    _class_for(user, class_id)
    accounts.leave_class(class_id, user["id"])
    features.audit(user["id"], "leave_class", class_id, "")
    return {"ok": True}


@router.post("/api/classes/{class_id}/archive")
async def class_archive(class_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        accounts.archive_class(class_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    features.audit(user["id"], "archive_class", class_id, "")
    return {"ok": True}


@router.get("/api/classes/{class_id}")
async def class_detail(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    return _class_for(user, class_id)


@router.post("/api/classes/{class_id}/courses")
async def course_create(class_id: str, request: Request,
                        payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    _class_for(user, class_id)
    try:
        return accounts.create_course(class_id, user["id"], str(payload.get("name") or ""),
                                      payload.get("schedule") or [])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/classes/{class_id}/dashboard")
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


@router.get("/api/courses/{course_id}")
async def course_detail(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    course = _course_for(user, course_id)
    course["sessions"] = accounts.course_sessions(course_id)
    return course


@router.delete("/api/courses/{course_id}/knowledge/{doc_id}")
async def knowledge_delete(course_id: str, doc_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _course_for(user, course_id)
    try:
        accounts.delete_knowledge(course_id, doc_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@router.post("/api/courses/{course_id}/knowledge/{doc_id}/reindex")
async def knowledge_reindex(course_id: str, doc_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    _course_for(user, course_id)
    try:
        return accounts.reindex_knowledge(course_id, doc_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/courses/{course_id}/dashboard")
async def course_dashboard(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    _course_for(user, course_id)
    data = accounts.dashboard("course", course_id)
    if user["role"] in {"teacher", "admin"}:
        course = accounts.get_course(course_id, user["id"], user["role"])
        if course:
            data["students"] = features.class_student_stats(course["class_id"])
    return data


@router.get("/api/classes/{class_id}/assignments")
async def assignments_list(class_id: str, request: Request,
                           course_id: str = Query("")) -> dict[str, Any]:
    user = _user(request)
    _class_for(user, class_id)
    return {"assignments": features.list_assignments(user["id"], user["role"], class_id, course_id)}


@router.post("/api/classes/{class_id}/assignments")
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


@router.get("/api/assignments/{assignment_id}")
async def assignment_detail(assignment_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    got = features.get_assignment(assignment_id, user["id"], user["role"])
    if not got:
        raise HTTPException(404, "任务不存在或没有权限")
    return got


@router.post("/api/assignments/{assignment_id}/submit")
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


@router.get("/api/assignments/{assignment_id}/submissions")
async def assignment_submissions(assignment_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    try:
        return {"items": features.list_submissions(assignment_id, user["id"])}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/assignments/{assignment_id}/grade")
async def assignment_grade(assignment_id: str, request: Request,
                           payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _teacher(request)
    try:
        return features.grade_submission(assignment_id, str(payload.get("student_id") or ""),
                                         user["id"], float(payload.get("score") or 0),
                                         str(payload.get("feedback") or ""))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/assignments/{assignment_id}/submissions.csv")
async def assignment_submissions_csv(assignment_id: str, request: Request) -> PlainTextResponse:
    user = _teacher(request)
    try:
        body = features.assignment_csv(assignment_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return PlainTextResponse("\ufeff" + body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename={assignment_id}.csv"})


@router.get("/api/classes/{class_id}/students")
async def class_students(class_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] not in {"teacher", "admin"}:
        raise HTTPException(403, "只有教师可以查看学生数据")
    _class_for(user, class_id)
    return {"students": features.class_student_stats(class_id),
            "recent_attendance": features.attendance_recent(class_id)}


@router.get("/api/classes/{class_id}/plans")
async def plans_list(class_id: str, request: Request,
                     course_id: str = Query("")) -> dict[str, Any]:
    user = _user(request)
    _class_for(user, class_id)
    return {"plans": features.list_plans(class_id, course_id)}


@router.post("/api/classes/{class_id}/plans")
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


@router.delete("/api/plans/{plan_id}")
async def plan_delete(plan_id: str, request: Request) -> dict[str, Any]:
    user = _teacher(request)
    try:
        features.delete_plan(plan_id, user["id"])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@router.get("/api/notifications")
async def notifications_list(request: Request, limit: int = Query(50)) -> dict[str, Any]:
    user = _user(request)
    return features.list_notifications(user["id"], limit)


@router.post("/api/notifications/read")
async def notifications_read(request: Request,
                             payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    user = _user(request)
    ids = (payload or {}).get("ids")
    features.mark_notifications(user["id"], [str(i) for i in ids] if isinstance(ids, list) else None)
    return {"ok": True}


@router.get("/api/courses/{course_id}/knowledge")
async def knowledge_list(course_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    _course_for(user, course_id)
    return {"docs": accounts.list_knowledge(course_id)}


@router.post("/api/courses/{course_id}/knowledge")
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


@router.post("/api/courses/{course_id}/sessions")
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
