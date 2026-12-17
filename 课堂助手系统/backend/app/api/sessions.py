"""课次与「上课内容三大模块」接口：开课/考试签到、重点摘要、时间轴全记录与原声回听、思维导图、纠错与作业发布。"""
from __future__ import annotations

import asyncio
import csv
import html as html_lib
import io
import secrets
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..core import parser
from ..core.security import require_teacher, require_user
from ..db import db_conn, jdumps, jloads, new_id, notify_users
from ..intelligence import capture, synthesizer, text_nlp
from ..speech import audio_store
from ..speech.pipeline import ROOMS
from .classes import get_class_for_user
from .courses import get_course_for_user

router = APIRouter(tags=["sessions"])


class StartSessionReq(BaseModel):
    kind: str = "lecture"   # lecture | exam
    title: str = Field("", max_length=60)
    checkin: bool = True


class CorrectItemReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=400)


class PublishTaskReq(BaseModel):
    title: str = ""
    text: str = ""
    due: str = ""


class EditSummaryReq(BaseModel):
    summary: str = ""
    points: list[dict[str, Any]] = Field(default_factory=list)


class EditMindmapReq(BaseModel):
    root: str = ""
    branches: list[dict[str, Any]] = Field(default_factory=list)


def _new_code(conn: Any) -> str:
    for _ in range(50):
        c = f"{secrets.randbelow(9000) + 1000}"
        if not conn.execute("SELECT 1 FROM sessions WHERE code=?", (c,)).fetchone():
            return c
    return f"{secrets.randbelow(900000) + 100000}"


def _session_by_code(code: str, user: dict[str, Any]) -> dict[str, Any]:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT s.*, c.name AS course_name, cl.name AS class_name "
            "FROM sessions s JOIN courses c ON c.id=s.course_id JOIN classes cl ON cl.id=s.class_id "
            "WHERE s.code=?",
            (code,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "课次不存在")
    get_class_for_user(row["class_id"], user)
    return dict(row)


@router.post("/api/courses/{course_id}/sessions")
def start_session(course_id: str, body: StartSessionReq, request: Request) -> dict[str, Any]:
    """老师选课程开课或开始考试，可选自动开放签到并注入课程知识库+纠错热词表。"""
    user = require_teacher(request)
    course = get_course_for_user(course_id, user)
    cls = get_class_for_user(course["class_id"], user)
    kind = "exam" if body.kind == "exam" else "lecture"
    title = body.title.strip() or f"{course['name']} · {'随堂考试' if kind == 'exam' else '实时课堂'}"

    # 聚合热词：历史人工纠错热词优先 + 课程知识库文档术语
    hotwords: list[str] = []
    with db_conn() as conn:
        corr = conn.execute(
            "SELECT learned_word FROM correction_memory WHERE course_id=? AND learned_word<>'' "
            "GROUP BY learned_word ORDER BY COUNT(*) DESC LIMIT 24",
            (course_id,),
        ).fetchall()
        hotwords.extend(r["learned_word"] for r in corr)
        docs = conn.execute("SELECT title, content FROM knowledge_docs WHERE course_id=? LIMIT 6", (course_id,)).fetchall()
        kb_text = "\n".join(f"{r['title'].rsplit('.', 1)[0]}\n{r['content'][:3000]}" for r in docs)
        for w in parser.extract_hotwords(kb_text, limit=40):
            if w not in hotwords and len(hotwords) < 60:
                hotwords.append(w)

        sid = new_id("se")
        code = _new_code(conn)
        now = time.time()
        conn.execute(
            "INSERT INTO sessions (id, code, class_id, course_id, teacher_id, title, kind, status, "
            "checkin_open, recording, duration_sec, hotwords_json, summary_json, mindmap_json, metrics_json, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?, 1, 0.0, ?, '{}', '{}', '{}', ?)",
            (sid, code, course["class_id"], course_id, user["id"], title, kind, int(body.checkin), jdumps(hotwords), now),
        )
        # 预填全班花名册考勤表（默认缺勤，签到后自动变 present）
        if cls["members"]:
            conn.executemany(
                "INSERT OR IGNORE INTO attendance_records (id, session_id, class_id, student_id, student_name, status, note, checked_at) "
                "VALUES (?, ?, ?, ?, ?, 'absent', '', NULL)",
                [(new_id("at"), sid, course["class_id"], m["id"], m["display_name"]) for m in cls["members"]],
            )

    notify_users(
        [m["id"] for m in cls["members"]],
        "class_start",
        f"{'考试' if kind == 'exam' else '上课'}开始：{title}",
        f"{'已开放签到，请立即进入课堂点击「我到了」' if body.checkin else '请进入课堂同步观看实时字幕'}",
        f"/classroom/{code}",
    )
    ROOMS.get(code)
    return {
        "id": sid, "code": code, "title": title, "kind": kind,
        "class_id": course["class_id"], "course_id": course_id,
        "checkin_open": body.checkin, "hotwords": hotwords,
    }


