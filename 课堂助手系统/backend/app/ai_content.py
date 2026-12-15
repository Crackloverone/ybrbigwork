"""课后 AI 内容：重点摘要与思维导图。

优先用本节知识库检索到的原文做“参考上下文”，再让本地 Ollama 或远程 API
压缩成结构化结果；模型失败、没模型或 JSON 不合法时，退回现有规则版，
保证老师下课后永远有东西可看。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from . import accounts, api_llm
from .config import OLLAMA_MODEL, OLLAMA_THREADS, OLLAMA_TIMEOUT, OLLAMA_URL

try:
    import threading
except ImportError:  # pragma: no cover
    threading = None  # type: ignore

_LOCAL_LOCK = threading.RLock() if threading else None


def _fmt(t: float) -> str:
    t = max(0, int(t or 0))
    return f"{t // 60:02d}:{t % 60:02d}"


def _keypoints(session: Any) -> list[dict[str, Any]]:
    rows = []
    for it in getattr(session, "items", []) or []:
        if it.get("speaker") != "师" or it.get("redacted"):
            continue
        if it.get("importance", 0) < 2:
            continue
        text = (it.get("bullet") or it.get("display") or it.get("text") or "").strip()
        if len(text) < 4:
            continue
        rows.append({"id": it.get("id") or "", "text": text[:80],
                     "time": it.get("time") or _fmt(it.get("t0", 0)),
                     "t0": float(it.get("t0") or 0)})
    if not rows:
        for it in getattr(session, "items", []) or []:
            if it.get("speaker") != "师" or it.get("redacted"):
                continue
            text = (it.get("display") or it.get("text") or "").strip()
            if len(text) >= 4:
                rows.append({"id": it.get("id") or "", "text": text[:80],
                             "time": it.get("time") or _fmt(it.get("t0", 0)),
                             "t0": float(it.get("t0") or 0)})
    # 重点太多时均匀抽样，保留开头和结尾
    if len(rows) > 36:
        step = len(rows) / 36
        rows = [rows[min(int(i * step), len(rows) - 1)] for i in range(36)]
    return rows


def _numbered(rows: list[dict[str, Any]]) -> str:
    return "\n".join(f"[{i + 1}] {r['time']} {r['text']}" for i, r in enumerate(rows))


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度：用来判断两句是不是同一句。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0] * (len(b) + 1)
        for j, bh in enumerate(b, 1):
            if ch == bh:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _match_row(text: str, rows: list[dict[str, Any]], used: set[int]) -> int | None:
    """模型节点找不到编号时，按原句相似度回找重点句（1 基下标）；对不上返回 None。"""
    best, best_score = None, 0.0
    for i, row in enumerate(rows, 1):
        if i in used:
            continue
        src = str(row.get("text") or "")
        common = _lcs_len(text, src)
        if common < 4:
            continue
        score = common / max(1, min(len(text), len(src)))
        if score > best_score:
            best, best_score = i, score
    return best if best_score >= 0.5 else None


def _extract_json(raw: str) -> dict[str, Any] | None:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?", "", raw).strip()
    raw = re.sub(r"```$", "", raw).strip()
    try:
        data = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def _ollama_json(prompt: str, system: str, max_tokens: int) -> tuple[str, str] | None:
    if not api_llm.local_allowed():
        return None
    body = {
        "model": OLLAMA_MODEL,
        "system": system,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2, "top_p": 0.9, "num_predict": max_tokens,
                    "num_thread": OLLAMA_THREADS},
    }
    req = urllib.request.Request(
        OLLAMA_URL.rstrip("/") + "/api/generate",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        if _LOCAL_LOCK:
            with _LOCAL_LOCK:
                with urllib.request.urlopen(req, timeout=max(45, OLLAMA_TIMEOUT)) as r:
                    payload = json.loads(r.read().decode("utf-8"))
        else:
            with urllib.request.urlopen(req, timeout=max(45, OLLAMA_TIMEOUT)) as r:
                payload = json.loads(r.read().decode("utf-8"))
        text = str(payload.get("response") or "").strip()
        return (text, f"ollama:{OLLAMA_MODEL}") if text else None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _model_json(prompt: str, system: str, max_tokens: int = 700) -> tuple[dict[str, Any], str] | None:
    got = _ollama_json(prompt, system, max_tokens)
    if got:
        data = _extract_json(got[0])
        if data:
            return data, got[1]
    if api_llm.api_ready():
        reply = api_llm.chat(prompt, system=system, json_mode=True,
                            temperature=0.2, max_tokens=max_tokens)
        if reply:
            data = _extract_json(reply.text)
            if data:
                return data, reply.provider
    return None


def _kb_refs(course_id: str, rows: list[dict[str, Any]], top_k: int = 2) -> list[dict[str, Any]]:
    if not course_id:
        return []
    query = " ".join(r["text"] for r in rows[:12])[:1500]
    return accounts.search_knowledge(course_id, query, top_k=top_k)


def _fallback_summary(session: Any, refs: list[dict[str, Any]], reason: str = "") -> dict[str, Any]:
    closing = session.ensure_closing() or {}
    points = []
    for p in (closing.get("points") or [])[:8]:
        points.append({"text": str(p.get("text") or "")[:80],
                       "time": str(p.get("time") or ""),
                       "source": "transcript"})
    tasks = []
    for t in (closing.get("tasks") or [])[:8]:
        tasks.append({"kind": t.get("kind") or "task", "text": str(t.get("text") or "")[:120],
                      "due": t.get("due") or ""})
    return {
        "summary": str(closing.get("summary") or "本节课已结束，重点内容按时间轴整理在课堂全记录中。"),
        "points": points,
        "tasks": tasks,
        "kb_refs": refs,
        "engine": "local",
        "source": "fallback",
        "note": reason or "模型不可用，已用规则摘要兜底",
        "generated_at": time.time(),
    }


def generate_summary(session: Any, course_id: str = "", allow_model: bool = True) -> dict[str, Any]:
    rows = _keypoints(session)
    refs = _kb_refs(course_id, rows)
    if not allow_model or not rows:
        out = _fallback_summary(session, refs, "没有可用重点句" if not rows else "已关闭模型")
        session.ai_summary = out
        session.touch()
        return out
    kb_text = "\n\n".join(f"《{r['title']}》\n{r['text'][:900]}" for r in refs) or "（本节没有匹配到知识库）"
    prompt = f"""你是课堂助教。请根据下面的课堂重点句和知识库参考资料，写一份老师可以直接发到班级里的课后重点摘要。
