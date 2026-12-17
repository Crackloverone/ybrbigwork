#!/usr/bin/env python3
"""打离线发行包：便携 Python + 依赖 + 模型 + 前后端，解压即用。

用法（在项目根目录）：
    python 课堂字幕系统\\tools\\build_release.py            # 重新组装并打 zip
    python 课堂字幕系统\\tools\\build_release.py --no-zip   # 只组装，先自测
    python 课堂字幕系统\\tools\\build_release.py --zip-only # 用已组装目录直接打 zip

产物：
    dist\\课堂听讲助手-离线版-Windows-x64-YYYYMMDD.zip
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent                       # 课堂字幕系统
REPO = PROJECT.parent                       # ybrbigwork
BUILD_ROOT = PROJECT / "build" / "release"
DIST = REPO / "dist"

PKG = "课堂听讲助手-离线版-Windows-x64"
STAGE = BUILD_ROOT / PKG
STAMP = time.strftime("%Y%m%d")

# 运行时只需要这些包；scipy / onnxruntime / torch 等都不进包（sherpa 自带 onnxruntime.dll）
SITE_PACKAGES = [
    "fastapi", "starlette", "pydantic", "pydantic_core", "uvicorn",
    "anyio", "sniffio", "h11", "click", "websockets", "idna",
    "numpy", "numpy.libs", "jieba", "pypinyin", "sherpa_onnx",
    "typing_inspection", "annotated_types", "annotated_doc",
    "exceptiongroup", "typing_extensions.py",
    "PyQt5",              # 桌面客户端外壳（含 QtWebEngine 内嵌浏览器与 Qt5 运行库，约 274 MB）
]
SITE_DIST_PREFIXES = [
    "fastapi-", "starlette-", "pydantic-", "pydantic_core-", "uvicorn-",
    "anyio-", "sniffio-", "h11-", "click-", "websockets-", "idna-",
    "numpy-", "jieba-", "pypinyin-", "sherpa_onnx-", "typing_inspection-",
    "annotated_types-", "annotated_doc-", "typing_extensions-", "exceptiongroup-",
    "pyqt5-", "pyqt5_qt5-", "pyqt5_sip-", "pyqtwebengine-", "pyqtwebengine_qt5-",
]

IGNORE_PARTS = {"__pycache__", ".pytest_cache", ".git"}
IGNORE_SUFFIX = {".pyc", ".pyo", ".log"}


def log(msg: str) -> None:
    print(msg, flush=True)


def copytree(src: Path, dst: Path, ignore_data: bool = False) -> None:
    def ignore(dirname: str, names: list[str]) -> set[str]:
        skipped = {n for n in names if n in IGNORE_PARTS or Path(n).suffix in IGNORE_SUFFIX}
        if ignore_data and Path(dirname).name == "data":
            # 发行包只带演示课稿；测试库、截图、日志、真实课堂库一律不进包
            skipped |= {n for n in names if n not in {"demo_lecture.json", ".gitkeep"}}
        return skipped

    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def find_installed_site() -> Path:
    """找到当前 Python 的 site-packages（必须和构建解释器同版本）。

    有些 Windows 安装器的 site.getsitepackages()[0] 会返回 prefix 本身，
    这里按实际目录再校正一次。
    """
    candidates = [Path(sys.prefix) / "Lib" / "site-packages",
                  Path(sys.prefix) / "lib" / "site-packages"]
    for p in candidates:
        if (p / "fastapi").exists():
            return p
    out = subprocess.check_output(
        [sys.executable, "-c", "import site; print(site.getsitepackages()[-1])"],
        text=True,
    ).strip()
    return Path(out)


def copy_runtime(stage: Path) -> Path:
    base = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 10):
        raise SystemExit(f"构建解释器必须是 Python 3.10，当前 {sys.version.split()[0]}")
    if not (base / "python.exe").exists():
        raise SystemExit(f"找不到 Python 安装目录: {base}")

    runtime = stage / "runtime" / "python"
    runtime.mkdir(parents=True, exist_ok=True)

    for name in ("python.exe", "pythonw.exe", "python3.dll", "python310.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        src = base / name
        if src.exists():
            shutil.copy2(src, runtime / name)

    # 标准库（去掉 test / tkinter / 第三方包）
    def ignore_lib(dirname: str, names: list[str]) -> set[str]:
        drop = set()
        for n in names:
            if n in {"site-packages", "test", "tkinter", "turtledemo", "idlelib", "ensurepip"}:
                drop.add(n)
            elif n == "__pycache__" or Path(n).suffix in {".pyc", ".pyo"}:
                drop.add(n)
        return drop

    shutil.copytree(base / "Lib", runtime / "Lib", ignore=ignore_lib)
    shutil.copytree(base / "DLLs", runtime / "DLLs", ignore=ignore_lib)

    # 精简 site-packages
    src_sp = find_installed_site()
    dst_sp = runtime / "Lib" / "site-packages"
    dst_sp.mkdir(parents=True, exist_ok=True)
    for name in SITE_PACKAGES:
        src = src_sp / name
        if not src.exists():
            raise SystemExit(f"缺少依赖：{src}，请先在构建机 pip install -r requirements.txt")
        if src.is_dir():
            copytree(src, dst_sp / name)
        else:
            shutil.copy2(src, dst_sp / name)
    for item in src_sp.iterdir():
        low = item.name.lower()
        if item.is_dir() and any(low.startswith(p) for p in SITE_DIST_PREFIXES):
            copytree(item, dst_sp / item.name)
    return runtime


def stage_package() -> Path:
    log(f"[1/5] 清理并组装到 {STAGE}")
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)

    log("[2/5] 复制程序与文档")
    copytree(PROJECT / "backend", STAGE / "backend", ignore_data=True)
    data_dir = STAGE / "backend" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / ".gitkeep").write_text("", encoding="utf-8")
    # 只带演示课稿，不带任何真实课堂库
    demo = PROJECT / "backend" / "data" / "demo_lecture.json"
    if demo.exists():
        shutil.copy2(demo, data_dir / "demo_lecture.json")

    copytree(PROJECT / "web", STAGE / "web")
    copytree(PROJECT / "docs", STAGE / "docs")
    shutil.copy2(PROJECT / "README.md", STAGE / "README.md")
    # 桌面客户端入口：双击 启动.bat 后由它起服务 + 开原生窗口
    shutil.copy2(PROJECT / "desktop.py", STAGE / "desktop.py")

    log("[3/5] 复制模型（约 208 MB）")
    copytree(REPO / "models", STAGE / "models")

    log("[4/5] 组装便携 Python 3.10")
    copy_runtime(STAGE)

    for name in ("launcher.py", "启动.bat", "启动-局域网.bat", "启动-8010.bat",
                 "启动-浏览器版.bat", "使用说明.txt"):
        shutil.copy2(PROJECT / "packaging" / name, STAGE / name)

    # bat 用 CRLF，避免 cmd 解析异常
    for bat in STAGE.glob("*.bat"):
        text = bat.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
        bat.write_bytes(text.encode("utf-8"))

    total = sum(f.stat().st_size for f in STAGE.rglob("*") if f.is_file())
    readme = (PROJECT / "packaging" / "使用说明.txt").read_text(encoding="utf-8")
    readme = readme.replace("__BUILD_DATE__", time.strftime("%Y-%m-%d"))
    # zip 的 deflate 比约 0.59（模型和 dll 已压过，实际以产物为准）
    readme = readme.replace("__ZIP_MB__", f"{total / 1024 / 1024 * 0.59:.0f}")
    readme = readme.replace("__UNPACKED_MB__", f"{total / 1024 / 1024:.0f}")
    (STAGE / "使用说明.txt").write_text(readme, encoding="utf-8-sig")

    (STAGE / "VERSION.txt").write_text(
        f"{PKG}\n构建日期：{time.strftime('%Y-%m-%d %H:%M')}\n"
        f"Python：{sys.version.split()[0]} (64-bit)\n"
        f"模型：paraformer-zh-small / bge-small-zh / 3dspeaker / silero-vad\n",
        encoding="utf-8",
    )
    log(f"     组装完成：{total/1024/1024:.0f} MB")
    return STAGE


def verify_runtime(stage: Path) -> None:
    runtime = stage / "runtime" / "python" / "python.exe"
    log("[自检] 便携运行时导入依赖…")
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["PYTHONPATH"] = ""
    code = (
        "import sys, sqlite3, numpy, jieba, pypinyin, fastapi, uvicorn, starlette, "
        "websockets, sherpa_onnx; "
        "from PyQt5 import QtCore, QtWidgets, QtWebEngineWidgets; "
        "print('prefix=', sys.prefix); print('imports ok')"
    )
    r = subprocess.run([str(runtime), "-c", code], cwd=str(stage), env=env,
                       capture_output=True, text=True, timeout=180)
    print(r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr)
        raise SystemExit("运行时自检失败：依赖没拷全")
    if str(stage) not in r.stdout:
        raise SystemExit(f"运行时不是便携模式，prefix 不对：{r.stdout}")
    web_engine = (stage / "runtime" / "python" / "Lib" / "site-packages" / "PyQt5"
                  / "Qt5" / "bin" / "QtWebEngineProcess.exe")
    if not web_engine.exists():
        raise SystemExit("桌面客户端缺少 QtWebEngineProcess.exe，PyQt5 没拷全")
    log("     便携运行时 OK")


def make_zip(stage: Path) -> Path:
    DIST.mkdir(parents=True, exist_ok=True)
    out = DIST / f"{PKG}-{STAMP}.zip"
    if out.exists():
        out.unlink()
    log(f"[5/5] 压缩到 {out.name}（约 1–5 分钟）")
    files = sorted(f for f in stage.rglob("*") if f.is_file())
    total = sum(f.stat().st_size for f in files)
    done = 0
    last = 0.0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in files:
            arc = f"{PKG}/{f.relative_to(stage).as_posix()}"
            z.write(f, arc)
            done += f.stat().st_size
            pct = done * 100 / total
            if pct - last >= 10:
                last = pct
                log(f"     {pct:3.0f}%  {done/1024/1024:5.0f}/{total/1024/1024:.0f} MB")
    size = out.stat().st_size / 1024 / 1024
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    log(f"完成：{out}")
    log(f"大小：{size:.0f} MB")
    log(f"SHA256：{sha}")
    (out.with_suffix(".sha256")).write_text(f"{sha}  {out.name}\n", encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--zip-only", action="store_true")
    ap.add_argument("--skip-check", action="store_true")
    args = ap.parse_args()

    if args.zip_only:
        if not STAGE.exists():
            raise SystemExit("还没有组装目录，先跑一次不带 --zip-only 的构建")
        make_zip(STAGE)
        return

    stage_package()
    if not args.skip_check:
        verify_runtime(STAGE)
    if not args.no_zip:
        make_zip(STAGE)


if __name__ == "__main__":
    main()
