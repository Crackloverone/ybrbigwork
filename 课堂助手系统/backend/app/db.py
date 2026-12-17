"""规范化 SQLite WAL 关系型数据层：全链路实体持久化，重启零丢失。"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'teacher', 'admin')),
    password_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_tokens (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS user_voiceprints (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    dim INTEGER NOT NULL DEFAULT 512,
    windows INTEGER NOT NULL DEFAULT 1,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    quality_score REAL NOT NULL DEFAULT 0.9,
    model_name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS classes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    term TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    invite_code TEXT UNIQUE NOT NULL,
    join_mode TEXT NOT NULL DEFAULT 'open' CHECK (join_mode IN ('open', 'approval')),
    teacher_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS class_members (
    class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    joined_at REAL NOT NULL,
    PRIMARY KEY (class_id, student_id)
);

CREATE TABLE IF NOT EXISTS join_requests (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at REAL NOT NULL,
    UNIQUE (class_id, student_id)
);

CREATE TABLE IF NOT EXISTS courses (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    teacher_id TEXT NOT NULL REFERENCES users(id),
    schedule_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_docs (
    id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    engine TEXT NOT NULL DEFAULT 'rule',
    uploaded_by TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES knowledge_docs(id) ON DELETE CASCADE,
    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_course ON knowledge_chunks(course_id, seq);

CREATE TABLE IF NOT EXISTS correction_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL DEFAULT '',
    old_text TEXT NOT NULL,
    new_text TEXT NOT NULL,
    learned_word TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corr_course ON correction_memory(course_id, created_at DESC);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    teacher_id TEXT NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'lecture' CHECK (kind IN ('lecture', 'exam')),
    status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready', 'live', 'paused', 'ended')),
    checkin_open INTEGER NOT NULL DEFAULT 1,
    recording INTEGER NOT NULL DEFAULT 1,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    hotwords_json TEXT NOT NULL DEFAULT '[]',
    summary_json TEXT NOT NULL DEFAULT '{}',
    mindmap_json TEXT NOT NULL DEFAULT '{}',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    started_at REAL NOT NULL,
    ended_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sessions_class ON sessions(class_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_course ON sessions(course_id, started_at DESC);

CREATE TABLE IF NOT EXISTS transcript_items (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    t0 REAL NOT NULL DEFAULT 0.0,
    t1 REAL NOT NULL DEFAULT 0.0,
    speaker TEXT NOT NULL DEFAULT '师',
    text TEXT NOT NULL,
    bullet TEXT NOT NULL DEFAULT '',
    kinds_json TEXT NOT NULL DEFAULT '[]',
    importance INTEGER NOT NULL DEFAULT 1,
    conf REAL NOT NULL DEFAULT 0.9,
    rescore TEXT NOT NULL DEFAULT '',
    redacted INTEGER NOT NULL DEFAULT 0,
    corrected INTEGER NOT NULL DEFAULT 0,
    suspect_json TEXT NOT NULL DEFAULT '[]',
    kb_hit_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_session ON transcript_items(session_id, seq);

CREATE TABLE IF NOT EXISTS attendance_records (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    class_id TEXT NOT NULL,
    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    student_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'absent' CHECK (status IN ('present', 'late', 'leave', 'absent')),
    note TEXT NOT NULL DEFAULT '',
    checked_at REAL,
    UNIQUE (session_id, student_id)
);

CREATE TABLE IF NOT EXISTS captured_tasks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('homework', 'quiz', 'rollcall')),
    title TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    polished_text TEXT NOT NULL,
    due_text TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    targets_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'published', 'ignored')),
    polish_engine TEXT NOT NULL DEFAULT 'local',
    anchor_item_id TEXT NOT NULL DEFAULT '',
    anchor_t0 REAL NOT NULL DEFAULT 0.0,
    assignment_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON captured_tasks(session_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assignments (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    course_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'homework' CHECK (kind IN ('homework', 'quiz', 'exam')),
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    questions_json TEXT NOT NULL DEFAULT '[]',
    due_at REAL,
    allow_late INTEGER NOT NULL DEFAULT 1,
    max_score REAL NOT NULL DEFAULT 100.0,
    status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('draft', 'published', 'closed')),
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asg_class ON assignments(class_id, created_at DESC);

CREATE TABLE IF NOT EXISTS submissions (
    id TEXT PRIMARY KEY,
    assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    answers_json TEXT NOT NULL DEFAULT '{}',
    content TEXT NOT NULL DEFAULT '',
    score REAL,
    feedback TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted', 'graded')),
    submitted_at REAL NOT NULL,
    graded_at REAL,
    UNIQUE (assignment_id, student_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'system',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def get_db_path() -> Path:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return DB_PATH


@contextmanager
def db_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(get_db_path()), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_conn() as conn:
        conn.executescript(SCHEMA_SQL)


def jloads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def jdumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def notify_users(user_ids: list[str], kind: str, title: str, body: str = "", link: str = "") -> None:
    if not user_ids:
        return
    now = time.time()
    with db_conn() as conn:
        conn.executemany(
            "INSERT INTO notifications (id, user_id, kind, title, body, link, is_read, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
            [(new_id("nt"), uid, kind, title[:80], body[:240], link[:200], now) for uid in set(user_ids) if uid],
        )


def write_audit(user_id: str, action: str, target: str = "", detail: str = "") -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO audit_logs (user_id, action, target, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, action[:40], target[:80], detail[:240], time.time()),
        )
