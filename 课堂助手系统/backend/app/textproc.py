"""文本加工：分层分类、要点压缩、术语抽取、隐私过滤、热词纠正。

这一层是"课堂字幕"和"通用转写"的分界线：转写只负责把声音变字，
这里负责判断哪些字值得让学生看、怎么看、要不要给孩子看。
"""
from __future__ import annotations

import difflib
import re
from functools import lru_cache
from typing import Any, Iterable, Sequence

from .config import FILLERS, PRIVACY_KEYWORDS, PRIVACY_PATTERNS

try:                     # 装了 pypinyin 就做同音纠错；没装则退回字面纠错，不影响启动
    from pypinyin import Style, lazy_pinyin
except Exception:        # pragma: no cover
    Style = None
    lazy_pinyin = None

# ---------------------------------------------------------------- 关键点规则

# 课堂闲聊：出现"题外话"整句不进要点，避免"注意看通知"被当成重点
_OFFTOPIC = re.compile(r"(题外话|顺便说一句|闲聊|插一句)")

# 作业类误报：算法/并发课上"短作业优先""重复提交"属于术语，不是任务布置
_HW_FALSE = re.compile(r"(短作业|作业优先|作业调度|作业队列|作业控制块|重复提交|幂等|不能.{0,3}提交)")
_HW_WORD = re.compile(r"(课后任务|课后练习|习题|练习册|交作业|下次课交|下节课交|周末完成|回去做)")


def homework_hit(text: str) -> bool:
    """句级判断"这句话是不是在布置作业"。

    只按上下文看单个"作业/提交"是不是术语，不做全文排除——
    否则一整段里出现一次"短作业优先"，整节课的作业都会漏掉（实测端到端召回从 100% 掉到 40%）。
    """
    text = text or ""
    if _HW_WORD.search(text):
        return True
    for m in re.finditer("作业", text):
        ctx = text[max(0, m.start() - 2): m.end() + 3]
        if re.search(r"(短作业|作业优先|作业调度|作业队列|作业控制块)", ctx):
            continue
        return True
    for m in re.finditer("提交", text):
        ctx = text[max(0, m.start() - 3): m.end() + 3]
        if re.search(r"(重复|幂等|不能|禁止)", ctx):
            continue
        return True
    return False

KIND_RULES: list[tuple[str, tuple[str, ...], int]] = [
    ("exam", ("考试", "期末", "期中", "会考", "考点", "必考", "占分", "大题", "考到", "考题", "常考", "重点考"), 3),
    ("homework", ("作业", "提交", "截止", "下次课", "预习", "实验报告", "交上来", "下周一交"), 3),
    ("definition", ("是指", "指的是", "定义为", "称作", "称为", "叫作", "所谓", "意思是"), 3),
    ("formula", ("公式", "等于", "乘以", "除以", "减去", "平方", "开方", "求和", "求导", "写成"), 2),
    ("rule", ("注意", "记住", "一定要", "关键是", "原则", "必须", "不能", "背下来", "分清楚", "务必"), 2),
    ("emphasis", ("重要", "核心", "重点", "结论", "总结", "本质", "关键词"), 2),
    ("example", ("例如", "比如", "举个例子", "假设", "举例"), 1),
    ("step", ("第一步", "第二步", "首先", "其次", "最后", "步骤"), 1),
]

KIND_LABEL = {
    "definition": "定义",
    "formula": "公式",
    "exam": "考点",
    "homework": "作业",
    "rule": "要点",
    "emphasis": "重点",
    "number": "数据",
    "example": "例子",
    "step": "步骤",
    "normal": "讲述",
    "filler": "口语",
}

_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?(?:%|‰)?|百分之[一二三四五六七八九十]+|几成)")
_PUNCT_RE = re.compile(r"[，,。.；;！!？?]+")
_QUOTE_RE = re.compile(r"[「『“\"]([^」』”\"]{2,12})[」』”\"]")
_EMPTY_CLAUSE = {"注意", "记住", "大家看", "好", "行", "那么", "然后", "所以", "嗯", "对"}


