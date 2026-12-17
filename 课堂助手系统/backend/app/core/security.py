"""认证与 RBAC 权限层：PBKDF2-SHA256 + Bearer Token + 三角色校验。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request

from ..config import DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_USER, TOKEN_TTL_SECONDS
from ..db import db_conn, new_id

ROLE_LABELS = {"student": "学生", "teacher": "教师", "admin": "管理员"}


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    parts = (stored or "").split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2":
        return False
    expected = hash_password(password, parts[1])
    return hmac.compare_digest(expected, stored)


def public_user(row: Any) -> dict[str, Any]:
    role = row["role"]
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "status": row["status"],
        "created_at": row["created_at"],
    }


def bootstrap_admin() -> None:
    with db_conn() as conn:
        exists = conn.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone()
        if exists:
            return
        uid = new_id("u")
        conn.execute(
            "INSERT INTO users (id, username, display_name, role, password_hash, status, created_at) "
            "VALUES (?, ?, ?, 'admin', ?, 'active', ?)",
            (uid, DEFAULT_ADMIN_USER, "系统管理员", hash_password(DEFAULT_ADMIN_PASSWORD), time.time()),
        )
        print(f"[账号] 已初始化管理员账号 {DEFAULT_ADMIN_USER}（默认密码请尽快修改）")


def issue_token(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO auth_tokens (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (token, user_id, now + TOKEN_TTL_SECONDS, now),
        )
    return token


def revoke_token(token: str) -> None:
    if not token:
        return
    with db_conn() as conn:
        conn.execute("DELETE FROM auth_tokens WHERE token=?", (token,))


def user_from_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with db_conn() as conn:
        row = conn.execute(
            "SELECT u.* FROM auth_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token=? AND t.expires_at>? AND u.status='active'",
            (token, time.time()),
        ).fetchone()
    return public_user(row) if row else None


def extract_bearer(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.query_params.get("token") or "").strip()


def require_user(request: Request) -> dict[str, Any]:
    user = user_from_token(extract_bearer(request))
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_teacher(request: Request) -> dict[str, Any]:
    user = require_user(request)
    if user["role"] not in ("teacher", "admin"):
        raise HTTPException(status_code=403, detail="仅教师可执行该操作")
    return user


def require_admin(request: Request) -> dict[str, Any]:
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可访问")
    return user
