"""账号平台到课堂产出的隔离端到端验证。

用法：
    CLASSROOM_DB=<temporary-db> python -m uvicorn app.main:app --port 8017
    python tools/smoke_platform_flow.py --base http://127.0.0.1:8017
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

from websockets.sync.client import connect


def api(base: str, path: str, method: str = "GET", payload: dict | None = None,
        token: str = "") -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode() or "{}")
        except ValueError:
            return exc.code, {}


def require(ok: bool, label: str, detail: object = "") -> None:
    if not ok:
        raise AssertionError(f"{label}: {detail}")
    print(f"  ok  {label}")


def recv_type(ws, wanted: str, timeout: float = 8.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        message = json.loads(ws.recv(timeout=max(0.2, end - time.monotonic())))
        if message.get("type") == wanted:
            return message
    return {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8017")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")

    run_id = secrets.token_hex(3)
    teacher_name, student_name = f"teacher_{run_id}", f"student_{run_id}"
    teacher_pw, student_pw = "teacher-pass-1", "student-pass-1"
    tokens = {}
    for username, password, role, display_name in (
        (teacher_name, teacher_pw, "teacher", "流程教师"),
        (student_name, student_pw, "student", "流程学生"),
    ):
        status, result = api(base, "/api/auth/register", "POST", {
            "username": username, "password": password, "role": role,
            "display_name": display_name,
        })
        if status == 400:
            status, result = api(base, "/api/auth/login", "POST", {
                "username": username, "password": password,
            })
        require(status == 200 and result.get("token"), f"{role} 注册/登录")
        tokens[role] = result["token"]

    status, created = api(base, "/api/classes", "POST", {
        "name": "课堂流程验证班", "term": "隔离验证",
    }, tokens["teacher"])
    require(status == 200 and created.get("id"), "教师创建班级")
    class_id = created["id"]

    status, joined = api(base, "/api/classes/join", "POST", {
        "invite_code": created["invite_code"],
    }, tokens["student"])
    require(status == 200 and joined.get("id") == class_id, "学生通过邀请码加入班级")

    status, course = api(base, f"/api/classes/{class_id}/courses", "POST", {
        "name": "课堂流程验证课",
    }, tokens["teacher"])
    require(status == 200 and course.get("id"), "教师添加课程")
    course_id = course["id"]

    status, started = api(base, f"/api/courses/{course_id}/sessions", "POST", {
        "title": "课堂闭环验证", "kind": "lecture", "checkin": True,
    }, tokens["teacher"])
    require(status == 200 and started.get("code") and started.get("attendance_open"),
            "开课并开放签到")
    code = started["code"]

    status, ticket = api(base, f"/api/sessions/{code}/join-ticket", "POST", token=tokens["student"])
    require(status == 200 and ticket.get("ticket"), "学生取得进课票")
    with connect(f"{ws_base}/ws/student/{code}?ticket={ticket['ticket']}", open_timeout=5) as ws:
        init = json.loads(ws.recv(timeout=8))
        rollcall = init.get("rollcall")
        require(init.get("type") == "init" and rollcall and rollcall.get("state") == "open",
                "学生进课收到签到")
        ws.send(json.dumps({"type": "checkin", "id": rollcall["id"]}))
        ack = recv_type(ws, "checkin_ack")
        require(ack.get("type") == "checkin_ack", "学生签到收到回执")

    status, dashboard = api(base, f"/api/classes/{class_id}/dashboard", token=tokens["teacher"])
    require(status == 200 and dashboard.get("session_count", 0) == 1,
            "班级看板统计课次")
    status, detail = api(base, f"/api/courses/{course_id}", token=tokens["student"])
    require(status == 200 and any(s.get("session_code") == code for s in detail.get("sessions", [])),
            "课程历史包含本次课")

    status, admin = api(base, "/api/auth/login", "POST", {
        "username": "admin", "password": "admin123",
    })
    require(status == 200 and admin.get("token"), "隔离数据库管理员登录")
    status, users = api(base, "/api/admin/users", token=admin["token"])
    teacher_id = next(u["id"] for u in users["users"] if u["username"] == teacher_name)
    status, _ = api(base, f"/api/admin/users/{teacher_id}", "POST", {"status": "disabled"},
                    admin["token"])
    require(status == 200, "管理员停用教师")
    status, _ = api(base, "/api/classes", token=tokens["teacher"])
    require(status == 401, "停用後教师令牌立即失效")

    print("\n平台课堂流程验证通过。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"验证失败：{exc}", file=sys.stderr)
        sys.exit(1)