def strip_fillers(text: str) -> str:
    out = text
    for w in FILLERS:
        out = out.replace(w, "")
    out = re.sub(r"[，,]{2,}", "，", out)
    out = re.sub(r"^[，,。.\s]+", "", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip()


def classify(text: str) -> tuple[list[str], int]:
    """返回命中的类型与重要度（3 必读 / 2 要点 / 1 普通 / 0 口语）。"""
    # 只对单句生效：整段文本里出现一次"题外话"，不能把整节课判成闲聊
    if len(text) <= 40 and _OFFTOPIC.search(text):
        return ["filler"], 0
    kinds: list[str] = []
    score = 0
    for kind, words, weight in KIND_RULES:
        # "注意力机制"里的"注意"不是强调词，先剔掉再匹配
        probe = text.replace("注意力", "") if kind == "rule" else text
        if kind == "homework":
            hit = homework_hit(text)
        else:
            hit = any(w in probe for w in words)
        if hit:
            kinds.append(kind)
            score = max(score, weight)
    if _NUMBER_RE.search(text) and score <= 2:
        kinds.append("number")
        score = max(score, 2)
    if not kinds:
        kinds.append("normal")
        score = 1
    cleaned = strip_fillers(text)
    if len(cleaned) <= 6 and score <= 1:
        kinds.append("filler")
        score = 0
    return kinds, score


def compress(text: str, kinds: Sequence[str], limit: int = 30) -> str:
    """把口语长句压成一条要点，保留信息密度最高的分句。

    短句自动和相邻分句拼接，避免出现"注意""结论会考"这种只有半个意思的条目；
    作业、考点句则尽量把截止时间、范围一起带出来。
    """
    cleaned = strip_fillers(text)
    if not cleaned:
        return ""
    clauses = [c.strip() for c in _PUNCT_RE.split(cleaned) if c.strip()]
    if not clauses:
        return cleaned[:limit]

    keywords: set[str] = set()
    for kind, words, _ in KIND_RULES:
        if kind == "number" or kind in kinds:
            keywords.update(words)

    def clause_score(c: str) -> float:
        if c in _EMPTY_CLAUSE:
            return -2.0
        s = sum(1.5 for w in keywords if w in c)
        if _NUMBER_RE.search(c):
            s += 1.0
        if 8 <= len(c) <= limit:
            s += 0.5
        if len(c) < 5:
            s -= 1.5
        return s

    idx = max(range(len(clauses)), key=lambda i: clause_score(clauses[i]))
    merged = clauses[idx]

    need_context = len(merged) < 14 or any(k in kinds for k in ("homework", "exam"))
    if need_context:
        for j in (idx + 1 if idx + 1 < len(clauses) else None, idx - 1 if idx > 0 else None):
            if j is None:
                continue
            cand = merged + "，" + clauses[j] if j > idx else clauses[j] + "，" + merged
            if len(cand) <= 34:
                merged = cand
                break

    if len(merged) > limit:
        merged = merged[: limit - 1] + "…"
    return merged


def extract_terms(text: str, hotwords: Iterable[str] = ()) -> list[str]:
    """抽取术语：定义句式、引号、英文缩写、以及命中课件热词的词。"""
    terms: list[str] = []

    for m in re.finditer(r"([\u4e00-\u9fa5A-Za-z0-9]{2,10})(?:是指|指的是|定义为|称为|称作|叫作)", text):
        terms.append(m.group(1))
    for m in _QUOTE_RE.finditer(text):
        terms.append(m.group(1))
    for m in re.finditer(r"\b[A-Z][A-Za-z0-9\-]{1,10}\b", text):
        if len(m.group(0)) >= 2:
            terms.append(m.group(0))
    for w in hotwords:
        if w and w in text:
            terms.append(w)

    seen: list[str] = []
    for t in terms:
        t = t.strip()
        if t and t not in seen and len(t) >= 2:
            seen.append(t)
    return seen[:6]


def privacy_check(text: str) -> tuple[bool, str]:
    """返回（是否命中隐私, 脱敏后的文本）。命中的句子不投学生屏。"""
    flags = False
    masked = text
    for p in PRIVACY_PATTERNS:
        if re.search(p, masked):
            flags = True
            masked = re.sub(p, "＊＊＊＊", masked)
    for k in PRIVACY_KEYWORDS:
        if k in text:
            flags = True
    return flags, masked


@lru_cache(maxsize=8192)
def _py_key(text: str) -> tuple[str, ...]:
    """不带声调的拼音序列；用来判断"剃度/梯度"这类同音错。"""
    if not lazy_pinyin or not text:
        return ()
    try:
        return tuple(lazy_pinyin(text, style=Style.NORMAL, errors=lambda x: list(x)))
    except Exception:
        return ()


def _py_match(a: str, b: str) -> tuple[bool, float]:
    pa, pb = _py_key(a), _py_key(b)
    if not pa or len(pa) != len(pb):
        return False, 0.0
    same = sum(1 for x, y in zip(pa, pb) if x == y)
    return same == len(pa), same / len(pa)


def correct_with_hotwords(text: str, hotwords: Sequence[str]) -> str:
    """用课件热词做后处理纠错，治"傅里叶→复利叶""梯度下降→剃度下降"。

    sherpa 的离线模型不支持热词注入，所以在文本层补一刀。判定分两条路：
    字面相似（错字少）或拼音全同（同音不同字）；"温度下降"这种只是字面像、
    读音不同的不会被误改成"梯度下降"。
    """
    if not text or not hotwords:
        return text
    vocab = {h.strip() for h in hotwords if len(h.strip()) >= 2}
    out = text
    for hw in sorted(vocab, key=len, reverse=True):
        if hw in out:
            continue
        n = len(hw)
        replaced = False
        for size in (n, n - 1, n + 1):
            if size < 2:
                continue
            for i in range(0, max(0, len(out) - size + 1)):
                piece = out[i : i + size]
                if piece == hw or piece in vocab:
                    continue
                ratio = difflib.SequenceMatcher(None, piece, hw).ratio()
                ok = False
                if size == n:
                    if ratio >= 0.88:
                        ok = True
                    else:
                        all_same, py_sim = _py_match(piece, hw)
                        if all_same:
                            ok = True
                        elif n >= 5 and py_sim >= 0.8 and ratio >= 0.8:
                            ok = True
                else:
                    _, py_sim = _py_match(piece, hw)
                    if ratio >= 0.92 and py_sim >= 0.85:
                        ok = True
                if ok:
                    out = out[:i] + hw + out[i + size :]
                    replaced = True
                    break
            if replaced:
                break
        # 替换后可能已经包含该词，继续下一个热词
    return out


def bigrams(text: str) -> set[str]:
    t = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text)
    return {t[i : i + 2] for i in range(len(t) - 1)}


