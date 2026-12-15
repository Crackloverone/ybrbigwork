"""账号：注册、登录、当前用户、退出、改密。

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


@router.post("/api/auth/register")
async def auth_register(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return accounts.register(str(payload.get("username") or ""),
                                 str(payload.get("password") or ""),
                                 str(payload.get("role") or "student"),
                                 str(payload.get("display_name") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/auth/login")
async def auth_login(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    got = accounts.login(str(payload.get("username") or ""), str(payload.get("password") or ""))
    if not got:
        raise HTTPException(401, "用户名或密码不对")
    return got


@router.get("/api/auth/me")
async def auth_me(request: Request) -> dict[str, Any]:
    return {"user": _user(request)}


@router.post("/api/auth/logout")
async def auth_logout(request: Request) -> dict[str, Any]:
    accounts.logout(_bearer(request))
    return {"ok": True}


@router.post("/api/auth/password")
async def auth_password(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _user(request)
    try:
        accounts.change_password(user["id"], str(payload.get("old") or ""),
                                 str(payload.get("new") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}
