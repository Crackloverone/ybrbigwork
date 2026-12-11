"""一次性迁移工具：把"只活在旧进程内存里"的课堂搬进 SQLite 课程库。

新版本启动时会从库里恢复历史课堂，但旧进程里的课堂此前没有落过盘。
这个脚本向运行中的旧服务扫一遍课程码（1000-9999），把每节课的
状态 + 条目 + 术语 + 待办 + 疑问抓下来，写成新的课（令牌会重新发一份）。

用法（在 8000 端口服务还活着的时候跑）：
    python tools/migrate_from_api.py
"""
from __future__ import annotations

import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "http://127.0.0.1:8000"
BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

from app.store import Session          # noqa: E402
from app import persistence            # noqa: E402


def probe(code: str) -> str | None:
    try:
        with urllib.request.urlopen(f"{BASE}/api/sessions/{code}/state", timeout=2) as r:
            if r.status == 200:
                return code
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
        return None
    return None


def scan_codes() -> list[str]:
    with ThreadPoolExecutor(max_workers=48) as pool:
        hits = [c for c in pool.map(probe, (str(n) for n in range(1000, 10000))) if c]
    return sorted(hits)


def fetch(code: str) -> dict:
    with urllib.request.urlopen(f"{BASE}/api/sessions/{code}/state", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def to_session(code: str, state: dict) -> tuple[Session, str]:
    snap = state.get("snapshot") or {}
    token = secrets.token_urlsafe(12)
    session = Session(code=code, title=snap.get("title") or "历史课堂",
                      teacher_token=token, status="ended")
    session.clock = float(snap.get("clock") or 0)
    session.hotwords = state.get("hotwords") or []
    session.items = state.get("items") or []
    session.glossary = state.get("glossary") or {}
    session.todos = state.get("todos") or []
    session.questions = state.get("questions") or []
    session.slide = snap.get("slide")
    session.homework = snap.get("homework") or []
    session.announces = snap.get("announces") or []
    session.wall = snap.get("wall") or []
    session.digest = snap.get("digest")
    session.slide_stats = snap.get("slide_stats") or {}
    session.recording = bool(snap.get("recording", True))
    seq = 0
    for it in session.items:
        try:
            seq = max(seq, int(str(it.get("id", "s0")).lstrip("s")))
        except ValueError:
            continue
    session.seq = seq
    members = {}
    for m in (snap.get("roster") or {}).get("members") or []:
        members[m["name"]] = {"name": m["name"], "online": False, "hand": False,
                              "invited": False, "joined": time.time(),
                              "spoken": m.get("spoken", 0), "asked": m.get("asked", 0)}
    session.members = members
    session.metrics["segments"] = len(session.items)
    session.touch()
    return session, token


def main() -> None:
    codes = scan_codes()
    print(f"扫到 {len(codes)} 节课：{codes}")
    for code in codes:
        state = fetch(code)
        session, token = to_session(code, state)
        persistence.save(session)
        print(f"[搬移] {code} 《{session.title}》 条目 {len(session.items)}　"
              f"教师入口 /teacher?code={code}&token={token}")


if __name__ == "__main__":
    main()
