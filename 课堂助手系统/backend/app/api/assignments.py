"""作业、随堂测与考试闭环：发布、提交、客观题自动判分、主观题批改与 CSV 导出。"""
from __future__ import annotations

import csv
import io
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..core.security import require_teacher, require_user
from ..db import db_conn, jdumps, jloads, new_id, notify_users
from .classes import get_class_for_user

router = APIRouter(tags=["assignments"])
KIND_LABELS = {"homework": "作业", "quiz": "随堂练习", "exam": "考试"}


class QuestionItem(BaseModel):
    id: str = ""
    type: str = "single"   # single | multiple | short
    prompt: str
    options: list[str] = Field(default_factory=list)
    answer: Any = ""
    points: float = 10.0


class AssignmentCreateReq(BaseModel):
    kind: str = "homework"
    course_id: str = ""
    session_id: str = ""
    title: str = Field(..., min_length=1, max_length=80)
    content: str = ""
    due_at: float | None = None
    allow_late: bool = True
    questions: list[QuestionItem] = Field(default_factory=list)


class SubmitReq(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)
    content: str = ""


class GradeReq(BaseModel):
    student_id: str
    score: float
    feedback: str = ""


@router.get("/api/classes/{class_id}/assignments")
def list_assignments(class_id: str, request: Request) -> dict[str, Any]:
    user = require_user(request)
    get_class_for_user(class_id, user)
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT a.*, COALESCE(c.name, '') AS course_name "
            "FROM assignments a LEFT JOIN courses c ON c.id=a.course_id "
            "WHERE a.class_id=? ORDER BY a.created_at DESC",
            (class_id,),
        ).fetchall()
        out = []
        for r in rows:
            sub_cnt = conn.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id=?", (r["id"],)).fetchone()[0]
            grd_cnt = conn.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id=? AND status='graded'", (r["id"],)).fetchone()[0]
            mine = None
            if user["role"] == "student":
                mr = conn.execute(
                    "SELECT * FROM submissions WHERE assignment_id=? AND student_id=?", (r["id"], user["id"])
                ).fetchone()
                if mr:
                    mine = {
                        "id": mr["id"], "status": mr["status"], "score": mr["score"],
                        "feedback": mr["feedback"], "submitted_at": mr["submitted_at"],
                        "answers": jloads(mr["answers_json"], {}), "content": mr["content"],
                    }
            out.append({
                "id": r["id"], "class_id": r["class_id"], "course_id": r["course_id"],
                "course_name": r["course_name"], "kind": r["kind"],
                "kind_label": KIND_LABELS.get(r["kind"], r["kind"]),
                "title": r["title"], "content": r["content"],
                "questions": jloads(r["questions_json"], []),
                "due_at": r["due_at"], "allow_late": bool(r["allow_late"]),
                "max_score": r["max_score"], "status": r["status"], "created_at": r["created_at"],
                "submission_count": sub_cnt, "graded_count": grd_cnt, "mine": mine,
            })
    return {"assignments": out}


