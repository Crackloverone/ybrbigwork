"""全局配置：模型路径、音频参数、阈值。"""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent          # .../课堂字幕系统/backend/app
BACKEND_DIR = APP_DIR.parent                        # .../backend
PROJECT_DIR = BACKEND_DIR.parent                    # .../课堂字幕系统
REPO_DIR = PROJECT_DIR.parent                       # .../ybrbigwork
WEB_DIR = PROJECT_DIR / "web"
DATA_DIR = BACKEND_DIR / "data"

def _models_dir() -> Path:
    """模型目录：先看环境变量，再找"程序同级 models"，最后回退到仓库根。

    离线包把 models 放在包根（与 backend 同级），而仓库里 models 在仓库根，
    两种布局都要能命中——否则打包后 models 永远找不到，流式模型直接失效。
    """
    env = os.environ.get("CLASSROOM_MODELS_DIR")
    if env:
        return Path(env)
    for cand in (PROJECT_DIR / "models", REPO_DIR / "models"):
        if cand.exists():
            return cand
    return REPO_DIR / "models"


MODELS_DIR = _models_dir()

# 16k 单声道，与所有模型对齐
SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SIZE = SAMPLE_RATE * FRAME_MS // 1000          # 320 采样点

# 端点检测
SILENCE_HANGOVER_MS = 560      # 静音超过该时长判定一句结束（低于此值会把逗号停顿切碎）
MIN_SPEECH_MS = 300            # 短于该时长视为噪声，丢弃
MAX_SEGMENT_MS = 9000          # 单句最长，超过强制切分
PARTIAL_INTERVAL_MS = 400      # 部分结果刷新间隔

# 能量 VAD
VAD_INIT_NOISE = 0.004
VAD_NOISE_RATIO = 2.4
VAD_MIN_THRESHOLD = 0.006

# 学生低声指令
COMMAND_MAX_MS = 3500
COMMAND_SILENCE_MS = 380

# 低延迟档位：老师端可一键切换，首字更快上屏，代价是切句更碎
FAST_HANGOVER_MS = 430
FAST_PARTIAL_MS = 240

# 首字流式：语音一起就解 200ms 前缀，不等攒够 800ms。
# 实测 200ms 音频解码 16ms，能稳定吐出前两个词，首字在 300ms 内上屏。
STREAM_FIRST_MS = 200
STREAM_STEP_MS = 240

# ---- 自适应断句：不再用固定 430ms 一刀切 ----
# 讲到"因为/所以/也就是说"这类词时不能切；句末带问号/句号时反而要快切。
ADAPTIVE_HANGOVER = os.environ.get("CLASSROOM_ADAPTIVE", "1") != "0"
HANGOVER_MIN_MS = 220
HANGOVER_MAX_MS = 1000
HANGOVER_EXTEND_MS = 200       # 尾部是连接词/顿号时延长
HANGOVER_SHRINK_MS = 180       # 尾部是终结标点时提前收
LONG_SPEECH_MS = 6500          # 一句话已经很长，别再拖，尽快切
LONG_SPEECH_HANGOVER_MS = 300
FAST_SPEECH_CPS = 6.5          # 语速（字/秒）超过这个值，说明还没说完
FAST_SPEECH_EXTEND_MS = 60

# ---- 稳定前缀提交：只有连续多次解码都一致的前缀才"钉住"，减少回改 ----
STREAM_COMMIT_MIN = 5          # 至少这么长的公共前缀才提交
STREAM_CONFIRM = 2             # 同一前缀连续出现几次才算稳定

# ---- 断句两档：讲课要"整句"，语音指令要"快" ----
# 讲课实测：560ms 收句最稳，短于 450ms 会在"因为/所以"处把从句切碎；
# 指令只有两三个字，等 300ms 就够，等久了老师会以为没反应。
LECTURE_HANGOVER_MS = int(os.environ.get("CLASSROOM_LECTURE_HANGOVER", "560"))
COMMAND_HANGOVER_MS = int(os.environ.get("CLASSROOM_CMD_HANGOVER", "300"))

