"""可选远程模型：本地没有 Ollama 模型时，接 OpenAI 兼容 API。

设计约束：
- 默认 `auto`：先试本机 Ollama，失败才走 API；本地有模型时不把课文发到外网。
- 只把「当前一句话」发出去，不发整节课、不发学生姓名、不发花名册。
- API Key 只存本机 `backend/data/llm_config.json`，不写进课堂快照，不回给浏览器。
- 只用标准库 urllib，不增加第三方依赖；API 不通就回退本地规则/原文，不挡字幕。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import DATA_DIR, OLLAMA_ENABLED, OLLAMA_MODEL, OLLAMA_URL

CONFIG_PATH = DATA_DIR / "llm_config.json"
_LOCK = threading.RLock()
_CONFIG_CACHE: dict[str, Any] | None = None
_CONFIG_MTIME = 0.0

_MODES = ("auto", "ollama", "api")
DEFAULT_MODE = os.environ.get("CLASSROOM_LLM_MODE", "auto")
DEFAULT_BASE = os.environ.get("CLASSROOM_API_BASE", "")
DEFAULT_KEY = os.environ.get("CLASSROOM_API_KEY", "")
DEFAULT_MODEL = os.environ.get("CLASSROOM_API_MODEL", "")
DEFAULT_TIMEOUT = float(os.environ.get("CLASSROOM_API_TIMEOUT", "30"))


@dataclass
class Reply:
    text: str
    provider: str


def _blank_config() -> dict[str, Any]:
    return {
        "mode": DEFAULT_MODE if DEFAULT_MODE in _MODES else "auto",
        "base_url": DEFAULT_BASE.strip(),
        "api_key": DEFAULT_KEY.strip(),
        "model": DEFAULT_MODEL.strip(),
        "timeout": DEFAULT_TIMEOUT,
        "updated_at": 0,
    }


def _clean(cfg: dict[str, Any]) -> dict[str, Any]:
    mode = str(cfg.get("mode") or "auto").strip().lower()
    if mode not in _MODES:
        mode = "auto"
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    try:
        timeout = float(cfg.get("timeout") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(5.0, min(120.0, timeout))
    return {
        "mode": mode,
        "base_url": base,
        "api_key": key,
        "model": model,
        "timeout": timeout,
        "updated_at": float(cfg.get("updated_at") or 0),
    }


def load_config() -> dict[str, Any]:
    """读配置；文件变了才重读，避免每条字幕都碰磁盘。"""
    global _CONFIG_CACHE, _CONFIG_MTIME
    with _LOCK:
        try:
            mtime = CONFIG_PATH.stat().st_mtime
        except OSError:
            return _clean(_blank_config())
        if _CONFIG_CACHE is not None and mtime == _CONFIG_MTIME:
            return dict(_CONFIG_CACHE)
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        merged = _blank_config()
        if isinstance(data, dict):
            merged.update(data)
        cfg = _clean(merged)
        _CONFIG_CACHE, _CONFIG_MTIME = cfg, mtime
        return dict(cfg)


def save_config(payload: dict[str, Any]) -> dict[str, Any]:
    """保存到本机 JSON；空 api_key 表示保留旧 Key，clear_key=true 才真清空。"""
    global _CONFIG_CACHE, _CONFIG_MTIME
    with _LOCK:
        old = load_config()
        mode = str(payload.get("mode") or old["mode"]).strip().lower()
        if mode not in _MODES:
            raise ValueError("运行模式只能是 auto / ollama / api")
        base = str(payload.get("base_url") if "base_url" in payload else old["base_url"]).strip().rstrip("/")
        if base and not (base.startswith("http://") or base.startswith("https://")):
            raise ValueError("API 地址必须以 http:// 或 https:// 开头")
        model = str(payload.get("model") if "model" in payload else old["model"]).strip()
        key = old["api_key"]
        if payload.get("clear_key"):
            key = ""
        elif "api_key" in payload and str(payload.get("api_key") or "").strip():
            key = str(payload["api_key"]).strip()
        if mode == "api" and not base:
            raise ValueError("选择 API 模式时必须填 API 地址")
        if mode == "api" and not model:
            raise ValueError("选择 API 模式时必须填模型名")
        timeout = payload.get("timeout", old["timeout"])
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = old["timeout"]
        cfg = _clean({
            "mode": mode, "base_url": base, "api_key": key,
            "model": model, "timeout": timeout, "updated_at": time.time(),
        })
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        _CONFIG_CACHE, _CONFIG_MTIME = cfg, CONFIG_PATH.stat().st_mtime
        return public_config(cfg)


def public_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    return {
        "mode": cfg["mode"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "key_set": bool(cfg["api_key"]),
        "api_ready": bool(cfg["base_url"] and cfg["model"] and cfg["mode"] in ("auto", "api")),
        "local_enabled": bool(OLLAMA_ENABLED and cfg["mode"] in ("auto", "ollama")),
        "local_model": OLLAMA_MODEL,
        "updated_at": cfg["updated_at"],
    }


def mode() -> str:
    return load_config()["mode"]


def local_allowed() -> bool:
    return bool(OLLAMA_ENABLED and mode() in ("auto", "ollama"))


def api_ready(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg["mode"] in ("auto", "api") and cfg["base_url"] and cfg["model"])


def _endpoint(base: str) -> str:
    base = base.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _candidates(base: str) -> list[str]:
    base = base.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return [base]
    out = [_endpoint(base)]
    # DeepSeek 等兼容端点直接在根上提供 /chat/completions；404 时再试一次
    if not base.endswith("/v1"):
        alt = base + "/chat/completions"
        if alt not in out:
            out.append(alt)
    return out


def chat(prompt: str, *, system: str = "", json_mode: bool = False,
         temperature: float = 0.1, max_tokens: int = 240,
         cfg: dict[str, Any] | None = None) -> Reply | None:
    """调用 OpenAI 兼容 Chat Completions；失败返回 None。"""
    cfg = cfg or load_config()
    if cfg["mode"] == "ollama" or not api_ready(cfg):
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    body = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None
    for url in _candidates(cfg["base_url"]):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with _LOCK:
                with urllib.request.urlopen(req, timeout=cfg["timeout"]) as r:
                    raw = r.read().decode("utf-8", "replace")
            payload = json.loads(raw)
            choices = payload.get("choices") or []
            if not choices:
                return None
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                content = "".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
            out = str(content or choices[0].get("text") or "").strip()
            if not out:
                return None
            return Reply(text=out, provider=f"api:{cfg['model']}")
        except urllib.error.HTTPError as e:
            last_error = e
            if e.code not in (404, 405):
                return None
            continue
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            last_error = e
            continue
    if last_error is not None:
        return None
    return None


def test_connection(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    if cfg["mode"] == "ollama":
        return {"ok": False, "error": "当前是本地 Ollama 模式，不需要测试 API"}
    if not cfg["base_url"] or not cfg["model"]:
        return {"ok": False, "error": "请先填 API 地址和模型名"}
    start = time.time()
    got = chat("只回复两个字：可用", system="你是连接测试助手。", max_tokens=16,
               temperature=0, cfg=cfg)
    if not got:
        return {"ok": False, "error": "连接失败：检查地址、Key、模型名或网络"}
    return {"ok": True, "provider": got.provider, "latency_ms": round((time.time() - start) * 1000),
            "sample": got.text[:40]}


def status() -> dict[str, Any]:
    cfg = load_config()
    public = public_config(cfg)
    public["local_url"] = OLLAMA_URL
    # 不探活，避免健康检查被外部 API 拖慢；页面设置里有「测试连接」
    public["provider"] = "api:" + cfg["model"] if public["api_ready"] else (
        "ollama:" + OLLAMA_MODEL if public["local_enabled"] else "off")
    return public
