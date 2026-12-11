"""会话落盘（SQLite）：进程重启后课堂还在，课后复习页仍然可用。

做法是"整段快照"，不是把 Session 拆成关系表：一节课的全部状态写成一行 JSON，
代码里原来在内存里怎么用，落盘后还是怎么用，不改变任何现有逻辑，风险最小。

永远不落盘的东西：
- 连接对象（teacher_clients / live_owner / students 的 WebSocket），进程重启就断开；
- 花名册的"在线"状态，恢复后一律按离线算，等学生重连再变；
- "不记录"期间的临时字幕（ephemeral）——它的语义就是不留档。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .store import Session

# 默认落在 backend/data/classroom.db；跑测试或做演练时可以用 CLASSROOM_DB 指到别处，
# 免得把真实课堂库写脏。
DB_PATH = Path(os.environ.get("CLASSROOM_DB") or (DATA_DIR / "classroom.db"))

# 需要落盘的 Session 字段（其余是运行时连接状态）
FIELDS = (
    "code", "title", "teacher_token", "created_at", "status", "clock",
    "hotwords", "items", "todos", "questions", "glossary", "metrics",
    "members", "announces", "wall", "quiz", "quiz_log", "slide",
    "homework", "seq", "digest", "digest_clock", "feedback",
    "feedback_order", "marks", "recording", "slide_stats",
    "last_key_clock", "pace_hint_clock", "courseware",
    "tasks", "classworks", "rollcall", "task_seq",
    "lang", "closing",
    "class_id", "class_name", "course_id", "course_name", "course_session_id",
    "session_type", "owner_id", "attendance_open", "ai_summary", "ai_mindmap", "kb_refs",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    code          TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    teacher_token TEXT NOT NULL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    status        TEXT NOT NULL,
    clock         REAL NOT NULL DEFAULT 0,
    item_count    INTEGER NOT NULL DEFAULT 0,
    payload       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_updated ON sessions(updated_at DESC);
"""


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def _dump(session: Session) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for name in FIELDS:
        data[name] = getattr(session, name, None)
    # 重启后所有人都在"离线"，等重连再置在线；举手/被点名状态也不该跨进程保留
    data["members"] = {
        name: {**m, "online": False, "hand": False, "invited": False}
        for name, m in (session.members or {}).items()
    }
    # 延迟样本只留最近 800 条，够算 P50/P90，也不让快照无限长大
    metrics = dict(session.metrics or {})
    lat = list(metrics.get("latency_ms") or [])
    metrics["latency_ms"] = lat[-800:]
    data["metrics"] = metrics
    return data


def encode(session: Session) -> tuple:
    """在事件循环里先把快照拍成字符串，再把字符串丢给线程写盘。

    反过来（在线程里读 Session）会和正在追加条目的协程抢同一个 list，
    偶发 "changed size during iteration"。先编码再写，跨线程只传字符串。
    """
    data = _dump(session)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (session.code, session.title, session.teacher_token,
            float(session.created_at), time.time(), session.status,
            float(session.clock), len(session.items or []), payload)


def write(row: tuple) -> None:
    """线程里只做这一件事：把已经拍好的行 upsert 进库。"""
    with _connect() as conn:
        conn.execute(
            """INSERT INTO sessions
               (code, title, teacher_token, created_at, updated_at, status, clock, item_count, payload)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(code) DO UPDATE SET
                 title=excluded.title, teacher_token=excluded.teacher_token,
                 created_at=excluded.created_at, updated_at=excluded.updated_at,
                 status=excluded.status, clock=excluded.clock,
                 item_count=excluded.item_count, payload=excluded.payload""",
            row,
        )


def save(session: Session) -> None:
    """同步保存（建课、退出时用）。平时走 encode + write 的后台通道。"""
    write(encode(session))


def load_all() -> list[Session]:
    """启动时把历史课堂全部读回内存。坏行跳过，不让一条脏数据拖垮整个服务。"""
    if not DB_PATH.exists():
        return []
    try:
        with _connect() as conn:
            rows = conn.execute("SELECT code, payload FROM sessions").fetchall()
    except sqlite3.DatabaseError as exc:
        print(f"[落盘] 读取失败，跳过历史课堂：{exc}")
        return []
    out: list[Session] = []
    for code, payload in rows:
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        try:
            session = Session(code=code, title=data.get("title") or "未命名课堂",
                              teacher_token=data.get("teacher_token") or "")
            for name in FIELDS:
                if name in data and data[name] is not None:
                    setattr(session, name, data[name])
            # 进程重启 = 那一节课断了。标成已结束，学生重连看到的是"下课了"，
            # 而不是"正在讲"却永远等不到字幕；老师打开后仍可以继续接着讲。
            if session.status in ("live", "paused", "rehearsal", "recording"):
                session.status = "ended"
            session.ephemeral = []
            session.students = {}
            session.teacher_clients = []
            session.live_owner = None
            session.dirty = False
        except Exception as exc:                      # noqa: BLE001
            print(f"[落盘] 课堂 {code} 恢复失败：{exc}")
            continue
        out.append(session)
    return out


def delete(code: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE code = ?", (code,))


def row_count() -> int:
    if not DB_PATH.exists():
        return 0
    try:
        with _connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
    except sqlite3.DatabaseError:
        return 0


def stats() -> dict[str, Any]:
    return {"db": str(DB_PATH), "rows": row_count()}
