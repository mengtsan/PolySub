from __future__ import annotations


def fmt_time(t: float | None, force_hours: bool = False) -> str:
    if t is None or t != t or t < 0:
        t = 0.0
    t = int(t)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    if h or force_hours:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class BufferPolicy:
    """F3.2：主字幕領先 < pause_below 秒就暫停等待；領先 ≥ resume_at 秒才續播（遲滯）。"""

    def __init__(self, wait: bool = True, pause_below: float = 1.0, resume_at: float = 5.0):
        self.wait = wait
        self.pause_below = pause_below
        self.resume_at = resume_at
        self.waiting = False

    def update(self, lead: float, at_end: bool = False) -> bool:
        if not self.wait or at_end:
            self.waiting = False
        elif self.waiting:
            if lead >= self.resume_at:
                self.waiting = False
        elif lead < self.pause_below:
            self.waiting = True
        return self.waiting
