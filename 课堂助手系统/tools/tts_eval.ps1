param(
  [Parameter(Mandatory = $true)][string]$Script,
  [Parameter(Mandatory = $true)][string]$OutDir,
  [string]$OnlyVoice = ""
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$data = Get-Content -LiteralPath $Script -Raw -Encoding UTF8 | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
  16000,
  [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
  [System.Speech.AudioFormat.AudioChannel]::Mono
)

foreach ($v in $data.voices) {
  if ($OnlyVoice -ne "" -and $v.id -ne $OnlyVoice) { continue }
  $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
  try {
    $synth.SelectVoice($v.voice)
  } catch {
    Write-Warning ("skip voice " + $v.voice + ": " + $_.Exception.Message)
    $synth.Dispose()
    continue
  }
  $synth.Rate = [int]$v.rate
  foreach ($seg in $data.lecture.segments) {
    $path = Join-Path $OutDir ($v.id + "_" + $seg.id + ".wav")
    # 去掉句内标点：合成语音在逗号处会停 400-600ms，会被 VAD 提前切断，
    # 评测要的是"一句连续说完"，标点只保留在参考文本里。
    $say = $seg.text -replace '[，,。.！!？?；;：:]', ''
    $synth.SetOutputToWaveFile($path, $fmt)
    $synth.Speak($say)
    $synth.SetOutputToNull()
  }
  $synth.Dispose()
  Write-Output ("[ok] " + $v.id + " rate=" + $v.rate)
}
