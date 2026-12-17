"""课堂智能语音捕获：点名（含自然呼名）、随堂练习、课后作业自动识别 + LLM 润色（带事实守卫）。

原则：只提议、不自动发送给学生；教师在实时教室或课后「上课内容」页手动核对、设置截止时间并点击发布。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from ..core import llm

KIND_LABEL = {"homework": "课后作业", "quiz": "随堂练习", "rollcall": "课堂点名"}

_ROLL_RE = re.compile(r"(点名(?!册)|签到|签个到|到了吗|到了没|答个到|答到|点个名)")
_CALLOUT_CTX = re.compile(r"(请|叫|问|让|有请|抽|找|同学|回答|说一下|来说|来讲|读一下|上来|起来|解释一下)")
_QUIZ_RE = re.compile(r"(随堂测|随堂测试|小测|课堂练习|随堂练习|限时\s*[一二三四五六七八九十\d]+\s*分钟|做一道|做两道|测验)")
_HW_RE = re.compile(r"(作业|课后任务|课后练习|习题|练习册|下次课交|下节课交|周末完成|回去做)")
_HW_FALSE = re.compile(r"(短作业|作业优先|作业调度|作业队列|重复提交|幂等)")
_NOT_TASK = re.compile(r"(作业|随堂测|小测).{0,8}(了吗|听懂|会不会|难不难|写完了吗)")
_FILLER_RE = re.compile(r"(呃|嗯|啊|那个|就是说|也就是说|对吧|是吧|对不对|是不是|好不好|然后呢|其实)")

_DUE_PATTERNS = [
    re.compile(r"(下下?周[一二三四五六日天])"),
    re.compile(r"(下?个?周[一二三四五六日天])"),
    re.compile(r"(明天|后天|大后天|今晚|今天|本周内|下次课|下节课|周末)"),
    re.compile(r"(\d{1,2}\s*月\s*\d{1,2}\s*[日号])"),
]
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def match_roster_names(roster: list[str], text: str) -> list[str]:
    matched: list[str] = []
    work = text or ""
    for name in sorted(set(n for n in roster if n), key=len, reverse=True):
        if name in work and name not in matched:
            matched.append(name)
            work = work.replace(name, "\0" * len(name))
    return matched


def extract_due(text: str) -> tuple[str, str]:
    due = ""
    for pat in _DUE_PATTERNS:
        m = pat.search(text or "")
        if m:
            due = re.sub(r"\s+", "", m.group(1))
            break
    if not due:
        return "", ""
    base = date.today()
    iso = ""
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
        iso = (base + timedelta(days=days)).isoformat()
    elif "明天" in due:
        iso = (base + timedelta(days=1)).isoformat()
    elif "后天" in due:
        iso = (base + timedelta(days=2)).isoformat()
    elif "今天" in due or "今晚" in due:
        iso = base.isoformat()
    else:
        m2 = re.search(r"(\d{1,2})月(\d{1,2})[日号]", due)
        if m2:
            try:
                t = date(base.year, int(m2.group(1)), int(m2.group(2)))
                if t < base:
                    t = date(base.year + 1, int(m2.group(1)), int(m2.group(2)))
                iso = t.isoformat()
            except ValueError:
                pass
    return due, iso


def detect_task(text: str, roster: list[str]) -> dict[str, Any] | None:
    """从老师一句课堂话语中识别点名、随堂练习或课后作业。"""
    t = (text or "").strip()
    if len(t) < 4 or _NOT_TASK.search(t):
        return None
    names = match_roster_names(roster, t)
    if _ROLL_RE.search(t) or (names and _CALLOUT_CTX.search(t)):
        return {
            "kind": "rollcall",
            "title": f"点名 · {'、'.join(names[:3])}" if names else "课堂点名 / 签到",
            "text": f"点名提问：{'、'.join(names)}" if names else "老师发起课堂签到，请点击「我到了」。",
            "due_text": "",
            "due_date": "",
            "targets": names,
        }
    if len(t) < 4:
        return None
    if _QUIZ_RE.search(t):
        due_text, due_date = extract_due(t)
        return {
            "kind": "quiz",
            "title": _default_title("quiz", t),
            "text": _local_polish(t),
            "due_text": due_text,
            "due_date": due_date,
            "targets": [],
        }
    if _HW_RE.search(t) and not _HW_FALSE.search(t):
        if re.search(r"(布置|交|提交|做|写|完成|课后|下次|下节|周末|截止|页|题|整理)", t):
            due_text, due_date = extract_due(t)
            return {
                "kind": "homework",
                "title": _default_title("homework", t),
                "text": _local_polish(t),
                "due_text": due_text,
                "due_date": due_date,
                "targets": [],
            }
    return None


def _local_polish(text: str) -> str:
    t = _FILLER_RE.sub("", (text or "").strip())
    t = re.sub(r"[，,]{2,}", "，", t).strip("，,。.、 ")
    if t and t[-1] not in "。！？!?":
        t += "。"
    return t[:140]


def _default_title(kind: str, text: str) -> str:
    base = KIND_LABEL.get(kind, "课堂任务")
    head = re.sub(r"^(这节课|今天|我们|大家|那么|最后|下面)[，,]?", "", text or "")
    head = re.sub(r"^(的)?(课后)?(作业|随堂练习|随堂测|小测)(是|就是)?", "", head).lstrip("：:，, ")
    head = re.split(r"[，,。.；;]", head)[0][:18]
    return f"{base} · {head}" if head else base


def polish_with_llm(kind: str, raw_text: str, due_text: str) -> dict[str, str]:
    """用本地 Ollama 或远程 API 把老师口语润色成书面任务通知（带数字事实守卫）。"""
    if kind == "rollcall":
        return {"title": "课堂点名", "text": _local_polish(raw_text), "due": due_text, "engine": "local"}
    label = KIND_LABEL.get(kind, "课堂任务")
    prompt = f"""你是课堂助教。把老师口语整理成一条发给学生的{label}通知。
只输出 JSON：{{"title":"不超过18字标题","text":"不超过120字书面通知","due":"截止时间或空串"}}
硬规则：不许编造未提到的题目、页码、数字或截止时间；必须保留原话中的所有数字与页码。

老师原话：{raw_text}
提取到的截止时间：{due_text or "未提到"}"""
    got = llm.chat_json(prompt, "你是课堂任务整理助手，只输出 JSON。", max_tokens=220)
    if got:
        data, engine = got
        out_text = str(data.get("text") or "").strip()
        nums = re.findall(r"\d+", raw_text)
        if len(out_text) >= 4 and all(n in out_text for n in nums):
            return {
                "title": str(data.get("title") or "").strip()[:24] or _default_title(kind, out_text),
                "text": _local_polish(out_text),
                "due": str(data.get("due") or "").strip()[:24] or due_text,
                "engine": engine,
            }
    return {
        "title": _default_title(kind, raw_text),
        "text": _local_polish(raw_text),
        "due": due_text,
        "engine": "local",
    }
