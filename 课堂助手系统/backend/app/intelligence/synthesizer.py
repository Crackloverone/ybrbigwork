"""课后 AI 深度内容合成引擎：
先匹配课程知识库，再交由本地 Ollama 或远程 API 大模型对老师口语讲授进行**语义重构、去口语化、逻辑归类与知识提炼**，
产出会议级结构化重点摘要（核心概览 / 概念精讲 / 主题模块 / 考点与复习建议）与 3–4 层深度逻辑思维导图（Markmap）。
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

from ..core import llm
from ..db import db_conn, jdumps, jloads
from . import retrieval
from .text_nlp import fmt_time

_SYNTH_LOCKS: dict[str, threading.Lock] = {}
_SYNTH_GUARD = threading.Lock()


def _session_lock(session_id: str) -> threading.Lock:
    with _SYNTH_GUARD:
        lock = _SYNTH_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SYNTH_LOCKS[session_id] = lock
        return lock


def _load_session_context(session_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    with db_conn() as conn:
        sess = conn.execute(
            "SELECT s.*, c.name AS course_name, cl.name AS class_name "
            "FROM sessions s JOIN courses c ON c.id=s.course_id JOIN classes cl ON cl.id=s.class_id "
            "WHERE s.id=?",
            (session_id,),
        ).fetchone()
        if not sess:
            return None, [], [], []
        items = [
            {
                "id": r["id"], "seq": r["seq"], "t0": round(float(r["t0"]), 1), "t1": round(float(r["t1"]), 1),
                "time": fmt_time(r["t0"]), "speaker": r["speaker"], "text": r["text"],
                "bullet": r["bullet"], "kinds": jloads(r["kinds_json"], []),
                "importance": r["importance"], "redacted": bool(r["redacted"]),
            }
            for r in conn.execute(
                "SELECT * FROM transcript_items WHERE session_id=? ORDER BY seq", (session_id,)
            ).fetchall()
        ]
        tasks = [dict(r) for r in conn.execute(
            "SELECT * FROM captured_tasks WHERE session_id=? ORDER BY created_at DESC", (session_id,)
        ).fetchall()]
        attendance = [dict(r) for r in conn.execute(
            "SELECT * FROM attendance_records WHERE session_id=? ORDER BY student_name", (session_id,)
        ).fetchall()]
    return dict(sess), items, tasks, attendance


def _select_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保留尽可能完整的老师讲授全文（最多 80 句），供大模型通读理解全课脉络。"""
    teacher_items = [it for it in items if it["speaker"] != "他" and not it["redacted"] and len(it["text"]) >= 3]
    if not teacher_items:
        teacher_items = [it for it in items if not it["redacted"] and len(it["text"]) >= 3]
    if len(teacher_items) <= 80:
        return teacher_items
    # 超长课堂：保留所有高重要度句 + 均匀采样其余句，确保不丢关键知识
    must = {it["id"] for it in teacher_items if it["importance"] >= 2}
    picked = [it for it in teacher_items if it["id"] in must]
    if len(picked) < 60:
        rest = [it for it in teacher_items if it["id"] not in must]
        need = 80 - len(picked)
        step = max(1.0, len(rest) / max(1, need))
        extra = [rest[min(int(i * step), len(rest) - 1)] for i in range(min(need, len(rest)))]
        picked_ids = {x["id"] for x in picked} | {x["id"] for x in extra}
        return [it for it in teacher_items if it["id"] in picked_ids]
    step = len(picked) / 80
    return [picked[min(int(i * step), len(picked) - 1)] for i in range(80)]


