"""语音待办 / 点名签到回归测试（走真实 WebSocket，不依赖 Ollama 是否在线）。

跑法（服务已经启动，默认 8000）：
    python tools/smoke_classwork.py
    python tools/smoke_classwork.py --base http://127.0.0.1:8015

覆盖：
1. 语音候选只给老师，学生快照里没有 tasks
2. 老师发布作业 → 学生才收到 homework
3. 老师发布随堂测 → 学生收到 classwork
4. 语音点名 → 学生收到 rollcall，签到后老师端 checked_count +1
5. 忽略候选 → 学生不会收到作业
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

from websockets.sync.client import connect

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(f"{name}{(' · ' + detail) if detail else ''}")
    print(("  ok  " if ok else " FAIL ") + name + (f" · {detail}" if detail else ""))


def api(base: str, path: str, method: str = "GET", payload: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            body = json.loads(body)
        except Exception:                                  # noqa: BLE001
            pass
        return e.code, body


def recv_type(ws, wanted: str, timeout: float = 12.0) -> dict | None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            msg = json.loads(ws.recv(timeout=max(0.5, end - time.time())))
        except Exception:                                  # noqa: BLE001
            continue
        if msg.get("type") == wanted:
            return msg
    return None


def drain(ws, seconds: float = 1.0) -> list[dict]:
    out: list[dict] = []
    end = time.time() + seconds
    while time.time() < end:
        try:
            out.append(json.loads(ws.recv(timeout=max(0.3, end - time.time()))))
        except Exception:                                  # noqa: BLE001
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")

    status, created = api(base, "/api/sessions", "POST",
                          {"title": "语音待办冒烟", "material": "作业 随堂测 点名 张伟 李娜"})
    if status != 200 or not created.get("code"):
        print("建课失败", status, created)
        return 1
    code, token = created["code"], created["teacher_token"]
    teacher = student1 = student2 = None
    try:
        teacher = connect(f"{ws_base}/ws/teacher/{code}?token={token}", open_timeout=5)
        assert recv_type(teacher, "init", 8) is not None
        student1 = connect(f"{ws_base}/ws/student/{code}?name=%E5%BC%A0%E4%BC%9F", open_timeout=5)
        assert recv_type(student1, "init", 8) is not None
        student2 = connect(f"{ws_base}/ws/student/{code}?name=%E6%9D%8E%E5%A8%9C", open_timeout=5)
        assert recv_type(student2, "init", 8) is not None

        status, state = api(base, f"/api/sessions/{code}/state")
        check("学生快照不暴露 tasks", status == 200 and "tasks" not in state, str(state.keys()))

        # 1 作业候选
        teacher.send(json.dumps({"type": "compose_task",
                                 "text": "这节课的作业是课后习题第三页第一题，下周一交"}))
        cand = recv_type(teacher, "task_candidate", 12)
        check("语音作业生成候选", bool(cand and cand["task"].get("kind") == "homework"),
              str(cand)[:140])
        if not cand:
            raise RuntimeError("没有拿到作业候选")
        task = cand["task"]
        check("候选默认是待确认", task.get("status") == "pending", task.get("status"))
        before = drain(student1, 0.8)
        check("发布前学生收不到作业", not any(m.get("type") == "homework" for m in before),
              str([m.get("type") for m in before]))

        # 2 发布作业
        teacher.send(json.dumps({"type": "publish_task", "id": task["id"],
                                 "text": "请完成课后习题第三页第一题，下周一前提交。",
                                 "due": "下周一"}))
        hw = recv_type(student1, "homework", 8)
        check("发布后学生收到作业", bool(hw and "第三页" in hw.get("item", {}).get("text", "")),
              str(hw)[:140])

        # 3 随堂测
        teacher.send(json.dumps({"type": "compose_task",
                                 "text": "随堂测：用三分钟做课件第三页的两道题，做完举手"}))
        cand = recv_type(teacher, "task_candidate", 12)
        check("语音随堂测生成候选", bool(cand and cand["task"].get("kind") == "quiz"),
              str(cand)[:140])
        if not cand:
            raise RuntimeError("没有拿到随堂测候选")
        teacher.send(json.dumps({"type": "publish_task", "id": cand["task"]["id"]}))
        cw = recv_type(student1, "classwork", 8)
        check("发布后学生收到随堂任务", bool(cw and cw.get("item", {}).get("kind") == "quiz"),
              str(cw)[:140])

        # 4 语音点名 + 签到
        teacher.send(json.dumps({"type": "compose_task",
                                 "text": "我点个名，张伟、李娜到了吗"}))
        cand = recv_type(teacher, "task_candidate", 12)
        check("语音点名生成候选", bool(cand and cand["task"].get("kind") == "rollcall"),
              str(cand)[:140])
        if not cand:
            raise RuntimeError("没有拿到点名候选")
        check("点名候选抽到两个名字", set(cand["task"].get("targets") or []) == {"张伟", "李娜"},
              str(cand["task"].get("targets")))
        teacher.send(json.dumps({"type": "publish_task", "id": cand["task"]["id"]}))
        roll = recv_type(student1, "rollcall", 8)
        check("发布后学生收到点名卡", bool(roll and roll.get("rollcall", {}).get("state") == "open"),
              str(roll)[:140])
        if not roll:
            raise RuntimeError("没有拿到点名广播")
        rid = roll["rollcall"]["id"]
        student1.send(json.dumps({"type": "checkin", "id": rid}))
        ack = recv_type(student1, "checkin_ack", 6)
        check("学生点「我到了」有回执", bool(ack), str(ack)[:120])
        updated = None
        for _ in range(6):
            msg = recv_type(teacher, "rollcall", 4)
            if msg and msg.get("rollcall", {}).get("checked_count", 0) >= 1:
                updated = msg
                break
        check("老师端已到人数 +1", bool(updated), str(updated)[:120])

        # 5 忽略候选（先把 student2 里积压的旧广播排掉，避免误把上一条作业算进来）
        drain(student2, 1.0)
        teacher.send(json.dumps({"type": "compose_task",
                                 "text": "作业是练习册第五页，明天交"}))
        cand = recv_type(teacher, "task_candidate", 12)
        check("忽略前先生成候选", bool(cand and cand["task"].get("kind") == "homework"), str(cand)[:120])
        if cand:
            teacher.send(json.dumps({"type": "ignore_task", "id": cand["task"]["id"]}))
        ignored = drain(student2, 1.0)
        check("忽略后学生收不到作业", not any(m.get("type") == "homework" for m in ignored),
              str([m.get("type") for m in ignored]))

        print(f"\n{len(PASS)} ok, {len(FAIL)} fail")
        return 0 if not FAIL else 1
    finally:
        for ws in (student1, student2, teacher):
            if ws:
                try:
                    ws.close()
                except Exception:                          # noqa: BLE001
                    pass
        try:
            api(base, f"/api/sessions/{code}?token={token}", "DELETE")
        except Exception:                                  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
