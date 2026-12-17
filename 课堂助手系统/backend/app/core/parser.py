"""多格式课程资料解析器：PDF / PPTX / DOCX / TXT / MD + 智能切块 + 专业术语热词提取。"""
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

STOPWORDS = {
    "我们", "今天", "这个", "那个", "什么", "可以", "大家", "一下", "就是",
    "然后", "所以", "但是", "因为", "如果", "已经", "还是", "这样", "那么",
    "进行", "表示", "通过", "以及", "一个", "没有", "知道", "这里", "那里",
    "同学", "老师", "内容", "主要", "问题", "方法", "过程", "情况", "时候",
}


def parse_document(filename: str, data: bytes) -> tuple[str, list[dict[str, Any]]]:
    """返回 (完整纯文本, 分页结构列表)。"""
    if not data:
        raise ValueError("上传的文件为空")
    if len(data) > 40 * 1024 * 1024:
        raise ValueError("文件超过 40MB 上限")
    low = (filename or "").lower()
    pages: list[dict[str, Any]] = []

    if low.endswith(".pdf"):
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            for i in range(min(len(doc), 120)):
                txt = (doc[i].get_text("text") or "").strip()
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                if lines:
                    pages.append({"index": i + 1, "title": lines[0][:40], "points": lines[1:7], "text": "\n".join(lines)})
        finally:
            doc.close()
    elif low.endswith(".pptx"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = sorted(
                [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)],
                key=lambda n: int(re.search(r"slide(\d+)\.xml$", n).group(1)),
            )
            for idx, name in enumerate(names[:120], 1):
                root = ET.fromstring(z.read(name))
                lines = []
                for p in root.iter(A_P):
                    t = "".join(e.text or "" for e in p.iter(A_T)).strip()
                    if t:
                        lines.append(t)
                if lines:
                    pages.append({"index": idx, "title": lines[0][:40], "points": lines[1:7], "text": "\n".join(lines)})
    elif low.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        lines = ["".join(e.text or "" for e in p.iter(W_T)).strip() for p in root.iter(W_P)]
        lines = [ln for ln in lines if ln]
        for i in range(0, len(lines), 12):
            seg = lines[i:i + 12]
            pages.append({"index": len(pages) + 1, "title": seg[0][:40], "points": seg[1:7], "text": "\n".join(seg)})
    elif low.endswith((".txt", ".md")):
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for i in range(0, len(lines), 12):
            seg = lines[i:i + 12]
            pages.append({"index": len(pages) + 1, "title": seg[0][:40], "points": seg[1:7], "text": "\n".join(seg)})
    else:
        raise ValueError("仅支持 PDF / PPTX / DOCX / TXT / MD 格式")

    full_text = "\n\n".join(p["text"] for p in pages).strip()
    if not full_text:
        raise ValueError("未能从文件中提取到文字（可能是纯图片扫描件）")
    return full_text, pages


def split_chunks(text: str, max_chars: int = 560, overlap: int = 80) -> list[str]:
    """按段落切分知识库切片，保留语义完整性与上下文重叠。"""
    paras = [p.strip() for p in re.split(r"\n{2,}", text or "") if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in paras:
        if len(cur) + len(p) + 1 <= max_chars:
            cur = f"{cur}\n{p}".strip() if cur else p
        else:
            if cur:
                chunks.append(cur)
            if len(p) <= max_chars:
                cur = p
            else:
                step = max(120, max_chars - overlap)
                for i in range(0, len(p), step):
                    chunks.append(p[i:i + max_chars].strip())
                cur = ""
    if cur:
        chunks.append(cur)
    return [c for c in chunks if len(c) >= 6][:120]


def extract_hotwords(material: str, limit: int = 48) -> list[str]:
    """从课件/知识库中抽取专业术语热词表，用于流式偏置与拼音纠错。"""
    if not material:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add(w: str, min_len: int = 2) -> None:
        w = w.strip()
        if not (min_len <= len(w) <= 10) or w in STOPWORDS or w.isdigit() or w in seen:
            return
        if len(out) < limit:
            seen.add(w)
            out.append(w)

    for token in re.split(r"[，。；：、\n\r\t（）()【】\[\]·,.;:/|　 ]+", material):
        add(token, min_len=2)
    try:
        import jieba.analyse
        for token in jieba.analyse.extract_tags(material, topK=limit * 2, allowPOS=("n", "nz", "vn", "eng")):
            add(token, min_len=3)
    except Exception:
        pass
    return out
