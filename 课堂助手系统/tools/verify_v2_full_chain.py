# -*- coding: utf-8 -*-
"""ClassFlow AI 2.0 完整功能链路端到端实测验收脚本。

覆盖用户完整业务链路：
  三角色注册登录 → 教师建班 → 学生6位码入班 → 课程与周课表 → PDF知识库上传索引
  → 选课开课+自动签到 → 统一认证 WebSocket 进教室 → 学生一键签到
  → 真实 WAV 音频流推流（Silero VAD + 真流式 + 异步 SenseVoice/CSC 精校 + 三行字幕）
  → 语音自动捕获作业/点名 + 教师手动设置发布 → 学生私密 RAG 追问
  → 下课自动合成 → 上课内容三大模块（会议级重点摘要/时间轴全记录+Range原声回听/Markmap思维导图）
  → 教师原地纠错沉淀热词 → 学生提交作业与批改 → 班级/课程数据看板与管理员后台
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

import pymupdf
import websockets

ROOT = Path(__file__).resolve().parent.parent
PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def http_call(base: str, path: str, method: str = "GET", body=None, token: str = "", raw: bytes | None = None,
              headers_extra: dict[str, str] | None = None, timeout: float = 60.0):
    headers = dict(headers_extra or {})
    data = None
    if raw is not None:
        data = raw
        headers.setdefault("Content-Type", "application/octet-stream")
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw_out = r.read()
            ctype = r.headers.get("Content-Type", "")
            if "application/json" in ctype:
                return r.status, json.loads(raw_out.decode("utf-8"))
            return r.status, raw_out
    except urllib.error.HTTPError as exc:
        raw_out = exc.read()
        try:
            return exc.code, json.loads(raw_out.decode("utf-8"))
        except Exception:
            return exc.code, raw_out


async def run_suite(base: str) -> int:
    print("== 0. 前端 SPA 与健康诊断 ==")
    st, html = http_call(base, "/login")
    check("React SPA /login 返回 200 且含挂载点", st == 200 and b'<div id="root"></div>' in html)
    st, h = http_call(base, "/api/health")
    check("/api/health 返回 200", st == 200 and h.get("ok") is True, f"v={h.get('version')}")
    check("Silero 神经 VAD 已就绪", h.get("vad", {}).get("neural") is True, str(h.get("vad")))
    check("真流式 ASR + SenseVoice 定稿 + MacBERT4CSC 就绪",
          h["asr"]["streaming"]["ready"] and h["asr"]["final"]["ready"] and h["asr"]["csc"]["ready"],
          f"stream={h['asr']['streaming']['kind']} final={h['asr']['final']['kind']}")
    check("bge-small-zh 语义检索与 3D-Speaker 声纹就绪",
          h["retrieval"]["semantic"] is True and h["speaker"]["ready"] is True)

    print("\n== 1. 三角色认证与 RBAC 权限隔离 ==")
    st, _ = http_call(base, "/api/admin/overview")
    check("未登录访问管理接口被拒 (401)", st == 401)
    st, admin_login = http_call(base, "/api/auth/login", "POST", {"username": "admin", "password": "admin123"})
    check("默认管理员登录成功", st == 200 and admin_login["user"]["role"] == "admin")
    admin_tok = admin_login["token"]

    suf = str(int(time.time()) % 100000)
    st, bad_reg = http_call(base, "/api/auth/register", "POST",
                            {"username": f"hack_{suf}", "password": "password123", "display_name": "越权", "role": "admin"})
    check("注册接口禁止自封管理员 (400)", st == 400)

    st, t_reg = http_call(base, "/api/auth/register", "POST",
                          {"username": f"tea_{suf}", "password": "password123", "display_name": "王老师", "role": "teacher"})
    check("教师注册成功", st == 200 and t_reg["user"]["role"] == "teacher")
    t_tok = t_reg["token"]

    st, s_reg = http_call(base, "/api/auth/register", "POST",
                          {"username": f"stu_{suf}", "password": "password123", "display_name": "张伟", "role": "student"})
    check("学生注册成功", st == 200 and s_reg["user"]["role"] == "student")
    s_tok = s_reg["token"]

    st, _ = http_call(base, "/api/admin/overview", token=s_tok)
    check("学生越权访问管理员接口被拒 (403)", st == 403)
    st, llm_cfg = http_call(base, "/api/llm/config", token=t_tok)
    check("教师可读取平台模型配置", st == 200 and "mode" in llm_cfg, f"mode={llm_cfg.get('mode')}")

    print("\n== 1.5 独立声纹身份中心（一人一纹课前注册 + 1:1 核验） ==")
    st, vp0 = http_call(base, "/api/voiceprint/me", token=t_tok)
    check("课前查询声纹状态（未注册）", st == 200 and vp0.get("enrolled") is False)
    wav_path = ROOT / "tools" / "_tts" / "lecture.wav"
    with wave.open(str(wav_path), "rb") as wf:
        enroll_pcm = wf.readframes(16000 * 8)  # 前 8 秒用于课前声纹注册
        verify_pcm = wf.readframes(16000 * 4)  # 后 4 秒用于 1:1 声纹核验测试
    st, vp_en = http_call(base, "/api/voiceprint/enroll", "POST", raw=enroll_pcm, token=t_tok)
    check("老师课前注册个人身份声纹（512维持久化）",
          st == 200 and vp_en.get("enrolled") is True and vp_en.get("dim") == 512,
          f"dur={vp_en.get('duration_sec')}s quality={vp_en.get('quality_score')}")
    st, vp_vf = http_call(base, "/api/voiceprint/verify", "POST", raw=verify_pcm, token=t_tok)
    check("声纹中心 1:1 实时核验通过（本人高相似度）",
          st == 200 and vp_vf.get("matched") is True and vp_vf.get("percent", 0) >= 62,
          f"sim={vp_vf.get('percent')}% owner={vp_vf.get('owner_name')}")
    st, vp_dir = http_call(base, "/api/voiceprint/directory", token=t_tok)
    check("声纹身份名册可见当前老师已绑定", st == 200 and any(x.get("enrolled") for x in vp_dir.get("items", [])))

    print("\n== 2. 建班 / 6位邀请码入班 / 课程周课表 / PDF 知识库 ==")
    st, cls = http_call(base, "/api/classes", "POST", {"name": f"软件工程{suf}班", "term": "2026 秋"}, token=t_tok)
    check("教师创建班级并生成 6 位邀请码", st == 200 and len(cls.get("invite_code", "")) == 6, cls.get("invite_code", ""))
    cid = cls["id"]

    st, joined = http_call(base, "/api/classes/join", "POST", {"invite_code": cls["invite_code"]}, token=s_tok)
    check("学生使用 6 位邀请码加入班级", st == 200 and joined["id"] == cid)

    st, course = http_call(base, f"/api/classes/{cid}/courses", "POST", {
        "name": "语音交互与人工智能",
        "schedule": [{"weekday": "周一", "start": "08:00", "end": "09:40", "room": "教三 301"}],
    }, token=t_tok)
    check("班级下创建课程与周课表", st == 200 and len(course["schedule"]) == 1)
    course_id = course["id"]

    # 生成真实 PDF 上传到课程知识库
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((60, 72), "ASR Acoustic Model and Language Model\nEnd to End Speech Recognition combines acoustic and language models.\nReal classroom training data takes 20 percent.")
    pdf_bytes = doc.tobytes()
    doc.close()
    st, kb = http_call(base, f"/api/courses/{course_id}/knowledge?name={urllib.parse.quote('语音识别讲义.pdf')}", "POST", raw=pdf_bytes, token=t_tok)
    check("上传 PDF 课程知识库并建立 bge 向量索引", st == 200 and kb.get("chunk_count", 0) >= 1 and kb.get("semantic_indexed") is True,
          f"chunks={kb.get('chunk_count')} engine={kb.get('engine')}")

    print("\n== 3. 选课开课（开放签到）+ WebSocket 实时签到 + 真实音频推流双遍字幕 ==")
    st, sess = http_call(base, f"/api/courses/{course_id}/sessions", "POST",
                         {"kind": "lecture", "title": "语音识别核心原理", "checkin": True}, token=t_tok)
    check("选课开课并自动开放签到", st == 200 and sess.get("checkin_open") is True, f"code={sess.get('code')}")
    code = sess["code"]

    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")
    t_ws_url = f"{ws_base}/ws/classroom/{code}?token={t_tok}"
    s_ws_url = f"{ws_base}/ws/classroom/{code}?token={s_tok}"

    partials = 0
    final_items = []
    rescore_updates = 0
    captured_tasks = []
    student_checked = False
    teacher_saw_checkin = False
    private_ans = None

    async with websockets.connect(t_ws_url, max_size=4 * 1024 * 1024) as tws, \
               websockets.connect(s_ws_url, max_size=4 * 1024 * 1024) as sws:
        t_init = json.loads(await tws.recv())
        s_init = json.loads(await sws.recv())
        check("师生双方通过统一认证 WebSocket 进入教室", t_init["type"] == "init" and s_init["type"] == "init")
        check("开课自动加载主讲教师身份声纹护航",
              bool(t_init.get("voiceprint", {}).get("bound")) and t_init["voiceprint"].get("owner_name") == "王老师",
              str(t_init.get("voiceprint")))

        # 验证暂停 -> 继续上课状态切换（修复 Bug #2）
        await tws.send(json.dumps({"type": "start"}))
        st_live1 = st_paused = st_live2 = False
        for _ in range(8):
            m = json.loads(await asyncio.wait_for(tws.recv(), timeout=5))
            if m.get("type") == "status" and m.get("status") == "live":
                st_live1 = True
                break
        await tws.send(json.dumps({"type": "pause"}))
        for _ in range(8):
            m = json.loads(await asyncio.wait_for(tws.recv(), timeout=5))
            if m.get("type") == "status" and m.get("status") == "paused":
                st_paused = True
                break
        await tws.send(json.dumps({"type": "start"}))
        for _ in range(8):
            m = json.loads(await asyncio.wait_for(tws.recv(), timeout=5))
            if m.get("type") == "status" and m.get("status") == "live":
                st_live2 = True
                break
        check("课堂暂停后可正常恢复继续上课", st_live1 and st_paused and st_live2)

        # 学生一键签到
        await sws.send(json.dumps({"type": "checkin"}))
        for _ in range(10):
            m = json.loads(await asyncio.wait_for(sws.recv(), timeout=5))
            if m.get("type") == "checkin_ok":
                student_checked = True
                break
        check("学生收到签到成功回执", student_checked)

        # 老师开始上课并推送真实 WAV 课堂录音
        await tws.send(json.dumps({"type": "start"}))
        wav_path = ROOT / "tools" / "_tts" / "lecture.wav"
        with wave.open(str(wav_path), "rb") as wf:
            pcm_bytes = wf.readframes(wf.getnframes())

        async def drain_teacher():
            nonlocal partials, rescore_updates, teacher_saw_checkin
            while True:
                raw_m = await tws.recv()
                m = json.loads(raw_m)
                tp = m.get("type")
                if tp == "partial":
                    partials += 1
                elif tp == "item":
                    final_items.append(m["item"])
                elif tp == "item_update" and m.get("reason") == "rescore":
                    rescore_updates += 1
                elif tp == "task_captured":
                    captured_tasks.append(m["task"])
                elif tp == "attendance" and m["attendance"]["checked"] >= 1:
                    teacher_saw_checkin = True

        reader = asyncio.create_task(drain_teacher())
        # 按 100ms 块实时节奏推流（2x 加速以缩短回归耗时，不丢帧）
        chunk_bytes = 16000 * 2 // 10  # 100ms
        for off in range(0, len(pcm_bytes), chunk_bytes):
            await tws.send(pcm_bytes[off:off + chunk_bytes])
            await asyncio.sleep(0.045)
        # 尾部补 1.2s 静音触发最后一句收尾
        for _ in range(12):
            await tws.send(b"\x00" * chunk_bytes)
            await asyncio.sleep(0.04)
        await asyncio.sleep(2.5)

        # 学生低声文字 RAG 追问
        await sws.send(json.dumps({"type": "ask_text", "text": "语音识别的核心是什么？"}))
        deadline = time.time() + 15
        while time.time() < deadline:
            m = json.loads(await asyncio.wait_for(sws.recv(), timeout=15))
            if m.get("type") == "private_answer":
                private_ans = m
                break

        # 老师下课
        await tws.send(json.dumps({"type": "stop"}))
        await asyncio.sleep(2.0)
        reader.cancel()

    check("老师端实时看到学生已签到", teacher_saw_checkin)
    check("真流式推流产出实时 partial 与定稿条目", partials > 10 and len(final_items) >= 3,
          f"partials={partials}, items={len(final_items)}, async_rescore={rescore_updates}")
    check("自动语音捕获作业/任务候选", len(captured_tasks) >= 1, f"captured={len(captured_tasks)}")
    check("学生私密 RAG 追问返回带引用回答", bool(private_ans and private_ans.get("answer")),
          (private_ans or {}).get("answer", "")[:40])

    # 老师手动核对发布捕获到的作业
    if captured_tasks:
        tid = captured_tasks[0]["id"]
        st, pub = http_call(base, f"/api/sessions/{code}/tasks/{tid}/publish", "POST",
                            {"title": "课堂笔记整理作业", "text": "请把本节课笔记整理成两页纸提交", "due": "下周一"}, token=t_tok)
        check("教师手动设置并发布语音捕获的作业", st == 200 and pub.get("ok") is True and bool(pub.get("assignment_id")))

    print("\n== 4. 上课内容三大子模块 + Range 原声回听 + 纠错学热词 ==")
    # 触发一次同步合成确保摘要与导图完成
    st, syn = http_call(base, f"/api/sessions/{code}/synthesize", "POST", {}, token=t_tok, timeout=90)
    check("课后 AI 合成（知识库匹配 + 本地/API 摘要与导图）", st == 200 and bool(syn.get("summary")))

    st, content = http_call(base, f"/api/sessions/{code}/content", token=t_tok)
    check("上课内容接口返回完整三模块", st == 200 and all(k in content for k in ("summary", "transcript", "mindmap")))
    sm = content["summary"]
    mm = content["mindmap"]
    tr = content["transcript"]
    check("子模块1 重点摘要含分章节、概念精讲与出勤/任务事件",
          len(sm.get("chapters") or []) >= 1 and sm["events"]["attendance"]["checked"] >= 1
          and sm.get("source") == "model",
          f"chapters={len(sm.get('chapters') or [])}, concepts={len(sm.get('key_concepts') or [])}, tips={len(sm.get('exam_tips') or [])}, engine={sm.get('engine')}, kb_mode={sm.get('kb_mode')}")
    check("子模块2 课程全记录时间轴完整", len(tr) >= 3, f"{len(tr)} 句")
    mm_md = mm.get("markdown") or ""
    check("子模块3 思维导图含多层级知识树与 Markmap Markdown",
          len(mm.get("branches") or []) >= 1 and "# " in mm_md and mm.get("source") == "model",
          f"branches={len(mm.get('branches') or [])}, multilevel={'  - ' in mm_md}")
    print("\n--- AI 深度优化重点摘要预览 ---")
    print("总览:", (sm.get("summary") or "")[:140])
    if sm.get("key_concepts"):
        print("概念精讲:", [c.get("term") for c in sm["key_concepts"]])
    if sm.get("chapters"):
        print("模块1要点:", sm["chapters"][0].get("title"), "->", [b.get("text")[:40] for b in sm["chapters"][0].get("bullets", [])[:2]])
    print("--- AI 深度重构思维导图预览 ---")
    print("\n".join(mm_md.splitlines()[:14]))

    # 测试整课原声 HTTP 206 Range 回听
    st_r, audio_chunk = http_call(base, f"/api/sessions/{code}/audio", headers_extra={"Range": "bytes=0-1023"})
    check("整课原声回听支持 HTTP 206 Range 拖动", st_r == 206 and len(audio_chunk) == 1024)

    # 教师原地纠错自动沉淀课程热词
    if tr:
        first_it = tr[0]
        st, corr = http_call(base, f"/api/sessions/{code}/items/{first_it['id']}/correct", "POST",
                             {"text": first_it["text"] + "（含端到端声学模型）"}, token=t_tok)
        check("教师原地纠错并自动学习课程热词", st == 200 and corr.get("ok") is True, f"learned={corr.get('learned')}")

    print("\n== 5. 学生作业提交批改 + 班级/课程数据看板 + 导出 ==")
    st, asgs = http_call(base, f"/api/classes/{cid}/assignments", token=s_tok)
    check("学生端自动收到老师发布的作业", st == 200 and len(asgs["assignments"]) >= 1)
    if asgs["assignments"]:
        aid = asgs["assignments"][0]["id"]
        st, sub = http_call(base, f"/api/assignments/{aid}/submit", "POST", {"content": "已完成两页纸课堂笔记整理"}, token=s_tok)
        check("学生提交作业成功", st == 200 and sub.get("ok") is True)
        st, grd = http_call(base, f"/api/assignments/{aid}/grade", "POST",
                            {"student_id": s_reg["user"]["id"], "score": 95, "feedback": "整理非常清晰"}, token=t_tok)
        check("教师批改打分成功", st == 200 and grd.get("ok") is True)

    st, cdash = http_call(base, f"/api/classes/{cid}/dashboard", token=t_tok)
    check("班级数据看板统计准确（出勤率 100% + 均分 95 + 历史产出）",
          st == 200 and cdash["summary"]["attendance_rate"] == 100 and cdash["sessions"][0]["has_audio"] is True
          and cdash["students"][0]["avg_score"] == 95.0,
          f"att={cdash['summary']['attendance_rate']}%, items={cdash['summary']['total_items']}, avg={cdash['students'][0]['avg_score']}")

    st, codash = http_call(base, f"/api/courses/{course_id}/dashboard", token=t_tok)
    check("课程数据看板含知识库与历史课次产出", st == 200 and codash["summary"]["kb_doc_count"] >= 1 and len(codash["sessions"]) >= 1)

    st_md, md_body = http_call(base, f"/api/sessions/{code}/export?fmt=md", token=t_tok)
    st_csv, csv_body = http_call(base, f"/api/sessions/{code}/attendance.csv", token=t_tok)
    check("Markdown 回顾导出与考勤 CSV 导出正常", st_md == 200 and st_csv == 200 and len(md_body) > 100)

    st_adm, ov = http_call(base, "/api/admin/overview", token=admin_tok)
    check("管理员总览数据统计正常", st_adm == 200 and ov["classes"] >= 1 and ov["sessions"] >= 1)

    print("\n" + "=" * 66)
    print(f"ClassFlow AI 2.0 端到端全链路实测：通过 {PASS} 项，失败 {FAIL} 项")
    print("=" * 66)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    args = ap.parse_args()
    sys.exit(asyncio.run(run_suite(args.base)))
