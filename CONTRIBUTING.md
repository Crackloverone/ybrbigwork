# 团队协作约定（4 人）

> 项目：课堂听讲助手（语音交互系统设计，第 2 组）
> 仓库根目录就是 `ybrbigwork`，代码在 `课堂助手系统/`，报告与开题材料在根目录。

## 一、谁管哪块

按开题报告的分工，每人主责一个模块，联调和文档全员参与。**主责模块的目录，别人不直接改，要改先打招呼。**

| 成员 | 主责 | 主要目录/文件 |
|---|---|---|
| 许展骏 | 语音前端与识别：采集、VAD、Paraformer、声纹 | `backend/app/asr/`、`backend/app/pipeline.py`、`web/assets/recorder.js`、`web/assets/pcm-worklet.js` |
| 成员二 | 服务端与实时通道：双通道、会话状态、断线补偿、隐私过滤 | `backend/app/main.py`、`backend/app/store.py`、`backend/app/config.py` |
| 成员三 | 前端与课堂交互：老师端/学生端界面、字幕渲染、回看、术语卡 | `web/*.html`、`web/assets/teacher.js`、`web/assets/student.js`、`web/assets/unify.css` |
| 成员四 | 内容理解与评测：摘要/作业/导图、知识库匹配、评测脚本与数据 | `backend/app/content.py`（及其同类）、`tools/`、`docs/评测/` |

改别人的文件不是禁止，但必须：先在小群说一声 → 只改自己那段 → PR 里写清楚为什么动它。

## 二、分支模型（够用就好，别上 GitFlow）

- `main`：随时可以跑起来、可以答辩演示。**不直接 push**，只通过合并进入。
- `dev`：日常集成分支，功能做完先合到这里，每周固定时间把 `dev` 合进 `main`。
- `feat/<模块>-<一句话>`：自己的活，例如 `feat/voice-vad-tune`、`feat/web-attendance`。
- `fix/<问题>`：修 bug，例如 `fix/ws-reconnect`。

小改动（改文案、改样式数值）可以直接在 `dev` 上改，改完立刻 push，别攒着。

## 三、每天的标准动作

```bash
# 1. 开工前先同步，别在旧代码上写新功能
git switch dev
git pull --rebase

# 2. 开自己的分支
git switch -c feat/web-attendance

# 3. 写代码，小步提交
git add 具体文件            # 不要 git add -A，容易带进 db 和日志
git commit -m "feat(web): 签到卡片补到场人数"

# 4. 推上去，提 PR 合到 dev
git push -u origin feat/web-attendance
```

PR 要求：标题写清模块，描述里写「改了什么 / 怎么验证的」，**至少 1 人 review 后合并**。合并用 squash 或普通合并都行，但别用 force push 覆盖别人的提交。

## 四、冲突最容易炸的几个文件

`teacher.js`（82 KB）、`student.js`、`main.py`（114 KB）、`store.py` 是四个人的公共战场，两个人同时大改必然冲突。

处理办法：

1. 动这几个文件前，群里问一句「我现在改 teacher.js 的签到部分，半小时内别动」。
2. 只改自己负责的函数/区块，别顺手格式化整个文件（一格式化，diff 全是你的，别人的改动全被冲掉）。
3. 样式改动集中在 `web/assets/unify.css`，别散落到各个 html 的 `<style>` 里。

## 五、绝对不能进仓库的东西

`.gitignore` 已经挡住这些，但提交时仍然要看清 `git status`：

- `models/`（208 MB 模型）、`dist/`（218 MB 安装包）、`课堂助手系统/build/`（打包临时目录，370 MB）
- `*.db`（课堂数据）、`backend/data/audio/`、`backend/data/labels/`、各种 `.log/.err/.out`
- 任何 API Key。密钥只走环境变量（`CLASSROOM_*`），不写进 `config.py` 的默认值里。

模型和安装包怎么给同学：模型各自本地放一份（问许展骏要网盘链接），安装包发到群文件或仓库的 Release 附件，**不要 git push**。

## 六、第一次加入（同学照抄）

```bash
git clone <仓库地址> ybrbigwork
cd ybrbigwork/课堂助手系统
pip install -r requirements.txt
# 把 models 放到 ybrbigwork/models/（问组长要）
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000   # 在 backend 目录下执行
```

跑起来后打开 `http://127.0.0.1:8000`，能进登录页就说明环境通了。

## 七、提交信息写法

`类型(模块): 做了什么`，一句话说清，别写「update」「修改」。

- `feat(voice): 断句阈值按讲课/指令分两档`
- `fix(web): 学生端刷新后字幕不跟随后端`
- `docs(report): 补评测章节的延迟预算表`
- `chore(release): 重建离线包`
