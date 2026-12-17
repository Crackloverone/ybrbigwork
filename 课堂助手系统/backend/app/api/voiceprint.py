"""独立身份声纹中心接口：一人一纹（user_id 绑定）、课前注册、实时核验测试、删除与重建。"""
from __future__ import annotations

import asyncio
import io
import wave
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Request

from ..config import SAMPLE_RATE
from ..core.security import require_user
from ..db import db_conn, write_audit
from ..speech import speaker
from ..speech.pipeline import ROOMS

router = APIRouter(tags=["voiceprint"])

ENROLL_PROMPTS = [
    "同学们好，欢迎来到今天的专业课程。请大家打开教材和笔记，我们首先回顾上节课的核心概念，接着进入今天的重点内容讲解与随堂讨论。",
    "大家好，今天这节课我们围绕核心原理、典型例题和课后作业三个部分展开。请认真听讲并做好关键记录，有疑问可以随时举手或私密提问。",
    "各位同学请注意，本节课程的重点内容将与课件知识库自动对齐。课后系统会自动生成重点摘要与思维导图，方便大家高效复习巩固。",
]


def _decode_audio_bytes(raw: bytes) -> np.ndarray:
    """支持直接上传 16kHz 单声道 Int16 PCM 裸流，或标准 16kHz WAV 文件。"""
    if not raw or len(raw) < 3200:
        raise HTTPException(400, "音频数据过短，请至少录制 2 秒以上有效语音")
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "音频体积超过 12MB 上限")
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(raw), "rb") as wf:
                nch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                frames = wf.readframes(wf.getnframes())
            if sw != 2:
                raise HTTPException(400, "仅支持 16-bit PCM WAV 音频")
            arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if nch > 1:
                arr = arr.reshape(-1, nch).mean(axis=1)
            if sr != SAMPLE_RATE and arr.size > 0:
                new_len = max(1, int(round(arr.size * SAMPLE_RATE / sr)))
                x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
                arr = np.interp(x_new, x_old, arr).astype(np.float32)
            return arr
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, f"WAV 解析失败：{exc}")
    # 裸 16kHz Int16 PCM
    usable = len(raw) - (len(raw) % 2)
    return np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) / 32768.0


def _refresh_rooms_for_user(user_id: str) -> None:
    """当用户注册或删除个人声纹后，自动热更新其相关的所有活跃课堂房间。"""
    for room in ROOMS.all_rooms():
        if room.teacher_id == user_id or user_id in room.online_students:
            room.voice_guard.reload_from_db()


@router.get("/api/voiceprint/me")
def get_my_voiceprint(request: Request) -> dict[str, Any]:
    """查询当前登录账号的身份声纹注册状态与元数据。"""
    user = require_user(request)
    _, meta = speaker.load_user_voiceprint(user["id"])
    return {
        "engine": speaker.speaker_status(),
        "enrolled": meta is not None,
        "profile": meta,
        "prompts": ENROLL_PROMPTS,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"],
            "role_label": user["role_label"],
        },
    }


@router.post("/api/voiceprint/enroll")
async def enroll_my_voiceprint(request: Request) -> dict[str, Any]:
    """为当前登录账号采集并绑定唯一 512 维身份声纹（一人一纹，覆盖更新）。"""
    user = require_user(request)
    raw = await request.body()
    audio = _decode_audio_bytes(raw)
    res = await asyncio.to_thread(speaker.save_user_voiceprint, user["id"], audio)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "声纹注册失败")
    _refresh_rooms_for_user(user["id"])
    write_audit(user["id"], "voiceprint_enroll", user["id"], f"duration={res.get('duration_sec')}s quality={res.get('quality_score')}")
    _, meta = speaker.load_user_voiceprint(user["id"])
    return {**res, "profile": meta}


@router.post("/api/voiceprint/verify")
async def verify_my_voiceprint(request: Request) -> dict[str, Any]:
    """实时录制 2~5 秒测试语音，与当前身份声纹做 1:1 余弦相似度核验。"""
    user = require_user(request)
    raw = await request.body()
    audio = _decode_audio_bytes(raw)
    res = await asyncio.to_thread(speaker.verify_against_user, user["id"], audio)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "声纹核验失败")
    return res


@router.delete("/api/voiceprint/me")
def delete_my_voiceprint(request: Request) -> dict[str, Any]:
    """删除当前账号已绑定的身份声纹。"""
    user = require_user(request)
    speaker.delete_user_voiceprint(user["id"])
    _refresh_rooms_for_user(user["id"])
    write_audit(user["id"], "voiceprint_delete", user["id"], "")
    return {"ok": True, "enrolled": False}


@router.get("/api/voiceprint/directory")
def voiceprint_directory(request: Request) -> dict[str, Any]:
    """查看已绑定声纹的用户目录（管理员看全平台，教师看本人及所教班级已注册师生）。"""
    user = require_user(request)
    with db_conn() as conn:
        if user["role"] == "admin":
            rows = conn.execute(
                "SELECT u.id, u.username, u.display_name, u.role, "
                "v.dim, v.windows, v.duration_sec, v.quality_score, v.updated_at "
                "FROM users u LEFT JOIN user_voiceprints v ON v.user_id=u.id "
                "ORDER BY (v.updated_at IS NOT NULL) DESC, u.role, u.created_at DESC LIMIT 100"
            ).fetchall()
        elif user["role"] == "teacher":
            rows = conn.execute(
                "SELECT DISTINCT u.id, u.username, u.display_name, u.role, "
                "v.dim, v.windows, v.duration_sec, v.quality_score, v.updated_at "
                "FROM users u LEFT JOIN user_voiceprints v ON v.user_id=u.id "
                "WHERE u.id=? OR u.id IN ("
                "  SELECT m.student_id FROM class_members m JOIN classes c ON c.id=m.class_id WHERE c.teacher_id=?"
                ") ORDER BY (u.id=?) DESC, (v.updated_at IS NOT NULL) DESC, u.display_name",
                (user["id"], user["id"], user["id"]),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT u.id, u.username, u.display_name, u.role, "
                "v.dim, v.windows, v.duration_sec, v.quality_score, v.updated_at "
                "FROM users u LEFT JOIN user_voiceprints v ON v.user_id=u.id WHERE u.id=?",
                (user["id"],),
            ).fetchall()
    role_labels = {"admin": "管理员", "teacher": "教师", "student": "学生"}
    items = []
    for r in rows:
        items.append({
            "user_id": r["id"],
            "username": r["username"],
            "display_name": r["display_name"],
            "role": r["role"],
            "role_label": role_labels.get(r["role"], r["role"]),
            "enrolled": r["updated_at"] is not None,
            "duration_sec": r["duration_sec"] or 0,
            "quality_score": r["quality_score"] or 0,
            "updated_at": r["updated_at"],
        })
    return {"items": items}
