"""统一 LLM 网关：本机 Ollama 优先 ↔ OpenAI 兼容远程 API 无缝回退。

特性：
- 支持 auto（本地优先，失败回退 API）/ ollama（仅本地）/ api（仅远程）三种模式；
- API Key 仅落盘本机 data/llm_config.json，接口绝不回传明文；
- 统一提供 JSON 结构化输出与文本对话接口，带线程锁防止本地小模型与 ASR 争抢 CPU。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from ..config import LLM_CONFIG_PATH, OLLAMA_MODEL, OLLAMA_THREADS, OLLAMA_TIMEOUT, OLLAMA_URL

_OLLAMA_LOCK = threading.RLock()
_VALID_MODES = ("auto", "ollama", "api")


@dataclass
class LLMReply:
    text: str
    engine: str
    latency_ms: int


def _default_config() -> dict[str, Any]:
    return {
        "mode": os.environ.get("CLASSROOM_LLM_MODE", "auto").strip().lower(),
        "ollama_url": OLLAMA_URL,
        "ollama_model": OLLAMA_MODEL,
        "base_url": os.environ.get("CLASSROOM_API_BASE", "").strip(),
        "model": os.environ.get("CLASSROOM_API_MODEL", "").strip(),
        "api_key": os.environ.get("CLASSROOM_API_KEY", "").strip(),
        "timeout": float(os.environ.get("CLASSROOM_API_TIMEOUT", "30")),
        "updated_at": 0.0,
    }


def _clean_config(raw: dict[str, Any]) -> dict[str, Any]:
    cfg = _default_config()
    cfg.update({k: v for k, v in (raw or {}).items() if v is not None})
    mode = str(cfg.get("mode") or "auto").strip().lower()
    cfg["mode"] = mode if mode in _VALID_MODES else "auto"
    cfg["ollama_url"] = str(cfg.get("ollama_url") or OLLAMA_URL).strip().rstrip("/")
    cfg["ollama_model"] = str(cfg.get("ollama_model") or OLLAMA_MODEL).strip()
    cfg["base_url"] = str(cfg.get("base_url") or "").strip().rstrip("/")
    cfg["model"] = str(cfg.get("model") or "").strip()
    cfg["api_key"] = str(cfg.get("api_key") or "").strip()
    try:
        cfg["timeout"] = max(5.0, min(120.0, float(cfg.get("timeout") or 30)))
    except (TypeError, ValueError):
        cfg["timeout"] = 30.0
    return cfg


def load_config() -> dict[str, Any]:
    if LLM_CONFIG_PATH.exists():
        try:
            data = json.loads(LLM_CONFIG_PATH.read_text("utf-8"))
            if isinstance(data, dict):
                return _clean_config(data)
        except Exception:
            pass
    return _default_config()


def save_config(payload: dict[str, Any]) -> dict[str, Any]:
    cur = load_config()
    for k in ("mode", "ollama_url", "ollama_model", "base_url", "model", "timeout"):
        if k in payload and payload[k] is not None:
            cur[k] = payload[k]
    if str(payload.get("api_key") or "").strip():
        cur["api_key"] = str(payload["api_key"]).strip()
    elif payload.get("clear_key"):
        cur["api_key"] = ""
    cur["updated_at"] = time.time()
    cleaned = _clean_config(cur)
    LLM_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LLM_CONFIG_PATH.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_config()


def _ollama_reachable(url: str, timeout: float = 1.2) -> tuple[bool, list[str]]:
    try:
        req = urllib.request.Request(f"{url.rstrip('/')}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name", "") for m in (data.get("models") or []) if m.get("name")]
            return True, models
    except Exception:
        return False, []


def public_config(probe_ollama: bool = False) -> dict[str, Any]:
    cfg = load_config()
    api_ready = bool(cfg["base_url"] and cfg["model"] and cfg["api_key"])
    ollama_ok, ollama_models = _ollama_reachable(cfg["ollama_url"]) if probe_ollama else (True, [])
    return {
        "mode": cfg["mode"],
        "ollama_url": cfg["ollama_url"],
        "ollama_model": cfg["ollama_model"],
        "ollama_reachable": ollama_ok,
        "ollama_models": ollama_models[:12],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "key_set": bool(cfg["api_key"]),
        "api_ready": api_ready,
        "timeout": cfg["timeout"],
        "updated_at": cfg["updated_at"],
    }


def _endpoint(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    if b.endswith("/v1") or "/compatible-mode/v1" in b:
        return b + "/chat/completions"
    return b + "/v1/chat/completions"


def _call_ollama(cfg: dict[str, Any], prompt: str, system: str, json_mode: bool,
                 max_tokens: int, temperature: float) -> LLMReply | None:
    if cfg["mode"] == "api":
        return None
    body: dict[str, Any] = {
        "model": cfg["ollama_model"],
        "system": system,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "top_p": 0.9,
            "num_predict": max_tokens,
            "num_thread": OLLAMA_THREADS,
        },
    }
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(
        f"{cfg['ollama_url']}/api/generate",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with _OLLAMA_LOCK:
            with urllib.request.urlopen(req, timeout=max(OLLAMA_TIMEOUT, cfg["timeout"], 65.0)) as r:
                payload = json.loads(r.read().decode("utf-8"))
        text = str(payload.get("response") or "").strip()
        if not text:
            return None
        return LLMReply(text=text, engine=f"ollama:{cfg['ollama_model']}",
                        latency_ms=int((time.perf_counter() - t0) * 1000))
    except Exception:
        return None


def _call_api(cfg: dict[str, Any], prompt: str, system: str, json_mode: bool,
              max_tokens: int, temperature: float) -> LLMReply | None:
    if cfg["mode"] == "ollama":
        return None
    if not (cfg["base_url"] and cfg["model"] and cfg["api_key"]):
        return None
    body: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(
        _endpoint(cfg["base_url"]),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=cfg["timeout"]) as r:
            payload = json.loads(r.read().decode("utf-8"))
        choices = payload.get("choices") or []
        text = str(((choices[0] if choices else {}).get("message") or {}).get("content") or "").strip()
        if not text:
            return None
        return LLMReply(text=text, engine=f"api:{cfg['model']}",
                        latency_ms=int((time.perf_counter() - t0) * 1000))
    except Exception:
        return None


def chat(prompt: str, system: str = "你是严谨的课堂助教。", json_mode: bool = False,
         max_tokens: int = 800, temperature: float = 0.2) -> LLMReply | None:
    cfg = load_config()
    if cfg["mode"] == "api":
        return _call_api(cfg, prompt, system, json_mode, max_tokens, temperature)
    if cfg["mode"] == "ollama":
        return _call_ollama(cfg, prompt, system, json_mode, max_tokens, temperature)
    # auto：优先本机 Ollama，连不上或失败无缝切到远程 API
    reply = _call_ollama(cfg, prompt, system, json_mode, max_tokens, temperature)
    if reply:
        return reply
    return _call_api(cfg, prompt, system, json_mode, max_tokens, temperature)


def extract_json(raw: str) -> dict[str, Any] | None:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?", "", raw).strip()
    raw = re.sub(r"```$", "", raw).strip()
    try:
        data = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def chat_json(prompt: str, system: str = "你是严谨的课堂助手，只输出合法 JSON。",
              max_tokens: int = 900, temperature: float = 0.2) -> tuple[dict[str, Any], str] | None:
    reply = chat(prompt, system=system, json_mode=True, max_tokens=max_tokens, temperature=temperature)
    if not reply:
        return None
    data = extract_json(reply.text)
    if not data:
        return None
    return data, reply.engine


def test_connection(override: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = load_config()
    if override:
        for k in ("mode", "ollama_url", "ollama_model", "base_url", "model", "timeout"):
            if k in override and override[k] is not None:
                cfg[k] = override[k]
        if str(override.get("api_key") or "").strip():
            cfg["api_key"] = str(override["api_key"]).strip()
    cfg = _clean_config(cfg)
    if cfg["mode"] == "ollama":
        ok, models = _ollama_reachable(cfg["ollama_url"], timeout=3.0)
        return {
            "ok": ok,
            "engine": f"ollama:{cfg['ollama_model']}",
            "models": models[:12],
            "error": "" if ok else f"无法连接本机 Ollama ({cfg['ollama_url']})",
        }
    if cfg["mode"] == "api" or (cfg["base_url"] and cfg["model"] and cfg["api_key"]):
        reply = _call_api(cfg, "回复 OK 两个字母即可。", "测试连接", False, 16, 0.0)
        if reply:
            return {"ok": True, "engine": reply.engine, "latency_ms": reply.latency_ms, "error": ""}
        return {"ok": False, "engine": f"api:{cfg['model']}", "error": "远程 API 调用失败，请检查地址、模型名与 Key"}
    ok, models = _ollama_reachable(cfg["ollama_url"], timeout=3.0)
    return {
        "ok": ok,
        "engine": f"ollama:{cfg['ollama_model']}",
        "models": models[:12],
        "error": "" if ok else "本地 Ollama 未运行，且尚未配置远程 API",
    }
