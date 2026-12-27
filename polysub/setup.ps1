# PolySub 安裝（Phase 6）：用 uv 建立 venv，下載 llama.cpp（CUDA 版）、ffmpeg、libmpv 與模型。
# 這是「使用者自己執行」的安裝腳本；會連網下載（首次安裝之後全程離線）。可以重複執行，已完成的步驟會略過。
# 所有下載都放在專案資料夾內：
#   tools\python\   Python 3.12 直譯器（uv 管理）      venv-ui\ venv-asr\ venv-qwen\  虛擬環境
#   tools\llama.cpp\ tools\ffmpeg\ tools\mpv\          models\hf\  Hugging Face 模型（Transcribe 2、Hy-MT2、Qwen3-ASR）
#   .cache\uv\       套件快取（安裝完可刪）             .cache\downloads\  下載的壓縮檔（安裝完可刪）
#   powershell -ExecutionPolicy Bypass -File setup.ps1 [-SkipModels] [-SkipTools] [-SkipQwen]
#       [-MtModel hy-mt2-7b|hy-mt2-30b-a3b] [-LlamaZip <本機 zip 或 URL>]
param(
  [switch]$SkipModels,
  [switch]$SkipTools,
  [switch]$SkipQwen,
  [string]$MtModel = "hy-mt2-7b",
  [string]$LlamaZip = ""
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = $PSScriptRoot
$tools = Join-Path $root "tools"
$dlDir = Join-Path $root ".cache\downloads"
New-Item -ItemType Directory -Force $tools, $dlDir | Out-Null

# 讓 uv、Hugging Face、torch 都只用專案內的資料夾
$env:UV_PYTHON_INSTALL_DIR = Join-Path $tools "python"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:UV_CACHE_DIR = Join-Path $root ".cache\uv"
$env:HF_HOME = Join-Path $root "models\hf"
$env:TORCH_HOME = Join-Path $root "models\torch"
$env:HF_HUB_DISABLE_TELEMETRY = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"   # Windows 沒開開發人員模式時不能建符號連結；改用複製，功能不受影響
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$failed = @()

function Need($cmd, $hint) {
  if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "找不到 $cmd：$hint" }
}
# PowerShell 5.1 不會因為外部程式回傳錯誤碼而停下：每次都要檢查 $LASTEXITCODE
function Run([string]$what) {
  if ($LASTEXITCODE -ne 0) { throw "$what 失敗（代碼 $LASTEXITCODE）" }
}
Need "uv" "請先安裝 uv（https://docs.astral.sh/uv/）"
Need "git" "transformers 要從 GitHub main 分支安裝，需要 git"

# ---------------------------------------------------------------- Python 3.12（裝在 tools\python）
Write-Host "== Python 3.12（tools\python）" -ForegroundColor Cyan
# --no-bin：不要在使用者的 .local\bin 放 python3.12.exe（只裝在專案內）
uv python install 3.12 --no-bin | Out-Host; Run "安裝 Python 3.12"
$basePy = Get-ChildItem $env:UV_PYTHON_INSTALL_DIR -Directory -Filter "cpython-3.12*" |
          ForEach-Object { Join-Path $_.FullName "python.exe" } | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $basePy) { throw "在 $($env:UV_PYTHON_INSTALL_DIR) 找不到 Python 3.12" }
Write-Host "  $basePy"

function New-Venv($name) {
  $dir = Join-Path $root $name
  $cfg = Join-Path $dir "pyvenv.cfg"
  # 舊的 venv 若是用專案外的 Python 建立的，就重建
  if ((Test-Path $cfg) -and -not ((Get-Content $cfg -Raw) -match [regex]::Escape($env:UV_PYTHON_INSTALL_DIR))) {
    Write-Host "  $name 使用專案外的 Python，重新建立"
    uv venv --clear --python $basePy $dir | Out-Host; Run "重建 $name"
  } else {
    uv venv --allow-existing --python $basePy $dir | Out-Host; Run "建立 $name"
  }
  return (Join-Path $dir "Scripts\python.exe")
}

# ---------------------------------------------------------------- venv-ui（無 torch）
Write-Host "== venv-ui" -ForegroundColor Cyan
$uiPy = New-Venv "venv-ui"
uv pip install --python $uiPy -r (Join-Path $root "requirements-ui.txt"); Run "安裝 venv-ui 套件"

# ---------------------------------------------------------------- venv-asr（torch cu128 + transformers main）
Write-Host "== venv-asr" -ForegroundColor Cyan
$asrPy = New-Venv "venv-asr"
# Blackwell（sm_120）需要 CUDA 12.8 以上的 wheel（06 #14）
uv pip install --python $asrPy torch torchaudio --index-url https://download.pytorch.org/whl/cu128; Run "安裝 torch（venv-asr）"
uv pip install --python $asrPy -r (Join-Path $root "requirements-asr.txt"); Run "安裝 venv-asr 套件"

