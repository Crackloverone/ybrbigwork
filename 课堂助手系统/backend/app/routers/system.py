"""健康检查与系统信息。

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


@router.get("/api/health")
async def health() -> dict[str, Any]:
    online = asr_stream.online_factory()
    return {
        "ok": True,
        "engine": deps.ENGINE.name if deps.ENGINE else None,
        "engine_error": deps.ENGINE_ERROR,
        "streaming": {
            "ready": online.available,
            "model": online.name,
            "kind": online.kind,
            "error": online.error,
            "fallback": "离线前缀解码 + 稳定前缀提交",
        },
        "speaker": deps.VERIFIER is not None,
        "speaker_error": deps.SPEAKER_ERROR,
        "sessions": len(SESSIONS),
        "store": persistence.stats(),
        "audio": {"enabled": AUDIO_ENABLED, "dir": str(audio_store.AUDIO_DIR)},
        "polish": {"enabled": OLLAMA_ENABLED, "model": OLLAMA_MODEL if OLLAMA_ENABLED else "local"},
        "translate": {"enabled": TRANSLATE_ENABLED, "model": TRANSLATE_MODEL if TRANSLATE_ENABLED else "off",
                      "langs": ["en", "ja"]},
        "llm": api_llm.status(),
    }
