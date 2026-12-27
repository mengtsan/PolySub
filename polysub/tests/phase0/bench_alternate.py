"""Phase 0-2：asr-worker（Transcribe 2）與 mt-server（Hy-MT2-7B）同時常駐，嚴格序列化交替呼叫 N 次，
確認沒有 deadlock（每次呼叫都有逾時），並用 nvidia-smi 記錄 VRAM。

    python tests\\phase0\\bench_alternate.py --video samples\\_ui_test\\testsrc_3min.mkv --n 200 --start-procs
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.config import Settings, data_dir  # noqa: E402
from app.core.translator import build_prompt, max_tokens_for  # noqa: E402
from app.engines.asr_client import AsrClient  # noqa: E402
from app.engines.mt_client import MtClient  # noqa: E402


def vram_mb() -> int:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,"
                            "nounits"], capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return -1


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--start-procs", action="store_true")
    a = ap.parse_args()
    st = Settings.load()
    procs = None
    base = vram_mb()
    if a.start_procs:
        from app.engines.procs import Procs
        procs = Procs(st, data_dir() / "logs")
        procs.start_all()
    asr, mt = AsrClient(model=st.asr_model), MtClient(model=st.mt_model, temperature=0.2)
    after_load = vram_mb()
    dur = 170.0
    lines = ["この橋は百年前に建てられました。"] * 20
    log, peak, fails = [], after_load, 0
    try:
        for i in range(a.n):
            t = time.perf_counter()
            try:
                if i % 2 == 0:
                    t0 = (i * 7.3) % dur
                    r = asr.transcribe(str(Path(a.video).resolve()), t0, t0 + 30, 5, "ja",
                                       "verbatim", True)
                    what = f"asr {len(r['segments'])} segs"
                else:
                    text = mt.complete(build_prompt(lines, "zh-Hant"), max_tokens_for(lines))
                    what = f"mt {len(text.splitlines())} rows"
                ok = True
            except Exception as e:  # noqa: BLE001
                ok, what = False, f"失敗：{e}"
                fails += 1
            el = time.perf_counter() - t
            v = vram_mb()
            peak = max(peak, v)
            log.append({"i": i, "ok": ok, "sec": round(el, 2), "vram_mb": v, "what": what})
            print(f"{i:4d} {'OK ' if ok else 'ERR'} {el:6.2f}s VRAM {v} MB  {what}", flush=True)
    finally:
        if procs:
            procs.stop_all()
    res = {"n": a.n, "fails": fails, "vram_baseline_mb": base, "vram_after_load_mb": after_load,
           "vram_peak_mb": peak, "log": log}
    d = Path(__file__).parent / "out"
    d.mkdir(exist_ok=True)
    (d / "alternate.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    print(f"完成 {a.n} 次，失敗 {fails}；VRAM 基準 {base} MB，載入後 {after_load} MB，峰值 {peak} MB")


if __name__ == "__main__":
    main()
