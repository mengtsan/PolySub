# 03 架構

## 1. 行程切分

```
┌──────────────── polysub.exe（UI 行程，Python 3.12，無 torch / CUDA）────────────────┐
│ PyQt6 介面  ── libmpv（播放、OSD 字幕）                                             │
│ Orchestrator：工作佇列、優先序、GPU 鎖、字幕行建構、SQLite 快取                      │
│ AsrClient ──HTTP 127.0.0.1:47801──┐     MtClient ──HTTP 127.0.0.1:47802──┐           │
└───────────────────────────────────┼──────────────────────────────────────┼───────────┘
                                    ▼                                      ▼
            asr-worker（Python，torch cu128 + transformers）      mt-server（llama-server.exe）
            ffmpeg 讀取時間窗 → 人聲濾鏡 → Silero VAD（CPU）      Hy-MT2 GGUF
            → Transcribe 2 / Qwen3-ASR → 逐詞時間戳                OpenAI 相容 /v1/chat/completions
```

- 兩個子行程都由 UI 行程啟動，並綁進 **Windows Job Object**（主程式結束或當機時，系統一併關閉它們）。
- 兩個子行程都只監聽 127.0.0.1，請求不經過系統代理。
- 使用兩個獨立的 Python 環境：`venv-ui`（PyQt6、python-mpv、numpy、pynvml）與 `venv-asr`（torch 2.x+cu128、transformers main、silero-vad、qwen-asr）。

## 2. 目錄結構

```
polysub/
  app/
    main.py                 # 進入點
    ui/                     # main_window.py, side_panel.py, timeline.py, engine_page.py, library_page.py, theme.py
    player/mpv_player.py    # libmpv 包裝：載入、播放控制、time-pos、osd-overlay
    core/
      orchestrator.py       # 每部影片一個 Session；產生工作、收結果
      scheduler.py          # 優先佇列 + 全域 GPU 鎖
      coverage.py           # 區間集合（已辨識、各語言已翻譯）
      line_builder.py       # 逐詞時間戳 → 字幕行
      lang_lock.py          # 來源語言偵測投票與鎖定
      cache.py              # SQLite（schema 見 §6）
      export.py             # SRT / ASS / VTT / 雙語 ASS
    engines/
      asr_client.py, mt_client.py
      procs.py              # 啟動子行程、健康檢查、Job Object、重啟
  workers/
    asr_worker.py           # HTTP 伺服器（見 §5.1）
  tools/                    # llama.cpp\、ffmpeg\、mpv\（libmpv-2.dll）— 由 setup 下載
  setup.ps1, setup.bat, run.bat
  tests/                    # 單元測試 + 中性測試素材產生腳本
```

## 3. GPU 排程（最重要）

- 全域一把 **GPU 鎖**：任何時刻只有一個 GPU 請求在執行（ASR 或 MT 二選一）。
- 工作類型：`AsrJob(video, t0, t1)`、`MtJob(video, lang, line_ids[≤20])`。
- 優先序（數字小者先）：

| 等級 | 內容 |
|---|---|
| P0 | 正在播放的影片，播放點前 60 秒內的辨識，以及**主字幕**的翻譯 |
| P1 | 正在播放的影片，主字幕往後預讀（領先量 < 10 分鐘時繼續） |
| P2 | 正在播放的影片，其他顯示中或啟用中的語言 |
| P3 | 正在播放的影片，回填快轉跳過的區段 |
| P4 | 片庫中「先在背景產生字幕」的影片 |

- 同一等級內，影片時間越早的越先處理。
- 快轉時：取消所有還沒開始、位於舊播放點附近的 P0／P1 工作，以新的播放點重新產生 P0。**已在執行中的請求不中斷**（打斷 GPU 呼叫會增加風險），等它完成。
- 依賴關係：某段的 MtJob 只有在該段 ASR 完成、字幕行建好之後才會產生。
- 子行程逾時（ASR 120 秒、MT 60 秒）：標記該工作失敗並重新排隊一次；連續 3 次失敗就重啟該子行程。

## 4. 處理流程

### 4.1 辨識時間窗
1. 排程器挑出 `AsrJob(t0, t1)`，時間窗預設 30 秒，結尾往後多讀 5 秒當重疊區。
2. asr-worker：`ffmpeg -ss t0 -t (t1-t0+5) -i file [-af 人聲濾鏡] -ac 1 -ar 16000 -f f32le -`（只讀這一段，支援任意位置開始，不需要把整檔解碼進記憶體）。
3. Silero VAD 切段，相鄰段合併到 ≥ 4 秒、≤ 30 秒（依 Transcribe 官方建議）。
4. 這批段落一次送進 Transcribe 2（批次），帶入鎖定的語言（見 4.3）與 `transcript_mode`。
5. 回傳每段的文字和逐詞時間戳（加上 t0 換算成影片的絕對時間）。
6. **提交規則**：只提交開始時間 < t1 的段落；下一個時間窗從最後一個提交段落的結束時間開始。這樣句子不會被時間窗切斷。
7. 過濾幻覺：只有標點或符號、或同一個字元重複的輸出直接丟棄（沿用 v1 的 `is_speech_text`）。

