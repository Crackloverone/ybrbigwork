"""双通道音频管线：老师侧连续识别 + 学生侧按住说话。

这一层是"课堂可用"和"课堂演示"的分界，三件事必须做对：
1) 断句跟着语气走，而不是一刀 430ms；
2) 已经上屏的字不再跳——稳定前缀提交；
3) 每一句都带"这句可能听错了"的信号，老师一点就能改。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np

from . import audio_health, classwork, commands, knowledge, textproc, translate
from .asr.streaming import make_stream
from .config import (
    ADAPTIVE_HANGOVER,
    COMMAND_HANGOVER_MS,
    CONF_LOW,
    FAST_HANGOVER_MS,
    FAST_PARTIAL_MS,
    FAST_SPEECH_CPS,
    FAST_SPEECH_EXTEND_MS,
    FRAME_SIZE,
    HANGOVER_EXTEND_MS,
    HANGOVER_MAX_MS,
    HANGOVER_MIN_MS,
    HANGOVER_SHRINK_MS,
    LECTURE_HANGOVER_MS,
    LONG_SPEECH_HANGOVER_MS,
    LONG_SPEECH_MS,
    MAX_SEGMENT_MS,
    MIN_SPEECH_MS,
    PARTIAL_INTERVAL_MS,
    SAMPLE_RATE,
    SILENCE_HANGOVER_MS,
    SPEAKER_MIN_MS,
    STREAM_COMMIT_MIN,
    STREAM_FIRST_MS,
    STREAM_STEP_MS,
    TALK_GATE_TAIL_MS,
    VAD_INIT_NOISE,
    VAD_MIN_THRESHOLD,
    VAD_NOISE_RATIO,
)
from .store import Session


class EnergyVAD:
    """自适应能量端点检测：比固定阈值抗空调/风扇底噪。"""

    def __init__(self) -> None:
        self.noise = VAD_INIT_NOISE
        self.threshold = max(VAD_MIN_THRESHOLD, self.noise * VAD_NOISE_RATIO)

    def speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        if rms < self.threshold:
            self.noise = 0.98 * self.noise + 0.02 * rms
            self.threshold = max(VAD_MIN_THRESHOLD, self.noise * VAD_NOISE_RATIO)
        return rms >= self.threshold


def _bump(session: Session, key: str, n: int = 1) -> None:
    session.metrics[key] = session.metrics.get(key, 0) + n


def build_item(
    session: Session,
    text: str,
    t0: float,
    t1: float,
    speaker: str,
    record_question: bool = True,
    conf: float = 1.0,
    suspect: list[dict[str, Any]] | None = None,
    audio_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把一个识别结果加工成"学生能读的条目"，并沉淀进知识库。"""
    corrected = textproc.correct_with_hotwords(textproc.clean_display(text), session.hotwords)
    # 逆文本规整：百分之二十 → 20%，三点五 → 3.5；宁可少转也不乱转
    cleaned = textproc.soft_punctuate(textproc.itn(corrected))
    if len(cleaned) < 2:
        return {}

    redacted, masked = textproc.privacy_check(cleaned)
    kinds, importance = textproc.classify(cleaned)
    bullet = textproc.compress(cleaned, kinds)
    terms = textproc.extract_terms(cleaned, session.hotwords)

    if speaker == "师" and textproc.is_question(cleaned):
        speaker = "生"

    spans = list(suspect or [])
    low_conf = conf < CONF_LOW
    item = {
        "id": session.next_id(),
        "t0": round(t0, 1),
        "t1": round(t1, 1),
        "time": knowledge.fmt_time(t0),
        "text": cleaned,
        "bullet": bullet,
        "kinds": kinds,
        "importance": importance,
        "speaker": speaker,
        "redacted": redacted,
        "display": "（该句涉及个人信息，已按隐私策略过滤）" if redacted else cleaned,
        "terms": terms,
        "new_terms": [],
        "conf": round(conf, 2),
        "low_conf": low_conf,
        "suspect": spans,
        # 有待核对的地方：老师端会标一个"待核对"，发布作业/纪要前能先看一眼
        "needs_review": bool(spans) or low_conf,
    }
    if audio_ref and not redacted:
        item["audio"] = audio_ref
    session.add_item(item)

    if redacted:
        session.metrics["privacy_dropped"] += 1
    if low_conf:
        _bump(session, "low_conf_items")
    # "这段不记录"时，只上屏，不沉淀：不漏进笔记，也不进术语/待办/疑问清单
    if session.recording:
        if terms:
            item["new_terms"] = knowledge.upsert_glossary(session.glossary, terms, item)
        if "homework" in kinds and "作业" in cleaned:
            # 能识别成"待确认作业"的，先别进学生待办：老师发布后才算数
            if classwork.detect_kind(cleaned)[0] != "homework":
                session.add_todo(bullet, "homework")
        if "exam" in kinds:
            session.add_todo(bullet, "exam")
        if speaker == "生" and record_question:
            session.add_question(cleaned, source="class")
    return item


