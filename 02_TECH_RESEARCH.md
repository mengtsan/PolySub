# 02 技術研究（2026-12-09 查證）

## 1. Cohere Transcribe 2（辨識）

| 項目 | 內容 |
|---|---|
| 發佈 | 2026-12-07；Apache 2.0；權重在 Hugging Face |
| 尺寸 | `CohereLabs/cohere-transcribe-2.0`（2B，BF16）；`CohereLabs/cohere-transcribe-2.0-nano`（450M） |
| 架構 | FastConformer encoder 加上輕量 Transformer decoder（GQA），另有兩個小 head 負責逐詞時間戳 |
| 語言 | ar, de, el, en, es, fr, it, **ja, ko**, nl, pl, pt, vi, **zh**；`language=None` 為自動偵測 |
| 模式 | `transcript_mode="verbatim"`（預設，保留贅詞）或 `"clean"` |
| 時間戳 | `generate(..., return_alignment_logits=True)` 加上 `processor.align_word_timestamps(...)`，精度 10 ms |
| 長音訊 | > 35 秒會自動在安靜處切段，用 `audio_chunk_index` 接回 |
| 短句 | 官方提醒：**< 4 秒的片段自動語言偵測錯誤較多，應明確指定語言**；建議把 < 4 秒的 VAD 段合併 |
| 批次 | `apply_transcription_request` 可以傳入音訊清單，`language` 也可以傳清單 |
| 安裝 | 模型程式碼在 transformers **main 分支**，下一版才正式發行：`pip install "transformers[torch,audio] @ git+https://github.com/huggingface/transformers"`；需要 Python 3.11 以上 |
| 速度 | 官方：H100 加 vLLM 約 4,310 倍即時速度。5090 Laptop 的數字要在 Phase 0 實測 |
| VRAM | 官方沒寫；2B BF16 推估約 5 GB 加上啟用記憶體，要實測 |
| 其他後端 | vLLM（Windows 要用 WSL2，**本專案不用**）；GGUF：`cstr/cohere-transcribe-2.0-GGUF`、`cstr/cohere-transcribe-2.0-nano-GGUF`（CrispASR，可當 Phase 0 的備案） |
| 準確度 | Open ASR Leaderboard 英文平均 WER 4.39%（Whisper large-v3 為 7.84%，Cohere 官方數據） |

基本用法（官方範例）：
```python
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
model_id = "CohereLabs/cohere-transcribe-2.0"
processor = AutoProcessor.from_pretrained(model_id)
model = AutoModelForSpeechSeq2Seq.from_pretrained(model_id, device_map="auto")
inputs = processor.apply_transcription_request(audio_16k_mono, language="ja",
            transcript_mode="verbatim").to(model.device, dtype=model.dtype)
out = model.generate(**inputs, return_alignment_logits=True)
texts = processor.decode(out.sequences, skip_special_tokens=True)
words = processor.align_word_timestamps(texts, out.alignment_logits, inputs["attention_mask"],
            language="ja", audio_chunk_index=inputs["audio_chunk_index"])
```
> transformers main 分支的 API 可能還會變動，以實作當下的模型卡為準。

來源：https://huggingface.co/CohereLabs/cohere-transcribe-2.0 、https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano

## 2. Hy-MT2（翻譯）

- 騰訊混元，2026-05 開源。1.8B、7B、30B-A3B（MoE，啟用 3B）三種尺寸，**33 種語言**，加上 5 種中國方言或少數民族語言。
- 能遵循翻譯指令：**上下文翻譯、詞彙表（術語）、分隔符號結構化翻譯、風格指定**，對字幕批次翻譯很有用。
- GGUF：`tencent/Hy-MT2-7B-GGUF`（Q4_K_M 約 4.6 GB）、`tencent/Hy-MT2-30B-A3B-GGUF`（Q4_K_M 約 18.2 GB）。v1 已經用 llama-server 跑通這兩個。
- 生成參數依模型卡：7B 為 temperature 0.7、top_p 0.6、top_k 20、repeat_penalty 1.05；30B-A3B 為 top_p 1.0、top_k 不限。**批次翻譯建議實測 temperature 降到 0.2–0.3 是否更穩定地保持行數。**
- **官方提示詞範本（中英雙語，含上下文、詞彙表等）請直接從模型卡或 GitHub 複製**，不要自己改寫格式。
- 來源：https://huggingface.co/tencent/Hy-MT2-7B 、https://github.com/Tencent-Hunyuan/Hy-MT2

## 3. libmpv（播放）

- 用 `python-mpv`（`pip install mpv`）加上 `libmpv-2.dll`（Windows 版 mpv-dev 套件）。
- 嵌入 Qt：建立一個 `QWidget`，設定 `WA_NativeWindow`，把 `int(widget.winId())` 傳給 mpv 的 `wid` 選項。
- 字幕顯示有兩種做法：
  1. **`osd-overlay` 指令**（建議）：程式每 50 ms 依 `time-pos` 決定要顯示的行，用 ASS 格式送到 OSD。主、副字幕的樣式完全可控，內容隨時更新，不用寫檔。
  2. `sub-add` 加上持續改寫字幕檔再 `sub-reload`：mpv 原生渲染，但會閃爍、有 I/O。只用於匯出後的驗證。
- 時間軸三層顏色：Qt 自繪的 slider（mpv 不負責 UI）。
- 要在 Phase 0 驗證：嵌入後硬體解碼正常、全螢幕切換時 OSD 正常、高 DPI 縮放下字幕大小正確。

## 4. 其他

- **Qwen3-ASR**（備援）：v1 已驗證；來源語言不在 Transcribe 的 14 種時自動改用。放在同一個 `asr-worker` 行程內，用到時才載入。
- **Silero VAD**：v1 已使用；在 `asr-worker` 內以 CPU 執行。
- **NVML**（`pynvml`）：UI 行程用它讀取各行程的 VRAM，不需要 CUDA runtime。
- **Windows Job Object**：v1 已實作，讓子行程跟主程式同生共死，沿用。

## 5. 風險

| # | 風險 | 對策 |
|---|---|---|
| R1 | transformers main 分支不穩，或 Blackwell 加 cu128 有相容問題 | Phase 0 先驗證；備案：CrispASR GGUF 子行程 |
| R2 | 2B 辨識模型加 7B 翻譯模型的 VRAM 加總太緊 | 實測；不夠就改用 Nano，或翻譯改 1.8B |
| R3 | 兩個 GPU 行程時間重疊又引發 deadlock（v1 的教訓） | 排程器全域 GPU 鎖，同時只送一個請求 |
| R4 | Hy-MT2 批次輸出的行數與輸入不符 | 編號格式加上驗證，失敗時把該批拆半重試，最後逐句翻 |
| R5 | libmpv 嵌入 PyQt6 在 Windows 的相容性 | Phase 0 先驗證；備案是保留 v1 的 QGraphicsView 播放方式 |
| R6 | 翻譯成為瓶頸，多語言跟不上 | 優先序排程：主字幕優先，其他語言用剩下的時間；可設定同時最多幾條軌 |
