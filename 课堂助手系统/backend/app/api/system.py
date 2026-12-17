"""系统健康诊断与全局 LLM 模型配置接口。"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from ..core import llm
from ..core.security import require_teacher
from ..intelligence import retrieval
from ..speech import asr, speaker, vad
from ..speech.pipeline import ROOMS

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health() -> dict[str, Any]:
    asr_st = asr.ENGINE.status()
    return {
        "ok": True,
        "version": "2.0.0",
        "vad": vad.vad_status(),
        "asr": asr_st,
        "two_pass": "async",
        "speaker": speaker.speaker_status(),
        "retrieval": retrieval.retrieval_status(),
        "llm": llm.public_config(probe_ollama=False),
        "active_rooms": ROOMS.active_count(),
    }


@router.get("/api/llm/config")
async def get_llm_config(request: Request) -> dict[str, Any]:
    require_teacher(request)
    return await asyncio.to_thread(llm.public_config, True)


@router.post("/api/llm/config")
def save_llm_config(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    require_teacher(request)
    try:
        return llm.save_config(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/llm/test")
async def test_llm(request: Request, payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    require_teacher(request)
    return await asyncio.to_thread(llm.test_connection, payload)