def _build_events(tasks: list[dict[str, Any]], attendance: list[dict[str, Any]]) -> dict[str, Any]:
    checked = [a["student_name"] for a in attendance if a["status"] in ("present", "late")]
    absent = [a["student_name"] for a in attendance if a["status"] == "absent"]
    leave = [a["student_name"] for a in attendance if a["status"] == "leave"]
    total = len(attendance)

    callouts, pending_tasks, published_tasks = [], [], []
    for t in tasks:
        targets = jloads(t.get("targets_json"), [])
        entry = {
            "id": t["id"], "kind": t["kind"], "title": t["title"],
            "text": t["polished_text"] or t["raw_text"], "raw_text": t["raw_text"],
            "due": t["due_text"], "due_date": t["due_date"], "status": t["status"],
            "polish_engine": t["polish_engine"], "anchor_item_id": t["anchor_item_id"],
            "anchor_t0": t["anchor_t0"], "anchor_time": fmt_time(t["anchor_t0"]),
            "targets": targets, "assignment_id": t["assignment_id"],
        }
        if t["kind"] == "rollcall" and targets:
            callouts.append(entry)
        if t["status"] == "pending":
            pending_tasks.append(entry)
        elif t["status"] == "published":
            published_tasks.append(entry)
    return {
        "attendance": {
            "total": total, "checked": len(checked), "leave": len(leave), "absent": len(absent),
            "rate": round(100 * len(checked) / total) if total else 0,
            "checked_names": checked, "leave_names": leave, "absent_names": absent,
        },
        "callouts": callouts,
        "pending_tasks": pending_tasks,
        "published_tasks": published_tasks,
    }


