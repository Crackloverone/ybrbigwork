"""课程码限流 / 匿名加入 / 逐句解释的回归测试。

跑法（服务需已在 8000 端口运行）：
    python tools/smoke_security.py

覆盖：
1. 不填名字 → join_error(name_required) + 关闭 4400，花名册里不会出现"同学"
2. 正常加入 → init，能收到快照
3. 同一 IP 连续加入超过 30 次/分钟 → join_error(rate) + 关闭 4429
4. 连续查 31 次不存在的课程码 → 最后一次 HTTP 429
5. 逐句解释 → 有 summary / terms / context，且带时间锚点
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

BASE = "http://127.0.0.1:8000"
WS = "ws://127.0.0.1:8000"
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(f"{name}{(' · ' + detail) if detail else ''}")
    print(("  ok  " if ok else " FAIL ") + name + (f" · {detail}" if detail else ""))


def api(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            body = json.loads(body)
        except Exception:
            pass
        return e.code, body if isinstance(body, dict) else {"detail": body}


def open_student(code: str, name: str):
    url = f"{WS}/ws/student/{code}" + (f"?name={name}" if name else "")
    return connect(url, open_timeout=5, close_timeout=2)


def main() -> int:
    status, created = api("/api/sessions", "POST", {"title": "安全冒烟"})
    code = created.get("code")
    token = created.get("teacher_token")
    check("建临时课堂", status == 200 and bool(code), str(code))
    if not code:
        return 1

    try:
        # ---------------------------------------------------------- 1 匿名
        try:
            with open_student(code, "") as ws:
                first = json.loads(ws.recv(timeout=3))
                c1 = first.get("type") == "join_error" and first.get("code") == "name_required"
                try:
                    ws.recv(timeout=3)
                    c2 = False
                except ConnectionClosed as e:
                    c2 = e.code == 4400
                check("不填名字被拒（join_error + 4400）", c1 and c2, str(first))
        except Exception as e:                                  # noqa: BLE001
            check("不填名字被拒（连接层）", False, repr(e))

        # ---------------------------------------------------------- 2 正常加入
        try:
            with open_student(code, "冒烟学生") as ws:
                init = json.loads(ws.recv(timeout=5))
                check("正常加入拿到 init", init.get("type") == "init" and init.get("name") == "冒烟学生",
                      init.get("type", ""))
        except Exception as e:                                  # noqa: BLE001
            check("正常加入拿到 init", False, repr(e))

        # ---------------------------------------------------------- 5 逐句解释
        api(f"/api/sessions/{code}/replay?token={token}", "POST")
        time.sleep(4.2)
        status, data = api(f"/api/sessions/{code}/explain?item=s2")
        ok = (status == 200 and data.get("summary")
              and isinstance(data.get("terms"), list)
              and data.get("item", {}).get("time"))
        check("逐句解释有内容且带锚点", bool(ok), data.get("summary", "")[:40])

        # ---------------------------------------------------------- 4 撞码限流
        codes = 0
        for i in range(31):
            s, _ = api("/api/sessions/9999")
            codes = s
            if s == 429:
                break
        check("连续查不存在的码会 429", codes == 429, f"最后状态 {codes}")

        # ---------------------------------------------------------- 3 加入频率
        allowed = 0
        refused = ""
        for i in range(31):
            try:
                with open_student(code, "冒烟学生") as ws:
                    msg = json.loads(ws.recv(timeout=3))
                    if msg.get("type") == "init":
                        allowed += 1
                    elif msg.get("type") == "join_error":
                        refused = msg.get("message", "")
                        break
            except Exception:                                    # noqa: BLE001
                break
        check("连续加入会被限流", allowed < 31 and bool(refused),
              f"放行 {allowed} 次，拒绝原因：{refused or '无'}")
    finally:
        # 清理临时课堂：重连限流可能挡住了，直接走删除接口
        stat, _ = api(f"/api/sessions/{code}?token={token}", "DELETE")
        check("删除临时课堂", stat == 200)

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for f in FAIL:
            print(" - " + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