@router.get("/api/sessions/{code}")
def get_session(code: str, request: Request) -> dict[str, Any]:
    user = require_user(request)
    sess = _session_by_code(code, user)
    room = ROOMS.get(code)
    return {
        "id": sess["id"], "code": sess["code"], "title": sess["title"], "kind": sess["kind"],
        "class_id": sess["class_id"], "class_name": sess["class_name"],
        "course_id": sess["course_id"], "course_name": sess["course_name"],
        "teacher_id": sess["teacher_id"],
        "status": room.status if room else sess["status"],
        "checkin_open": room.checkin_open if room else bool(sess["checkin_open"]),
        "recording": room.recording if room else bool(sess["recording"]),
        "duration_sec": round(room.clock, 1) if room else sess["duration_sec"],
        "hotwords": room.hotwords if room else jloads(sess["hotwords_json"], []),
        "metrics": room.metrics_summary() if room else jloads(sess["metrics_json"], {}),
        "attendance": room.attendance_snapshot() if room else None,
        "audio": audio_store.audio_meta(code),
        "started_at": sess["started_at"], "ended_at": sess["ended_at"],
    }


@router.get("/api/sessions/{code}/content")
async def get_session_content(code: str, request: Request) -> dict[str, Any]:
    """一次返回上课内容三大子模块：重点摘要 + 时间轴全记录 + 思维导图（含 Markmap Markdown）。"""
    user = require_user(request)
    sess = _session_by_code(code, user)
    is_teacher = user["role"] in ("teacher", "admin") and (user["role"] == "admin" or sess["teacher_id"] == user["id"])

    summary = jloads(sess["summary_json"], {})
    mindmap = jloads(sess["mindmap_json"], {})
    with db_conn() as conn:
        item_count = conn.execute("SELECT COUNT(*) FROM transcript_items WHERE session_id=?", (sess["id"],)).fetchone()[0]
    need_ai = (
        item_count >= 1
        and (
            not summary.get("summary")
            or not mindmap.get("branches")
            or (summary.get("source") not in ("model", "teacher"))
            or (mindmap.get("source") not in ("model", "teacher"))
        )
    )
    if need_ai:
        gen = await asyncio.to_thread(synthesizer.synthesize_session, sess["id"], True)
        summary = gen.get("summary") or summary
        mindmap = gen.get("mindmap") or mindmap

    with db_conn() as conn:
        raw_items = conn.execute(
            "SELECT * FROM transcript_items WHERE session_id=? ORDER BY seq", (sess["id"],)
        ).fetchall()
        tasks = [dict(r) for r in conn.execute(
            "SELECT * FROM captured_tasks WHERE session_id=? ORDER BY created_at DESC", (sess["id"],)
        ).fetchall()]
        att = [dict(r) for r in conn.execute(
            "SELECT * FROM attendance_records WHERE session_id=? ORDER BY student_name", (sess["id"],)
        ).fetchall()]

    items = []
    for r in raw_items:
        redacted = bool(r["redacted"])
        items.append({
            "id": r["id"], "seq": r["seq"], "t0": r["t0"], "t1": r["t1"],
            "time": text_nlp.fmt_time(r["t0"]), "speaker": r["speaker"],
            "text": "（该句涉及个人信息，已按隐私策略过滤）" if (redacted and not is_teacher) else r["text"],
            "bullet": "" if (redacted and not is_teacher) else r["bullet"],
            "kinds": jloads(r["kinds_json"], []), "importance": r["importance"],
            "conf": r["conf"], "rescore": r["rescore"], "redacted": redacted,
            "corrected": bool(r["corrected"]), "suspect": jloads(r["suspect_json"], []),
            "kb_hit": jloads(r["kb_hit_json"], {}),
        })

    # 动态刷新最新任务与出勤状态
    summary["events"] = synthesizer._build_events(tasks, att)
    if not mindmap.get("markdown"):
        mindmap["markdown"] = synthesizer.mindmap_to_markdown(mindmap)

    return {
        "session": {
            "id": sess["id"], "code": sess["code"], "title": sess["title"], "kind": sess["kind"],
            "class_id": sess["class_id"], "class_name": sess["class_name"],
            "course_id": sess["course_id"], "course_name": sess["course_name"],
            "status": sess["status"], "duration_sec": sess["duration_sec"],
            "started_at": sess["started_at"], "ended_at": sess["ended_at"],
            "is_teacher": is_teacher,
        },
        "audio": audio_store.audio_meta(code),
        "summary": summary,
        "transcript": items,
        "mindmap": mindmap,
    }


