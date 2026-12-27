# PolySub 工作日誌

依時間記錄每一輪工作的內容：做了什麼、為什麼這樣做、怎麼驗證、還有什麼沒解決。最新的在最下面。
規格文件在上一層資料夾（`01_PRODUCT_SPEC.md` 到 `06_LESSONS_FROM_V1.md`）。

---

## 2026-12-09 第 1 輪：依規格實作第一版

### 起點與限制

- 讀完 README、01–06 與 `prompts/hy_mt2_prompts.md`、`ui-mock/*`。
- 使用者要求：**不要安裝任何軟體、不要引用其他服務**，所需的一切都在這個資料夾裡。
- 環境盤點結果：
  - PATH 上的 `python` 是 WindowsApps 的空殼；可用的是 uv 管理的 Python 3.12（`%APPDATA%\uv\python\cpython-3.12…`），只有標準函式庫。
  - 沒有 PyQt6、python-mpv、libmpv、ffmpeg、torch、transformers、llama-server。
  - sqlite3 3.53.1，支援 FTS5。
  - GPU：RTX 5090 Laptop，24 GB。
  - HF 快取裡沒有 Transcribe 2 和 Hy-MT2-7B 的權重。
- **決定**：規格中的所有模組都寫完，但只實際執行與測試「只依賴標準函式庫」的部分（Phase 2 核心、模擬）。UI 與 GPU 部分只做語法與靜態檢查，並在文件中明確標示「未執行」。Phase 0 的實測無法進行，`BENCHMARK.md` 留空白表格。

### 寫了什麼

| 位置 | 內容 |
|---|---|
| `app/config.py` | 路徑、埠號、逾時、人聲濾鏡參數（06 #13）、14 種來源語言、33 種目標語言（提示詞用中文名）、`Settings` 資料類別 |
| `app/core/coverage.py` | 區間集合（自動合併、`gaps`、`covered_until(tol)`、O(n+m) 的 `minus`） |
| `app/core/line_builder.py` | 逐詞時間戳 → 字幕行（句末標點 → 停頓 > 0.5 秒 → 長度 22/42 字 × 2 行 → 時長 6 秒；最短 1 秒、尾巴 +0.6 秒）；`is_speech_text` 幻覺過濾（保留「うん」「あ」） |
| `app/core/lang_lock.py` | 只用 ≥ 4 秒的段落投票；累積 60 秒或 8 段、占比 ≥ 80% 時鎖定；不在 14 種內就改用 Qwen3-ASR |
| `app/core/translator.py` | 依 `hy_mt2_prompts.md` 組提示詞（術語、上文 5 組、`[n]` 編號、台灣用語）、嚴格解析、行數不符時拆半重試，拆到 1 行還失敗就標 `failed` |
| `app/core/cache.py` | SQLite（03 §6 的結構＋FTS5 觸發器）、`video_id = sha1(大小 + 前 1MB + 後 1MB)`；人工修正（`manual`）永遠不被覆蓋；CJK 搜尋另外用 LIKE 補強 |
| `app/core/scheduler.py` | P0–P4 優先佇列、全域 `gpu_lock`；佇列整批替換（`set_pending`），執行中的工作不重排 |
| `app/core/orchestrator.py` | 每部影片一個 Session；規劃工作、執行、收結果；領先量、顯示文字、字幕軌角色、手動修正、重翻、背景影片；`Runner` 背景執行緒 |
| `app/core/export.py` | SRT（含 BOM）、WebVTT、ASS、雙語 ASS |
| `app/core/osd.py` | mpv `osd-overlay` 用的 ASS：主／副字幕、右上狀態角標、全螢幕 4 px 進度條 |
| `app/engines/` | `http.py`（只連 127.0.0.1、不走代理）、`asr_client.py`、`mt_client.py`、`procs.py`（Windows Job Object、健康檢查、重啟）、`fake.py`（模擬引擎） |
| `workers/asr_worker.py` | HTTP 伺服器：ffmpeg `-ss` 只讀時間窗 → 人聲濾鏡 → Silero VAD → 合併 4–30 秒 → Transcribe 2 → 提交規則 |
| `workers/common.py` | `merge_vad`、`commit_segments`（worker 與模擬引擎共用） |
| `app/ui/` | 無邊框主視窗、疊加式標題列與控制列、三層時間軸、右鍵選單、側欄（逐字稿／播放清單／詞彙表／字幕軌進度）、偏好設定對話框、向量圖示、NVML 讀 VRAM |
| `app/player/mpv_player.py` | python-mpv 包裝，`input-cursor=no` 讓滑鼠事件穿過交給 Qt |
| `app/main.py`、`app/cli.py`、`app/sim.py` | 進入點（含 `--fake-engines`）、命令列（transcribe／export／search）、無頭模擬 |
| `tests/` | 39 個單元測試、`make_test_media.ps1`（Windows 內建語音合成＋`testsrc2`）、`phase0/` 四個基準腳本 |
| 根目錄 | `setup.ps1`、`setup.bat`、`run.bat`、`test.bat`、`requirements-*.txt`、`README.md`、`BENCHMARK.md` |

