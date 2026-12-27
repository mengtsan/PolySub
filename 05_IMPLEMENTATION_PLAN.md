# 05 實作計畫

每個階段完成後，回報完成條件的結果，再進入下一階段。

## Phase 0：技術驗證（不做 UI）
1. 建立 `venv-asr`：Python 3.12、torch cu128、transformers main 分支。用中性測試語音（日、韓、英、中各 5 段，3–30 秒）跑 Transcribe 2（2B 與 Nano）：
   - 記錄每段耗時、即時速度倍數、VRAM 峰值、逐詞時間戳是否合理。
   - 跟 v1 的 Qwen3-ASR-1.7B 比較同樣素材的辨識結果（人工判斷）。
   - 測試 < 4 秒短句在「自動偵測」和「指定語言」下的差異。
2. 同時常駐 Transcribe 2（2B）與 llama-server（Hy-MT2-7B），交替呼叫 200 次（嚴格序列化），確認沒有 deadlock，並記錄兩者的 VRAM。
3. Hy-MT2-7B 批次翻譯 20 行：測試 `prompts/hy_mt2_prompts.md` 的格式，記錄行數對齊成功率（目標 ≥ 98%）和每批耗時；比較 temperature 0.2 和 0.7。
4. libmpv 嵌入 PyQt6：播放 mkv / mp4、硬體解碼、`osd-overlay` 顯示兩行 ASS、全螢幕切換、高 DPI。

**完成條件**：`BENCHMARK.md` 包含以上數據，並決定預設的 ASR 模型（2B 或 Nano）和 MT 的 temperature。不通過的項目改用 02 §5 的對策，回報後再繼續。

## Phase 1：子行程與 Client
- `asr_worker.py`（§5.1 API）、`procs.py`（啟動、健康檢查、Job Object、重啟）、`asr_client.py`、`mt_client.py`。
- **完成條件**：用命令列工具對一部 45 分鐘影片，從頭到尾跑完辨識，產出 JSON；強制結束主行程後，子行程也跟著消失。

## Phase 2：核心（無 UI）
- `scheduler.py`、`coverage.py`、`line_builder.py`、`lang_lock.py`、`cache.py`、`orchestrator.py`、`export.py`。
- 單元測試：時間窗提交規則（句子不會被切斷）、區間合併、斷行規則、優先序與快轉時取消工作、翻譯行數不符時拆半重試。
- **完成條件**：無頭模式模擬播放（時鐘以 1 倍速前進），在指定秒數觸發快轉，輸出領先量曲線，符合 01 的非功能需求；匯出 SRT 正確。

## Phase 3：播放器
- `mpv_player.py`、無邊框主視窗、疊加式標題列與控制列（自動淡出）、時間軸（三層）、右鍵選單、快捷鍵、OSD 字幕、全螢幕、緩衝暫停邏輯。
- **完成條件**：驗收標準 1、2、3。

## Phase 4：側欄
- 可停靠側欄：逐字稿（跟隨、跳轉、編輯）、播放清單（字幕完成度、背景產生）、詞彙表（編輯、重翻受影響的行）、字幕軌進度；匯出。

## Phase 5：偏好設定對話框
- 辨識與翻譯（模型切換、語言鎖定）、GPU 與佇列（NVML 的 VRAM、佇列、子行程重啟）、字幕外觀（即時預覽）、快取與匯出、快捷鍵；播放清單的 FTS 搜尋。

## Phase 6：收尾
- `setup.ps1`：uv 建立兩個 venv，下載 llama.cpp（CUDA 版）、ffmpeg、libmpv；模型首次執行時下載（沿用 v1 的 truststore 處理）。
- 跑完全部驗收標準；README 寫清楚安裝、執行、已知問題。