只输出 JSON，不要 markdown，不要解释。格式：
{{"summary":"80-180字的书面回顾，说明本节讲了什么、结论是什么","points":[{{"id":3,"text":"不超过48字的要点"}}]}}
规则：
1. 只能使用课堂重点句和知识库资料里出现的内容，不许补没讲过的公式、页码、数字、作业。
2. points 选 3-6 条，id 必须来自课堂重点句编号；text 可以改写但不能改变原意，保留数字和术语。
3. 不要写“同学们好”“本节课我们学习了”之类的套话，直接给结论。
4. 知识库资料只作参考，课堂没讲到就不要写进摘要。

课堂重点句（编号 时间 内容）：
{_numbered(rows)}

知识库参考资料：
{kb_text}
"""
    got = _model_json(prompt, "你是严谨的课堂笔记助手，只输出 JSON。", 720)
    if got:
        data, engine = got
        summary = str(data.get("summary") or "").strip()
        if 20 <= len(summary) <= 500:
            points = []
            for p in (data.get("points") or [])[:8]:
                if not isinstance(p, dict):
                    continue
                try:
                    idx = int(p.get("id"))
                except (TypeError, ValueError):
                    continue
                if not 1 <= idx <= len(rows):
                    continue
                text = str(p.get("text") or "").strip()[:80]
                if len(text) < 4:
                    continue
                points.append({"text": text, "time": rows[idx - 1]["time"],
                               "source": "transcript"})
            if points:
                closing = session.ensure_closing() or {}
                tasks = [{"kind": t.get("kind") or "task", "text": str(t.get("text") or "")[:120],
                          "due": t.get("due") or ""} for t in (closing.get("tasks") or [])[:8]]
                out = {"summary": summary, "points": points, "tasks": tasks,
                       "kb_refs": refs, "engine": engine, "source": "model",
                       "generated_at": time.time()}
                session.ai_summary = out
                session.touch()
                return out
    out = _fallback_summary(session, refs, "模型输出不合法或不可用")
    session.ai_summary = out
    session.touch()
    return out


def _fallback_mindmap(session: Any, refs: list[dict[str, Any]]) -> dict[str, Any]:
    old = session.mindmap_payload()
    branches = []
    for b in old.get("branches") or []:
        branches.append({"label": b.get("label") or "本节",
                         "children": [{"text": c.get("text") or "",
                                       "time": c.get("time") or ""}
                                      for c in (b.get("children") or [])[:5]]})
    return {"root": {"label": old.get("root", {}).get("label") or session.title,
                     "summary": old.get("root", {}).get("summary") or ""},
            "branches": branches[:8], "kb_refs": refs, "engine": "local",
            "source": "fallback", "generated_at": time.time()}


def generate_mindmap(session: Any, course_id: str = "", allow_model: bool = True) -> dict[str, Any]:
    rows = _keypoints(session)
    refs = _kb_refs(course_id, rows)
    if not allow_model or not rows:
        out = _fallback_mindmap(session, refs)
        session.ai_mindmap = out
        session.touch()
        return out
    kb_text = "\n\n".join(f"《{r['title']}》\n{r['text'][:700]}" for r in refs) or "（本节没有匹配到知识库）"
    prompt = f"""你是课堂知识结构助手。把本节重点整理成一张课后思维导图。
