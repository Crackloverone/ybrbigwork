# 生成评测语料（Windows 内置 TTS，16k 单声道）
# 用法：powershell -ExecutionPolicy Bypass -File tools\_tts\make_corpus.ps1
# 产物：eval_lecture.wav/.txt、spk\*.wav、lect\s1..s5.wav/.txt
# 说明：TTS 音色决定基频，重跑后 CER 会有几十个字的漂移，属正常。

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Definition
Add-Type -AssemblyName System.Speech
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)

function New-Wav($path, $voice, $text, $rate = 0) {
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoice($voice)
    $s.Rate = $rate
    $s.SetOutputToWaveFile($path, $fmt)
    $s.Speak($text)
    $s.SetOutputToNull()
    $s.Dispose()
    [IO.File]::WriteAllText([IO.Path]::ChangeExtension($path, ".txt"), $text, [Text.Encoding]::UTF8)
}

# ---------- 1. 41.9 s 长样本（CER 三模型对比用）
$eval = "同学们好，今天我们讲二叉树的遍历。二叉树的遍历分为前序、中序和后序三种。前序遍历的顺序是根节点、左子树、右子树。中序遍历的顺序是左子树、根节点、右子树。后序遍历是左子树、右子树、根节点。考试会考这三种遍历顺序，请务必记住。下面这道题请大家思考。"
New-Wav (Join-Path $here "eval_lecture.wav") "Microsoft Huihui Desktop" $eval

# ---------- 2. 声纹标定语料：3 音色 × 3 句
$spkTexts = @(
    "今天我们讲二叉树的遍历，前序遍历的顺序是根节点、左子树、右子树。",
    "请同学们翻到课本第一百二十页，看一下第三部分的图示。",
    "这道题的答案是七点五，注意单位之间的换算关系。"
)
$spkDir = Join-Path $here "spk"
New-Item -ItemType Directory -Force -Path $spkDir | Out-Null
foreach ($v in @{ huihui = "Microsoft Huihui Desktop"; kangkang = "Microsoft Kangkang"; yaoyao = "Microsoft Yaoyao" }.GetEnumerator()) {
    for ($i = 0; $i -lt 3; $i++) {
        New-Wav (Join-Path $spkDir "$($v.Key)_$i.wav") $v.Value $spkTexts[$i]
    }
}
# 注：Yaoyao 与 Kangkang 多数 Windows 中文环境共用同一音库（相似度≈1.0），
#     标定时应剔除，见 tools/_spk_calib.py 的说明。

# ---------- 3. 抽取评测语料：5 段课堂，共 55 句、4.4 分钟
$lect = @{
    s1 = "同学们好，今天这节课我们讲二叉树的遍历。遍历的意思是按某条搜索路径走遍每一个结点，每个结点只访问一次。树的遍历分为三种，前序遍历、中序遍历和后序遍历。前序遍历是根结点、左子树、右子树。中序遍历是左子树、根结点、右子树。后序遍历是左子树、右子树、根结点。这个顺序一定要背下来，考试必考。大家看屏幕上这棵树，如果我问前序遍历的结果，应该先访问 A 再访问 B。这里要注意，左子树空了就直接跳过，不要停顿。下面我们做一道随堂练习，请大家把书上第三题的前序序列写出来。这节课的作业是课后习题五和六，下周一上课前交。最后说一句题外话，下周二我们要换教室，大家注意看通知。"
    s2 = "今天讲注意力机制。Transformer 是 2017 年提出的一种模型结构，它完全放弃了循环神经网络。核心是自注意力，每个位置都能看到全句。计算方式是 Q 乘 K 的转置，再除以根号 d，最后做 softmax。这里 d 一般取 64。考试会考这个公式，务必记住。随堂测是写出注意力权重的计算步骤。作业是复现论文里的多头注意力，下周三交。这个公式一定要注意符号顺序，不能写反。例如刚才那个例子，如果 d 取零会怎么样，大家可以想一想。"
    s3 = "这节课讲进程调度。进程有三种状态，就绪、运行、阻塞。调度算法有先来先服务、短作业优先、时间片轮转。时间片一般设 10 到 100 毫秒。死锁的四个必要条件必须背下来，互斥、占有并等待、不可剥夺、循环等待。这四个条件是考试重点，一定会考。随堂练习是判断下面这个场景会不会发生死锁。作业是课后第三题，请写在作业本上。刚才有同学问为什么要限制时间片长度，这个问题很好。简单说就是防止一个进程长期占用处理器。"
    s4 = "今天讲数据库索引。索引的本质是用空间换时间。B+ 树是最常用的索引结构，高度一般是三层到四层。所以一次查询大约需要三次磁盘读写。聚簇索引和二级索引要分清楚，二级索引的叶子结点存的是主键。这条是选择题常考的，务必记住。随堂测是说明为什么 B+ 树比二叉树更适合做索引。作业是写一个索引优化的实验报告，下周五交。例如把条件放在最左边，就能用上联合索引。这里要注意范围查询会破坏最左前缀。"
    s5 = "这节课我们用英文讲接口设计。REST 的核心是资源的表述，每个 URL 代表一个资源。GET 用来读取，POST 用来创建。状态码 200 表示成功，404 表示找不到。这几个状态码一定要记住，面试会问。作业是用 Postman 调三个接口并截图，下周一交。随堂练习是给下面这个场景设计三个 URL。例如订单列表可以用 orders 这个路径。注意幂等性，重复提交不能产生两条记录。"
}
$lectDir = Join-Path $here "lect"
New-Item -ItemType Directory -Force -Path $lectDir | Out-Null
foreach ($k in $lect.Keys) {
    New-Wav (Join-Path $lectDir "$k.wav") "Microsoft Huihui Desktop" $lect[$k]
}

# ---------- 4. 热词表（8 个术语，热词偏置/后处理纠错用）
$hot = @("前序遍历", "中序遍历", "后序遍历", "左子树", "右子树", "根节点", "遍历", "二叉树")
[IO.File]::WriteAllText((Join-Path $here "hotwords.txt"), ($hot -join "`r`n"),
    (New-Object Text.UTF8Encoding $false))

Write-Host "语料已生成到 $here"
Get-ChildItem $here -Recurse -Filter *.wav |
    Select-Object FullName, @{ n = "KB"; e = { [math]::Round($_.Length / 1KB) } }