### 4.2 字幕行建構（line_builder，CPU）
- 輸入：逐詞時間戳；輸出：字幕行（start、end、text）。
- 斷行條件（依序判斷）：句末標點（。！？.!?）→ 停頓 > 0.5 秒 → 長度超過上限（CJK 每行 22 字、拉丁文字 42 字元，每條最多 2 行）→ 時長超過 6 秒。
- 最短顯示 1 秒；結束時間 = min(下一行開始時間, 最後一個詞結束 + 0.6 秒)。
- 每一行有固定的 `line_id`，所有語言的翻譯都對應到同一個 line_id，雙語字幕才會對齊。

### 4.3 來源語言鎖定（lang_lock）
- 影片開始時，前幾個 ≥ 4 秒的段落用 `language=None` 自動偵測。
- 累積 60 秒語音（或至少 8 段）後多數決，信心 ≥ 0.8 就鎖定，之後所有請求都帶這個語言。v1 的教訓：短語氣詞在自動偵測下會回傳空字串，指定語言後就救回來了。
- 鎖定前已辨識的段落：用鎖定的語言重跑一次（成本很低）。
- 偵測到的語言不在 Transcribe 的 14 種：改用 Qwen3-ASR。
- 使用者手動指定時直接鎖定，並重跑播放點附近的區段。

### 4.4 翻譯批次
- 每批最多 20 行，加上同一語言前 5 行的「原文 → 譯文」當上下文，加上詞彙表。
- 格式與解析見 `prompts/hy_mt2_prompts.md`。行數對不上時，把該批拆半重試；到 1 行還失敗就保留原文，標記為 `failed`。
- 一個請求只翻一種目標語言。

### 4.5 顯示
- UI 每 50 ms 取得 mpv 的 `time-pos`，用二分搜尋找出當下的行，組成 ASS（主字幕一行、副字幕一行）後呼叫 `osd-overlay`；內容沒變就不送。
- 時間軸三層：`coverage` 的已辨識區間、主字幕已翻譯區間、播放位置。
- 緩衝：主字幕已覆蓋的範圍領先播放點 < 1 秒，且設定為「等待」時 → 暫停並顯示「字幕處理中…」；領先 ≥ 5 秒時續播。

## 5. 介面定義

### 5.1 asr-worker（HTTP，JSON）
```
GET  /health                       → {ok, model, device, vram_mb}
POST /load      {model: "transcribe2"|"transcribe2-nano"|"qwen3-asr-1.7b", dtype: "bf16"}
POST /transcribe
  {path, t0, t1, overlap: 5.0, language: "ja"|null, mode: "verbatim"|"clean",
   voice_filter: true, vad: {min_speech: 0.25, min_silence: 0.5, merge_to: 4.0, max_seg: 30.0}}
  → {language, language_conf,
     segments: [{start, end, text, words: [{w, s, e}]}],   # 影片的絕對秒數
     committed_until, timings: {decode_ms, vad_ms, asr_ms}}
POST /unload
```

### 5.2 mt-server
- `llama-server.exe -m <gguf> --host 127.0.0.1 --port 47802 -c 8192 -ngl 99 -np 1`
- 呼叫 `/v1/chat/completions`，`stream: false`，參數見提示詞文件。

## 6. 快取資料庫（SQLite，`%APPDATA%\PolySub\cache.db`）

```sql
videos(id TEXT PRIMARY KEY,           -- sha1(檔案大小 + 前 1MB + 後 1MB)
       path TEXT, duration REAL, src_lang TEXT, src_lang_locked INTEGER, added_at INTEGER)
asr_segments(id INTEGER PRIMARY KEY, video_id TEXT, start REAL, end REAL, text TEXT,
       words_json TEXT, model TEXT, mode TEXT)
lines(id INTEGER PRIMARY KEY, video_id TEXT, start REAL, end REAL, src_text TEXT)
translations(line_id INTEGER, lang TEXT, text TEXT, model TEXT, status TEXT,  -- ok/failed/manual
       updated_at INTEGER, PRIMARY KEY(line_id, lang))
coverage(video_id TEXT, kind TEXT,     -- 'asr' 或 'mt:<lang>'
       t0 REAL, t1 REAL)               -- 合併後的區間
tracks(video_id TEXT, lang TEXT, role TEXT, PRIMARY KEY(video_id, lang))  -- main/sub/hidden
glossary(scope TEXT, src TEXT, dst_lang TEXT, dst TEXT)   -- scope = video_id 或系列名稱
CREATE VIRTUAL TABLE lines_fts USING fts5(src_text, content='lines', content_rowid='id');
```

- `status='manual'` 的翻譯永遠不會被自動重算覆蓋。
- 換了 ASR 模型：舊結果保留；只在使用者按「用新模型重算」時才清除。

## 7. 啟動流程

1. UI 啟動 → 背景啟動 asr-worker 和 mt-server，載入預設模型（顯示進度）。
2. 使用者開啟影片 → mpv 立刻播放 → Orchestrator 讀取快取 → 產生 P0 工作。
3. 第一個 AsrJob 完成 → 建立字幕行 → P0 MtJob（主字幕）→ 顯示。
4. 其他語言依 P2 補上。