def similarity(a: str, b: str) -> float:
    ga, gb = bigrams(a), bigrams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def is_question(text: str) -> bool:
    if text.rstrip().endswith(("？", "?")):
        return True
    return any(w in text for w in ("老师，", "请问", "我想问", "能不能", "可以吗"))


def clean_display(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_CONNECTIVES = (
    "注意", "但是", "所以", "因为", "如果", "另外", "同时", "而且", "不过",
    "因此", "例如", "比如", "首先", "其次", "最后", "也就是说", "换句话说",
    "总的来说", "总结一下",
)


def soft_punctuate(text: str) -> str:
    """识别模型不出标点，这里补一层轻量断句，避免学生看到一整条没有停顿的长句。"""
    out = text.strip()
    if not out:
        return out
    for w in _CONNECTIVES:
        out = re.sub(rf"([^，。！？、]){w}", r"\1，" + w, out)
    # 句首提示语单独断开，"注意，……"比"注意……"好读
    out = re.sub(r"^(注意|记住|首先|其次|最后|另外|同时|总的来说)(?=[^，])", r"\1，", out)
    out = re.sub(r"，{2,}", "，", out)
    out = re.sub(r"^，", "", out)
    if not out.endswith(("。", "！", "？", "?")):
        out += "。"
    return out


# ------------------------------------------------------------------ 课件要点绑定
def bind_slide(text: str, points: Sequence[str]) -> int:
    """这句话对上了这一页的第几条要点（0 起）。对不上返回 -1。

    这是"字幕"和"上课"的分界：字只是流过去，绑到要点上才形成一页的知识结构，
    学生复习时看到的不是一屏流水句，而是"第 3 页第 2 点，老师当时是这么说的"。
    """
    if not points or not text:
        return -1
    clean = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text)
    best_i, best = -1, 0.0
    for i, point in enumerate(points):
        p = (point or "").strip()
        if len(p) < 2:
            continue
        pc = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", p)
        if len(pc) >= 3 and pc in clean:
            return i                    # 原词出现，直接算命中
        score = similarity(clean, pc)
        # 要点里的字被讲到一半也算线索，但权重压低：否则"今天讲梯度下降"也会挂到第 1 点
        covered = sum(1 for ch in set(pc) if ch in clean) / max(1, len(set(pc)))
        score = max(score, covered * 0.5)
        if score > best:
            best, best_i = score, i
    # 0.32 是"够像"的门槛：宁可不挂要点，也别给学生错的定位
    return best_i if best >= 0.32 else -1


