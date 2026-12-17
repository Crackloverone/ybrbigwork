"""课程、周课表、课程知识库（PDF/PPTX/DOCX/TXT/MD + bge 向量索引）与课程数据看板。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..core import llm, parser
from ..core.security import require_teacher, require_user
from ..db import db_conn, jdumps, jloads, new_id
from ..intelligence import retrieval
from ..speech import audio_store
from .classes import get_class_for_user

router = APIRouter(tags=["courses"])


class ScheduleSlot(BaseModel):
    weekday: str = ""
    start: str = ""
    end: str = ""
    room: str = ""


class CourseCreateReq(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    schedule: list[ScheduleSlot] = Field(default_factory=list)


def get_course_for_user(course_id: str, user: dict[str, Any]) -> dict[str, Any]:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
    if not row:
        raise HTTPException(404, "课程不存在")
    cls = get_class_for_user(row["class_id"], user)
    return {
        "id": row["id"], "class_id": row["class_id"], "class_name": cls["name"],
        "name": row["name"], "teacher_id": row["teacher_id"],
        "schedule": jloads(row["schedule_json"], []), "created_at": row["created_at"],
    }


@router.post("/api/classes/{class_id}/courses")
def create_course(class_id: str, body: CourseCreateReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_class_for_user(class_id, user)
    cid = new_id("co")
    slots = [s.model_dump() for s in body.schedule if (s.weekday or s.start or s.room)]
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO courses (id, class_id, name, teacher_id, schedule_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (cid, class_id, body.name.strip(), user["id"], jdumps(slots), time.time()),
        )
    return get_course_for_user(cid, user)


@router.put("/api/courses/{course_id}/schedule")
def update_schedule(course_id: str, slots: list[ScheduleSlot], request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_course_for_user(course_id, user)
    cleaned = [s.model_dump() for s in slots if (s.weekday or s.start or s.room)]
    with db_conn() as conn:
        conn.execute("UPDATE courses SET schedule_json=? WHERE id=?", (jdumps(cleaned), course_id))
    return {"ok": True, "schedule": cleaned}


@router.delete("/api/courses/{course_id}")
def delete_course(course_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_course_for_user(course_id, user)
    with db_conn() as conn:
        conn.execute("DELETE FROM courses WHERE id=?", (course_id,))
    return {"ok": True}


@router.get("/api/courses/{course_id}/knowledge")
def list_knowledge(course_id: str, request: Request) -> dict[str, Any]:
    user = require_user(request)
    get_course_for_user(course_id, user)
    with db_conn() as conn:
        docs = [
            dict(r) for r in conn.execute(
                "SELECT id, course_id, title, chunk_count, engine, created_at "
                "FROM knowledge_docs WHERE course_id=? ORDER BY created_at DESC",
                (course_id,),
            ).fetchall()
        ]
    return {"docs": docs}


def _refine_chunks(title: str, chunks: list[str]) -> tuple[list[str], str]:
    """用本地 Ollama 或远程 API 轻度淬炼前 6 块为结构化知识块；超时或无模型保留原文。"""
    out: list[str] = []
    engine = "rule"
    deadline = time.time() + 25.0
    for idx, ch in enumerate(chunks):
        if idx >= 6 or time.time() >= deadline:
            out.append(ch)
            continue
        prompt = (
            f"把下面这段课程资料提炼成检索友好的结构化要点（保留公式、数字与专业术语，不编造）。\n"
            f"只输出 JSON：{{\"summary\":\"一句话概述\",\"points\":[\"要点1\",\"要点2\"]}}\n\n"
            f"文档：《{title}》\n原文：\n{ch[:1800]}"
        )
        got = llm.chat_json(prompt, "你是课程知识库整理助手，只输出 JSON。", max_tokens=320)
        if got:
            data, eng = got
            s = str(data.get("summary") or "").strip()
            pts = [str(p).strip()[:80] for p in (data.get("points") or []) if str(p).strip()][:6]
            if s or pts:
                lines = [f"主题：{title}"]
                if s:
                    lines.append(f"概述：{s[:180]}")
                if pts:
                    lines.extend(f"- {p}" for p in pts)
                out.append("\n".join(lines))
                engine = eng
                continue
        out.append(ch)
        if idx == 0 and engine == "rule":
            # 首个切片模型不可用则后续直接保留原文，不浪费时间等超时
            out.extend(chunks[1:])
            break
    return out, engine


@router.post("/api/courses/{course_id}/knowledge")
async def upload_knowledge(course_id: str, request: Request, name: str = Query("资料.txt")) -> dict[str, Any]:
    user = require_teacher(request)
    get_course_for_user(course_id, user)
    raw = await request.body()
    try:
        full_text, _pages = parser.parse_document(name, raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    raw_chunks = parser.split_chunks(full_text)
    if not raw_chunks:
        raise HTTPException(400, "资料内容过短，无法建立索引")
    refined_chunks, engine = await asyncio.to_thread(_refine_chunks, name, raw_chunks)
    vecs = await asyncio.to_thread(retrieval.embed, refined_chunks)

    doc_id = new_id("kd")
    now = time.time()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO knowledge_docs (id, course_id, title, content, chunk_count, engine, uploaded_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, course_id, name.strip()[:80], full_text[:120000], len(refined_chunks), engine, user["id"], now),
        )
        rows = []
        for idx, ch_txt in enumerate(refined_chunks):
            blob = retrieval.pack_vec(vecs[idx]) if vecs is not None else None
            rows.append((new_id("kc"), doc_id, course_id, idx, ch_txt, blob))
        conn.executemany(
            "INSERT INTO knowledge_chunks (id, doc_id, course_id, seq, text, embedding) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    return {
        "id": doc_id, "title": name.strip()[:80], "chunk_count": len(refined_chunks),
        "engine": engine, "semantic_indexed": vecs is not None,
    }


@router.delete("/api/courses/{course_id}/knowledge/{doc_id}")
def delete_knowledge(course_id: str, doc_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    get_course_for_user(course_id, user)
    with db_conn() as conn:
        conn.execute("DELETE FROM knowledge_docs WHERE id=? AND course_id=?", (doc_id, course_id))
    return {"ok": True}


@router.get("/api/courses/{course_id}/dashboard")
def course_dashboard(course_id: str, request: Request) -> dict[str, Any]:
    """课程维度数据看板：历史课次、出勤率趋势、知识库文档与纠错热词。"""
    user = require_user(request)
    course = get_course_for_user(course_id, user)
    with db_conn() as conn:
        docs = [dict(r) for r in conn.execute(
            "SELECT id, title, chunk_count, engine, created_at FROM knowledge_docs WHERE course_id=? ORDER BY created_at DESC",
            (course_id,),
        ).fetchall()]
        hotwords = [dict(r) for r in conn.execute(
            "SELECT learned_word AS word, COUNT(*) AS count FROM correction_memory "
            "WHERE course_id=? AND learned_word<>'' GROUP BY learned_word ORDER BY count DESC LIMIT 30",
            (course_id,),
        ).fetchall()]
        sess_rows = conn.execute(
            "SELECT * FROM sessions WHERE course_id=? ORDER BY started_at DESC LIMIT 30", (course_id,)
        ).fetchall()
        sessions = []
        att_rates = []
        total_sec = 0.0
        for s in sess_rows:
            item_cnt = conn.execute("SELECT COUNT(*) FROM transcript_items WHERE session_id=?", (s["id"],)).fetchone()[0]
            att_total = conn.execute("SELECT COUNT(*) FROM attendance_records WHERE session_id=?", (s["id"],)).fetchone()[0]
            att_ok = conn.execute(
                "SELECT COUNT(*) FROM attendance_records WHERE session_id=? AND status IN ('present','late')",
                (s["id"],),
            ).fetchone()[0]
            rate = round(100 * att_ok / att_total) if att_total else None
            if rate is not None:
                att_rates.append(rate)
            total_sec += float(s["duration_sec"] or 0.0)
            summ = jloads(s["summary_json"], {})
            mm = jloads(s["mindmap_json"], {})
            sessions.append({
                "id": s["id"], "code": s["code"], "title": s["title"], "kind": s["kind"],
                "status": s["status"], "duration_sec": round(float(s["duration_sec"] or 0), 1),
                "started_at": s["started_at"], "ended_at": s["ended_at"],
                "item_count": item_cnt, "attendance_rate": rate,
                "has_summary": bool(summ.get("summary")), "has_mindmap": bool(mm.get("branches")),
                "has_audio": audio_store.data_len(s["code"]) > 0,
            })
    return {
        "course": course,
        "summary": {
            "session_count": len(sessions),
            "total_minutes": round(total_sec / 60.0, 1),
            "attendance_rate": round(sum(att_rates) / len(att_rates)) if att_rates else 0,
            "kb_doc_count": len(docs),
        },
        "knowledge_docs": docs,
        "learned_hotwords": hotwords,
        "sessions": sessions,
    }
