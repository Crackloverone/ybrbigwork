"""实时课堂房间与双遍流式语音管线（零阻塞事件循环 + 关系库实时持久化）。"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import numpy as np
from fastapi import WebSocket

from ..config import (
    FAST_HANGOVER_MS,
    FRAME_SIZE,
    MAX_SEGMENT_MS,
    MIN_SPEECH_MS,
    SAMPLE_RATE,
    SILENCE_HANGOVER_MS,
    STREAM_COMMIT_MIN,
    STREAM_FIRST_MS,
    STREAM_STEP_MS,
    TWO_PASS_ENABLED,
)
from ..db import db_conn, jdumps, jloads, new_id
from ..intelligence import capture, retrieval, synthesizer, text_nlp
from .asr import ENGINE
from .audio_store import AudioRecorder
from .speaker import TeacherVoiceGuard
from .vad import PreRollBuffer, create_vad

_PUNCT_STRIP = re.compile(r"[\s，。、；;：:！!？?…—\-·,.()（）\[\]【】\"'“”‘’]+")


def _bare(s: str) -> str:
    return _PUNCT_STRIP.sub("", (s or "").lower())


class LiveRoom:
    """一个正在进行（或已开启）的课堂实时状态与 WebSocket 广播中心。"""

    def __init__(self, session_row: dict[str, Any]) -> None:
        self.session_id: str = session_row["id"]
        self.code: str = session_row["code"]
        self.class_id: str = session_row["class_id"]
        self.course_id: str = session_row["course_id"]
        self.teacher_id: str = session_row["teacher_id"]
        self.title: str = session_row["title"]
        self.kind: str = session_row["kind"]
        self.status: str = session_row["status"]
        self.checkin_open: bool = bool(session_row["checkin_open"])
        self.recording: bool = bool(session_row["recording"])
        self.clock: float = float(session_row["duration_sec"] or 0.0)
        self.hotwords: list[str] = jloads(session_row.get("hotwords_json"), [])
        self.metrics: dict[str, Any] = jloads(session_row.get("metrics_json"), {})
        self.metrics.setdefault("first_char_ms", [])
        self.metrics.setdefault("latency_ms", [])
        self.metrics.setdefault("partials", 0)
        self.metrics.setdefault("rescore_checked", 0)
        self.metrics.setdefault("rescore_changed", 0)
        self.metrics.setdefault("csc_fixed", 0)
        self.metrics.setdefault("privacy_dropped", 0)

        self.teacher_sockets: set[WebSocket] = set()
        self.student_sockets: dict[str, WebSocket] = {}   # user_id -> ws
        self.online_students: dict[str, dict[str, Any]] = {}  # user_id -> {id, name, hand, invited}
        self.live_owner: WebSocket | None = None
        self.talk_gate_until: float = 0.0
        self.active_quiz: dict[str, Any] | None = None
        self.announces: list[dict[str, Any]] = []
        self.feedback_counts: dict[str, int] = {"understood": 0, "confused": 0, "repeat": 0}
        self.voice_guard = TeacherVoiceGuard(teacher_id=self.teacher_id, class_id=self.class_id)
        self.recorder: AudioRecorder | None = None
        self.pipeline: TeacherAudioPipeline | None = None
        self._seq: int = self._load_max_seq()

    def _load_max_seq(self) -> int:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM transcript_items WHERE session_id=?",
                (self.session_id,),
            ).fetchone()
        return int(row["m"]) if row else 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def roster_names(self) -> list[str]:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT student_name FROM attendance_records WHERE session_id=?",
                (self.session_id,),
            ).fetchall()
        names = [r["student_name"] for r in rows]
        for s in self.online_students.values():
            if s["name"] not in names:
                names.append(s["name"])
        return names

    def attendance_snapshot(self) -> dict[str, Any]:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT student_id, student_name, status, note, checked_at "
                "FROM attendance_records WHERE session_id=? ORDER BY student_name",
                (self.session_id,),
            ).fetchall()
        records = [dict(r) for r in rows]
        total = len(records)
        checked = sum(1 for r in records if r["status"] in ("present", "late"))
        leave = sum(1 for r in records if r["status"] == "leave")
        return {
            "open": self.checkin_open,
            "total": total,
            "checked": checked,
            "leave": leave,
            "rate": round(100 * checked / total) if total else 0,
            "records": records,
        }

    def metrics_summary(self) -> dict[str, Any]:
        fc = self.metrics.get("first_char_ms") or []
        lat = self.metrics.get("latency_ms") or []
        p50_fc = int(np.median(fc)) if fc else 0
        p50_lat = int(np.median(lat)) if lat else 0
        return {
            "first_char_p50_ms": p50_fc,
            "final_p50_ms": p50_lat,
            "partials": int(self.metrics.get("partials") or 0),
            "rescore_checked": int(self.metrics.get("rescore_checked") or 0),
            "rescore_changed": int(self.metrics.get("rescore_changed") or 0),
            "csc_fixed": int(self.metrics.get("csc_fixed") or 0),
            "privacy_dropped": int(self.metrics.get("privacy_dropped") or 0),
            "hotword_count": len(self.hotwords),
        }

    def persist_state(self) -> None:
        with db_conn() as conn:
            conn.execute(
                "UPDATE sessions SET status=?, checkin_open=?, recording=?, duration_sec=?, "
                "hotwords_json=?, metrics_json=?, ended_at=CASE WHEN ?='ended' AND ended_at IS NULL THEN ? ELSE ended_at END "
                "WHERE id=?",
                (
                    self.status, int(self.checkin_open), int(self.recording), round(self.clock, 1),
                    jdumps(self.hotwords), jdumps(self.metrics_summary()),
                    self.status, time.time(), self.session_id,
                ),
            )

    async def broadcast_teachers(self, msg: dict[str, Any]) -> None:
        dead = []
        for ws in list(self.teacher_sockets):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.teacher_sockets.discard(ws)

    async def broadcast_students(self, msg: dict[str, Any]) -> None:
        dead = []
        for uid, ws in list(self.student_sockets.items()):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(uid)
        for uid in dead:
            self.student_sockets.pop(uid, None)
            self.online_students.pop(uid, None)

    async def broadcast_all(self, msg: dict[str, Any]) -> None:
        await asyncio.gather(self.broadcast_teachers(msg), self.broadcast_students(msg), return_exceptions=True)

    async def broadcast_item(self, item: dict[str, Any], update: bool = False, reason: str = "") -> None:
        evt = "item_update" if update else "item"
        await self.broadcast_teachers({"type": evt, "item": item, "reason": reason})
        pub = dict(item)
        if pub.get("redacted"):
            pub["text"] = "（该句涉及个人信息，已按隐私策略过滤）"
            pub["bullet"] = ""
        await self.broadcast_students({"type": evt, "item": pub, "reason": reason})

    def save_item(self, text: str, t0: float, t1: float, speaker: str = "师",
                  conf: float = 0.9, rescore: str = "") -> dict[str, Any] | None:
        corrected = text_nlp.correct_with_hotwords(text.strip(), self.hotwords)
        cleaned = text_nlp.itn(corrected).strip()
        if len(cleaned) < 2:
            return None
        redacted = text_nlp.privacy_check(cleaned)
        kinds, importance = text_nlp.classify(cleaned)
        bullet = text_nlp.compress(cleaned)
        if speaker == "师" and text_nlp.is_question_sentence(cleaned):
            speaker = "生"
        suspect = text_nlp.suspect_spans(cleaned, self.hotwords)
        # 轻量知识库命中提示（重要句做一次毫秒级检索）
        kb_hit: dict[str, Any] = {}
        if importance >= 2 and not redacted and self.course_id:
            hits = retrieval.search_course_knowledge(self.course_id, cleaned, top_k=1)
            if hits and hits[0]["score"] >= 0.52:
                kb_hit = {"title": hits[0]["title"], "score": hits[0]["score"], "snippet": hits[0]["text"][:100]}

        item_id = new_id("it")
        seq = self.next_seq()
        now = time.time()
        item = {
            "id": item_id, "session_id": self.session_id, "seq": seq,
            "t0": round(t0, 1), "t1": round(t1, 1), "time": text_nlp.fmt_time(t0),
            "speaker": speaker, "text": cleaned, "bullet": bullet,
            "kinds": kinds, "importance": importance, "conf": round(conf, 2),
            "rescore": rescore, "redacted": redacted, "corrected": False,
            "suspect": suspect, "kb_hit": kb_hit, "created_at": now,
        }
        if redacted:
            self.metrics["privacy_dropped"] = self.metrics.get("privacy_dropped", 0) + 1
        if self.recording:
            with db_conn() as conn:
                conn.execute(
                    "INSERT INTO transcript_items (id, session_id, seq, t0, t1, speaker, text, bullet, "
                    "kinds_json, importance, conf, rescore, redacted, corrected, suspect_json, kb_hit_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                    (
                        item_id, self.session_id, seq, item["t0"], item["t1"], speaker, cleaned, bullet,
                        jdumps(kinds), importance, item["conf"], rescore, int(redacted),
                        jdumps(suspect), jdumps(kb_hit), now,
                    ),
                )
        return item

    def create_captured_task(self, raw_text: str, anchor_item_id: str = "", anchor_t0: float = 0.0) -> dict[str, Any] | None:
        # 滑窗上下文拼接：若老师在上一句说“最后布置作业”停顿后下一句才说具体题目，自动拼合两句形成完整任务
        candidate_text = (raw_text or "").strip()
        with db_conn() as conn:
            prev = conn.execute(
                "SELECT text, t0 FROM transcript_items WHERE session_id=? AND speaker='师' AND id<>? "
                "ORDER BY seq DESC LIMIT 1",
                (self.session_id, anchor_item_id or ""),
            ).fetchone()
        if prev and abs(anchor_t0 - float(prev["t0"] or 0)) <= 12.0:
            prev_txt = str(prev["text"] or "").strip()
            if len(prev_txt) <= 18 and any(k in prev_txt for k in ("作业", "随堂", "练习", "小测", "点名")):
                if prev_txt not in candidate_text:
                    candidate_text = f"{prev_txt}，{candidate_text}"
        hit = capture.detect_task(candidate_text, self.roster_names())
        if not hit:
            return None
        # 去重：最近 5 条同类型相似句子不重复抓
        with db_conn() as conn:
            recent = conn.execute(
                "SELECT id, raw_text FROM captured_tasks WHERE session_id=? AND kind=? AND status IN ('pending','published') "
                "ORDER BY created_at DESC LIMIT 5",
                (self.session_id, hit["kind"]),
            ).fetchall()
            if any(text_nlp.ratio(r["raw_text"], candidate_text) >= 0.72 or (len(r["raw_text"]) >= 4 and r["raw_text"] in candidate_text) for r in recent):
                # 若新句补全了更长的上下文，原地更新已有 pending 任务正文
                for r in recent:
                    if len(candidate_text) > len(r["raw_text"]) + 4 and r["raw_text"] in candidate_text:
                        conn.execute(
                            "UPDATE captured_tasks SET raw_text=?, polished_text=?, due_text=?, due_date=? WHERE id=? AND status='pending'",
                            (candidate_text[:200], hit["text"], hit["due_text"], hit["due_date"], r["id"]),
                        )
                return None
            tid = new_id("tk")
            now = time.time()
            conn.execute(
                "INSERT INTO captured_tasks (id, session_id, kind, title, raw_text, polished_text, due_text, due_date, "
                "targets_json, status, polish_engine, anchor_item_id, anchor_t0, assignment_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'local', ?, ?, '', ?)",
                (
                    tid, self.session_id, hit["kind"], hit["title"], candidate_text[:200], hit["text"],
                    hit["due_text"], hit["due_date"], jdumps(hit["targets"]),
                    anchor_item_id, round(anchor_t0, 1), now,
                ),
            )
        return {
            "id": tid, "session_id": self.session_id, "kind": hit["kind"], "title": hit["title"],
            "raw_text": candidate_text[:200], "polished_text": hit["text"],
            "due_text": hit["due_text"], "due_date": hit["due_date"],
            "targets": hit["targets"], "status": "pending", "polish_engine": "local",
            "anchor_item_id": anchor_item_id, "anchor_t0": round(anchor_t0, 1),
            "anchor_time": text_nlp.fmt_time(anchor_t0), "created_at": now,
        }


class TeacherAudioPipeline:
    """老师侧常开双遍流式语音识别管线：Silero VAD + 280ms 前卷 + 稳定前缀 + 异步 SenseVoice+CSC 精校。"""

    def __init__(self, room: LiveRoom) -> None:
        self.room = room
        self.vad = create_vad()
        self.preroll = PreRollBuffer()
        self.queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=100)
        self.rescore_q: asyncio.Queue[tuple[str, str, np.ndarray]] = asyncio.Queue(maxsize=16)
        self.verify_q: asyncio.Queue[tuple[str, np.ndarray]] = asyncio.Queue(maxsize=4)
        self._alive = False
        self._run_task: asyncio.Task | None = None
        self._partial_task: asyncio.Task | None = None
        self._rescore_task: asyncio.Task | None = None
        self._verify_task: asyncio.Task | None = None

        self.in_speech = False
        self.seg: list[np.ndarray] = []
        self.stream: Any = None
        self.seg_token = 0
        self.speech_ms = 0
        self.silence_ms = 0
        self.t0 = 0.0
        self.last_partial_ms = 0
        self.prev_partial = ""
        self.commit_len = 0
        self.seg_start_wall = 0.0
        self.first_char_done = True
        self.t_last_audio = 0.0
        self.fast_mode = True
        self.base_hangover = FAST_HANGOVER_MS

    def push(self, pcm: np.ndarray) -> None:
        self.t_last_audio = time.perf_counter()
        if self.queue.full():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.queue.put_nowait(pcm)

    async def start(self) -> None:
        if self.room.status == "ended":
            return
        self.room.status = "live"
        if self.room.recorder is None:
            self.room.recorder = AudioRecorder(self.room.code)
        self.room.persist_state()
        if not self._alive:
            self._alive = True
            self._run_task = asyncio.create_task(self._loop())
        await self.room.broadcast_all({"type": "status", "status": "live", "clock": round(self.room.clock, 1)})

    async def pause(self) -> None:
        if self.room.status == "ended":
            return
        self.room.status = "paused"
        self.in_speech = False
        self.seg = []
        self.stream = None
        self.speech_ms = 0
        self.silence_ms = 0
        self.preroll.clear()
        self.room.persist_state()
        await self.room.broadcast_all({"type": "status", "status": "paused", "clock": round(self.room.clock, 1)})

    async def stop(self) -> None:
        self._alive = False
        for t in (self._run_task, self._partial_task, self._verify_task):
            if t and not t.done():
                t.cancel()
        if self._rescore_task and not self._rescore_task.done():
            try:
                await asyncio.wait_for(self.rescore_q.join(), timeout=3.0)
            except Exception:
                pass
            self._rescore_task.cancel()
        if self.room.recorder:
            self.room.recorder.close()
            self.room.recorder = None
        self.room.status = "ended"
        self.room.checkin_open = False
        self.room.persist_state()
        await self.room.broadcast_all({
            "type": "status", "status": "ended", "clock": round(self.room.clock, 1),
            "metrics": self.room.metrics_summary(),
        })
        # 下课后台自动执行知识库匹配 + 本地/API 摘要与思维导图合成
        asyncio.create_task(self._post_class_synthesize())

    async def _post_class_synthesize(self) -> None:
        try:
            res = await asyncio.to_thread(synthesizer.synthesize_session, self.room.session_id, True)
            await self.room.broadcast_all({
                "type": "content_ready",
                "code": self.room.code,
                "summary": res.get("summary"),
                "mindmap": res.get("mindmap"),
            })
        except Exception as exc:
            print(f"[课后合成] 失败：{exc}")

    def _next_hangover(self) -> int:
        ms = FAST_HANGOVER_MS if self.fast_mode else SILENCE_HANGOVER_MS
        hint = text_nlp.tail_hint(self.prev_partial)
        if hint == "extend":
            ms += 180
        elif hint == "shrink":
            ms -= 150
        if self.speech_ms >= 6500:
            ms = min(ms, 280)
        return max(220, min(950, ms))

    async def _loop(self) -> None:
        last_save = time.perf_counter()
        while self._alive:
            try:
                chunk = await asyncio.wait_for(self.queue.get(), timeout=0.6)
            except asyncio.TimeoutError:
                if time.perf_counter() - last_save >= 5.0:
                    self.room.persist_state()
                    last_save = time.perf_counter()
                continue
            if chunk.size == 0 or self.room.status != "live":
                continue
            dur = chunk.size / SAMPLE_RATE
            self.room.clock += dur
            if self.room.recorder and self.room.recording:
                self.room.recorder.write(chunk)
            # 抢话仲裁：学生按住说话时老师通道暂缓
            if time.perf_counter() < self.room.talk_gate_until:
                chunk = np.zeros_like(chunk)

            for i in range(0, chunk.size, FRAME_SIZE):
                frame = chunk[i:i + FRAME_SIZE]
                if frame.size < FRAME_SIZE:
                    continue
                voiced = self.vad.is_speech(frame)
                if not self.in_speech:
                    if voiced:
                        self.in_speech = True
                        lead = self.preroll.drain()
                        self.seg = lead + [frame]
                        self.seg_token += 1
                        self.stream = ENGINE.create_stream(self.room.hotwords)
                        for lf in self.seg:
                            self.stream.accept(lf)
                        self.speech_ms = int(1000 * frame.size / SAMPLE_RATE)
                        self.silence_ms = 0
                        self.t0 = max(0.0, self.room.clock - dur - sum(f.size for f in lead) / SAMPLE_RATE)
                        self.last_partial_ms = 0
                        self.prev_partial = ""
                        self.commit_len = 0
                        self.seg_start_wall = time.perf_counter()
                        self.first_char_done = False
                    else:
                        self.preroll.push(frame)
                    continue

                self.seg.append(frame)
                if self.stream is not None:
                    self.stream.accept(frame)
                if voiced:
                    self.speech_ms += int(1000 * frame.size / SAMPLE_RATE)
                    self.silence_ms = 0
                else:
                    self.silence_ms += int(1000 * frame.size / SAMPLE_RATE)

                total_ms = self.speech_ms + self.silence_ms
                if self.silence_ms >= self._next_hangover() or total_ms >= MAX_SEGMENT_MS:
                    await self._finalize()
                    continue

                if self.speech_ms >= STREAM_FIRST_MS and total_ms - self.last_partial_ms >= STREAM_STEP_MS:
                    self.last_partial_ms = total_ms
                    if self.silence_ms < 160:
                        self._schedule_partial()

    def _schedule_partial(self) -> None:
        if self.stream is None or (self._partial_task and not self._partial_task.done()):
            return
        self._partial_task = asyncio.create_task(self._partial_worker(self.seg_token))

    async def _partial_worker(self, token: int) -> None:
        stream = self.stream
        if stream is None:
            return
        try:
            text = await asyncio.to_thread(stream.partial)
        except Exception:
            return
        if token != self.seg_token or not self.in_speech or not text:
            return
        text = text_nlp.correct_with_hotwords(text, self.room.hotwords)
        lcp = text_nlp.common_prefix_len(self.prev_partial, text) if self.prev_partial else 0
        if self.prev_partial:
            if lcp >= STREAM_COMMIT_MIN:
                self.commit_len = max(self.commit_len, lcp)
            if self.commit_len > lcp:
                self.commit_len = lcp
        committed = text[:self.commit_len]
        tail = text[self.commit_len:]
        self.prev_partial = text
        self.room.metrics["partials"] = self.room.metrics.get("partials", 0) + 1
        await self.room.broadcast_all({
            "type": "partial",
            "text": text,
            "committed": committed,
            "tail": tail,
            "speaker": "师",
            "streaming": bool(stream.streaming),
        })
        if not self.first_char_done and token == self.seg_token:
            self.first_char_done = True
            self.room.metrics.setdefault("first_char_ms", []).append(
                round((time.perf_counter() - self.seg_start_wall) * 1000)
            )

    async def _finalize(self) -> None:
        audio = np.concatenate(self.seg) if self.seg else np.zeros(0, dtype=np.float32)
        t_arr = self.t_last_audio
        speech_ms = self.speech_ms
        t0 = self.t0
        stream = self.stream
        self.seg, self.in_speech, self.speech_ms, self.silence_ms = [], False, 0, 0
        self.stream = None
        self.seg_token += 1
        self.preroll.clear()
        if speech_ms < MIN_SPEECH_MS or audio.size == 0:
            return
        text = ""
        if stream is not None:
            try:
                text = await asyncio.to_thread(stream.final)
            except Exception:
                text = ""
        rescore = "pending" if (text and TWO_PASS_ENABLED and ENGINE.final_rec is not None) else ""
        if not text and ENGINE.final_rec is not None:
            text = await asyncio.to_thread(ENGINE.decode_offline, audio)
            rescore = "offline"
        if not text.strip():
            return

        conf = min(0.98, max(0.55, 0.5 + 0.45 * (self.commit_len / max(1, len(text)))))
        item = self.room.save_item(text, t0, self.room.clock, speaker="师", conf=conf, rescore=rescore)
        if not item:
            return
        self.room.metrics.setdefault("latency_ms", []).append(round((time.perf_counter() - t_arr) * 1000))
        await self.room.broadcast_item(item)
        await self.room.broadcast_teachers({"type": "metrics", "metrics": self.room.metrics_summary(), "clock": round(self.room.clock, 1)})

        # 实时语音任务捕获（作业/随堂练/点名，自动入库并后台 LLM 润色，等待教师手动确认发布）
        if self.room.recording and item["speaker"] == "师" and not item["redacted"]:
            task = self.room.create_captured_task(item["text"], item["id"], item["t0"])
            if task:
                await self.room.broadcast_teachers({"type": "task_captured", "task": task})
                asyncio.create_task(self._polish_task_async(task["id"], task["kind"], task["raw_text"], task["due_text"]))

        # 后台异步二遍精校（SenseVoice + 热词 + MacBERT4CSC），不阻塞下一句！
        if rescore == "pending":
            self._queue_rescore(item["id"], text, audio.copy())

        # 后台老师声纹核验
        if audio.size >= int(SAMPLE_RATE * 1.8):
            self._queue_verify(item["id"], audio.copy())

    async def _polish_task_async(self, task_id: str, kind: str, raw_text: str, due_text: str) -> None:
        got = await asyncio.to_thread(capture.polish_with_llm, kind, raw_text, due_text)
        with db_conn() as conn:
            conn.execute(
                "UPDATE captured_tasks SET title=?, polished_text=?, due_text=?, polish_engine=? WHERE id=? AND status='pending'",
                (got["title"], got["text"], got["due"], got["engine"], task_id),
            )
            row = conn.execute("SELECT * FROM captured_tasks WHERE id=?", (task_id,)).fetchone()
        if row:
            task = dict(row)
            task["targets"] = jloads(task.get("targets_json"), [])
            task["anchor_time"] = text_nlp.fmt_time(task.get("anchor_t0", 0))
            await self.room.broadcast_teachers({"type": "task_updated", "task": task})

    def _queue_rescore(self, item_id: str, first_text: str, audio: np.ndarray) -> None:
        if self.rescore_q.full():
            try:
                self.rescore_q.get_nowait()
                self.rescore_q.task_done()
            except asyncio.QueueEmpty:
                pass
        self.rescore_q.put_nowait((item_id, first_text, audio))
        if self._rescore_task is None or self._rescore_task.done():
            self._rescore_task = asyncio.create_task(self._rescore_loop())

    async def _rescore_loop(self) -> None:
        while True:
            try:
                item_id, first_text, audio = await asyncio.wait_for(self.rescore_q.get(), timeout=15.0)
            except asyncio.TimeoutError:
                if not self._alive or self.rescore_q.empty():
                    self._rescore_task = None
                    return
                continue
            try:
                second = await asyncio.to_thread(ENGINE.decode_offline, audio)
                final_text = first_text
                rescore = "agree"
                if second and second != first_text and text_nlp.ratio(_bare(first_text), _bare(second)) >= 0.40:
                    final_text = second
                    rescore = "changed"
                    self.room.metrics["rescore_changed"] = self.room.metrics.get("rescore_changed", 0) + 1
                self.room.metrics["rescore_checked"] = self.room.metrics.get("rescore_checked", 0) + 1

                if ENGINE.csc_ready and len(final_text) >= 6:
                    fixed, edits = await asyncio.to_thread(ENGINE.csc_correct, final_text)
                    if edits:
                        final_text = fixed
                        rescore = "changed"
                        self.room.metrics["csc_fixed"] = self.room.metrics.get("csc_fixed", 0) + len(edits)

                cleaned = text_nlp.itn(text_nlp.correct_with_hotwords(final_text, self.room.hotwords)).strip()
                if len(cleaned) < 2:
                    continue
                redacted = text_nlp.privacy_check(cleaned)
                kinds, importance = text_nlp.classify(cleaned)
                bullet = text_nlp.compress(cleaned)
                suspect = text_nlp.suspect_spans(cleaned, self.room.hotwords)

                with db_conn() as conn:
                    row = conn.execute("SELECT * FROM transcript_items WHERE id=?", (item_id,)).fetchone()
                    if not row or row["corrected"]:
                        continue
                    changed = cleaned != row["text"]
                    conn.execute(
                        "UPDATE transcript_items SET text=?, bullet=?, kinds_json=?, importance=?, "
                        "rescore=?, redacted=?, suspect_json=? WHERE id=?",
                        (cleaned, bullet, jdumps(kinds), max(int(row["importance"]), importance),
                         rescore, int(redacted), jdumps(suspect), item_id),
                    )
                    updated = conn.execute("SELECT * FROM transcript_items WHERE id=?", (item_id,)).fetchone()
                if updated and changed:
                    item_dict = {
                        "id": updated["id"], "session_id": updated["session_id"], "seq": updated["seq"],
                        "t0": updated["t0"], "t1": updated["t1"], "time": text_nlp.fmt_time(updated["t0"]),
                        "speaker": updated["speaker"], "text": updated["text"], "bullet": updated["bullet"],
                        "kinds": jloads(updated["kinds_json"], []), "importance": updated["importance"],
                        "conf": updated["conf"], "rescore": updated["rescore"],
                        "redacted": bool(updated["redacted"]), "corrected": bool(updated["corrected"]),
                        "suspect": jloads(updated["suspect_json"], []),
                        "kb_hit": jloads(updated["kb_hit_json"], {}),
                    }
                    await self.room.broadcast_item(item_dict, update=True, reason="rescore")
                    if self.room.recording and not redacted and item_dict["speaker"] == "师":
                        task = self.room.create_captured_task(cleaned, item_id, float(updated["t0"]))
                        if task:
                            await self.room.broadcast_teachers({"type": "task_captured", "task": task})
                            asyncio.create_task(self._polish_task_async(task["id"], task["kind"], task["raw_text"], task["due_text"]))
            except Exception:
                pass
            finally:
                self.rescore_q.task_done()

    def _queue_verify(self, item_id: str, audio: np.ndarray) -> None:
        if self.verify_q.full():
            try:
                self.verify_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.verify_q.put_nowait((item_id, audio))
        if self._verify_task is None or self._verify_task.done():
            self._verify_task = asyncio.create_task(self._verify_loop())

    async def _verify_loop(self) -> None:
        while self._alive:
            try:
                item_id, audio = await asyncio.wait_for(self.verify_q.get(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            res = await asyncio.to_thread(self.room.voice_guard.verify, audio)
            if not res or res.get("role") == "teacher":
                continue
            new_spk = "生" if res.get("role") == "student" else "他"
            with db_conn() as conn:
                conn.execute("UPDATE transcript_items SET speaker=? WHERE id=? AND speaker='师'", (new_spk, item_id))
                row = conn.execute("SELECT * FROM transcript_items WHERE id=?", (item_id,)).fetchone()
            if row:
                await self.room.broadcast_item({
                    "id": row["id"], "seq": row["seq"], "t0": row["t0"], "t1": row["t1"],
                    "time": text_nlp.fmt_time(row["t0"]), "speaker": row["speaker"],
                    "text": row["text"], "bullet": row["bullet"], "kinds": jloads(row["kinds_json"], []),
                    "importance": row["importance"], "conf": row["conf"], "rescore": row["rescore"],
                    "redacted": bool(row["redacted"]), "corrected": bool(row["corrected"]),
                    "suspect": jloads(row["suspect_json"], []), "kb_hit": jloads(row["kb_hit_json"], {}),
                }, update=True, reason="voice")


class RoomManager:
    """按课程码管理所有活跃课堂房间，冷启动自动按需从 SQLite 恢复。"""

    def __init__(self) -> None:
        self._rooms: dict[str, LiveRoom] = {}

    def get(self, code: str) -> LiveRoom | None:
        if code in self._rooms:
            return self._rooms[code]
        with db_conn() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE code=?", (code,)).fetchone()
        if not row:
            return None
        room = LiveRoom(dict(row))
        self._rooms[code] = room
        return room

    def active_count(self) -> int:
        return sum(1 for r in self._rooms.values() if r.status in ("live", "ready", "paused"))

    def all_rooms(self) -> list[LiveRoom]:
        return list(self._rooms.values())


ROOMS = RoomManager()