# ---- 声学自检 / 10 秒校准 ----
PROBE_SECONDS = 3.0
PROBE_SECONDS_QUIET = 3.0      # 校准第一段：请安静，测本底噪声
PROBE_SECONDS_TALK = 7.0       # 校准第二段：请朗读一句话，测音量与削波
PROBE_SILENT_RMS = 0.0035      # 低于此值当作没声音
PROBE_LOW_RMS = 0.012          # 太小声 / 离麦太远
PROBE_GOOD_RMS = 0.03          # 1 米内正常讲课大约在这个量级
PROBE_CLIP_RATIO = 0.008       # 削波采样占比超过此值判爆音
PROBE_SNR_OK = 12.0            # 信噪比合格线（dB）
PROBE_SNR_WARN = 8.0           # 低于此值判"环境太吵"
PROBE_NOISE_MAX_DB = -42.0     # 底噪高于此值判环境太吵
PROBE_HOWL_RATIO = 0.18        # 窄带尖峰帧占比超过这个值，判"像啸叫/回授"

# ---- 低置信：没有 softmax 可用时，用"声学质量 + 前缀一致 + 前后解码一致"合成 ----
CONF_LOW = 0.72
CONF_SUSPECT_MIN_CHARS = 2

# ---- 原声回放：只存老师通道，16k 单声道 16bit（约 1.9MB/分钟） ----
AUDIO_ENABLED = os.environ.get("CLASSROOM_AUDIO", "1") != "0"
AUDIO_DIR = DATA_DIR / "audio"
AUDIO_MAX_MIN = int(os.environ.get("CLASSROOM_AUDIO_MAX_MIN", "100"))
AUDIO_CLIP_DEFAULT_S = 6.0     # 点一句默认回放多长
AUDIO_KEEP_DAYS = int(os.environ.get("CLASSROOM_AUDIO_KEEP_DAYS", "7"))

# 课程码限流：4 位码只有 9000 种，必须挡住枚举和刷屏
JOIN_WINDOW_S = 60
JOIN_LIMIT_PER_IP = 30          # 同一出口 IP 每分钟加入次数（刷新也计数，校园网共用出口留余量）
JOIN_CONCURRENT_PER_IP = 40     # 同一出口 IP 同时在线连接数
SESSION_MAX_MEMBERS = int(os.environ.get("CLASSROOM_MAX_MEMBERS", "80"))   # 单课堂花名册上限（含离线）
SESSION_MAX_ONLINE = int(os.environ.get("CLASSROOM_MAX_ONLINE", "60"))     # 单课堂同时在线上限
CODE_LOOKUP_LIMIT = 30          # 同一 IP 每分钟最多查 30 次"不存在的课程码"

# 声纹核验：判断这一段是不是老师本人在讲（发现课堂上有人插话）
SPEAKER_MODEL = MODELS_DIR / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
SPEAKER_ENABLED = os.environ.get("CLASSROOM_SPEAKER", "1") != "0"
# 三态阈值依据（tools/_spk_calib.py 实测，3 音色 × 3 句 TTS）：
#   同人相似度 0.891~0.929（均值 0.909）；不同人 0.425~0.467（均值 0.444）。
#   0.66 = 两者几何中点略上，合成音下 FRR/FAR 均为 0；真人课堂再用老师注册段复核。
SPEAKER_SAME = float(os.environ.get("CLASSROOM_SPEAKER_SAME", "0.66"))
SPEAKER_MIN_MS = 1800          # 太短的段落不值得做声纹，也避免拖慢主链路
SPEAKER_ENROLL_S = 10.0        # 课前注册声纹时长：10 秒足够覆盖音色，又不让老师等
# 混音段（两人 50ms 交替）三窗稳定性实测 0.611，单人连说两句 0.842 → 取 0.70 才能切开
SPEAKER_MIX_SIM = float(os.environ.get("CLASSROOM_SPEAKER_MIX_SIM", "0.60"))
SPEAKER_UNKNOWN_SIM = 0.48     # 仅用于报告分层（低于此值必然 unknown）；判定已并入 else 分支

