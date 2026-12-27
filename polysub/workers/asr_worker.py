"""asr-worker：獨立子行程（venv-asr：torch cu128 + transformers main + silero-vad）。

HTTP（只聽 127.0.0.1），API 見 03 §5.1：
    GET  /health      → {ok, model, device, vram_mb, loaded}
    POST /load        {model, dtype}
    POST /transcribe  {path, t0, t1, overlap, language, mode, voice_filter, vad:{...}}
    POST /unload

流程：ffmpeg -ss 只讀需要的時間窗 → 人聲濾鏡 → Silero VAD（CPU）→ 合併到 4–30 秒
→ Transcribe 2 批次辨識 + 逐詞時間戳 → 提交規則 → 回傳影片絕對秒數。
同一時間只處理一個請求（UI 行程的排程器也保證這點；這裡再加一把鎖保險）。

注意：Transcribe 2 的模型程式碼在 transformers main 分支，API 可能還會變動（02 §1），
與官方模型卡不一致的地方集中在 Transcribe2Backend 內，以實作當下的模型卡為準。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
# 模型只從專案內的 models\ 讀取，且不連網（單獨執行 worker 或 Phase 0 腳本時也一樣）
for _k, _v in {"HF_HOME": str(_ROOT / "models" / "hf"), "TORCH_HOME": str(_ROOT / "models" / "torch"),
               "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}.items():
    os.environ.setdefault(_k, _v)
from workers.common import commit_segments, merge_vad  # noqa: E402

SR = 16000
VOICE_FILTER = "highpass=f=80,lowpass=f=7500,afftdn=nf=-25,dynaudnorm=f=200:g=15:p=0.7"
MODEL_IDS = {
    "transcribe2": "CohereLabs/cohere-transcribe-2.0",
    "transcribe2-nano": "CohereLabs/cohere-transcribe-2.0-nano",
    "qwen3-asr-1.7b": "Qwen/Qwen3-ASR-1.7B",
}
log = logging.getLogger("asr-worker")


# ------------------------------------------------------------------ 音訊
def read_window(ffmpeg: str, path: str, t0: float, dur: float, voice_filter: bool):
    """只解碼 [t0, t0+dur)：-ss 放在 -i 前面做快速定位，任意位置都能開始（06 #5）。"""
    import numpy as np
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{t0:.3f}",
           "-t", f"{dur:.3f}", "-i", path, "-vn", "-sn", "-dn"]
    if voice_filter:
        cmd += ["-af", VOICE_FILTER]
    cmd += ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    p = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=120)
    if p.returncode != 0 and not p.stdout:
        raise RuntimeError("ffmpeg: " + p.stderr.decode("utf-8", "replace")[-400:])
    return np.frombuffer(p.stdout, dtype=np.float32).copy()


class Vad:
    def __init__(self):
        from silero_vad import load_silero_vad
        self.model = load_silero_vad()          # CPU

    def spans(self, audio, min_speech: float, min_silence: float) -> list[tuple[float, float]]:
        import torch
        from silero_vad import get_speech_timestamps
        if len(audio) < SR * 0.2:
            return []
        ts = get_speech_timestamps(torch.from_numpy(audio), self.model, sampling_rate=SR,
                                   min_speech_duration_ms=int(min_speech * 1000),
                                   min_silence_duration_ms=int(min_silence * 1000),
                                   speech_pad_ms=120, return_seconds=True)
        return [(float(t["start"]), float(t["end"])) for t in ts]


# ------------------------------------------------------------------ 語言
def guess_lang_from_script(text: str) -> str | None:
    """模型沒有回傳偵測結果時的退路：依文字系統猜。"""
    kana = sum(1 for c in text if 0x3040 <= ord(c) <= 0x30FF)
    hangul = sum(1 for c in text if 0xAC00 <= ord(c) <= 0xD7AF)
    han = sum(1 for c in text if 0x4E00 <= ord(c) <= 0x9FFF)
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    if kana:
        return "ja"
    if hangul:
        return "ko"
    if han:
        return "zh"
    if latin:
        return "en"
    return None


