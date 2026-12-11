"""账号、班级、课程、课表与课程知识库。

这一层是“平台”而不是“一节课”：一节课仍然是 store.Session，但会被挂到
班级 → 课程 → 课次下面。老课堂没有这些字段时照旧能打开，不影响历史数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import textproc
from .config import DATA_DIR

DB_PATH = Path(os.environ.get("CLASSROOM_DB") or (DATA_DIR / "classroom.db"))
PBKDF2_ITER = 210_000
TOKEN_DAYS = 7
ROLES = {"student", "teacher", "admin"}
ROLE_LABEL = {"student": "学生", "teacher": "教师", "admin": "管理员"}


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL,
    display_name  TEXT NOT NULL,
    created_at    REAL NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token      TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_tokens_user ON auth_tokens(user_id);
CREATE TABLE IF NOT EXISTS classes (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    invite_code TEXT NOT NULL UNIQUE,
    teacher_id  TEXT NOT NULL,
    term        TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS class_members (
    class_id  TEXT NOT NULL,
    student_id TEXT NOT NULL,
    joined_at REAL NOT NULL,
    PRIMARY KEY (class_id, student_id)
);
CREATE TABLE IF NOT EXISTS courses (
    id         TEXT PRIMARY KEY,
    class_id   TEXT NOT NULL,
    name       TEXT NOT NULL,
    schedule   TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS course_sessions (
    id           TEXT PRIMARY KEY,
    course_id    TEXT NOT NULL,
    class_id     TEXT NOT NULL,
    session_code TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'lecture',
    started_at   REAL NOT NULL,
    ended_at     REAL
);
CREATE INDEX IF NOT EXISTS course_sessions_course ON course_sessions(course_id, started_at DESC);
CREATE TABLE IF NOT EXISTS knowledge_docs (
    id          TEXT PRIMARY KEY,
    course_id   TEXT NOT NULL,
    title       TEXT NOT NULL,
    content     TEXT NOT NULL,
    uploaded_by TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id        TEXT PRIMARY KEY,
    doc_id    TEXT NOT NULL,
    course_id TEXT NOT NULL,
    seq       INTEGER NOT NULL,
    text      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS knowledge_chunks_course ON knowledge_chunks(course_id);
CREATE TABLE IF NOT EXISTS join_tickets (
    token        TEXT PRIMARY KEY,
    session_code TEXT NOT NULL,
    student_id   TEXT NOT NULL,
    name         TEXT NOT NULL,
    expires_at   REAL NOT NULL
);

-- 以下为平台扩展：作业/测验、通知、排课、考勤、审批与审计
CREATE TABLE IF NOT EXISTS join_requests (
    id          TEXT PRIMARY KEY,
    class_id    TEXT NOT NULL,
    student_id  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    created_at  REAL NOT NULL,
    decided_at  REAL,
    decided_by  TEXT,
    UNIQUE(class_id, student_id)
);
CREATE INDEX IF NOT EXISTS join_requests_class ON join_requests(class_id, status);

CREATE TABLE IF NOT EXISTS notifications (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    link        TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    read_at     REAL
);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assignments (
    id            TEXT PRIMARY KEY,
    class_id      TEXT NOT NULL,
    course_id     TEXT NOT NULL DEFAULT '',
    session_code  TEXT NOT NULL DEFAULT '',
    kind          TEXT NOT NULL DEFAULT 'homework',
    title         TEXT NOT NULL,
    content       TEXT NOT NULL DEFAULT '',
    due_at        REAL,
    status        TEXT NOT NULL DEFAULT 'published',
    allow_late    INTEGER NOT NULL DEFAULT 0,
    max_score     REAL NOT NULL DEFAULT 100,
    created_by    TEXT NOT NULL,
    created_at    REAL NOT NULL,
    published_at  REAL,
    closed_at     REAL
);
CREATE INDEX IF NOT EXISTS assignments_class ON assignments(class_id, created_at DESC);
CREATE INDEX IF NOT EXISTS assignments_course ON assignments(course_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assignment_questions (
    id            TEXT PRIMARY KEY,
    assignment_id TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    type          TEXT NOT NULL DEFAULT 'single',
    prompt        TEXT NOT NULL,
    options_json  TEXT NOT NULL DEFAULT '[]',
    answer_json   TEXT NOT NULL DEFAULT '""',
    points        REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS assignment_questions_a ON assignment_questions(assignment_id, seq);

CREATE TABLE IF NOT EXISTS submissions (
    id              TEXT PRIMARY KEY,
    assignment_id   TEXT NOT NULL,
    student_id      TEXT NOT NULL,
    answers_json    TEXT NOT NULL DEFAULT '{}',
    content         TEXT NOT NULL DEFAULT '',
    attachment_name TEXT NOT NULL DEFAULT '',
    attachment_path TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'submitted',
    score           REAL,
    feedback        TEXT NOT NULL DEFAULT '',
    submitted_at    REAL NOT NULL,
    graded_at       REAL,
    graded_by       TEXT,
    UNIQUE(assignment_id, student_id)
);
CREATE INDEX IF NOT EXISTS submissions_assignment ON submissions(assignment_id);

CREATE TABLE IF NOT EXISTS plans (
    id            TEXT PRIMARY KEY,
    class_id      TEXT NOT NULL,
    course_id     TEXT NOT NULL,
    title         TEXT NOT NULL,
    scheduled_at  REAL NOT NULL,
    duration_min  INTEGER NOT NULL DEFAULT 45,
    room          TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'planned',
    session_code  TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL,
    created_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS plans_class ON plans(class_id, scheduled_at);

CREATE TABLE IF NOT EXISTS attendance_marks (
    session_code TEXT NOT NULL,
    student_id   TEXT NOT NULL,
    name         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'present',
    note         TEXT NOT NULL DEFAULT '',
    updated_by   TEXT NOT NULL DEFAULT '',
    updated_at   REAL NOT NULL,
    PRIMARY KEY (session_code, student_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          TEXT PRIMARY KEY,
    actor_id    TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_log_time ON audit_log(created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """SQLite 的 CREATE TABLE IF NOT EXISTS 不会补旧列，这里做一次轻量迁移。"""
    wanted = {
        "classes": {
            "status": "TEXT NOT NULL DEFAULT 'active'",
            "join_mode": "TEXT NOT NULL DEFAULT 'open'",
            "description": "TEXT NOT NULL DEFAULT ''",
            "invite_expires_at": "REAL",
        },
        "course_sessions": {
            "scheduled_at": "REAL",
            "duration_min": "INTEGER NOT NULL DEFAULT 45",
            "status": "TEXT NOT NULL DEFAULT 'live'",
            "plan_id": "TEXT NOT NULL DEFAULT ''",
        },
    }
    for table, cols in wanted.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in cols.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _ensure_columns(conn)
    return conn


def _hash(password: str, salt: str) -> str:
    raw = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                              salt.encode("utf-8"), PBKDF2_ITER)
    return f"pbkdf2_sha256${PBKDF2_ITER}${salt}${raw.hex()}"


def _verify(password: str, stored: str) -> bool:
    try:
        algo, it, salt, digest = stored.split("$", 3)
        raw = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                  salt.encode("utf-8"), int(it))
        return secrets.compare_digest(raw.hex(), digest)
    except (ValueError, TypeError):
        return False


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _public_user(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"], "username": row["username"], "role": row["role"],
        "role_label": ROLE_LABEL.get(row["role"], row["role"]),
        "display_name": row["display_name"], "status": row["status"],
    }


def bootstrap_admin() -> None:
    """首次启动建一个管理员；密码可用环境变量覆盖。"""
    with connect() as conn:
        exist = conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone()
        if exist:
            return
        username = (os.environ.get("CLASSROOM_ADMIN_USER") or "admin").strip()[:32]
        password = os.environ.get("CLASSROOM_ADMIN_PASSWORD") or "admin123"
        uid = _new_id("u")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, display_name, created_at) "
            "VALUES (?, ?, ?, 'admin', ?, ?)",
            (uid, username, _hash(password, secrets.token_hex(16)), "管理员", time.time()),
        )
        print(f"[账号] 已创建管理员 {username}（默认密码请尽快修改）")


def register(username: str, password: str, role: str, display_name: str = "") -> dict[str, Any]:
    username = (username or "").strip()[:32]
    display_name = (display_name or username).strip()[:24]
    role = (role or "student").strip()
    if role not in {"student", "teacher"}:
        raise ValueError("只能注册学生或教师账号")
    if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fa5]{2,24}", username):
        raise ValueError("用户名需 2–24 位中英文、数字或下划线")
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")
    with connect() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError("这个用户名已经注册")
        uid = _new_id("u")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, display_name, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (uid, username, _hash(password, secrets.token_hex(16)), role, display_name, time.time()),
        )
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    token = issue_token(uid)
    return {"token": token, "user": _public_user(row)}


def login(username: str, password: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=? AND status='active'",
                           ((username or "").strip()[:32],)).fetchone()
    if not row or not _verify(password, row["password_hash"]):
        return None
    return {"token": issue_token(row["id"]), "user": _public_user(row)}


def issue_token(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with connect() as conn:
        conn.execute("DELETE FROM auth_tokens WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO auth_tokens (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                     (token, user_id, now, now + TOKEN_DAYS * 86400))
    return token


def logout(token: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM auth_tokens WHERE token=?", (token,))


def user_from_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT u.* FROM auth_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token=? AND t.expires_at>? AND u.status='active'",
            (token, time.time()),
        ).fetchone()
    return _public_user(row) if row else None


def change_password(user_id: str, old: str, new: str) -> None:
    if len(new or "") < 6:
        raise ValueError("新密码至少 6 位")
    with connect() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not _verify(old, row["password_hash"]):
            raise ValueError("原密码不对")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                     (_hash(new, secrets.token_hex(16)), user_id))


def _invite_code(conn: sqlite3.Connection) -> str:
    for _ in range(30):
        code = f"{secrets.randbelow(900000) + 100000}"
        if not conn.execute("SELECT 1 FROM classes WHERE invite_code=?", (code,)).fetchone():
            return code
    raise RuntimeError("生成班级邀请码失败")


def create_class(teacher_id: str, name: str, term: str = "", join_mode: str = "open",
                 description: str = "", invite_expires_at: float | None = None) -> dict[str, Any]:
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("班级名称不能为空")
    join_mode = join_mode if join_mode in {"open", "approval"} else "open"
    with connect() as conn:
        cid = _new_id("c")
        code = _invite_code(conn)
        conn.execute(
            "INSERT INTO classes (id, name, invite_code, teacher_id, term, created_at, "
            "status, join_mode, description, invite_expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (cid, name, code, teacher_id, (term or "").strip()[:20], time.time(),
             join_mode, (description or "").strip()[:200], invite_expires_at),
        )
    return get_class(cid, teacher_id, "teacher") or {}


def get_class(class_id: str, viewer_id: str = "", viewer_role: str = "") -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not row:
            return None
        if viewer_role == "teacher" and viewer_id != row["teacher_id"]:
            return None
        if viewer_role == "student":
            member = conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                                  (class_id, viewer_id)).fetchone()
            if not member:
                return None
        teacher = conn.execute("SELECT * FROM users WHERE id=?", (row["teacher_id"],)).fetchone()
        members = conn.execute(
            "SELECT u.id, u.username, u.display_name, m.joined_at FROM class_members m "
            "JOIN users u ON u.id=m.student_id WHERE m.class_id=? ORDER BY m.joined_at",
            (class_id,),
        ).fetchall()
        courses = conn.execute("SELECT * FROM courses WHERE class_id=? ORDER BY created_at DESC",
                               (class_id,)).fetchall()
        pending = conn.execute(
            "SELECT r.id, r.created_at, u.id AS student_id, u.username, u.display_name "
            "FROM join_requests r JOIN users u ON u.id=r.student_id "
            "WHERE r.class_id=? AND r.status='pending' ORDER BY r.created_at",
            (class_id,),
        ).fetchall()
    return {
        "id": row["id"], "name": row["name"], "invite_code": row["invite_code"],
        "term": row["term"], "teacher_id": row["teacher_id"],
        "teacher": teacher["display_name"] if teacher else "教师",
        "created_at": row["created_at"],
        "status": row["status"] if "status" in row.keys() else "active",
        "join_mode": row["join_mode"] if "join_mode" in row.keys() else "open",
        "description": row["description"] if "description" in row.keys() else "",
        "invite_expires_at": row["invite_expires_at"] if "invite_expires_at" in row.keys() else None,
        "members": [{"id": m["id"], "username": m["username"],
                     "display_name": m["display_name"], "joined_at": m["joined_at"]} for m in members],
        "pending_requests": [
            {"id": r["id"], "student_id": r["student_id"], "username": r["username"],
             "display_name": r["display_name"], "created_at": r["created_at"]}
            for r in pending
        ],
        "courses": [_course_row(c) for c in courses],
    }


def _course_row(row: sqlite3.Row) -> dict[str, Any]:
    try:
        schedule = json.loads(row["schedule"] or "[]")
    except ValueError:
        schedule = []
    return {"id": row["id"], "class_id": row["class_id"], "name": row["name"],
            "schedule": schedule if isinstance(schedule, list) else [],
            "created_at": row["created_at"]}


def join_class(student_id: str, invite_code: str) -> dict[str, Any]:
    code = (invite_code or "").strip()[:6]
    with connect() as conn:
        row = conn.execute("SELECT * FROM classes WHERE invite_code=?", (code,)).fetchone()
        if not row:
            raise ValueError("班级邀请码不对")
        if row["status"] != "active":
            raise ValueError("这个班级已归档，暂不能加入")
        expires = row["invite_expires_at"] if "invite_expires_at" in row.keys() else None
        if expires and float(expires) < time.time():
            raise ValueError("班级邀请码已过期，请让老师重新生成")
        member = conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                              (row["id"], student_id)).fetchone()
        if member:
            return get_class(row["id"], student_id, "student") or {}
        if (row["join_mode"] if "join_mode" in row.keys() else "open") == "approval":
            conn.execute(
                "INSERT INTO join_requests (id, class_id, student_id, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?) "
                "ON CONFLICT(class_id, student_id) DO UPDATE SET status='pending', created_at=excluded.created_at",
                (_new_id("jr"), row["id"], student_id, time.time()),
            )
            return {"pending": True, "class_id": row["id"], "name": row["name"],
                    "message": "已提交加入申请，等老师通过"}
        conn.execute("INSERT OR IGNORE INTO class_members (class_id, student_id, joined_at) "
                     "VALUES (?, ?, ?)", (row["id"], student_id, time.time()))
    return get_class(row["id"], student_id, "student") or {}


def decide_join_request(class_id: str, request_id: str, teacher_id: str,
                        approve: bool) -> dict[str, Any]:
    with connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以审批")
        req = conn.execute("SELECT * FROM join_requests WHERE id=? AND class_id=?",
                           (request_id, class_id)).fetchone()
        if not req:
            raise ValueError("申请不存在")
        status = "approved" if approve else "rejected"
        conn.execute("UPDATE join_requests SET status=?, decided_at=?, decided_by=? WHERE id=?",
                     (status, time.time(), teacher_id, request_id))
        if approve:
            conn.execute("INSERT OR IGNORE INTO class_members (class_id, student_id, joined_at) "
                         "VALUES (?, ?, ?)", (class_id, req["student_id"], time.time()))
    return {"ok": True, "status": status, "student_id": req["student_id"]}


def remove_member(class_id: str, student_id: str, teacher_id: str) -> None:
    with connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以移除成员")
        conn.execute("DELETE FROM class_members WHERE class_id=? AND student_id=?",
                     (class_id, student_id))
        conn.execute("DELETE FROM join_requests WHERE class_id=? AND student_id=?",
                     (class_id, student_id))


def leave_class(class_id: str, student_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM class_members WHERE class_id=? AND student_id=?",
                     (class_id, student_id))


def archive_class(class_id: str, teacher_id: str) -> None:
    with connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以归档")
        conn.execute("UPDATE classes SET status='archived' WHERE id=?", (class_id,))


def rotate_invite(class_id: str, teacher_id: str, expires_days: int = 0) -> dict[str, Any]:
    with connect() as conn:
        cls = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not cls or cls["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以更新邀请码")
        code = _invite_code(conn)
        expires = time.time() + expires_days * 86400 if expires_days > 0 else None
        conn.execute("UPDATE classes SET invite_code=?, invite_expires_at=? WHERE id=?",
                     (code, expires, class_id))
    return {"invite_code": code, "invite_expires_at": expires}


def list_classes(user_id: str, role: str) -> list[dict[str, Any]]:
    with connect() as conn:
        if role == "teacher":
            rows = conn.execute("SELECT id FROM classes WHERE teacher_id=? ORDER BY created_at DESC",
                                (user_id,)).fetchall()
        elif role == "admin":
            rows = conn.execute("SELECT id FROM classes ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT c.id FROM classes c JOIN class_members m ON m.class_id=c.id "
                "WHERE m.student_id=? ORDER BY c.created_at DESC", (user_id,)
            ).fetchall()
    out = []
    for row in rows:
        detail = get_class(row["id"], user_id, role)
        if detail:
            out.append(detail)
    return out


def create_course(class_id: str, teacher_id: str, name: str,
                  schedule: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("课程名称不能为空")
    clean = []
    for item in (schedule or [])[:30]:
        if not isinstance(item, dict):
            continue
        clean.append({
            "weekday": str(item.get("weekday") or "")[:8],
            "start": str(item.get("start") or "")[:8],
            "end": str(item.get("end") or "")[:8],
            "room": str(item.get("room") or "")[:24],
        })
    with connect() as conn:
        owner = conn.execute("SELECT teacher_id FROM classes WHERE id=?", (class_id,)).fetchone()
        if not owner or owner["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以添加课程")
        cid = _new_id("co")
        conn.execute("INSERT INTO courses (id, class_id, name, schedule, created_at) VALUES (?, ?, ?, ?, ?)",
                     (cid, class_id, name, json.dumps(clean, ensure_ascii=False), time.time()))
        row = conn.execute("SELECT * FROM courses WHERE id=?", (cid,)).fetchone()
    return _course_row(row)


def get_course(course_id: str, viewer_id: str = "", viewer_role: str = "") -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
        if not row:
            return None
        class_row = conn.execute("SELECT * FROM classes WHERE id=?", (row["class_id"],)).fetchone()
        if not class_row:
            return None
        if viewer_role == "teacher" and viewer_id != class_row["teacher_id"]:
            return None
        if viewer_role == "student":
            member = conn.execute("SELECT 1 FROM class_members WHERE class_id=? AND student_id=?",
                                  (row["class_id"], viewer_id)).fetchone()
            if not member:
                return None
    course = _course_row(row)
    course["class_name"] = class_row["name"]
    course["teacher_id"] = class_row["teacher_id"]
    course["invite_code"] = class_row["invite_code"]
    return course


def list_courses(class_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM courses WHERE class_id=? ORDER BY created_at DESC",
                            (class_id,)).fetchall()
    return [_course_row(r) for r in rows]


def create_course_session(course_id: str, kind: str, title: str, code: str) -> dict[str, Any]:
    with connect() as conn:
        course = conn.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
        if not course:
            raise ValueError("课程不存在")
        sid = _new_id("cs")
        conn.execute(
            "INSERT INTO course_sessions (id, course_id, class_id, session_code, title, kind, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sid, course_id, course["class_id"], code, title[:60], kind, time.time()),
        )
    return {"id": sid, "session_code": code, "course_id": course_id,
            "class_id": course["class_id"], "kind": kind, "title": title}


def end_course_session(code: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE course_sessions SET ended_at=? WHERE session_code=? AND ended_at IS NULL",
                     (time.time(), code))


def course_sessions(course_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM course_sessions WHERE course_id=? ORDER BY started_at DESC", (course_id,)
        ).fetchall()
    return [{"id": r["id"], "session_code": r["session_code"], "title": r["title"],
             "kind": r["kind"], "class_id": r["class_id"], "started_at": r["started_at"],
             "ended_at": r["ended_at"]} for r in rows]


def issue_join_ticket(session_code: str, student_id: str, name: str) -> str:
    token = secrets.token_urlsafe(24)
    with connect() as conn:
        conn.execute("DELETE FROM join_tickets WHERE expires_at < ?", (time.time(),))
        conn.execute("INSERT INTO join_tickets (token, session_code, student_id, name, expires_at) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (token, session_code, student_id, name[:24], time.time() + 12 * 3600))
    return token


def verify_join_ticket(token: str, session_code: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM join_tickets WHERE token=? AND session_code=? AND expires_at>?",
            (token, session_code, time.time()),
        ).fetchone()
    return {"student_id": row["student_id"], "name": row["name"]} if row else None


def add_knowledge(course_id: str, title: str, content: str, teacher_id: str) -> dict[str, Any]:
    content = (content or "").strip()
    if len(content) < 20:
        raise ValueError("知识库内容太短")
    with connect() as conn:
        doc_id = _new_id("kd")
        conn.execute("INSERT INTO knowledge_docs (id, course_id, title, content, uploaded_by, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (doc_id, course_id, title[:80], content[:200000], teacher_id, time.time()))
        chunks = _chunks(content)
        for i, text in enumerate(chunks):
            conn.execute("INSERT INTO knowledge_chunks (id, doc_id, course_id, seq, text) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (_new_id("kc"), doc_id, course_id, i, text))
    return {"id": doc_id, "title": title[:80], "chunks": len(chunks)}


def _chunks(text: str) -> list[str]:
    text = re.sub(r"\r\n?", "\n", text)
    parts = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])", text) if p.strip()]
    out, buf = [], ""
    for part in parts:
        if len(buf) + len(part) <= 520:
            buf += ("\n" if buf else "") + part
        else:
            if buf:
                out.append(buf)
            buf = part[:520]
    if buf:
        out.append(buf)
    return out[:400]


def list_knowledge(course_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT d.id, d.title, d.created_at, COUNT(c.id) AS chunks "
            "FROM knowledge_docs d LEFT JOIN knowledge_chunks c ON c.doc_id=d.id "
            "WHERE d.course_id=? GROUP BY d.id ORDER BY d.created_at DESC", (course_id,)
        ).fetchall()
    return [{"id": r["id"], "title": r["title"], "created_at": r["created_at"],
             "chunks": r["chunks"]} for r in rows]


def delete_knowledge(course_id: str, doc_id: str, teacher_id: str) -> None:
    with connect() as conn:
        row = conn.execute("SELECT id FROM knowledge_docs WHERE id=? AND course_id=?",
                           (doc_id, course_id)).fetchone()
        if not row:
            raise ValueError("知识库文档不存在")
        conn.execute("DELETE FROM knowledge_chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM knowledge_docs WHERE id=?", (doc_id,))


def reindex_knowledge(course_id: str, doc_id: str, teacher_id: str) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT id, title, content FROM knowledge_docs "
                           "WHERE id=? AND course_id=?", (doc_id, course_id)).fetchone()
        if not row:
            raise ValueError("知识库文档不存在")
        conn.execute("DELETE FROM knowledge_chunks WHERE doc_id=?", (doc_id,))
        chunks = _chunks(row["content"])
        for i, text in enumerate(chunks):
            conn.execute("INSERT INTO knowledge_chunks (id, doc_id, course_id, seq, text) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (_new_id("kc"), doc_id, course_id, i, text))
    return {"id": doc_id, "title": row["title"], "chunks": len(chunks)}


def update_class(class_id: str, teacher_id: str, join_mode: str = "",
                 description: str = "") -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM classes WHERE id=?", (class_id,)).fetchone()
        if not row or row["teacher_id"] != teacher_id:
            raise ValueError("只有班级创建者可以修改")
        if join_mode in {"open", "approval"}:
            conn.execute("UPDATE classes SET join_mode=? WHERE id=?", (join_mode, class_id))
        if description:
            conn.execute("UPDATE classes SET description=? WHERE id=?",
                         (description[:200], class_id))
    return get_class(class_id, teacher_id, "teacher")


def search_knowledge(course_id: str, query: str, top_k: int = 3) -> list[dict[str, Any]]:
    """轻量检索：字面相似度 + 关键词覆盖；够用、可解释、无需额外向量服务。"""
    if not course_id or not query.strip():
        return []
    with connect() as conn:
        rows = conn.execute(
            "SELECT c.text, d.title, d.id AS doc_id FROM knowledge_chunks c "
            "JOIN knowledge_docs d ON d.id=c.doc_id WHERE c.course_id=? LIMIT 500",
            (course_id,),
        ).fetchall()
    scored = []
    q = query.strip()
    for row in rows:
        text = row["text"]
        score = textproc.similarity(q, text)
        # 命中课堂里的专有词也加分，避免长段落被短句压住
        for term in re.findall(r"[A-Za-z0-9\u4e00-\u9fa5]{2,8}", q)[:20]:
            if term in text:
                score += 0.04
        if score >= 0.16:
            scored.append((round(min(score, 1.0), 3), row))
    scored.sort(key=lambda x: -x[0])
    return [{"doc_id": row["doc_id"], "title": row["title"], "text": row["text"],
             "score": score} for score, row in scored[:top_k]]


def dashboard(scope: str, target_id: str) -> dict[str, Any]:
    """班级/课程看板只做统计，不把课堂全文塞进列表。"""
    with connect() as conn:
        if scope == "class":
            cls = conn.execute("SELECT * FROM classes WHERE id=?", (target_id,)).fetchone()
            if not cls:
                return {}
            member_count = conn.execute("SELECT COUNT(*) FROM class_members WHERE class_id=?",
                                        (target_id,)).fetchone()[0]
            course_count = conn.execute("SELECT COUNT(*) FROM courses WHERE class_id=?",
                                        (target_id,)).fetchone()[0]
            rows = conn.execute("SELECT * FROM course_sessions WHERE class_id=? ORDER BY started_at DESC",
                                (target_id,)).fetchall()
            name = cls["name"]
        else:
            course = conn.execute("SELECT * FROM courses WHERE id=?", (target_id,)).fetchone()
            if not course:
                return {}
            member_count = conn.execute("SELECT COUNT(*) FROM class_members WHERE class_id=?",
                                        (course["class_id"],)).fetchone()[0]
            course_count = 1
            rows = conn.execute("SELECT * FROM course_sessions WHERE course_id=? ORDER BY started_at DESC",
                                (target_id,)).fetchall()
            name = course["name"]
    sessions = [{"code": r["session_code"], "title": r["title"], "kind": r["kind"],
                 "course_id": r["course_id"],
                 "started_at": r["started_at"], "ended_at": r["ended_at"]} for r in rows]
    # 课堂时长/人数/重点数从内存 Session 汇总；历史里没有的课次只出现在列表
    total_minutes = 0.0
    total_items = 0
    total_homework = 0
    attendance = []
    try:
        from .main import SESSIONS  # 延迟导入，避免模块循环
        for s in sessions:
            session = SESSIONS.get(s["code"])
            if not session:
                continue
            s["status"] = session.status
            s["clock"] = round(session.clock, 1)
            s["members"] = len(session.members or {})
            total_minutes += max(0.0, (session.clock or 0) / 60.0)
            total_items += len(session.items or [])
            total_homework += len(session.homework or [])
            roll = session.rollcall or {}
            targets = roll.get("targets") or []
            if targets:
                attendance.append(round(100 * len(roll.get("checked") or {}) / len(targets)))
    except Exception:
        pass
    return {
        "scope": scope, "id": target_id, "name": name,
        "member_count": member_count, "course_count": course_count,
        "session_count": len(sessions), "total_minutes": round(total_minutes, 1),
        "total_items": total_items, "homework_count": total_homework,
        "attendance_rate": round(sum(attendance) / len(attendance)) if attendance else 0,
        "sessions": sessions[:10],
    }