@router.post("/api/sessions/{code}/synthesize")
async def regenerate_content(code: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    res = await asyncio.to_thread(synthesizer.synthesize_session, sess["id"], True)
    return {"ok": True, **res}


@router.post("/api/sessions/{code}/summary/edit")
def edit_summary(code: str, body: EditSummaryReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    cur = jloads(sess["summary_json"], {})
    cur["summary"] = body.summary.strip()[:800]
    if body.points:
        cur["points"] = body.points[:12]
    cur["source"] = "teacher"
    cur["engine"] = "manual"
    with db_conn() as conn:
        conn.execute("UPDATE sessions SET summary_json=? WHERE id=?", (jdumps(cur), sess["id"]))
    return {"ok": True, "summary": cur}


@router.post("/api/sessions/{code}/mindmap/edit")
def edit_mindmap(code: str, body: EditMindmapReq, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    cur = jloads(sess["mindmap_json"], {})
    cur["root"] = {"label": body.root.strip()[:30] or sess["title"], "summary": (cur.get("root") or {}).get("summary", "")}
    cur["branches"] = body.branches[:10]
    cur["markdown"] = synthesizer.mindmap_to_markdown(cur)
    cur["source"] = "teacher"
    cur["engine"] = "manual"
    with db_conn() as conn:
        conn.execute("UPDATE sessions SET mindmap_json=? WHERE id=?", (jdumps(cur), sess["id"]))
    return {"ok": True, "mindmap": cur}


@router.post("/api/sessions/{code}/items/{item_id}/correct")
async def correct_item(code: str, item_id: str, body: CorrectItemReq, request: Request) -> dict[str, Any]:
    """教师纠错某句字幕，自动学习差异词写入课程热词记忆库。"""
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    new_text = body.text.strip()
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM transcript_items WHERE id=? AND session_id=?", (item_id, sess["id"])).fetchone()
        if not row:
            raise HTTPException(404, "字幕条目不存在")
        learned = text_nlp.learn_hotword_from_diff(row["text"], new_text)
        kinds, imp = text_nlp.classify(new_text)
        bullet = text_nlp.compress(new_text)
        conn.execute(
            "UPDATE transcript_items SET text=?, bullet=?, kinds_json=?, importance=?, "
            "conf=0.99, corrected=1, suspect_json='[]' WHERE id=?",
            (new_text, bullet, jdumps(kinds), imp, item_id),
        )
        if learned:
            conn.execute(
                "INSERT INTO correction_memory (course_id, session_id, old_text, new_text, learned_word, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sess["course_id"], sess["id"], row["text"][:200], new_text[:200], learned, time.time()),
            )
    room = ROOMS.get(code)
    if room and learned and learned not in room.hotwords:
        room.hotwords.insert(0, learned)
        room.hotwords = room.hotwords[:60]
        room.persist_state()
    return {"ok": True, "learned": learned, "text": new_text}


@router.post("/api/sessions/{code}/tasks/{task_id}/publish")
async def publish_captured_task(code: str, task_id: str, body: PublishTaskReq, request: Request) -> dict[str, Any]:
    """教师手动核对、设置内容与截止时间，正式发布语音捕获的作业/随堂练习/点名。"""
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    cls = get_class_for_user(sess["class_id"], user)
    with db_conn() as conn:
        t = conn.execute("SELECT * FROM captured_tasks WHERE id=? AND session_id=?", (task_id, sess["id"])).fetchone()
        if not t:
            raise HTTPException(404, "任务不存在")
        final_title = body.title.strip() or t["title"]
        final_text = body.text.strip() or t["polished_text"] or t["raw_text"]
        final_due = body.due.strip() or t["due_text"]
        asg_id = t["assignment_id"]
        if t["kind"] in ("homework", "quiz") and not asg_id:
            asg_id = new_id("asg")
            conn.execute(
                "INSERT INTO assignments (id, class_id, course_id, session_id, kind, title, content, "
                "questions_json, due_at, allow_late, max_score, status, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '[]', NULL, 1, 100.0, 'published', ?, ?)",
                (asg_id, sess["class_id"], sess["course_id"], sess["id"], t["kind"],
                 final_title[:80], final_text[:1000] + (f"\n（截止：{final_due}）" if final_due else ""),
                 user["id"], time.time()),
            )
        conn.execute(
            "UPDATE captured_tasks SET title=?, polished_text=?, due_text=?, status='published', assignment_id=? WHERE id=?",
            (final_title, final_text, final_due, asg_id, task_id),
        )
    notify_users(
        [m["id"] for m in cls["members"]],
        "task_published",
        f"老师发布了课堂{capture.KIND_LABEL.get(t['kind'], '任务')}：{final_title}",
        final_text[:120],
        f"/classes/{sess['class_id']}?tab=tasks",
    )
    room = ROOMS.get(code)
    if room:
        if t["kind"] == "rollcall":
            room.checkin_open = True
            room.persist_state()
            await room.broadcast_all({"type": "attendance", "attendance": room.attendance_snapshot()})
        await room.broadcast_all({
            "type": "task_published",
            "task": {"id": task_id, "kind": t["kind"], "title": final_title, "text": final_text, "due": final_due, "assignment_id": asg_id},
        })
    return {"ok": True, "assignment_id": asg_id}


@router.post("/api/sessions/{code}/tasks/{task_id}/ignore")
def ignore_captured_task(code: str, task_id: str, request: Request) -> dict[str, Any]:
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    with db_conn() as conn:
        conn.execute("UPDATE captured_tasks SET status='ignored' WHERE id=? AND session_id=?", (task_id, sess["id"]))
    return {"ok": True}


@router.get("/api/sessions/{code}/export")
async def export_session_content(code: str, request: Request, fmt: str = Query("md")) -> PlainTextResponse:
    data = await get_session_content(code, request)
    s = data["session"]
    sm = data["summary"]
    mm = data["mindmap"]
    lines = [
        f"# {s['title']}",
        f"班级：{s['class_name']} | 课程：{s['course_name']} | 课程码：{s['code']}",
        "", "## 一、重点摘要总览", sm.get("summary") or "",
    ]
    if sm.get("key_concepts"):
        lines += ["", "## 二、核心概念精讲"]
        for kc in sm["key_concepts"]:
            lines.append(f"- **{kc.get('term')}**：{kc.get('explanation')}")
    lines += ["", "## 三、知识模块精要"]
    for ch in sm.get("chapters") or []:
        t_rng = f" ({ch.get('start_time', '')} - {ch.get('end_time', '')})" if ch.get("start_time") else ""
        lines.append(f"### {ch.get('title')}{t_rng}")
        if ch.get("summary"):
            lines.append(ch["summary"])
        for b in ch.get("bullets") or []:
            tag = f"[{b.get('time')}] " if b.get("time") else ""
            lines.append(f"- {tag}{b.get('text', '')}")
    if sm.get("exam_tips"):
        lines += ["", "## 四、重难点与考点提示"]
        lines.extend(f"- {t}" for t in sm["exam_tips"])
    if sm.get("study_advice"):
        lines += ["", "## 五、课后复习建议", sm["study_advice"]]
    lines += ["", "## 六、思维导图大纲", mm.get("markdown") or "", "", "## 七、课程全记录"]
    for it in data["transcript"]:
        lines.append(f"- [{it['time']}] ({it['speaker']}) {it['text']}")
    body = "\n".join(lines)
    if fmt == "html":
        return PlainTextResponse(
            f"<!doctype html><meta charset='utf-8'><title>{html_lib.escape(s['title'])}</title>"
            f"<style>body{{max-width:920px;margin:40px auto;font:15px/1.8 system-ui,sans-serif;color:#111827}}"
            f"pre{{white-space:pre-wrap;font-family:inherit}}</style><pre>{html_lib.escape(body)}</pre>",
            media_type="text/html; charset=utf-8",
        )
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=session-{code}.md"})


@router.get("/api/sessions/{code}/attendance.csv")
def export_attendance_csv(code: str, request: Request) -> PlainTextResponse:
    user = require_teacher(request)
    sess = _session_by_code(code, user)
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM attendance_records WHERE session_id=? ORDER BY student_name", (sess["id"],)).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["学生姓名", "考勤状态", "备注", "签到时间"])
    labels = {"present": "已到", "late": "迟到", "leave": "请假", "absent": "缺勤"}
    for r in rows:
        t = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["checked_at"])) if r["checked_at"] else ""
        w.writerow([r["student_name"], labels.get(r["status"], r["status"]), r["note"], t])
    return PlainTextResponse("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=attendance-{code}.csv"})


