"""两条实时通道：老师常开推流 / 学生按住说话。

负责：陈子轩 + 许展骏
路由由 main.py 拆出，路径与行为保持不变。
"""
from __future__ import annotations

from fastapi import (APIRouter, Body, HTTPException, Query, Request, WebSocket,
                     WebSocketDisconnect)
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from typing import Any

from .. import deps
from ..deps import *                                     # noqa: F401,F403
from ..deps import (_apply_voice_cmd, _attach_homework_assignment, _bearer,  # noqa: F401
                    _class_for, _course_for, _ensure_recorder, _finalize_attendance,
                    _generate_after_class, _refuse_student, _teacher, _user, new_code)

router = APIRouter()


@router.websocket("/ws/teacher/{code}")
async def ws_teacher(ws: WebSocket, code: str, token: str = Query("")) -> None:
    session = SESSIONS.get(code)
    if not session or session.teacher_token != token:
        await ws.close(code=4403)
        return
    await ws.accept()
    session.teacher_clients.append(ws)
    # 老师端刷新/重连时，上一路麦克风已经断了：状态改回暂停，别让学生端以为还在讲。
    # 但如果另一条老师连接正在推流（助教看屏/第二块屏），不能因为多开一个页面就把课上停了。
    if session.status == "live" and session.live_owner is None:
        session.status = "paused"
        await session.broadcast_all({"type": "status", "live": False, "paused": True})
    # 声纹按"连接"建：共享提取器，但老师声纹每个课堂/每次连接各自重建
    channel = TeacherChannel(session, deps.ENGINE, SpeakerVerifier() if deps.VERIFIER else None)
    if channel.verifier is not None and session.teacher_profile:
        # 课前注册过的老师声纹，重连/换页面都直接用，不用每节课重录
        channel.verifier.load_profile(session.teacher_profile)
    await ws.send_json({
        "type": "init",
        "role": "teacher",
        "engine": deps.ENGINE.name if deps.ENGINE else None,
        "engine_error": deps.ENGINE_ERROR,
        "speaker": deps.VERIFIER is not None,
        "snapshot": session.snapshot(),
        "hotwords": session.hotwords,
        "items": session.items,
        "metrics": session.metrics_summary(),
        "roster": session.roster_payload(),
        "announces": session.announces[-3:],
        "wall": session.wall[-20:],
        "quiz": session.quiz_view(),
        "slide": session.slide,
        "homework": session.homework[-5:],
        "tasks": session.tasks[-20:],
        "classworks": session.classworks[-5:],
        "rollcall": session.rollcall_view(),
        "lang": session.lang,
        "closing": session.ensure_closing(),
        "digest": session.digest,
        "feedback": session.feedback_stats(),
        "recording": session.recording,
        "slide_stats": session.slide_stats,
        "courseware": [{"index": p["index"], "title": p["title"], "points": p["points"]}
                       for p in (session.courseware or [])],
    })
    try:
        cmd_buf: list[np.ndarray] = []
        listening = False
        enroll_buf: list[np.ndarray] = []
        enrolling = False
        while True:
            msg = await ws.receive()
            if msg.get("bytes"):
                raw = np.frombuffer(msg["bytes"], dtype=np.int16).astype(np.float32) / 32768.0
                if listening:
                    # 老师说指令时，音频不进字幕通道，避免"开始上课"被识别成讲课内容
                    cmd_buf.append(raw)
                    continue
                if enrolling:
                    enroll_buf.append(raw)
                    continue
                # 只认正在推流的那一路麦克风：第二个老师页面（看屏/助教）不能把音频混进来
                if session.live_owner is not None and session.live_owner is not ws:
                    continue
                channel.push(raw)
                continue
            if not msg.get("text"):
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")
            if kind == "listen_start":
                cmd_buf = []
                listening = True
                channel.set_mode("command")          # 指令只有两三个字，断句放宽到 300ms
                await ws.send_json({"type": "cmd_listening", "on": True,
                                    "hints": voice_cmd.HINTS})
                # 把实际用的断句时长回给前端：界面上的"指令 300ms / 讲课 560ms"要能被看到
                await ws.send_json({"type": "tuned", "hangover": channel.base_hangover,
                                    "partial": channel.partial_interval, "mode": "command",
                                    "adaptive": channel.adaptive})
            elif kind == "listen_end":
                listening = False
                channel.set_mode("lecture")
                await ws.send_json({"type": "tuned", "hangover": channel.base_hangover,
                                    "partial": channel.partial_interval, "mode": "lecture",
                                    "adaptive": channel.adaptive})
                audio = np.concatenate(cmd_buf) if cmd_buf else np.zeros(0, dtype=np.float32)
                cmd_buf = []
                text = ""
                if deps.ENGINE is not None and audio.size > SAMPLE_RATE * 0.2:
                    try:
                        text = await asyncio.to_thread(deps.ENGINE.decode, audio)
                    except Exception:
                        text = ""
                text = (text or "").strip()
                if not text:
                    await ws.send_json({"type": "voice_cmd", "intent": "unknown", "conf": 0.0,
                                        "text": "", "hints": "没听清，靠近麦克风再说一次。"
                                                           + voice_cmd.HINTS})
                    continue
                result = voice_cmd.classify(text)
                if result["intent"] in ("confirm", "cancel"):
                    pending = deps.VOICE_PENDING.pop(code, None)
                    if not pending:
                        await ws.send_json({"type": "voice_cmd", "intent": result["intent"],
                                            "text": text, "hints": "现在没有待确认的命令。"})
                        continue
                    if result["intent"] == "cancel":
                        await ws.send_json({"type": "voice_done", "ok": False,
                                            "message": "已取消上一条命令", "text": text})
                        continue
                    done = await _apply_voice_cmd(session, channel, ws, pending["result"])
                    done["text"] = text
                    await ws.send_json(done)
                    continue
                if result["intent"] == "unknown":
                    await ws.send_json(voice_cmd.as_payload(result))
                    continue
                if result["needs_confirm"]:
                    pid = secrets.token_hex(3)
                    deps.VOICE_PENDING[code] = {"id": pid, "result": result}
                    await ws.send_json(voice_cmd.as_payload(result, pid))
                    continue
                done = await _apply_voice_cmd(session, channel, ws, result)
                await ws.send_json(done)
            elif kind == "voice_run":
                # 点按钮等同于说一句：仍然走同一套确认逻辑，避免两套行为
                forced = (data.get("intent") or "").strip()
                spoken = (data.get("text") or "").strip()
                if forced in voice_cmd.COMMANDS:
                    std, _words, confirm, desc = voice_cmd.COMMANDS[forced]
                    result = {"intent": forced, "conf": 1.0, "label": std,
                              "needs_confirm": confirm, "text": spoken, "desc": desc}
                    if result["needs_confirm"]:
                        pid = secrets.token_hex(3)
                        deps.VOICE_PENDING[code] = {"id": pid, "result": result}
                        await ws.send_json(voice_cmd.as_payload(result, pid))
                    else:
                        await ws.send_json(await _apply_voice_cmd(session, channel, ws, result))
            elif kind == "voice_confirm":
                pending = deps.VOICE_PENDING.pop(code, None)
                if not pending:
                    await ws.send_json({"type": "voice_done", "ok": False,
                                        "message": "没有待确认的命令"})
                else:
                    mentioned = (data.get("text") or "").strip()
                    if mentioned and pending["result"].get("intent") == "homework":
                        pending["result"]["text"] = mentioned
                    await ws.send_json(await _apply_voice_cmd(session, channel, ws,
                                                              pending["result"]))
            elif kind == "voice_cancel":
                deps.VOICE_PENDING.pop(code, None)
                await ws.send_json({"type": "voice_done", "ok": False, "message": "已取消"})
            elif kind == "enroll_start":
                enroll_buf = []
                enrolling = True
                await ws.send_json({"type": "enroll", "on": True,
                                    "hint": "请对着麦克风连续朗读 10 秒，中间不要停。"})
            elif kind == "enroll_end":
                enrolling = False
                audio = np.concatenate(enroll_buf) if enroll_buf else np.zeros(0, dtype=np.float32)
                enroll_buf = []
                if channel.verifier is None:
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": deps.SPEAKER_ERROR or "声纹模型不可用"})
                    continue
                if audio.size < SAMPLE_RATE * 3:
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": "只收到很短的音频，请读满 10 秒"})
                    continue
                try:
                    got = await asyncio.to_thread(channel.verifier.enroll, audio[: SAMPLE_RATE * 12])
                except Exception as exc:                       # noqa: BLE001
                    await ws.send_json({"type": "enroll_done", "ok": False,
                                        "message": f"声纹注册失败：{exc}"})
                    continue
                if got.get("ok"):
                    session.teacher_profile = [round(float(x), 5) for x in (channel.verifier.profile or [])]
                    session.touch()
                await ws.send_json({"type": "enroll_done", **got,
                                    "seconds": round(audio.size / SAMPLE_RATE, 1)})
            elif kind == "start":
                # 已经有人在推流时，这一页只能看，不能抢麦
                if session.live_owner is not None and session.live_owner is not ws and session.status == "live":
                    await ws.send_json({"type": "error", "message": "另一个老师窗口正在推流，这一页只能观看"})
                    continue
                session.live_owner = ws
                _ensure_recorder(session)
                if channel.task is None or channel.task.done():
                    await channel.start()
                else:
                    session.status = "live"
                    await session.broadcast_all({"type": "status", "live": True})
            elif kind == "pause":
                if session.live_owner is ws:
                    session.live_owner = None
                session.status = "paused"
                await session.broadcast_all({"type": "status", "live": False, "paused": True})
            elif kind == "stop":
                if session.live_owner is ws:
                    session.live_owner = None
                await channel.stop()
                rec = getattr(session, "audio_rec", None)
                if rec is not None:
                    rec.close()
                if session.class_id:
                    _finalize_attendance(session)
                    accounts.end_course_session(code)
                    asyncio.create_task(_generate_after_class(session))
                await ws.send_json({"type": "note_ready", "url": f"/api/sessions/{code}/note"})
            elif kind == "hotwords":
                session.hotwords = extract_hotwords(data.get("material", ""))
                await ws.send_json({"type": "hotwords", "hotwords": session.hotwords})
            elif kind == "announce":
                # 老师一句话推到全班屏幕，字幕流里也会留一条
                atext = (data.get("text") or "").strip()[:80]
                if atext:
                    a = {"id": f"a{len(session.announces) + 1}", "text": atext,
                         "t": round(session.clock, 1), "ts": time.time()}
                    session.announces.append(a)
                    await session.broadcast_all({"type": "announce", "item": a})
                    await ws.send_json({"type": "announce_ok", "item": a})
            elif kind == "invite":
                target = (data.get("name") or "").strip()
                if target:
                    session.set_invited(target, True)
                    await session.broadcast_all(session.roster_payload())
                    target_ws = session.students.get(target)
                    if target_ws:
                        await target_ws.send_json({"type": "invited", "on": True, "by": "老师"})
                    await session.broadcast_teachers({"type": "student_activity", "student": target,
                                                      "intent": "invited"})
            elif kind == "uninvite":
                target = (data.get("name") or "").strip()
                if target:
                    session.set_invited(target, False)
                    await session.broadcast_all(session.roster_payload())
                    target_ws = session.students.get(target)
                    if target_ws:
                        await target_ws.send_json({"type": "invited", "on": False})
            elif kind == "clear_hands":
                for m in session.members.values():
                    m["hand"] = False
                    m["invited"] = False
                await session.broadcast_all(session.roster_payload())
            elif kind == "resolve_question":
                qid = data.get("id")
                for q in session.wall:
                    if q["id"] == qid:
                        q["resolved"] = True
                        await session.broadcast_all({"type": "wall", "action": "resolve", "id": qid})
                        break
            elif kind == "start_quiz":
                # 随堂测：老师出一道单选题，学生手机点一下，票数实时回报
                question = (data.get("question") or "").strip()[:80]
                options = [o.strip()[:20] for o in (data.get("options") or []) if str(o).strip()][:4]
                if question and len(options) >= 2:
                    session.start_quiz(question, options)
                    await session.broadcast_all({"type": "quiz", "action": "open", "quiz": session.quiz_view()})
            elif kind == "close_quiz":
                raw = data.get("correct")
                correct = None
                if isinstance(raw, int) and raw >= 0:
                    correct = raw
                elif isinstance(raw, str) and raw.isdigit():
                    correct = int(raw)
                view = session.close_quiz(correct)
                if view:
                    await session.broadcast_all({"type": "quiz", "action": "close", "quiz": view})
            elif kind == "set_slide":
                title = (data.get("title") or "").strip()
                raw_points = data.get("points")
                if isinstance(raw_points, (list, tuple)):
                    points = [str(p).strip() for p in raw_points if str(p).strip()]
                else:
                    points = [p.strip() for p in str(raw_points or "").split("\n") if p.strip()]
                try:
                    index = int(data.get("index") or 1)
                except (TypeError, ValueError):
                    index = 1
                if title or points:
                    slide = session.set_slide(title, points, index)
                    await session.broadcast_all({"type": "slide", "slide": slide})
                    digest = session.push_digest(force=True)
                    if digest:
                        await session.broadcast_all(digest)
            elif kind == "correct_item":
                # 老师点一句错字就地改，改动的那一小段学成热词，回灌到纠错表
                iid = (data.get("id") or "").strip()
                new_text = (data.get("text") or "").strip()
                if iid and new_text:
                    item, learned = session.correct_item(iid, new_text)
                    if item:
                        await session.broadcast_item(item, update=True, reason="correct")
                        await session.broadcast_teachers({"type": "correct_ok", "id": item["id"],
                                                          "text": item["bullet"] or item["text"],
                                                          "learned": learned,
                                                          "hotwords": session.hotwords})
            elif kind == "homework":
                text = (data.get("text") or "").strip()
                if text:
                    due = (data.get("due") or "").strip()
                    hw = session.assign_homework(
                        text, due, due_date=classwork.extract_due_date(due or text))
                    _attach_homework_assignment(session, hw)
                    await session.broadcast_all({"type": "homework", "item": hw})
            elif kind == "publish_task":
                # 语音待办只有走到这里才真正发到学生端
                result = session.publish_task(
                    (data.get("id") or "").strip(),
                    (data.get("text") or "").strip(),
                    (data.get("due") or "").strip(),
                )
                if result:
                    task = result["task"]
                    if result["kind"] == "homework":
                        _attach_homework_assignment(session, result["item"])
                        await session.broadcast_all({"type": "homework", "item": result["item"]})
                    elif result["kind"] == "quiz":
                        await session.broadcast_all({"type": "classwork", "item": result["item"]})
                    elif result["kind"] == "rollcall":
                        await session.broadcast_all({"type": "rollcall",
                                                      "rollcall": session.rollcall_view()})
                        await session.broadcast_all(session.roster_payload())
                    await session.broadcast_teachers({"type": "task_update", "action": "publish",
                                                      "task": task})
            elif kind == "ignore_task":
                task = session.ignore_task((data.get("id") or "").strip())
                if task:
                    await session.broadcast_teachers({"type": "task_update", "action": "ignore",
                                                      "task": task})
            elif kind == "compose_task":
                # 手动补一条：同样走"识别类型 → 润色 → 待确认"，和语音路径共用一套
                text = (data.get("text") or "").strip()[:160]
                forced = (data.get("kind") or "").strip()
                task = classwork.create_candidate(
                    session, text, kind=forced if forced in classwork.KIND_LABEL else None,
                    source="manual")
                if task:
                    await session.broadcast_teachers({"type": "task_candidate", "task": task})
                    asyncio.create_task(classwork.refine(session, task["id"]))
                else:
                    await ws.send_json({"type": "error", "message": "没看出这是作业、随堂测还是点名，换一种说法或指定类型。"})
            elif kind == "repolish_task":
                task = session.find_task((data.get("id") or "").strip())
                if task and task["status"] == "pending":
                    task["polish_state"] = "doing"
                    await session.broadcast_teachers({"type": "task_update", "action": "repolish",
                                                      "task": task})
                    asyncio.create_task(classwork.refine(session, task["id"]))
            elif kind == "start_rollcall":
                raw_targets = data.get("targets")
                targets = [str(n).strip() for n in raw_targets] if isinstance(raw_targets, list) else None
                roll = session.start_rollcall(targets)
                await session.broadcast_all({"type": "rollcall", "rollcall": session.rollcall_view()})
                await session.broadcast_all(session.roster_payload())
                await session.broadcast_teachers({"type": "rollcall", "rollcall": roll})
            elif kind == "close_rollcall":
                view = session.close_rollcall()
                if view:
                    await session.broadcast_all({"type": "rollcall", "rollcall": view})
            elif kind == "mark_present":
                name = (data.get("name") or "").strip()
                if name and session.rollcall:
                    view = session.check_in(name, session.rollcall["id"])
                    if view:
                        member = next((m for m in session.members.values() if m.get("name") == name), {})
                        if member.get("student_id"):
                            features.mark_attendance(session.code, member["student_id"], name, "present",
                                                     "", session.owner_id or "")
                        await session.broadcast_all({"type": "rollcall", "rollcall": view})
                        await session.broadcast_all(session.roster_payload())
            elif kind == "mark_attendance":
                name = (data.get("name") or "").strip()
                status = (data.get("status") or "present").strip()
                if name:
                    view = session.mark_attendance(name, status, str(data.get("note") or ""))
                    if view:
                        member = next((m for m in session.members.values() if m.get("name") == name), {})
                        if member.get("student_id"):
                            features.mark_attendance(session.code, member["student_id"], name,
                                                     status, str(data.get("note") or ""),
                                                     session.owner_id or "")
                        await session.broadcast_all({"type": "rollcall", "rollcall": view})
                        await session.broadcast_teachers({"type": "rollcall", "rollcall": view})
            elif kind == "set_lang":
                lang = (data.get("lang") or "off").strip()
                if lang not in ("off", "en", "ja"):
                    lang = "off"
                session.lang = lang
                await session.broadcast_all({"type": "lang", "lang": lang})
                if lang != "off":
                    translate.prefetch(session, limit=6)
                    await session.broadcast_teachers({
                        "type": "answer",
                        "text": f"多语言字幕：{translate.language_label(lang)}；已有句子会在后台补译。"})
            elif kind == "record":
                payload = session.set_recording(bool(data.get("on")))
                await session.broadcast_all({**payload, "by": "老师"})
            elif kind == "tune":
                payload = channel.tune(data.get("hangover"), data.get("partial"),
                                       bool(data.get("fast")), data.get("adaptive"),
                                       data.get("mode"))
                await ws.send_json(payload)
            elif kind == "ping":
                await ws.send_json({"type": "pong", "clock": round(session.clock, 1)})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        channel._alive = False
        if channel.task:
            channel.task.cancel()
        if channel.verify_task:
            channel.verify_task.cancel()
        if ws in session.teacher_clients:
            session.teacher_clients.remove(ws)
        if session.live_owner is ws:
            session.live_owner = None
            if session.status == "live":
                session.status = "paused"
                # 老师的麦克风断了，学生端必须立刻知道，而不是继续等永远不会来的字幕
                try:
                    await session.broadcast_all({"type": "status", "live": False, "paused": True})
                except Exception:
                    pass