# ------------------------------------------------------------------ 後端
class Transcribe2Backend:
    def __init__(self, model_key: str, dtype: str = "bf16"):
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        mid = MODEL_IDS[model_key]
        self.key = model_key
        self.torch = torch
        self.processor = AutoProcessor.from_pretrained(mid)
        self.model = AutoModelForSpeechSeq2Seq.from_pretrained(
            mid, device_map="cuda" if torch.cuda.is_available() else "cpu",
            torch_dtype=torch.bfloat16 if dtype == "bf16" else torch.float16)
        self.model.eval()

    def run(self, clips: list, language: str | None, mode: str) -> list[dict]:
        """clips：16 kHz numpy 陣列清單（每段 4–30 秒）。回傳每段 {text, words:[{w,s,e}], language}。

        依 transformers 的 CohereAsrV2Processor（cohere_asr_v2）：
        - decode(..., audio_chunk_index=...) 每段音訊一個文字（> 35 秒的長音訊會自動切塊再接回）。
        - align_word_timestamps 每段音訊回傳一個 dict：{"text", "chunks": [{"text", "timestamp": (s, e)}],
          "unaligned_words", "alignment_error"}；時間相對於該段音訊開頭。
        - language=None 時模型「不會」回報偵測到的語言，所以用文字系統推測（guess_lang_from_script）。"""
        torch = self.torch
        langs = [language] * len(clips)
        inputs = self.processor.apply_transcription_request(clips, language=langs,
                                                            transcript_mode=mode)
        inputs = inputs.to(self.model.device, dtype=self.model.dtype)
        chunk_index = inputs.get("audio_chunk_index")
        with torch.inference_mode():
            out = self.model.generate(**inputs, return_alignment_logits=True)
        texts = self.processor.decode(out.sequences, skip_special_tokens=True,
                                      audio_chunk_index=chunk_index)
        if isinstance(texts, str):
            texts = [texts]
        try:
            aligned = self.processor.align_word_timestamps(
                texts, out.alignment_logits, inputs["attention_mask"], language=langs,
                audio_chunk_index=chunk_index)
            if isinstance(aligned, dict):
                aligned = [aligned]
        except Exception:  # noqa: BLE001 — 時間戳失敗時退回整段時間（line_builder 依字數切分）
            log.warning("align_word_timestamps 失敗：\n%s", traceback.format_exc())
            aligned = [{} for _ in texts]
        res = []
        for i, text in enumerate(texts[: len(clips)]):
            al = aligned[i] if i < len(aligned) else {}
            if isinstance(al, dict) and al.get("alignment_error"):
                log.debug("alignment_error: %s", al["alignment_error"])
            res.append({"text": (text or "").strip(), "words": _norm_words(al),
                        "language": language or guess_lang_from_script(text or "")})
        return res


class QwenAsrBackend:
    """備援：來源語言不在 Transcribe 的 14 種時使用（v1 已驗證）；沒有逐詞時間戳。"""

    def __init__(self, dtype: str = "bf16"):
        import torch
        from qwen_asr import Qwen3ASRModel
        self.key = "qwen3-asr-1.7b"
        self.model = Qwen3ASRModel.from_pretrained(
            MODEL_IDS[self.key], dtype=torch.bfloat16 if dtype == "bf16" else torch.float16,
            device_map="cuda:0")

    def run(self, clips: list, language: str | None, mode: str) -> list[dict]:
        res = []
        for clip in clips:
            r = self.model.transcribe(audio=(clip, SR), language=_qwen_lang(language))
            r = r[0] if isinstance(r, list) else r
            res.append({"text": getattr(r, "text", str(r)).strip(), "words": [],
                        "language": language or getattr(r, "language", None)})
        return res


def _qwen_lang(code):
    names = {"th": "Thai", "ru": "Russian", "id": "Indonesian", "ms": "Malay", "tr": "Turkish",
             "hi": "Hindi", "ja": "Japanese", "ko": "Korean", "en": "English", "zh": "Chinese"}
    return names.get(code) if code else None


def _norm_words(al) -> list[dict]:
    """把對齊結果轉成 [{w, s, e}]。接受 Cohere 的 {"chunks": [{"text", "timestamp": (s, e)}]}，
    也接受 [{word/text/w, start/s, end/e}] 或 [(word, start, end)]。"""
    if isinstance(al, dict):
        al = al.get("chunks") or al.get("words") or []
    out = []
    for w in al or []:
        try:
            if isinstance(w, dict):
                text = w.get("text", w.get("word", w.get("w", "")))
                ts = w.get("timestamp")
                s, e = (ts[0], ts[1]) if ts else (w.get("start", w.get("s")), w.get("end", w.get("e")))
            elif isinstance(w, (list, tuple)) and len(w) >= 3:
                text, s, e = w[0], w[1], w[2]
            else:
                continue
            if s is None or e is None:
                continue
            out.append({"w": str(text), "s": float(s), "e": float(e)})
        except (TypeError, ValueError, IndexError):
            continue          # 單一個詞格式不對就略過，不要讓整個時間窗失敗
    return out


