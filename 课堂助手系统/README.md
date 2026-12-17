# ClassFlow AI 2.0 — 智课随行（实时语音字幕与智能教务平台）

ClassFlow AI 2.0 是对原课堂助手系统从前端到后端、从语音管线到数据存储的**全链路重构版**。系统打通「账号体系 → 班级课表 → 超星式开课签到 → 高精度低延迟三行实时字幕 → 上课内容三大沉淀模块 → 语音交互自动捕获 → 班级与课程数据看板」完整闭环。

> 历史 v1 代码已完整归档于 Git 分支 `backup/v1-legacy`，主分支为全新重构的 v2 架构。

---

## 核心功能链路

1. **三角色账号体系（学生 / 教师 / 管理员）**
   - 注册 / 登录 / 改密（PBKDF2-SHA256 密码哈希 + Bearer Token + RBAC 权限控制）。
   - 管理员控制台：全站概览、用户启用/停用/角色调整、班级与课程监控、操作审计日志。
   - 首次启动自动创建默认管理员账号：`admin / admin123`（可通过环境变量 `CLASSROOM_ADMIN_USER` / `CLASSROOM_ADMIN_PASSWORD` 覆盖）。

2. **超星学习通式教学与教务管理**
   - **班级与邀请码**：教师创建班级自动生成 6 位邀请码（支持自由加入或审批入班、邀请码轮换）。
   - **课程与周课表**：班级下创建课程与周一至周日可视化课表；上传 `.pdf`（PyMuPDF）/ `.pptx` / `.docx` / `.txt` / `.md` 课程知识库，自动切块、提取专业热词并构建向量检索索引。
   - **开课 / 考试与签到**：教师选择课程、设置是否自动开启签到、点击「开始上课」或「开始考试」；全班学生实时收到站内与课堂内签到通知并一键签到，考勤状态（出勤 / 迟到 / 请假 / 缺勤）自动汇总。

3. **高精度、低延迟实时语音转字幕（重点引擎）**
   - **双阶段流式混合管线**：
     - **前端采集**：Web `AudioWorklet` 实时采集 + 重采样至 `16 kHz PCM`，无阻塞 WebSocket 推流。
     - **神经语音活动检测（VAD）**：`Silero VAD (ONNX)` + `280 ms Pre-Roll` 环形前置缓冲，彻底杜绝句首吞字。
     - **Pass-1 实时流式识别**：`sherpa-onnx` 真流式 `Streaming Paraformer (中英双语)`（可选环境变量 `CLASSROOM_STREAM_MODEL=zipformer` 切换为支持动态热词注入的 `Streaming Zipformer`），所有 ONNX 推理均放入线程池，不阻塞 FastAPI 事件循环。
     - **Pass-2 异步离线精修**：切句后立即广播首版文本，后台异步由 `SenseVoice-small` 补齐标点与逆文本规整（ITN），再经 `MacBERT4CSC` 保守同音错字纠错与课程热词拼音纠错，完成后通过 `utterance_refined` 原地平滑更新。
     - **3D-Speaker 声纹识别**：512 维教师声纹注册与在线自适应比对，自动识别非教师插话。
   - **严控近三行实时字幕**：课堂主视图实时字幕模块严格只展示**最近 3 行**（稳定定稿文本与正在识别的尾部流式文本视觉区分，不闪屏、不堆叠），所有完整语音文本自动归档至「上课内容」模块。

4. **上课内容三大子模块（`/content/:code`）**
   - **重点摘要**：类成熟会议软件级纪要（一句话总览 TL;DR、关键词标签、带时间戳分章节要点、自动捕获事件汇总、知识库引用溯源）。**优先使用 `bge-small-zh-v1.5 (int8)` 向量 + BM25 混合检索匹配教师上传的知识库**；无知识库时直接由本地 Ollama 或 OpenAI 兼容远程 API 模型基于全记录提炼。
   - **课程全记录**：按上课时间轴（`mm:ss`）完整呈现所有发言，支持关键词搜索、只看重点筛选、教师在线纠错（自动学习新热词），配合吸底音频播放器（HTTP `206 Range` 流式 WAV）点击任意一句即可**同步回听原声**。
   - **课后思维导图**：基于 `markmap-lib` + `markmap-view` 渲染真实可交互思维导图（缩放、自适应居中、点击节点时间锚点跳听原声、一键导出 SVG / PNG / Markdown），同样遵循「知识库优先匹配 → 本地/API 大模型生成」链路。

5. **课堂语音交互与自动捕获**
   - **自动识别捕获**：上课过程中自动识别点名到的学生姓名、随堂练习、布置的课后作业，并交由本地 Ollama 或远程 API 进行书面语润色（带数字与截止日期事实守卫）。
   - **教师手动审核发布**：识别到的作业 / 随堂测候选**仅展示给教师**，由教师核对修改标题、截止时间与内容后手动选择发布，未发布前学生不可见。
   - **细节语音小功能**：教师按住说固定语音指令（下一页 / 这是重点 / 布置作业 / 点名 / 下课）、学生低声私密 RAG 追问（结合本课记录与知识库仅本人可见回答）、学生三态无声反馈（懂了 / 没懂 / 再讲一遍，多人没懂自动触发教师红条预警）、举手排队、实时随堂投票。

