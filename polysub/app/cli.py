"""命令列工具（Phase 1 完成條件）：對整部影片從頭到尾跑完辨識（與翻譯），輸出 JSON / 字幕檔。

    python -m app.cli transcribe 影片.mkv --out result.json [--langs zh-Hant,en] [--start-procs]
    python -m app.cli export 影片.mkv --lang zh-Hant --format srt
    python -m app.cli search 關鍵字

--start-procs：由本工具啟動 asr-worker 與 mt-server（綁進 Job Object：本工具被強制結束時，
子行程也會跟著消失——驗收標準 5 可以用這個方式在工作管理員測試）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import SRC, Settings, data_dir  # noqa: E402
from app.core.cache import Cache  # noqa: E402
from app.core.export import write  # noqa: E402
from app.core.orchestrator import Orchestrator  # noqa: E402
from app.core.util import fmt_time  # noqa: E402


def _engines(st: Settings, fake: bool, duration: float | None, procs=None):
    if fake:
        from app.engines.fake import FakeAsr, FakeMt
        return FakeAsr(duration or 600), FakeMt()
    from app.engines.asr_client import AsrClient
    from app.engines.mt_client import MtClient
    return AsrClient(model=st.asr_model,
                     ensure_fallback=procs.ensure_qwen if procs else None), MtClient(model=st.mt_model,
                                                   temperature=st.mt_temperature)


def cmd_transcribe(a) -> int:
    st = Settings.load()
    if a.src_lang:
        st.src_lang = a.src_lang
    langs = [l for l in (a.langs or "").split(",") if l]
    if langs:
        st.default_main = langs[0]
    else:
        st.default_main = SRC
    st.default_sub = ""
    procs = None
    if a.start_procs and not a.fake:
        from app.engines.procs import Procs
        procs = Procs(st, data_dir() / "logs")
        print("啟動子行程…", flush=True)
        procs.start_all()
        print({p.name: (p.state, p.message) for p in (procs.asr, procs.mt)}, flush=True)
    cache = Cache(a.cache or (data_dir() / "cache.db"))
    asr, mt = _engines(st, a.fake, a.duration, procs)
    orch = Orchestrator(cache, st, asr, mt)
    s = orch.open(a.video, a.duration)
    for l in langs[1:]:
        orch.add_language(l, "hidden")
    t_start = time.time()
    n = 0
    try:
        while True:
            job = orch.run_one()
            if job is None:
                break
            n += 1
            if n % 5 == 0 or job.kind == "asr":
                cov = s.asr.total()
                print(f"[{time.time() - t_start:7.1f}s] {job.describe():<32} 已辨識 "
                      f"{fmt_time(cov)}  行數 {len(s.lines)}", flush=True)
    finally:
        orch.flush_coverage()
        if procs:
            procs.stop_all()
    elapsed = time.time() - t_start
    out = {
        "video": a.video, "video_id": s.vid, "duration": s.duration, "src_lang": s.lang.locked,
        "elapsed_s": round(elapsed, 1), "jobs": n, "stats": orch.stats,
        "lines": [{"id": l.id, "start": round(l.start, 3), "end": round(l.end, 3), "src": l.text,
                   **{lg: orch.text_of(l.id, lg) for lg in langs}} for l in s.lines],
    }
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{len(s.lines)} 行，耗時 {elapsed:.1f} 秒 → {a.out}")
    if s.duration:
        print(f"即時速度倍數：{s.duration / max(elapsed, 1e-9):.1f}x")
    cache.close()
    return 0


def cmd_export(a) -> int:
    st = Settings.load()
    cache = Cache(a.cache or (data_dir() / "cache.db"))
    orch = Orchestrator(cache, st, None, None)   # 只讀快取
    s = orch.open(a.video)
    cues = [(l.start, l.end, l.text if a.lang == SRC else orch.text_of(l.id, a.lang))
            for l in s.lines]
    if a.lang != SRC and a.lang not in s.trans:
        s.trans[a.lang] = cache.translations(s.vid, a.lang)
        cues = [(l.start, l.end, orch.text_of(l.id, a.lang)) for l in s.lines]
    out = a.out or str(Path(a.video).with_suffix(f".{a.lang}.{a.format}"))
    write(out, a.format, cues)
    print(out)
    cache.close()
    return 0


def cmd_search(a) -> int:
    cache = Cache(a.cache or (data_dir() / "cache.db"))
    for vid, path, lid, start, text in cache.search(a.query):
        print(f"{Path(path).name}\t{fmt_time(start)}\t{text}")
    cache.close()
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="polysub-cli", description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--cache", help="快取資料庫路徑（預設 data\\cache.db）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("transcribe")
    t.add_argument("video")
    t.add_argument("--out", default="transcript.json")
    t.add_argument("--langs", default="", help="翻譯語言（逗號分隔，第一個為主字幕）")
    t.add_argument("--src-lang")
    t.add_argument("--duration", type=float)
    t.add_argument("--start-procs", action="store_true")
    t.add_argument("--fake", action="store_true", help="模擬引擎（測試用）")
    e = sub.add_parser("export")
    e.add_argument("video")
    e.add_argument("--lang", default="zh-Hant")
    e.add_argument("--format", default="srt", choices=["srt", "ass", "vtt"])
    e.add_argument("--out")
    s = sub.add_parser("search")
    s.add_argument("query")
    a = ap.parse_args(argv)
    return {"transcribe": cmd_transcribe, "export": cmd_export, "search": cmd_search}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