只输出 JSON，不要 markdown，不要解释。格式：
{{"root":"本节主题（不超过18字）","branches":[{{"label":"分支名（不超过14字）","children":[{{"id":7,"text":"不超过36字"}}]}}]}}
规则：
1. 3-6 个分支，每个分支 2-5 个节点，节点 id 必须来自课堂重点句编号。
2. 分支名概括这一组内容，不要用“第一部分”“其他”这类空词。
3. 只能使用课堂重点句和知识库资料中出现的内容，不许新增概念、数字、页码；知识库只作结构参考。
4. 节点 text 可以压缩改写，但不能改变原意。

课堂重点句：
{_numbered(rows)}

知识库参考资料：
{kb_text}
"""
    got = _model_json(prompt, "你是课堂知识结构助手，只输出 JSON。", 760)
    if got:
        data, engine = got
        root = data.get("root")
        if isinstance(root, dict):  # 兼容模型写成 {root:{label:...}}
            root = root.get("label")
        root = str(root or "").strip()[:24]
        branches = []
        used: set[int] = set()
        for b in (data.get("branches") or [])[:7]:
            if not isinstance(b, dict):
                continue
            label = str(b.get("label") or "").strip()[:20]
            children = []
            for c in (b.get("children") or [])[:6]:
                if not isinstance(c, dict):
                    continue
                text = str(c.get("text") or "").strip()[:60]
                if len(text) < 3:
                    continue
                # 模型给的编号经常越界（重点句只有 3 条，它按自己的编号写 5、7）。
                # 越界时改用原句比对兜底，比直接丢掉整张图合理；对不上就真的丢，不许编。
                idx = None
                try:
                    cand = int(c.get("id"))
                except (TypeError, ValueError):
                    cand = 0
                if 1 <= cand <= len(rows):
                    idx = cand
                else:
                    idx = _match_row(text, rows, used)
                if idx is None:
                    continue
                used.add(idx)
                children.append({"text": text, "time": rows[idx - 1]["time"]})
            if label and children:
                branches.append({"label": label, "children": children})
        if root and branches:
            out = {"root": {"label": root, "summary": (session.digest or {}).get("text", "")},
                   "branches": branches, "kb_refs": refs, "engine": engine,
                   "source": "model", "generated_at": time.time()}
            session.ai_mindmap = out
            session.touch()
            return out
    out = _fallback_mindmap(session, refs)
    session.ai_mindmap = out
    session.touch()
    return out


def generate_all(session: Any, course_id: str = "", allow_model: bool = True) -> dict[str, Any]:
    summary = generate_summary(session, course_id, allow_model)
    mindmap = generate_mindmap(session, course_id, allow_model)
    return {"summary": summary, "mindmap": mindmap}
