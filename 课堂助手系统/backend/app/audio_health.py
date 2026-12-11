"""声学自检：上课前判断"这个麦克风、这个教室"到底能不能用。

只做纯信号处理（numpy），不依赖模型，也不联网。两种用法：
1) 3 秒快检 analyze()：老师想马上确认有没有声音；
2) 10 秒校准 calibrate(quiet, talk)：先安静 3 秒测本底噪声，再朗读 7 秒测音量/削波/啸叫，
   给出绿 / 黄 / 红三态和逐项结论——这才是"这个教室能不能上课"的答案。
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .config import (
    PROBE_CLIP_RATIO,
    PROBE_GOOD_RMS,
    PROBE_HOWL_RATIO,
    PROBE_LOW_RMS,
    PROBE_NOISE_MAX_DB,
    PROBE_SILENT_RMS,
    PROBE_SNR_OK,
    PROBE_SNR_WARN,
    SAMPLE_RATE,
)


def _db(x: float) -> float:
    return round(20 * math.log10(max(x, 1e-9)), 1)


def _frame_rms(pcm: np.ndarray, frame: int = 320) -> np.ndarray:
    n = pcm.size // frame
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    blocks = pcm[: n * frame].reshape(n, frame)
    return np.sqrt((blocks * blocks).mean(axis=1) + 1e-12)


def analyze(pcm: np.ndarray, sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
    """返回一份可直接展示的自检报告。"""
    pcm = np.ascontiguousarray(pcm, dtype=np.float32).ravel()
    if pcm.size == 0:
        return {
            "ok": False, "verdict": "silent", "label": "没收到音频",
            "advice": ["浏览器没有把音频发上来，刷新页面后重试。"],
            "seconds": 0.0,
        }

    rms_all = float(np.sqrt((pcm * pcm).mean() + 1e-12))
    peak = float(np.abs(pcm).max())
    clip_ratio = float((np.abs(pcm) >= 0.985).mean())
    rms_seq = _frame_rms(pcm)
    # 底噪取最安静 15% 的帧，语音取最响 20% 的帧：比取全局均值稳，教室有空调也不会误判
    noise = float(np.percentile(rms_seq, 15)) if rms_seq.size else rms_all
    speech = float(np.percentile(rms_seq, 85)) if rms_seq.size else rms_all
    snr = 20 * math.log10(max(speech, 1e-9) / max(noise, 1e-9)) if noise > 0 else 0.0
    voiced_ratio = float((rms_seq > max(noise * 1.8, PROBE_LOW_RMS)).mean()) if rms_seq.size else 0.0
    seconds = round(pcm.size / sample_rate, 2)

    verdict, label, advice = "ok", "可以上课", []
    if peak < PROBE_SILENT_RMS or rms_all < PROBE_SILENT_RMS * 0.4:
        verdict, label = "silent", "没有声音"
        advice = [
            "Windows 声音设置里确认输入设备不是「立体声混音」或已静音的虚拟设备。",
            "检查麦克风静音键，以及浏览器的站点权限是否允许使用麦克风。",
        ]
    elif clip_ratio > PROBE_CLIP_RATIO:
        verdict, label = "clipping", "音量过大（爆音）"
        advice = [
            "把系统输入音量降到 70% 左右，或把麦克风离嘴远一点（20–30cm）。",
            "爆音会让识别把字吞掉，这一项比降噪更重要。",
        ]
    elif snr < PROBE_SNR_OK or _db(noise) > PROBE_NOISE_MAX_DB:
        verdict, label = "noisy", "环境太吵"
        advice = [
            f"当前信噪比约 {snr:.0f}dB（合格线 {PROBE_SNR_OK:.0f}dB），底噪 {_db(noise)}dB。",
            "先关掉风扇/空调强风档，或换一支指向性麦克风；后排同学听课时尤其明显。",
        ]
    elif rms_all < PROBE_LOW_RMS or voiced_ratio < 0.12:
        verdict, label = "low", "声音偏小"
        advice = [
            "麦克风离得太远，建议 1 米以内，或把系统输入增益调高 10–20%。",
            "如果是教室后排固定麦，考虑换无线领夹麦。",
        ]

    if verdict == "ok":
        advice = [
            f"信噪比约 {snr:.0f}dB，底噪 {_db(noise)}dB，削波 {clip_ratio * 100:.2f}%。",
            "保持现在的距离和音量即可，讲课中途不要移动麦克风。",
        ]

    return {
        "ok": verdict == "ok",
        "verdict": verdict,
        "label": label,
        "advice": advice,
        "seconds": seconds,
        "rms_db": _db(rms_all),
        "peak_db": _db(peak),
        "noise_db": _db(noise),
        "speech_db": _db(speech),
        "snr_db": round(snr, 1),
        "clip_ratio": round(clip_ratio, 4),
        "voiced_ratio": round(voiced_ratio, 3),
        "sample_rate": sample_rate,
        "suggest_gain": _suggest_gain(rms_all, verdict),
    }


def _suggest_gain(rms: float, verdict: str) -> float:
    """给前端一个建议增益（1.0 表示不用动）。只在"偏小"时给正向建议。"""
    if verdict == "low" and rms > 1e-6:
        return round(min(3.0, max(1.0, 0.06 / rms)), 2)
    if verdict == "clipping":
        return 0.6
    return 1.0


def stream_health(pcm: np.ndarray, noise_floor: float = 0.004) -> dict[str, Any]:
    """上课中途的轻量健康度：不阻塞字幕，只回给老师端做状态灯。"""
    pcm = np.ascontiguousarray(pcm, dtype=np.float32).ravel()
    if pcm.size == 0:
        return {"level": 0.0, "state": "idle"}
    rms = float(np.sqrt((pcm * pcm).mean() + 1e-12))
    peak = float(np.abs(pcm).max())
    clip = float((np.abs(pcm) >= 0.985).mean())
    level = min(1.0, rms / 0.12)
    if clip > 0.02:
        state = "clip"
    elif rms < noise_floor * 1.2:
        state = "quiet"
    elif rms < noise_floor * 2.2:
        state = "low"
    else:
        state = "ok"
    return {"level": round(level, 3), "rms_db": _db(rms), "peak_db": _db(peak),
            "clip_ratio": round(clip, 4), "state": state}


# ---------------------------------------------------------------- 10 秒校准

def _narrowband_ratio(pcm: np.ndarray, sample_rate: int = SAMPLE_RATE) -> float:
    """窄带尖峰帧占比：啸叫、电源嗡声、外放漏音都是"能量挤在一条谱线上"。

    用平坦度 + 峰值比双判：白噪声平坦度接近 1，人声 0.2–0.5，纯音 <0.05。
    """
    frame = max(1024, int(sample_rate * 0.25))
    n = pcm.size // frame
    if n <= 0:
        return 0.0
    blocks = pcm[: n * frame].reshape(n, frame) * np.hanning(frame)
    spec = np.abs(np.fft.rfft(blocks, axis=1)) + 1e-9
    spec = spec[:, 3:]                        # 掐掉直流和一阶低频
    geo = np.exp(np.mean(np.log(spec), axis=1))
    ari = np.mean(spec, axis=1)
    flat = geo / np.maximum(ari, 1e-9)
    peak_ratio = spec.max(axis=1) / np.maximum(ari, 1e-9)
    narrow = (flat < 0.12) & (peak_ratio > 12)
    return float(narrow.mean())


def _check(key: str, name: str, state: str, value: str, hint: str) -> dict[str, Any]:
    return {"key": key, "name": name, "state": state, "value": value, "hint": hint}


def calibrate(quiet: np.ndarray, talk: np.ndarray, ec: bool | None = None,
              sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
    """10 秒校准：安静段测底噪，朗读段测音量/削波/啸叫，回一份三态报告。

    三态口径：
    - green：现在就能上课；
    - yellow：能上，但这一项会掉识别率，建议按提示微调；
    - red：这一项会让字幕明显变差，必须先处理。
    """
    quiet = np.ascontiguousarray(quiet, dtype=np.float32).ravel()
    talk = np.ascontiguousarray(talk, dtype=np.float32).ravel()
    base = analyze(talk if talk.size else quiet, sample_rate)
    q = analyze(quiet, sample_rate) if quiet.size else None

    noise = q["noise_db"] if q else base["noise_db"]
    noise_rms = 10 ** (noise / 20.0)
    snr = base["snr_db"]
    clip = base["clip_ratio"]
    talk_rms = 10 ** (base["rms_db"] / 20.0)
    howl = _narrowband_ratio(talk if talk.size else quiet, sample_rate)
    quiet_howl = _narrowband_ratio(quiet, sample_rate) if quiet.size else 0.0

    checks: list[dict[str, Any]] = []

    # 1) 本底噪声
    if noise > PROBE_NOISE_MAX_DB:
        checks.append(_check("noise", "本底噪声", "red", f"{noise:.0f}dB",
                             "环境太吵：关掉风扇强风档、远离空调出风口，或换指向性麦克风。"))
    elif noise > PROBE_NOISE_MAX_DB - 8:
        checks.append(_check("noise", "本底噪声", "yellow", f"{noise:.0f}dB",
                             "底噪偏高：后排会听到更多错字，尽量把麦克风挪离噪声源。"))
    else:
        checks.append(_check("noise", "本底噪声", "green", f"{noise:.0f}dB", "安静，可以上课。"))

    # 2) 说话音量 / 距离
    if talk_rms < PROBE_LOW_RMS:
        checks.append(_check("level", "说话音量", "red", f"{base['rms_db']:.0f}dB",
                             "几乎收不到人声：麦克风离得太远或静音了，请到 1 米以内。"))
    elif talk_rms < PROBE_GOOD_RMS:
        checks.append(_check("level", "说话音量", "yellow", f"{base['rms_db']:.0f}dB",
                             "声音偏小（远场）：建议 1 米以内，或把系统输入增益调高 10–20%。"))
    else:
        checks.append(_check("level", "说话音量", "green", f"{base['rms_db']:.0f}dB",
                             "音量合适，保持这个距离。"))

    # 3) 削波
    if clip > PROBE_CLIP_RATIO:
        checks.append(_check("clip", "削波", "red", f"{clip * 100:.2f}%",
                             "爆音会把字吞掉：把输入音量降到 70%，或离麦 20–30cm。"))
    elif clip > PROBE_CLIP_RATIO / 4:
        checks.append(_check("clip", "削波", "yellow", f"{clip * 100:.2f}%",
                             "偶发爆音：讲话别正对麦克风网罩，稍微偏 15 度。"))
    else:
        checks.append(_check("clip", "削波", "green", f"{clip * 100:.2f}%", "没有爆音。"))

    # 4) 信噪比
    if snr < PROBE_SNR_WARN:
        checks.append(_check("snr", "信噪比", "red", f"{snr:.0f}dB",
                             "人声盖不住噪声：换位置或提高音量，否则识别会整句错。"))
    elif snr < PROBE_SNR_OK:
        checks.append(_check("snr", "信噪比", "yellow", f"{snr:.0f}dB",
                             f"信噪比低于 {PROBE_SNR_OK:.0f}dB 合格线，专业术语更容易错。"))
    else:
        checks.append(_check("snr", "信噪比", "green", f"{snr:.0f}dB", "人声清楚。"))

    # 5) 啸叫 / 外放漏音
    worst = max(howl, quiet_howl)
    if worst > PROBE_HOWL_RATIO:
        checks.append(_check("howl", "啸叫/漏音", "red", f"{worst * 100:.0f}% 帧",
                             "听到持续尖响或嗡声：把扬声器音量调小、麦克风远离音箱，或戴耳机。"))
    elif worst > PROBE_HOWL_RATIO / 2:
        checks.append(_check("howl", "啸叫/漏音", "yellow", f"{worst * 100:.0f}% 帧",
                             "有轻微回授/漏音：麦克风别正对音箱，尽量别和扬声器同侧。"))
    else:
        checks.append(_check("howl", "啸叫/漏音", "green", f"{worst * 100:.0f}% 帧", "没有明显啸叫。"))

    # 6) 回声消除（浏览器侧开关，只影响外放场景）
    # 未知不等于有问题：这一项只影响"外放上课"，不该把整份报告拖成黄灯。
    if ec is None:
        checks.append(_check("echo", "回声消除", "info", "未上报",
                             "不知道浏览器有没有开回声消除；外放上课时建议打开。"))
    elif ec:
        checks.append(_check("echo", "回声消除", "green", "已开", "外放时不会把自己的声音录回来。"))
    else:
        checks.append(_check("echo", "回声消除", "yellow", "已关",
                             "外放上课建议打开回声消除，否则学生手机的声音会被录进字幕。"))

    states = [c["state"] for c in checks]
    level = "red" if "red" in states else ("yellow" if "yellow" in states else "green")
    label = {"green": "可以上课", "yellow": "能上，建议微调", "red": "先别上课，按提示处理"}[level]
    advice = [f"{c['name']}：{c['hint']}" for c in checks if c["state"] not in ("green", "info")]
    if not advice:
        advice = [f"信噪比 {snr:.0f}dB、底噪 {noise:.0f}dB、削波 {clip * 100:.2f}%，保持现在的摆位即可。"]

    return {
        "ok": level == "green",
        "level": level,
        "label": label,
        "verdict": base["verdict"],
        "checks": checks,
        "advice": advice,
        "metrics": {
            "noise_db": noise,
            "speech_db": base["rms_db"],
            "snr_db": snr,
            "clip_ratio": clip,
            "howl_ratio": round(worst, 3),
            "quiet_seconds": round(quiet.size / sample_rate, 2) if quiet.size else 0.0,
            "talk_seconds": round(talk.size / sample_rate, 2),
            "sample_rate": sample_rate,
        },
        "suggest_gain": _suggest_gain(talk_rms, "low" if talk_rms < PROBE_LOW_RMS else base["verdict"]),
    }
