"""無頭模擬播放（Phase 2 完成條件）。

以虛擬時鐘 1 倍速播放，所有工作嚴格序列化（同一時間一個 GPU 工作），在指定位置觸發快轉，
輸出領先量曲線與 01 §3 非功能需求的檢查結果。引擎耗時用 app/engines/fake.py 的假設值，
真正的數字要等 Phase 0 實測後用 --asr-rtf / --mt-per-line 代入重跑。

    python -m app.sim --duration 2700 --seek-at 600 --seek-to 2100 --langs zh-Hant,en,ko
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from .config import SRC, Settings
from .core.cache import Cache
from .core.export import write
from .core.orchestrator import INF, Orchestrator
from .core.util import BufferPolicy, fmt_time
from .engines.fake import CostMeter, FakeAsr, FakeMt


def make_dummy_video(folder: Path, name: str = "testsrc_45min.mkv") -> Path:
    """中性的測試「影片」：只用來產生 video_id（模擬引擎不讀內容）。"""
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    if not p.exists():
        p.write_bytes(os.urandom(3 << 20))
    return p


def simulate(duration=2700.0, seek_at=600.0, seek_to=2100.0, langs=("zh-Hant", "en", "ko"),
             asr_rtf=60.0, mt_per_line=0.07, mt_overhead=0.35, mt_error=0.05, step=0.1,
             workdir: Path | None = None, wait=True, quiet=False) -> dict:
    workdir = workdir or Path(tempfile.mkdtemp(prefix="polysub_sim_"))
    video = make_dummy_video(workdir / "samples" / "_ui_test")
    cache = Cache(workdir / "cache.db")
    st = Settings(default_main=langs[0], default_sub=SRC, wait_when_behind=wait)
    # 每次引擎呼叫完立刻推進虛擬時鐘：快轉可以發生在一個工作的兩次 GPU 呼叫之間
    asr = CostMeter(FakeAsr(duration, rtf=asr_rtf), on_cost=lambda c: advance(c))
    mt = CostMeter(FakeMt(per_line=mt_per_line, overhead=mt_overhead, error_rate=mt_error),
                   on_cost=lambda c: advance(c))
    orch = Orchestrator(cache, st, asr, mt)
    orch.open(str(video), duration)
    for lg in langs[1:]:
        orch.add_language(lg, "hidden")

    policy = BufferPolicy(wait=wait, resume_at=st.resume_lead_s)
    wall, ph = 0.0, 0.0
    state = {"seeked": seek_at is None, "seek_wall": None, "seek_sub_wall": None,
             "first_sub_wall": None, "lead_at_120": None, "stall_s": 0.0, "stalls": 0,
             "end_wall": None, "track_at_end": None, "was_waiting": False}
    curve: list[tuple[float, float, float]] = []
    next_sample = 0.0
    main = langs[0]

    def advance(dt: float):
        nonlocal wall, ph, next_sample
        n = max(1, int(round(dt / step)))
        h = dt / n
        for _ in range(n):
            wall += h
            if ph >= duration:
                continue
            lead = orch.lead(main)
            waiting = policy.update(lead, at_end=ph >= duration - 0.5)
            if waiting:
                state["stall_s"] += h
                if not state["was_waiting"]:
                    state["stalls"] += 1
            state["was_waiting"] = waiting
            if not waiting:
                ph = min(duration, ph + h)
                orch.set_playhead(ph)
            m, _, _ = orch.display(ph)
            if m and state["first_sub_wall"] is None:
                state["first_sub_wall"] = wall
            if state["seek_wall"] is not None and state["seek_sub_wall"] is None and m:
                state["seek_sub_wall"] = wall
            if state["lead_at_120"] is None and wall >= 120:
                state["lead_at_120"] = lead
            if wall >= next_sample:
                curve.append((round(wall, 1), round(ph, 1),
                              round(min(lead, duration - ph), 1) if lead != INF else
                              round(duration - ph, 1)))
                next_sample += 10.0
            if not state["seeked"] and ph >= seek_at:
                state["seeked"] = True
                ph = seek_to
                orch.seek(ph)
                state["seek_wall"] = wall
            if ph >= duration and state["end_wall"] is None:
                state["end_wall"] = wall
                state["track_at_end"] = {t["lang"]: round(t["progress"], 4)
                                         for t in orch.track_status()}

    limit = duration * 3
    while wall < limit:
        job = orch.next_job()
        if job is None:
            if ph >= duration:
                break
            advance(0.5)
            continue
        try:
            res = orch.execute(job)
        except Exception as e:  # noqa: BLE001
            orch.fail(job, e)
        else:
            orch.complete(job, res)
        finally:
            orch.scheduler.done(job)

    s = orch.active
    backfill = s.asr.total(seek_at, seek_to) / max(1e-9, seek_to - seek_at) if seek_at else 1.0
    final = {t["lang"]: round(t["progress"], 4) for t in orch.track_status()}
    srt = write(workdir / f"export.{main}.srt", "srt",
                [(l.start, l.end, orch.text_of(l.id, main)) for l in s.lines])
    result = {
        "duration": duration, "langs": list(langs), "asr_rtf": asr_rtf,
        "mt_per_line": mt_per_line, "mt_overhead": mt_overhead,
        "first_sub_s": state["first_sub_wall"],
        "lead_at_120s": state["lead_at_120"],
        "seek_latency_s": (state["seek_sub_wall"] - state["seek_wall"])
        if state["seek_sub_wall"] is not None and state["seek_wall"] is not None else None,
        "stalls": state["stalls"], "stall_s": round(state["stall_s"], 1),
        "playback_end_wall_s": state["end_wall"],
        "tracks_at_playback_end": state["track_at_end"],
        "tracks_final": final, "backfill_ratio": round(backfill, 4),
        "lines": len(s.lines), "stats": orch.stats, "asr_calls": asr.engine.calls,
        "mt_calls": mt.engine.calls, "srt": str(srt), "workdir": str(workdir),
    }
    checks = {
        "首句字幕 ≤ 5 秒": (result["first_sub_s"] or 1e9) <= 5.0,
        "播放 2 分鐘後領先 ≥ 60 秒": (result["lead_at_120s"] or 0) >= 60.0,
        "快轉後 5 秒內出現字幕": seek_at is None or (result["seek_latency_s"] or 1e9) <= 5.0,
        "3 條翻譯軌在播完前完成": all(v >= 0.99 for k, v in (state["track_at_end"] or {}).items()
                                 if k != SRC),
        "跳過的區段已回填": backfill >= 0.99,
    }
    result["checks"] = checks
    with open(workdir / "lead_curve.csv", "w", encoding="utf-8") as f:
        f.write("wall_s,playhead_s,lead_s\n")
        for row in curve:
            f.write(",".join(map(str, row)) + "\n")
    result["curve_csv"] = str(workdir / "lead_curve.csv")
    cache.close()
    if not quiet:
        print(json.dumps({k: v for k, v in result.items() if k != "checks"},
                         ensure_ascii=False, indent=2))
        for k, ok in checks.items():
            print(("PASS " if ok else "FAIL ") + k)
        print("領先量曲線（每 60 秒）：")
        for w, p, l in curve[::6]:
            print(f"  wall {fmt_time(w)}  play {fmt_time(p)}  lead {l:7.1f}s")
    return result


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--duration", type=float, default=2700)
    ap.add_argument("--seek-at", type=float, default=600)
    ap.add_argument("--seek-to", type=float, default=2100)
    ap.add_argument("--langs", default="zh-Hant,en,ko")
    ap.add_argument("--asr-rtf", type=float, default=60.0, help="辨識即時速度倍數（假設值）")
    ap.add_argument("--mt-per-line", type=float, default=0.07, help="每行翻譯秒數（假設值）")
    ap.add_argument("--mt-overhead", type=float, default=0.35, help="每次翻譯請求固定秒數")
    ap.add_argument("--mt-error", type=float, default=0.05, help="批次漏行機率")
    ap.add_argument("--no-wait", action="store_true", help="字幕跟不上時不暫停")
    ap.add_argument("--workdir", type=Path)
    a = ap.parse_args(argv)
    r = simulate(a.duration, a.seek_at if a.seek_at >= 0 else None, a.seek_to,
                 tuple(a.langs.split(",")), a.asr_rtf, a.mt_per_line, a.mt_overhead, a.mt_error,
                 workdir=a.workdir, wait=not a.no_wait)
    return 0 if all(r["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