def learn_from_correction(old: str, new: str) -> str:
    """老师改错字时，把改动的那一小段学成热词，这节课内不再犯同样的错。

    只学"整段替换"（≥2 字）：ASR 错一个音通常整词都错（"复利叶"→"傅里叶"）；
    单字差异多半是助词或标点，学进去反而污染热词表（试过把左右邻居凑成词，
    结果学出"讲四""的剃"这种垃圾，不如不学）。
    """
    if not old or not new or old == new:
        return ""
    matcher = difflib.SequenceMatcher(None, old, new)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace" or j2 - j1 < 2:
            continue
        term = re.sub(r"[，。！？、：；（）()\s]", "", new[j1:j2])
        term = term.strip("0123456789").rstrip("的地得")
        if 2 <= len(term) <= 8 and re.search(r"[\u4e00-\u9fa5A-Za-z]", term):
            return term
    return ""


# ---------------------------------------------------------------- 逆文本规整
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_BIG = {"万": 10000, "亿": 100000000}


def _cn_to_int(s: str) -> int | None:
    """中文数字转整数；支持"一千二百""二十三""一万二"这类常见课堂说法。"""
    if not s:
        return None
    total, section, num = 0, 0, 0
    for ch in s:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            section += (num or 1) * _CN_UNITS[ch]
            num = 0
        elif ch in _CN_BIG:
            section = (section + num) * _CN_BIG[ch]
            total += section
            section, num = 0, 0
        else:
            return None
    return total + section + num


# 只有后面跟了明确单位才敢转：孤立的"三"可能是序号、可能是"三角"
_UNIT_TAIL = ("年", "月", "日", "号", "个", "人", "次", "页", "题", "元", "块",
              "米", "千米", "厘米", "毫米", "秒", "分钟", "小时", "度", "倍", "组", "步")
_CN_NUM_RE = re.compile(r"[零〇一二两三四五六七八九十百千万亿]{1,8}")


def itn(text: str) -> str:
    """逆文本规整：把"百分之二十""三点五""二〇二六年"变成学生一眼能读的写法。

    只做高置信的模式，宁可不转也不乱转：
    - 百分之X / 千分之X → X% / X‰
    - 中文数字 + 点 + 中文数字 → 小数（三点五 → 3.5）
    - 中文数字 + 明确单位 → 阿拉伯数字（三百米 → 300米）
    - 四位年份（二〇二六 / 二零二六）→ 2026
    """
    if not text:
        return text
    out = text

    def pct(m: re.Match) -> str:
        raw = m.group(1)
        val = _cn_to_int(raw)
        return f"{val}%" if val is not None else m.group(0)

    out = re.sub(r"百分之([零〇一二两三四五六七八九十百千万亿]{1,7})", pct, out)
    out = re.sub(r"千分之([零〇一二两三四五六七八九十百千万亿]{1,7})", pct, out)

    # 年份：二〇二六 / 二零二六
    def year(m: re.Match) -> str:
        digits = "".join(str(_CN_DIGITS[c]) for c in m.group(1) if c in _CN_DIGITS)
        return f"{digits}年" if len(digits) == 4 else m.group(0)

    out = re.sub(r"([零〇一二三四五六七八九]{4})年", year, out)

    # 小数：三点五 / 零点二五
    def dec(m: re.Match) -> str:
        left = _cn_to_int(m.group(1))
        right = "".join(str(_CN_DIGITS[c]) for c in m.group(2) if c in _CN_DIGITS)
        if left is None or not right:
            return m.group(0)
        return f"{left}.{right}"

    out = re.sub(r"([零〇一二两三四五六七八九十]{1,3})点([零〇一二三四五六七八九]{1,4})", dec, out)

    # 数字 + 明确单位
    def unit(m: re.Match) -> str:
        val = _cn_to_int(m.group(1))
        return f"{val}{m.group(2)}" if val is not None else m.group(0)

    out = re.sub(
        r"([零〇一二两三四五六七八九十百千万亿]{1,8})(" + "|".join(_UNIT_TAIL) + r")",
        unit, out)
    return out