6. **班级与课程数据看板**
   - 集成 ECharts 可视化图表：班级综合出勤率仪表盘、历次课次出勤与发言趋势双轴折线图、学生维度考勤/作业提交/均分明细表、以及所有历史上课产出（重点摘要、全记录、思维导图）一键回看。

---

## 技术栈架构

| 层级 | v2 重构技术栈 | 替换掉的旧技术 |
| --- | --- | --- |
| **前端应用** | React 19 + TypeScript + Vite 6 + Tailwind CSS v4 + ECharts + Markmap + Lucide | 原生散装 HTML/CSS/JS + 简易 Canvas 导图 |
| **桌面外壳** | `pywebview`（Windows 系统级 Edge WebView2） | PyQt5 + Chromium 83 QtWebEngine |
| **后端服务** | FastAPI + Uvicorn + 统一认证 WebSocket (`/ws/classroom/{code}`) | 单体大文件 + 双散装 WebSocket |
| **数据存储** | 规范化 SQLite WAL（17 张关系表）+ 原生 PCM/WAV 音频存储 | 单表每 2 秒全量 JSON 快照 |
| **语音引擎** | Silero VAD + PreRoll + Streaming Paraformer/Zipformer + SenseVoice Pass-2 + MacBERT4CSC + 3D-Speaker | 离线 Paraformer 伪流式切片 |
| **语义与大模型** | `bge-small-zh-v1.5-onnx (int8)` + BM25 混合检索 + 本地 Ollama / 远程 OpenAI 兼容 API 双模网关 + PyMuPDF | 字面相似度 + 不支持 PDF |

---

## 快速启动

### 1. 安装后端依赖

```powershell
cd D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统
python -m pip install -r requirements.txt
```

### 2. 启动桌面客户端（推荐）

直接双击 `启动.bat`，或在终端执行：

```powershell
python desktop.py              # 启动本机 Edge WebView2 桌面端（默认 8000 端口）
python desktop.py --lan        # 局域网模式（学生手机/电脑可通过局域网 IP 加入）
python desktop.py --browser    # 使用系统默认浏览器打开
python desktop.py --port 8010  # 指定端口
```

### 3. 前端二次开发（可选）

生产构建产物已内置于 `frontend/dist/`，由 FastAPI 直接托管。如需修改前端代码：

```powershell
cd D:\Xuzj\ky\Project\ybrbigwork\课堂助手系统\frontend
npm install
npm run dev    # 开发模式（Vite 代理 /api 与 /ws 至 127.0.0.1:8000）
npm run build  # 重新编译生产包至 frontend/dist
```

---

## 模型与环境变量配置

本地推理模型默认从仓库根目录 `../models/` 读取（纯离线可用，可通过 `CLASSROOM_MODELS_DIR` 指定自定义目录）：

- `silero_vad.onnx` — Silero 神经 VAD
- `sherpa-onnx-streaming-paraformer-bilingual-zh-en` — 默认实时流式 ASR（中英双语）
- `sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23` — 可选动态热词流式 ASR（`CLASSROOM_STREAM_MODEL=zipformer`）
- `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17` — Pass-2 离线标点/ITN 精修
- `macbert4csc-onnx` — 中文同音错字保守纠错
- `bge-small-zh-v1.5-onnx` — int8 量化中文语义向量检索
- `3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx` — 教师声纹核验

大模型加工（重点摘要、思维导图、作业润色、学生私密追问）支持在界面右上角 **「模型设置」** 中随时切换：
- **本地优先（auto）**：优先调用本机 Ollama（默认 `http://127.0.0.1:11434`，推荐 `ollama pull qwen2.5:7b`），不可用时自动切远程 API 或规则兜底。
- **仅本地 Ollama（ollama）**：全程纯离线，课堂数据不出本机。
- **仅远程 API（api）**：兼容 OpenAI / DeepSeek / 通义千问等 OpenAI 协议接口，支持一键测试延迟。

---

## 目录结构

```text
课堂助手系统/
├─ 启动.bat                     # Windows 一键启动脚本
├─ desktop.py                   # pywebview (Edge WebView2) 现代桌面外壳
├─ requirements.txt             # Python 依赖清单
├─ backend/
│  └─ app/
│     ├─ main.py                # FastAPI 入口、生命周期预热、SPA 静态托管
│     ├─ config.py              # 环境变量与模型路径配置
│     ├─ db.py                  # 17 张规范化 SQLite WAL 表结构与初始化
│     ├─ core/                  # security.py / llm.py / parser.py (PDF/PPTX/DOCX)
│     ├─ speech/                # vad.py / asr.py / speaker.py / audio_store.py / pipeline.py
│     ├─ intelligence/          # retrieval.py (BGE+BM25) / text_nlp.py / capture.py / synthesizer.py
│     └─ api/                   # auth / classes / courses / sessions / assignments / admin / system / ws
├─ frontend/
│  ├─ src/
│  │  ├─ pages/                 # LoginPage / PortalPage / ClassDetailPage / ClassroomPage / ContentPage / AdminPage
│  │  ├─ components/            # Navbar / ModelConfigModal / EChartBox / MarkmapViewer
│  │  └─ lib/                   # api.ts / audio.ts (AudioWorklet 16kHz 采集器)
│  └─ dist/                     # Vite 生产构建产物
└─ tools/
   └─ verify_v2_full_chain.py   # 全链路端到端自动化验收脚本（含真实音频 WS 推流）
```
