"""ClassFlow AI · 课堂听讲助手 2.0 后端入口（FastAPI + 现代化 SPA 静态托管）。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import admin, assignments, auth, classes, courses, sessions, system, voiceprint, ws
from .config import FRONTEND_DIST
from .core.security import bootstrap_admin
from .db import init_db
from .intelligence import retrieval
from .speech import asr, audio_store, speaker, vad


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    bootstrap_admin()
    vad.vad_status()
    asr.ENGINE.warmup_all()
    speaker.init_speaker()
    retrieval.init_retrieval()
    cleaned = audio_store.cleanup_expired()
    if cleaned:
        print(f"[录音] 已清理过期音频 {cleaned} 个")
    yield


app = FastAPI(title="ClassFlow AI · 课堂听讲助手 2.0", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for mod in (auth, classes, courses, sessions, assignments, admin, system, voiceprint, ws):
    app.include_router(mod.router)

# 托管编译后的 React + Vite SPA
if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    if full_path.startswith(("api/", "ws/")):
        raise HTTPException(404, "接口不存在")
    candidate = FRONTEND_DIST / full_path
    if full_path and candidate.is_file():
        return FileResponse(str(candidate))
    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    return {"ok": True, "message": "ClassFlow AI 2.0 后端运行中，请构建前端 (frontend/dist)。"}
