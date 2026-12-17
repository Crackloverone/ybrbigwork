"""3D-Speaker 512 维身份声纹引擎：按用户身份持久化绑定声纹，课前在声纹中心注册，课上自动加载护航。"""
from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from ..config import SAMPLE_RATE, SPEAKER_ENABLED, SPEAKER_MODEL
from ..db import db_conn

_EXTRACTOR: Any = None
_EXTRACT_LOCK = threading.Lock()
_LOAD_ERR = ""


def init_speaker() -> bool:
    global _EXTRACTOR, _LOAD_ERR
    if not SPEAKER_ENABLED:
        _LOAD_ERR = "已关闭"
        return False
    if not SPEAKER_MODEL.exists():
        _LOAD_ERR = f"缺少 {SPEAKER_MODEL.name}"
        return False
    try:
        import sherpa_onnx

        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(SPEAKER_MODEL), num_threads=2, debug=False, provider="cpu"
        )
        _EXTRACTOR = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        print("[声纹] 3D-Speaker 512 维声纹核验已就绪")
        return True
    except Exception as exc:
        _LOAD_ERR = f"{type(exc).__name__}: {exc}"
        _EXTRACTOR = None
        return False


def speaker_status() -> dict[str, Any]:
    return {"ready": _EXTRACTOR is not None, "model": SPEAKER_MODEL.name if _EXTRACTOR else "", "error": _LOAD_ERR}


