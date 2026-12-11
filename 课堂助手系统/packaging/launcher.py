#!/usr/bin/env python3
"""离线版启动器：不联网、不装依赖，起服务后自动打开登录页。

用法：
    runtime\\python\\python.exe launcher.py                # 本机 127.0.0.1:8000
    runtime\\python\\python.exe launcher.py --lan          # 局域网 0.0.0.0:8000，学生可连
    runtime\\python\\python.exe launcher.py --port 8010    # 端口被占用时换一个
    runtime\\python\\python.exe launcher.py --no-browser   # 不开浏览器（自检用）
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"


def port_in_use(host: str, port: int) -> bool:
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((probe_host, port)) == 0


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.gethostbyname_ex(hostname)[2]:
            if info and not info.startswith("127.") and info not in ips:
                ips.append(info)
    except OSError:
        pass
    return ips


def open_when_ready(port: int, timeout: float = 90.0) -> None:
    """轮询 /api/health，服务真起来了再开页面，避免首屏 502。"""
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/api/health"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    webbrowser.open(f"http://127.0.0.1:{port}/login")
                    return
        except Exception:
            time.sleep(1.0)
    print("[提示] 服务启动超时，请手动打开 http://127.0.0.1:%d/teacher" % port)


def banner(host: str, port: int) -> None:
    line = "=" * 58
    print(line)
    print("  课堂听讲助手 · 离线版")
    print(line)
    print(f"  登录 / 工作台：http://127.0.0.1:{port}/login")
    print(f"  旧版教师端：  http://127.0.0.1:{port}/teacher （仅历史课堂）")
    print(f"  学生入口：    http://127.0.0.1:{port}/login （注册后从班级进入）")
    print("  首次启动管理员：admin / admin123，请登录后尽快改密。")
    if host in ("0.0.0.0", "::"):
        ips = local_ips()
        if ips:
            for ip in ips:
                print(f"  局域网访问：  http://{ip}:{port}/login")
        else:
            print("  未拿到局域网 IP，请在「设置-网络」里查看本机 IPv4 地址")
        print("  首次运行如弹出防火墙提示，请选「允许访问」。")
    print("  数据只存本机，关闭这个窗口即停止服务。")
    print(line)


def main() -> int:
    ap = argparse.ArgumentParser(description="课堂听讲助手离线启动器")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址，局域网用 0.0.0.0")
    ap.add_argument("--lan", action="store_true", help="等同 --host 0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    if args.lan:
        args.host = "0.0.0.0"

    # 便携运行时：清掉外部 PYTHONHOME，模型固定用包内目录
    os.environ.pop("PYTHONHOME", None)
    os.environ.setdefault("CLASSROOM_MODELS_DIR", str(ROOT / "models"))
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    if not (BACKEND / "app" / "main.py").exists():
        print("[错误] 包不完整：找不到 backend/app/main.py，请重新解压整个压缩包。")
        return 1
    if not (ROOT / "models").exists():
        print("[错误] 包不完整：找不到 models 目录，请重新解压整个压缩包。")
        return 1

    if port_in_use(args.host, args.port):
        print(f"[错误] 端口 {args.port} 已被占用。")
        print(f"       可能已经开着一个窗口；或改用：launcher.py --port {args.port + 1}")
        return 1

    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    banner(args.host, args.port)
    print("  正在加载识别模型，首次启动约 5–15 秒，请稍候…")

    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(args.port,), daemon=True).start()

    import uvicorn

    try:
        uvicorn.run("app.main:app", host=args.host, port=args.port,
                    log_level="info", access_log=False, workers=1)
    except KeyboardInterrupt:
        pass
    print("\n[已停止] 服务已关闭，可以关窗口了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
