# 產生中性的測試素材（硬性規則 4 / 06 #12）：ffmpeg testsrc 影片 + Windows 內建語音合成的中性句子。
# 不使用任何使用者的影片資料夾；輸出到 samples\_ui_test\ 與 samples\_phase0\。
#   powershell -ExecutionPolicy Bypass -File tests\make_test_media.ps1 [-Minutes 45]
param([int]$Minutes = 3)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$ffmpeg = Join-Path $root "tools\ffmpeg\ffmpeg.exe"
if (-not (Test-Path $ffmpeg)) { $ffmpeg = "ffmpeg" }
$ui = Join-Path $root "samples\_ui_test"
$p0 = Join-Path $root "samples\_phase0"
New-Item -ItemType Directory -Force $ui, $p0 | Out-Null

Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = $synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo }

# 中性句子（天氣、街道、數字）；短語氣詞用來重現 06 #6
$sentences = @{
  "ja-JP" = @("この橋は百年前に建てられました。", "今日はいい天気ですね。", "うん。", "次の駅で降ります。",
              "あ。", "この道をまっすぐ行ってください。", "午後三時に会いましょう。")
  "en-US" = @("The bridge was built one hundred years ago.", "It is a nice day today.", "Yeah.",
              "Please turn left at the next corner.", "Oh.", "The meeting starts at three.")
  "zh-TW" = @("這座橋是一百年前蓋的。", "今天天氣很好。", "嗯。", "請在下一個路口左轉。", "會議三點開始。")
  "ko-KR" = @("이 다리는 백 년 전에 지어졌습니다.", "오늘 날씨가 좋네요.", "응.", "다음 역에서 내립니다.")
}

function Speak-Lines($culture, $lines, $outWav) {
  $v = $voices | Where-Object { $_.Culture.Name -eq $culture } | Select-Object -First 1
  if (-not $v) { Write-Warning "沒有 $culture 的語音，略過"; return $false }
  $synth.SelectVoice($v.Name)
  $pb = New-Object System.Speech.Synthesis.PromptBuilder
  foreach ($l in $lines) {
    $pb.AppendText($l)
    $pb.AppendBreak([TimeSpan]::FromMilliseconds((Get-Random -Minimum 300 -Maximum 1800)))
  }
  $synth.SetOutputToWaveFile($outWav)
  $synth.Speak($pb)
  $synth.SetOutputToNull()
  return $true
}

# Phase 0：每種語言 5 段（3–30 秒）
foreach ($c in $sentences.Keys) {
  $lang = $c.Substring(0, 2)
  $dir = Join-Path $p0 $lang
  New-Item -ItemType Directory -Force $dir | Out-Null
  for ($i = 1; $i -le 5; $i++) {
    $n = [Math]::Min($sentences[$c].Count, $i * 2)
    $lines = $sentences[$c] | Get-Random -Count $n
    Speak-Lines $c $lines (Join-Path $dir "clip$i.wav") | Out-Null
  }
}

# UI 測試影片：testsrc + 日文語音循環，長度 $Minutes 分鐘
$wav = Join-Path $ui "speech_ja.wav"
$long = @(); for ($k = 0; $k -lt 8; $k++) { $long += $sentences["ja-JP"] }
if (-not (Speak-Lines "ja-JP" $long $wav)) { Speak-Lines "en-US" ($sentences["en-US"] * 8) $wav | Out-Null }
$sec = $Minutes * 60
& $ffmpeg -y -hide_banner -loglevel error -f lavfi -i "testsrc2=size=1280x720:rate=30" `
  -stream_loop -1 -i $wav -t $sec -map 0:v -map 1:a -c:v libx264 -preset veryfast -crf 28 `
  -c:a aac -b:a 96k (Join-Path $ui "testsrc_${Minutes}min.mkv")
Write-Host "完成：$ui、$p0"
