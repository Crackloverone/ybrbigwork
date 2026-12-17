"""全局强类型配置：路径、模型、语音管线与安全参数。"""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
PROJECT_DIR = BACKEND_DIR.parent
REPO_DIR = PROJECT_DIR.parent
DATA_DIR = BACKEND_DIR / "data"
AUDIO_DIR = DATA_DIR / "audio"
FRONTEND_DIST = PROJECT_DIR / "frontend" / "dist"


def _resolve_models_dir() -> Path:
    env = os.environ.get("CLASSROOM_MODELS_DIR")
    if env:
        return Path(env)
    for cand in (PROJECT_DIR / "models", REPO_DIR / "models"):
        if cand.exists():
            return cand
    return REPO_DIR / "models"


MODELS_DIR = _resolve_models_dir()
DB_PATH = Path(os.environ.get("CLASSROOM_DB") or str(DATA_DIR / "classflow_v2.db"))
LLM_CONFIG_PATH = DATA_DIR / "llm_config.json"

# 16kHz 单声道标准音频规格
SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SIZE = SAMPLE_RATE * FRAME_MS // 1000  # 320 samples

# 语音端点与流式实时性参数
PREROLL_MS = 280
SILENCE_HANGOVER_MS = int(os.environ.get("CLASSROOM_HANGOVER_MS", "520"))
FAST_HANGOVER_MS = 380
MIN_SPEECH_MS = 280
MAX_SEGMENT_MS = 9000
STREAM_FIRST_MS = int(os.environ.get("CLASSROOM_STREAM_FIRST_MS", "80"))
STREAM_STEP_MS = int(os.environ.get("CLASSROOM_STREAM_STEP_MS", "120"))
STREAM_COMMIT_MIN = 4

# 模型路径
SILERO_VAD_MODEL = MODELS_DIR / "silero_vad.onnx"
SENSEVOICE_DIR = MODELS_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
PARAFORMER_OFFLINE_DIR = MODELS_DIR / "sherpa-onnx-paraformer-zh-small-2024-03-09"
BGE_ONNX_DIR = MODELS_DIR / "bge-small-zh-v1.5-onnx"
MACBERT_CSC_DIR = MODELS_DIR / "macbert4csc-onnx"
SPEAKER_MODEL = MODELS_DIR / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"

TWO_PASS_ENABLED = os.environ.get("CLASSROOM_TWO_PASS", "1").strip().lower() not in ("0", "false", "off")
CSC_ENABLED = os.environ.get("CLASSROOM_CSC", "1").strip().lower() not in ("0", "false", "off")
SPEAKER_ENABLED = os.environ.get("CLASSROOM_SPEAKER", "1").strip().lower() not in ("0", "false", "off")
AUDIO_RECORD_ENABLED = os.environ.get("CLASSROOM_AUDIO", "1").strip().lower() not in ("0", "false", "off")
AUDIO_MAX_MINUTES = int(os.environ.get("CLASSROOM_AUDIO_MAX_MIN", "120"))
AUDIO_KEEP_DAYS = int(os.environ.get("CLASSROOM_AUDIO_KEEP_DAYS", "14"))

# 本地 Ollama 默认配置
OLLAMA_URL = os.environ.get("CLASSROOM_OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("CLASSROOM_OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_TIMEOUT = float(os.environ.get("CLASSROOM_OLLAMA_TIMEOUT", "35"))
OLLAMA_THREADS = int(os.environ.get("CLASSROOM_OLLAMA_THREADS", "4"))

# 管理员初始化凭据
DEFAULT_ADMIN_USER = os.environ.get("CLASSROOM_ADMIN_USER", "admin")
DEFAULT_ADMIN_PASSWORD = os.environ.get("CLASSROOM_ADMIN_PASSWORD", "admin123")
TOKEN_TTL_SECONDS = 7 * 24 * 3600

# 隐私策略：命中个人敏感信息则不向学生端广播原文
PRIVACY_PATTERNS = [
    r"1[3-9]\d{9}",
    r"\d{17}[\dXx]",
    r"(\d{1,3}|[一二三四五六七八九十百零]{1,5})\s*分(?:的|以上|以下|左右|的同学)",
    r"(?:考|排|第)\s*(\d{1,3}|[一二三四五六七八九十]{1,3})\s*名",
]
PRIVACY_KEYWORDS = [
    "成绩", "分数", "排名", "挂科", "补考", "绩点", "不及格",
    "身份证", "手机号", "家庭住址", "贫困", "低保", "抑郁症", "退学", "留级",
]