# ---------------------------------------------------------------- 低置信线索
def ratio(a: str, b: str) -> float:
    """两句的字面一致度（0–1），用于判断"最后一遍解码和上一遍差多少"。"""
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def tail_hint(text: str) -> str:
    """看半句尾巴，决定断句该等一等还是赶紧收。

    返回 extend（明显没说完）/ shrink（已经收尾）/ none。
    """
    t = (text or "").strip()
    if not t:
        return "none"
    if t.endswith(("。", "！", "？", "?", "!", "，", ",", "、", "：", ":", "；", ";")):
        return "shrink" if t.endswith(("。", "！", "？", "?", "!")) else "none"
    if t.endswith(("因为", "所以", "但是", "而且", "如果", "那么", "虽然", "不过",
                   "也就是", "比如说", "等于", "以及", "还有", "或者", "然后",
                   "首先", "其次", "最后", "的", "和", "与", "在", "把", "被",
                   "是", "有", "对", "从", "向", "给", "让", "就", "都", "也")):
        return "extend"
    return "none"


_NEAR_HOTWORD_REASON = "near_hotword"


def suspect_spans(text: str, hotwords: Sequence[str], energies: Sequence[float] | None = None,
                  energy_floor: float = 0.42) -> list[dict[str, Any]]:
    """标出"这句里哪些地方可能听错了"，给老师一个可以点的下划线。

    两类线索：
    1) 这一段音频能量明显低于本句中位数（含糊、走远、被噪声盖住）；
    2) 某个 2–5 字片段和热词只差一个音/一个字，模型大概率听成了近音词。
    """
    if not text:
        return []
    flags = [False] * len(text)
    reasons: list[str] = [""] * len(text)

    if energies and len(energies) >= len(text):
        for i, e in enumerate(energies[: len(text)]):
            if e < energy_floor:
                flags[i] = True
                reasons[i] = "low_energy"

    vocab = [h.strip() for h in hotwords if 2 <= len(h.strip()) <= 8]
    if vocab:
        for hw in vocab:
            if hw in text:
                continue
            n = len(hw)
            for size in (n, n - 1):
                if size < 2:
                    continue
                for i in range(0, max(0, len(text) - size + 1)):
                    piece = text[i: i + size]
                    if piece in vocab or re.search(r"[，。！？、\s]", piece):
                        continue
                    same, py_sim = _py_match(piece, hw)
                    if same or (py_sim >= 0.75 and difflib.SequenceMatcher(None, piece, hw).ratio() >= 0.5):
                        for k in range(i, i + size):
                            flags[k] = True
                            reasons[k] = "near_hotword"
    spans: list[dict[str, Any]] = []
    i = 0
    while i < len(text):
        if not flags[i]:
            i += 1
            continue
        j = i
        while j < len(text) and flags[j]:
            j += 1
        piece = text[i:j]
        if len(piece) >= 2 and not re.fullmatch(r"[，。！？、\s]+", piece):
            spans.append({"text": piece, "start": i, "end": j,
                          "reason": reasons[i] or "low_energy"})
        i = j
    return spans[:6]


def energy_per_char(text: str, tokens: Sequence[str], energies: Sequence[float]) -> list[float]:
    """把"每个 token 的能量"摊到"每个字"上，方便和文本对齐画下划线。"""
    out: list[float] = []
    for tok, e in zip(tokens, energies):
        out.extend([float(e)] * max(1, len(tok)))
    if len(out) < len(text):
        out.extend([1.0] * (len(text) - len(out)))
    return out[: len(text)]


