"""Phase 0-3：Hy-MT2 批次翻譯 20 行的行數對齊成功率與耗時；比較 temperature 0.2 / 0.7。

先啟動 mt-server（llama-server -m Hy-MT2-7B-Q4_K_M.gguf --port 47802 ...），再執行：
    python tests\\phase0\\bench_mt.py --batches 50 --temps 0.2,0.7 --lang zh-Hant
只用標準函式庫，可以在 UI 的 venv 執行。素材是內建的中性日文句子（重排組合）。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.core.translator import build_prompt, max_tokens_for, parse_output  # noqa: E402
from app.engines.fake import FILLERS, PHRASES_JA  # noqa: E402
from app.engines.mt_client import MtClient  # noqa: E402

EXTRA = ["駅の前で待っています。", "明日は雨が降るそうです。", "この料理はとてもおいしいです。",
         "えっと、どこだったかな。", "地図を見せてもらえますか？", "すみません、もう一度お願いします。"]


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches", type=int, default=50)
    ap.add_argument("--size", type=int, default=20)
    ap.add_argument("--temps", default="0.2,0.7")
    ap.add_argument("--lang", default="zh-Hant")
    ap.add_argument("--model", default="hy-mt2-7b")
    a = ap.parse_args()
    pool = PHRASES_JA + EXTRA + FILLERS
    rng = random.Random(1)
    out = {}
    for temp in [float(x) for x in a.temps.split(",")]:
        cli = MtClient(model=a.model, temperature=temp)
        ok, times, samples = 0, [], []
        for b in range(a.batches):
            lines = [rng.choice(pool) for _ in range(a.size)]
            prompt = build_prompt(lines, a.lang)
            t = time.perf_counter()
            text = cli.complete(prompt, max_tokens_for(lines))
            times.append(time.perf_counter() - t)
            parsed = parse_output(text, len(lines))
            ok += parsed is not None
            if b < 2:
                samples.append({"in": lines[:5], "out": (parsed or text.splitlines())[:5]})
        out[temp] = {"align_rate": ok / a.batches, "avg_s": sum(times) / len(times),
                     "p95_s": sorted(times)[int(0.95 * (len(times) - 1))], "samples": samples}
        print(f"temperature {temp}: 對齊成功 {ok}/{a.batches} = {ok / a.batches:.1%}，"
              f"每批平均 {out[temp]['avg_s']:.2f} 秒，p95 {out[temp]['p95_s']:.2f} 秒")
    d = Path(__file__).parent / "out"
    d.mkdir(exist_ok=True)
    (d / "mt_batch.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                     encoding="utf-8")


if __name__ == "__main__":
    main()
