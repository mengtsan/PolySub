"""Phase 0-1：Transcribe 2（2B / Nano）在本機的速度、VRAM、逐詞時間戳、短句語言偵測。

在 venv-asr 執行（需要 torch cu128 + transformers main + soundfile）：
    venv-asr\\Scripts\\python tests\\phase0\\bench_asr.py --models transcribe2,transcribe2-nano
素材：samples\\_phase0\\{ja,ko,en,zh}\\*.wav（tests\\make_test_media.ps1 產生的中性語音）。
結果：tests\\phase0\\out\\asr_*.json，並印出可貼進 BENCHMARK.md 的表格。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from workers.asr_worker import SR, QwenAsrBackend, Transcribe2Backend  # noqa: E402


def load_wav(p: Path):
    import numpy as np
    import soundfile as sf
    a, sr = sf.read(str(p), dtype="float32", always_2d=True)
    a = a.mean(axis=1)
    if sr != SR:
        import torch
        import torchaudio.functional as F
        a = F.resample(torch.from_numpy(a), sr, SR).numpy()
    return np.ascontiguousarray(a)


def main():
    import torch
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="transcribe2,transcribe2-nano")
    ap.add_argument("--with-qwen", action="store_true", help="同時跑 Qwen3-ASR-1.7B 比較")
    ap.add_argument("--samples", default=str(ROOT / "samples" / "_phase0"))
    a = ap.parse_args()
    out_dir = Path(__file__).parent / "out"
    out_dir.mkdir(exist_ok=True)
    clips = sorted(Path(a.samples).glob("*/*.wav"))
    if not clips:
        sys.exit("沒有素材：先執行 tests\\make_test_media.ps1")
    keys = a.models.split(",") + (["qwen3-asr-1.7b"] if a.with_qwen else [])
    table = []
    for key in keys:
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        t = time.time()
        be = QwenAsrBackend() if key == "qwen3-asr-1.7b" else Transcribe2Backend(key)
        load_s = time.time() - t
        rows = []
        for p in clips:
            lang = p.parent.name
            audio = load_wav(p)
            dur = len(audio) / SR
            for mode, language in (("指定", lang), ("自動", None)):
                torch.cuda.synchronize()
                t = time.perf_counter()
                r = be.run([audio], language, "verbatim")[0]
                torch.cuda.synchronize()
                el = time.perf_counter() - t
                ws = r["words"]
                mono = all(w["s"] <= w["e"] for w in ws) and all(
                    x["s"] <= y["s"] + 1e-3 for x, y in zip(ws, ws[1:]))
                rows.append({"clip": f"{lang}/{p.name}", "dur": round(dur, 2), "lang_mode": mode,
                             "detected": r.get("language"), "sec": round(el, 3),
                             "rtf_x": round(dur / el, 1), "words": len(ws),
                             "ts_monotonic": mono, "ts_in_range": all(
                                 0 <= w["s"] <= dur + 0.2 for w in ws),
                             "text": r["text"]})
        peak = torch.cuda.max_memory_allocated() / 2 ** 30
        res = {"model": key, "load_s": round(load_s, 1), "vram_peak_gb": round(peak, 2),
               "device": torch.cuda.get_device_name(0), "rows": rows}
        (out_dir / f"asr_{key}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
        spec = [r for r in rows if r["lang_mode"] == "指定"]
        short = [r for r in rows if r["dur"] < 4]
        short_auto_empty = sum(1 for r in short if r["lang_mode"] == "自動" and not r["text"])
        table.append((key, load_s, peak, sum(r["rtf_x"] for r in spec) / max(1, len(spec)),
                      sum(r["ts_monotonic"] and r["ts_in_range"] for r in spec), len(spec),
                      short_auto_empty, sum(1 for r in short if r["lang_mode"] == "自動")))
        del be
    print("| 模型 | 載入秒數 | VRAM 峰值 GB | 平均即時倍數 | 時間戳合理 | <4 秒自動偵測空白 |")
    print("|---|---|---|---|---|---|")
    for k, ls, pk, rtf, ok, n, se, sn in table:
        print(f"| {k} | {ls:.1f} | {pk:.2f} | {rtf:.1f}x | {ok}/{n} | {se}/{sn} |")


if __name__ == "__main__":
    main()