# ---------------------------------------------------------------- venv-qwen（可選：Qwen3-ASR 備援）
# qwen-asr 固定要 transformers 4.57.x，跟 Transcribe 2 需要的 main 分支衝突，所以獨立一個環境與子行程。
if (-not $SkipQwen) {
  Write-Host "== venv-qwen（Qwen3-ASR 備援，可用 -SkipQwen 略過）" -ForegroundColor Cyan
  try {
    $qwenPy = New-Venv "venv-qwen"
    uv pip install --python $qwenPy torch torchaudio --index-url https://download.pytorch.org/whl/cu128; Run "安裝 torch（venv-qwen）"
    uv pip install --python $qwenPy -r (Join-Path $root "requirements-qwen.txt"); Run "安裝 venv-qwen 套件"
  } catch {
    Write-Warning "venv-qwen 安裝失敗：$_（備援不可用；來源語言不在 Transcribe 的 14 種時會退回主模型）"
    $failed += "venv-qwen"
  }
}

# llama.cpp 的「latest」有時是只放 nightly-tag.txt 的標籤：往前找第一個附有 Windows CUDA 執行檔的發行版
function Get-LlamaAssets {
  $rels = Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30" -Headers @{ "User-Agent" = "polysub-setup" }
  foreach ($r in $rels) {
    if ($r.draft) { continue }
    $hit = $r.assets | Where-Object { $_.name -match 'win' -and $_.name -match 'cuda' -and $_.name -match 'x64' -and $_.name -match '\.zip$' -and $_.name -notmatch '^cudart' }
    if ($hit) { Write-Host "  發行版 $($r.tag_name)"; return $r.assets }
  }
  Write-Host "  最近 30 個發行版都沒有 Windows CUDA 版；最新一個的檔案："
  if ($rels) { $rels[0].assets | ForEach-Object { Write-Host "    $($_.name)" } }
  return @()
}
function Get-Assets($repo) {
  $rel = Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest" -Headers @{ "User-Agent" = "polysub-setup" }
  return $rel.assets
}
function Fetch($url, $dest) {
  Write-Host "  下載 $url"
  Invoke-WebRequest $url -OutFile $dest -UseBasicParsing
}
function CudaVer($name) {
  # 支援 cuda-12.8 / cuda12.8 / cuda-13 / cu128 等寫法
  if ($name -match 'cuda[-_]?(\d+)\.(\d+)') { return [version]"$($Matches[1]).$($Matches[2])" }
  if ($name -match 'cuda[-_]?(\d+)(?![\d\.])') { return [version]"$($Matches[1]).0" }
  if ($name -match 'cu(\d{2})(\d)') { return [version]"$($Matches[1]).$($Matches[2])" }
  return [version]"0.0"
}
function Step($name, [scriptblock]$body) {
  Write-Host "== $name" -ForegroundColor Cyan
  try { & $body } catch {
    Write-Warning "$name 失敗：$_"
    $script:failed += $name
  }
}