# ---- 双通道抢话仲裁：学生按住说话时，老师通道先别收句 ----
# 学生手机外放会被老师电脑的麦克风收进去，不门控就会把学生的声音算成讲课内容。
TALK_GATE_TAIL_MS = 450        # 学生松手后再静音这么久才恢复老师通道

# 滚动摘要：最近几条压成"这一段在讲什么"
DIGEST_WINDOW = 6
DIGEST_MIN_INTERVAL = 10.0     # 课堂秒，最快刷新间隔
DIGEST_MAX_CHARS = 52

# 学生三态反馈
FEEDBACK_ALERT_N = 2           # 同一条有几个"没懂"就提醒老师重讲
FEEDBACK_RECENT = 12           # 老师端热度条保留的条目数

ASR_ENGINE = os.environ.get("CLASSROOM_ASR", "auto")   # auto | sherpa | demo

# 语音待办润色：本机 Ollama；连不上就退回本地规则，功能不依赖它
OLLAMA_URL = os.environ.get("CLASSROOM_OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("CLASSROOM_OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_TIMEOUT = float(os.environ.get("CLASSROOM_OLLAMA_TIMEOUT", "30"))
OLLAMA_THREADS = int(os.environ.get("CLASSROOM_OLLAMA_THREADS", "4"))   # 给 ASR 留 CPU
OLLAMA_ENABLED = os.environ.get("CLASSROOM_OLLAMA", "1") != "0"
TASK_MAX_CHARS = 120

# 多语言字幕：中文讲、英/日译文；默认用 3b，7b 更准但会挤占识别 CPU
TRANSLATE_ENABLED = os.environ.get("CLASSROOM_TRANSLATE", "1") != "0"
TRANSLATE_MODEL = os.environ.get("CLASSROOM_TRANSLATE_MODEL", "qwen2.5:3b")
TRANSLATE_TIMEOUT = float(os.environ.get("CLASSROOM_TRANSLATE_TIMEOUT", "25"))
TRANSLATE_THREADS = int(os.environ.get("CLASSROOM_TRANSLATE_THREADS", "4"))
TRANSLATE_MAX_CHARS = 420
TRANSLATE_QUEUE = 60              # 一节课最多排这么多句，超了丢最旧，别让模型追着整节课跑

# 隐私：命中即整句过滤，不投学生屏
PRIVACY_PATTERNS = [
    r"1[3-9]\d{9}",                       # 手机号
    r"\d{17}[\dXx]",                      # 身份证
    r"\d{6,12}",                          # 学号 / 工号
    r"(\d{1,3}|[一二三四五六七八九十百零]{1,5})\s*分(?:的|以上|以下|左右|的同学)",   # 分数
    r"(?:考|排|第)\s*(\d{1,3}|[一二三四五六七八九十]{1,3})\s*名",                    # 名次
]
PRIVACY_KEYWORDS = [
    "成绩", "分数", "排名", "挂科", "补考", "绩点",
    "家庭", "父母", "家长", "病情", "医院", "诊断",
    "住址", "电话", "身份证", "学号", "工资", "欠款",
    "不及格", "留级", "退学", "休学", "抑郁症", "低保", "贫困", "补助", "手术", "药费",
]

# 口头禅 / 冗余词，压缩时剔除
FILLERS = [
    "这个", "那个", "就是说", "也就是说", "对吧", "是吧", "对不对",
    "是不是", "好不好", "那么", "然后呢", "其实", "你看", "大家看",
    "我们来看", "我们来看一下", "啊", "嗯", "呃", "哦", "呢",
]

