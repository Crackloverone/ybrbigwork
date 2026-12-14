# 语音模块评测脚本（复现用）

四个脚本对应《语音交互模块评测报告》第九～十二节。全部只依赖仓库内的模型与
`tools/_tts/` 里的合成音频，不需要联网、不需要起服务。

先设模型目录（仓库根的 `models/`）：

```powershell
$env:CLASSROOM_MODELS_DIR="<仓库根>\models"
```

| 脚本 | 对应报告 | 跑法 | 产出 |
| --- | --- | --- | --- |
| `_asr_cmp.py` | 9.1 三模型对比 | `python tools/_asr_cmp.py` | 控制台表格 + `tools/_asr_cmp.json` |
| `_spk_calib.py` | 第十节 声纹阈值 | `python tools/_spk_calib.py` | 类内/类间分布、阈值扫描、`tools/_spk_calib.json` |
| `_farfield.py` | 第十一节 远场九宫格 | `python tools/_farfield.py` | `tools/_farfield.json` |
| `_extract_eval.py` | 第十二节 抽取 F1 | `python tools/_extract_eval.py` | `tools/_extract_eval.json` |

## 音频语料

- `tools/_tts/eval_lecture.wav` + `.txt`：41.9 s / 138 字，用于 CER 对比（A/B/C 三组）。
- `tools/_tts/spk/{音色}_{0,1,2}.wav`：3 音色 × 3 句，用于声纹标定。
- `tools/_tts/lect/s1..s5.wav` + `.txt`：5 段课堂语料，共 55 句、4.4 分钟，用于抽取评测。

语料由 Windows 内置 TTS（`System.Speech`）合成，可现场重新生成；重新生成后
CER 会有几十个字的漂移，属正常。

## 三条必须写进报告的声明

1. **仿真而非真人**：远场是"低通 + 指数混响 + 定 SNR 白噪"仿真；语料是 TTS。
   所有数字都不能当成真实课堂录音的结论，只能当"相对退化"和"阈值合理性"的证据。
2. **调用粒度**：第 12 节的 P/R 是**句级**调用 `classify` 得到的。同一套规则跑整段
   文本会得到完全不同的数字（实测端到端召回从 100% 掉到 40%），报告里必须标注粒度。
3. **未测项**：说话人 DER、真实课堂 CER、命令误触发率、用户实验（理解测验 /
   NASA-TLX / SUS）都还没有数据，不能写成"已优化"。

## 已知模型限制

- 流式 Paraformer 不支持解码期热词（无 softmax 接口），只能走 `textproc.correct_with_hotwords` 后处理。
- 流式 zipformer 支持 `hotwords_file`，但必须配 `decoding_method="modified_beam_search"`，且 14 M 模型 CER 17–20%，仅适合低配兜底。
- 流式 Paraformer 的首字约 700 ms 由模型导出时的 chunk 决定，sherpa-onnx 2.0.1 没有 `chunk_size` 参数可调。
