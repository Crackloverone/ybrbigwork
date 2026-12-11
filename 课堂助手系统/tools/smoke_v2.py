"""冒烟测试：落盘 + 课程库 + 课件导入 + 重启恢复（不碰真实课堂库）。

用法：
    python tools/smoke_v2.py seed    --base http://127.0.0.1:8001 --pptx 某课件.pptx
    （重启服务）
    python tools/smoke_v2.py verify  --base http://127.0.0.1:8001 --state smoke_state.json
    python tools/smoke_v2.py cleanup --base http://127.0.0.1:8001 --state smoke_state.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

OK = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def call(base: str, path: str, method: str = "GET", payload: dict | None = None,
         body: bytes | None = None) -> tuple[int, object]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif body is not None:
        data = body
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            if "application/json" in ctype:
                return r.status, json.loads(raw.decode("utf-8"))
            return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:                              # noqa: BLE001
            return e.code, str(e)


def seed(base: str, pptx: Path, state_path: Path) -> None:
    print(f"[seed] {base}")
    status, health = call(base, "/api/health")
    check("health 200", status == 200, str(status))
    check("健康检查带落盘信息", isinstance(health, dict) and "store" in health, str(health))

    status, created = call(base, "/api/sessions", "POST",
                           {"title": "冒烟 · 梯度下降", "material": "梯度下降、损失函数、学习率"})
    check("建课 200 且拿到码", status == 200 and created.get("code"), str(created))
    code, token = created["code"], created["teacher_token"]

    status, lib = call(base, f"/api/sessions?token={token}")
    row = next((r for r in (lib or {}).get("sessions", []) if r["code"] == code), None)
    check("课堂库能看到这节新课", row is not None)
    check("带令牌时返回令牌", bool(row and row.get("token")), str(row))
    status, lib2 = call(base, "/api/sessions")
    check("不带令牌时不暴露令牌",
          all(r.get("token") is None for r in (lib2 or {}).get("sessions", [])), str(lib2)[:120])

    if pptx.exists():
        raw = pptx.read_bytes()
        status, up = call(base,
                          f"/api/sessions/{code}/courseware?name={quote(pptx.name)}&token={token}",
                          "POST", body=raw)
        check("课件导入 200", status == 200, str(up)[:160])
        if status == 200:
            check("解析出页", up.get("page_count", 0) > 0, str(up)[:120])
            check("生成了热词", len(up.get("hotwords") or []) > 0, str(up.get("hotwords"))[:120])
        status, cw = call(base, f"/api/sessions/{code}/courseware")
        check("课件页可回读", status == 200 and cw.get("count", 0) > 0, str(cw)[:120])

    status, rep = call(base, f"/api/sessions/{code}/replay?token={token}", "POST")
    check("演练课稿已启动", status == 200, str(rep))

    waited = 0.0
    items = 0
    cw_count = 0
    while waited < 45:
        time.sleep(1.5)
        waited += 1.5
        status, st = call(base, f"/api/sessions/{code}/state")
        items = len((st or {}).get("items") or [])
        if items >= 8:
            break
    check("演练产生了条目", items >= 8, f"items={items}")
    # 演练要跑到自己下课（status=ended）才能验"重启后是已结束"，
    # 否则重启会把还在 rehearsal 的课留在半路，失败原因是测试太急，不是产品问题
    ended = False
    for _ in range(40):
        status, st = call(base, f"/api/sessions/{code}/state")
        if ((st or {}).get("snapshot") or {}).get("status") == "ended":
            ended = True
            break
        time.sleep(1.5)
    check("演练自己走到下课", ended, str(((st or {}).get("snapshot") or {}).get("status")))
    status, cw = call(base, f"/api/sessions/{code}/courseware")
    cw_count = (cw or {}).get("count", 0) if status == 200 else 0
    status, txt = call(base, f"/api/sessions/{code}/transcript?fmt=txt")
    check("全文可导出", status == 200 and "课程码" in str(txt), str(txt)[:80])

    state_path.write_text(json.dumps({"code": code, "token": token, "items": items,
                                      "courseware": cw_count},
                                     ensure_ascii=False), encoding="utf-8")
    # 等一次自动落盘（2 秒一次）再让调用方杀进程：这里测的是"重启还在"，不是"强杀最多丢 2 秒"
    time.sleep(2.4)
    print(f"[seed] 课程码 {code}，条目 {items}，状态已写入 {state_path}")


def verify(base: str, state_path: Path) -> None:
    print(f"[verify] {base}（服务应已重启）")
    info = json.loads(state_path.read_text(encoding="utf-8"))
    code, token = info["code"], info["token"]

    status, lib = call(base, f"/api/sessions?token={token}")
    row = next((r for r in (lib or {}).get("sessions", []) if r["code"] == code), None)
    check("重启后课堂仍在课程库", row is not None, str(lib)[:120])
    if row:
        check("条目数没有丢", row["items"] >= info["items"], f"{row['items']} vs {info['items']}")
        if info.get("courseware"):
            check("课件页还在", row["courseware"] > 0, str(row))
        else:
            check("课件页还在", True, "本次未上传课件，跳过")

    status, st = call(base, f"/api/sessions/{code}/state")
    check("状态可读", status == 200 and len(st.get("items") or []) >= info["items"], str(status))
    check("恢复后状态是已结束", (st.get("snapshot") or {}).get("status") == "ended",
          str((st.get("snapshot") or {}).get("status")))

    status, note = call(base, f"/api/sessions/{code}/note")
    check("笔记仍能导出", status == 200 and "梯度" in str(note), str(note)[:80])
    status, review = call(base, f"/api/sessions/{code}/mindmap")
    check("导图仍能生成", status == 200 and (review or {}).get("branches"), str(status))
    status, html = call(base, f"/review?code={code}")
    check("复习页可打开", status == 200, str(status))


def cleanup(base: str, state_path: Path) -> None:
    info = json.loads(state_path.read_text(encoding="utf-8"))
    status, out = call(base, f"/api/sessions/{info['code']}?token={info['token']}", "DELETE")
    check("删除课堂 200", status == 200, str(out))
    status, lib = call(base, "/api/sessions")
    codes = [r["code"] for r in (lib or {}).get("sessions", [])]
    check("删除后不在课程库", info["code"] not in codes, str(codes))
    status, st = call(base, f"/api/sessions/{info['code']}/state")
    check("删除后接口 404", status == 404, str(status))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("seed", "verify", "cleanup"))
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--pptx", default="")
    ap.add_argument("--state", default="smoke_state.json")
    args = ap.parse_args()
    state_path = Path(args.state)
    if args.mode == "seed":
        seed(args.base, Path(args.pptx) if args.pptx else Path("none.pptx"), state_path)
    elif args.mode == "verify":
        verify(args.base, state_path)
    else:
        cleanup(args.base, state_path)
    print(f"\n通过 {OK} 项，失败 {FAIL} 项")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
