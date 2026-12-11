# 课堂听讲助手

面向全体学生的课堂语音字幕与知识整理系统：老师一个麦克风，课堂内容实时转成三行字幕，课后自动产出重点摘要、带时间轴的全记录和思维导图。后排听不清、走神漏一句、笔记跟不上，都能靠它补回来；听障同学同样适用。

不是"把声音转成字"，而是"把一节课变成看得懂、可回看、可追问的东西"。

> 语音交互系统设计课程大作业 · 第 2 组（许展骏、陈子轩、王依娴、苗朦戈）

## 这个仓库里有什么

| 目录 | 内容 |
| --- | --- |
| `课堂助手系统/backend/` | FastAPI 服务端：双音频通道、VAD 切句、Paraformer 识别、声纹核验、内容抽取 |
| `课堂助手系统/web/` | 老师端、学生端、工作台、复盘页、导图页（原生 JS，零构建） |
| `课堂助手系统/tools/` | 验收脚本、评测脚本、离线打包脚本 |
| `课堂助手系统/docs/` | 架构设计、评测报告与数据 |
| `课堂助手系统/packaging/` | Windows 一键启动脚本 |
| `*.docx` | 开题报告等课程材料 |

## 跑起来

完整步骤（含装环境、放模型、常见报错）见 **[加入指南.md](加入指南.md)**。最短路径：

```bash
git clone https://github.com/Crackloverone/ybrbigwork.git
cd ybrbigwork/课堂助手系统
pip install -r requirements.txt
# 模型单独下载后放到 ybrbigwork/models/（208 MB，不进仓库）
cd backend && python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

浏览器打开 `http://127.0.0.1:8000`。

## 一起改这个项目

本项目是自由协作，不切分模块归属，谁有空谁上。规则见 **[CONTRIBUTING.md](CONTRIBUTING.md)**，只有三条：先 `pull`、大文件不进库、不 `force push`。

## 关于模型和离线包

识别模型（208 MB）和 Windows 离线安装包（218 MB）都不在仓库里，找组内成员要网盘链接。仓库只放源码、文档和小于 2 MB 的测试音频。

## 技术栈

FastAPI + WebSocket + sherpa-onnx（Paraformer-zh-small）+ 3D-Speaker 声纹 + 原生 JS / AudioWorklet，全部本地推理，模型与音频不出设备。
