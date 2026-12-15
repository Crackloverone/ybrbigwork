"""内容理解：重点摘要、思维导图、任务抽取、导出、翻译、LLM 配置。

负责：王依娴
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


@router.get("/api/sessions/{code}/summary")
async def session_summary(code: str) -> dict[str, Any]:
    """课后重点摘要：知识库匹配 + 模型润色；模型还没跑完时先给规则兜底。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if not session.ai_summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
    data = dict(session.ai_summary or {})
    data["ready"] = bool(session.ai_summary)
    return {"type": "summary", "code": code, "title": session.title,
            "status": session.status, "data": data}


@router.get("/api/sessions/{code}/mindmap")
async def session_mindmap(code: str, ai: int = 0) -> dict[str, Any]:
    """当前课堂的思维导图：默认规则版；ai=1 返回课后模型版（没有就用规则版兜底）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if ai:
        if not session.ai_mindmap:
            ai_content.generate_mindmap(session, session.course_id, allow_model=False)
        data = dict(session.ai_mindmap or {})
        data["ready"] = bool(session.ai_mindmap)
        data["type"] = "mindmap"
        data["code"] = code
        data["title"] = session.title
        data["stats"] = {"branches": len(data.get("branches") or []),
                         "points": sum(len(b.get("children") or []) for b in data.get("branches") or [])}
        return data
    return session.mindmap_payload()


@router.post("/api/sessions/{code}/generate")
async def session_generate(code: str, token: str = Query(""),
                           payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """老师手动重跑课后摘要/导图；知识库优先，模型不可用自动退回规则版。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    allow_model = True if payload is None else bool(payload.get("model", True))
    result = await asyncio.to_thread(ai_content.generate_all, session,
                                     session.course_id, allow_model)
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, **result}


@router.post("/api/sessions/{code}/summary/edit")
async def session_summary_edit(code: str, token: str = Query(""),
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """教师修正摘要和要点；模型只是助手，最终文字老师说了算。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if not session.ai_summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
    data = dict(session.ai_summary or {})
    summary = str(payload.get("summary") or data.get("summary") or "").strip()[:800]
    points = []
    for p in (payload.get("points") or data.get("points") or [])[:12]:
        if isinstance(p, dict):
            text = str(p.get("text") or "").strip()[:120]
            if text:
                points.append({"text": text, "time": p.get("time") or "", "id": p.get("id")})
        elif str(p).strip():
            points.append({"text": str(p).strip()[:120], "time": "", "id": None})
    data.update({"summary": summary, "points": points, "source": "teacher",
                 "engine": "manual", "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    session.ai_summary = data
    session.touch()
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, "summary": data}


@router.post("/api/sessions/{code}/mindmap/edit")
async def session_mindmap_edit(code: str, token: str = Query(""),
                               payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    if not session.ai_mindmap:
        ai_content.generate_mindmap(session, session.course_id, allow_model=False)
    data = dict(session.ai_mindmap or {})
    if isinstance(payload.get("root"), dict):
        root_label = str(payload["root"].get("label") or "").strip()[:30]
        root_summary = str(payload["root"].get("summary") or "").strip()[:160]
        data["root"] = {"label": root_label or (data.get("root") or {}).get("label", session.title),
                        "summary": root_summary}
    elif str(payload.get("root") or "").strip():
        data["root"] = {"label": str(payload["root"]).strip()[:30],
                        "summary": (data.get("root") or {}).get("summary", "")}
    branches = []
    for b in (payload.get("branches") or data.get("branches") or [])[:8]:
        if not isinstance(b, dict):
            continue
        label = str(b.get("label") or "").strip()[:20]
        children = []
        for c in (b.get("children") or [])[:10]:
            text = str((c or {}).get("text") if isinstance(c, dict) else c).strip()[:100]
            if text:
                children.append({"text": text, "time": (c or {}).get("time", "") if isinstance(c, dict) else ""})
        if label and children:
            branches.append({"label": label, "children": children})
    data.update({"branches": branches, "source": "teacher", "engine": "manual",
                 "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    session.ai_mindmap = data
    session.touch()
    await session.broadcast_all({"type": "ai_content", "summary": session.ai_summary,
                                 "mindmap": session.ai_mindmap})
    return {"ok": True, "mindmap": data}


@router.get("/api/sessions/{code}/content/export")
async def content_export(code: str, fmt: str = Query("md")) -> Any:
    """把摘要、要点、导图、任务和全文收成一份可带走的文稿。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    summary = dict(session.ai_summary or {})
    if not summary:
        ai_content.generate_summary(session, session.course_id, allow_model=False)
        summary = dict(session.ai_summary or {})
    mind = dict(session.ai_mindmap or {})
    if not mind:
        ai_content.generate_mindmap(session, session.course_id, allow_model=False)
        mind = dict(session.ai_mindmap or {})
    points = summary.get("points") or []
    lines = [f"# {session.title}", f"课程：{session.course_name or '—'}　班级：{session.class_name or '—'}",
             f"时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime(session.created_at))}", "",
             "## 课堂回顾", str(summary.get("summary") or ""), "", "## 本节重点"]
    for i, p in enumerate(points, 1):
        t = p.get("time") or ""
        lines.append(f"{i}. {('[' + str(t) + '] ') if t else ''}{p.get('text') or ''}")
    lines += ["", "## 思维导图", f"**{(mind.get('root') or {}).get('label') or session.title}**"]
    for b in mind.get("branches") or []:
        lines.append(f"### {b.get('label') or ''}")
        for c in b.get("children") or []:
            lines.append(f"- {c.get('text') or ''}")
    tasks = (session.closing or {}).get("tasks") or []
    if tasks:
        lines += ["", "## 任务清单"]
        for t in tasks:
            lines.append(f"- [{t.get('kind') or '任务'}] {t.get('text') or ''}")
    lines += ["", "## 课程全记录"]
    for r in session.transcript_rows():
        lines.append(f"- [{r.get('time') or r.get('t') or ''}] {r.get('text') or ''}")
    body = "\n".join(lines)
    if fmt == "html":
        esc = html_lib.escape(body)
        return PlainTextResponse(
            f"<!doctype html><meta charset='utf-8'><title>{html_lib.escape(session.title)}</title>"
            f"<style>body{{max-width:900px;margin:40px auto;font:16px/1.8 -apple-system,Segoe UI,sans-serif;color:#172033}}"
            f"pre{{white-space:pre-wrap}}</style><pre>{esc}</pre>",
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f"inline; filename=class-{code}.html"},
        )
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=class-{code}.md"})