if (-not $SkipTools) {
  # ---------------------------------------------------------------- llama.cpp（CUDA）
  Step "llama.cpp" {
    $llamaDir = Join-Path $tools "llama.cpp"
    if (Test-Path (Join-Path $llamaDir "llama-server.exe")) { Write-Host "  已存在，略過"; return }
    New-Item -ItemType Directory -Force $llamaDir | Out-Null
    $zips = @()
    if ($LlamaZip) {
      if ($LlamaZip -match '^https?://') { $z = Join-Path $dlDir ([IO.Path]::GetFileName($LlamaZip)); Fetch $LlamaZip $z; $zips += $z }
      else { $zips += (Resolve-Path $LlamaZip).Path }
    } else {
      $assets = Get-LlamaAssets
      # 主程式：Windows x64、CUDA 版的 zip（不是 cudart 執行時期套件）
      $bins = $assets | Where-Object { $_.name -match 'win' -and $_.name -match 'cuda' -and $_.name -match 'x64' -and $_.name -match '\.zip$' -and $_.name -notmatch '^cudart' }
      if (-not $bins) {
        throw "找不到 Windows CUDA 版的 llama.cpp。請從 https://github.com/ggml-org/llama.cpp/releases 下載後用 -LlamaZip 指定"
      }
      $pick = $bins | Sort-Object { CudaVer $_.name } -Descending | Select-Object -First 1
      $cv = CudaVer $pick.name
      Write-Host "  選用 $($pick.name)（CUDA $cv）"
      if ($cv -lt [version]"12.8") { Write-Warning "CUDA $cv < 12.8：RTX 50 系列（sm_120）可能無法使用" }
      $z = Join-Path $dlDir $pick.name; Fetch $pick.browser_download_url $z; $zips += $z
      # 對應的 CUDA 執行時期 DLL（cudart-…）；版本相同的優先
      $rt = $assets | Where-Object { $_.name -match '^cudart' -and $_.name -match 'win' -and $_.name -match '\.zip$' } |
            Sort-Object { if ((CudaVer $_.name) -eq $cv) { 1 } else { 0 } }, { CudaVer $_.name } -Descending | Select-Object -First 1
      if ($rt) { $z2 = Join-Path $dlDir $rt.name; Fetch $rt.browser_download_url $z2; $zips += $z2 }
      else { Write-Warning "沒有找到 cudart 套件；如果 llama-server 啟動時缺 cudart/cublas DLL，請另外安裝 CUDA 12.8+ runtime" }
    }
    foreach ($z in $zips) { Expand-Archive $z -DestinationPath $llamaDir -Force }
    $exe = Get-ChildItem $llamaDir -Recurse -Filter llama-server.exe | Select-Object -First 1
    if (-not $exe) { throw "解壓後找不到 llama-server.exe" }
    if ($exe.DirectoryName -ne $llamaDir) { Get-ChildItem $exe.DirectoryName | Move-Item -Destination $llamaDir -Force }
  }

  # ---------------------------------------------------------------- ffmpeg
  Step "ffmpeg" {
    $ffDir = Join-Path $tools "ffmpeg"
    if (Test-Path (Join-Path $ffDir "ffmpeg.exe")) { Write-Host "  已存在，略過"; return }
    $zip = Join-Path $dlDir "ffmpeg-win64-gpl.zip"
    Fetch "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" $zip
    $tmp = Join-Path $dlDir "ffmpeg-extract"
    Expand-Archive $zip -DestinationPath $tmp -Force
    New-Item -ItemType Directory -Force $ffDir | Out-Null
    Get-ChildItem $tmp -Recurse -Include ffmpeg.exe, ffprobe.exe | Copy-Item -Destination $ffDir -Force
    if (-not (Test-Path (Join-Path $ffDir "ffmpeg.exe"))) { throw "解壓後找不到 ffmpeg.exe" }
  }

  # ---------------------------------------------------------------- libmpv
  Step "libmpv" {
    $mpvDir = Join-Path $tools "mpv"
    if (Test-Path (Join-Path $mpvDir "libmpv-2.dll")) { Write-Host "  已存在，略過"; return }
    $assets = Get-Assets "shinchiro/mpv-winbuild-cmake"
    $a = $assets | Where-Object { $_.name -match '^mpv-dev-x86_64-v3-.*\.7z$' } | Select-Object -First 1
    if (-not $a) { $a = $assets | Where-Object { $_.name -match '^mpv-dev-x86_64-.*\.7z$' } | Select-Object -First 1 }
    if (-not $a) { throw "找不到 mpv-dev 套件；請手動把 libmpv-2.dll 放到 $mpvDir" }
    $f = Join-Path $dlDir $a.name
    Fetch $a.browser_download_url $f
    New-Item -ItemType Directory -Force $mpvDir | Out-Null
    # Windows 11 內建的 tar（libarchive）可以解 7z
    tar -xf $f -C $mpvDir; Run "解壓 libmpv"
    if (-not (Test-Path (Join-Path $mpvDir "libmpv-2.dll"))) { throw "解壓後找不到 libmpv-2.dll；請手動放到 $mpvDir" }
  }
}

# ---------------------------------------------------------------- 模型
if (-not $SkipModels) {
  Step "模型（Hugging Face）" {
    $env:PYTHONIOENCODING = "utf-8"
    $dl = @'
import sys, truststore
truststore.inject_into_ssl()          # 06 #10：公司代理或防毒攔截 HTTPS
from huggingface_hub import snapshot_download
mt, qwen = sys.argv[1], sys.argv[2] == "1"
repo = {"hy-mt2-7b": "tencent/Hy-MT2-7B-GGUF", "hy-mt2-30b-a3b": "tencent/Hy-MT2-30B-A3B-GGUF"}[mt]
print("MT:", snapshot_download(repo, allow_patterns=["*Q4_K_M*.gguf"]))
for r in ("CohereLabs/cohere-transcribe-2.0", "CohereLabs/cohere-transcribe-2.0-nano"):
    print("ASR:", snapshot_download(r))
if qwen:
    print("ASR 備援:", snapshot_download("Qwen/Qwen3-ASR-1.7B"))
from silero_vad import load_silero_vad
load_silero_vad()
'@
    Write-Host "  存放位置：$($env:HF_HOME)"
    $dl | & $asrPy - $MtModel $(if ($SkipQwen) { "0" } else { "1" }); Run "下載模型"
  }
}

Write-Host ""
if ($failed.Count) {
  Write-Host "完成，但以下步驟失敗：$($failed -join '、')。修正後重新執行 setup.bat（已完成的步驟會略過）。" -ForegroundColor Yellow
  exit 1
}
Write-Host "完成。執行 run.bat 啟動；先跑 test.bat 確認核心測試通過。" -ForegroundColor Green
Write-Host ".cache\ 是下載暫存與套件快取，確認可以執行後可以刪除。"
Write-Host "Phase 0 實測：見 BENCHMARK.md 的步驟。"
