"""班级管理、学习通式邀请加入、班级数据看板与站内通知。"""
from __future__ import annotations

import secrets
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..core.security import require_teacher, require_user
from ..db import db_conn, jloads, new_id, notify_users, write_audit
from ..speech import audio_store

router = APIRouter(tags=["classes"])


class ClassCreateReq(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    term: str = Field("", max_length=24)
    description: str = Field("", max_length=200)
    join_mode: str = Field("open")


class JoinClassReq(BaseModel):
    invite_code: str = Field(..., min_length=6, max_length=6)


class ClassSettingsReq(BaseModel):
    join_mode: str = "open"
    description: str = ""


class ApproveReq(BaseModel):
    approve: bool


def _gen_invite(conn: Any) -> str:
    for _ in range(30):
        c = f"{secrets.randbelow(900000) + 100000}"
        if not conn.execute("SELECT 1 FROM classes WHERE invite_code=?", (c,)).fetchone():
            return c
    raise RuntimeError("生成邀请码失败")


def get_class_for_user(class_id: str, user: dict[str, Any]) -> dict[str, Any]:
    with db_conn() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls:
            raise HTTPException(404, "班级不存在")
        if user["role"] == "teacher" and cls["teacher_id"] != user["id"]:
            raise HTTPException(403, "无权访问他人班级")
        if user["role"] == "student":
            mem = conn.execute(
                "SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                (class_id, user["id"]),
            ).fetchone()
            if not mem:
                raise HTTPException(403, "你尚未加入该班级")
        teacher = conn.execute("SELECT display_name, username FROM users WHERE id=?", (cls["teacher_id"],)).fetchone()
        members = [
            dict(r) for r in conn.execute(
                "SELECT u.id, u.username, u.display_name, m.joined_at "
                "FROM class_members m JOIN users u ON u.id=m.student_id "
                "WHERE m.class_id=? ORDER BY m.joined_at",
                (class_id,),
            ).fetchall()
        ]
        courses = [
            {
                "id": c["id"], "class_id": c["class_id"], "name": c["name"],
                "schedule": jloads(c["schedule_json"], []), "created_at": c["created_at"],
                "kb_count": conn.execute("SELECT COUNT(*) FROM knowledge_docs WHERE course_id=?", (c["id"],)).fetchone()[0],
            }
            for c in conn.execute("SELECT * FROM courses WHERE class_id=? ORDER BY created_at DESC", (class_id,)).fetchall()
        ]
        pending = [
            dict(r) for r in conn.execute(
                "SELECT r.id, r.student_id, r.created_at, u.username, u.display_name "
                "FROM join_requests r JOIN users u ON u.id=r.student_id "
                "WHERE r.class_id=? AND r.status='pending' ORDER BY r.created_at",
                (class_id,),
            ).fetchall()
        ]
    return {
        "id": cls["id"], "name": cls["name"], "term": cls["term"],
        "description": cls["description"], "invite_code": cls["invite_code"],
        "join_mode": cls["join_mode"], "status": cls["status"],
        "teacher_id": cls["teacher_id"],
        "teacher_name": teacher["display_name"] if teacher else "教师",
        "created_at": cls["created_at"],
        "members": members, "courses": courses, "pending_requests": pending,
    }


@router.get("/api/classes")
def list_classes(request: Request) -> dict[str, Any]:
    user = require_user(request)
    with db_conn() as conn:
        if user["role"] == "admin":
            rows = conn.execute("SELECT id FROM classes ORDER BY created_at DESC").fetchall()
        elif user["role"] == "teacher":
            rows = conn.execute("SELECT id FROM classes WHERE teacher_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
        else:
            rows = conn.execute(
                "SELECT c.id FROM classes c JOIN class_members m ON m.class_id=c.id "
                "WHERE m.student_id=? ORDER BY m.joined_at DESC",
                (user["id"],),
            ).fetchall()
        out = []
        for r in rows:
            detail = get_class_for_user(r["id"], user)
            active = conn.execute(
                "SELECT code, title, kind, checkin_open FROM sessions "
                "WHERE class_id=? AND status IN ('ready','live','paused') ORDER BY started_at DESC LIMIT 1",
                (r["id"],),
            ).fetchone()
            detail["active_session"] = dict(active) if active else None
            out.append(detail)
    return {"classes": out}


@router.post("/api/classes")
def create_class(body: ClassCreateReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    cid = new_id("cls")
    join_mode = body.join_mode if body.join_mode in ("open", "approval") else "open"
    with db_conn() as conn:
        invite = _gen_invite(conn)
        conn.execute(
            "INSERT INTO classes (id, name, term, description, invite_code, join_mode, teacher_id, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            (cid, body.name.strip(), body.term.strip(), body.description.strip(), invite, join_mode, user["id"], time.time()),
        )
    write_audit(user["id"], "create_class", cid, body.name.strip())
    return get_class_for_user(cid, user)


@router.post("/api/classes/join")
def join_class(body: JoinClassReq, request: Request) -> dict[str, Any]:
    user = require_user(request)
    if user["role"] != "student":
        raise HTTPException(403, "仅学生账号可加入班级")
    code = body.invite_code.strip()
    with db_conn() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE invite_code=?", (code,)).fetchone()
        if not cls:
            raise HTTPException(400, "班级邀请码无效")
        if cls["status"] != "active":
            raise HTTPException(400, "该班级已归档")
        if conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?", (cls["id"], user["id"])).fetchone():
            return get_class_for_user(cls["id"], user)
        if cls["join_mode"] == "approval":
            conn.execute(
                "INSERT INTO join_requests (id, class_id, student_id, status, created_at) VALUES (?, ?, ?, 'pending', ?) "
                "ON CONFLICT(class_id, student_id) DO UPDATE SET status='pending', created_at=excluded.created_at",
                (new_id("jr"), cls["id"], user["id"], time.time()),
            )
            notify_users([cls["teacher_id"]], "join_request", "新的入班申请",
                         f"{user['display_name']} 申请加入 {cls['name']}", f"/classes/{cls['id']}?tab=members")
            return {"pending": True, "class_id": cls["id"], "name": cls["name"], "message": "已提交入班申请，请等待老师审批"}
        conn.execute("INSERT OR IGNORE INTO class_members (class_id, student_id, joined_at) VALUES (?, ?, ?)",
                     (cls["id"], user["id"], time.time()))
    notify_users([cls["teacher_id"]], "join", "新同学加入班级",
                 f"{user['display_name']} 加入了 {cls['name']}", f"/classes/{cls['id']}")
    return get_class_for_user(cls["id"], user)


@router.post("/api/classes/{class_id}/settings")
def update_settings(class_id: str, body: ClassSettingsReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_class_for_user(class_id, user)
    jm = body.join_mode if body.join_mode in ("open", "approval") else "open"
    with db_conn() as conn:
        conn.execute("UPDATE classes SET join_mode=?, description=? WHERE id=?", (jm, body.description[:200], class_id))
    return {"ok": True}


@router.post("/api/classes/{class_id}/invite/rotate")
def rotate_invite(class_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_class_for_user(class_id, user)
    with db_conn() as conn:
        code = _gen_invite(conn)
        conn.execute("UPDATE classes SET invite_code=? WHERE id=?", (code, class_id))
    return {"invite_code": code}


@router.post("/api/classes/{class_id}/requests/{req_id}")
def decide_request(class_id: str, req_id: str, body: ApproveReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_class_for_user(class_id, user)
    with db_conn() as conn:
        req = conn.execute("SELECT * FROM join_requests WHERE id=? AND class_id=?", (req_id, class_id)).fetchone()
        if not req:
            raise HTTPException(404, "申请不存在")
        st = "approved" if body.approve else "rejected"
        conn.execute("UPDATE join_requests SET status=? WHERE id=?", (st, req_id))
        if body.approve:
            conn.execute("INSERT OR IGNORE INTO class_members (class_id, student_id, joined_at) VALUES (?, ?, ?)",
                         (class_id, req["student_id"], time.time()))
    if body.approve:
        notify_users([req["student_id"]], "join_approved", "入班申请已通过", "老师已批准你加入班级", f"/classes/{class_id}")
    return {"ok": True, "status": st}


@router.delete("/api/classes/{class_id}/members/{student_id}")
def remove_member(class_id: str, student_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_class_for_user(class_id, user)
    with db_conn() as conn:
        conn.execute("DELETE FROM class_members WHERE class_id=? AND student_id=?", (class_id, student_id))
    return {"ok": True}


@router.post("/api/classes/{class_id}/leave")
def leave_class(class_id: str, request: Request) -> dict[str, Any]:
    user = require_user(request)
    if user["role"] != "student":
        raise HTTPException(403, "仅学生可退出班级")
    with db_conn() as conn:
        conn.execute("DELETE FROM class_members WHERE class_id=? AND student_id=?", (class_id, user["id"]))
    return {"ok": True}


@router.get("/api/classes/{class_id}/dashboard")
def class_dashboard(class_id: str, request: Request) -> dict[str, Any]:
    """班级完整数据看板：课次趋势、出勤率、作业均分、历史产出与学生学情明细。"""
    user = require_user(request)
    cls = get_class_for_user(class_id, user)
    with db_conn() as conn:
        sess_rows = conn.execute(
            "SELECT s.*, c.name AS course_name FROM sessions s JOIN courses c ON c.id=s.course_id "
            "WHERE s.class_id=? ORDER BY s.started_at DESC LIMIT 30",
            (class_id,),
        ).fetchall()
        sessions_out = []
        att_rates = []
        total_sec = 0.0
        total_items = 0
        for s in sess_rows:
            item_cnt = conn.execute("SELECT COUNT(*) FROM transcript_items WHERE session_id=?", (s["id"],)).fetchone()[0]
            task_cnt = conn.execute("SELECT COUNT(*) FROM captured_tasks WHERE session_id=?", (s["id"],)).fetchone()[0]
            att_total = conn.execute("SELECT COUNT(*) FROM attendance_records WHERE session_id=?", (s["id"],)).fetchone()[0]
            att_ok = conn.execute(
                "SELECT COUNT(*) FROM attendance_records WHERE session_id=? AND status IN ('present','late')",
                (s["id"],),
            ).fetchone()[0]
            rate = round(100 * att_ok / att_total) if att_total else None
            if rate is not None:
                att_rates.append(rate)
            total_sec += float(s["duration_sec"] or 0.0)
            total_items += item_cnt
            summ = jloads(s["summary_json"], {})
            mm = jloads(s["mindmap_json"], {})
            sessions_out.append({
                "id": s["id"], "code": s["code"], "title": s["title"], "kind": s["kind"],
                "course_id": s["course_id"], "course_name": s["course_name"],
                "status": s["status"], "checkin_open": bool(s["checkin_open"]),
                "duration_sec": round(float(s["duration_sec"] or 0), 1),
                "started_at": s["started_at"], "ended_at": s["ended_at"],
                "item_count": item_cnt, "task_count": task_cnt,
                "attendance_checked": att_ok, "attendance_total": att_total, "attendance_rate": rate,
                "has_summary": bool(summ.get("summary")),
                "has_mindmap": bool(mm.get("branches")),
                "has_audio": audio_store.data_len(s["code"]) > 0,
            })

        # 学生维度学情统计
        asg_total = conn.execute("SELECT COUNT(*) FROM assignments WHERE class_id=? AND status='published'", (class_id,)).fetchone()[0]
        student_stats = []
        for m in cls["members"]:
            sid = m["id"]
            att_rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM attendance_records WHERE class_id=? AND student_id=? GROUP BY status",
                (class_id, sid),
            ).fetchall()
            cmap = {r["status"]: r["n"] for r in att_rows}
            present = cmap.get("present", 0) + cmap.get("late", 0)
            att_n = sum(cmap.values())
            sub_row = conn.execute(
                "SELECT COUNT(*) AS sub_n, SUM(CASE WHEN s.status='graded' THEN 1 ELSE 0 END) AS grd_n, "
                "AVG(CASE WHEN s.score IS NOT NULL THEN s.score END) AS avg_sc "
                "FROM submissions s JOIN assignments a ON a.id=s.assignment_id "
                "WHERE a.class_id=? AND s.student_id=?",
                (class_id, sid),
            ).fetchone()
            student_stats.append({
                "id": sid, "name": m["display_name"], "username": m["username"],
                "present": present, "absent": cmap.get("absent", 0), "leave": cmap.get("leave", 0),
                "sessions": att_n,
                "attendance_rate": round(100 * present / att_n) if att_n else 0,
                "submitted": int(sub_row["sub_n"] or 0),
                "assignments": asg_total,
                "graded": int(sub_row["grd_n"] or 0),
                "avg_score": round(float(sub_row["avg_sc"]), 1) if sub_row["avg_sc"] is not None else None,
            })

    active_sessions = [s for s in sessions_out if s["status"] != "ended"]
    return {
        "class": cls,
        "summary": {
            "member_count": len(cls["members"]),
            "course_count": len(cls["courses"]),
            "session_count": len(sessions_out),
            "assignment_count": asg_total,
            "total_minutes": round(total_sec / 60.0, 1),
            "total_items": total_items,
            "attendance_rate": round(sum(att_rates) / len(att_rates)) if att_rates else 0,
        },
        "active_sessions": active_sessions,
        "sessions": sessions_out,
        "students": student_stats,
    }


@router.get("/api/notifications")
def list_notifications(request: Request, limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
    user = require_user(request)
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user["id"], limit),
        ).fetchall()]
        unread = conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0", (user["id"],)
        ).fetchone()[0]
    return {"items": rows, "unread": unread}


@router.post("/api/notifications/read")
def read_notifications(request: Request) -> dict[str, Any]:
    user = require_user(request)
    with db_conn() as conn:
        conn.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
    return {"ok": True}


@router.post("/api/notifications/{notif_id}/read")
def read_single_notification(notif_id: str, request: Request) -> dict[str, Any]:
    user = require_user(request)
    with db_conn() as conn:
        conn.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?", (notif_id, user["id"]))
    return {"ok": True}
