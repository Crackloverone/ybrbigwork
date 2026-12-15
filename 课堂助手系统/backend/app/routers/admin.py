"""管理员：总览、用户、班级、审计、备份。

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


@router.get("/api/admin/overview")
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


@router.get("/api/admin/users")
async def admin_users(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    with accounts.connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    return {"users": [accounts._public_user(r) | {"created_at": r["created_at"]} for r in rows]}


@router.get("/api/admin/classes")
async def admin_classes(request: Request) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    return {"classes": accounts.list_classes(user["id"], "admin")}


@router.post("/api/admin/users")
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


@router.post("/api/admin/users/{user_id}")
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


@router.get("/api/admin/audit")
async def admin_audit(request: Request, limit: int = Query(100)) -> dict[str, Any]:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以查看")
    return {"items": features.audit_rows(limit)}


@router.get("/api/admin/backup")
async def admin_backup(request: Request) -> FileResponse:
    user = _user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "只有管理员可以备份")
    features.audit(user["id"], "backup", str(accounts.DB_PATH), "")
    return FileResponse(str(accounts.DB_PATH), media_type="application/octet-stream",
                        filename=f"classroom-backup-{time.strftime('%Y%m%d-%H%M')}.db")
