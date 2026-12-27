# 06 v1 的教訓（摘自 realtime-translator 的 README 與 WORKLOG）

| # | v1 遇到的問題 | 根因 | v2 的處理 |
|---|---|---|---|
| 1 | transformers-ASR 與外部 llama.cpp（LM Studio）同時用 GPU → 永久卡死 | 不同 CUDA context **時間重疊**使用同一張 GPU | 全域 GPU 鎖，同時只有一個 GPU 請求（03 §3） |
| 2 | PyTorch-ASR 與 llama.cpp 在**同一個 Python 行程**內交替使用 → ASR 慢 40 倍、翻譯變成「/////」亂碼 | 同一行程有兩套 CUDA runtime | ASR 與 MT 各自在獨立的子行程；UI 行程完全不碰 CUDA |
| 3 | QVideoWidget 的硬體影像表面蓋掉字幕 | Qt 視訊表面的合成問題 | 改用 libmpv 的 OSD 畫字幕（備案：v1 的 QGraphicsView 做法） |
| 4 | 外部 ffplay 加上透明置頂視窗：字幕看不到 | SDL 硬體表面繞過 DWM 合成 | 不用外部播放器加疊加視窗的架構 |
| 5 | 5 GB 長片一直顯示「解碼中」 | 整檔解碼完才開始 | ffmpeg 用 `-ss` 只讀需要的時間窗，隨處可以開始 |
| 6 | 高階 ASR 模型「漏掉整段」 | 自動語言偵測遇到短語氣詞時失敗，回傳空字串 | 語言偵測一次後鎖定；VAD 段合併到 ≥ 4 秒（03 §4.3） |
| 7 | 非語音段出現「/////」「……」字幕 | ASR 幻覺 | 保留 `is_speech_text()` 過濾 |
| 8 | 單一翻譯請求卡住，凍結整條流程 | 沒有逾時處理 | 每個請求都有逾時，失敗重試或跳過；連續失敗就重啟子行程 |
| 9 | 子行程殘留，持續占用 VRAM | 主程式當機時子行程沒有一起結束 | Windows Job Object（沿用 v1 的 `_bind_to_this_process`） |
| 10 | 公司防毒或代理攔截 HTTPS，模型下載失敗 | 憑證問題 | `truststore.inject_into_ssl()`；本機的 HTTP 呼叫不走代理 |
| 11 | 原生的「選資料夾」對話框看不到影片 | 使用體驗 | 用非原生對話框，並顯示影片檔 |
| 12 | 驗證 UI 的截圖拍到了使用者資料夾裡的真實檔名 | 用了真實的素材資料夾 | **UI 測試一律用中性的測試資料夾**，例如 `samples/_ui_test/` 加上 `ffmpeg testsrc` 產生的影片；截圖用完就刪 |
| 13 | 人聲強化濾鏡的參數 | v1 實測最穩定的組合 | 沿用：`highpass=f=80,lowpass=f=7500,afftdn=nf=-25,dynaudnorm=f=200:g=15:p=0.7` |
| 14 | Blackwell（sm_120） | 需要 CUDA 12.8 以上 | torch 用 cu128 wheel；llama.cpp 用官方預編譯的 CUDA 版 |

## 不要沿用的部分
- 單一 worker 由頭到尾處理、快轉時跳過中間段落的設計 → 改成時間窗工作佇列加回填。
- 字幕不保存 → 改成 SQLite 快取。
- PotPlayer 風格的 UI 程式碼（`overlay.py`）→ 依 04 重寫。
- `test_stage*.py` 系列 → 改成 `tests/` 下的單元測試與整合測試。
