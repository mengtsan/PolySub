"""asr-worker 與 UI 行程共用的純函式（只用標準函式庫，兩個 venv 都能 import）。"""
from __future__ import annotations


def merge_vad(spans: list[tuple[float, float]], merge_to: float = 4.0,
              max_seg: float = 30.0, max_gap: float = 1.5) -> list[tuple[float, float]]:
    """把相鄰的 VAD 段合併到 ≥ merge_to 秒、≤ max_seg 秒（03 §4.1-3；06 #6）。
    短段（例如「うん」）會黏到鄰近段落，而不是單獨送去偵測語言。"""
    out: list[list[float]] = []
    for a, b in sorted(spans):
        if out:
            pa, pb = out[-1]
            short = (pb - pa) < merge_to or (b - a) < merge_to
            if short and (b - pa) <= max_seg and (a - pb) <= max_gap:
                out[-1][1] = max(pb, b)
                continue
        out.append([a, b])
    # 尾端仍然太短：往前併
    if len(out) >= 2 and out[-1][1] - out[-1][0] < merge_to and \
            out[-1][1] - out[-2][0] <= max_seg and out[-1][0] - out[-2][1] <= max_gap:
        out[-2][1] = out[-1][1]
        out.pop()
    # 太長：切開
    res: list[tuple[float, float]] = []
    for a, b in out:
        while b - a > max_seg:
            res.append((a, a + max_seg))
            a += max_seg
        res.append((a, b))
    return res


def commit_segments(segments: list[dict], t0: float, t1: float, read_end: float,
                    duration: float | None = None) -> tuple[list[dict], float, bool]:
    """時間窗提交規則（03 §4.1-6）：只提交開始時間 < t1 的段落；
    下一個時間窗從最後一個提交段落的結束時間（至少 t1）開始。回傳 (committed, committed_until, eof)。"""
    committed = [s for s in segments if s["start"] < t1]
    until = t1
    for s in committed:
        until = max(until, s["end"])
    until = min(until, read_end)
    eof = duration is not None and read_end >= duration - 0.05
    if eof:
        committed = list(segments)
        until = max(until, read_end)
    return committed, until, eof