@router.get("/api/sessions/{code}/closing")
async def session_closing(code: str, fmt: str = Query("json")) -> Any:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if fmt == "md":
        return PlainTextResponse(session.closing_markdown(), media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f"attachment; filename=closing-{code}.md"})
    closing = session.ensure_closing()
    return {"type": "closing", "closing": closing, "markdown": session.closing_markdown()} if closing \
        else {"type": "closing", "closing": None}


@router.get("/api/sessions/{code}/llm/config")
async def llm_config(code: str, token: str = Query("")) -> dict[str, Any]:
    """返回模型设置（绝不返回 API Key，只回是否已设置）。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    return api_llm.public_config()


@router.post("/api/sessions/{code}/llm/config")
async def llm_config_save(code: str, token: str = Query(""),
                          payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """保存本机模型设置：auto 本地优先、ollama 只用本地、api 只用远程。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    try:
        return api_llm.save_config(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/sessions/{code}/llm/test")
async def llm_test(code: str, token: str = Query(""),
                   payload: dict[str, Any] | None = Body(None)) -> dict[str, Any]:
    """测试 API 能否连通；可以带未保存的地址/模型/Key，方便边填边测。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if session.teacher_token != token:
        raise HTTPException(403, "令牌无效")
    cfg = api_llm.load_config()
    for key in ("mode", "base_url", "model"):
        if payload and key in payload:
            cfg[key] = payload[key]
    if payload and str(payload.get("api_key") or "").strip():
        cfg["api_key"] = str(payload["api_key"]).strip()
    cfg = api_llm._clean(cfg)
    return api_llm.test_connection(cfg)


@router.get("/api/sessions/{code}/transcript")
async def session_transcript(code: str, fmt: str = "json", q: str = Query(""),
                             only_key: int = Query(0)) -> Any:
    """整节课的全文（从开始到现在的每一句），学生端"全文"面板和存档都用它。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    if fmt == "txt":
        body = session.transcript_text()
        return PlainTextResponse(body, headers={
            "Content-Disposition": f"attachment; filename=transcript-{code}.txt"})
    payload = session.transcript_payload()
    rows = payload.get("items") or []
    keyword = (q or "").strip().lower()
    if keyword:
        rows = [r for r in rows if keyword in str(r.get("text") or "").lower()
                or keyword in str(r.get("bullet") or "").lower()]
    if only_key:
        rows = [r for r in rows if int(r.get("importance") or 0) >= 1]
    return {**payload, "items": rows, "total": len(rows), "query": keyword,
            "only_key": bool(only_key)}


@router.get("/api/sessions/{code}/marks")
async def session_marks(code: str, name: str = "同学") -> dict[str, Any]:
    """某个学生自己收藏的句子；不广播，别人看不到。"""
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.marks_payload((name or "同学").strip()[:12])


@router.post("/api/sessions/{code}/marks")
async def set_mark(code: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return session.toggle_mark(str(payload.get("name") or "同学").strip()[:12],
                               str(payload.get("id") or ""),
                               bool(payload.get("on")))


@router.get("/api/sessions/{code}/my-note")
async def my_note(code: str, name: str = "同学") -> PlainTextResponse:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return PlainTextResponse(session.personal_note((name or "同学").strip()[:12]), media_type="text/markdown; charset=utf-8")


@router.get("/api/sessions/{code}/explain")
async def explain_item(code: str, item: str = Query(...), name: str = Query("")) -> dict[str, Any]:
    """逐句解释：学生点某一条字幕，只回给他一个人。

    不调用大模型：用已经讲过的内容、术语表和课件绑定拼出一份"这句话在讲什么"，
    每条结论都带时间锚点，宁可少说也不编。
    """
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    data = session.explain(item.strip())
    if not data:
        raise HTTPException(404, "这一句已经不在课堂里了")
    return data


@router.get("/api/sessions/{code}/note")
async def get_note(code: str) -> PlainTextResponse:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    return PlainTextResponse(session.note_markdown(), media_type="text/markdown; charset=utf-8")


@router.post("/api/sessions/{code}/hotwords")
async def set_hotwords(code: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    session = SESSIONS.get(code)
    if not session:
        raise HTTPException(404, "课堂不存在")
    material = payload.get("material") or ""
    session.hotwords = extract_hotwords(material)
    await session.broadcast_all({"type": "hotwords", "hotwords": session.hotwords})
    return {"hotwords": session.hotwords}
