#!/usr/bin/env python3
"""ClassFlow AI · 课堂听讲助手 2.0 现代轻量桌面壳（pywebview / Windows Edge WebView2）。

彻底替代旧版 PyQt5 QtWebEngine (Chromium 83)：
- 基于系统原生 Edge WebView2（现代 Chromium 130+），完整支持现代 CSS/JS/WebAudio/ECharts/Markmap；
- 无中文路径崩溃问题，内存与体积显著下降；
- 自动在独立子进程启动 FastAPI 服务，关窗自动清理进程；
- 同时支持 `--lan` 局域网模式（学生手机/电脑浏览器直连）与 `--browser` 纯浏览器模式。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "ClassFlow AI · 课堂听讲助手 2.0"
ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"


def port_free(host: str, port: int) -> bool:
    probe = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((probe, port)) != 0


def health_ok(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            return r.status == 200 and b'"ok":true' in r.read().replace(b" ", b"")
    except Exception:
        return False


def local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def prepare_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if not env.get("CLASSROOM_MODELS_DIR"):
        for cand in (ROOT / "models", ROOT.parent / "models"):
            if cand.is_dir():
                env["CLASSROOM_MODELS_DIR"] = str(cand)
                break
    return env


class BackendProcess:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.proc: subprocess.Popen | None = None
        self.log_path = Path(tempfile.gettempdir()) / f"classflow_v2_{port}.log"
        self._fh = None

    def start(self) -> None:
        cmd = [
            sys.executable, "-u", "-m", "uvicorn", "app.main:app",
            "--host", self.host, "--port", str(self.port),
            "--log-level", "warning",
        ]
        flags = 0x08000000 if os.name == "nt" else 0
        self._fh = open(self.log_path, "wb")
        self.proc = subprocess.Popen(
            cmd, cwd=str(BACKEND), env=prepare_env(),
            stdin=subprocess.DEVNULL, stdout=self._fh, stderr=subprocess.STDOUT,
            creationflags=flags,
        )

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        if self._fh:
            try:
                self._fh.close()
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--lan", action="store_true", help="开放局域网访问，供学生手机/电脑连入")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--browser", action="store_true", help="使用系统默认浏览器打开")
    ap.add_argument("--no-window", action="store_true", help="仅启动后端服务")
    args = ap.parse_args()
    if args.lan:
        args.host = "0.0.0.0"

    port = args.port
    reuse = False
    if not port_free(args.host, port):
        if health_ok(port):
            reuse = True
        else:
            for cand in range(args.port + 1, args.port + 20):
                if port_free(args.host, cand):
                    port = cand
                    break

    server = None
    if not reuse:
        server = BackendProcess(args.host, port)
        server.start()
        print(f"[启动] 正在加载本地语音识别与语义模型（端口 {port}）…", flush=True)
        deadline = time.time() + 90
        while time.time() < deadline:
            if health_ok(port, timeout=0.6):
                break
            time.sleep(0.4)
        else:
            print(f"[错误] 后端服务启动超时，请查看日志：{server.log_path}")
            server.stop()
            return 1

    url = f"http://127.0.0.1:{port}/login"
    title = APP_NAME
    if args.host == "0.0.0.0":
        ip = local_ip()
        print(f"[局域网] 学生端可访问：http://{ip}:{port}/login", flush=True)
        title = f"{APP_NAME} · 局域网 http://{ip}:{port}"
    print(f"[就绪] 访问地址：{url}", flush=True)

    try:
        if args.no_window:
            while True:
                time.sleep(1)
        elif args.browser:
            webbrowser.open(url)
            print("[运行中] 已在系统浏览器打开，按 Ctrl+C 退出服务。")
            while True:
                time.sleep(1)
        else:
            try:
                import webview

                webview.create_window(title, url=url, width=1400, height=900, min_size=(1024, 680))
                webview.start(gui="edgechromium" if os.name == "nt" else None)
            except Exception as exc:
                print(f"[提示] 桌面窗口启动回退到系统浏览器：{exc}")
                webbrowser.open(url)
                while True:
                    time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
