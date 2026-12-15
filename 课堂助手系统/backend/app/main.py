"""课堂听讲助手 · 后端入口：只负责装配。

路由在 routers/ 下按业务域分文件，共享状态与权限校验在 deps.py。
这个文件应当保持短小——要加接口，去对应的 routers 模块加。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import accounts, asr, audio_store, deps, persistence
from .asr import streaming as asr_stream
from .asr.speaker import load_verifier
from .config import SPEAKER_ENABLED, WEB_DIR
from .routers import (admin, auth, content, pages, sessions, system, teaching, voice, ws)


@asynccontextmanager
async def lifespan(app: FastAPI):
    accounts.bootstrap_admin()
    for session in persistence.load_all():
        deps.SESSIONS[session.code] = session
    if deps.SESSIONS:
        print(f"[落盘] 已恢复 {len(deps.SESSIONS)} 节历史课堂")
    deps.ENGINE, deps.ENGINE_ERROR = asr.load_engine()
    if deps.ENGINE:
        print(f"[ASR] 已加载 {deps.ENGINE.name}（{deps.ENGINE.load_ms} ms）")
    else:
        print(f"[ASR] 未就绪，进入演练模式：{deps.ENGINE_ERROR}")
    stream_info = asr_stream.warmup()
    if stream_info.get("streaming"):
        print(f"[流式] {stream_info.get('model')}")
    else:
        print(f"[流式] {stream_info.get('reason')}")
    removed = audio_store.cleanup()
    if removed:
        print(f"[录音] 清理过期音频 {removed} 个")
    if SPEAKER_ENABLED:
        deps.VERIFIER, deps.SPEAKER_ERROR = load_verifier()
        print(f"[声纹] {'已就绪' if deps.VERIFIER else '未启用：' + deps.SPEAKER_ERROR}")
    saver = asyncio.create_task(deps._autosave())
    yield
    saver.cancel()
    for session in list(deps.SESSIONS.values()):
        if not session.dirty:
            continue
        try:
            row = persistence.encode(session)
            await asyncio.to_thread(persistence.write, row)
        except Exception:                             # noqa: BLE001
            pass


app = FastAPI(title="课堂听讲助手", lifespan=lifespan)

app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")

for module in (pages, auth, teaching, sessions, voice, content, admin, system, ws):
    app.include_router(module.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)
