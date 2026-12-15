"""页面路由：只返回 html 文件，业务全在 /api 下。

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


@router.get("/")
async def index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "login.html"))


@router.get("/login")
async def login_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "login.html"))


@router.get("/portal")
async def portal_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "portal.html"))


@router.get("/gallery")
async def gallery_page() -> FileResponse:
    """液态玻璃设计系统的组件样例页：只用于定稿风格，不接业务数据。"""
    return FileResponse(str(WEB_DIR / "pages" / "gallery.html"))


@router.get("/content")
async def content_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "content.html"))


@router.get("/teacher")
async def teacher_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "teacher.html"))


@router.get("/student")
async def student_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "student.html"))


@router.get("/mindmap")
async def mindmap_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "mindmap.html"))


@router.get("/review")
async def review_page() -> FileResponse:
    return FileResponse(str(WEB_DIR / "pages" / "review.html"))