@router.get("/api/sessions/{code}/audio")
def stream_session_audio(code: str, request: Request):
    """整节课原声流式回听（支持 HTTP 206 Range 精准拖动进度条）。"""
    total_data = audio_store.data_len(code)
    if total_data <= 0:
        raise HTTPException(404, "本节课暂无原声录音")
    total = total_data + 44
    rng = request.headers.get("range") or ""
    if rng.startswith("bytes="):
        spec = rng.split("=", 1)[1].split(",")[0]
        a_s, _, b_s = spec.partition("-")
        start = max(0, min(int(a_s) if a_s else 0, total - 1))
        end = max(start, min(int(b_s) if b_s else total - 1, total - 1))
        if start < 44:
            head = audio_store.wav_header(total_data)[start:min(44, end + 1)]
            body_len = (end - start + 1) - len(head)
            content = head + audio_store.read_slice_bytes(audio_store.pcm_path(code), max(0, start - 44), body_len)
        else:
            content = audio_store.read_slice_bytes(audio_store.pcm_path(code), start - 44, end - start + 1)
        return Response(content=content, status_code=206, media_type="audio/wav", headers={
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Accept-Ranges": "bytes", "Content-Length": str(len(content)), "Cache-Control": "no-store",
        })
    return StreamingResponse(audio_store.stream_wav(code), media_type="audio/wav",
                             headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"})


@router.get("/api/sessions/{code}/audio/clip")
def clip_session_audio(code: str, t: float = Query(0.0), dur: float = Query(6.0)):
    wav = audio_store.read_wav_clip(code, max(0.0, t), max(1.0, min(20.0, dur)))
    if not wav:
        raise HTTPException(404, "该时段无原声录音")
    return Response(content=wav, media_type="audio/wav")


@router.post("/api/sessions/{code}/demo")
async def run_demo_lecture(code: str, request: Request) -> dict[str, Any]:
    """演练模式：无需麦克风即可实时演示三行字幕、自然点名、随堂练习与课后作业自动识别。"""
    user = require_teacher(request)
    _session_by_code(code, user)
    room = ROOMS.get(code)
    if not room:
        raise HTTPException(404, "课次不存在")
    roster = room.roster_names()
    sample_student = roster[0] if roster else "张伟"
    lines = [
        "同学们好，今天我们重点学习二叉树的三种深度优先遍历方式。",
        "前序遍历的定义是先访问根节点，再递归遍历左子树，最后遍历右子树。",
        "中序遍历对于二叉搜索树非常关键，考试必考：中序遍历的结果一定是一个递增有序序列。",
        "时间复杂度推导很简单，因为每个节点只访问一次，所以时间复杂度等于 O(n)。",
        f"请{sample_student}同学回答一下，后序遍历最后一个访问的是哪个节点？",
        "下面做一个随堂练习，限时3分钟，画出给定二叉树的前序和中序遍历序列。",
        "今天的课后作业是完成教材第45页第2题和第3题，下周一上课前提交。",
    ]

    async def _feed() -> None:
        room.status = "live"
        room.persist_state()
        await room.broadcast_all({"type": "status", "status": "live", "clock": round(room.clock, 1)})
        for text in lines:
            # 先推模拟流式前缀，体验三行实时字幕
            for cut in (max(3, len(text) // 3), max(6, len(text) * 2 // 3)):
                await room.broadcast_all({
                    "type": "partial", "text": text[:cut],
                    "committed": text[:max(0, cut - 3)], "tail": text[max(0, cut - 3):cut],
                    "speaker": "师", "streaming": True,
                })
                await asyncio.sleep(0.25)
            t0 = room.clock
            room.clock += 4.5
            item = room.save_item(text, t0, room.clock, speaker="师", conf=0.96, rescore="agree")
            if item:
                await room.broadcast_item(item)
                task = room.create_captured_task(item["text"], item["id"], item["t0"])
                if task:
                    await room.broadcast_teachers({"type": "task_captured", "task": task})
                    got = await asyncio.to_thread(capture.polish_with_llm, task["kind"], task["raw_text"], task["due_text"])
                    with db_conn() as conn:
                        conn.execute(
                            "UPDATE captured_tasks SET title=?, polished_text=?, due_text=?, polish_engine=? WHERE id=?",
                            (got["title"], got["text"], got["due"], got["engine"], task["id"]),
                        )
                        row = conn.execute("SELECT * FROM captured_tasks WHERE id=?", (task["id"],)).fetchone()
                    if row:
                        td = dict(row)
                        td["targets"] = jloads(td.get("targets_json"), [])
                        td["anchor_time"] = text_nlp.fmt_time(td.get("anchor_t0", 0))
                        await room.broadcast_teachers({"type": "task_updated", "task": td})
            await asyncio.sleep(0.4)
        room.persist_state()
        try:
            res = await asyncio.to_thread(synthesizer.synthesize_session, room.session_id, True)
            await room.broadcast_all({
                "type": "content_ready", "code": room.code,
                "summary": res.get("summary"), "mindmap": res.get("mindmap"),
            })
        except Exception:
            pass

    asyncio.create_task(_feed())
    return {"ok": True, "count": len(lines)}
