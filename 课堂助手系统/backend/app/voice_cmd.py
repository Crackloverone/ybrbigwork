"""教师端固定语音命令：老师说一句，系统听懂一件事。

原则：
1) 命令集固定、可枚举，不为"大而全"牺牲稳定性；宁可不认，也不乱执行。
2) 有副作用的动作（布置作业、点名、下课）一律"候选 → 确认"，老师点头才生效。
3) 认不出来就明确说"没听懂"，并把可用命令念给老师听，不静默失败。
4) 同一句话同时像两条命令时，按 CRITICAL 顺序只取一条，避免"下课"被当成"停记"。
"""
from __future__ import annotations

import difflib
import re
from typing import Any

# intent -> (标准说法, 触发词, 是否需要二次确认, 人话说明)
COMMANDS: dict[str, tuple[str, tuple[str, ...], bool, str]] = {
    "record_stop": ("停一下记录", ("停一下记录", "停止记录", "不要记录", "别记了", "停记", "这段别记"), False,
                    "字幕继续，但不进笔记和录音"),
    "record_start": ("继续记录", ("继续记录", "开始记录", "记下来", "恢复记录", "可以记了"), False,
                     "恢复记笔记与录音"),
    "replay_last": ("回看上一句", ("回看上一句", "上一句", "再说一遍", "重复一下", "刚才那句", "回放"), False,
                    "把上一句放大到屏幕"),
    "explain": ("解释这个词", ("解释这个词", "解释一下", "什么意思", "这个词", "讲讲这个"), False,
                "用本节课已讲内容解释"),
    "mark_key": ("这是重点", ("这是重点", "标记重点", "这里是重点", "划重点", "记为重点"), False,
                 "把这句标成必读重点"),
    "homework": ("布置作业", ("布置作业", "留作业", "作业是", "今天的作业", "作业布置"), True,
                 "先出候选，老师说发布才发"),
    "rollcall": ("开始点名", ("开始点名", "点个名", "点一下名", "点名字", "点名"), True,
                 "对已加入班级的同学发起签到"),
    "next_slide": ("下一页", ("下一页", "下一张", "翻页", "往下翻"), False, "同步课件到下一页"),
    "prev_slide": ("上一页", ("上一页", "上一张", "往回翻"), False, "同步课件回上一页"),
    "font_bigger": ("字幕大一点", ("字幕大一点", "字大一点", "字幕放大", "看不清"), False, "学生端字幕放大一档"),
    "start_class": ("开始上课", ("开始上课", "上课", "开始讲"), False, "开始记录这节课"),
    "end_class": ("下课", ("下课", "结束上课", "今天到这", "这节课到这里"), True, "结课并生成纪要"),
    "confirm": ("确认", ("确认", "确定", "发布", "好的发布", "就这样"), False, "确认上一条待确认命令"),
    "cancel": ("取消", ("取消", "算了", "不用了", "别发"), False, "放弃上一条待确认命令"),
}

# 冲突时的优先级：越靠前越先判定
_ORDER = ["confirm", "cancel", "end_class", "record_stop", "record_start", "rollcall",
          "homework", "mark_key", "replay_last", "explain", "next_slide", "prev_slide",
          "font_bigger", "start_class"]

HINTS = "可以说：开始上课、这是重点、布置作业、点个名、回看上一句、解释这个词、下一页、下课。"


def _norm(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")


def classify(text: str) -> dict[str, Any]:
    """返回 {intent, conf, label, needs_confirm, text}；认不出来 intent=unknown。"""
    raw = (text or "").strip()
    t = _norm(raw)
    if not t:
        return {"intent": "unknown", "conf": 0.0, "label": "", "needs_confirm": False, "text": raw}

    for intent in _ORDER:
        std, words, confirm, label = COMMANDS[intent]
        for w in words:
            if w in t:
                return {"intent": intent, "conf": 0.95, "label": std,
                        "needs_confirm": confirm, "text": raw, "desc": label}

    # 没有原词命中，再做一次整句相似度：认"开始上刻""下棵"这类近音错
    best: tuple[float, str] = (0.0, "unknown")
    for intent in _ORDER:
        std = COMMANDS[intent][0]
        score = difflib.SequenceMatcher(None, t, _norm(std)).ratio()
        if score > best[0]:
            best = (score, intent)
    if best[0] >= 0.72:
        intent = best[1]
        std, words, confirm, label = COMMANDS[intent]
        return {"intent": intent, "conf": round(best[0], 2), "label": std,
                "needs_confirm": confirm, "text": raw, "desc": label}

    return {"intent": "unknown", "conf": round(best[0], 2), "label": "", "needs_confirm": False,
            "text": raw}


def homework_text(text: str) -> str:
    """从"今天的作业是课后第三题下周一交"里剥出作业正文，去掉命令词本身。"""
    t = (text or "").strip()
    t = re.sub(r"^(请|帮我|给我|现在)?(布置一下|布置|留)(一下)?(今天的)?作业[，,：:是]?", "", t)
    t = re.sub(r"^(今天的|这节的|本次的)?作业[，,：:是]+", "", t)
    return t.strip(" ，,。.：:")[:160]


def as_payload(result: dict[str, Any], pending_id: str = "") -> dict[str, Any]:
    return {
        "type": "voice_cmd",
        "intent": result.get("intent"),
        "conf": result.get("conf"),
        "label": result.get("label") or "",
        "desc": result.get("desc") or "",
        "needs_confirm": bool(result.get("needs_confirm")),
        "text": result.get("text") or "",
        "pending": pending_id,
        "hints": HINTS if result.get("intent") == "unknown" else "",
    }