def _embed(audio: np.ndarray) -> np.ndarray | None:
    if _EXTRACTOR is None or audio.size < int(SAMPLE_RATE * 0.8):
        return None
    pcm = np.ascontiguousarray(audio, dtype=np.float32)
    with _EXTRACT_LOCK:
        s = _EXTRACTOR.create_stream()
        s.accept_waveform(SAMPLE_RATE, pcm)
        s.input_finished()
        if not _EXTRACTOR.is_ready(s):
            return None
        vec = np.array(_EXTRACTOR.compute(s), dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return (vec / norm) if norm > 1e-6 else None


def extract_enrollment_vector(audio: np.ndarray) -> dict[str, Any]:
    """从 3~15 秒朗读音频中提取多窗融合 512 维单位声纹向量与质量评分。"""
    if _EXTRACTOR is None:
        return {"ok": False, "error": _LOAD_ERR or "声纹模型未就绪"}
    if audio.size < int(SAMPLE_RATE * 2.0):
        return {"ok": False, "error": "有效录音不足 2 秒，请朗读满 5–8 秒"}
    rms = float(np.sqrt(np.mean(audio.astype(np.float32) ** 2))) if audio.size else 0.0
    if rms < 0.003:
        return {"ok": False, "error": "录音音量过低或静音，请靠近麦克风重试"}

    step = int(SAMPLE_RATE * 2.0)
    win = int(SAMPLE_RATE * 3.0)
    vecs: list[np.ndarray] = []
    if audio.size <= win:
        v = _embed(audio)
        if v is not None:
            vecs.append(v)
    else:
        for i in range(0, max(1, audio.size - SAMPLE_RATE), step):
            seg = audio[i:i + win]
            if seg.size >= SAMPLE_RATE:
                v = _embed(seg)
                if v is not None:
                    vecs.append(v)
    if not vecs:
        return {"ok": False, "error": "无法提取有效声纹特征，请保持安静环境并清晰朗读"}

    mean = np.mean(vecs, axis=0)
    mean = (mean / max(1e-6, float(np.linalg.norm(mean)))).astype(np.float32)
    # 质量分：衡量多窗内部一致性 + 音量充足度
    consistency = float(np.mean([float(np.dot(mean, v)) for v in vecs])) if len(vecs) > 1 else 0.92
    quality = max(0.55, min(0.99, round(consistency * (1.0 if rms >= 0.015 else 0.88), 3)))
    return {
        "ok": True,
        "vector": mean,
        "dim": int(mean.size),
        "windows": len(vecs),
        "duration_sec": round(audio.size / SAMPLE_RATE, 1),
        "quality_score": quality,
    }


def save_user_voiceprint(user_id: str, audio: np.ndarray) -> dict[str, Any]:
    """提取并持久化保存用户 1 对 1 身份声纹。"""
    ext = extract_enrollment_vector(audio)
    if not ext.get("ok"):
        return ext
    vec: np.ndarray = ext["vector"]
    now = time.time()
    blob = vec.astype(np.float32).tobytes()
    with db_conn() as conn:
        old = conn.execute("SELECT created_at FROM user_voiceprints WHERE user_id=?", (user_id,)).fetchone()
        created = float(old["created_at"]) if old else now
        conn.execute(
            "INSERT INTO user_voiceprints (user_id, embedding, dim, windows, duration_sec, quality_score, model_name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "embedding=excluded.embedding, dim=excluded.dim, windows=excluded.windows, "
            "duration_sec=excluded.duration_sec, quality_score=excluded.quality_score, "
            "model_name=excluded.model_name, updated_at=excluded.updated_at",
            (user_id, blob, ext["dim"], ext["windows"], ext["duration_sec"], ext["quality_score"],
             SPEAKER_MODEL.name, created, now),
        )
    return {
        "ok": True,
        "enrolled": True,
        "dim": ext["dim"],
        "windows": ext["windows"],
        "duration_sec": ext["duration_sec"],
        "quality_score": ext["quality_score"],
        "updated_at": now,
        "message": "个人声纹注册成功，已与当前账号身份绑定",
    }


def load_user_voiceprint(user_id: str) -> tuple[np.ndarray | None, dict[str, Any] | None]:
    """从数据库加载某用户的 512 维声纹向量及元数据。"""
    if not user_id:
        return None, None
    with db_conn() as conn:
        row = conn.execute(
            "SELECT v.user_id, v.embedding, v.dim, v.windows, v.duration_sec, v.quality_score, "
            "v.model_name, v.created_at, v.updated_at, u.display_name, u.username, u.role "
            "FROM user_voiceprints v JOIN users u ON u.id=v.user_id WHERE v.user_id=?",
            (user_id,),
        ).fetchone()
    if not row or not row["embedding"]:
        return None, None
    vec = np.frombuffer(row["embedding"], dtype=np.float32).copy()
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-6:
        return None, None
    vec = vec / norm
    meta = {
        "user_id": row["user_id"],
        "display_name": row["display_name"],
        "username": row["username"],
        "role": row["role"],
        "dim": row["dim"],
        "windows": row["windows"],
        "duration_sec": row["duration_sec"],
        "quality_score": row["quality_score"],
        "model_name": row["model_name"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        # 生成 24 维可视化声纹指纹条（供 UI 展示唯一声纹波形）
        "fingerprint": [round(float(np.mean(np.abs(chunk))), 4) for chunk in np.array_split(vec, 24)],
    }
    return vec, meta


def delete_user_voiceprint(user_id: str) -> None:
    with db_conn() as conn:
        conn.execute("DELETE FROM user_voiceprints WHERE user_id=?", (user_id,))


def verify_against_user(user_id: str, audio: np.ndarray, threshold: float = 0.62) -> dict[str, Any]:
    """在声纹中心进行实时 1:1 身份核验测试。"""
    if _EXTRACTOR is None:
        return {"ok": False, "error": _LOAD_ERR or "声纹模型未就绪"}
    profile, meta = load_user_voiceprint(user_id)
    if profile is None or meta is None:
        return {"ok": False, "error": "当前账号尚未注册声纹，请先完成声纹录入"}
    if audio.size < int(SAMPLE_RATE * 1.2):
        return {"ok": False, "error": "测试语音过短，请至少说 2 秒"}
    v = _embed(audio)
    if v is None:
        return {"ok": False, "error": "未能提取测试语音声纹，请靠近麦克风重试"}
    sim = float(np.dot(profile, v))
    matched = sim >= threshold
    return {
        "ok": True,
        "matched": matched,
        "similarity": round(sim, 4),
        "percent": max(0, min(100, round(sim * 100, 1))),
        "threshold": threshold,
        "owner_name": meta["display_name"],
        "message": f"声纹核验通过：匹配「{meta['display_name']}」（相似度 {round(sim * 100, 1)}%）"
        if matched
        else f"声纹不匹配：与「{meta['display_name']}」相似度仅 {round(sim * 100, 1)}%",
    }


def list_class_voiceprints(class_id: str) -> list[dict[str, Any]]:
    """查询班级内所有已注册声纹的师生身份（用于课上多身份比对与展示）。"""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT v.user_id, v.embedding, u.display_name, u.role "
            "FROM user_voiceprints v JOIN users u ON u.id=v.user_id "
            "WHERE u.id=(SELECT teacher_id FROM classes WHERE id=?) "
            "OR u.id IN (SELECT student_id FROM class_members WHERE class_id=?)",
            (class_id, class_id),
        ).fetchall()
    out = []
    for r in rows:
        vec = np.frombuffer(r["embedding"], dtype=np.float32).copy()
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            out.append({
                "user_id": r["user_id"],
                "name": r["display_name"],
                "role": r["role"],
                "vec": vec / norm,
            })
    return out


class TeacherVoiceGuard:
    """课堂声纹守卫：自动绑定主讲教师持久身份声纹，并支持识别已注册声纹的班级成员。"""

    def __init__(self, teacher_id: str = "", class_id: str = "", base_threshold: float = 0.62) -> None:
        self.teacher_id = teacher_id
        self.class_id = class_id
        self.profile: np.ndarray | None = None
        self.owner_name: str = ""
        self.enrolled_bound: bool = False
        self._recent_sims: list[float] = []
        self.base_th = base_threshold
        self.threshold = base_threshold
        self._peer_profiles: list[dict[str, Any]] = []
        self.reload_from_db()

    def reload_from_db(self) -> bool:
        """从数据库加载主讲教师的身份声纹及班级内已注册成员声纹。"""
        if not self.teacher_id:
            return False
        vec, meta = load_user_voiceprint(self.teacher_id)
        if vec is not None and meta is not None:
            self.profile = vec
            self.owner_name = meta["display_name"]
            self.enrolled_bound = True
            self._recent_sims.clear()
            self.threshold = self.base_th
        else:
            self.profile = None
            self.owner_name = ""
            self.enrolled_bound = False
        if self.class_id:
            self._peer_profiles = [p for p in list_class_voiceprints(self.class_id) if p["user_id"] != self.teacher_id]
        return self.enrolled_bound

    def status_dict(self) -> dict[str, Any]:
        return {
            "ready": _EXTRACTOR is not None,
            "bound": self.enrolled_bound,
            "owner_name": self.owner_name,
            "peer_count": len(self._peer_profiles),
        }

    def enroll(self, audio: np.ndarray) -> dict[str, Any]:
        """兼容入口：若存在 teacher_id 则直接持久化写入个人身份声纹库。"""
        if self.teacher_id:
            res = save_user_voiceprint(self.teacher_id, audio)
            if res.get("ok"):
                self.reload_from_db()
            return res
        ext = extract_enrollment_vector(audio)
        if not ext.get("ok"):
            return ext
        self.profile = ext["vector"]
        self.enrolled_bound = True
        return {"ok": True, "windows": ext["windows"], "message": "声纹注册成功"}

    def verify(self, audio: np.ndarray) -> dict[str, Any] | None:
        """若老师已注册身份声纹，则实时核验每一段语音是否属于主讲老师（否则不误判）。"""
        if _EXTRACTOR is None or not self.enrolled_bound or self.profile is None:
            return None
        if audio.size < int(SAMPLE_RATE * 1.6):
            return None
        v = _embed(audio)
        if v is None:
            return None
        sim = float(np.dot(self.profile, v))
        if sim >= self.threshold + 0.04:
            self._recent_sims.append(sim)
            if len(self._recent_sims) > 48:
                self._recent_sims = self._recent_sims[-48:]
            if len(self._recent_sims) >= 12:
                mu = float(np.mean(self._recent_sims))
                sd = float(np.std(self._recent_sims))
                self.threshold = max(self.base_th - 0.08, min(self.base_th + 0.08, mu - 2.5 * sd))
        if sim >= self.threshold:
            return {"role": "teacher", "sim": round(sim, 3), "name": self.owner_name}
        # 若非主讲老师，进一步比对班级已注册声纹成员（精确识别是谁发言）
        best_peer: dict[str, Any] | None = None
        best_sim = 0.0
        for p in self._peer_profiles:
            ps = float(np.dot(p["vec"], v))
            if ps > best_sim:
                best_sim = ps
                best_peer = p
        if best_peer and best_sim >= 0.62:
            return {
                "role": "student" if best_peer["role"] == "student" else "other",
                "sim": round(best_sim, 3),
                "name": best_peer["name"],
                "label": f"声纹识别：{best_peer['name']}",
            }
        return {"role": "other", "sim": round(sim, 3), "label": "可能非主讲老师"}
