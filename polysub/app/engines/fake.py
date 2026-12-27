"""模擬引擎：無 GPU 時用於無頭模擬、單元測試與 UI 示範（`--fake-engines`）。

- 依固定亂數種子產生整部影片的「語音腳本」（中性的日文測試句子 + 短語氣詞）。
- 模擬 v1 的問題：未指定語言時，< 4 秒的短語氣詞會回傳空字串（06 #6）。
- 每次呼叫把「假定耗時」記在 last_cost，模擬器以虛擬時鐘前進；`realtime=True` 時真的 sleep。
- 耗時參數是假設值，實際數字要等 Phase 0 在 RTX 5090 Laptop 上實測。
"""
from __future__ import annotations

import random
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workers.common import commit_segments, merge_vad  # noqa: E402

PHRASES_JA = [
    "この橋は百年前に建てられたんです。", "ここが一番古い通りです。", "ここから少し歩きますね。",
    "川の音、聞こえますか？", "当時は木の橋だったそうです。", "春になると桜がきれいですよ。",
    "じゃあ、次はお寺に行きましょう。", "足元に気をつけてください。", "今日はいい天気ですね。",
    "このお店は朝早くから開いています。", "少し休憩しましょうか。", "あの建物を見てください。",
]
FILLERS = ["うん", "あ", "ええ", "そう"]


@dataclass
class Utt:
    start: float
    end: float
    text: str
    words: list


def make_script(duration: float, seed: int = 7) -> list[Utt]:
    rng = random.Random(seed)
    t = 1.0 + rng.random()
    out: list[Utt] = []
    n = 0
    while t < duration - 2:
        if rng.random() < 0.12:
            text = rng.choice(FILLERS)
        else:
            text = PHRASES_JA[n % len(PHRASES_JA)]
            n += 1
        per = rng.uniform(0.13, 0.2)
        chars = list(text)
        words, s = [], t
        for ch in chars:
            e = s + per
            words.append({"w": ch, "s": round(s, 3), "e": round(e, 3)})
            s = e
        end = s
        out.append(Utt(t, end, text, words))
        t = end + rng.uniform(0.3, 2.5)
        if rng.random() < 0.04:
            t += rng.uniform(5, 20)          # 偶爾有長段靜音
    return out


class FakeAsr:
    model_name = "fake-transcribe2"
    display_name = "Transcribe 2（模擬）"

    def __init__(self, duration: float, seed: int = 7, rtf: float = 60.0, overhead: float = 0.15,
                 realtime: bool = False, lang: str = "ja"):
        self.duration = duration
        self.script = make_script(duration, seed)
        self.rtf = rtf
        self.overhead = overhead
        self.realtime = realtime
        self.lang = lang
        self.last_cost = 0.0
        self.calls = 0

    def transcribe(self, path, t0, t1, overlap, language, mode, voice_filter, model=None) -> dict:
        self.calls += 1
        read_end = min(t1 + overlap, self.duration)
        utts = []
        for u in self.script:
            if u.end <= t0 or u.start >= read_end:
                continue
            words = [w for w in u.words if w["s"] >= t0 - 1e-6 and w["e"] <= read_end + 1e-6]
            if words:
                utts.append((u, words))
        # 跟 asr-worker 一樣：VAD 段合併到 ≥ 4 秒、≤ 30 秒後一起辨識
        spans = merge_vad([(w[0]["s"], w[-1]["e"]) for _, w in utts])
        segs = []
        for a, b in spans:
            ws = []
            for u, w in utts:
                if a - 1e-6 <= w[0]["s"] < b:
                    if language is None and u.text in FILLERS:
                        continue        # v1 的問題：自動偵測時短語氣詞被吃掉
                    ws.extend(w)
            if ws:
                segs.append({"start": a, "end": b, "text": "".join(x["w"] for x in ws),
                             "words": ws})
        committed, until, eof = commit_segments(segs, t0, t1, read_end, self.duration)
        self.last_cost = self.overhead + (read_end - t0) / self.rtf
        if self.realtime:
            time.sleep(self.last_cost)
        return {"language": language or self.lang, "language_conf": 0.97,
                "segments": committed, "committed_until": until, "eof": eof,
                "model": model or self.model_name,
                "timings": {"decode_ms": 0, "vad_ms": 0, "asr_ms": int(self.last_cost * 1000)}}


class FakeMt:
    model_name = "fake-hy-mt2-7b"
    display_name = "Hy-MT2-7B（模擬）"
    TAGS = {"繁體中文": "繁", "英語": "EN", "韓語": "KO"}

    def __init__(self, seed: int = 11, error_rate: float = 0.05, per_line: float = 0.07,
                 overhead: float = 0.35, realtime: bool = False):
        self.rng = random.Random(seed)
        self.error_rate = error_rate
        self.per_line = per_line
        self.overhead = overhead
        self.realtime = realtime
        self.last_cost = 0.0
        self.calls = 0

    def complete(self, prompt: str, max_tokens: int) -> str:
        self.calls += 1
        m = re.search(r"翻譯成(.+?)。", prompt)
        tag = self.TAGS.get(m.group(1) if m else "", "T")
        rows = [(int(a), b) for a, b in re.findall(r"^\[(\d+)\] (.*)$", prompt, re.M)]
        cost = self.overhead + self.per_line * len(rows)
        self.last_cost = cost
        if self.realtime:
            time.sleep(cost)
        out = [f"[{i}] 〔{tag}〕{t}" for i, t in rows]
        if len(out) > 1 and self.rng.random() < self.error_rate:
            del out[self.rng.randrange(len(out))]      # 模擬漏一行，觸發拆半重試
        return "\n".join(out)


class CostMeter:
    """包住引擎，累計每個工作的假定耗時（模擬器用）。"""

    def __init__(self, engine, on_cost=None):
        self.engine = engine
        self.acc = 0.0
        self.on_cost = on_cost          # 每次呼叫完立刻回報耗時（模擬器用來推進虛擬時鐘）

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def transcribe(self, *a, **k):
        r = self.engine.transcribe(*a, **k)
        self._add(self.engine.last_cost)
        return r

    def complete(self, *a, **k):
        try:
            return self.engine.complete(*a, **k)
        finally:
            self._add(self.engine.last_cost)

    def _add(self, c: float):
        self.acc += c
        if self.on_cost:
            self.on_cost(c)

    def take(self) -> float:
        c, self.acc = self.acc, 0.0
        return c