@router.post("/api/classes/{class_id}/assignments")
def create_assignment(class_id: str, body: AssignmentCreateReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    cls = get_class_for_user(class_id, user)
    kind = body.kind if body.kind in KIND_LABELS else "homework"
    qs = []
    for i, q in enumerate(body.questions, 1):
        d = q.model_dump()
        d["id"] = d["id"] or f"q{i}"
        qs.append(d)
    max_score = sum(float(q["points"]) for q in qs) if qs else 100.0
    aid = new_id("asg")
    now = time.time()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO assignments (id, class_id, course_id, session_id, kind, title, content, "
            "questions_json, due_at, allow_late, max_score, status, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', ?, ?)",
            (aid, class_id, body.course_id, body.session_id, kind, body.title.strip(), body.content.strip(),
             jdumps(qs), body.due_at, int(body.allow_late), max_score, user["id"], now),
        )
    notify_users(
        [m["id"] for m in cls["members"]],
        "assignment",
        f"新{KIND_LABELS[kind]}：{body.title.strip()}",
        body.content[:100] or "请及时完成并提交",
        f"/classes/{class_id}?tab=tasks",
    )
    return {"id": aid, "title": body.title.strip(), "kind": kind, "max_score": max_score}


@router.post("/api/assignments/{assignment_id}/submit")
def submit_assignment(assignment_id: str, body: SubmitReq, request: Request) -> dict[str, Any]:
    user = require_user(request)
    if user["role"] != "student":
        raise HTTPException(403, "仅学生可提交作答")
    with db_conn() as conn:
        asg = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not asg:
            raise HTTPException(404, "任务不存在")
        get_class_for_user(asg["class_id"], user)
        if asg["due_at"] and not asg["allow_late"] and time.time() > float(asg["due_at"]):
            raise HTTPException(400, "已超过截止时间，不可补交")

        questions = jloads(asg["questions_json"], [])
        score: float | None = None
        status = "submitted"
        graded_at: float | None = None
        # 纯客观题自动判分
        if questions and all(q.get("type") in ("single", "multiple") for q in questions):
            total = 0.0
            for q in questions:
                qid = q.get("id")
                ans = body.answers.get(qid)
                correct = q.get("answer")
                if q.get("type") == "multiple":
                    a_set = set(ans if isinstance(ans, list) else [])
                    c_set = set(correct if isinstance(correct, list) else [])
                    if a_set and a_set == c_set:
                        total += float(q.get("points") or 0)
                else:
                    if str(ans or "").strip() == str(correct or "").strip() and str(correct or "").strip():
                        total += float(q.get("points") or 0)
            score = round(total, 1)
            status = "graded"
            graded_at = time.time()

        sid = new_id("sub")
        now = time.time()
        conn.execute(
            "INSERT INTO submissions (id, assignment_id, student_id, answers_json, content, score, feedback, status, submitted_at, graded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?) "
            "ON CONFLICT(assignment_id, student_id) DO UPDATE SET "
            "answers_json=excluded.answers_json, content=excluded.content, score=excluded.score, "
            "status=excluded.status, submitted_at=excluded.submitted_at, graded_at=excluded.graded_at",
            (sid, assignment_id, user["id"], jdumps(body.answers), body.content[:4000], score, status, now, graded_at),
        )
    return {"ok": True, "status": status, "score": score}


@router.get("/api/assignments/{assignment_id}/submissions")
def list_submissions(assignment_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    with db_conn() as conn:
        asg = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not asg:
            raise HTTPException(404, "任务不存在")
        get_class_for_user(asg["class_id"], user)
        rows = conn.execute(
            "SELECT s.*, u.display_name, u.username FROM submissions s JOIN users u ON u.id=s.student_id "
            "WHERE s.assignment_id=? ORDER BY s.submitted_at DESC",
            (assignment_id,),
        ).fetchall()
    return {
        "items": [
            {
                "id": r["id"], "student_id": r["student_id"], "name": r["display_name"],
                "username": r["username"], "answers": jloads(r["answers_json"], {}),
                "content": r["content"], "score": r["score"], "feedback": r["feedback"],
                "status": r["status"], "submitted_at": r["submitted_at"],
            }
            for r in rows
        ]
    }


@router.post("/api/assignments/{assignment_id}/grade")
def grade_submission(assignment_id: str, body: GradeReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    with db_conn() as conn:
        asg = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not asg:
            raise HTTPException(404, "任务不存在")
        get_class_for_user(asg["class_id"], user)
        conn.execute(
            "UPDATE submissions SET score=?, feedback=?, status='graded', graded_at=? "
            "WHERE assignment_id=? AND student_id=?",
            (body.score, body.feedback[:400], time.time(), assignment_id, body.student_id),
        )
    notify_users([body.student_id], "graded", f"成绩已公布：{asg['title']}",
                 f"得分 {body.score} 分" + (f" · {body.feedback[:40]}" if body.feedback else ""),
                 f"/classes/{asg['class_id']}?tab=tasks")
    return {"ok": True}


@router.get("/api/assignments/{assignment_id}/export.csv")
def export_submissions_csv(assignment_id: str, request: Request) -> PlainTextResponse:
    user = require_teacher(request)
    data = list_submissions(assignment_id, request)["items"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["姓名", "用户名", "状态", "得分", "评语", "提交内容"])
    for it in data:
        w.writerow([it["name"], it["username"], it["status"], it["score"] if it["score"] is not None else "", it["feedback"], it["content"]])
    return PlainTextResponse("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8")
