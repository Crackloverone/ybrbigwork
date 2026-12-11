"""课件导入：把 .pptx / .docx / .txt 变成"页列表 + 热词"。

不引入 python-pptx / python-docx：pptx 和 docx 本质都是 zip + XML，
用标准库解压取 <a:t> / <w:t> 文本就行，零依赖、离线可用，答辩现场不会因为装包失败翻车。
"""
from __future__ import annotations

import io
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

A_P = "{http://schemas.openxmlformats.org/drawingml/2006/main}p"
A_T = "{http://schemas.openxmlformats.org/drawingml/2006/main}t"
W_P = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
W_T = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"

MAX_PAGES = 80
MAX_POINTS = 6
MAX_PAGE_TEXT = 4000

STOPWORDS = {
    "我们", "今天", "这个", "那个", "什么", "可以", "大家", "一下", "就是",
    "然后", "所以", "但是", "因为", "如果", "已经", "还是", "这样", "那么",
    "进行", "表示", "通过", "以及", "一个", "没有", "知道", "这里", "那里",
}


def extract_hotwords(material: str, limit: int = 40) -> list[str]:
    """从课件文本里提取候选术语，作为识别后的纠正词表。

    先按标点切成短语（保留"梯度下降"这种完整术语），再用 jieba 的 TF-IDF
    补一批被标点切散、但在这份课件里反复出现的词，热词覆盖越全，纠错越准。
    """
    if not material:
        return []
    raw = re.split(r"[，。；：、\n\r\t（）()【】\[\]·,.;:/|　 ]+", material)
    out: list[str] = []

    def add(token: str, min_len: int = 2) -> None:
        token = token.strip()
        if not (min_len <= len(token) <= 10):
            return
        if token in STOPWORDS or token.isdigit():
            return
        if token not in out and len(out) < limit:
            out.append(token)

    for token in raw:
        add(token)
    try:
        import jieba.analyse

        # jieba 只补 3 字以上的术语："学习""下降"这种通用两字词进了热词表，
        # 反而会在无关句子里乱替换，宁缺毋滥。
        for token in jieba.analyse.extract_tags(
                material, topK=limit * 2, allowPOS=("n", "nz", "vn", "v", "eng")):
            add(token, min_len=3)
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def merge_hotwords(old: list[str], new: list[str], limit: int = 60) -> list[str]:
    """合并热词：先保老的（老师手工改过），再补新课件里的。"""
    out = list(old or [])
    for word in new or []:
        if word not in out and len(out) < limit:
            out.append(word)
    return out


def _clean(line: str) -> str:
    return re.sub(r"\s+", " ", (line or "")).strip()


def _page(index: int, lines: list[str]) -> dict[str, Any]:
    """一页课件：首行当标题，其余短句当要点（最多 6 条）。"""
    lines = [_clean(x) for x in lines if _clean(x)]
    title = lines[0][:40] if lines else f"第{index}页"
    points: list[str] = []
    for line in lines[1:]:
        if len(line) < 4:
            continue
        cut = line[:60]
        if cut not in points:
            points.append(cut)
        if len(points) >= MAX_POINTS:
            break
    if not points and lines:
        points = [title]
    return {
        "index": index,
        "title": title,
        "points": points,
        "text": "\n".join(lines)[:MAX_PAGE_TEXT],
    }


_NUMERIC = re.compile(r"[\d\s.,%·/:\-（）()]+")


def _page_from_rows(index: int, rows: list[tuple[str, int]]) -> dict[str, Any]:
    """一行 = (文字, 字号)。标题取"字号最大、且像一句话"的那行。

    PPT 里数字面板的 121/809 也常常是超大字号，所以纯数字行不参选；
    这样封面选的是主标题，内页选的是小标题，而不是第一行或最大的数字。
    """
    rows = [(t.strip(), s) for t, s in rows if t and t.strip()]
    if not rows:
        return _page(index, [])
    title_idx = 0
    cand = [i for i, (t, _) in enumerate(rows)
            if 2 <= len(t) <= 40 and not _NUMERIC.fullmatch(t)]
    if cand:
        best = max(cand, key=lambda i: rows[i][1])
        if rows[best][1] > 0:
            title_idx = best
    elif rows[0][1] == 0:
        title_idx = 0
    title = rows[title_idx][0][:40]
    points: list[str] = []
    for i, (t, _) in enumerate(rows):
        if i == title_idx or len(t) < 4:
            continue
        cut = t[:60]
        if cut not in points:
            points.append(cut)
        if len(points) >= MAX_POINTS:
            break
    if not points:
        points = [title]
    return {
        "index": index,
        "title": title,
        "points": points,
        "text": "\n".join(t for t, _ in rows)[:MAX_PAGE_TEXT],
    }


