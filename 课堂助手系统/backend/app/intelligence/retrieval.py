"""语义混合知识库检索：bge-small-zh-v1.5 (ONNX int8) 稠密向量 + jieba BM25 稀疏检索。"""
from __future__ import annotations

import math
import re
import threading
from typing import Any

import numpy as np

from ..config import BGE_ONNX_DIR
from ..db import db_conn

_LOCK = threading.Lock()
_SESS: Any = None
_VOCAB: dict[str, int] = {}
_MODEL_NAME = ""
_LOAD_ERR = ""


def init_retrieval() -> bool:
    global _SESS, _VOCAB, _MODEL_NAME, _LOAD_ERR
    if not BGE_ONNX_DIR.exists():
        _LOAD_ERR = "缺少 bge-small-zh-v1.5-onnx"
        return False
    model = BGE_ONNX_DIR / "model.int8.onnx"
    if not model.exists():
        model = BGE_ONNX_DIR / "model.onnx"
    vocab = BGE_ONNX_DIR / "vocab.txt"
    if not (model.exists() and vocab.exists()):
        _LOAD_ERR = "bge 模型文件不完整"
        return False
    try:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        _SESS = ort.InferenceSession(str(model), sess_options=opts, providers=["CPUExecutionProvider"])
        _VOCAB = {tok: i for i, tok in enumerate(vocab.read_text("utf-8").splitlines())}
        _MODEL_NAME = f"bge-small-zh-v1.5 ({model.name})"
        print(f"[检索] 语义检索已就绪：{_MODEL_NAME}")
        return True
    except Exception as exc:
        _LOAD_ERR = f"{type(exc).__name__}: {exc}"
        _SESS = None
        return False


def retrieval_status() -> dict[str, Any]:
    return {"semantic": _SESS is not None, "model": _MODEL_NAME, "error": _LOAD_ERR}


def _tokenize(text: str, max_len: int = 256) -> list[int]:
    cls_id = _VOCAB.get("[CLS]", 101)
    sep_id = _VOCAB.get("[SEP]", 102)
    unk_id = _VOCAB.get("[UNK]", 100)
    ids = [cls_id]
    for ch in (text or "").strip().lower():
        if ch.isspace():
            continue
        ids.append(_VOCAB.get(ch, unk_id))
        if len(ids) >= max_len - 1:
            break
    ids.append(sep_id)
    return ids


def embed(texts: list[str]) -> np.ndarray | None:
    if _SESS is None or not texts:
        return None
    seqs = [_tokenize(t) for t in texts]
    max_l = max(len(s) for s in seqs)
    arr = np.zeros((len(seqs), max_l), dtype=np.int64)
    mask = np.zeros((len(seqs), max_l), dtype=np.int64)
    for i, s in enumerate(seqs):
        arr[i, :len(s)] = s
        mask[i, :len(s)] = 1
    feeds = {"input_ids": arr, "attention_mask": mask}
    in_names = {i.name for i in _SESS.get_inputs()}
    if "token_type_ids" in in_names:
        feeds["token_type_ids"] = np.zeros_like(arr)
    with _LOCK:
        out = _SESS.run(None, feeds)[0]  # [B, L, D]
    vecs = out[:, 0, :].astype(np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.maximum(norms, 1e-6)


def pack_vec(vec: np.ndarray) -> bytes:
    return vec.astype(np.float32).tobytes()


def unpack_vec(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


def _jieba_tokens(text: str) -> list[str]:
    try:
        import jieba
        return [w.strip().lower() for w in jieba.lcut(text or "") if len(w.strip()) >= 2]
    except Exception:
        return re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]{2,}", (text or "").lower())


def search_course_knowledge(course_id: str, query: str, top_k: int = 4) -> list[dict[str, Any]]:
    """课程知识库语义 + BM25 混合检索，返回带分数的匹配片段。"""
    if not course_id or not (query or "").strip():
        return []
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT c.id, c.doc_id, c.text, c.embedding, d.title "
            "FROM knowledge_chunks c JOIN knowledge_docs d ON d.id=c.doc_id "
            "WHERE c.course_id=? ORDER BY c.seq",
            (course_id,),
        ).fetchall()
        if not rows:
            return []
        texts = [r["text"] for r in rows]
        blobs = [r["embedding"] for r in rows]
        missing = [i for i, b in enumerate(blobs) if b is None]
        if missing and _SESS is not None:
            vecs = embed([texts[i] for i in missing])
            if vecs is not None:
                upd = []
                for k, i in enumerate(missing):
                    blobs[i] = pack_vec(vecs[k])
                    upd.append((blobs[i], rows[i]["id"]))
                conn.executemany("UPDATE knowledge_chunks SET embedding=? WHERE id=?", upd)

    # 1. 稠密语义分
    dense_scores = np.zeros(len(rows), dtype=np.float32)
    has_dense = False
    if _SESS is not None:
        qv = embed([query])
        if qv is not None:
            q = qv[0]
            for i, b in enumerate(blobs):
                dv = unpack_vec(b)
                if dv is not None and dv.shape == q.shape:
                    dense_scores[i] = float(np.dot(q, dv))
                    has_dense = True

    # 2. BM25 词法分
    q_toks = _jieba_tokens(query)
    doc_toks = [_jieba_tokens(t) for t in texts]
    N = len(doc_toks)
    avgdl = sum(len(d) for d in doc_toks) / max(1, N)
    df: dict[str, int] = {}
    for d in doc_toks:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    bm25 = np.zeros(N, dtype=np.float32)
    for i, d in enumerate(doc_toks):
        if not d:
            continue
        tf: dict[str, int] = {}
        for w in d:
            tf[w] = tf.get(w, 0) + 1
        score = 0.0
        for w in q_toks:
            f = tf.get(w, 0)
            if f == 0:
                continue
            idf = math.log(1 + (N - df.get(w, 0) + 0.5) / (df.get(w, 0) + 0.5))
            score += idf * (f * 2.2) / (f + 1.2 * (1 - 0.75 + 0.75 * len(d) / max(1.0, avgdl)))
        bm25[i] = score
    bm_max = float(np.max(bm25)) if N else 0.0
    bm_norm = bm25 / bm_max if bm_max > 1e-6 else bm25

    # 3. 混合打分与过滤
    hits = []
    for i, r in enumerate(rows):
        d_sc = float(dense_scores[i])
        b_sc = float(bm_norm[i])
        if has_dense:
            final = 0.65 * max(0.0, d_sc) + 0.35 * b_sc
            if d_sc < 0.36 and b_sc < 0.18:
                continue
        else:
            final = b_sc
            if b_sc < 0.15:
                continue
        hits.append({
            "chunk_id": r["id"],
            "doc_id": r["doc_id"],
            "title": r["title"],
            "text": r["text"],
            "score": round(min(0.99, final), 3),
            "match": "hybrid" if has_dense else "lexical",
        })
    hits.sort(key=lambda x: x["score"], reverse=True)
    return hits[:top_k]
