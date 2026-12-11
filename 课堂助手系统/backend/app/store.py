"""会话状态与知识沉淀（课程码、条目、待办、疑问、术语、指标、笔记导出）。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import textproc
from .config import FEEDBACK_ALERT_N, FEEDBACK_RECENT
from .knowledge import digest_text, fmt_time


def fmt_time_abs(ts: float) -> str:
    """签到时间用墙钟（08:31），不用课堂内的 mm:ss。"""
    return time.strftime("%H:%M", time.localtime(ts))


@dataclass
class Session:
    code: str
    title: str
    teacher_token: str
    created_at: float = field(default_factory=time.time)
    status: str = "idle"            # idle | live | ended
    clock: float = 0.0              # 课堂时间（按音频时长推进，不是墙钟）
    hotwords: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    todos: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    glossary: dict[str, dict[str, Any]] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=lambda: {
        "segments": 0,
        "chars": 0,
        "revisions": 0,
        "privacy_dropped": 0,
        "latency_ms": [],
        "first_char_ms": [],
        "commands_ok": 0,
        "commands_fail": 0,
        "partials": 0,
        "voice_checked": 0,
        "voice_flagged": 0,
        "committed_chars": 0,
        "tail_edits": 0,
        "commit_retract": 0,
        "low_conf_items": 0,
        "corrections": 0,
        "hangover_ms": [],
        "gate_seconds": 0.0,
        "speaker_unknown": 0,
        "speaker_multi": 0,
        "capture_drops": 0,
    })
    students: dict[str, Any] = field(default_factory=dict)
    teacher_clients: list[Any] = field(default_factory=list)
    live_owner: Any = None                                            # 正在推流的那个老师连接
    members: dict[str, dict[str, Any]] = field(default_factory=dict)   # 班级花名册（含离线）
    announces: list[dict[str, Any]] = field(default_factory=list)      # 班级公告
    wall: list[dict[str, Any]] = field(default_factory=list)           # 公开提问墙
    quiz: dict[str, Any] | None = None                                 # 当前进行中的随堂测
    quiz_log: list[dict[str, Any]] = field(default_factory=list)       # 已结束的小测
    slide: dict[str, Any] | None = None                                # 当前课件页
    homework: list[dict[str, Any]] = field(default_factory=list)       # 课后作业
    tasks: list[dict[str, Any]] = field(default_factory=list)          # 语音识别到的待确认任务
    classworks: list[dict[str, Any]] = field(default_factory=list)     # 已发布的随堂练习（不是选择题）
    rollcall: dict[str, Any] | None = None                             # 当前点名 / 签到
    task_seq: int = 0
    seq: int = 0
    lang: str = "off"                                                  # off | en | ja
    closing: dict[str, Any] | None = None                              # 下课自动纪要

    # ---------------------------------------------------------- 班级/课程归属
    class_id: str = ""                              # 老课堂为空，表示“课程码即课堂”
    class_name: str = ""
    course_id: str = ""
    course_name: str = ""
    course_session_id: str = ""
    session_type: str = "lecture"                   # lecture | exam
    owner_id: str = ""                              # 创建这节课的教师账号
    attendance_open: bool = False                   # 签到是否开放（开课后进来的学生自动补进目标）
    ai_summary: dict[str, Any] | None = None        # 课后重点摘要（模型/规则）
    ai_mindmap: dict[str, Any] | None = None        # 课后思维导图（模型/规则）
    kb_refs: list[dict[str, Any]] = field(default_factory=list)  # 最近一次命中的知识库片段

    # ---------------------------------------------------------- 落盘
    courseware: list[dict[str, Any]] = field(default_factory=list)     # 导入的课件页
    updated_at: float = field(default_factory=time.time)
    dirty: bool = True                              # 有改动还没写进库

    def touch(self) -> None:
        """标记"这节课有改动"，由后台每两秒统一落盘，不阻塞字幕链路。"""
        self.dirty = True
        self.updated_at = time.time()

    # ---------------------------------------------------------- 课堂辅助
    digest: dict[str, Any] | None = None                # 滚动摘要条
    digest_clock: float = -1e9
    feedback: dict[str, dict[str, str]] = field(default_factory=dict)  # item_id -> {学生: 懂了|没懂|再说}
    feedback_order: list[str] = field(default_factory=list)
    marks: dict[str, list[str]] = field(default_factory=dict)          # 学生 -> 收藏的句子 id
    recording: bool = True                             # 是否留档（关掉后只显示、不写笔记）
    ephemeral: list[dict[str, Any]] = field(default_factory=list)      # 不留档期间的字幕（仅现场可见）
    slide_stats: dict[str, int] = field(default_factory=dict)          # "页-点" -> 命中句数
    last_key_clock: float = 0.0                        # 最近一次出现重点的课堂时间
    pace_hint_clock: float = -1e9

    # ---------------------------------------------------------- 语音链路状态
    talk_gate_until: float = 0.0                       # 学生发言期间，老师通道静音到这个时刻（perf_counter）
    teacher_profile: list[float] = field(default_factory=list)   # 课前 10 秒注册的老师声纹
    speaker_role: str = ""                             # 最近一次判定：teacher | unknown | multi
    capture: dict[str, Any] = field(default_factory=dict)        # 采集健康度：采样率/丢帧率/设备

    # ---------------------------------------------------------- 上课功能
    def start_quiz(self, question: str, options: list[str]) -> dict[str, Any]:
        q = {
            "id": f"z{len(self.quiz_log) + 1}",
            "question": question,
            "options": options,
            "votes": {},       # name -> index
            "state": "open",
            "t": round(self.clock, 1),
            "correct": None,
        }
        self.quiz = q
        return q

    def quiz_view(self) -> dict[str, Any]:
        q = self.quiz
        if not q:
            return {}
        counts = [0] * len(q["options"])
        for idx in q["votes"].values():
            if 0 <= idx < len(counts):
                counts[idx] += 1
        return {
            "id": q["id"],
            "question": q["question"],
            "options": q["options"],
            "counts": counts,
            "total": len(q["votes"]),
            "state": q["state"],
            "correct": q["correct"],
            "t": q["t"],
            "mine": None,
        }

    def cast_vote(self, name: str, idx: int) -> dict[str, Any] | None:
        q = self.quiz
        if not q or q["state"] != "open":
            return None
        if not (0 <= idx < len(q["options"])):
            return None
        q["votes"][name] = idx
        return self.quiz_view()

    def close_quiz(self, correct: int | None) -> dict[str, Any] | None:
        q = self.quiz
        if not q:
            return None
        q["state"] = "closed"
        q["correct"] = correct
        view = self.quiz_view()
        self.quiz_log.append({**q, "counts": view["counts"], "total": view["total"]})
        return view

    def set_slide(self, title: str, points: list[str], index: int) -> dict[str, Any]:
        self.slide = {
            "index": index,
            "title": title[:40],
            "points": [p[:60] for p in points[:6]],
            "t": round(self.clock, 1),
        }
        return self.slide

    def assign_homework(self, text: str, due: str = "", add_todo: bool = True,
                         due_date: str = "", anchor: str = "", anchor_t: float = 0.0,
                         anchor_text: str = "", task_id: str = "") -> dict[str, Any]:
        hw = {"id": f"h{len(self.homework) + 1}", "text": text[:120],
              "due": due[:20], "due_date": due_date[:10], "t": round(self.clock, 1),
              "anchor": anchor, "anchor_t": round(anchor_t, 1),
              "anchor_text": anchor_text[:120], "task_id": task_id}
        self.homework.append(hw)
        # 同一句作业在字幕流水线里可能已经进过待办，这里按相似度去重，别让学生看到两条
        if add_todo and not any(
            t["kind"] == "homework" and textproc.similarity(t["text"], text) >= 0.72
            for t in self.todos[-12:]
        ):
            self.add_todo(text[:60], "homework", anchor=anchor)
        return hw

    # ---------------------------------------------------------- 语音待办
    def add_task_candidate(self, kind: str, raw: str, text: str, title: str,
                           due: str = "", due_date: str = "", source: str = "voice",
                           confidence: float = 0.8, anchor: str = "",
                           anchor_t: float = 0.0, anchor_text: str = "") -> dict[str, Any]:
        self.task_seq += 1
        task = {
            "id": f"k{self.task_seq}",
            "kind": kind,
            "title": title[:18],
            "raw": raw[:160],
            "text": text[:120],
            "due": due[:20],
            "due_date": due_date[:10],
            "points": [],
            "source": source,
            "confidence": round(float(confidence), 2),
            "status": "pending",          # pending | published | ignored
            "polish": "local",
            "polish_state": "doing",
            "t": round(self.clock, 1),
            "created_at": time.time(),
            "published_at": None,
            "ref": "",
            "targets": [],
            "rollcall_mode": "all",
            "rollcall_unmatched": [],
            "anchor": anchor,
            "anchor_t": round(anchor_t, 1),
            "anchor_text": anchor_text[:120],
        }
        self.tasks.append(task)
        return task

    def find_task(self, task_id: str) -> dict[str, Any] | None:
        for t in reversed(self.tasks):
            if t["id"] == task_id:
                return t
        return None

    def publish_task(self, task_id: str, text: str = "", due: str = "") -> dict[str, Any] | None:
        task = self.find_task(task_id)
        if not task or task["status"] != "pending":
            return None
        final_text = (text or task["text"] or task["raw"]).strip()[:120]
        final_due = (due or task.get("due") or "").strip()[:20]
        if not final_text:
            return None
        task.update({"status": "published", "text": final_text, "due": final_due,
                     "published_at": time.time()})
        if not task.get("due_date") or (due and due.strip() != (task.get("due") or "")):
            try:
                from .classwork import extract_due_date
                task["due_date"] = extract_due_date(final_due or final_text)
            except Exception:                              # noqa: BLE001
                task["due_date"] = ""
        kind = task["kind"]
        if kind == "homework":
            hw = self.assign_homework(
                final_text, final_due, due_date=task.get("due_date") or "",
                anchor=task.get("anchor") or "", anchor_t=task.get("anchor_t") or 0,
                anchor_text=task.get("anchor_text") or "", task_id=task["id"])
            task["ref"] = hw["id"]
            return {"kind": "homework", "task": task, "item": hw}
        if kind == "quiz":
            cw = {"id": f"c{len(self.classworks) + 1}", "task_id": task["id"],
                  "kind": "quiz", "title": task["title"], "text": final_text,
                  "due": final_due, "due_date": task.get("due_date") or "",
                  "points": task.get("points") or [],
                  "anchor": task.get("anchor") or "", "anchor_t": task.get("anchor_t") or 0,
                  "anchor_text": task.get("anchor_text") or "",
                  "t": round(self.clock, 1), "ts": time.time()}
            self.classworks.append(cw)
            task["ref"] = cw["id"]
            return {"kind": "quiz", "task": task, "item": cw}
        if kind == "rollcall":
            targets = task.get("targets") if task.get("rollcall_mode") == "named" else None
            roll = self.start_rollcall(targets, anchor=task.get("anchor") or "",
                                       anchor_t=task.get("anchor_t") or 0,
                                       anchor_text=task.get("anchor_text") or "")
            task["ref"] = roll["id"]
            return {"kind": "rollcall", "task": task, "rollcall": roll}
        return None

    def ignore_task(self, task_id: str) -> dict[str, Any] | None:
        task = self.find_task(task_id)
        if task and task["status"] == "pending":
            task["status"] = "ignored"
            task["ignored_at"] = time.time()
            return task
        return None

    def start_rollcall(self, targets: list[str] | None = None, anchor: str = "",
                       anchor_t: float = 0.0, anchor_text: str = "",
                       open_attendance: bool = False) -> dict[str, Any]:
        if targets is None:
            targets = [n for n, m in self.members.items() if m.get("online")]
        names = []
        for n in targets:
            if n in self.members and n not in names:
                names.append(n)
        self.attendance_open = bool(open_attendance)
        self.rollcall = {
            "id": f"r{int(time.time()) % 10000}",
            "mode": "checkin",
            "state": "open",
            "targets": names,
            "checked": {},
            "status": {},       # name -> present/late/leave/absent
            "notes": {},        # name -> 请假原因等
            "t": round(self.clock, 1),
            "started_at": time.time(),
            "anchor": anchor,
            "anchor_t": round(anchor_t, 1),
            "anchor_text": anchor_text[:120],
        }
        return self.rollcall_view() or {}

    def rollcall_view(self, for_student: str | None = None) -> dict[str, Any] | None:
        r = self.rollcall
        if not r:
            return None
        checked = [{"name": n, "time": fmt_time_abs(ts)} for n, ts in r["checked"].items()]
        missing = [n for n in r["targets"] if n not in r["checked"]]
        status_map = r.get("status") or {}
        notes = r.get("notes") or {}
        view = {
            "id": r["id"],
            "mode": r.get("mode", "checkin"),
            "state": r["state"],
            "t": r.get("t", 0),
            "targets": r["targets"],
            "checked": checked,
            "missing": missing,
            "status": status_map,
            "notes": notes,
            "target_count": len(r["targets"]),
            "checked_count": len(checked),
            "mine": None,
            "anchor": r.get("anchor", ""),
            "anchor_t": r.get("anchor_t", 0),
            "anchor_text": r.get("anchor_text", ""),
        }
        if for_student is not None:
            view["mine"] = {
                "target": for_student in r["targets"],
                "checked": for_student in r["checked"],
                "time": fmt_time_abs(r["checked"][for_student]) if for_student in r["checked"] else "",
                "status": status_map.get(for_student, ""),
                "status_label": {"present": "已到", "late": "迟到", "leave": "请假",
                                 "absent": "缺勤"}.get(status_map.get(for_student, ""), ""),
                "note": notes.get(for_student, ""),
            }
        return view

    def check_in(self, name: str, roll_id: str) -> dict[str, Any] | None:
        r = self.rollcall
        if not r or r["state"] != "open" or r["id"] != roll_id:
            return None
        if name not in r["targets"]:
            return None
        r["checked"].setdefault(name, time.time())
        r.setdefault("status", {})[name] = "present"
        return self.rollcall_view(for_student=name)

    def mark_attendance(self, name: str, status: str, note: str = "") -> dict[str, Any] | None:
        r = self.rollcall
        if not r or name not in r["targets"]:
            return None
        if status not in {"present", "late", "leave", "absent"}:
            return None
        r.setdefault("status", {})[name] = status
        r.setdefault("notes", {})[name] = note[:80]
        if status in {"present", "late"}:
            r["checked"].setdefault(name, time.time())
        else:
            r["checked"].pop(name, None)
        return self.rollcall_view()

    def close_rollcall(self) -> dict[str, Any] | None:
        if not self.rollcall:
            return None
        self.rollcall["state"] = "closed"
        return self.rollcall_view()

    def attendance_rows(self) -> list[dict[str, Any]]:
        roll = self.rollcall
        rows = []
        for m in self.members.values():
            ts = (roll["checked"].get(m["name"]) if roll and m["name"] in roll["targets"] else None)
            status = ((roll.get("status") or {}).get(m["name"]) if roll else "") or ""
            if not status and ts:
                status = "present"
            if not status and roll and m["name"] in roll["targets"]:
                status = "absent"
            rows.append({
                "name": m["name"],
                "online": m["online"],
                "join": fmt_time_abs(m["joined"]),
                "spoken": m["spoken"],
                "asked": m["asked"],
                "checked": bool(ts),
                "check_time": fmt_time_abs(ts) if ts else "",
                "status": status,
                "status_label": {"present": "已到", "late": "迟到", "leave": "请假",
                                 "absent": "缺勤"}.get(status, "未考勤"),
                "note": ((roll.get("notes") or {}).get(m["name"]) if roll else "") or "",
                "vote": self.quiz["votes"].get(m["name"]) if self.quiz else None,
            })
        return sorted(rows, key=lambda r: r["join"])

    # ---------------------------------------------------------- 课堂辅助
    def set_recording(self, on: bool) -> dict[str, Any]:
        self.recording = bool(on)
        return {"type": "record", "on": self.recording,
                "hint": "正在记录" if self.recording else "只显示 · 不留档"}

    def find_item(self, item_id: str) -> dict[str, Any] | None:
        for it in reversed(self.items):
            if it["id"] == item_id:
                return it
        for it in reversed(self.ephemeral):
            if it["id"] == item_id:
                return it
        return None

    def bind_item(self, item: dict[str, Any]) -> dict[str, Any] | None:
        """把这句话挂到当前课件页的某条要点上，学生复习时能看到页内结构。"""
        slide = self.slide
        if not slide or not slide.get("points"):
            return None
        no = textproc.bind_slide(item["text"], slide["points"])
        if no < 0:
            return None
        item["bind"] = {
            "index": slide["index"],
            "no": no,
            "point": slide["points"][no],
            "title": slide.get("title") or "",
        }
        key = f"{slide['index']}-{no}"
        self.slide_stats[key] = self.slide_stats.get(key, 0) + 1
        return item["bind"]

    def push_digest(self, force: bool = False) -> dict[str, Any] | None:
        """刷新滚动摘要；同一个摘要不重复广播，也不要每句都刷。"""
        if not force and self.clock - self.digest_clock < 10.0:
            return None
        payload = digest_text(self.items + self.ephemeral, self.slide)
        if not payload:
            return None
        if not force and self.digest and payload["text"] == self.digest["text"]:
            return None
        payload["type"] = "digest"
        self.digest = {k: v for k, v in payload.items() if k != "type"}
        self.digest_clock = self.clock
        return payload

    def add_feedback(self, name: str, kind: str, item_id: str | None = None) -> dict[str, Any] | None:
        if kind not in ("understood", "confused", "repeat"):
            return None
        anchor = item_id
        # 学生只会对"自己看到了"的那一句有反应，口语碎片不能当锚点
        if anchor:
            target = self.find_item(anchor)
            if not target or target.get("importance", 0) < 1:
                anchor = None
        if not anchor:
            last = self.last_meaningful(1)
            if last is not None and last.get("importance", 0) < 1:
                last = None
            if last:
                anchor = last["id"]
            elif self.ephemeral:
                anchor = self.ephemeral[-1]["id"]
        if not anchor or not self.find_item(anchor):
            return None
        self.feedback.setdefault(anchor, {})[name] = kind
        if anchor not in self.feedback_order:
            self.feedback_order.append(anchor)
        self.feedback_order = self.feedback_order[-FEEDBACK_RECENT:]
        return self.feedback_payload()

    def feedback_stats(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item_id in reversed(self.feedback_order):
            votes = self.feedback.get(item_id)
            if not votes:
                continue
            it = self.find_item(item_id)
            if not it:
                continue
            counts = {"understood": 0, "confused": 0, "repeat": 0}
            for kind in votes.values():
                counts[kind] = counts.get(kind, 0) + 1
            rows.append({
                "id": item_id,
                "time": it.get("time") or fmt_time(it["t0"]),
                "t": it["t0"],
                "text": it.get("bullet") or it.get("text") or "",
                "importance": it.get("importance", 1),
                "understood": counts["understood"],
                "confused": counts["confused"],
                "repeat": counts["repeat"],
                "total": len(votes),
                "mine": {},
            })
        return rows

    def feedback_payload(self) -> dict[str, Any]:
        return {"type": "feedback", "stats": self.feedback_stats(),
                "alert": self.feedback_alert()}

    def feedback_alert(self) -> dict[str, Any] | None:
        """同一条上有几个人说没懂，老师端就该出现"要不要重讲"的提示。"""
        for row in self.feedback_stats():
            if row["confused"] >= FEEDBACK_ALERT_N:
                return {"id": row["id"], "confused": row["confused"],
                        "text": row["text"], "time": row["time"]}
        return None

    def pace_alert(self) -> dict[str, Any] | None:
        """90 秒没出现任何重点，说明这段可能讲得太快或者太散。"""
        if self.status != "live" or not self.items:
            return None
        if self.clock - self.last_key_clock < 90:
            return None
        if self.clock - self.pace_hint_clock < 60:
            return None
        self.pace_hint_clock = self.clock
        return {"type": "feedback_alert", "kind": "pace", "confused": 0,
                "text": "这一段已经 90 秒没有出现重点，可能讲得偏快或偏散",
                "time": fmt_time(self.clock)}

    def transcript_rows(self) -> list[dict[str, Any]]:
        """整节课的全部句子，按时间排好。学生端的"全文"和课后整理都从这里出。"""
        rows = [self._transcript_row(it) for it in self.items]
        rows += [self._transcript_row(it) for it in self.ephemeral]
        rows.sort(key=lambda r: r["t"])
        return rows

    @staticmethod
    def _transcript_row(it: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": it["id"],
            "time": it.get("time") or fmt_time(it["t0"]),
            "t": it["t0"],
            "speaker": it.get("speaker", "师"),
            "kinds": it.get("kinds", []),
            "importance": it.get("importance", 0),
            "text": it.get("display") or it.get("text") or "",
            "bind": it.get("bind"),
            "corrected": bool(it.get("corrected")),
            "redacted": bool(it.get("redacted")),
            "ephemeral": bool(it.get("ephemeral")),
            # 原声回放与低置信：内容页要用这两项画播放键和波浪下划线
            "audio": it.get("audio"),
            "conf": it.get("conf"),
            "suspect": it.get("suspect") or [],
            "needs_review": bool(it.get("needs_review")),
        }

    def transcript_payload(self) -> dict[str, Any]:
        rows = self.transcript_rows()
        return {"type": "transcript", "code": self.code, "title": self.title,
                "clock": round(self.clock, 1), "count": len(rows), "items": rows}

    def transcript_text(self) -> str:
        """纯文本版全文，可以直接交给人看或者存档。"""
        rows = self.transcript_rows()
        head = [f"# {self.title}",
                f"课程码 {self.code}　时长 {fmt_time(self.clock)}　共 {len(rows)} 句",
                ""]
        lines = []
        for r in rows:
            who = "同学" if r["speaker"] == "生" else ("非老师" if r["speaker"] == "他" else "老师")
            mark = "" if r["importance"] < 2 else ("【重点】" if r["importance"] >= 3 else "【要点】")
            tag = f"[{r['bind']['index']}-{r['bind']['no'] + 1}]" if r.get("bind") else ""
            note = "（停记期间，仅本场可见）" if r["ephemeral"] else ""
            lines.append(f"{r['time']}　{who}　{mark}{tag}{r['text']}{note}".strip())
        return "\n".join(head + lines) + "\n"

    # ---------------------------------------------------------- 学生个人收藏
    def toggle_mark(self, name: str, item_id: str, on: bool) -> dict[str, Any]:
        """学生收藏/取消收藏某一句。按人存，不广播，不打扰别人。"""
        name = (name or "同学").strip()[:12]
        ids = self.marks.setdefault(name, [])
        if on and item_id and any(i["id"] == item_id for i in self.items):
            if item_id not in ids:
                ids.append(item_id)
        elif not on and item_id in ids:
            ids.remove(item_id)
        return {"type": "marks", "name": name, "ids": ids}

    def marks_payload(self, name: str) -> dict[str, Any]:
        name = (name or "同学").strip()[:12]
        ids = self.marks.get(name, [])
        by_id = {i["id"]: i for i in self.items}
        rows = [self._transcript_row(by_id[i]) for i in ids if i in by_id]
        return {"type": "marks", "name": name, "ids": ids, "items": rows}

    def personal_note(self, name: str) -> str:
        """一个学生自己的复习笔记：收藏原句 + 本课重点 + 术语 + 作业考点。"""
        name = (name or "同学").strip()[:12]
        marks = self.marks.get(name, [])
        by_id = {i["id"]: i for i in self.items}
        marked = [by_id[i] for i in marks if i in by_id]
        keys = [i for i in self.items
                if i.get("importance", 0) >= 2 and not i.get("redacted")
                and i.get("speaker") == "师"]
        lines = [f"# {self.title} · {name} 的复习笔记", "",
                 f"- 课程码：{self.code}", f"- 课堂时长：{fmt_time(self.clock)}",
                 f"- 收藏：{len(marked)} 句　重点：{len(keys)} 条", ""]
        lines.append("## 我收藏的句子")
        if marked:
            for it in marked:
                lines.append(f"- {it.get('time') or fmt_time(it['t0'])}　{(it.get('display') or it.get('text') or '').strip()}")
        else:
            lines.append("- 还没有收藏，课上听到关键句点一下星标就行。")
        lines += ["", "## 本节课重点"]
        if keys:
            for it in keys[:24]:
                lines.append(f"- {it.get('time') or fmt_time(it['t0'])}　{(it.get('bullet') or it.get('display') or '').strip()}")
        else:
            lines.append("- 暂无")
        lines += ["", "## 术语表"]
        if self.glossary:
            for term, info in list(self.glossary.items())[:20]:
                lines.append(f"- **{term}**：{(info.get('definition') or info.get('evidence') or '课内出现 ' + str(info.get('count', 1)) + ' 次')}")
        else:
            lines.append("- 暂无")
        lines += ["", "## 作业与考点"]
        if self.todos:
            for t in self.todos:
                lines.append(f"- [{'考点' if t['kind'] == 'exam' else '作业'}] {t['text']}")
        else:
            lines.append("- 暂无")
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------- 课堂思维导图
    def mindmap_payload(self) -> dict[str, Any]:
        """把老师讲过的重点自动长成一棵"课堂导图"：根→章节/课件页→要点。

        有课件绑定时按"第几页"分章；没有课件时按时间间隔和条数自动分段，
        段名从这一段里出现最多的术语里取。全部规则式，离线可解释。
        """
        rows = [i for i in self.items
                if i.get("speaker") == "师" and not i.get("redacted")
                and i.get("importance", 0) >= 2
                and (i.get("display") or i.get("bullet"))]
        branches: list[dict[str, Any]] = []
        cur: dict[str, Any] | None = None
        auto_no = 0
        for it in rows:
            bind = it.get("bind") or {}
            body = (it.get("bullet") or it.get("display") or "").strip("，。！？、：； ")
            if len(body) < 3:
                continue
            page = bind.get("index")
            if page:
                key = f"p{page}"
                label = (bind.get("title") or f"第{page}页").strip()
            else:
                need_new = (cur is None or len(cur["children"]) >= 5
                            or (it["t0"] - cur["last_t"]) > 180)
                if need_new:
                    auto_no += 1
                    key = f"a{auto_no}"
                    label = ""
                else:
                    key = cur["id"]
                    label = cur["label"]
            if cur is None or key != cur["id"]:
                cur = {"id": key, "label": label or f"第{auto_no}段",
                       "page": page, "children": [], "last_t": it["t0"],
                       "terms": []}
                branches.append(cur)
            cur["last_t"] = it["t0"]
            if len(cur["children"]) >= 5:
                continue
            # 同一分支持续讲同一点，只留第一次；相近的也不重复
            if any(textproc.similarity(body, c["text"]) >= 0.72 for c in cur["children"]):
                continue
            cur["children"].append({
                "id": it["id"],
                "text": body if len(body) <= 36 else body[:35] + "…",
                "time": it.get("time") or fmt_time(it["t0"]),
                "kind": (it.get("kinds") or ["other"])[0],
                "importance": it.get("importance", 0),
            })
            cur["terms"].extend(it.get("terms") or [])

        for b in branches:
            if not b["label"] or b["label"].startswith("第") and b["label"].endswith("段"):
                terms: list[str] = []
                for t in b["terms"]:
                    if t not in terms:
                        terms.append(t)
                # "损失函数"和"函数"同时出现时只留长的，别让分支名读起来像凑字数
                terms = [t for t in terms if not any(t != o and t in o for o in terms)]
                if terms:
                    b["label"] = "·".join(terms[:2])[:20]
                elif b["children"]:
                    b["label"] = b["children"][0]["text"][:14]
            b.pop("terms", None)
            b.pop("last_t", None)

        branches = branches[-8:]
        digest = self.digest or {}
        return {
            "type": "mindmap",
            "code": self.code,
            "title": self.title,
            "clock": round(self.clock, 1),
            "root": {
                "label": self.title or "本节课",
                "summary": digest.get("text") or "",
            },
            "branches": branches,
            "stats": {
                "points": sum(len(b["children"]) for b in branches),
                "branches": len(branches),
                "items": len(rows),
            },
        }

    @staticmethod
    def public_item(it: dict[str, Any]) -> dict[str, Any]:
        """学生可见版本：隐私句只回脱敏文案，绝不把原句带出去。"""
        safe = dict(it)
        if safe.get("redacted"):
            safe["text"] = safe.get("display") or "（该句涉及个人信息，已按隐私策略过滤）"
            safe["bullet"] = safe["text"]
        return safe

    def tail_payload(self, seconds: float = 60) -> dict[str, Any]:
        """最近 60 秒可回看：学生低头抄笔记漏了两句，抬手就能补上。"""
        start = max(0.0, self.clock - max(5, seconds))
        rows = [it for it in self.items if it["t1"] >= start and it.get("importance", 0) >= 1]
        rows += [it for it in self.ephemeral if it["t1"] >= start]
        rows = rows[-40:]
        return {"type": "tail", "from": round(start, 1), "clock": round(self.clock, 1),
                "items": [self.public_item(it) for it in rows]}

    def correct_item(self, item_id: str, text: str) -> tuple[dict[str, Any] | None, str]:
        """老师改一句话。改动那一小段会学成热词，这节课内同音错不再出现。"""
        target = self.find_item(item_id)
        if not target:
            return None, ""
        cleaned = textproc.soft_punctuate(textproc.clean_display(text.strip()))[:200]
        if len(cleaned) < 2 or cleaned == target["text"]:
            return None, ""
        kinds, importance = textproc.classify(cleaned)
        redacted, _ = textproc.privacy_check(cleaned)
        learned = textproc.learn_from_correction(target["text"], cleaned)
        target.update({
            "text": cleaned,
            "display": "（该句涉及个人信息，已按隐私策略过滤）" if redacted else cleaned,
            "bullet": textproc.compress(cleaned, kinds),
            "kinds": kinds,
            "importance": importance,
            "redacted": redacted,
            "corrected": True,
            # 老师改过了，可疑标记和低置信都清掉：这条不再进待核对清单
            "low_conf": False,
            "suspect": [],
            "needs_review": False,
        })
        self.metrics["corrections"] = self.metrics.get("corrections", 0) + 1
        if importance >= 2:
            self.last_key_clock = self.clock
        if learned and learned not in self.hotwords and len(self.hotwords) < 60:
            self.hotwords.append(learned)
        return target, learned

    # ---------------------------------------------------------- 班级花名册
    def join(self, name: str) -> dict[str, Any]:
        m = self.members.get(name)
        if m is None:
            m = {"name": name, "online": True, "hand": False, "invited": False,
                 "joined": time.time(), "spoken": 0, "asked": 0}
            self.members[name] = m
        m["online"] = True
        m["invited"] = False
        # 签到已经开放时，开课后才进来的同学也要被算进签到目标，不能漏点
        roll = self.rollcall
        if self.attendance_open and roll and roll.get("state") == "open" and name not in roll["targets"]:
            roll["targets"].append(name)
        return m

    def leave(self, name: str) -> None:
        m = self.members.get(name)
        if m:
            m["online"] = False
            m["hand"] = False
            m["invited"] = False

    def set_hand(self, name: str, on: bool) -> dict[str, Any] | None:
        m = self.members.get(name)
        if m:
            m["hand"] = bool(on)
        return m

    def set_invited(self, name: str, on: bool) -> dict[str, Any] | None:
        m = self.members.get(name)
        if m:
            m["invited"] = bool(on)
        return m

    def set_offline_except(self, keep: str) -> None:
        """同名重连时，把旧连接的状态收拾干净。"""
        for n, m in self.members.items():
            if n != keep and n not in self.students:
                m["online"] = False
                m["hand"] = False
                m["invited"] = False

    def roster_payload(self) -> dict[str, Any]:
        rows = sorted(self.members.values(),
                      key=lambda m: (not m["online"], not m["hand"], m["joined"]))
        roll = self.rollcall
        def check_state(name: str) -> tuple[bool, str]:
            ts = roll["checked"].get(name) if roll and name in roll["targets"] else None
            return bool(ts), fmt_time_abs(ts) if ts else ""
        return {
            "type": "roster",
            "online": sum(1 for m in self.members.values() if m["online"]),
            "hands": [m["name"] for m in rows if m["online"] and m["hand"]],
            "invited": [m["name"] for m in self.members.values() if m["invited"]],
            "members": [{"name": m["name"], "online": m["online"], "hand": m["hand"],
                         "invited": m["invited"], "spoken": m["spoken"], "asked": m["asked"],
                         "join": fmt_time_abs(m["joined"]),
                         "checked": check_state(m["name"])[0],
                         "check_time": check_state(m["name"])[1]}
                        for m in rows],
        }

    # ---------------------------------------------------------- 条目
    def next_id(self) -> str:
        self.seq += 1
        return f"s{self.seq}"

    def add_item(self, item: dict[str, Any]) -> None:
        self.touch()
        self.metrics["segments"] += 1
        self.metrics["chars"] += len(item["text"])
        if item.get("importance", 0) >= 2:
            self.last_key_clock = self.clock
        if not self.recording:
            # "这段不记录"：字幕照常上屏，但不进笔记、不进术语表、不留档
            item["ephemeral"] = True
            self.ephemeral.append(item)
            if len(self.ephemeral) > 30:
                self.ephemeral.pop(0)
            return
        self.items.append(item)

    def add_todo(self, text: str, kind: str, anchor: str = "") -> dict[str, Any]:
        todo = {"id": f"t{len(self.todos) + 1}", "text": text, "kind": kind, "t": self.clock,
                "done": False, "anchor": anchor}
        self.todos.append(todo)
        return todo

    def add_question(self, text: str, source: str = "student") -> dict[str, Any]:
        q = {"id": f"q{len(self.questions) + 1}", "text": text, "source": source, "t": self.clock, "resolved": False}
        self.questions.append(q)
        return q

    def last_meaningful(self, min_importance: int = 1) -> dict[str, Any] | None:
        """学生说"重复""标记"时，要落在有内容的那一句，而不是"对吧""嗯"这种碎片。"""
        for it in reversed(self.items):
            if it["importance"] >= min_importance and not it.get("redacted"):
                return it
        return self.items[-1] if self.items else None

    def explain(self, item_id: str) -> dict[str, Any] | None:
        """逐句解释：学生点哪句就讲哪句，内容全部来自这节课已经讲过的部分。"""
        from .knowledge import explain_item
        target = self.find_item(item_id)
        if not target:
            return None
        data = explain_item(target, self.items, self.glossary)
        data["course"] = {"code": self.code, "title": self.title, "clock": round(self.clock, 1)}
        return data

    # ---------------------------------------------------------- 广播
    async def _safe_send(self, ws: Any, payload: dict[str, Any]) -> bool:
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            return False

    async def broadcast_students(self, payload: dict[str, Any]) -> None:
        self.touch()
        dead = []
        for name, ws in list(self.students.items()):
            if not await self._safe_send(ws, payload):
                dead.append(name)
        for name in dead:
            self.students.pop(name, None)

    async def broadcast_teachers(self, payload: dict[str, Any]) -> None:
        self.touch()
        dead = []
        for ws in list(self.teacher_clients):
            if not await self._safe_send(ws, payload):
                dead.append(ws)
        for ws in dead:
            self.teacher_clients.remove(ws)

    async def broadcast_all(self, payload: dict[str, Any]) -> None:
        await self.broadcast_teachers(payload)
        await self.broadcast_students(payload)

    async def broadcast_item(self, item: dict[str, Any], *, update: bool = False,
                             reason: str = "") -> None:
        """字幕条目分开发：老师看原句，学生只收脱敏后的版本。"""
        kind = "item_update" if update else "item"
        teacher_payload = {"type": kind, "item": item}
        if reason:
            teacher_payload["reason"] = reason
        await self.broadcast_teachers(teacher_payload)
        student_payload = {"type": kind, "item": self.public_item(item)}
        if reason:
            student_payload["reason"] = reason
        await self.broadcast_students(student_payload)

    # ---------------------------------------------------------- 任务日历 / 结课纪要
    def _task_due_date(self, item: dict[str, Any]) -> str:
        raw = str(item.get("due_date") or "").strip()[:10]
        if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
            return raw
        try:
            from .classwork import extract_due_date
            return extract_due_date(item.get("due") or item.get("text") or "")
        except Exception:                                  # noqa: BLE001
            return ""

    def _calendar_entries(self, include_pending: bool = False) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for hw in self.homework:
            entries.append({
                "kind": "homework", "title": "作业", "text": hw.get("text") or "",
                "due": hw.get("due") or "", "due_date": self._task_due_date(hw),
                "anchor": hw.get("anchor") or "", "anchor_t": hw.get("anchor_t") or 0,
                "anchor_text": hw.get("anchor_text") or "",
                "status": "published", "ref": hw.get("id") or "",
            })
        for cw in self.classworks:
            entries.append({
                "kind": "quiz", "title": cw.get("title") or "随堂任务",
                "text": cw.get("text") or "", "due": cw.get("due") or "",
                "due_date": self._task_due_date(cw),
                "anchor": cw.get("anchor") or "", "anchor_t": cw.get("anchor_t") or 0,
                "anchor_text": cw.get("anchor_text") or "",
                "status": "published", "ref": cw.get("id") or "",
            })
        if include_pending:
            for t in self.tasks:
                if t.get("status") != "pending":
                    continue
                entries.append({
                    "kind": t.get("kind") or "task", "title": t.get("title") or "待确认",
                    "text": t.get("text") or "", "due": t.get("due") or "",
                    "due_date": self._task_due_date(t),
                    "anchor": t.get("anchor") or "", "anchor_t": t.get("anchor_t") or 0,
                    "anchor_text": t.get("anchor_text") or "",
                    "status": "pending", "ref": t.get("id") or "",
                })
        if self.rollcall:
            started = self.rollcall.get("started_at") or time.time()
            entries.append({
                "kind": "rollcall", "title": "点名 / 签到",
                "text": f"已到 {len(self.rollcall.get('checked') or {})} / "
                        f"{len(self.rollcall.get('targets') or [])} 人",
                "due": "", "due_date": date.fromtimestamp(started).isoformat(),
                "anchor": self.rollcall.get("anchor") or "",
                "anchor_t": self.rollcall.get("anchor_t") or 0,
                "anchor_text": self.rollcall.get("anchor_text") or "",
                "status": self.rollcall.get("state") or "open", "ref": self.rollcall.get("id") or "",
            })
        return entries

    def calendar_payload(self, week: str = "", include_pending: bool = False) -> dict[str, Any]:
        """一页周历：已发布任务按截止日期排，认不出日期的放「待定」。"""
        today = date.today()
        try:
            anchor = date.fromisoformat((week or "")[:10])
        except ValueError:
            anchor = today
        start = anchor - timedelta(days=anchor.weekday())
        end = start + timedelta(days=6)
        entries = self._calendar_entries(include_pending)
        days = []
        for i in range(7):
            d = start + timedelta(days=i)
            day_entries = [e for e in entries if e["due_date"] == d.isoformat()]
            days.append({
                "date": d.isoformat(),
                "weekday": "一二三四五六日"[i],
                "label": f"{d.month}月{d.day}日",
                "today": d == today,
                "items": day_entries,
                "pending": sum(1 for e in day_entries if e["status"] == "pending"),
            })
        undated = [e for e in entries if not e["due_date"]]
        upcoming = sorted(
            [e for e in entries if e["due_date"]
             and e["due_date"] >= today.isoformat()
             and (e["due_date"] < start.isoformat() or e["due_date"] > end.isoformat())],
            key=lambda e: e["due_date"])[:5]
        return {
            "week_start": start.isoformat(), "week_end": end.isoformat(),
            "today": today.isoformat(), "days": days, "undated": undated,
            "upcoming": upcoming,
            "counts": {"total": len(entries), "dated": len(entries) - len(undated),
                       "undated": len(undated),
                       "pending": sum(1 for e in entries if e["status"] == "pending")},
        }

    def finalize_closing(self) -> dict[str, Any]:
        """下课自动纪要：规则式抽取，不交给模型编；任务清单带原话锚点。"""
        keys = [i for i in self.items
                if i.get("speaker") == "师" and not i.get("redacted")
                and i.get("importance", 0) >= 2]
        picked = keys[-4:]
        points = [{
            "text": i.get("bullet") or i.get("text") or "",
            "time": i.get("time") or fmt_time(i.get("t0") or 0),
            "anchor": i.get("id") or "",
            "anchor_t": i.get("t0") or 0,
        } for i in picked]
        summary = "；".join(p["text"] for p in points[-3:]) if points else "这一节没有形成明确重点，建议看全文回放。"
        tasks: list[dict[str, Any]] = []
        for e in self._calendar_entries(include_pending=False):
            if e["kind"] == "rollcall":
                continue
            tasks.append(e)
        r = self.rollcall
        if r:
            tasks.append({
                "kind": "rollcall", "title": "点名 / 签到",
                "text": f"已到 {len(r.get('checked') or {})} / {len(r.get('targets') or [])} 人",
                "due": "", "due_date": date.fromtimestamp(r.get("started_at") or time.time()).isoformat(),
                "anchor": r.get("anchor") or "", "anchor_t": r.get("anchor_t") or 0,
                "anchor_text": r.get("anchor_text") or "", "status": r.get("state") or "open",
                "ref": r.get("id") or "",
            })
        rows = self.attendance_rows()
        attendance = {
            "total": len(rows), "checked": sum(1 for x in rows if x["checked"]),
            "names": [x["name"] for x in rows if x["checked"]],
        }
        questions = [{"text": q.get("text") or "", "time": fmt_time(q.get("t") or 0),
                      "anchor": q.get("item") or ""} for q in self.questions[-5:]]
        self.closing = {
            "title": self.title, "clock": round(self.clock, 1),
            "date": date.today().isoformat(), "summary": summary,
            "points": points, "tasks": tasks, "task_count": len(tasks),
            "rollcall": None if not r else {
                "state": r.get("state"), "target_count": len(r.get("targets") or []),
                "checked_count": len(r.get("checked") or {}),
            },
            "attendance": attendance, "questions": questions,
            "generated_at": time.time(),
        }
        self.touch()
        return self.closing

    def ensure_closing(self) -> dict[str, Any] | None:
        if self.status == "ended" and not self.closing:
            return self.finalize_closing()
        return self.closing

    def closing_markdown(self) -> str:
        c = self.ensure_closing()
        if not c:
            return "# 结课纪要\n\n（这节课还没有结束）\n"
        lines = [f"# 结课纪要 · {c['title']}", "",
                 f"- 日期：{c['date']}　课堂时长：{fmt_time(c['clock'])}",
                 "", "## 一句话回顾", c["summary"], "", "## 本节重点"]
        if not c["points"]:
            lines.append("（无）")
        for p in c["points"]:
            lines.append(f"- `{p['time']}` {p['text']}")
        lines += ["", "## 任务清单"]
        if not c["tasks"]:
            lines.append("（无）")
        for t in c["tasks"]:
            due = f"（截止 {t['due']}）" if t.get("due") else ""
            label = {"homework": "作业", "quiz": "随堂任务", "rollcall": "点名"}.get(t["kind"], "任务")
            lines.append(f"- **[{label}]** {t['text']}{due}")
        lines += ["", "## 点名与出勤",
                  f"- 已到 {c['attendance']['checked']} / {c['attendance']['total']} 人"]
        if c["attendance"]["names"]:
            lines.append("- 已签到：" + "、".join(c["attendance"]["names"]))
        lines += ["", "## 学生疑问"]
        if not c["questions"]:
            lines.append("（无）")
        for q in c["questions"]:
            lines.append(f"- `{q['time']}` {q['text']}")
        lines += ["", "---", "由课堂听讲助手在本地下课自动生成；内容只来自本节字幕与任务记录。"]
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------- 快照与导出
    def snapshot(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "title": self.title,
            "status": self.status,
            "class_id": self.class_id,
            "class_name": self.class_name,
            "course_id": self.course_id,
            "course_name": self.course_name,
            "session_type": self.session_type,
            "attendance_open": self.attendance_open,
            "ai_summary": self.ai_summary,
            "ai_mindmap": self.ai_mindmap,
            "clock": round(self.clock, 1),
            "students": list(self.students.keys()),
            "online": sum(1 for m in self.members.values() if m["online"]),
            "roster": self.roster_payload(),
            "announces": self.announces[-3:],
            "wall": self.wall[-20:],
            "quiz": self.quiz_view(),
            "slide": self.slide,
            "homework": self.homework[-5:],
            "classworks": self.classworks[-5:],
            "rollcall": self.rollcall_view(),
            "lang": self.lang,
            "closing": self.ensure_closing(),
            "counts": {
                "items": len(self.items),
                "keypoints": sum(1 for i in self.items if i["importance"] >= 2),
                "todos": len(self.todos),
                "questions": len(self.questions),
                "terms": len(self.glossary),
            },
            "hotwords": self.hotwords,
            "metrics": self.metrics_summary(),
            "digest": self.digest,
            "feedback": self.feedback_stats(),
            "recording": self.recording,
            "ephemeral": len(self.ephemeral),
            "slide_stats": self.slide_stats,
        }

    def metrics_summary(self) -> dict[str, Any]:
        lat = [x for x in self.metrics["latency_ms"] if x > 0]
        lat.sort()
        p50 = lat[len(lat) // 2] if lat else 0
        p90 = lat[min(len(lat) - 1, int(len(lat) * 0.9))] if lat else 0
        p95 = lat[min(len(lat) - 1, int(round(len(lat) * 0.95)) - 1)] if lat else 0
        fc = [x for x in self.metrics.get("first_char_ms", []) if x > 0]
        fc.sort()
        fc50 = round(fc[len(fc) // 2]) if fc else 0
        fc90 = round(fc[min(len(fc) - 1, int(len(fc) * 0.9))]) if fc else 0
        fc95 = round(fc[min(len(fc) - 1, int(round(len(fc) * 0.95)) - 1)]) if fc else 0
        cmds = self.metrics["commands_ok"] + self.metrics["commands_fail"]
        return {
            "segments": self.metrics["segments"],
            "partials": self.metrics["partials"],
            "revisions": self.metrics["revisions"],
            "chars": self.metrics["chars"],
            "latency_p50_ms": p50,
            "latency_p90_ms": p90,
            "latency_p95_ms": p95,
            "first_char_p50_ms": fc50,
            "first_char_p90_ms": fc90,
            "first_char_p95_ms": fc95,
            "first_char_n": len(fc),
            "privacy_dropped": self.metrics["privacy_dropped"],
            "voice_checked": self.metrics.get("voice_checked", 0),
            "voice_flagged": self.metrics.get("voice_flagged", 0),
            "command_total": cmds,
            "command_ok_rate": round(self.metrics["commands_ok"] / cmds, 2) if cmds else None,
            "committed_chars": self.metrics.get("committed_chars", 0),
            "tail_edits": self.metrics.get("tail_edits", 0),
            "commit_retract": self.metrics.get("commit_retract", 0),
            "low_conf_items": self.metrics.get("low_conf_items", 0),
            "corrections": self.metrics.get("corrections", 0),
            "hangover_p50_ms": self._hangover_p50(),
            "audio_seconds": round(getattr(getattr(self, "audio_rec", None), "seconds", 0.0), 1),
        }

    def _hangover_p50(self) -> int:
        rows = sorted(x for x in (self.metrics.get("hangover_ms") or []) if x)
        return int(rows[len(rows) // 2]) if rows else 0

    def note_markdown(self) -> str:
        lines: list[str] = []
        lines.append(f"# {self.title}")
        lines.append("")
        lines.append(f"- 课程码：{self.code}")
        lines.append(f"- 时长：{fmt_time(self.clock)}")
        lines.append(f"- 条目：{len(self.items)} 条，重点 {sum(1 for i in self.items if i['importance'] >= 2)} 条")
        lines.append("")

        def section(title: str, pred) -> None:
            rows = [i for i in self.items if pred(i)]
            lines.append(f"## {title}")
            if not rows:
                lines.append("（无）")
            for it in rows:
                bind = it.get("bind")
                tag = f"[{bind['index']}-{bind['no'] + 1}] " if bind else ""
                lines.append(f"- `{fmt_time(it['t0'])}` {tag}{it['bullet'] or it['text']}")
            lines.append("")

        section("板书式重点", lambda i: i["importance"] >= 3)
        section("定义与公式", lambda i: "definition" in i["kinds"] or "formula" in i["kinds"])
        section("作业与考试", lambda i: "homework" in i["kinds"] or "exam" in i["kinds"])

        lines.append("## 术语表")
        if not self.glossary:
            lines.append("（无）")
        for term, g in sorted(self.glossary.items(), key=lambda kv: -kv[1]["count"]):
            d = f"：{g['definition']}" if g["definition"] else ""
            lines.append(f"- **{term}**（{g['count']} 次，首现 {fmt_time(g['first_t'])}）{d}")
        lines.append("")

        lines.append("## 我的疑问")
        if not self.questions:
            lines.append("（无）")
        for q in self.questions:
            lines.append(f"- `{fmt_time(q['t'])}` {q['text']}")
        lines.append("")

        lines.append("## 待办")
        if not self.todos:
            lines.append("（无）")
        for t in self.todos:
            mark = "x" if t["done"] else " "
            lines.append(f"- [{mark}] {t['text']}")
        lines.append("")

        lines.append("## 出勤")
        rows = self.attendance_rows()
        if not rows:
            lines.append("（无）")
        for r in rows:
            state = "在线" if r["online"] else "已离开"
            lines.append(f"- {r['name']}　签到 {r['join']}　{state}　发言 {r['spoken']} 次、提问 {r['asked']} 次")
        lines.append("")

        if self.quiz_log:
            lines.append("## 随堂测")
            for z in self.quiz_log:
                parts = "，".join(f"{o} {c} 票" for o, c in zip(z["options"], z["counts"]))
                lines.append(f"- `{fmt_time(z['t'])}` {z['question']}　（{parts}，共 {z['total']} 人作答）")
            lines.append("")

        lines.append("## 课后作业")
        if not self.homework:
            lines.append("（无）")
        for h in self.homework:
            due = f"（截止 {h['due']}）" if h.get("due") else ""
            lines.append(f"- {h['text']}{due}")
        lines.append("")

        lines.append("## 随堂任务")
        if not self.classworks:
            lines.append("（无）")
        for cw in self.classworks:
            due = f"（截止 {cw['due']}）" if cw.get("due") else ""
            lines.append(f"- {cw.get('title') or '随堂任务'}：{cw.get('text') or ''}{due}")
        lines.append("")

        c = self.ensure_closing()
        if c:
            lines.append("## 结课一句话")
            lines.append(c.get("summary") or "（无）")
            lines.append("")
        return "\n".join(lines)
