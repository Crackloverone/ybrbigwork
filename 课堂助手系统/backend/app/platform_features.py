"""平台扩展：通知、作业/测验、排课、考勤与管理员操作。

放在单独模块里，避免把 accounts.py 变成第二个 main.py；所有函数只读写 SQLite，
不持有 FastAPI 请求对象，方便在 WebSocket 和后台任务里复用。
"""
from __future__ import annotations

import csv
import io
import json
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any

from . import accounts

STATUS_LABEL = {
    "present": "已到", "late": "迟到", "leave": "请假",
    "absent": "缺勤", "excused": "免修",
}
ASSIGNMENT_KIND = {"homework": "作业", "quiz": "随堂测", "exam": "考试"}


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return default


def _now_iso(value: Any) -> float | None:
    """支持空值、秒级时间戳、ISO 日期/时间；日期默认按本地 23:59 截止。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt.timestamp()
    except ValueError:
        return None


def due_label(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def audit(actor_id: str, action: str, target: str = "", detail: str = "") -> None:
    with accounts.connect() as conn:
        conn.execute(
            "INSERT INTO audit_log (id, actor_id, action, target, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_id("a"), actor_id, action[:40], target[:80], detail[:300], time.time()),
        )


def notify(user_ids: list[str], kind: str, title: str, body: str = "", link: str = "") -> None:
    ids = [u for u in user_ids if u]
    if not ids:
        return
    with accounts.connect() as conn:
        for uid in ids:
            conn.execute(
                "INSERT INTO notifications (id, user_id, kind, title, body, link, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_id("n"), uid, kind[:24], title[:80], body[:240], link[:200], time.time()),
            )


def class_member_ids(class_id: str) -> list[str]:
    with accounts.connect() as conn:
        return [r["student_id"] for r in conn.execute(
            "SELECT student_id FROM class_members WHERE class_id=?", (class_id,)
        ).fetchall()]


def list_notifications(user_id: str, limit: int = 50) -> dict[str, Any]:
    with accounts.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, max(1, min(limit, 100))),
        ).fetchall()
        unread = conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND read_at IS NULL", (user_id,)
        ).fetchone()[0]
    return {
        "unread": unread,
        "items": [{"id": r["id"], "kind": r["kind"], "title": r["title"], "body": r["body"],
                   "link": r["link"], "created_at": r["created_at"], "read": bool(r["read_at"])}
                  for r in rows],
    }


def mark_notifications(user_id: str, ids: list[str] | None = None) -> None:
    with accounts.connect() as conn:
        if ids:
            placeholders = ",".join("?" for _ in ids)
            conn.execute(f"UPDATE notifications SET read_at=? WHERE user_id=? AND id IN ({placeholders})",
                         (time.time(), user_id, *ids))
        else:
            conn.execute("UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL",
                         (time.time(), user_id))


# ---------------------------------------------------------------- 作业 / 测验
def _question_clean(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for i, q in enumerate((raw or [])[:50]):
        if not isinstance(q, dict):
            continue
        typ = str(q.get("type") or "single")
        if typ not in {"single", "multiple", "short"}:
            typ = "single"
        prompt = str(q.get("prompt") or q.get("question") or "").strip()[:500]
        if not prompt:
            continue
        options = [str(o).strip()[:120] for o in (q.get("options") or []) if str(o).strip()][:8]
        answer = q.get("answer")
        if typ == "multiple":
            if isinstance(answer, list):
                answer = [str(a).strip() for a in answer]
            else:
                answer = [str(answer).strip()] if str(answer or "").strip() else []
        else:
            answer = str(answer or "").strip()
        try:
            points = float(q.get("points") or 5)
        except (TypeError, ValueError):
            points = 5.0
        out.append({"type": typ, "prompt": prompt, "options": options,
                    "answer": answer, "points": max(0.0, min(points, 100.0))})
    return out


def create_assignment(class_id: str, course_id: str, session_code: str, kind: str,
                      title: str, content: str, due_at: Any, created_by: str,
                      questions: list[dict[str, Any]] | None = None,
                      allow_late: bool = False, status: str = "published",
                      notify_students: bool = True) -> dict[str, Any]:
    kind = kind if kind in ASSIGNMENT_KIND else "homework"
    title = (title or "").strip()[:80] or ASSIGNMENT_KIND[kind]
    content = (content or "").strip()[:2000]
    questions = _question_clean(questions or [])
    due = _now_iso(due_at)
    with accounts.connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls:
            raise ValueError("班级不存在")
        aid = _id("as")
        max_score = sum(q["points"] for q in questions) if questions else 100.0
        conn.execute(
            "INSERT INTO assignments (id, class_id, course_id, session_code, kind, title, content, "
            "due_at, status, allow_late, max_score, created_by, created_at, published_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (aid, class_id, course_id[:80], session_code[:16], kind, title, content,
             due, status if status in {"draft", "published", "closed"} else "published",
             1 if allow_late else 0, max_score, created_by, time.time(),
             time.time() if status == "published" else None),
        )
        for i, q in enumerate(questions):
            conn.execute(
                "INSERT INTO assignment_questions (id, assignment_id, seq, type, prompt, "
                "options_json, answer_json, points) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (_id("q"), aid, i, q["type"], q["prompt"],
                 json.dumps(q["options"], ensure_ascii=False),
                 json.dumps(q["answer"], ensure_ascii=False), q["points"]),
            )
    if notify_students and status == "published":
        notify(class_member_ids(class_id), "assignment", f"新{ASSIGNMENT_KIND[kind]}：{title}",
               content[:120], f"/portal?assignment={aid}")
    audit(created_by, f"create_{kind}", aid, title)
    return get_assignment(aid, created_by, "teacher") or {"id": aid, "title": title}


def assignment_from_homework(session: Any, hw: dict[str, Any], teacher_id: str) -> dict[str, Any]:
    """语音识别的作业发布后，落成可提交/可批改的平台作业。"""
    due = hw.get("due_date") or ""
    return create_assignment(
        session.class_id, session.course_id, session.code, "homework",
        hw.get("text") or "作业", hw.get("text") or "",
        due, teacher_id, questions=[], allow_late=True,
        notify_students=True,
    )


def _assignment_row(r: Any, role: str = "", user_id: str = "") -> dict[str, Any]:
    return {
        "id": r["id"], "class_id": r["class_id"], "course_id": r["course_id"],
        "session_code": r["session_code"], "kind": r["kind"],
        "kind_label": ASSIGNMENT_KIND.get(r["kind"], r["kind"]),
        "title": r["title"], "content": r["content"], "due_at": r["due_at"],
        "due_label": due_label(r["due_at"]),
        "status": r["status"], "allow_late": bool(r["allow_late"]),
        "max_score": r["max_score"], "created_by": r["created_by"],
        "created_at": r["created_at"],
    }


def list_assignments(user_id: str, role: str, class_id: str = "", course_id: str = "",
                     limit: int = 100) -> list[dict[str, Any]]:
    where, args = [], []
    if class_id:
        where.append("a.class_id=?")
        args.append(class_id)
    if course_id:
        where.append("a.course_id=?")
        args.append(course_id)
    if role == "student":
        where.append("a.class_id IN (SELECT class_id FROM class_members WHERE student_id=?)")
        where.append("a.status='published'")
        args.append(user_id)
    with accounts.connect() as conn:
        sql = ("SELECT a.*, c.name AS class_name, co.name AS course_name "
               "FROM assignments a LEFT JOIN classes c ON c.id=a.class_id "
               "LEFT JOIN courses co ON co.id=a.course_id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY a.created_at DESC LIMIT ?"
        rows = conn.execute(sql, (*args, max(1, min(limit, 200)))).fetchall()
        out = []
        for r in rows:
            item = _assignment_row(r, role, user_id)
            item["class_name"] = r["class_name"]
            item["course_name"] = r["course_name"]
            sub = conn.execute("SELECT * FROM submissions WHERE assignment_id=? AND student_id=?",
                               (r["id"], user_id)).fetchone()
            item["mine"] = submission_row(sub) if sub else None
            total = conn.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id=?",
                                 (r["id"],)).fetchone()[0]
            graded = conn.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id=? AND status='graded'",
                                  (r["id"],)).fetchone()[0]
            item["submission_count"] = total
            item["graded_count"] = graded
            out.append(item)
    return out


def submission_row(r: Any) -> dict[str, Any]:
    return {
        "id": r["id"], "assignment_id": r["assignment_id"], "student_id": r["student_id"],
        "content": r["content"], "attachment_name": r["attachment_name"],
        "status": r["status"], "score": r["score"], "feedback": r["feedback"],
        "submitted_at": r["submitted_at"], "graded_at": r["graded_at"],
        "answers": _json(r["answers_json"], {}),
    }


def get_assignment(assignment_id: str, user_id: str, role: str) -> dict[str, Any] | None:
    with accounts.connect() as conn:
        r = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not r:
            return None
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (r["class_id"],)).fetchone()
        if role == "teacher" and (not cls or cls["teacher_id"] != user_id):
            return None
        if role == "student":
            allowed = conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                                   (r["class_id"], user_id)).fetchone()
            if not allowed or r["status"] != "published":
                return None
        qs = conn.execute("SELECT * FROM assignment_questions WHERE assignment_id=? ORDER BY seq",
                          (assignment_id,)).fetchall()
        sub = conn.execute("SELECT * FROM submissions WHERE assignment_id=? AND student_id=?",
                           (assignment_id, user_id)).fetchone() if role == "student" else None
    item = _assignment_row(r)
    item["questions"] = [
        {"id": q["id"], "type": q["type"], "prompt": q["prompt"],
         "options": _json(q["options_json"], []), "points": q["points"],
         "answer": (_json(q["answer_json"], "") if role == "teacher" or r["status"] == "closed"
                    else None)}
        for q in qs
    ]
    item["mine"] = submission_row(sub) if sub else None
    return item


def _answer_equal(typ: str, expected: Any, actual: Any) -> bool:
    if typ == "multiple":
        exp = {str(x).strip() for x in (expected or [])}
        act = {str(x).strip() for x in (actual or [])} if isinstance(actual, list) else {str(actual).strip()}
        return exp == act
    return str(expected or "").strip().lower() == str(actual or "").strip().lower()


def submit_assignment(assignment_id: str, student_id: str, answers: Any = None,
                      content: str = "", attachment_name: str = "",
                      attachment_path: str = "") -> dict[str, Any]:
    with accounts.connect() as conn:
        a = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not a:
            raise ValueError("任务不存在")
        if a["status"] != "published":
            raise ValueError("这个任务没有开放提交")
        member = conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                              (a["class_id"], student_id)).fetchone()
        if not member:
            raise ValueError("你不在这个班级里")
        if a["due_at"] and float(a["due_at"]) < time.time() and not a["allow_late"]:
            raise ValueError("已经超过截止时间，不能补交")
        questions = conn.execute("SELECT * FROM assignment_questions WHERE assignment_id=? ORDER BY seq",
                                 (assignment_id,)).fetchall()
        answer_map = answers if isinstance(answers, dict) else {}
        if questions:
            for q in questions:
                val = answer_map.get(q["id"], answer_map.get(str(q["seq"])) if isinstance(answer_map, dict) else None)
                answer_map[q["id"]] = val
        total_score = 0.0
        all_auto = bool(questions)
        for q in questions:
            val = answer_map.get(q["id"])
            expected = _json(q["answer_json"], "")
            if q["type"] == "short":
                all_auto = False
            elif _answer_equal(q["type"], expected, val):
                total_score += float(q["points"])
        state = "graded" if all_auto and questions else "submitted"
        score = total_score if state == "graded" else None
        existing = conn.execute("SELECT 1 FROM submissions WHERE assignment_id=? AND student_id=?",
                                (assignment_id, student_id)).fetchone()
        if existing:
            raise ValueError("你已经提交过，老师退回后才能重交")
        sid = _id("sub")
        conn.execute(
            "INSERT INTO submissions (id, assignment_id, student_id, answers_json, content, "
            "attachment_name, attachment_path, status, score, submitted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, assignment_id, student_id, json.dumps(answer_map, ensure_ascii=False),
             content[:4000], attachment_name[:120], attachment_path[:300], state, score, time.time()),
        )
        arow = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
    if arow["session_code"]:
        pass
    notify([arow["created_by"]], "submission", f"收到提交：{arow['title']}",
           "有学生提交了任务，等待批改" if state != "graded" else "系统已自动判分",
           f"/portal?assignment={assignment_id}")
    return {"ok": True, "submission_id": sid, "status": state, "score": score}


def list_submissions(assignment_id: str, teacher_id: str) -> list[dict[str, Any]]:
    with accounts.connect() as conn:
        a = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not a:
            raise ValueError("任务不存在")
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (a["class_id"],)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以查看提交")
        rows = conn.execute(
            "SELECT s.*, u.display_name, u.username FROM submissions s "
            "JOIN users u ON u.id=s.student_id WHERE s.assignment_id=? ORDER BY s.submitted_at",
            (assignment_id,),
        ).fetchall()
        members = conn.execute(
            "SELECT u.id, u.display_name, u.username FROM class_members m JOIN users u ON u.id=m.student_id "
            "WHERE m.class_id=? ORDER BY u.display_name", (a["class_id"],)
        ).fetchall()
    out = []
    submitted = {r["student_id"]: r for r in rows}
    for m in members:
        s = submitted.get(m["id"])
        out.append({
            "student_id": m["id"], "display_name": m["display_name"], "username": m["username"],
            "submission": submission_row(s) if s else None,
        })
    return out


def grade_submission(assignment_id: str, student_id: str, teacher_id: str,
                     score: float, feedback: str = "") -> dict[str, Any]:
    with accounts.connect() as conn:
        a = conn.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()
        if not a:
            raise ValueError("任务不存在")
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (a["class_id"],)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以批改")
        sub = conn.execute("SELECT * FROM submissions WHERE assignment_id=? AND student_id=?",
                           (assignment_id, student_id)).fetchone()
        if not sub:
            raise ValueError("这个学生还没提交")
        conn.execute("UPDATE submissions SET status='graded', score=?, feedback=?, graded_at=?, graded_by=? "
                     "WHERE id=?",
                     (max(0.0, float(score)), feedback[:500], time.time(), teacher_id, sub["id"]))
    notify([student_id], "grade", f"成绩已发布：{a['title']}",
           f"得分 {score:g} / {a['max_score']:g}", f"/portal?assignment={assignment_id}")
    audit(teacher_id, "grade", assignment_id, f"{student_id} {score}")
    return {"ok": True}


def assignment_csv(assignment_id: str, teacher_id: str) -> str:
    rows = list_submissions(assignment_id, teacher_id)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["姓名", "用户名", "状态", "得分", "提交时间", "评语"])
    for r in rows:
        s = r["submission"]
        w.writerow([r["display_name"], r["username"],
                    s["status"] if s else "未交",
                    s["score"] if s and s["score"] is not None else "",
                    datetime.fromtimestamp(s["submitted_at"]).strftime("%Y-%m-%d %H:%M") if s else "",
                    s["feedback"] if s else ""])
    return out.getvalue()


# ---------------------------------------------------------------- 排课
def create_plan(class_id: str, course_id: str, title: str, scheduled_at: Any,
                duration_min: int, room: str, teacher_id: str) -> dict[str, Any]:
    when = _now_iso(scheduled_at)
    if not when:
        raise ValueError("排课时间不正确")
    with accounts.connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        course = conn.execute("SELECT * FROM courses WHERE id=? AND class_id=?", (course_id, class_id)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id or not course:
            raise ValueError("只有班级创建者可以排课")
        pid = _id("p")
        conn.execute(
            "INSERT INTO plans (id, class_id, course_id, title, scheduled_at, duration_min, room, "
            "status, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
            (pid, class_id, course_id, (title or course["name"])[:80], when,
             max(10, min(int(duration_min or 45), 300)), room[:40], teacher_id, time.time()),
        )
    audit(teacher_id, "create_plan", pid, f"{title} {due_label(when)}")
    return {"id": pid, "class_id": class_id, "course_id": course_id, "title": title,
            "scheduled_at": when, "duration_min": duration_min, "room": room, "status": "planned"}


def list_plans(class_id: str = "", course_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
    where, args = [], []
    if class_id:
        where.append("p.class_id=?"); args.append(class_id)
    if course_id:
        where.append("p.course_id=?"); args.append(course_id)
    with accounts.connect() as conn:
        sql = ("SELECT p.*, c.name AS class_name, co.name AS course_name FROM plans p "
               "LEFT JOIN classes c ON c.id=p.class_id LEFT JOIN courses co ON co.id=p.course_id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY p.scheduled_at ASC LIMIT ?"
        rows = conn.execute(sql, (*args, max(1, min(limit, 200)))).fetchall()
    return [{"id": r["id"], "class_id": r["class_id"], "course_id": r["course_id"],
             "title": r["title"], "scheduled_at": r["scheduled_at"],
             "time_label": due_label(r["scheduled_at"]), "duration_min": r["duration_min"],
             "room": r["room"], "status": r["status"], "session_code": r["session_code"],
             "class_name": r["class_name"], "course_name": r["course_name"]} for r in rows]


def attach_plan_session(plan_id: str, session_code: str) -> None:
    if not plan_id:
        return
    with accounts.connect() as conn:
        conn.execute("UPDATE plans SET status='started', session_code=? WHERE id=?",
                     (session_code, plan_id))


def delete_plan(plan_id: str, teacher_id: str) -> None:
    with accounts.connect() as conn:
        row = conn.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise ValueError("排课不存在")
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (row["class_id"],)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以删除排课")
        conn.execute("DELETE FROM plans WHERE id=?", (plan_id,))


# ---------------------------------------------------------------- 考勤
def mark_attendance(session_code: str, student_id: str, name: str, status: str,
                    note: str, actor_id: str) -> dict[str, Any]:
    if status not in STATUS_LABEL:
        raise ValueError("考勤状态不正确")
    with accounts.connect() as conn:
        conn.execute(
            "INSERT INTO attendance_marks (session_code, student_id, name, status, note, updated_by, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(session_code, student_id) DO UPDATE SET status=excluded.status, "
            "note=excluded.note, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (session_code, student_id, name[:24], status, note[:120], actor_id, time.time()),
        )
    return {"student_id": student_id, "name": name, "status": status, "label": STATUS_LABEL[status]}


def attendance_recent(class_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with accounts.connect() as conn:
        rows = conn.execute(
            "SELECT a.*, s.title, s.started_at FROM attendance_marks a "
            "JOIN course_sessions s ON s.session_code=a.session_code "
            "WHERE s.class_id=? ORDER BY a.updated_at DESC LIMIT ?",
            (class_id, max(1, min(limit, 100))),
        ).fetchall()
    return [{"session_code": r["session_code"], "title": r["title"], "student_id": r["student_id"],
             "name": r["name"], "status": r["status"], "label": STATUS_LABEL.get(r["status"], r["status"]),
             "note": r["note"], "updated_at": r["updated_at"]} for r in rows]


# ---------------------------------------------------------------- 审批 / 学员统计
def class_student_stats(class_id: str) -> list[dict[str, Any]]:
    with accounts.connect() as conn:
        members = conn.execute(
            "SELECT u.id, u.display_name, u.username FROM class_members m JOIN users u ON u.id=m.student_id "
            "WHERE m.class_id=? ORDER BY u.display_name", (class_id,)
        ).fetchall()
        total_sessions = conn.execute("SELECT COUNT(*) FROM course_sessions WHERE class_id=?",
                                       (class_id,)).fetchone()[0]
        assignments = conn.execute("SELECT id FROM assignments WHERE class_id=?", (class_id,)).fetchall()
        aids = [r["id"] for r in assignments]
        out = []
        for m in members:
            attended = conn.execute(
                "SELECT COUNT(*) FROM attendance_marks a JOIN course_sessions s ON s.session_code=a.session_code "
                "WHERE s.class_id=? AND a.student_id=? AND a.status IN ('present','late')",
                (class_id, m["id"]),
            ).fetchone()[0]
            late = conn.execute(
                "SELECT COUNT(*) FROM attendance_marks a JOIN course_sessions s ON s.session_code=a.session_code "
                "WHERE s.class_id=? AND a.student_id=? AND a.status='late'",
                (class_id, m["id"]),
            ).fetchone()[0]
            absent = conn.execute(
                "SELECT COUNT(*) FROM attendance_marks a JOIN course_sessions s ON s.session_code=a.session_code "
                "WHERE s.class_id=? AND a.student_id=? AND a.status='absent'",
                (class_id, m["id"]),
            ).fetchone()[0]
            submitted = 0
            graded = 0
            avg = None
            scores = []
            for aid in aids:
                sub = conn.execute("SELECT * FROM submissions WHERE assignment_id=? AND student_id=?",
                                   (aid, m["id"])).fetchone()
                if sub:
                    submitted += 1
                    if sub["status"] == "graded" and sub["score"] is not None:
                        graded += 1
                        scores.append(float(sub["score"]))
            if scores:
                avg = round(sum(scores) / len(scores), 1)
            out.append({"id": m["id"], "name": m["display_name"], "username": m["username"],
                        "attendance": attended, "sessions": total_sessions,
                        "present": attended, "late": late, "absent": absent,
                        "attendance_rate": round(100 * attended / total_sessions) if total_sessions else 0,
                        "assignments": len(aids), "submitted": submitted, "graded": graded,
                        "avg_score": avg})
    return out


def admin_create_user(actor_id: str, username: str, password: str, role: str,
                      display_name: str = "") -> dict[str, Any]:
    role = role if role in accounts.ROLES else "student"
    username = (username or "").strip()[:32]
    if not username or len(password or "") < 6:
        raise ValueError("用户名不能为空，密码至少 6 位")
    with accounts.connect() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError("用户名已存在")
        uid = _id("u")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, display_name, created_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active')",
            (uid, username, accounts._hash(password, secrets.token_hex(16)),
             role, (display_name or username)[:24], time.time()),
        )
    audit(actor_id, "admin_create_user", uid, f"{username} {role}")
    return {"id": uid, "username": username, "role": role}


def admin_update_user(actor_id: str, user_id: str, status: str = "", role: str = "",
                      display_name: str = "") -> dict[str, Any]:
    with accounts.connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise ValueError("用户不存在")
        if status and status not in {"active", "disabled"}:
            raise ValueError("状态不正确")
        if status == "disabled" and user_id == actor_id:
            raise ValueError("不能停用当前登录的管理员账号")
        if status == "disabled" and row["role"] == "admin":
            raise ValueError("不能停用管理员账号")
        if role and role not in accounts.ROLES:
            raise ValueError("角色不正确")
        if role and row["role"] == "admin" and role != "admin":
            raise ValueError("不能把管理员改成其他角色")
        conn.execute(
            "UPDATE users SET status=COALESCE(NULLIF(?,''), status), "
            "role=COALESCE(NULLIF(?,''), role), display_name=COALESCE(NULLIF(?,''), display_name) "
            "WHERE id=?", (status, role, display_name[:24], user_id),
        )
    audit(actor_id, "admin_update_user", user_id, f"{status} {role}")
    return {"ok": True}


def audit_rows(limit: int = 100) -> list[dict[str, Any]]:
    with accounts.connect() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?",
                            (max(1, min(limit, 300)),)).fetchall()
        users = {r["id"]: r["display_name"] for r in conn.execute("SELECT id, display_name FROM users")}
    return [{"id": r["id"], "actor": users.get(r["actor_id"], r["actor_id"]),
             "action": r["action"], "target": r["target"], "detail": r["detail"],
             "created_at": r["created_at"]} for r in rows]
