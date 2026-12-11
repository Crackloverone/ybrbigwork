"""识别引擎加载：优先本地 sherpa-onnx，失败不影响系统启动（可走演练模式）。"""
from __future__ import annotations

from typing import Any

_ENGINE: Any = None
_ERROR: str = ""


def load_engine() -> tuple[Any, str]:
    global _ENGINE, _ERROR
    if _ENGINE is not None:
        return _ENGINE, ""
    try:
        from .sherpa_engine import SherpaEngine

        _ENGINE = SherpaEngine()
        _ERROR = ""
    except Exception as exc:  # 模型缺失、依赖缺失都不该让服务起不来
        _ENGINE = None
        _ERROR = f"{type(exc).__name__}: {exc}"
    return _ENGINE, _ERROR


def get_engine() -> Any:
    return _ENGINE


def engine_error() -> str:
    return _ERROR
