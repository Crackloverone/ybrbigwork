"""学生端低声指令的意图识别（关键词优先，够快够稳）。"""
from __future__ import annotations

import re

INTENTS: dict[str, tuple[str, ...]] = {
    "repeat": ("重复", "再说", "重说", "没听清", "没看清", "回放", "再看", "上一句", "刚才那句"),
    "slower": ("慢一点", "慢点", "太快", "跟不上", "慢一些", "精简", "简单点"),
    "explain": ("什么意思", "意思", "什么是", "啥意思", "解释", "为什么", "怎么理解", "不懂"),
    "mark": ("标记", "记一下", "记下来", "存一下", "收藏", "重点", "不懂这句"),
    "todo": ("作业", "待办", "任务", "要交", "截止"),
    "note": ("笔记", "整理", "总结", "导出"),
    "pause": ("停一下", "暂停", "先停"),
}

REPLY = {
    "repeat": "已把上一句放到你的屏幕上，可以再看一遍。",
    "slower": "已切换为精简模式，只显示重点句。",
    "mark": "已加入你的疑问清单，课后会一起生成笔记。",
    "todo": "已打开待办清单。",
    "note": "课后笔记已经生成，可以在页面右上角导出。",
    "pause": "已暂停你这一侧的自动滚动。",
}

HINTS = "可以说：重复、慢一点、什么意思、标记一下。"


def classify_command(text: str) -> tuple[str, float]:
    t = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    if not t:
        return "unknown", 0.0
    for intent, words in INTENTS.items():
        for w in words:
            if w in t:
                return intent, 0.95
    return "explain", 0.35
