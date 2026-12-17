"""课堂文本加工：分类分层、口头禅压缩、隐私脱敏、拼音热词纠错、ITN 与可疑字标注。"""
from __future__ import annotations

import difflib
import re
from typing import Any

from ..config import PRIVACY_KEYWORDS, PRIVACY_PATTERNS

_FILLER_RE = re.compile(
    r"(呃|嗯|啊|那个|这个|就是说|也就是说|对吧|是吧|对不对|是不是|好不好|然后呢|其实|你看|大家看|我们来看一下|我们来看)"
)
_DEF_RE = re.compile(r"(定义|是指|叫做|称为|所谓|概念|含义|本质是|核心是)")
_FORMULA_RE = re.compile(r"(公式|等于|推导|定理|定律|方程|函数|时间复杂度|空间复杂度|O\(|=)")
_EXAM_RE = re.compile(r"(重点|考点|必考|考试|会考|常考|注意|记住|划重点|容易错|易错)")
_HW_RE = re.compile(r"(作业|课后练习|习题|练习册|提交|下周[一二三四五六日天]交|下次课交)")
_QUIZ_RE = re.compile(r"(随堂测|随堂练习|小测|课堂练习|测验|做一道|做两道)")
_Q_RE = re.compile(r"(吗[？?]?$|呢[？?]?$|请问|老师.*(问|意思|怎么|为什么)|没听懂)")
_TAIL_EXTEND = re.compile(r"(因为|所以|但是|而且|也就是说|如果|那么|比如|例如|以及|或者|、|，)$")
_TAIL_SHRINK = re.compile(r"[。！？!?]$")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def fmt_time(sec: float) -> str:
    s = max(0, int(sec or 0))
    return f"{s // 60:02d}:{s % 60:02d}"


def common_prefix_len(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a or "", b or "").ratio()


def tail_hint(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    if _TAIL_EXTEND.search(t):
        return "extend"
    if _TAIL_SHRINK.search(t):
        return "shrink"
    return ""


def _cn_to_int(s: str) -> int | None:
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    units = {"十": 10, "百": 100, "千": 1000}
    for ch in s:
        if ch in _CN_DIGIT:
            cur = _CN_DIGIT[ch]
        elif ch in units:
            u = units[ch]
            total += (cur if cur else 1) * u
            cur = 0
        else:
            return None
    return total + cur


def itn(text: str) -> str:
    """轻量逆文本规整：百分之二十 → 20%，第十二页 → 第12页。"""
    t = text or ""
    t = re.sub(r"百分之([零〇一二两三四五六七八九十百]+)",
               lambda m: f"{_cn_to_int(m.group(1))}%" if _cn_to_int(m.group(1)) is not None else m.group(0), t)
    t = re.sub(r"第([一二两三四五六七八九十百]+)([页章节题讲周天])",
               lambda m: f"第{_cn_to_int(m.group(1))}{m.group(2)}" if _cn_to_int(m.group(1)) is not None else m.group(0), t)
    return t


def _py(s: str) -> list[str]:
    try:
        from pypinyin import lazy_pinyin
        return lazy_pinyin(s)
    except Exception:
        return list(s)


def correct_with_hotwords(text: str, hotwords: list[str] | None) -> str:
    """字面 + 拼音双判定热词纠错，专门治“傅里叶→复利叶”“梯度→剃度”。"""
    if not text or not hotwords:
        return text or ""
    out = text
    for hw in hotwords[:60]:
        hw = (hw or "").strip()
        L = len(hw)
        if not (2 <= L <= 8) or hw in out:
            continue
        if not all("\u4e00" <= ch <= "\u9fff" for ch in hw):
            continue
        hw_py = _py(hw)
        # 快速滑窗扫描
        i = 0
        while i <= len(out) - L:
            seg = out[i:i + L]
            if seg != hw and all("\u4e00" <= ch <= "\u9fff" for ch in seg):
                seg_py = _py(seg)
                same_py = sum(1 for a, b in zip(hw_py, seg_py) if a == b)
                if same_py == L or (L >= 3 and same_py >= L - 1 and sum(a == b for a, b in zip(hw, seg)) >= 1):
                    out = out[:i] + hw + out[i + L:]
                    i += L
                    continue
            i += 1
    return out


def suspect_spans(text: str, hotwords: list[str] | None) -> list[dict[str, Any]]:
    """标出与热词只差一个音的可疑词，便于老师一键核对。"""
    if not text or not hotwords:
        return []
    spans: list[dict[str, Any]] = []
    for hw in hotwords[:40]:
        hw = (hw or "").strip()
        L = len(hw)
        if not (2 <= L <= 6) or hw in text or not all("\u4e00" <= ch <= "\u9fff" for ch in hw):
            continue
        hw_py = _py(hw)
        for i in range(len(text) - L + 1):
            seg = text[i:i + L]
            if all("\u4e00" <= ch <= "\u9fff" for ch in seg):
                seg_py = _py(seg)
                same = sum(1 for a, b in zip(hw_py, seg_py) if a == b)
                if same == L - 1 and L >= 3:
                    spans.append({"start": i, "end": i + L, "reason": "near_hotword", "suggest": hw})
                    break
        if len(spans) >= 4:
            break
    return spans


def learn_hotword_from_diff(old_text: str, new_text: str) -> str:
    """老师人工改错一句字幕时，自动抽出被改出的 2–8 字术语沉淀为课程热词。"""
    sm = difflib.SequenceMatcher(None, old_text or "", new_text or "")
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "insert"):
            seg = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", (new_text or "")[j1:j2])
            if 2 <= len(seg) <= 8:
                return seg
    return ""


def privacy_check(text: str) -> bool:
    t = text or ""
    for pat in PRIVACY_PATTERNS:
        if re.search(pat, t):
            return True
    if any(k in t for k in PRIVACY_KEYWORDS) and re.search(r"(\d+|同学|小[A-Z\u4e00-\u9fff])", t):
        return True
    return False


def classify(text: str) -> tuple[list[str], int]:
    """返回 (类型标签列表, 重要度 0-3)。"""
    t = (text or "").strip()
    kinds: list[str] = []
    imp = 1
    if _DEF_RE.search(t):
        kinds.append("definition")
        imp = max(imp, 3)
    if _FORMULA_RE.search(t):
        kinds.append("formula")
        imp = max(imp, 3)
    if _EXAM_RE.search(t):
        kinds.append("exam")
        imp = max(imp, 3)
    if _HW_RE.search(t):
        kinds.append("homework")
        imp = max(imp, 3)
    if _QUIZ_RE.search(t):
        kinds.append("quiz")
        imp = max(imp, 2)
    if not kinds:
        clean_len = len(_FILLER_RE.sub("", t))
        if clean_len < 6:
            return ["chat"], 0
        kinds = ["lecture"]
        imp = 2 if clean_len >= 18 else 1
    return kinds, imp


def compress(text: str) -> str:
    t = _FILLER_RE.sub("", (text or "").strip())
    t = re.sub(r"[，,]{2,}", "，", t).strip("，,、 ")
    return t[:80]


def is_question_sentence(text: str) -> bool:
    return bool(_Q_RE.search((text or "").strip()))
