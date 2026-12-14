"""课堂语音待办：从老师的话里抓作业 / 随堂测 / 点名，先用本地规则整理，
再由 Ollama 润色，最后必须老师点「发布」才到学生端。

设计约束：
- 只提议，不自动发。识别错一句作业，比晚发十秒更糟。
- 润色不改事实：页码、题号、截止时间、人数都不让模型补；模型只做口语→书面语。
- Ollama 不可用就退回本地规则，功能不能因此挂掉。
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from . import api_llm
from . import textproc
from .config import (OLLAMA_MODEL, OLLAMA_THREADS, OLLAMA_TIMEOUT,
                     OLLAMA_URL, TASK_MAX_CHARS)
from .store import Session

KIND_LABEL = {"homework": "作业", "quiz": "随堂测", "rollcall": "点名"}
_OLLAMA_LOCK = threading.Lock()   # 一次只润一条，别和 ASR 抢 CPU

_ROLL = re.compile(r"(点名(?!册)|签到|签个到|到了吗|到了没|答个到|答到|点个名)")
_QUIZ = re.compile(r"(随堂测|随堂测试|小测|小测验|课堂练习|随堂练习|限时\s*[一二三四五六七八九十\d]+\s*分钟|"
                   r"做一道|做两道|这道题.{0,6}(做|练|答)|测验)")
_HW = re.compile(r"(作业|课后任务|课后练习|习题|练习册|提交|交作业|下次课交|下节课交|周末完成|回去做)")
# 术语歧义：算法课"短作业优先"、并发课"重复提交"不是布置作业（实测两处误报，见 tools/_extract_eval.json）
_HW_FALSE = re.compile(r"(短作业|作业优先|作业调度|作业队列|作业控制块|重复提交|幂等|不能.{0,3}提交)")
_NOT_TASK = re.compile(r"(作业|随堂测|小测).{0,8}(了吗|听懂|会不会|难不难|写完了吗)")
_DUE_PATTERNS = [
    re.compile(r"(下下?周[一二三四五六日天])"),
    re.compile(r"(下?个?周[一二三四五六日天])"),
    re.compile(r"(下?个?星期[一二三四五六日天])"),
    re.compile(r"(明天|后天|大后天|今晚|今天|本周内|这周内|下次课|下节课|下周一|周末)"),
    re.compile(r"(\d{1,2}\s*月\s*\d{1,2}\s*[日号])"),
    re.compile(r"(\d{1,2}\s*[日号]\s*(?:之前|前|截止))"),
    re.compile(r"(\d{1,2}\s*[:：]\s*\d{2}\s*前)"),
]
_TIME_TOKEN = re.compile(
    r"(下下?周[一二三四五六日天]|下?个?周[一二三四五六日天]|下?个?星期[一二三四五六日天]|"
    r"明天|后天|大后天|今晚|今天|本周内|这周内|本周[一二三四五六日天]|"
    r"下次课|下节课|周末|"
    r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{1,2}\s*[日号]\s*(?:之前|前|截止))"
)
_FILLER = re.compile(r"(呃|嗯|啊|那个|就是说|也就是说|对吧|是吧|对不对|是不是|好不好|然后呢|其实|你看|大家看|我们来看一下|我们来看)")
_NAME_STOP = {"同学", "大家", "我们", "老师", "请", "回答", "答到", "签到", "到了", "一下", "名字", "人"}


def _rollcall_names(text: str) -> list[str]:
    """从「我点个名，张伟、李娜到了吗」里抽名字；只是候选，最终还要和花名册核对。"""
    m = re.search(r"(?:点个名|点名|签到|签个到)[，,:：]?\s*(.*)", text or "")
    if not m:
        return []
    tail = re.split(r"(?:到了吗|到了没|吗|？|。|！|!)", m.group(1))[0]
    names: list[str] = []
    for raw in re.split(r"[、，,和与\s]+", tail):
        token = re.sub(r"(同学|请|吧|啊|呢|到了|回答|答到)", "", raw).strip()
        if 2 <= len(token) <= 4 and re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", token) \
                and token not in _NAME_STOP and token not in names:
            names.append(token)
    return names


def _match_targets(members: dict[str, Any], text: str, hinted: list[str]) -> tuple[list[str], list[str]]:
    """按花名册精确匹配；既认老师原话里的名字，也认解析出的候选名。

    返回 (已加入班级的名单, 没匹配到的候选名)。绝不把没加入的人塞进点名。
    """
    roster = [n for n in members if n]
    matched: list[str] = []
    work = text or ""
    # 长名字先匹配，避免「李」把「李娜」吃掉
    for name in sorted(roster, key=len, reverse=True):
        if name in work and name not in matched:
            matched.append(name)
            work = work.replace(name, "\u0000" * len(name))
    for name in hinted:
        if name in roster and name not in matched:
            matched.append(name)
    unmatched = [n for n in hinted if n not in roster]
    return matched, unmatched


def _norm(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", text or "")


def _similar(a: str, b: str) -> float:
    """轻量相似度：用于同一句被切两段时去重，不引入额外依赖。"""
    from difflib import SequenceMatcher
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def detect_kind(text: str, kinds: list[str] | None = None) -> tuple[str, float]:
    """返回 (类型, 置信度)。没有明确课堂动作就返回空类型。"""
    text = (text or "").strip()
    if len(text) < 7 or _NOT_TASK.search(text):
        return "", 0.0
    if _ROLL.search(text):
        return "rollcall", 0.92
    if _QUIZ.search(text):
        return "quiz", 0.88
    if textproc.homework_hit(text) or "homework" in (kinds or []):
        # 只提"作业"两个字不够，得有布置/提交/课后之类的动作感
        if re.search(r"(布置|交|提交|做|写|完成|课后|下次|下节|周末|截止|页|题)", text):
            return "homework", 0.90 if "作业" in text else 0.72
    return "", 0.0


def extract_due(text: str) -> str:
    for pat in _DUE_PATTERNS:
        m = pat.search(text or "")
        if m:
            return re.sub(r"\s+", "", m.group(1))
    return ""


_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def extract_due_date(text: str, base: date | None = None) -> str:
    """把「下周一 / 本周五 / 明天 / 12月15日」落成 ISO 日期，给任务日历用。

    只做保守解析：认不出（下次课、周末没说周几）就返回空字符串，日历归到「待定」，
    不猜一个日期让全班按错的截止时间交作业。
    """
    base = base or date.today()
    due = extract_due(text)
    if not due:
        return ""
    if due in ("下次课", "下节课"):
        return ""

    m = re.search(r"(下下|下|本|这)?个?(?:周|星期)([一二三四五六日天])", due)
    if m:
        prefix, wd = m.group(1) or "", _WEEKDAY[m.group(2)]
        if prefix == "下下":
            days = 14 - base.weekday() + wd
        elif prefix == "下":
            days = 7 - base.weekday() + wd
        else:
            days = wd - base.weekday()
            if days < 0 and not prefix:
                days += 7
        return (base + timedelta(days=days)).isoformat()

    if "周末" in due:
        days = 5 - base.weekday()
        if days <= 0:
            days += 7
        return (base + timedelta(days=days)).isoformat()

    for word, delta in (("大后天", 3), ("后天", 2), ("明天", 1),
                        ("今天", 0), ("今晚", 0)):
        if word in due:
            return (base + timedelta(days=delta)).isoformat()

    if "本周内" in due or "这周内" in due:
        return (base + timedelta(days=6 - base.weekday())).isoformat()

    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", due)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        for year in (base.year, base.year + 1):
            try:
                target = date(year, month, day)
            except ValueError:
                return ""
            if target >= base:
                return target.isoformat()
        return ""

    m = re.search(r"(\d{1,2})\s*[日号]", due)
    if m:
        day = int(m.group(1))
        year, month = base.year, base.month
        try:
            target = date(year, month, day)
        except ValueError:
            return ""
        if target < base:
            month += 1
            if month > 12:
                year, month = year + 1, 1
            try:
                target = date(year, month, day)
            except ValueError:
                return ""
        return target.isoformat()

    if re.search(r"\d{1,2}\s*[:：]\s*\d{2}\s*前", due):
        return base.isoformat()
    return ""


def local_polish(text: str, kind: str) -> str:
    """不依赖模型的兜底：去口头禅、收标点、截断，不改任何事实。"""
    t = (text or "").strip()
    t = _FILLER.sub("", t)
    t = re.sub(r"[，,]{2,}", "，", t)
    t = re.sub(r"[。.]{2,}", "。", t)
    t = re.sub(r"^[，,。.、\s]+", "", t)
    t = t.strip("，,。.、 ")
    if kind == "rollcall":
        return "请被点到的同学点「我到了」。"
    if t and t[-1] not in "。！？!?":
        t += "。"
    return t[:TASK_MAX_CHARS]


def default_title(kind: str, text: str, due: str = "") -> str:
    base = KIND_LABEL.get(kind, "课堂任务")
    if kind == "rollcall":
        return "课堂点名"
    head = re.sub(r"^(这节课|我们|今天|老师|那么|好|那)[，,]?", "", text or "")
    head = re.sub(r"^(的)?(作业|课后作业|随堂测|小测)(是|就是|就是做)?", "", head)
    head = head.lstrip("：:，,。.、 ")
    head = re.split(r"[，,。.；;]", head)[0][:18]
    return f"{base} · {head}" if head else base


def _prompt(kind: str, text: str, due: str) -> str:
    label = KIND_LABEL.get(kind, "课堂任务")
    return f"""你是课堂助教。把老师刚才的口语整理成一条可以直接发到学生端的{label}通知。
