"""多语言字幕：把老师的中文条目翻译成英/日，异步出译文，不挡主字幕。

设计取舍：
- 只翻老师条目中「有内容」的句子（importance ≥ 1、非隐私、非纯口头语），
  一节课最多排队 60 句，宁可少翻也不让模型追着整节课跑；
- 译文缓存在 item["translations"] 里，落盘后重开课堂还在，不重复调用；
- 和 Ollama 润色共用一把全局锁，翻译和润色不会同时抢 CPU；
- 模型不可用就静默跳过，原文始终可读，不把课堂卡在翻译上。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from . import api_llm
from .classwork import _OLLAMA_LOCK
from .config import (OLLAMA_URL, TRANSLATE_ENABLED, TRANSLATE_MAX_CHARS,
                     TRANSLATE_MODEL, TRANSLATE_QUEUE, TRANSLATE_THREADS,
                     TRANSLATE_TIMEOUT)
from .store import Session

LANGS = {"en": "English", "ja": "日本語"}
_LABEL = {"en": "English", "ja": "Japanese"}
_CJK = re.compile(r"[\u4e00-\u9fff]")
_QUEUES: dict[str, asyncio.Queue] = {}
_WORKERS: dict[str, asyncio.Task] = {}


def language_label(lang: str) -> str:
    return _LABEL.get(lang, "")


def translate_text(text: str, lang: str) -> str | None:
    if not TRANSLATE_ENABLED or lang not in LANGS:
        return None
    text = (text or "").strip()
    if not text or not _CJK.search(text):
        return None
    if lang == "en":
        prompt = (
            "请把下面这段中文课堂讲解翻译成英文。要求：只输出英文译文；"
            "不要保留任何中文字符；术语用标准学术译法；不要解释、不要引号。\n\n"
            f"{text[:TRANSLATE_MAX_CHARS]}"
        )
    else:
        prompt = (
            "请把下面这段中文课堂讲解翻译成自然的日语。要求：只输出日语译文；"
            "不要保留中文句子；术语用标准学术译法；不要解释、不要引号。\n\n"
            f"{text[:TRANSLATE_MAX_CHARS]}"
        )
    body = {
        "model": TRANSLATE_MODEL,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.1,
            "top_p": 0.9,
            "num_predict": 180,
            "num_thread": TRANSLATE_THREADS,
        },
    }
    out = ""
    if api_llm.local_allowed():
        req = urllib.request.Request(
            OLLAMA_URL.rstrip("/") + "/api/generate",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _OLLAMA_LOCK:
                with urllib.request.urlopen(req, timeout=TRANSLATE_TIMEOUT) as r:
                    payload = json.loads(r.read().decode("utf-8"))
            out = str(payload.get("response") or "")
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            out = ""
    if not out and api_llm.api_ready():
        got = api_llm.chat(prompt, system="你是翻译助手，只输出译文。",
                           temperature=0.1, max_tokens=180)
        if got:
            out = got.text
    out = re.sub(r"^\s*(翻译|译文|translation)\s*[:：]\s*", "", out,
                 flags=re.I).strip().strip("`").strip().strip('"').strip()
    if not out or len(out) < 2 or len(out) > TRANSLATE_MAX_CHARS * 2:
        return None
    # 英文译文里留中文，说明模型偷懒/串行，宁可不显示也不给学生半中半英
    if lang == "en" and len(_CJK.findall(out)) > 1:
        return None
    return out


def _ensure_worker(session: Session) -> asyncio.Queue:
    q = _QUEUES.get(session.code)
    if q is None:
        q = asyncio.Queue(maxsize=TRANSLATE_QUEUE)
        _QUEUES[session.code] = q
    task = _WORKERS.get(session.code)
    if task is None or task.done():
        _WORKERS[session.code] = asyncio.create_task(_worker(session, q))
    return q


def enqueue(session: Session, item: dict[str, Any], lang: str | None = None) -> None:
    if not TRANSLATE_ENABLED:
        return
    lang = lang or session.lang
    if lang not in LANGS:
        return
    if item.get("redacted") or item.get("importance", 0) < 1:
        return
    if item.get("speaker") not in (None, "师"):
        return
    text = (item.get("text") or "").strip()
    if not text or not _CJK.search(text):
        return
    if lang in (item.get("translations") or {}):
        return
    q = _ensure_worker(session)
    try:
        q.put_nowait((item["id"], text[:TRANSLATE_MAX_CHARS], lang))
    except asyncio.QueueFull:
        try:
            q.get_nowait()
            q.put_nowait((item["id"], text[:TRANSLATE_MAX_CHARS], lang))
        except asyncio.QueueEmpty:
            pass


def prefetch(session: Session, limit: int = 6) -> None:
    """切换语言时补最近几句，让学生马上看到译文，而不是从下一句才开始。"""
    if session.lang not in LANGS:
        return
    recent = [i for i in session.items
              if i.get("speaker") == "师" and not i.get("redacted")][-limit:]
    for item in recent:
        enqueue(session, item)


async def _worker(session: Session, q: asyncio.Queue) -> None:
    while True:
        try:
            item_id, text, lang = await asyncio.wait_for(q.get(), timeout=30)
        except asyncio.TimeoutError:
            if q.empty():
                _WORKERS.pop(session.code, None)
                return
            continue
        try:
            out = await asyncio.to_thread(translate_text, text, lang)
            if not out:
                continue
            item = session.find_item(item_id)
            if not item:
                continue
            translations = item.setdefault("translations", {})
            if translations.get(lang) == out:
                continue
            translations[lang] = out
            item["translated_at"] = time.time()
            session.touch()
            await session.broadcast_all({
                "type": "item_translation", "id": item_id,
                "lang": lang, "text": out,
            })
        except Exception:                                  # noqa: BLE001
            continue
