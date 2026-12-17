#!/usr/bin/env python3
"""课堂听讲助手 · 桌面客户端。

双击即用：后台起本地服务 → 原生窗口直接打开界面 → 关掉窗口服务随之退出。
不依赖浏览器，也没有命令行黑框。

开发时直接跑：
    python desktop.py                 # 本地 127.0.0.1:8000
    python desktop.py --port 8021     # 指定端口
    python desktop.py --lan           # 局域网模式，学生可连（窗口里会提示本机地址）
    python desktop.py --no-window     # 只起服务不开窗（排查用）
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

APP_NAME = "课堂听讲助手"


def _root() -> Path:
    """程序根目录：开发态是 desktop.py 所在目录，打包后是 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = _root()
BACKEND = ROOT / "backend"

SPLASH_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>课堂听讲助手</title>
<style>
html,body{height:100%;margin:0}
body{display:grid;place-items:center;background:linear-gradient(160deg,#f5f7fc 0%,#eef1f9 100%);
     font-family:"Microsoft YaHei UI","Segoe UI",sans-serif;color:#17181c}
.box{text-align:center}
.dot{width:58px;height:58px;border-radius:17px;display:grid;place-items:center;margin:0 auto 18px;
     color:#fff;font-size:27px;font-weight:700;letter-spacing:0;
     background:linear-gradient(140deg,#5b6ef5,#7a4df0);box-shadow:0 12px 26px rgba(91,110,245,.32)}
h1{font-size:20px;margin:0 0 6px;font-weight:600;letter-spacing:.02em}
p{color:#8b8f9a;font-size:13px;margin:0}
.bar{width:220px;height:4px;border-radius:99px;background:#e4e8f0;margin:20px auto 0;overflow:hidden}
.bar i{display:block;width:38%;height:100%;border-radius:99px;background:#5b6ef5;animation:mv 1.1s ease-in-out infinite}
@keyframes mv{0%{transform:translateX(-110%)}100%{transform:translateX(280%)}}
</style></head><body><div class="box"><div class="dot">听</div><h1>课堂听讲助手</h1>
<p>正在加载识别模型，首次启动约 5–15 秒…</p><div class="bar"><i></i></div></div></body></html>"""


# --------------------------------------------------------------------------- 服务
def port_free(host: str, port: int) -> bool:
    probe = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((probe, port)) != 0


def health_ok(port: int, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            body = r.read().replace(b" ", b"")
            return r.status == 200 and b'"ok":true' in body
    except Exception:
        return False


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


class LocalServer(threading.Thread):
    """把 uvicorn 跑在后台线程里，窗口关掉时通过 should_exit 让它自己退出。"""

    def __init__(self, host: str, port: int) -> None:
        super().__init__(name="classroom-server", daemon=True)
        self.host = host
        self.port = port
        self.error: str = ""
        self.server = None

    def run(self) -> None:
        try:
            os.chdir(BACKEND)
            if str(BACKEND) not in sys.path:
                sys.path.insert(0, str(BACKEND))
            import uvicorn

            config = uvicorn.Config("app.main:app", host=self.host, port=self.port,
                                    log_level="warning", access_log=False, workers=1)
            self.server = uvicorn.Server(config)
            self.server.run()
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"

    def stop(self, wait: float = 6.0) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.is_alive():
            self.join(timeout=wait)


def prepare_env() -> None:
    os.environ.pop("PYTHONHOME", None)
    os.environ.setdefault("CLASSROOM_MODELS_DIR", str(ROOT / "models"))
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


# --------------------------------------------------------------------------- 图标
def build_icon():
    """程序化画一个圆角渐变「听」字图标，不依赖外部图片资源。"""
    from PyQt5.QtCore import QRectF, Qt
    from PyQt5.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPixmap

    def draw(size: int) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        grad = QLinearGradient(0, 0, size, size)
        grad.setColorAt(0.0, QColor("#5b6ef5"))
        grad.setColorAt(1.0, QColor("#7a4df0"))
        p.setBrush(grad)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
        p.setPen(QColor("#ffffff"))
        f = QFont("Microsoft YaHei UI")
        f.setBold(True)
        f.setPixelSize(int(size * 0.52))
        p.setFont(f)
        p.drawText(pm.rect(), Qt.AlignCenter, "听")
        p.end()
        return pm

    icon = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(draw(s))
    return icon


# --------------------------------------------------------------------------- 窗口
def run_window(port: int, host: str, url_path: str = "/login") -> int:
    # 两个实测必须的开关：
    #   --disable-gpu    部分显卡/远程桌面下 GPU 合成会出现整页空白，改软件渲染
    #   --no-sandbox     QtWebEngine 子进程沙箱在部分 Windows 账户下起不来，页面会一片白
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--disable-gpu" not in flags:
        flags = (flags + " --disable-gpu").strip()
    if "--no-sandbox" not in flags:
        flags = (flags + " --no-sandbox").strip()
    if "--autoplay-policy" not in flags:
        flags = (flags + " --autoplay-policy=no-user-gesture-required").strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags
    # 便携版解压在中文目录时，Qt 按相对路径找不到插件和 QtWebEngine 资源
    # （表现为弹 "no Qt platform plugin" / "Could not find QtWebEngineProcess.exe"），
    # 这里统一用 PyQt5 安装目录里的绝对路径兜底。
    import PyQt5
    _qt5 = Path(PyQt5.__file__).parent / "Qt5"
    _qt_plugins = _qt5 / "plugins"
    if _qt_plugins.is_dir():
        os.environ.setdefault("QT_PLUGIN_PATH", str(_qt_plugins))
        os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", str(_qt_plugins / "platforms"))
    if (_qt5 / "bin" / "QtWebEngineProcess.exe").is_file():
        os.environ.setdefault("QTWEBENGINEPROCESS_PATH",
                              str(_qt5 / "bin" / "QtWebEngineProcess.exe"))
        if (_qt5 / "resources").is_dir():
            os.environ.setdefault("QTWEBENGINE_RESOURCES_PATH", str(_qt5 / "resources"))
        _locales = _qt5 / "translations" / "qtwebengine_locales"
        if _locales.is_dir():
            os.environ.setdefault("QTWEBENGINE_LOCALES_PATH", str(_locales))
    from PyQt5.QtCore import QStandardPaths, QTimer, QUrl, Qt
    from PyQt5.QtGui import QDesktopServices
    from PyQt5.QtWebEngineWidgets import (QWebEnginePage, QWebEngineProfile,
                                          QWebEngineSettings, QWebEngineView)
    from PyQt5.QtWidgets import QApplication, QMainWindow

    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(build_icon())

    data_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation) or
                    (Path.home() / ".classroom_assistant"))
    storage = data_dir / "webengine"
    (storage / "storage").mkdir(parents=True, exist_ok=True)
    (storage / "cache").mkdir(parents=True, exist_ok=True)

    profile = QWebEngineProfile("ClassroomAssistant", app)
    profile.setPersistentStoragePath(str(storage / "storage"))
    profile.setCachePath(str(storage / "cache"))
    profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
    profile.setHttpCacheType(QWebEngineProfile.DiskHttpCache)

    class AppPage(QWebEnginePage):
        def __init__(self, prof, parent=None):
            super().__init__(prof, parent)
            self.featurePermissionRequested.connect(self._grant)

        def _grant(self, origin, feature):
            local = origin.host() in ("127.0.0.1", "localhost")
            if local and feature in (QWebEnginePage.MediaAudioCapture,
                                     QWebEnginePage.MediaVideoCapture):
                self.setFeaturePermission(origin, feature,
                                          QWebEnginePage.PermissionGrantedByUser)
            else:
                self.setFeaturePermission(origin, feature,
                                          QWebEnginePage.PermissionDeniedByUser)

        def createWindow(self, _type):
            # 外链用系统浏览器打开，不在客户端里再开窗
            return None

    class MainWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(APP_NAME)
            self.setWindowIcon(build_icon())
            self.resize(1440, 920)
            self.setMinimumSize(1024, 680)

            self.view = QWebEngineView(self)
            self.page = AppPage(profile, self.view)
            self.view.setPage(self.page)
            s = self.view.settings()
            s.setAttribute(QWebEngineSettings.JavascriptEnabled, True)
            s.setAttribute(QWebEngineSettings.LocalStorageEnabled, True)
            s.setAttribute(QWebEngineSettings.WebGLEnabled, True)
            s.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
            s.setAttribute(QWebEngineSettings.FullScreenSupportEnabled, True)
            self.setCentralWidget(self.view)
            self.view.loadFinished.connect(self._loaded)
            self.view.titleChanged.connect(self._title)
            self.page.fullScreenRequested.connect(self._fullscreen)

            profile.downloadRequested.connect(self._download)
            self._ready = False
            self._shown_url = ""
            self.bridge = None
            self._load_splash()

            # 轮询服务就绪：用定时器非阻塞地等 /api/health 返回 ok
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._poll)
            self._timer.start(350)

        def _load_splash(self):
            self.view.setHtml(SPLASH_HTML, QUrl("about:blank"))

        def _poll(self):
            if self._ready:
                self._timer.stop()
                return
            # 用短超时的同步探测：本地只读一个小 JSON，几乎不占时间
            ok = health_ok(port, timeout=0.4)
            if ok:
                self._ready = True
                self._timer.stop()
                self._shown_url = f"http://127.0.0.1:{port}{url_path}"
                self.view.load(QUrl(self._shown_url))

        def _loaded(self, ok: bool):
            if ok:
                return
            # 服务没起来或页面加载失败时的兜底提示
            if self._ready:
                self.view.setHtml(f"""<!doctype html><meta charset="utf-8">
                <body style="font-family:'Microsoft YaHei UI',sans-serif;padding:60px;color:#333">
                <h2>页面加载失败</h2><p>本地服务可能已经退出（端口 {port}）。</p>
                <p>请关掉这个窗口重新打开客户端。</p></body>""")

        def _title(self, title: str):
            base = title if title and title != APP_NAME else APP_NAME
            # 局域网模式：窗口标题带上本机地址，老师可以直接念给学生
            if host == "0.0.0.0":
                ips = local_ips()
                if ips:
                    self.setWindowTitle(f"{base} · 局域网 http://{ips[0]}:{port}")
                    return
            self.setWindowTitle(base)

        def _fullscreen(self, request):
            request.accept()
            if request.toggleOn():
                self.showFullScreen()
            else:
                self.showNormal()

        def _download(self, item):
            from PyQt5.QtWidgets import QMessageBox

            suggested = Path(item.path()).name if item.path() else "下载文件"
            target_dir = Path.home() / "Downloads"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / suggested
            n = 1
            while target.exists():
                target = target_dir / f"{Path(suggested).stem} ({n}){Path(suggested).suffix}"
                n += 1
            item.setPath(str(target))
            item.accept()
            item.finished.connect(
                lambda: self.statusBar().showMessage(f"已保存到 {target}", 8000))

        def closeEvent(self, event):
            self._timer.stop()
            super().closeEvent(event)

    win = MainWindow()
    win.show()
    code = app.exec_()
    return int(code)


# --------------------------------------------------------------------------- 入口
def _qt_dir() -> str:
    """PyQt5 在磁盘上的安装目录（没装或导入失败返回空串）。"""
    try:
        import PyQt5
    except Exception:  # noqa: BLE001
        return ""
    return str(Path(PyQt5.__file__).parent)


def _ascii_path_problem() -> str:
    """QtWebEngine 在 Qt5 下读不了中文路径里的资源和子进程。

    便携版把 PyQt5 放在程序目录里，如果解压路径含中文，窗口会打不开或白屏，
    这里提前识别出来，直接给用户一句能看懂的话。
    """
    qdir = _qt_dir()
    if not qdir:
        return ""
    try:
        qdir.encode("ascii")
    except UnicodeEncodeError:
        return qdir
    return ""


def _warn_box(title: str, text: str) -> None:
    """不依赖 Qt 的原生提示框（Qt 还没初始化时也能弹）。"""
    print(f"[错误] {text}", flush=True)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="课堂听讲助手桌面客户端")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址，局域网用 0.0.0.0")
    ap.add_argument("--lan", action="store_true", help="等同 --host 0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--path", default="/login", help="启动后打开的页面路径")
    ap.add_argument("--no-window", action="store_true", help="只起服务不开窗（排查用）")
    args = ap.parse_args()
    if args.lan:
        args.host = "0.0.0.0"

    prepare_env()
    if not (BACKEND / "app" / "main.py").exists():
        msg = "找不到 backend/app/main.py，程序文件不完整。"
        print("[错误]", msg)
        return 1
    if not args.no_window:
        bad = _ascii_path_problem()
        if bad:
            _warn_box(APP_NAME,
                      "当前程序放在了含中文（或特殊字符）的目录里：\n"
                      f"{bad}\n\n"
                      "桌面窗口用的内嵌浏览器内核不支持中文路径，会打不开或白屏。\n"
                      "请把整个文件夹移动到全英文路径（例如 D:\\ClassroomAssistant）后，\n"
                      "再双击「启动.bat」。\n\n"
                      "（或者改用「启动-浏览器版.bat」，走系统浏览器，不受这个限制。）")
            return 2

    # 选端口：默认 8000；被别的程序占用就往后顺延；被我们自己的服务占着就直接连
    port = args.port
    reuse = False
    if not port_free(args.host, port):
        if health_ok(port):
            reuse = True      # 已经有一个实例在跑，直接开窗口连上去
        else:
            for cand in range(args.port + 1, args.port + 20):
                if port_free(args.host, cand):
                    port = cand
                    break
            else:
                print(f"[错误] {args.port}–{args.port + 19} 端口都被占用，无法启动。")
                return 1

    server = None
    if not reuse:
        server = LocalServer(args.host, port)
        server.start()

    if args.no_window:
        deadline = time.time() + 120
        while time.time() < deadline:
            if health_ok(port):
                print(f"服务已就绪：http://127.0.0.1:{port}{args.path}")
                break
            time.sleep(0.5)
        if server:
            server.join()          # 等 Ctrl+C
        return 0

    if args.host == "0.0.0.0":
        ips = local_ips()
        if ips:
            print(f"局域网访问：http://{ips[0]}:{port}/login")

    try:
        code = run_window(port, args.host, args.path)
    finally:
        if server is not None:
            server.stop()
        if server is not None and server.error:
            print("[服务异常]", server.error)
    return code


if __name__ == "__main__":
    sys.exit(main())