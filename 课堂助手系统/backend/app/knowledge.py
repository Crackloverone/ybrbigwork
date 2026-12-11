"""课程知识库：术语表、要点检索、面向学生的回答生成。"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .config import DIGEST_MAX_CHARS, DIGEST_WINDOW
from .textproc import KIND_LABEL, similarity


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def upsert_glossary(glossary: dict[str, dict[str, Any]], terms: Iterable[str], item: dict[str, Any]) -> list[dict[str, Any]]:
    """写入术语表，返回这次新增或补上释义的词，供增量推送到学生端。"""
    changed: list[dict[str, Any]] = []
    for term in terms:
        if term not in glossary:
            glossary[term] = {
                "term": term,
                "count": 1,
                "first_t": item["t0"],
                "definition": item["text"] if "definition" in item["kinds"] else "",
                "evidence": item["text"],
                "item_id": item["id"],
            }
            changed.append(dict(glossary[term]))
        else:
            g = glossary[term]
            g["count"] += 1
            if not g["definition"] and "definition" in item["kinds"]:
                g["definition"] = item["text"]
                g["item_id"] = item["id"]
                changed.append(dict(g))
    return changed


def search(query: str, items: list[dict[str, Any]], glossary: dict[str, dict[str, Any]], top_k: int = 2) -> list[dict[str, Any]]:
    scored: list[tuple[float, dict[str, Any]]] = []
    for it in items:
        if it.get("redacted"):
            continue
        s = similarity(query, it["text"])
        if it["importance"] >= 3:
            s += 0.08
        if s > 0:
            scored.append((s, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"item": it, "score": round(s, 3)} for s, it in scored[:top_k]]


def match_glossary(query: str, glossary: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    for term, g in glossary.items():
        if term in query:
            return g
    best = None
    best_score = 0.5
    for term, g in glossary.items():
        s = similarity(query, term)
        if s > best_score:
            best, best_score = g, s
    return best


def answer_question(query: str, items: list[dict[str, Any]], glossary: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """学生问"什么意思"时，从已讲内容里找答案，必须带时间锚点。"""
    g = match_glossary(query, glossary)
    if g and g["definition"]:
        return {
            "text": f"「{g['term']}」在第 {fmt_time(g['first_t'])} 讲过：{g['definition']}",
            "anchor": g["item_id"],
            "t": g["first_t"],
            "confidence": "high",
        }
    hits = search(query, items, glossary)
    if hits:
        it = hits[0]["item"]
        return {
            "text": f"第 {fmt_time(it['t0'])} 提到过：{it['bullet'] or it['text']}",
            "anchor": it["id"],
            "t": it["t0"],
            "confidence": "high" if hits[0]["score"] > 0.25 else "low",
        }
    recent = [i for i in items if i["importance"] >= 2][-2:]
    if recent:
        it = recent[-1]
        return {
            "text": f"没找到直接对应的内容，最近的重点是：{it['bullet'] or it['text']}",
            "anchor": it["id"],
            "t": it["t0"],
            "confidence": "low",
        }
    return {"text": "老师还没讲到相关内容，我先记下了。", "anchor": None, "t": 0, "confidence": "none"}


def digest_text(items: list[dict[str, Any]], slide: dict[str, Any] | None,
                window: int = DIGEST_WINDOW) -> dict[str, Any] | None:
    """把最近几条压成一句"这一段在讲什么"。

    听障学生最吃力的是"读得慢、跟丢位置"：逐字看字幕时，抬头已经不知道讲到哪了。
    所以这里不追求完整，只求一眼能确认"我还在同一条线上"。
    """
    recent = [i for i in items
              if i.get("speaker") == "师" and i.get("importance", 0) >= 1
              and not i.get("redacted")]
    recent = recent[-window:]
    if not recent:
        return None

    picked: list[str] = []
    for it in reversed(recent):
        body = (it.get("bullet") or it.get("text") or "").strip("，。！？、：； ")
        body = re.sub(r"^\d{2}:\d{2}\s*", "", body)
        if len(body) < 4 or any(body in p for p in picked):
            continue
        picked.append(body)
        if len(picked) >= 2:
            break
    if not picked:
        return None

    latest = recent[-1]
    bind = latest.get("bind")
    if bind:
        head = f"第{bind['index']}页 第{bind['no'] + 1}点"
    elif slide and slide.get("title"):
        head = f"第{slide['index']}页「{slide['title']}」"
    else:
        head = "刚才在讲"

    text = f"{head}：{'；'.join(picked)}"
    if len(text) > DIGEST_MAX_CHARS:
        text = text[: DIGEST_MAX_CHARS - 1] + "…"
    return {
        "text": text,
        "t": round(latest["t1"], 1),
        "anchor": latest["id"],
        "slide": slide["index"] if slide else None,
    }


# ---------------------------------------------------------------- 逐句解释
KIND_HEAD = {
    "definition": "这句在给一个概念下定义，笔记里的定义卡就是从这类句子来的",
    "exam": "这句是考点：老师明确提到考试、占分或必考",
    "homework": "这句是作业要求，已经自动进了待办",
    "formula": "这句里有一条公式或计算关系",
    "rule": "这是老师给的规则或注意事项",
    "emphasis": "老师把这一条标成了重点",
    "example": "这是举的例子，用来帮助理解前面的概念",
    "step": "这是操作步骤里的一步",
}


def _brief(it: dict[str, Any] | None) -> dict[str, Any] | None:
    if not it:
        return None
    return {
        "id": it.get("id"),
        "time": it.get("time") or fmt_time(it.get("t0", 0)),
        "text": it.get("bullet") or it.get("display") or it.get("text") or "",
    }


def explain_item(item: dict[str, Any], items: list[dict[str, Any]],
                 glossary: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """把一条字幕解释成学生看得懂的四块：这句在干什么、涉及哪些术语、前后文、还能怎么问。

    全部用已经讲过的话和术语表拼，不生成新知识；找不到就直说找不到。
    """
    base = {
        "item": {
            "id": item.get("id"),
            "time": item.get("time") or fmt_time(item.get("t0", 0)),
            "text": item.get("display") or item.get("text") or "",
            "kinds": [KIND_LABEL.get(k, k) for k in (item.get("kinds") or [])],
            "importance": item.get("importance", 0),
        },
        "headline": item.get("bullet") or item.get("text") or "",
        "terms": [],
        "context": {"before": None, "after": None},
        "related": [],
        "hint": "还是没懂：按住说话说「没听清」，或者点一下「? 没懂」，老师端会看到热度。",
        "redacted": bool(item.get("redacted")),
    }

    if item.get("redacted"):
        base["summary"] = "这句话含成绩、身份等个人信息，系统没有投到学生屏，也不展开解释。"
        base["headline"] = "（该句涉及个人信息，已按隐私策略过滤）"
        base["hint"] = "如果这句话和你有关，请课下直接找老师。"
        return base

    kinds = item.get("kinds") or []
    heads = [KIND_HEAD[k] for k in kinds if k in KIND_HEAD]
    if "definition" in kinds and (item.get("terms") or []):
        base["summary"] = f"「{item['terms'][0]}」在这里被解释清楚了；" + \
            ("同时，" if heads else "") + "；".join(heads) + "。"
    elif heads:
        base["summary"] = "；".join(heads) + "。"
    else:
        base["summary"] = "这是老师刚才讲的一句话，点开可以看到原话和它前后的内容。"

    # 术语：先看这句自己抽出来的，再看句子里出现的术语表词
    seen: set[str] = set()
    for term in item.get("terms") or []:
        g = glossary.get(term)
        if g and term not in seen:
            seen.add(term)
            base["terms"].append({
                "term": term,
                "definition": g.get("definition") or "",
                "evidence": g.get("evidence") or "",
                "time": fmt_time(g.get("first_t", 0)),
                "item_id": g.get("item_id"),
            })
    body = item.get("text") or ""
    for term, g in glossary.items():
        if term in body and term not in seen:
            seen.add(term)
            base["terms"].append({
                "term": term,
                "definition": g.get("definition") or "",
                "evidence": g.get("evidence") or "",
                "time": fmt_time(g.get("first_t", 0)),
                "item_id": g.get("item_id"),
            })

    # 前后文：找最近的两条"有内容"的句子
    idx = next((i for i, it in enumerate(items) if it.get("id") == item.get("id")), -1)
    if idx >= 0:
        for step in (-1, -2):
            j = idx + step
            if 0 <= j < len(items):
                it = items[j]
                if it.get("importance", 0) >= 1 and not it.get("redacted"):
                    base["context"]["before"] = _brief(it)
                    break
        for step in (1, 2):
            j = idx + step
            if 0 <= j < len(items):
                it = items[j]
                if it.get("importance", 0) >= 1 and not it.get("redacted"):
                    base["context"]["after"] = _brief(it)
                    break

    # 相关句：同一主题还讲过什么，最多两条，相似度太低就不硬凑
    for hit in search(body, items, glossary, top_k=3):
        it = hit["item"]
        if it.get("id") == item.get("id") or hit["score"] < 0.18:
            continue
        base["related"].append({**_brief(it), "score": hit["score"]})
        if len(base["related"]) >= 2:
            break

    bind = item.get("bind")
    if bind:
        base["bind"] = {
            "index": bind.get("index"),
            "no": (bind.get("no") or 0) + 1,
            "point": bind.get("point") or "",
            "title": bind.get("title") or "",
        }
    return base
