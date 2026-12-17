"""认证接口：三角色登录、学生/教师注册、退出与改密。"""
from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..core.security import (
    extract_bearer,
    hash_password,
    issue_token,
    public_user,
    require_user,
    revoke_token,
    verify_password,
)
from ..db import db_conn, new_id, write_audit

router = APIRouter(prefix="/api/auth", tags=["auth"])
_USER_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


class RegisterReq(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=6, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=24)
    role: str = Field("student")


class LoginReq(BaseModel):
    username: str
    password: str


class PasswordReq(BaseModel):
    old_password: str
    new_password: str = Field(..., min_length=6, max_length=64)


@router.post("/register")
def register(body: RegisterReq) -> dict[str, Any]:
    username = body.username.strip()
    if not _USER_RE.match(username):
        raise HTTPException(400, "用户名需为 3-32 位字母、数字或下划线")
    if body.role not in ("student", "teacher"):
        raise HTTPException(400, "注册仅支持学生或教师身份")
    uid = new_id("u")
    now = time.time()
    with db_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(400, "该用户名已被注册")
        conn.execute(
            "INSERT INTO users (id, username, display_name, role, password_hash, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?)",
            (uid, username, body.display_name.strip()[:24], body.role, hash_password(body.password), now),
        )
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    token = issue_token(uid)
    write_audit(uid, "register", uid, body.role)
    return {"token": token, "user": public_user(row)}


@router.post("/login")
def login(body: LoginReq) -> dict[str, Any]:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (body.username.strip(),)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(400, "用户名或密码错误")
    if row["status"] != "active":
        raise HTTPException(403, "该账号已被停用，请联系管理员")
    token = issue_token(row["id"])
    return {"token": token, "user": public_user(row)}


@router.post("/logout")
def logout(request: Request) -> dict[str, Any]:
    revoke_token(extract_bearer(request))
    return {"ok": True}


@router.get("/me")
def me(request: Request) -> dict[str, Any]:
    return {"user": require_user(request)}


@router.post("/password")
def change_password(body: PasswordReq, request: Request) -> dict[str, Any]:
    user = require_user(request)
    with db_conn() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
        if not row or not verify_password(body.old_password, row["password_hash"]):
            raise HTTPException(400, "原密码不正确")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new_password), user["id"]))
    return {"ok": True}
