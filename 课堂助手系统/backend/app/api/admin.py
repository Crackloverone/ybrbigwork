"""管理员平台管理接口：全局概览、账号管理、班级总览、审计日志与数据库备份。"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core.security import hash_password, public_user, require_admin
from ..db import db_conn, get_db_path, new_id, write_audit

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminCreateUserReq(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=24)
    password: str = Field(..., min_length=6, max_length=64)
    role: str = Field("student")


class AdminUpdateUserReq(BaseModel):
    status: str | None = None
    role: str | None = None


@router.get("/overview")
def overview(request: Request) -> dict[str, Any]:
    require_admin(request)
    with db_conn() as conn:
        role_counts = {r["role"]: r["n"] for r in conn.execute("SELECT role, COUNT(*) AS n FROM users GROUP BY role").fetchall()}
        classes_n = conn.execute("SELECT COUNT(*) FROM classes").fetchone()[0]
        courses_n = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
        sessions_n = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        active_n = conn.execute("SELECT COUNT(*) FROM sessions WHERE status IN ('ready','live','paused')").fetchone()[0]
        kb_n = conn.execute("SELECT COUNT(*) FROM knowledge_docs").fetchone()[0]
        items_n = conn.execute("SELECT COUNT(*) FROM transcript_items").fetchone()[0]
    return {
        "users": {"student": role_counts.get("student", 0), "teacher": role_counts.get("teacher", 0), "admin": role_counts.get("admin", 0)},
        "classes": classes_n, "courses": courses_n, "sessions": sessions_n,
        "active_sessions": active_n, "knowledge_docs": kb_n, "transcript_items": items_n,
    }


@router.get("/users")
def list_users(request: Request) -> dict[str, Any]:
    require_admin(request)
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT 200").fetchall()
    return {"users": [public_user(r) for r in rows]}


@router.post("/users")
def create_user(body: AdminCreateUserReq, request: Request) -> dict[str, Any]:
    admin = require_admin(request)
    if body.role not in ("student", "teacher", "admin"):
        raise HTTPException(400, "角色无效")
    uid = new_id("u")
    with db_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (body.username.strip(),)).fetchone():
            raise HTTPException(400, "用户名已存在")
        conn.execute(
            "INSERT INTO users (id, username, display_name, role, password_hash, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?)",
            (uid, body.username.strip(), body.display_name.strip(), body.role, hash_password(body.password), time.time()),
        )
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    write_audit(admin["id"], "admin_create_user", uid, f"{body.username} ({body.role})")
    return {"user": public_user(row)}


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: AdminUpdateUserReq, request: Request) -> dict[str, Any]:
    admin = require_admin(request)
    if user_id == admin["id"] and body.status == "disabled":
        raise HTTPException(400, "不能停用当前登录的管理员账号")
    with db_conn() as conn:
        if body.status in ("active", "disabled"):
            conn.execute("UPDATE users SET status=? WHERE id=?", (body.status, user_id))
        if body.role in ("student", "teacher", "admin"):
            conn.execute("UPDATE users SET role=? WHERE id=?", (body.role, user_id))
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(404, "用户不存在")
    write_audit(admin["id"], "admin_update_user", user_id, f"status={body.status} role={body.role}")
    return {"user": public_user(row)}


@router.get("/audit")
def list_audit(request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    require_admin(request)
    with db_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    return {"items": rows}


@router.get("/backup")
def download_backup(request: Request) -> FileResponse:
    admin = require_admin(request)
    write_audit(admin["id"], "admin_backup", "db", "")
    return FileResponse(str(get_db_path()), filename="classflow_backup.db", media_type="application/octet-stream")