# ------------------------------------------------------------------ 服務
class Worker:
    def __init__(self, ffmpeg: str, model: str, dtype: str = "bf16"):
        self.ffmpeg = ffmpeg if Path(ffmpeg).exists() else "ffmpeg"
        self.model_key = model
        self.dtype = dtype
        self.backends: dict[str, object] = {}
        self.vad: Vad | None = None
        self.lock = threading.Lock()

    def device(self) -> str:
        try:
            import torch
            return torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"
        except Exception:  # noqa: BLE001
            return "unknown"

    def vram_mb(self) -> int:
        try:
            import torch
            if torch.cuda.is_available():
                return int(torch.cuda.memory_reserved() / 2 ** 20)
        except Exception:  # noqa: BLE001
            pass
        return 0

    def load(self, key: str, dtype: str | None = None):
        with self.lock:
            dtype = dtype or self.dtype
            if key not in self.backends:
                t = time.time()
                if key == "qwen3-asr-1.7b":
                    self.backends[key] = QwenAsrBackend(dtype)
                else:
                    # 同時只常駐一個 Transcribe 模型（2B 或 Nano）
                    for k in [k for k in self.backends if k != "qwen3-asr-1.7b"]:
                        self._drop(k)
                    self.backends[key] = Transcribe2Backend(key, dtype)
                log.info("loaded %s in %.1fs", key, time.time() - t)
            if key != "qwen3-asr-1.7b":
                self.model_key = key
            if self.vad is None:
                self.vad = Vad()

    def _drop(self, key):
        self.backends.pop(key, None)
        import gc
        gc.collect()
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def unload(self):
        with self.lock:
            for k in list(self.backends):
                self._drop(k)

    def transcribe(self, req: dict) -> dict:
        key = req.get("model") or self.model_key
        if key not in self.backends:
            self.load(key)
        with self.lock:
            return self._transcribe(req, key)

    def _transcribe(self, req: dict, key: str) -> dict:
        t0, t1 = float(req["t0"]), float(req["t1"])
        overlap = float(req.get("overlap", 5.0))
        vadp = {"min_speech": 0.25, "min_silence": 0.5, "merge_to": 4.0, "max_seg": 30.0,
                **(req.get("vad") or {})}
        want = t1 - t0 + overlap
        a = time.perf_counter()
        audio = read_window(self.ffmpeg, req["path"], t0, want, bool(req.get("voice_filter")))
        b = time.perf_counter()
        got = len(audio) / SR
        read_end = t0 + got
        duration = read_end if got < want - 0.25 else None       # 讀不滿 → 到檔尾了
        spans = merge_vad(self.vad.spans(audio, vadp["min_speech"], vadp["min_silence"]),
                          vadp["merge_to"], vadp["max_seg"])
        c = time.perf_counter()
        clips = [audio[int(s * SR): int(e * SR)] for s, e in spans]
        language = req.get("language")
        results = self.backends[key].run(clips, language, req.get("mode", "verbatim")) \
            if clips else []
        d = time.perf_counter()
        segs, votes = [], {}
        for (s, e), r in zip(spans, results):
            if not r["text"]:
                continue
            words = [{"w": w["w"], "s": round(t0 + s + w["s"], 3), "e": round(t0 + s + w["e"], 3)}
                     for w in r["words"]]
            segs.append({"start": round(t0 + s, 3), "end": round(t0 + e, 3), "text": r["text"],
                         "words": words})
            if r.get("language"):
                votes[r["language"]] = votes.get(r["language"], 0.0) + (e - s)
        committed, until, eof = commit_segments(segs, t0, t1, read_end, duration)
        lang, conf = language, 1.0 if language else 0.0
        if not language and votes:
            lang = max(votes, key=votes.get)
            conf = votes[lang] / sum(votes.values())
        return {"language": lang, "language_conf": round(conf, 3), "segments": committed,
                "committed_until": round(until, 3), "eof": eof, "model": key,
                "timings": {"decode_ms": int((b - a) * 1000), "vad_ms": int((c - b) * 1000),
                            "asr_ms": int((d - c) * 1000)}}


def make_handler(worker: Worker):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/health"):
                loaded = worker.model_key in worker.backends
                self._send(200, {"ok": loaded, "status": "ok" if loaded else "loading",
                                 "model": worker.model_key, "device": worker.device(),
                                 "vram_mb": worker.vram_mb(), "pid": os.getpid(),
                                 "loaded": sorted(worker.backends)})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/load":
                    worker.load(req.get("model", worker.model_key), req.get("dtype"))
                    self._send(200, {"ok": True, "model": worker.model_key,
                                     "vram_mb": worker.vram_mb()})
                elif self.path == "/transcribe":
                    self._send(200, worker.transcribe(req))
                elif self.path == "/unload":
                    worker.unload()
                    self._send(200, {"ok": True})
                else:
                    self._send(404, {"error": "not found"})
            except Exception as e:  # noqa: BLE001
                log.error("%s", traceback.format_exc())
                self._send(500, {"error": f"{type(e).__name__}: {e}"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=47801)
    ap.add_argument("--model", default="transcribe2")
    ap.add_argument("--dtype", default="bf16")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--no-preload", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        import truststore           # 06 #10：公司代理或防毒攔截 HTTPS 時的模型下載
        truststore.inject_into_ssl()
    except Exception:  # noqa: BLE001
        pass
    worker = Worker(a.ffmpeg, a.model, a.dtype)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(worker))
    if not a.no_preload:
        # 先開始監聽（/health 可回應），模型在背景載入；/transcribe 會等載入完成
        threading.Thread(target=worker.load, args=(a.model,), daemon=True).start()
    log.info("asr-worker listening on 127.0.0.1:%d", a.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