def _rule_chapters(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    n_groups = min(4, max(1, (len(rows) + 3) // 4))
    size = max(1, (len(rows) + n_groups - 1) // n_groups)
    chapters = []
    for gi in range(0, len(rows), size):
        chunk = rows[gi:gi + size]
        lead = re.split(r"[，。；：:！？]", chunk[0]["bullet"] or chunk[0]["text"])[0][:16]
        chapters.append({
            "title": lead if len(lead) >= 4 else f"知识模块 {len(chapters) + 1}",
            "start_time": chunk[0]["time"],
            "end_time": chunk[-1]["time"],
            "t0": chunk[0]["t0"],
            "summary": (chunk[0]["bullet"] or chunk[0]["text"])[:90],
            "bullets": [
                {"text": (r["bullet"] or r["text"])[:88], "time": r["time"], "t0": r["t0"], "item_id": r["id"]}
                for r in chunk[:5]
            ],
        })
    return chapters


def _render_mindmap_nodes(nodes: list[dict[str, Any]], depth: int = 0) -> list[str]:
    """递归渲染 2~4 层嵌套思维导图节点为 Markmap Markdown。"""
    lines: list[str] = []
    indent = "  " * depth
    for n in nodes:
        if not isinstance(n, dict):
            continue
        txt = str(n.get("text") or n.get("label") or "").strip()
        if not txt:
            continue
        t = str(n.get("time") or "").strip()
        suffix = f" `{t}`" if t else ""
        lines.append(f"{indent}- {txt}{suffix}")
        sub = n.get("children") or []
        if sub and depth < 3:
            lines.extend(_render_mindmap_nodes(sub, depth + 1))
    return lines


def mindmap_to_markdown(mm: dict[str, Any]) -> str:
    """将多层级结构化导图转为 Markmap 标准 Markdown（支持 3–4 层知识树与溯源时间锚点）。"""
    root_label = (mm.get("root") or {}).get("label") if isinstance(mm.get("root"), dict) else str(mm.get("root") or "本节课")
    lines = [f"# {root_label}"]
    for b in mm.get("branches") or []:
        if not isinstance(b, dict):
            continue
        lbl = str(b.get("label") or "知识模块").strip()
        lines.append(f"## {lbl}")
        lines.extend(_render_mindmap_nodes(b.get("children") or [], depth=0))
    return "\n".join(lines)


def _format_transcript_for_llm(rows: list[dict[str, Any]], max_chars: int = 5800) -> str:
    parts: list[str] = []
    total = 0
    for i, r in enumerate(rows, 1):
        line = f"[{i}] ({r['time']}) {r['text']}"
        if total + len(line) > max_chars:
            break
        parts.append(line)
        total += len(line) + 1
    return "\n".join(parts)


def _lookup_ref(ref_id: Any, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    try:
        idx = int(ref_id)
        if 1 <= idx <= len(rows):
            return rows[idx - 1]
    except (TypeError, ValueError):
        pass
    return None


def synthesize_session(session_id: str, use_llm: bool = True) -> dict[str, Any]:
    """执行完整课后 AI 深度加工：知识库首次语义匹配 → 大模型重构优化摘要与多层级思维导图 → 持久化。"""
    lock = _session_lock(session_id)
    with lock:
        sess, items, tasks, attendance = _load_session_context(session_id)
        if not sess:
            return {}
        rows = _select_rows(items)
        events = _build_events(tasks, attendance)
        hotwords = jloads(sess.get("hotwords_json"), [])

        # Step 1: 知识库第一次语义匹配（bge-small-zh + BM25）
        query = " ".join((r["bullet"] or r["text"]) for r in rows[:24])[:2200]
        kb_refs = retrieval.search_course_knowledge(sess["course_id"], query, top_k=4) if rows else []
        kb_mode = "matched" if kb_refs else "transcript_only"
        keywords = [w for w in hotwords if any(w in r["text"] for r in rows)][:10]

        # Step 2: 大模型深度提炼重点摘要（去口语化 + 逻辑重组 + 概念精讲 + 考点建议）
        summary_obj = _synthesize_summary(sess, rows, kb_refs, kb_mode, keywords, events, use_llm)
        # Step 3: 大模型深度构建 3–4 层概念知识思维导图
        mindmap_obj = _synthesize_mindmap(sess, rows, kb_refs, kb_mode, summary_obj, use_llm)

        with db_conn() as conn:
            conn.execute(
                "UPDATE sessions SET summary_json=?, mindmap_json=? WHERE id=?",
                (jdumps(summary_obj), jdumps(mindmap_obj), session_id),
            )
        return {"summary": summary_obj, "mindmap": mindmap_obj}


def _synthesize_summary(sess: dict[str, Any], rows: list[dict[str, Any]], kb_refs: list[dict[str, Any]],
                        kb_mode: str, keywords: list[str], events: dict[str, Any], use_llm: bool) -> dict[str, Any]:
    if use_llm and rows:
        transcript_block = _format_transcript_for_llm(rows, max_chars=5200)
        kb_text = "\n\n".join(
            f"《{r['title']}》（语义相关度 {round(r['score'] * 100)}%）\n{r['text'][:850]}" for r in kb_refs
        ) or "（本课程未上传知识库，请直接深度研读上方老师授课全文，提炼结构化知识）"

        prompt = f"""你是资深高校教学内容编辑与知识架构师。请深度阅读老师的整堂课授课记录（口语较多、可能存在重复或跳讲）和课程知识库参考资料，进行**语义理解、去口语化、逻辑归类与书面化提炼**，生成真正高质量的「课后精炼重点摘要」。

重要原则（必须遵守）：
1. **禁止按时间流水账照搬老师原话！** 请打破口语顺序，按「知识逻辑模块」重新组织内容，把零散讲解整合成精准、凝练、专业、可直接用于复习的书面表达。
2. 剔除寒暄、口头禅、课堂纪律与重复啰嗦的话；如果老师先讲了一部分后面又补充了细节，请合并到一个完整的知识要点中。
3. 优先融合知识库中的标准术语、定义和公式，但绝不凭空编造老师完全没涉及的页码、作业或数字。
4. 每条提炼后的要点附带最相关的 `ref_id`（对应下方原话编号，仅用于点击溯源听原声）。

严格只输出合法 JSON，格式如下：
{{
  "summary": "100-220字高度凝练的课程总览：用专业书面语概括本节课的核心主题、知识主线、关键结论与核心收获",
  "keywords": ["核心术语1", "核心术语2", "核心术语3", "核心术语4"],
  "key_concepts": [
    {{"term": "核心概念或方法名", "explanation": "30-80字精准书面解释（结合课堂讲解与知识库，说清是什么/为什么/怎么用）", "ref_id": 2}}
  ],
  "chapters": [
    {{
      "title": "6-18字逻辑主题模块名（非阶段1/2，而是知识主题）",
      "summary": "35-85字本模块核心逻辑综述",
      "bullets": [
        {{"text": "25-75字经你重新提炼润色的书面知识要点（不要照抄口语原句）", "ref_id": 3}}
      ]
    }}
  ],
  "exam_tips": [
    "经你归纳的本节核心考点、易错点或需要重点掌握的结论（15-55字）"
  ],
  "study_advice": "40-90字针对本节课知识与作业的课后复习建议"
}}

课程：{sess['course_name']} · {sess['title']}
老师授课全文记录（编号仅作溯源参考）：
{transcript_block}

课程知识库匹配资料：
{kb_text}"""

        got = llm.chat_json(
            prompt,
            "你是严谨的高校课程知识提炼专家。请把零散口语重构成清晰、书面化、高密度的复习摘要，只输出合法 JSON。",
            max_tokens=1700,
            temperature=0.25,
        )
        if got:
            data, engine = got
            summary_txt = str(data.get("summary") or "").strip()
            if len(summary_txt) >= 16:
                # 解析核心概念精讲
                key_concepts = []
                for kc in (data.get("key_concepts") or [])[:6]:
                    if not isinstance(kc, dict):
                        continue
                    term = str(kc.get("term") or "").strip()[:28]
                    exp = str(kc.get("explanation") or "").strip()[:140]
                    if term and exp:
                        ref = _lookup_ref(kc.get("ref_id"), rows)
                        key_concepts.append({
                            "term": term,
                            "explanation": exp,
                            "time": ref["time"] if ref else "",
                            "t0": ref["t0"] if ref else 0.0,
                            "item_id": ref["id"] if ref else "",
                        })

                # 解析经大模型重组的知识主题模块与书面化要点
                chapters = []
                points = []
                for ch in (data.get("chapters") or [])[:6]:
                    if not isinstance(ch, dict):
                        continue
                    title = str(ch.get("title") or "").strip()[:28]
                    ch_sum = str(ch.get("summary") or "").strip()[:140]
                    raw_bullets = ch.get("bullets") or []
                    bullets = []
                    times_in_ch: list[dict[str, Any]] = []
                    for b in raw_bullets[:6]:
                        if isinstance(b, str) and len(b.strip()) >= 4:
                            bullets.append({"text": b.strip()[:120], "time": "", "t0": 0.0, "item_id": ""})
                        elif isinstance(b, dict):
                            txt = str(b.get("text") or "").strip()[:120]
                            if len(txt) < 4:
                                continue
                            ref = _lookup_ref(b.get("ref_id") or b.get("id"), rows)
                            if ref:
                                times_in_ch.append(ref)
                            item = {
                                "text": txt,
                                "time": ref["time"] if ref else "",
                                "t0": ref["t0"] if ref else 0.0,
                                "item_id": ref["id"] if ref else "",
                            }
                            bullets.append(item)
                            if len(points) < 8:
                                points.append(item)
                    # 兼容模型只输出 point_ids 的旧格式
                    if not bullets and ch.get("point_ids"):
                        pids = [int(x) for x in ch["point_ids"] if str(x).isdigit() and 1 <= int(x) <= len(rows)]
                        for idx in dict.fromkeys(pids):
                            r = rows[idx - 1]
                            times_in_ch.append(r)
                            bullets.append({"text": (r["bullet"] or r["text"])[:100], "time": r["time"], "t0": r["t0"], "item_id": r["id"]})

                    if title and (bullets or ch_sum):
                        times_in_ch.sort(key=lambda x: x["t0"])
                        chapters.append({
                            "title": title,
                            "start_time": times_in_ch[0]["time"] if times_in_ch else "",
                            "end_time": times_in_ch[-1]["time"] if times_in_ch else "",
                            "t0": times_in_ch[0]["t0"] if times_in_ch else 0.0,
                            "summary": ch_sum,
                            "bullets": bullets,
                        })

                exam_tips = [str(x).strip()[:90] for x in (data.get("exam_tips") or []) if str(x).strip()][:5]
                study_advice = str(data.get("study_advice") or "").strip()[:180]
                ai_kws = [str(k).strip()[:18] for k in (data.get("keywords") or []) if str(k).strip()][:10]

                return {
                    "summary": summary_txt[:650],
                    "keywords": ai_kws or keywords,
                    "key_concepts": key_concepts,
                    "chapters": chapters or _rule_chapters(rows),
                    "points": points or [{"text": (r["bullet"] or r["text"])[:85], "time": r["time"], "t0": r["t0"], "item_id": r["id"]} for r in rows[:6]],
                    "exam_tips": exam_tips,
                    "study_advice": study_advice,
                    "kb_refs": kb_refs, "kb_mode": kb_mode, "events": events,
                    "engine": engine, "source": "model", "optimized": True, "generated_at": time.time(),
                }

    # 无可用大模型时的结构化兜底
    chapters = _rule_chapters(rows)
    lead_sum = "；".join((r["bullet"] or r["text"])[:46] for r in rows[:3]) if rows else "本节课尚未记录足够文本。"
    return {
        "summary": f"本节《{sess['title']}》共记录 {len(rows)} 条讲授记录，主要涉及：{lead_sum}。（当前未连接 AI 模型，配置本地 Ollama 或远程 API 后点击「AI 重算」即可生成深度优化摘要）" if rows else lead_sum,
        "keywords": keywords,
        "key_concepts": [],
        "chapters": chapters,
        "points": [{"text": (r["bullet"] or r["text"])[:88], "time": r["time"], "t0": r["t0"], "item_id": r["id"]} for r in rows[:7]],
        "exam_tips": [],
        "study_advice": "",
        "kb_refs": kb_refs, "kb_mode": kb_mode, "events": events,
        "engine": "local", "source": "fallback", "optimized": False, "generated_at": time.time(),
    }


def _clean_mindmap_children(raw_children: Any, rows: list[dict[str, Any]], depth: int = 0) -> list[dict[str, Any]]:
    """递归解析并清洗 2~4 层思维导图子节点，支持可选溯源时间锚点。"""
    out: list[dict[str, Any]] = []
    if not isinstance(raw_children, list) or depth > 2:
        return out
    for c in raw_children[:6]:
        if isinstance(c, str):
            txt = c.strip()[:48]
            if len(txt) >= 2:
                out.append({"text": txt, "time": "", "t0": 0.0, "item_id": "", "children": []})
            continue
        if not isinstance(c, dict):
            continue
        txt = str(c.get("text") or c.get("label") or c.get("title") or "").strip()[:52]
        if len(txt) < 2:
            continue
        ref = _lookup_ref(c.get("ref_id") or c.get("id"), rows)
        sub = _clean_mindmap_children(c.get("children") or [], rows, depth + 1)
        out.append({
            "text": txt,
            "time": ref["time"] if ref else "",
            "t0": ref["t0"] if ref else 0.0,
            "item_id": ref["id"] if ref else "",
            "children": sub,
        })
    return out


def _synthesize_mindmap(sess: dict[str, Any], rows: list[dict[str, Any]], kb_refs: list[dict[str, Any]],
                        kb_mode: str, summary_obj: dict[str, Any], use_llm: bool) -> dict[str, Any]:
    if use_llm and rows:
        transcript_block = _format_transcript_for_llm(rows, max_chars=4400)
        kb_text = "\n".join(f"《{r['title']}》：{r['text'][:550]}" for r in kb_refs) or "（无知识库，请直接基于课堂全文与核心摘要构建知识树）"
        summary_hint = summary_obj.get("summary") or ""
        prompt = f"""你是专业知识图谱与思维导图设计专家。请把老师本节课的讲授内容（已附核心摘要与知识库资料）经过**抽象归纳、逻辑分类与层级重构**，生成一份适合考前复习的「多层级概念思维导图」。

重要原则（必须遵守）：
1. **绝对不要把老师讲课的句子按时间顺序平铺成导图！** 必须按知识内在逻辑拆分成「中心主题 → 一级知识板块（3-5个）→ 二级核心概念/机制/步骤 → 三级精炼要点/公式/对比/作业要求」。
2. 每个节点都必须是高度凝练的短语或知识短句（8-28字），书面、准确、无口语废话。
3. 至少包含 3 层结构（中心主题 → 一级分支 → 二级概念 → 三级要点），让知识脉络一目了然。
4. 可在叶节点或概念节点附上最相关的 `ref_id`（对应下方原话编号，用于学生点击回听原声），非强制每条都填。

严格只输出合法 JSON，格式如下：
{{
  "root": "不超过18字的中心核心主题",
  "branches": [
    {{
      "label": "一级知识板块（6-14字）",
      "children": [
        {{
          "text": "二级核心概念或分类（6-22字）",
          "ref_id": 2,
          "children": [
            {{"text": "三级关键原理、特征、公式或例子（8-30字）", "ref_id": 3}},
            {{"text": "三级补充要点或应用场景（8-30字）"}}
          ]
        }}
      ]
    }}
  ]
}}

本节课程：{sess['course_name']} · {sess['title']}
已提炼总览：{summary_hint}

老师授课全文记录：
{transcript_block}

知识库参考：
{kb_text}"""

        got = llm.chat_json(
            prompt,
            "你是课堂知识图谱架构师。请脱离时间流水账，构建层次分明、高度凝练的多层级复习思维导图，只输出合法 JSON。",
            max_tokens=1500,
            temperature=0.25,
        )
        if got:
            data, engine = got
            root_lbl = str(data.get("root") or sess["title"]).strip()[:24]
            branches = []
            for b in (data.get("branches") or [])[:6]:
                if not isinstance(b, dict):
                    continue
                lbl = str(b.get("label") or b.get("title") or "").strip()[:22]
                kids = _clean_mindmap_children(b.get("children") or [], rows, depth=0)
                if lbl and kids:
                    branches.append({"label": lbl, "children": kids})
            if branches:
                mm = {
                    "root": {"label": root_lbl, "summary": summary_obj.get("summary", "")[:140]},
                    "branches": branches, "kb_refs": kb_refs, "kb_mode": kb_mode,
                    "engine": engine, "source": "model", "optimized": True, "generated_at": time.time(),
                }
                mm["markdown"] = mindmap_to_markdown(mm)
                return mm

    # 兜底导图（若摘要已由模型优化，则优先利用模型优化后的章节与概念构建，而非原话）
    branches = []
    if summary_obj.get("key_concepts"):
        branches.append({
            "label": "核心概念与原理",
            "children": [
                {"text": f"{c['term']}：{c['explanation'][:34]}", "time": c.get("time", ""), "t0": c.get("t0", 0.0), "item_id": c.get("item_id", ""), "children": []}
                for c in summary_obj["key_concepts"][:5]
            ],
        })
    for ch in (summary_obj.get("chapters") or _rule_chapters(rows)):
        branches.append({
            "label": ch["title"],
            "children": [
                {"text": b["text"], "time": b.get("time", ""), "t0": b.get("t0", 0.0), "item_id": b.get("item_id", ""), "children": []}
                for b in (ch.get("bullets") or [])[:5]
            ],
        })
    if summary_obj.get("exam_tips"):
        branches.append({
            "label": "重难点与考点",
            "children": [{"text": t, "time": "", "t0": 0.0, "item_id": "", "children": []} for t in summary_obj["exam_tips"][:4]],
        })
    mm = {
        "root": {"label": sess["title"][:24], "summary": summary_obj.get("summary", "")[:140]},
        "branches": branches, "kb_refs": kb_refs, "kb_mode": kb_mode,
        "engine": summary_obj.get("engine") or "local",
        "source": "model" if summary_obj.get("source") == "model" else "fallback",
        "optimized": bool(summary_obj.get("optimized")),
        "generated_at": time.time(),
    }
    mm["markdown"] = mindmap_to_markdown(mm)
    return mm


def answer_student_question(session_id: str, course_id: str, question: str) -> dict[str, Any]:
    """学生课堂低声追问 RAG：只回给当前学生本人，强制带课堂原句与知识库引用。"""
    q = (question or "").strip()
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id, t0, text, bullet FROM transcript_items WHERE session_id=? AND redacted=0 ORDER BY seq DESC LIMIT 80",
            (session_id,),
        ).fetchall()
    kb_hits = retrieval.search_course_knowledge(course_id, q, top_k=2) if course_id else []
    q_words = set(re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]{2,}", q.lower()))
    scored = []
    for r in rows:
        txt = r["text"] or ""
        hit = sum(1 for w in q_words if w in txt.lower())
        if hit > 0:
            scored.append((hit, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    ctx_rows = [r for _, r in scored[:3]] or list(rows[:2])
    cites = [f"[{fmt_time(r['t0'])}] {r['text'][:60]}" for r in ctx_rows]
    for kb in kb_hits:
        cites.append(f"《{kb['title']}》{kb['text'][:70]}")
    if not ctx_rows and not kb_hits:
        return {"answer": "老师还没讲到相关内容，稍后再问我吧。", "citations": []}
    ev_text = "\n".join(f"- {c}" for c in cites)
    reply = llm.chat(
        f"学生私密追问：{q}\n\n请仅基于以下课堂原话与课程知识库简明解答（不超过120字，不要编造）：\n{ev_text}",
        system="你是随堂助教，只基于给定课堂原话和资料回答，简洁易懂。",
        max_tokens=200,
    )
    if reply:
        return {"answer": reply.text, "citations": cites, "engine": reply.engine}
    top = ctx_rows[0] if ctx_rows else None
    fallback = f"老师在 {fmt_time(top['t0'])} 提到：{top['text']}" if top else f"课程资料提到：{kb_hits[0]['text'][:100]}"
    return {"answer": fallback, "citations": cites, "engine": "local"}