def _pptx_pages(data: bytes) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist()
                 if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.search(r"slide(\d+)\.xml$", n).group(1)))
        pages = []
        for i, name in enumerate(names[:MAX_PAGES], 1):
            try:
                root = ET.fromstring(z.read(name))
            except ET.ParseError:
                continue
            # 按"段落"取文字，不按 run 取：PowerPoint 会把一行标题拆成好几个
            # <a:t>（字体/加粗不同），逐 run 取会把一句话切成一堆碎片。
            rows: list[tuple[str, int]] = []
            for p in root.iter(A_P):
                text = "".join(t.text or "" for t in p.iter(A_T)).strip()
                if not text:
                    continue
                sizes = [int(e.get("sz")) for e in p.iter()
                         if (e.get("sz") or "").isdigit()]
                rows.append((text, max(sizes) if sizes else 0))
            if not rows:                        # 少数模板没有 a:p 包裹
                rows = [(t.text.strip(), 0) for t in root.iter(A_T)
                        if t.text and t.text.strip()]
            pages.append(_page_from_rows(i, rows))
        return pages


def _docx_lines(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml")
    root = ET.fromstring(xml)
    lines = []
    for p in root.iter(W_P):
        text = "".join(t.text or "" for t in p.iter(W_T)).strip()
        if text:
            lines.append(text)
    return lines


def _text_lines(data: bytes) -> list[str]:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc).splitlines()
        except UnicodeDecodeError:
            continue
    return []


PAGE_MARK = re.compile(r"^(第\s*\d+\s*页|P\s*\d+|Slide\s*\d+|\d+\s*/\s*\d+)")


def _page_groups(lines: list[str]) -> list[list[str]]:
    """纯文本讲义：有"第 N 页"标记就按标记切，没有就每 12 行一段。"""
    groups: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        text = line.strip()
        if PAGE_MARK.match(text) and cur:
            groups.append(cur)
            cur = [line]
        else:
            cur.append(line)
    if cur:
        groups.append(cur)
    if len(groups) == 1 and len(cur) > 12:
        groups = [lines[i:i + 12] for i in range(0, len(lines), 12)]
    return groups


def parse_courseware(filename: str, data: bytes) -> list[dict[str, Any]]:
    """按扩展名解析课件，返回页列表。解析不了就抛 ValueError，让接口回 400。"""
    name = (filename or "").lower()
    if len(data) > 40 * 1024 * 1024:
        raise ValueError("课件太大（>40MB），请精简后再传")
    if name.endswith(".pptx"):
        pages = _pptx_pages(data)
    elif name.endswith(".docx"):
        lines = _docx_lines(data)
        if not lines:
            raise ValueError("这个 docx 里没有读到文字")
        # 讲义按"段"切页：行数太多时按 12 行一段，避免一页要点被压成一条
        pages = []
        chunk = 12
        for i in range(0, len(lines), chunk):
            pages.append(_page(len(pages) + 1, lines[i:i + chunk]))
            if len(pages) >= MAX_PAGES:
                break
    elif name.endswith(".txt") or name.endswith(".md"):
        lines = _text_lines(data)
        if not lines:
            raise ValueError("文本为空或编码无法识别")
        pages = []
        for group in _page_groups(lines)[:MAX_PAGES]:
            pages.append(_page(len(pages) + 1, group))
    else:
        raise ValueError("只支持 .pptx / .docx / .txt / .md")
    if not pages:
        raise ValueError("没有解析出任何页面，可能是空文件或纯图片课件")
    return pages


def pages_text(pages: list[dict[str, Any]]) -> str:
    return "\n".join(p.get("text") or "" for p in pages)