### 過程中發現並修正的問題

1. **模擬器結果被快取汙染**：重複使用同一個工作目錄時，第二次直接從快取讀到字幕，領先量曲線失真。改成每次用新的工作目錄。
2. **語言一直沒鎖定**：模擬引擎回傳的都是 < 4 秒的短句，不參與投票。原因是模擬引擎沒有做 worker 會做的「VAD 段合併到 ≥ 4 秒」，補上後就正常了。
3. **「うん」救回率只有 20/28**：
   - 規格 4.3 說「鎖定前已辨識的段落用鎖定語言重跑」，原本只重跑「語言不同或整窗沒字」的時間窗，改成依規格全部重跑。
   - 測試的比對條件也太嚴：語氣詞跟下一句黏在同一行是正常的斷句結果，改成檢查「有某一行包含它、而且時間涵蓋它」。
4. **跨時間窗的行重疊**（30.71 > 30.07）：前一窗最後一行加了 0.6 秒尾巴後，會蓋到下一窗的第一行。完成辨識時，對相鄰的行做裁切，並寫回資料庫（`update_line_ends`）。
5. **引擎較慢時首句字幕要 6.2 秒**：第一批 20 行翻譯太大。加入「領先 < 10 秒時用小工作」：辨識窗 10 秒、重疊 2 秒、主字幕先翻 6 行。改善後是 3.6 秒。
6. **快轉後要 10.1 秒才出字幕**：快轉當下正在跑的背景翻譯，如果行數對不上，會在同一個工作裡連續拆半重試。加入**搶占點**：快轉後，執行中的工作在「下一次」GPU 呼叫前停下，沒翻的行交回排程；進行中的呼叫不打斷（03 §3）。改善後是 3.0 秒。
   - 為了在模擬中看到這個效果，模擬器改成每次引擎呼叫後立即推進虛擬時鐘（`CostMeter(on_cost=…)`）。
7. Windows 主控台是 cp950，輸出 `≤` 和中文時出錯：CLI 與模擬器啟動時改成 UTF-8 輸出。
8. `.bat` 檔原本是 LF 換行、沒有 `chcp 65001`：改成 CRLF，並加上 `chcp 65001`。
9. `.ps1` 檔沒有 BOM，Windows PowerShell 5.1 會用 ANSI 讀取：加上 UTF-8 BOM，並用 PowerShell 的 Parser 檢查，0 個語法錯誤。
10. 側欄原本拿掉了標題列，導致無法拖出成浮動視窗（04 §1 要求可以）：恢復細標題列。

### 驗證

