# PolySub：本地多語字幕播放器（realtime-translator 重新設計版）實作包

這是 `mengtsan/realtime-translator` 的**重新設計**，不是小改版。舊專案證明了「本機邊播邊翻」可行，也踩過很多坑；新版保留那些**教訓**，程式碼大部分重寫。

| 順序 | 檔案 | 內容 |
|---|---|---|
| 1 | `01_PRODUCT_SPEC.md` | 目標、功能需求、驗收標準 |
| 2 | `02_TECH_RESEARCH.md` | Transcribe 2 / Hy-MT2 / libmpv 的查證結果、限制與來源 |
| 3 | `03_ARCHITECTURE.md` | 行程切分、GPU 排程、處理流程、API、資料庫、目錄結構 |
| 4 | `04_UI_SPEC.md` | 三個畫面的版面、元件、狀態、視覺規格 |
| 5 | `05_IMPLEMENTATION_PLAN.md` | 分階段任務（含 Phase 0 技術驗證）與完成條件 |
| 6 | `06_LESSONS_FROM_V1.md` | 舊版踩過的坑，新版必須遵守或避開 |
| — | `prompts/hy_mt2_prompts.md` | 翻譯批次提示詞與輸出解析規則 |
| — | `ui-mock/*.html`、`*.png` | 視窗模式（含右鍵選單與側欄）、全螢幕、偏好設定對話框 |

## 一句話

用 RTX 5090 筆電在本機播放影片，背景用 **Cohere Transcribe 2** 辨識、**Hy-MT2** 翻譯，同時產生**多種語言的字幕軌**（主字幕加副字幕），處理進度永遠領先播放點。字幕存進快取，可以搜尋、跳轉、匯出。全程離線。

## 跟 v1 的主要差異

| | v1 | v2（本設計） |
|---|---|---|
| 辨識 | Qwen3-ASR，在播放器行程內 | **Transcribe 2（2B）**，在獨立的 `asr-worker` 行程；Qwen3-ASR 降為備援 |
| 翻譯 | Hy-MT2 逐句翻，只翻成繁中 | Hy-MT2 **每批 20 句、帶上下文與詞彙表**，同時翻成 **N 種語言** |
| 播放器 | Qt QMediaPlayer + QGraphicsView | **libmpv** 嵌入 PyQt6（格式支援、硬體解碼、字幕渲染都交給 mpv） |
| 處理方式 | 單一 worker 由頭到尾逐句處理，快轉時跳過中間段落 | **以時間窗為單位的工作佇列**，有優先序；快轉立刻插隊，跳過的段落之後回填 |
| 字幕保存 | 不保存，每次重算 | **SQLite 快取**，重開即顯示；匯出 SRT / ASS / VTT |
| 介面 | PotPlayer 風格 | 重新設計的桌面播放器：疊加式控制列、右鍵字幕選單、可停靠的逐字稿／播放清單側欄、偏好設定對話框 |

## 給實作者的硬性規則

1. **播放器（UI）行程不准 import torch 或任何 CUDA 套件。**GPU 工作只在 `asr-worker` 和 `mt-server` 兩個子行程內執行。
2. **同一時間只能有一個 GPU 工作**（辨識或翻譯）。由排程器保證，見 `03_ARCHITECTURE.md` §3。
3. 全程離線：除了首次下載模型，不准連網。
4. 測試與截圖只能用**中性的測試素材**（`ffmpeg testsrc` 加上中性的測試語音），不能用使用者的影片資料夾（見 `06_LESSONS_FROM_V1.md`）。
5. 先做 Phase 0：確認 Transcribe 2 在 Windows 加 RTX 5090 Laptop 上的速度、VRAM 和品質，再寫其他東西。
