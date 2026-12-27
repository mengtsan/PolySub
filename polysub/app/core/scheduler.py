"""優先佇列 + 全域 GPU 鎖（03 §3）。

- 任何時刻只有一個 GPU 請求在執行：所有 GPU 工作都必須在 `gpu_lock` 內呼叫。
- 佇列由 Orchestrator 每次重新規劃後整批替換（`set_pending`），快轉時自然「取消舊播放點附近的
  P0/P1、以新播放點重新產生 P0」；正在執行中的工作不受影響。
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field

P0, P1, P2, P3, P4 = range(5)
PRIORITY_NAMES = {P0: "P0", P1: "P1", P2: "P2", P3: "P3", P4: "P4"}

_seq = itertools.count()


@dataclass
class Job:
    kind: str                       # "asr" | "mt"
    video_id: str
    priority: int
    t: float                        # 影片時間（同等級內越早越先）
    t0: float = 0.0                 # asr
    t1: float = 0.0
    overlap: float = 0.0
    rerun: bool = False
    lang: str = ""                  # mt
    line_ids: tuple = ()
    seq: int = field(default_factory=lambda: next(_seq))

    @property
    def key(self) -> tuple:
        if self.kind == "asr":
            return ("asr", self.video_id, round(self.t0, 2), self.rerun)
        return ("mt", self.video_id, self.lang, self.line_ids)

    def sort_key(self):
        return (self.priority, self.t, self.seq)

    def describe(self) -> str:
        from .util import fmt_time
        if self.kind == "asr":
            what = "重跑辨識" if self.rerun else "辨識"
            return f"{what} {fmt_time(self.t0)}–{fmt_time(self.t1)}"
        return f"翻譯 {self.lang} {len(self.line_ids)} 行 @ {fmt_time(self.t)}"


class Scheduler:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending: list[Job] = []
        self.running: Job | None = None
        self.gpu_lock = threading.Lock()

    def set_pending(self, jobs: list[Job]) -> None:
        with self._lock:
            run_key = self.running.key if self.running else None
            seen, out = set(), []
            for j in sorted(jobs, key=Job.sort_key):
                if j.key in seen or j.key == run_key:
                    continue
                seen.add(j.key)
                out.append(j)
            self._pending = out

    def submit(self, job: Job) -> None:
        with self._lock:
            for i, j in enumerate(self._pending):
                if j.key == job.key:
                    if job.sort_key() < j.sort_key():
                        self._pending[i] = job
                    break
            else:
                self._pending.append(job)
            self._pending.sort(key=Job.sort_key)

    def cancel(self, pred) -> int:
        with self._lock:
            n = len(self._pending)
            self._pending = [j for j in self._pending if not pred(j)]
            return n - len(self._pending)

    def pop(self) -> Job | None:
        with self._lock:
            if not self._pending:
                return None
            job = self._pending.pop(0)
            self.running = job
            return job

    def done(self, job: Job) -> None:
        with self._lock:
            if self.running is job:
                self.running = None

    def pending(self) -> list[Job]:
        with self._lock:
            return list(self._pending)