- `python -m unittest discover -s tests`：39 個測試通過。
- 無頭模擬（45 分鐘、繁中＋EN＋KO 三條翻譯軌），結果寫在 `BENCHMARK.md` §2。「慢 4 倍」情境的結果：

  | 項目 | 結果 |
  |---|---|
  | 首句字幕 | 3.6 秒 |
  | 播放 2 分鐘後的領先量 | 502 秒 |
  | 10 → 35 分快轉後出字幕 | 3.0 秒 |
  | 三條翻譯軌在播完前完成 | 100% |
  | 跳過區段回填 | 100% |

- 已知限制：快轉剛好碰上一批 20 行正在 GPU 上跑時，最差延遲是 7.3 秒（2 → 40 分的情境）。每批改 10 行沒有穩定的改善，所以維持規格的 20 行，等 Phase 0 實測後再決定。
- CLI 用模擬引擎試過 transcribe、export SRT、FTS 搜尋。
- AST 檢查所有檔案：沒有未定義的名稱；`app/` 底下沒有 import torch 等 CUDA 套件（另有單元測試守住這條）。

---

## 2026-12-09 第 2 輪：使用者第一次執行 setup

### 回報的錯誤

1. `uv pip install -r requirements-asr.txt` 失敗：`qwen-asr` 固定要 `transformers==4.57.6`，但 Transcribe 2 需要 transformers main 分支（5.28.0.dev0），兩者無法同時滿足。
2. `找不到 llama.cpp 的 CUDA 版發行檔`。
3. （從輸出觀察到）uv 失敗後腳本還是繼續往下跑。

### 處理

- **Qwen3-ASR 備援拆成獨立環境與子行程**（偏離 02 §4「放在同一個 asr-worker 行程內」，因為依賴衝突，做不到）：
  - `requirements-asr.txt` 拿掉 `qwen-asr`；新增 `requirements-qwen.txt` 與 `venv-qwen`。
  - 新增第三個子行程 `qwen-asr`（127.0.0.1:47803），用同一支 `asr_worker.py`，**第一次需要時才啟動**（`Procs.ensure_qwen`），同樣綁進 Job Object。
  - `AsrClient` 收到 `model=qwen3-asr-1.7b` 時改送到備援埠。沒有 `venv-qwen` 時，退回主模型＋自動偵測，並記錄一次警告。
- **llama.cpp**：比對規則改寬（`win`＋`cuda`＋`x64`＋`.zip`，排除 `cudart`），用 `CudaVer` 解析 `cuda-12.8`、`cuda13`、`cu128` 等寫法，選版本最高的。找不到時列出檔名，也可以用 `-LlamaZip` 手動指定。
- **腳本健全性**：
  - 每個外部指令後檢查 `$LASTEXITCODE`（PowerShell 5.1 不會自動因此停下）。
  - llama.cpp、ffmpeg、libmpv、模型改成各自獨立的步驟，一步失敗不影響其他步驟，最後列出失敗的項目並回傳錯誤碼。
  - `uv venv --allow-existing`，可以重跑。
- **第一次用真的 PyQt6 跑 UI**：使用者已經裝好 `venv-ui`。libmpv 還沒有，所以用一個假的 `mpv` 模組代替，在 offscreen 模式做煙霧測試：主視窗、播放、OSD 字幕、側欄逐字稿、字幕選單、偏好設定每一頁＋預設值＋套用、全螢幕切換、上下句、搜尋、雙語 ASS 匯出，全部正常。

---

## 2026-12-09 第 3 輪：所有下載都放進專案資料夾

使用者要求：需要的東西都讓 setup 下載到這個專案裡。