只输出一个 JSON 对象，不要解释，不要 markdown。字段：
title: 不超过 18 字的标题
text: 不超过 120 字的通知正文，书面语，保留原话里的页码、题号、数量、截止时间
due: 截止时间，原话没提就空字符串
points: 最多 4 条要点（没有就空数组）

硬规则：不许新增老师没说的题目、答案、页码或时间；不许改变数字；去掉口头禅和重复；不要写“同学们好”等套话。

老师原话：{text}
原话里提到的截止时间：{due or "未提到"}"""


def _keypoint_prompt(text: str, kinds: list[str] | None = None) -> str:
    return f"""你是课堂笔记助手。把老师这句课堂重点压成一条不超过 48 字的要点，保留原句的术语、数字、公式和结论；不新增、不评价、不改变意思。只输出一个 JSON 对象，不要解释，不要 markdown：{{"bullet":"要点"}}。

老师原句：{text}
类型：{"、".join(kinds or []) or "重点"}"""


@dataclass
class KeypointResult:
    text: str
    engine: str


def _keypoint_from_json(raw: str, text: str, engine: str) -> KeypointResult | None:
    data = _parse_json(raw)
    if not data:
        return None
    bullet = str(data.get("bullet") or "").strip()
    bullet = re.sub(r"^(要点|重点)\s*[:：]\s*", "", bullet).strip()
    if not bullet or len(bullet) < 4 or len(bullet) > 60:
        return None
    # 数字/页码不许被模型吞掉；时间也不许凭空补
    if any(n not in bullet for n in re.findall(r"\d+", text)):
        return None
    raw_time = {re.sub(r"\s+", "", m) for m in _TIME_TOKEN.findall(text)}
    out_time = {re.sub(r"\s+", "", m) for m in _TIME_TOKEN.findall(bullet)}
    if out_time - raw_time:
        return None
    return KeypointResult(text=bullet, engine=engine)


def polish_keypoint(text: str, kinds: list[str] | None = None) -> KeypointResult | None:
    """重点句润色：本地优先，没有模型时走 API；失败保持规则压缩的 bullet。"""
    prompt = _keypoint_prompt(text, kinds)
    if api_llm.local_allowed():
        body = {
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.2, "top_p": 0.85, "num_predict": 80,
                        "num_thread": OLLAMA_THREADS},
        }
        req = urllib.request.Request(
            OLLAMA_URL.rstrip("/") + "/api/generate",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _OLLAMA_LOCK:
                with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT) as r:
                    payload = json.loads(r.read().decode("utf-8"))
            got = _keypoint_from_json(payload.get("response") or "", text, f"ollama:{OLLAMA_MODEL}")
            if got:
                return got
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            pass
    if api_llm.api_ready():
        got = api_llm.chat(prompt, system="你是课堂笔记助手，只输出 JSON。", max_tokens=80)
        if got:
            result = _keypoint_from_json(got.text, text, got.provider)
            if result:
                return result
    return None


@dataclass
class PolishResult:
    text: str
    title: str
    due: str
    points: list[str]
    engine: str


def _parse_json(raw: str) -> dict[str, Any] | None:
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


def _result_from_json(data: dict[str, Any], text: str, kind: str, due: str,
                      engine: str) -> PolishResult | None:
    out_text = str(data.get("text") or "").strip()
    if not out_text or len(out_text) < 4:
        return None
    # 事实守卫：原话里的数字必须全部还在，模型不能把“第3页”吞了
    nums = re.findall(r"\d+", text)
    if any(n not in out_text for n in nums):
        return None
    # 时间守卫：模型不能凭空补“本周五 / 明天”；出现原话没有的日期就判失败
    raw_time = {re.sub(r"\s+", "", m) for m in _TIME_TOKEN.findall(text)}
    out_time = {re.sub(r"\s+", "", m) for m in _TIME_TOKEN.findall(out_text)}
    if out_time - raw_time:
        return None
    out_due = str(data.get("due") or "").strip()[:20] or due
    points = [str(p).strip()[:60] for p in (data.get("points") or []) if str(p).strip()][:4]
    title = str(data.get("title") or "").strip()[:18] or default_title(kind, out_text, out_due)
    return PolishResult(text=local_polish(out_text, kind), title=title,
                        due=out_due, points=points, engine=engine)


def ollama_polish(text: str, kind: str, due: str) -> PolishResult | None:
    """先试本机 Ollama；没模型/连不上时，自动回退到已配置的远程 API。"""
    prompt = _prompt(kind, text, due)
    if api_llm.local_allowed():
        body = {
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.2, "top_p": 0.9, "num_predict": 220,
                        "num_thread": OLLAMA_THREADS},
        }
        req = urllib.request.Request(
            OLLAMA_URL.rstrip("/") + "/api/generate",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _OLLAMA_LOCK:
                with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT) as r:
                    payload = json.loads(r.read().decode("utf-8"))
            data = _parse_json(payload.get("response") or "")
            if data:
                got = _result_from_json(data, text, kind, due, f"ollama:{OLLAMA_MODEL}")
                if got:
                    return got
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            pass
    if api_llm.api_ready():
        got = api_llm.chat(prompt, system="你是课堂助教，只输出任务 JSON。", max_tokens=220)
        if got:
            data = _parse_json(got.text)
            if data:
                result = _result_from_json(data, text, kind, due, got.provider)
                if result:
                    return result
    return None


def polish(text: str, kind: str, due: str) -> PolishResult:
    """同步函数，放到线程里跑；Ollama 失败/超时一律回本地规则。"""
    # 点名不走模型：模型很容易写成“已签到”，而实际上还没人点
    got = None if kind == "rollcall" else ollama_polish(text, kind, due)
    if got:
        return got
    fixed = local_polish(text, kind)
    return PolishResult(text=fixed, title=default_title(kind, fixed, due),
                        due=due, points=[], engine="local")


def create_candidate(session: Session, text: str, kind: str | None = None,
                     source: str = "voice", confidence: float | None = None,
                     anchor: str = "", anchor_t: float = 0.0,
                     anchor_text: str = "") -> dict[str, Any] | None:
    """从一句话生成待确认项；重复/太短/没动作就返回 None。"""
    text = (text or "").strip()
    if kind:
        conf = 0.95 if confidence is None else confidence
    else:
        kind, conf = detect_kind(text)
    if not kind or kind not in KIND_LABEL:
        return None
    due = extract_due(text)
    due_date = extract_due_date(text)
    for old in session.tasks[-8:]:
        if old["kind"] == kind and old["status"] in ("pending", "published") \
                and _similar(old["raw"], text) >= 0.72:
            return None
    task = session.add_task_candidate(
        kind=kind, raw=text[:160], due=due, due_date=due_date, source=source,
        confidence=conf, title=default_title(kind, text, due),
        text=local_polish(text, kind), anchor=anchor, anchor_t=anchor_t,
        anchor_text=anchor_text,
    )
    if kind == "rollcall":
        # 老师如果直接叫了名字，只点花名册里真实加入的人；没点名就发布时点全部在线
        hinted = _rollcall_names(text)
        matched, unmatched = _match_targets(session.members, text, hinted)
        task["targets"] = matched
        task["rollcall_mode"] = "named" if (hinted or matched) else "all"
        task["rollcall_unmatched"] = unmatched
    return task


async def refine(session: Session, task_id: str) -> None:
    """后台润色：先让候选项以本地整理版出现，Ollama 回来再原地升级。"""
    task = session.find_task(task_id)
    if not task or task["status"] != "pending":
        return
    try:
        got = await asyncio.to_thread(polish, task["raw"], task["kind"], task.get("due") or "")
    except Exception:                                      # noqa: BLE001
        got = PolishResult(text=local_polish(task["raw"], task["kind"]),
                           title=default_title(task["kind"], task["raw"]),
                           due=task.get("due") or "", points=[], engine="local")
    task = session.find_task(task_id)
    if not task or task["status"] != "pending":
        return
    task.update({
        "text": got.text[:TASK_MAX_CHARS],
        "title": got.title,
        "due": got.due,
        "points": got.points,
        "polish": got.engine,
        "polish_state": "done",
        "polished_at": time.time(),
    })
    session.touch()
    await session.broadcast_teachers({"type": "task_update", "action": "polish", "task": task})
