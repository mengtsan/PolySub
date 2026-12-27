# PolySub

在本機播放影片，背景用 **Cohere Transcribe 2** 辨識、**Hy-MT2** 翻譯，同時產生多種語言的字幕軌（主字幕＋副字幕）。處理進度領先播放點；字幕存進 SQLite 快取，可以搜尋、跳轉、匯出。安裝完成後全程離線。

每一輪的工作內容、問題與修正記錄在 `WORKLOG.md`。設計文件在上一層資料夾（`01_PRODUCT_SPEC.md` 到 `06_LESSONS_FROM_V1.md`）。

## 目前進度

| 階段 | 狀態 |
|---|---|
| Phase 0 技術驗證 | **腳本已寫好，還沒在 GPU 上跑**（見 `BENCHMARK.md` §1） |
| Phase 1 子行程與 client | 完成；用模擬引擎驗證過 CLI。真實的 asr-worker／llama-server 還沒跑過 |
| Phase 2 核心 | **完成並測試**：39 個單元測試＋無頭模擬（`BENCHMARK.md` §2） |
| Phase 3–5 播放器、側欄、偏好設定 | 程式碼完成；以 PyQt6 offscreen＋mpv 替身跑過煙霧測試。**還沒接真的 libmpv 開過畫面** |
| Phase 6 安裝 | `setup.ps1` 第一次執行時遇到兩個問題，已修正（見下方「venv-qwen」與「llama.cpp 檔名」） |

## 安裝與執行

所有下載都放在這個資料夾內：Python 直譯器在 `tools\python\`，虛擬環境是 `venv-*\`，工具在 `tools\`，模型在 `models\hf\`，暫存在 `.cache\`（安裝完可以刪除）。執行時子行程只從 `models\` 讀取模型，並且設成離線模式（`HF_HUB_OFFLINE=1`）。

```
setup.bat                 # 安裝 Python 3.12，建立 venv-ui／venv-asr／venv-qwen，下載 llama.cpp（CUDA）、ffmpeg、libmpv、模型
test.bat                  # 單元測試 + 無頭模擬（只需要標準函式庫）
run.bat [影片]            # 啟動播放器
run.bat --fake-engines    # 不用 GPU，以模擬引擎示範介面（字幕內容是假的）
```

命令列（Phase 1 驗收、批次處理）：

```
venv-ui\Scripts\python -m app.cli transcribe 影片.mkv --langs zh-Hant,en --start-procs --out result.json
venv-ui\Scripts\python -m app.cli export 影片.mkv --lang zh-Hant --format srt
venv-ui\Scripts\python -m app.cli search 關鍵字
```

## 架構

```
UI 行程（venv-ui：PyQt6、python-mpv、pynvml；不 import torch）
  app/ui/          主視窗、疊加式標題列與控制列、三層時間軸、側欄、偏好設定
  app/player/      libmpv 包裝（osd-overlay 畫字幕）
  app/core/        orchestrator、scheduler（GPU 鎖＋優先序）、coverage、line_builder、
                   lang_lock、translator（批次提示詞＋拆半重試）、cache（SQLite＋FTS5）、export
  app/engines/     asr_client、mt_client、procs（Job Object、健康檢查、重啟）、fake（模擬引擎）
        │ HTTP 127.0.0.1:47801                 │ HTTP 127.0.0.1:47802
        ▼                                       ▼
workers/asr_worker.py（venv-asr）          llama-server.exe（Hy-MT2 GGUF）
```

- **同一時間只有一個 GPU 請求**：`Runner` 執行緒在 `scheduler.gpu_lock` 內一次執行一個工作。
- 每做完一個工作、或播放點跳動時，就**重新規劃**佇列（P0–P4）。快轉後，新播放點的 P0 立刻排第一；被跳過的區段之後以 P3 回填。
- 時間窗提交規則（句子不被切斷）在 `workers/common.py`，asr-worker 和模擬引擎共用。
- 語言鎖定：前 8 段（≥ 4 秒）或 60 秒語音多數決；鎖定前辨識的時間窗會用鎖定語言**重跑**（救回「うん」這類短語氣詞，06 #6）。
- 人工修正的譯文（`status='manual'`）永遠不會被覆蓋。

## 規格之外的設計決定

- **資料放在專案內的 `data\`**（字幕快取 `cache.db`、`settings.json`、`logs\`），不用 03 §6 的 `%APPDATA%\PolySub\`：那個位置已經有另一個同名程式的 `cache.db`，欄位不同，會讓寫入失敗。可以用環境變數 `POLYSUB_DATA` 指定其他位置。開啟既有資料庫時，缺少的欄位會自動補上。

- **Qwen3-ASR 備援改放在獨立的 `venv-qwen`＋子行程（127.0.0.1:47803）**：`qwen-asr` 固定要 transformers 4.57.x，Transcribe 2 需要 transformers main 分支，兩者無法裝在同一個環境，所以做不到 02 §4「放在同一個 asr-worker 行程內」。備援 worker 只在第一次需要時啟動（仍在 GPU 鎖內，不會與其他 GPU 工作重疊），同樣綁進 Job Object。沒有安裝 `venv-qwen`（`setup.ps1 -SkipQwen`）時，不支援的語言會退回主模型自動偵測。
- **llama.cpp 檔名**：`setup.ps1` 從最新發行版中找「win＋cuda＋x64 的 zip」，選 CUDA 版本最高的；找不到時列出所有檔名。也可以用 `-LlamaZip <zip 或 URL>` 手動指定。
- **疊加層**：控制列和標題列是跟著主視窗移動的無邊框半透明頂層視窗，因為 libmpv 的原生子視窗會蓋住同一視窗裡的 Qt 元件。處理狀態角標和全螢幕細進度條改用 mpv 的 `osd-overlay` 畫。這一點要在 Phase 0 第 4 項實機確認（`tests/phase0/mpv_check.py`）。
- **自適應工作大小與搶占點**：理由和數據見 `BENCHMARK.md` §2。
- **CJK 搜尋**：FTS5 預設的斷詞對中日韓文字效果不好，所以 `Cache.search` 另外用 LIKE 搜尋原文和譯文，再跟 FTS 結果合併。
- **Transcribe 2 沒有回傳偵測語言時**：asr-worker 改用文字系統推測（假名→ja、諺文→ko、漢字→zh、拉丁字母→en）。transformers main 分支的 API 可能還會變，相關程式都集中在 `Transcribe2Backend`。

## 已知問題與待驗證

1. 沒有任何真實的 GPU、模型或播放器測試，`BENCHMARK.md` §1 全部待填。
2. `Transcribe2Backend` 依 02 §1 的官方範例撰寫，要對照實作當下的模型卡。主要是批次呼叫時 `language` 傳清單的寫法，以及 `align_word_timestamps` 的回傳格式（`_norm_words` 可以接受幾種常見格式）。
3. Qwen3-ASR 備援沒有逐詞時間戳，字幕行依字數平均切分。
4. 快轉延遲受「當下正在 GPU 上的那一次呼叫」限制（規格要求不中斷），見 `BENCHMARK.md` §2。
5. UI 測試只能用 `samples\_ui_test\`（`tests\make_test_media.ps1` 產生），截圖用完就刪（06 #12）。