class TeacherChannel:
    """老师侧：麦克风常开，VAD 切句，边说话边出字。"""

    def __init__(self, session: Session, engine: Any, verifier: Any = None) -> None:
        self.session = session
        self.engine = engine
        self.verifier = verifier
        self.vad = EnergyVAD()
        self.queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=80)
        self.verify_q: asyncio.Queue[tuple[dict[str, Any], np.ndarray]] = asyncio.Queue(maxsize=3)
        self.verify_task: asyncio.Task | None = None
        self.kp_q: asyncio.Queue[str] = asyncio.Queue(maxsize=24)
        self.kp_task: asyncio.Task | None = None
        self.seg: list[np.ndarray] = []
        self.stream: Any = None            # 本段的流对象（真流式或前缀解码）
        self.in_speech = False
        self.speech_ms = 0
        self.silence_ms = 0
        self.t0 = 0.0
        self.last_partial_ms = 0
        self.prev_partial = ""
        self.prev_commit = 0
        self.commit_len = 0
        self.partial_count = 0
        self.hangover_used = 0
        self.prev_scrolled = 0
        self.t_last_audio = 0.0
        self.pending_text = ""
        self.pending_t0 = 0.0
        self.task: asyncio.Task | None = None
        self.partial_task: asyncio.Task | None = None
        self.seg_token = 0
        self._alive = True
        # 默认就走低延迟档位：首字更早、切句更快；老师可一键关掉换取更整的句子
        self.hangover_ms = FAST_HANGOVER_MS
        self.partial_interval = STREAM_STEP_MS
        self.partial_after_ms = STREAM_FIRST_MS
        self.adaptive = ADAPTIVE_HANGOVER
        # 断句档位：讲课要"整句"，语音指令要"快"。讲课 560ms、指令 300ms。
        self.mode = "lecture"
        self.base_hangover = LECTURE_HANGOVER_MS
        # 首字指标：从 VAD 判定"开始说话"到第一个字上屏
        self.seg_start_wall = 0.0
        self.first_char_done = True

    def set_mode(self, mode: str) -> None:
        """讲课 / 指令两档：指令只有两三个字，等久了老师会以为没反应。"""
        if mode == "command":
            self.mode = "command"
            self.base_hangover = COMMAND_HANGOVER_MS
        else:
            self.mode = "lecture"
            self.base_hangover = LECTURE_HANGOVER_MS

    def tune(self, hangover: Any = None, partial: Any = None, fast: bool = False,
             adaptive: Any = None, mode: Any = None) -> dict[str, Any]:
        if fast:
            self.hangover_ms, self.partial_interval, self.partial_after_ms = (
                FAST_HANGOVER_MS, FAST_PARTIAL_MS, STREAM_FIRST_MS)
            self.base_hangover = FAST_HANGOVER_MS
        else:
            h = SILENCE_HANGOVER_MS if hangover is None else hangover
            p = PARTIAL_INTERVAL_MS if partial is None else partial
            for key, val, lo, hi in (("hangover_ms", h, 300, 900),
                                     ("partial_interval", p, 200, 800)):
                try:
                    v = int(val)
                except (TypeError, ValueError):
                    continue
                setattr(self, key, max(lo, min(hi, v)))
            # 实测把首字门槛压到 260ms 并不能更快（瓶颈在前缀解码本身），
            # 反而更费 CPU，这里保持 800/1200 两档。
            self.partial_after_ms = 800 if self.partial_interval <= 350 else 1200
            # 手动调过断句就按调的值走，"档位"跟着变，别被 560/300 覆盖回去
            self.base_hangover = self.hangover_ms
        if adaptive is not None:
            self.adaptive = bool(adaptive)
        if mode in ("lecture", "command"):
            self.set_mode(str(mode))
        return {"type": "tuned", "hangover": self.hangover_ms,
                "partial": self.partial_interval, "fast": self.partial_interval <= 350,
                "adaptive": self.adaptive, "mode": self.mode,
                "base": self.base_hangover}

    # ---------------------------------------------------------------- 入队
    def push(self, pcm: np.ndarray) -> None:
        self.t_last_audio = time.perf_counter()
        if self.queue.full():
            try:
                self.queue.get_nowait()      # 丢最旧，保证不落后
            except asyncio.QueueEmpty:
                pass
        self.queue.put_nowait(pcm)

    async def start(self) -> None:
        self.session.status = "live"
        self.task = asyncio.create_task(self._run())
        await self.session.broadcast_teachers({"type": "status", "live": True, "clock": self.session.clock})
        await self.session.broadcast_students({"type": "status", "live": True, "clock": self.session.clock})

    async def stop(self) -> None:
        self._alive = False
        for task in (self.task, self.verify_task, self.partial_task):
            if task:
                task.cancel()
        recorder = getattr(self.session, "audio_rec", None)
        if recorder is not None:
            recorder.close()
        self.session.status = "ended"
        self.session.ensure_closing()
        await self.session.broadcast_all({"type": "status", "live": False, "ended": True,
                                            "clock": self.session.clock})
        if self.session.closing:
            await self.session.broadcast_all({"type": "closing", "closing": self.session.closing})

    # ---------------------------------------------------------------- 自适应断句
    def next_hangover(self) -> int:
        """按"这句话说到哪儿了"决定还要等多久静音才算说完。

        - 尾巴是"因为/所以/也就是说"：多半没说完，多等一会儿，别把从句切碎；
        - 尾巴已经是句号/问号：赶紧收，学生等着看；
        - 已经讲了 6.5 秒：不再拖，尽快切，避免一条字幕挂太久；
        - 语速很快：说明还在连珠炮，稍微多等一点。
        """
        if not self.adaptive:
            return self.base_hangover
        ms = self.base_hangover
        tail = textproc.tail_hint(self.prev_partial)
        if tail == "extend":
            ms += HANGOVER_EXTEND_MS
        elif tail == "shrink":
            ms -= HANGOVER_SHRINK_MS
        if self.speech_ms >= LONG_SPEECH_MS:
            ms = min(ms, LONG_SPEECH_HANGOVER_MS)
        if self.speech_ms > 1200 and self.prev_partial:
            cps = len(self.prev_partial) / max(0.5, self.speech_ms / 1000)
            if cps >= FAST_SPEECH_CPS:
                ms += FAST_SPEECH_EXTEND_MS
        return int(max(HANGOVER_MIN_MS, min(HANGOVER_MAX_MS, ms)))

    # ---------------------------------------------------------------- 主循环
    async def _run(self) -> None:
        while self._alive:
            try:
                chunk = await asyncio.wait_for(self.queue.get(), timeout=0.8)
            except asyncio.TimeoutError:
                # 长时间没有新音频，把挂着的半句话吐出去
                if self.pending_text and time.perf_counter() - self.t_last_audio > 2.5:
                    await self._flush_pending()
                pace = self.session.pace_alert()
                if pace:
                    await self.session.broadcast_teachers(pace)
                continue
            if chunk.size == 0:
                continue
            if self.session.status != "live":
                continue
            dur = chunk.size / SAMPLE_RATE
            chunk_clock = self.session.clock
            self.session.clock += dur

            # 原声回放：只录老师通道，且"这段不记录"时绝不落盘
            recorder = getattr(self.session, "audio_rec", None)
            if recorder is not None and self.session.recording:
                recorder.write(chunk, chunk_clock)

            # 抢话仲裁：学生按住说话时，老师电脑的麦克风会把学生手机外放收进来。
            # 这一段按"静音"处理——当前这句自然收尾，学生的声音不会被算进讲课内容。
            gated = time.perf_counter() < getattr(self.session, "talk_gate_until", 0.0)
            if gated:
                self.session.metrics["gate_seconds"] = round(
                    self.session.metrics.get("gate_seconds", 0.0) + dur, 2)
                chunk = np.zeros_like(chunk)

            frames = [chunk[i : i + FRAME_SIZE] for i in range(0, chunk.size, FRAME_SIZE)]
            for frame in frames:
                if frame.size < FRAME_SIZE:
                    continue
                voiced = self.vad.speech(frame)
                if not self.in_speech:
                    if voiced:
                        self.in_speech = True
                        self.seg = [frame]
                        self.seg_token += 1
                        self.stream = make_stream(self.engine)
                        try:
                            self.stream.accept(frame)
                        except Exception:
                            self.stream = None
                        self.speech_ms = int(1000 * frame.size / SAMPLE_RATE)
                        self.silence_ms = 0
                        self.t0 = max(0.0, self.session.clock - dur)
                        self.last_partial_ms = 0
                        self.prev_partial = ""
                        self.prev_commit = 0
                        self.commit_len = 0
                        self.partial_count = 0
                        self.seg_start_wall = time.perf_counter()
                        self.first_char_done = False
                    continue

                self.seg.append(frame)
                if self.stream is not None:
                    try:
                        self.stream.accept(frame)
                    except Exception:
                        self.stream = None
                if voiced:
                    self.speech_ms += int(1000 * frame.size / SAMPLE_RATE)
                    self.silence_ms = 0
                else:
                    self.silence_ms += int(1000 * frame.size / SAMPLE_RATE)

                total_ms = self.speech_ms + self.silence_ms
                self.hangover_used = self.next_hangover()
                if self.silence_ms >= self.hangover_used or total_ms >= MAX_SEGMENT_MS:
                    await self._finalize()
                    continue

                if self.speech_ms >= self.partial_after_ms and total_ms - self.last_partial_ms >= self.partial_interval:
                    self.last_partial_ms = total_ms
                    # 已经接近句尾就别再排一次部分识别了，把 CPU 留给收尾那一刀
                    if self.silence_ms < 160:
                        self._schedule_partial()

    # ---------------------------------------------------------------- 输出
    async def _flush_pending(self) -> None:
        if not self.pending_text:
            return
        text, t0 = self.pending_text, self.pending_t0
        self.pending_text = ""
        item = build_item(self.session, text, t0, t0 + 2, "师")
        if item:
            await self._publish(item)

    def _audio_ref(self, t0: float, t1: float) -> dict[str, Any] | None:
        recorder = getattr(self.session, "audio_rec", None)
        if recorder is None:
            return None
        return recorder.clip_ref(t0, t1, self.session.code)

    async def _publish(self, item: dict[str, Any], audio: np.ndarray | None = None) -> None:
        """一条字幕出门前的最后加工：绑课件要点、增量推术语、刷摘要、排队做声纹。"""
        if self.session.recording:
            self.session.bind_item(item)
        await self.session.broadcast_item(item)
        # 低置信句：立刻推一条给老师端，让他知道哪句该看一眼
        if item.get("needs_review"):
            await self.session.broadcast_teachers({
                "type": "review_tip", "id": item["id"], "conf": item.get("conf"),
                "suspect": item.get("suspect") or [], "text": item.get("text") or "",
            })
        # 重点句后台润色：先规则压缩上屏，模型改好再原地更新；低重要度不占模型
        if self.session.recording and item.get("speaker") == "师" \
                and item.get("importance", 0) >= 2 and not item.get("redacted"):
            self._queue_keypoint(item)
        # 多语言字幕：只翻老师条目，后台排队，不阻塞字幕
        if self.session.lang in translate.LANGS:
            translate.enqueue(self.session, item)
        for term in item.get("new_terms") or []:
            await self.session.broadcast_all({"type": "term", "term": term})
        # 语音待办：作业 / 随堂测 / 点名先做成"待老师确认"的候选，绝不自动发
        if (self.session.recording and item.get("speaker") == "师"
                and not item.get("redacted")):
            candidate = classwork.create_candidate(
                self.session, item.get("text") or "",
                anchor=item.get("id") or "", anchor_t=item.get("t0") or 0,
                anchor_text=item.get("text") or "")
            if candidate:
                # 低置信的候选带上"待核对"，老师发布前会看到提示
                if item.get("needs_review"):
                    candidate["needs_review"] = True
                await self.session.broadcast_teachers({"type": "task_candidate", "task": candidate})
                asyncio.create_task(classwork.refine(self.session, candidate["id"]))
        digest = self.session.push_digest()
        if digest:
            await self.session.broadcast_all(digest)
        if item.get("importance", 0) >= 2 or item.get("redacted"):
            await self.session.broadcast_all({"type": "clock", "clock": round(self.session.clock, 1)})
        if (audio is not None and self.verifier is not None
                and audio.size >= SAMPLE_RATE * SPEAKER_MIN_MS / 1000):
            if self.verify_task is None or self.verify_task.done():
                self.verify_task = asyncio.create_task(self._verify_loop())
            # 只取中间 4 秒喂给声纹：足够判断音色，也别让声纹拖慢字幕
            audio = audio.copy()
            if audio.size > SAMPLE_RATE * 4:
                mid = audio.size // 2
                audio = audio[mid - SAMPLE_RATE * 2: mid + SAMPLE_RATE * 2]
            if self.verify_q.full():
                try:
                    self.verify_q.get_nowait()      # 丢最旧的，保证最新一句一定被判
                except asyncio.QueueEmpty:
                    pass
            try:
                self.verify_q.put_nowait((item["id"], audio))
            except asyncio.QueueFull:
                pass                        # 声纹是加分项，堵了就不做，不能拖慢字幕

    def _queue_keypoint(self, item: dict[str, Any]) -> None:
        """重点句润色队列：满了丢最旧，模型慢也不能反压字幕。"""
        if self.kp_q.full():
            try:
                self.kp_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self.kp_q.put_nowait(str(item.get("id") or ""))
        except asyncio.QueueFull:
            return
        if self.kp_task is None or self.kp_task.done():
            self.kp_task = asyncio.create_task(self._keypoint_loop())

    async def _keypoint_loop(self) -> None:
        while True:
            try:
                item_id = await asyncio.wait_for(self.kp_q.get(), timeout=30)
            except asyncio.TimeoutError:
                if self.kp_q.empty():
                    self.kp_task = None
                    return
                continue
            item = self.session.find_item(item_id)
            if not item or item.get("redacted") or item.get("keypoint_polish"):
                continue
            try:
                got = await asyncio.to_thread(
                    classwork.polish_keypoint, item.get("text") or "", item.get("kinds") or [])
            except Exception:                              # noqa: BLE001
                got = None
            if not got:
                continue
            item["bullet"] = got.text[:60]
            item["keypoint_polish"] = got.engine
            item["keypoint_polished_at"] = time.time()
            self.session.touch()
            await self.session.broadcast_item(item, update=True, reason="keypoint")

    async def _verify_loop(self) -> None:
        """声纹核验放到后台：句子先上屏，判定结果晚 1 秒补一个标签。"""
        while self._alive:
            try:
                item_id, audio = await asyncio.wait_for(self.verify_q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                res = await asyncio.to_thread(self.verifier.check3, audio)
            except Exception:
                continue
            self.session.metrics["voice_checked"] = self.session.metrics.get("voice_checked", 0) + 1
            if not res:
                continue
            role = res.get("role") or ("teacher" if res.get("same") else "unknown")
            self.session.speaker_role = role
            if role == "teacher":
                continue
            key = "speaker_multi" if role == "multi" else "speaker_unknown"
            self.session.metrics[key] = self.session.metrics.get(key, 0) + 1
            self.session.metrics["voice_flagged"] = self.session.metrics.get("voice_flagged", 0) + 1
            target = self.session.find_item(item_id)
            if not target or target.get("speaker") != "师":
                continue
            target["speaker"] = "他"
            label = "多人同时说话" if role == "multi" else "可能不是老师"
            target["voice"] = {"role": role, "sim": res.get("sim"),
                              "stability": res.get("stability"), "label": label}
            await self.session.broadcast_item(target, update=True, reason="voice")

    def _schedule_partial(self) -> None:
        """部分识别放到后台跑：上一次没算完就不再排队，音频循环继续切句。"""
        if self.stream is None:
            return
        if self.partial_task and not self.partial_task.done():
            return
        token = self.seg_token
        self.partial_task = asyncio.create_task(self._partial_worker(token))

    async def _partial_worker(self, token: int) -> None:
        stream = self.stream
        if stream is None:
            return
        try:
            detail = await asyncio.to_thread(stream.detail)
        except Exception:
            return
        # 算的时候这句已经收尾 / 已经换句了：结果作废，不能盖掉新句子
        if token != self.seg_token or not self.in_speech:
            return
        text = (detail.get("text") or "").strip()
        if not text:
            return
        text = textproc.correct_with_hotwords(textproc.clean_display(text), self.session.hotwords)
        if not text:
            return

        # 稳定前缀：两次解码都一样的开头才算"钉住"，学生看到的这部分不会再变
        lcp = textproc.common_prefix(self.prev_partial, text) if self.prev_partial else 0
        if self.prev_partial:
            prev_commit = self.commit_len
            if lcp >= STREAM_COMMIT_MIN:
                self.commit_len = max(self.commit_len, lcp)
            if self.commit_len < prev_commit:
                # 极少数情况：前面钉住的字被后一次解码推翻，退回去并记账
                self.commit_len = lcp
                _bump(self.session, "commit_retract")
            if self.commit_len:
                _bump(self.session, "committed_chars", self.commit_len - prev_commit)
        committed = text[: self.commit_len]
        tail = text[self.commit_len:]
        if self.prev_partial and text != self.prev_partial:
            _bump(self.session, "revisions")
            if tail != self.prev_partial[self.commit_len:]:
                _bump(self.session, "tail_edits")
        self.prev_partial = text
        self.prev_commit = self.commit_len
        self.partial_count += 1
        _bump(self.session, "partials")
        await self.session.broadcast_all({
            "type": "partial",
            "text": text,
            "committed": committed,
            "tail": tail,
            "stable_len": self.commit_len,
            "speaker": "师",
            "streaming": bool(getattr(stream, "streaming", False)),
        })
        # 首字指标：第一个非空局部结果广播出去，就算"学生看到第一个字"
        if not self.first_char_done and token == self.seg_token:
            self.first_char_done = True
            self.session.metrics.setdefault("first_char_ms", []).append(
                round((time.perf_counter() - self.seg_start_wall) * 1000))

    def _confidence(self, text: str, audio: np.ndarray) -> float:
        """没有 softmax 概率时的置信度：前缀稳定度 + 前后解码一致度 + 声学质量。"""
        agreement = min(1.0, self.commit_len / max(1, len(text)))
        consistency = textproc.ratio(self.prev_partial, text) if self.prev_partial else 0.55
        health = audio_health.stream_health(audio, self.vad.noise)
        quality = {"ok": 1.0, "low": 0.62, "quiet": 0.45, "clip": 0.5, "idle": 0.7}.get(
            health.get("state") or "ok", 0.8)
        conf = 0.45 * agreement + 0.30 * consistency + 0.25 * quality
        if len(text) <= 4:
            conf -= 0.05
        return max(0.30, min(0.99, conf))

    async def _finalize(self) -> None:
        audio = np.concatenate(self.seg) if self.seg else np.zeros(0, dtype=np.float32)
        t_arrival = self.t_last_audio          # 触发收尾的这块音频入队时刻
        speech_ms = self.speech_ms
        t0 = self.t0
        stream = self.stream
        self.seg, self.in_speech, self.speech_ms = [], False, 0
        self.stream = None
        self.seg_token += 1          # 让还在跑的部分识别作废
        self.silence_ms = 0
        if speech_ms < MIN_SPEECH_MS or audio.size == 0:
            return
        detail: dict[str, Any] = {}
        if stream is not None:
            try:
                detail = await asyncio.to_thread(stream.final)
            except Exception:
                detail = {}
        text = (detail.get("text") or "").strip()
        if not text and self.engine is not None:
            try:
                text = await asyncio.to_thread(self.engine.decode, audio)
            except Exception:
                return
        if not text.strip():
            return
        text = text.strip()
        # 太短的碎片（"注意""好"）先挂着，等下一句拼起来；否则学生会看到只有半句的条目
        if self.pending_text:
            text = f"{self.pending_text}，{text}"
            t0 = self.pending_t0
            self.pending_text = ""
        elif len(text) < 6:
            self.pending_text = text
            self.pending_t0 = t0
            return

        conf = self._confidence(text, audio)
        # 逐字能量只在"原始解码文本"和"最终文本"长度一致时才能对齐，否则不用这条线索
        cleaned_now = textproc.itn(textproc.clean_display(text))
        energies = detail.get("energies") or []
        per_char: list[float] = []
        if energies and len(cleaned_now) == len(text.strip()):
            per_char = textproc.energy_per_char(
                cleaned_now, detail.get("tokens") or [], energies)
        suspect = textproc.suspect_spans(cleaned_now, self.session.hotwords, per_char)
        item = build_item(self.session, text, t0, self.session.clock, "师",
                          conf=conf, suspect=suspect, audio_ref=self._audio_ref(t0, self.session.clock))
        if not item:
            return
        latency = (time.perf_counter() - t_arrival) * 1000
        self.session.metrics["latency_ms"].append(round(latency))
        self.session.metrics.setdefault("hangover_ms", []).append(self.hangover_used)
        await self._publish(item, audio)


async def handle_command(
    session: Session,
    student: str,
    engine: Any,
    text: str,
) -> dict[str, Any]:
    """处理学生低声指令：说了一句话，系统只回给他一个人。"""
    intent, conf = commands.classify_command(text)
    payload: dict[str, Any] = {"type": "hear", "text": text, "intent": intent}

    if intent == "repeat":
        last = session.last_meaningful()
        if last:
            payload.update({"type": "answer", "text": f"{last['time']}：{last['display']}",
                            "anchor": last["id"], "t": last["t0"]})
        else:
            payload.update({"type": "answer", "text": "老师还没开始讲。"})
    elif intent == "explain":
        ans = knowledge.answer_question(text, session.items, session.glossary)
        payload.update({"type": "answer", "text": ans["text"], "anchor": ans["anchor"], "t": ans["t"]})
    elif intent == "mark":
        last = session.last_meaningful()
        q = session.add_question((last["display"] if last else text)[:60], source="student")
        payload.update({"type": "answer", "text": f"已记下你的疑问（{knowledge.fmt_time(q['t'])}）：{q['text']}",
                        "anchor": last["id"] if last else None})
    elif intent == "slower":
        payload.update({"type": "answer", "text": commands.REPLY["slower"]})
        payload.update({"type": "mode", "mode": "compact"})
    elif intent == "todo":
        payload.update({"type": "answer", "text": commands.REPLY["todo"], "todos": session.todos})
    elif intent == "note":
        payload.update({"type": "answer", "text": commands.REPLY["note"]})
    else:
        if conf < 0.5:
            payload.update({"type": "answer", "text": commands.HINTS})
        else:
            payload.update({"type": "answer", "text": commands.HINTS})

    ok = intent != "unknown" and conf >= 0.5
    session.metrics["commands_ok" if ok else "commands_fail"] += 1
    return payload