@router.websocket("/ws/student/{code}")
async def ws_student(ws: WebSocket, code: str, name: str = Query(""),
                     ticket: str = Query("")) -> None:
    await ws.accept()
    session = SESSIONS.get(code)
    if not session:
        await _refuse_student(ws, 4404, "nocode", "这个课程码对应的课堂不存在了，请让老师再给一个码。")
        return
    name = (name or "").strip()[:12]
    if session.class_id:
        # 班级课次必须带学生账号换来的进课票；只有老的“课程码即课堂”还允许直接填名字
        info = accounts.verify_join_ticket(ticket, code)
        if not info:
            await _refuse_student(ws, 4403, "class_ticket", "请从班级工作台进入这节课，不能只凭课程码加入。")
            return
        name = str(info["name"])[:12]
    if not name:
        # 没填名字不进课堂：否则花名册和考勤里会出现一串"同学"，分不清是谁
        await _refuse_student(ws, 4400, "name_required", "请先填写姓名再加入课堂。")
        return
    ip = client_ip(ws)
    is_new = name not in session.members
    online = sum(1 for m in session.members.values() if m.get("online"))
    if is_new and len(session.members) >= SESSION_MAX_MEMBERS:
        await _refuse_student(ws, 4429, "full", "这堂课的花名册已满，请联系老师。")
        return
    if is_new and online >= SESSION_MAX_ONLINE:
        await _refuse_student(ws, 4429, "full", "这堂课在线人数已满，请稍后再进。")
        return
    ok, why = guard.join_ok(ip, code, name)
    if not ok:
        await _refuse_student(ws, 4429, "rate", why)
        return
    # 同名重复进入（学生刷新页面最常见）：先踢掉旧连接，否则旧连接的 finally 会把新连接一起清掉
    old = session.students.get(name)
    if old is not None and old is not ws:
        try:
            await old.close(code=4409)
        except Exception:
            pass
    session.students[name] = ws
    session.join(name)
    await ws.send_json({
        "type": "init",
        "role": "student",
        "name": name,
        "snapshot": session.snapshot(),
        "items": [session.public_item(it) for it in session.items],
        "glossary": session.glossary,
        "todos": session.todos,
        "questions": session.questions,
        "wall": session.wall,
        "announces": session.announces[-3:],
        "roster": session.roster_payload(),
        "quiz": session.quiz_view(),
        "slide": session.slide,
        "homework": session.homework[-5:],
        "classworks": session.classworks[-5:],
        "rollcall": session.rollcall_view(name),
        "lang": session.lang,
        "closing": session.ensure_closing(),
        "status": session.status,
        "digest": session.digest,
        "feedback": session.feedback_stats(),
        "recording": session.recording,
        "hotwords": session.hotwords,
    })
    await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "join"})
    await session.broadcast_teachers(session.roster_payload())
    await session.broadcast_students(session.roster_payload())

    buffer: list[np.ndarray] = []
    public_mode = False
    try:
        while True:
            msg = await ws.receive()
            if msg.get("bytes"):
                buffer.append(np.frombuffer(msg["bytes"], dtype=np.int16).astype(np.float32) / 32768.0)
                continue
            if not msg.get("text"):
                continue
            data = json.loads(msg["text"])
            kind = data.get("type")

            if kind == "listen_start":
                buffer = []
                public_mode = bool(data.get("speak")) and (session.members.get(name) or {}).get("invited", False)
                # 抢话仲裁：学生一按住说话，老师通道先闭嘴（学生手机外放会被老师麦收进去）
                session.talk_gate_until = time.perf_counter() + 3600     # 先挂住，松手再按尾巴收
                await session.broadcast_teachers({"type": "talk_gate", "on": True, "by": name})
            elif kind == "listen_end":
                session.talk_gate_until = time.perf_counter() + TALK_GATE_TAIL_MS / 1000.0
                await session.broadcast_teachers({"type": "talk_gate", "on": False, "by": name})
                audio = np.concatenate(buffer) if buffer else np.zeros(0, dtype=np.float32)
                buffer = []
                text = ""
                if deps.ENGINE is not None and audio.size > SAMPLE_RATE * 0.25:
                    text = await asyncio.to_thread(deps.ENGINE.decode, audio)
                if public_mode:
                    # 被老师点名后，这一段就是全班都能看到的"同学发言"
                    public_mode = False
                    if text.strip():
                        item = build_item(session, text.strip(), session.clock, session.clock + 2, "生",
                                          record_question=False)
                        if item:
                            member = session.members.get(name)
                            if member:
                                member["spoken"] += 1
                            await session.broadcast_item(item)
                            await session.broadcast_teachers(session.roster_payload())
                    else:
                        await ws.send_json({"type": "answer", "text": "没听清，再说一次。"})
                elif not text.strip():
                    await ws.send_json({"type": "answer", "text": "没听清，靠近麦克风再说一次，或者用下面的按钮。"})
                else:
                    payload = await handle_command(session, name, deps.ENGINE, text.strip())
                    await ws.send_json(payload)
                    await session.broadcast_teachers({
                        "type": "student_activity", "student": name,
                        "intent": payload.get("intent") or "command",
                    })
            elif kind == "vote":
                try:
                    idx = int(data.get("index", -1))
                except (TypeError, ValueError):
                    idx = -1
                view = session.cast_vote(name, idx)
                if view:
                    await session.broadcast_all({"type": "quiz", "action": "update", "quiz": view,
                                                 "voter": name})
            elif kind == "checkin":
                view = session.check_in(name, (data.get("id") or "").strip())
                if view:
                    member = next((m for m in session.members.values() if m.get("name") == name), {})
                    if member.get("student_id"):
                        features.mark_attendance(session.code, member["student_id"], name, "present",
                                                 "", member["student_id"])
                    await ws.send_json({"type": "checkin_ack", "rollcall": view, "name": name})
                    await session.broadcast_all({"type": "rollcall", "rollcall": session.rollcall_view()})
                    await session.broadcast_all(session.roster_payload())
                else:
                    await ws.send_json({"type": "answer", "text": "这次点名不包含你，或点名已经结束。"})
            elif kind == "leave":
                view = session.mark_attendance(name, "leave", str(data.get("note") or "")[:40])
                if view:
                    member = next((m for m in session.members.values() if m.get("name") == name), {})
                    if member.get("student_id"):
                        features.mark_attendance(session.code, member["student_id"], name, "leave",
                                                 str(data.get("note") or ""), member["student_id"])
                    await ws.send_json({"type": "checkin_ack", "rollcall": view, "name": name})
                    await session.broadcast_teachers({"type": "rollcall", "rollcall": view})
                else:
                    await ws.send_json({"type": "answer", "text": "这次点名还没有开始，暂时不能请假。"})
            elif kind == "feedback":
                # 不出声的反馈：懂了 / 没懂 / 再说一遍，一点就回，不用举手也不用说话
                fkind = (data.get("kind") or "").strip()
                fid = (data.get("id") or "").strip() or None
                stats = session.add_feedback(name, fkind, fid)
                if stats:
                    await ws.send_json({"type": "feedback_ack", "kind": fkind,
                                        "stats": stats["stats"]})
                    await session.broadcast_all({"type": "feedback", "stats": stats["stats"]})
                    alert = stats.get("alert")
                    if alert:
                        await session.broadcast_teachers({"type": "feedback_alert",
                                                          "kind": "confused", **alert})
                # 学生说"没听懂"的那句，直接进老师的待核对清单：
                # 学生听不清往往就是这句识别错了，比任何置信度都准的线索。
                if fkind == "confused" and fid:
                    blamed = session.find_item(fid)
                    if blamed and not blamed.get("corrected"):
                        blamed["needs_review"] = True
                        blamed["student_confused"] = blamed.get("student_confused", 0) + 1
                        session.touch()
                        await session.broadcast_teachers({
                            "type": "review_tip", "id": fid,
                            "text": blamed.get("display") or blamed.get("text") or "",
                            "by": name})
            elif kind in ("raise_hand", "lower_hand"):
                session.set_hand(name, kind == "raise_hand")
                await session.broadcast_all(session.roster_payload())
                await session.broadcast_teachers({
                    "type": "student_activity", "student": name,
                    "intent": "raise_hand" if kind == "raise_hand" else "lower_hand",
                })
            elif kind == "public_question":
                qtext = (data.get("text") or "").strip()[:120]
                if qtext:
                    q = {"id": f"w{len(session.wall) + 1}", "name": name, "text": qtext,
                         "t": round(session.clock, 1), "resolved": False}
                    session.wall.append(q)
                    member = session.members.get(name)
                    if member:
                        member["asked"] += 1
                    await session.broadcast_all({"type": "wall", "action": "add", "item": q})
                    await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "ask"})
                    await session.broadcast_teachers(session.roster_payload())
            elif kind == "command":
                text = (data.get("text") or "").strip()
                payload = await handle_command(session, name, deps.ENGINE, text)
                await ws.send_json(payload)
            elif kind == "mark":
                last = session.last_meaningful()
                q = session.add_question((last["display"] if last else "课堂标记")[:60], source="student")
                await ws.send_json({"type": "answer", "text": f"已加入疑问清单：{q['text']}", "anchor": last["id"] if last else None})
                await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "mark"})
            elif kind == "sync":
                await ws.send_json({"type": "sync_state", "snapshot": session.snapshot(),
                                    "items": [session.public_item(it) for it in session.items],
                                    "todos": session.todos,
                                    "glossary": session.glossary, "questions": session.questions,
                                    "digest": session.digest, "feedback": session.feedback_stats(),
                                    "classworks": session.classworks[-5:],
                                    "rollcall": session.rollcall_view(name),
                                    "lang": session.lang,
                                    "closing": session.ensure_closing(),
                                    "recording": session.recording})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        guard.release(ip, code, name)
        if session.students.get(name) is ws:
            session.students.pop(name, None)
            session.leave(name)
            await session.broadcast_teachers({"type": "student_activity", "student": name, "intent": "leave"})
            await session.broadcast_teachers(session.roster_payload())
            await session.broadcast_students(session.roster_payload())