| 內容 | 原本 | 改成 |
|---|---|---|
| Python 3.12 直譯器 | `%APPDATA%\uv\python` | `tools\python\`（`UV_PYTHON_INSTALL_DIR`、`UV_PYTHON_PREFERENCE=only-managed`） |
| 套件快取 | `%LOCALAPPDATA%\uv\cache` | `.cache\uv\`（`UV_CACHE_DIR`） |
| 下載的壓縮檔 | `%TEMP%` | `.cache\downloads\` |
| 模型 | `%USERPROFILE%\.cache\huggingface` | `models\hf\`（`HF_HOME`）、`models\torch\`（`TORCH_HOME`） |

- 舊的 venv 若是用專案外的 Python 建立的（看 `pyvenv.cfg`），就用 `uv venv --clear` 重建。
- 執行時一樣只讀專案內的模型：
  - `config.local_model_env()` 由 `Procs` 傳給所有子行程。
  - `asr_worker.py` 單獨執行時也會自己 `setdefault`。
  - 兩者都設 `HF_HUB_OFFLINE=1`／`TRANSFORMERS_OFFLINE=1`，執行時全程離線。
- 因為執行時離線，Qwen3-ASR 的權重改在 setup 時預先下載（`-SkipQwen` 時不下載）。
- `.gitignore` 加上 `.cache/`、`tools/python/`、`venv-qwen/`。

---

## 2026-12-10 第 4 輪：setup 第二次執行的問題

### 使用者的輸出

- uv 想在 `%USERPROFILE%\.local\bin` 放 `python3.12.exe`，因為已有同名檔案而警告。
- `huggingface-hub==2.6.0` 沒有 `cli` 這個 extra。
- llama.cpp：最新的發行版只有 `nightly-tag.txt`，沒有執行檔。
- Hugging Face 不能建符號連結的警告（Windows 沒開開發人員模式）。

### 處理

- `uv python install 3.12 --no-bin`：不碰專案外的 `.local\bin`。
- `requirements-asr.txt`：`huggingface_hub[cli]` 改成 `huggingface_hub`。
- 新增 `Get-LlamaAssets`：往前查最近 30 個發行版，用第一個附有 Windows CUDA 執行檔的版本。
- 設定 `HF_HUB_DISABLE_SYMLINKS_WARNING=1`：不能建符號連結時 HF 改用複製，功能不受影響。

### 當時磁碟上的狀態（檢查）

- `models\hf\…\Hy-MT2-7B-Q4_K_M.gguf`：4,624,648,896 bytes，完整。
- `models--CohereLabs--cohere-transcribe-2.0`：當時只有 605 MB，判斷還在下載中。後來確認是 4.6 GB，完整。
- `tools\ffmpeg\`、`tools\mpv\libmpv-2.dll`、`tools\python\` 都已到位。

---

## 2026-12-10 第 5 輪：「快轉之後，後續字幕就沒出現了」

### 調查

1. **用模擬引擎＋假 mpv 重現**（`repro_seek.py`：播放 12 秒 → 快轉到 25:00 → 再觀察 25 秒）：重現不出來。快轉後約 1 秒就出現新位置的字幕，領先量持續上升。判斷問題在真實環境。
2. **讀使用者的執行記錄**（當時的資料位置是 `%APPDATA%\PolySub\`）：
   - `polysub.log` 一直重複 `sqlite3.OperationalError: table lines has no column named model`。
   - asr-worker 回傳 `HTTP 500: ValueError: could not convert string to float: 'e'`，連續失敗 3 次觸發重啟。
3. **第一個錯誤的根因**：`%APPDATA%\PolySub\` 裡已經有**另一個同名程式**的 `config.json` 與 `cache.db`。欄位命名不同（`default_main_lang`、`mt_batch_size`…），看起來是同一份規格的另一個實作。它的 `lines` 表照 03 §6 的原樣，沒有 `model` 欄位，而我的程式多加了這個欄位，`CREATE TABLE IF NOT EXISTS` 又不會改動既有的表，所以每次寫入辨識結果都失敗。
4. **第二個錯誤的根因**：直接讀 venv-asr 裡 transformers 的原始碼（`models/cohere_asr_v2/processing_cohere_asr_v2.py`）：
   - `align_word_timestamps` 每段音訊回傳一個 dict：`{"text", "chunks": [{"text", "timestamp": (s, e)}], "unaligned_words", "alignment_error"}`。
   - 我的 `_norm_words` 把這個 dict 當成清單逐項讀，把鍵名 `"text"` 的第二個字元 `'e'` 當成數字。
   - 原始碼也寫明：`language=None` 時模型**不會回報偵測到的語言**，所以 worker 用文字系統推測語言的退路是必要的。
5. **第三個問題（放大前兩個）**：`Orchestrator.complete()` 在寫入結果**之前**就把失敗計數歸零，所以寫入一直失敗時永遠到不了「重排一次後跳過」的上限，同一段會無限重試，後面的工作全被卡住。這是用新加的回歸測試抓到的。

### 修正

- 資料位置改為專案內的 **`data\`**（可用 `POLYSUB_DATA` 覆寫）。偏離 03 §6，理由同上。另一個程式在 `%APPDATA%\PolySub\` 的檔案**完全沒有動**。
- `Cache._migrate()`：開啟既有資料庫時，缺少的欄位用 `ALTER TABLE ADD COLUMN` 補上。用那個外來 `cache.db` 的**副本**驗證過可以寫入，副本用完就刪了。
- `Transcribe2Backend.run` 依實際 API 改寫：
  - 一律傳 clip 清單與語言清單。
  - `decode` 與 `align_word_timestamps` 都帶 `audio_chunk_index`。
  - 語言用 `guess_lang_from_script` 推測。
- `_norm_words`：支援 `{"chunks": …}`、`{word/start/end}`、`(w, s, e)` 三種格式；單一個詞格式不對就略過，不讓整個時間窗失敗。
- `complete()`：結果寫入成功後才歸零失敗計數。`run_one()` 在寫入結果出錯時改走 `fail()`。
- 新增 3 個回歸測試：舊結構資料庫補欄位、Cohere 對齊格式、寫入失敗不會無限重試。共 42 個測試通過，模擬 5 項檢查全部通過。

---

## 目前狀態（2026-12-10，使用者以新版執行後的記錄）

讀 `data\polysub.log` 與 `data\logs\` 的結果：

- **資料庫錯誤已消失**。字幕快取正常寫入 `data\cache.db`。
- **mt-server（llama.cpp）正常啟動**：`model loaded`，監聽 127.0.0.1:47802，`n_ctx_slot = 8192`、1 個 slot。
- **asr-worker 正常**：Transcribe 2（2B）載入 8.5 秒，辨識有回傳結果。

### 待處理

1. **逐詞對齊每次都失敗**：`torchaudio.functional.forced_align` 回報 `targets values must be less than the CTC dimension`，發生在 transformers 的 `CohereAsrV2Processor._align_row`。
   - 現在的影響：worker 捕捉到錯誤，退回「整段時間依字數平均切分」，字幕還是會出現，但每行的起訖時間不準。
   - 已排除的原因：模型下載不完整（現在 4.6 GB，檔案齊全）。
   - 下一步：比對 `alignment_tokenizer` 產生的標籤範圍和 `word_timestamp_logits` 的最後一維大小，確認是我們傳入的文字或語言造成的，還是 transformers main 分支本身的問題。
2. **00:31:41 一次 `WinError 10054`**（連線被遠端強制關閉，辨識 1:56:14–1:56:24）。asr-worker 記錄在 00:31:29 之後沒有任何錯誤，而 `cache.db` 的最後修改時間也是 00:31。研判是使用者關閉程式，Job Object 結束了 worker，導致進行中的請求被切斷，屬於正常現象，但還沒有確認。
3. **asr-worker 記錄的中文變成亂碼**：worker 的 log 沒有指定 UTF-8，在 cp950 環境下中文寫壞了。應該讓 `logging` 以 UTF-8 輸出。
4. **Phase 0 的實測還沒做**：`BENCHMARK.md` §1 全部待填，包括速度、VRAM、200 次交替呼叫、批次對齊率、libmpv 實機檢查。
5. 快轉的最差延遲（見第 1 輪的已知限制），等 Phase 0 量到真實的每批秒數後再決定每批行數。
