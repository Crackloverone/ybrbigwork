# 协作约定（自由协作版）

> 项目：课堂听讲助手（语音交互系统设计，第 2 组）
> 仓库根目录就是 `ybrbigwork`，代码在 `课堂助手系统/`，报告与开题材料在根目录。

新同学先看 [加入指南.md](加入指南.md)，从装环境到第一次提交都写了。

这个项目**不切分模块归属**，谁有空谁上，谁碰哪块都行。没有归属就没法靠"这不是我负责的"来挡冲突，所以规则只有三条，都是为了让四个人同时改也不至于互相踩。

## 三条硬规则

**1. 动手前先同步，动完尽快推。**

```bash
git pull --rebase          # 开工第一件事
# ...写代码...
git add 具体文件            # 不要 git add -A
git commit -m "feat(web): 签到卡片补到场人数"
git push
```

攒三天再推，等于把三天里所有人的改动都变成你的冲突。

**2. 大文件、数据库、日志永远不进库。**

`models/`、`dist/`、`课堂助手系统/build/`、`*.db`、日志都已在 `.gitignore` 里。提交前扫一眼 `git status`，看到这些东西就是有问题。模型和安装包走群文件或 Release，不要 push。

**3. 不 force push，不改写别人已经推上去的提交。**

`git push -f` 会把别人的工作直接抹掉，且无法恢复。真需要回退，开一个新提交反向改回去。

## 分支怎么用

- `main`：随时能跑起来、随时能演示的状态。联调通过才合进来。
- 日常改动：直接推一个自己的分支，改完合到 `main`；小改动（文案、样式数值、文档）直接推 `main` 也行。
- 分支名带自己的活：`feat/voice-vad`、`fix/ws-reconnect`、`docs/report`。

两个人同时改同一块时，谁先推谁赢，后推的人负责 `git pull --rebase` 解决冲突——这是自由协作的代价，比排班省事。

## 冲突最容易炸的地方

`teacher.js`（82 KB）、`student.js`、`main.py`（114 KB）、`store.py` 是四个人的公共战场。两个人同时大改必然冲突，一冲突就是几十处。

- 动这几个文件前，群里说一句"我在改 teacher.js 的签到部分"。
- 只改自己负责的函数，**别顺手格式化整个文件**——一格式化，diff 全是你的，别人的改动全被冲掉。
- 样式改动优先堆到 `web/assets/unify.css`，别散到各个 html 的 `<style>` 里。

## 一个人一台机器怎么跑起来

```bash
git clone https://github.com/Crackloverone/ybrbigwork.git
cd ybrbigwork/课堂助手系统
pip install -r requirements.txt
# 把 models 目录放到 ybrbigwork/models/（问许展骏要，208 MB，不进仓库）
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`，能进登录页就说明环境通了。

## 报错/改崩了怎么办

- 想丢掉自己所有未提交的改动：`git restore .`（不可恢复，先确认）
- 想看某次改动是谁改的：`git log -p -1 文件名`
- 推不上去提示 non-fast-forward：`git pull --rebase` 再推
- 实在乱了：先 `git stash` 存一下，再叫人来一起看，别硬 reset
