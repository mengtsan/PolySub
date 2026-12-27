"""Orchestrator：每部影片一個 Session；規劃工作、執行（在 GPU 鎖內）、收結果、提供顯示資料。

設計重點
- 每完成一個工作、或播放點跳動時重新規劃（plan），整批替換佇列：快轉時舊播放點附近的
  P0/P1 自然被取消，新播放點的 P0 立刻排第一；執行中的請求不中斷。
- 時間窗提交規則（03 §4.1-6）由 asr-worker 計算 committed_until，這裡只信任它。
- 執行緒：`Runner` 在背景執行緒跑「規劃 → 取工作 → 執行 → 完成」。所有狀態變更都在 self._lock 內，
  GPU 呼叫本身在 scheduler.gpu_lock 內，且不持有 self._lock（UI 查詢不會被 GPU 卡住）。
"""
from __future__ import annotations

import bisect
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from ..config import MAX_CONSECUTIVE_FAILURES, SRC, Settings
from .cache import Cache, video_id
from .coverage import IntervalSet
from .lang_lock import LangLock
from .line_builder import Line, build_lines, is_speech_text
from .scheduler import P0, P1, P2, P3, P4, Job, Scheduler
from .translator import BatchItem, translate_batch

log = logging.getLogger("polysub.orch")

P0_AHEAD = 60.0
P1_LEAD = 600.0
MIN_WINDOW = 5.0
URGENT_LEAD = 10.0     # 主字幕領先 < 10 秒（剛開始播放或剛快轉）：用小時間窗、小批次先求快
URGENT_WINDOW = 10.0
URGENT_BATCH = 6
URGENT_OVERLAP = 2.0
INF = float("inf")


class AsrEngine(Protocol):
    model_name: str

    def transcribe(self, path: str, t0: float, t1: float, overlap: float, language: str | None,
                   mode: str, voice_filter: bool, model: str | None = None) -> dict: ...


class MtEngine(Protocol):
    model_name: str

    def complete(self, prompt: str, max_tokens: int) -> str: ...


@dataclass
class Session:
    vid: str
    path: str
    duration: float | None = None
    background: bool = False
    lines: list[Line] = field(default_factory=list)
    starts: list[float] = field(default_factory=list)
    by_id: dict[int, Line] = field(default_factory=dict)
    trans: dict[str, dict[int, tuple[str, str]]] = field(default_factory=dict)
    asr: IntervalSet = field(default_factory=IntervalSet)
    rerun: IntervalSet = field(default_factory=lambda: IntervalSet(join=0.0))
    lang: LangLock = field(default_factory=LangLock)
    tracks: dict[str, str] = field(default_factory=dict)     # lang -> main/sub/hidden
    windows: list[tuple[float, float, str | None, int]] = field(default_factory=list)
    version: int = 0
    _mt_cov: dict = field(default_factory=dict)

    @property
    def end(self) -> float:
        return self.duration if self.duration else INF

    @property
    def series(self) -> str:
        return "series:" + Path(self.path).parent.name

    def role_lang(self, role: str) -> str | None:
        for l, r in self.tracks.items():
            if r == role:
                return l
        return None

    def reindex(self):
        self.lines.sort(key=lambda l: l.start)
        self.starts = [l.start for l in self.lines]
        self.by_id = {l.id: l for l in self.lines}
        self.version += 1
        self._mt_cov.clear()

    def touch(self):
        self.version += 1
        self._mt_cov.clear()

    def line_at(self, t: float) -> Line | None:
        i = bisect.bisect_right(self.starts, t) - 1
        if i >= 0 and self.lines[i].start <= t < self.lines[i].end:
            return self.lines[i]
        return None

    def index_at(self, t: float) -> int:
        """t 之前（含）最後一行的索引；沒有則 -1。"""
        return bisect.bisect_right(self.starts, t) - 1

    def mt_coverage(self, lang: str) -> IntervalSet:
        """已翻譯範圍 = 已辨識範圍 − 尚未翻譯的行。"""
        if lang == SRC:
            return self.asr
        cov = self._mt_cov.get(lang)
        if cov is None:
            done = self.trans.get(lang, {})
            cov = self.asr.minus([(ln.start, ln.end) for ln in self.lines if ln.id not in done])
            self._mt_cov[lang] = cov
        return cov

    def progress(self, lang: str) -> float:
        if not self.duration:
            return 0.0
        return min(1.0, self.mt_coverage(lang).total(0, self.duration) / self.duration)


class Orchestrator:
    def __init__(self, cache: Cache, settings: Settings, asr: AsrEngine, mt: MtEngine,
                 restart_hook: Callable[[str], None] | None = None):
        self.cache = cache
        self.settings = settings
        self.asr_engine = asr
        self.mt_engine = mt
        self.restart_hook = restart_hook
        self.scheduler = Scheduler()
        self._lock = threading.RLock()
        self.active: Session | None = None
        self.background: dict[str, Session] = {}
        self.playhead = 0.0
        self.listeners: list[Callable[[str, str], None]] = []   # (video_id, what)
        self._attempts: dict[tuple, int] = {}
        self._consecutive = {"asr": 0, "mt": 0}
        self.stats = {"asr_jobs": 0, "mt_jobs": 0, "mt_calls": 0, "failed_lines": 0}
        self.last_error: str = ""
        self._preempt = threading.Event()     # 快轉後：執行中的工作在下一次 GPU 呼叫前停下

    # ------------------------------------------------------------------ 開啟
    def _load_session(self, path: str, duration: float | None, background: bool) -> Session:
        vid = video_id(path)
        self.cache.upsert_video(vid, str(path), duration)
        info = self.cache.get_video(vid) or {}
        s = Session(vid=vid, path=str(path), duration=duration or info.get("duration"),
                    background=background)
        for lid, a, b, text in self.cache.lines(vid):
            s.lines.append(Line(a, b, text, id=lid))
        s.reindex()
        for a, b in self.cache.coverage(vid, "asr"):
            s.asr.add(a, b)
        if self.settings.src_lang:
            s.lang.set_manual(self.settings.src_lang)
        elif info.get("src_lang_locked") and info.get("src_lang"):
            s.lang.locked = info["src_lang"]
        tracks = self.cache.tracks(vid)
        if not tracks:
            tracks = {self.settings.default_main: "main"}
            if self.settings.default_sub:
                tracks[self.settings.default_sub] = "sub"
            for l, r in tracks.items():
                self.cache.set_track(vid, l, r)
        s.tracks = tracks
        for lang in tracks:
            if lang != SRC:
                s.trans[lang] = self.cache.translations(vid, lang)
        return s

    def open(self, path: str, duration: float | None = None) -> Session:
        with self._lock:
            self.flush_coverage()
            s = self.background.pop(video_id(path), None) if self.background else None
            if s is None:
                s = self._load_session(path, duration, background=False)
            s.background = False
            if duration:
                s.duration = duration
            self.active = s
            self.playhead = 0.0
        self._emit(s.vid, "opened")
        return s

    def add_background(self, path: str, duration: float | None = None) -> Session:
        with self._lock:
            vid = video_id(path)
            if self.active and self.active.vid == vid:
                return self.active
            if vid not in self.background:
                self.background[vid] = self._load_session(path, duration, background=True)
            return self.background[vid]

    def close(self):
        with self._lock:
            self.flush_coverage()
            self.active = None

    def set_duration(self, duration: float):
        with self._lock:
            if self.active and duration and duration > 0:
                self.active.duration = duration
                self.cache.set_duration(self.active.vid, duration)
                self.active.touch()

    # ------------------------------------------------------------------ 播放點
    def set_playhead(self, t: float):
        self.playhead = max(0.0, t)

    def seek(self, t: float):
        """快轉：更新播放點；下一次規劃時 P0 會以新播放點產生。"""
        with self._lock:
            self.playhead = max(0.0, t)
            self.scheduler.cancel(lambda j: j.priority <= P1)
            run = self.scheduler.running
            if run and run.priority > P0:
                self._preempt.set()
        self._emit(self.active.vid if self.active else "", "seek")

    # ------------------------------------------------------------------ 字幕軌
    def set_role(self, lang: str, role: str):
        """role: main / sub / hidden / off(移除)。主、副各只能一條。"""
        with self._lock:
            s = self.active
            if not s:
                return
            if role in ("main", "sub"):
                for l, r in list(s.tracks.items()):
                    if r == role and l != lang:
                        s.tracks[l] = "hidden"
                        self.cache.set_track(s.vid, l, "hidden")
            if role == "off":
                if s.tracks.get(lang) in ("main",):
                    return
                s.tracks.pop(lang, None)
                self.cache.remove_track(s.vid, lang)
            else:
                s.tracks[lang] = role
                self.cache.set_track(s.vid, lang, role)
                if lang != SRC and lang not in s.trans:
                    s.trans[lang] = self.cache.translations(s.vid, lang)
            s.touch()
        self._emit(s.vid, "tracks")

    def add_language(self, lang: str, role: str = "hidden"):
        self.set_role(lang, role)

    def set_source_language(self, lang: str | None):
        """使用者手動指定來源語言：直接鎖定並重跑播放點附近的區段。"""
        with self._lock:
            s = self.active
            if not s:
                return
            if lang is None:
                s.lang = LangLock()
                self.cache.set_src_lang(s.vid, None, False)
                return
            s.lang.set_manual(lang)
            self.cache.set_src_lang(s.vid, lang, True)
            lo, hi = max(0.0, self.playhead - 30), self.playhead + 90
            for a, b in s.asr.intervals():
                x, y = max(a, lo), min(b, hi)
                if y > x:
                    s.rerun.add(x, y)
        self._emit(s.vid, "lang")

    # ------------------------------------------------------------------ 規劃
    def lead(self, lang: str | None = None, t: float | None = None) -> float:
        with self._lock:
            s = self.active
            if not s:
                return 0.0
            t = self.playhead if t is None else t
            lang = lang or s.role_lang("main") or SRC
            until = s.mt_coverage(lang).covered_until(t, tol=0.3)
            if s.duration and until >= s.duration - 0.5:
                return INF
            return until - t

    def _asr_window(self, s: Session, gap: tuple[float, float],
                    win: float | None = None) -> tuple[float, float, float]:
        win = win or self.settings.asr_window_s
        t0 = gap[0]
        t1 = min(t0 + win, gap[1])
        if gap[1] - t1 < MIN_WINDOW:      # 避免剩下很小的尾巴
            t1 = gap[1]
        bounded = t1 >= gap[1] - 1e-6
        overlap = 0.0 if bounded else self.settings.asr_overlap_s
        if s.duration:
            t1 = min(t1, s.duration)
        return t0, t1, overlap

    def _plan_session(self, s: Session, playhead: float) -> list[Job]:
        jobs: list[Job] = []
        end = s.end
        bg = s.background
        main = s.role_lang("main") or SRC
        urgent = False
        if not bg:
            until = s.mt_coverage(main).covered_until(playhead, tol=0.3)
            urgent = until - playhead < URGENT_LEAD and until < end - 0.5

        # --- 辨識：往前 ---
        g = s.asr.first_gap(playhead, end) if playhead < end else None
        if g:
            small = urgent and g[0] <= playhead + 1.0
            t0, t1, ov = self._asr_window(s, g, URGENT_WINDOW if small else None)
            if small and ov:
                ov = min(ov, URGENT_OVERLAP)
            if bg:
                pr = P4
            elif t0 < playhead + P0_AHEAD:
                pr = P0
            elif t0 < playhead + P1_LEAD:
                pr = P1
            else:
                pr = P3
            jobs.append(Job("asr", s.vid, pr, t0, t0=t0, t1=t1, overlap=ov))
        # --- 辨識：回填快轉跳過的區段 ---
        g = s.asr.first_gap(0.0, min(playhead, end))
        if g:
            t0, t1, ov = self._asr_window(s, g)
            jobs.append(Job("asr", s.vid, P4 if bg else P3, t0, t0=t0, t1=t1, overlap=ov))
        # --- 語言鎖定後重跑 ---
        if len(s.rerun):
            a, b = s.rerun.intervals()[0]
            b = min(b, a + self.settings.asr_window_s)
            jobs.append(Job("asr", s.vid, P4 if bg else P3, a, t0=a, t1=b, overlap=0.0,
                            rerun=True))

        # --- 翻譯 ---
        active_langs = [l for l, r in s.tracks.items() if l != SRC]
        active_langs = active_langs[: max(1, self.settings.max_active_tracks)]
        for lang in active_langs:
            role = s.tracks[lang]
            if bg and role != "main":
                continue
            if role == "hidden" and not self.settings.background_other_langs:
                continue
            done = s.trans.setdefault(lang, {})
            n = URGENT_BATCH if (urgent and role == "main") else self.settings.mt_batch
            fwd, back = self._mt_batches(s, lang, done, playhead, n)
            if fwd:
                t = s.by_id[fwd[0]].start
                if bg:
                    pr = P4
                elif role == "main":
                    pr = P0 if t < playhead + P0_AHEAD else (P1 if t < playhead + P1_LEAD else P3)
                else:
                    pr = P2
                jobs.append(Job("mt", s.vid, pr, t, lang=lang, line_ids=tuple(fwd)))
            if back:
                t = s.by_id[back[0]].start
                jobs.append(Job("mt", s.vid, P4 if bg else P3, t, lang=lang,
                                line_ids=tuple(back)))
        return jobs

    def _mt_batches(self, s: Session, lang: str, done: dict, playhead: float, n: int):
        n = max(1, int(n))
        fwd: list[int] = []
        back: list[int] = []
        i0 = max(0, s.index_at(playhead))
        for ln in s.lines[i0:]:
            if ln.end > playhead and ln.id not in done:
                fwd.append(ln.id)
                if len(fwd) >= n:
                    break
        for ln in s.lines[:i0 + 1]:
            if ln.end <= playhead and ln.id not in done:
                back.append(ln.id)
                if len(back) >= n:
                    break
        return fwd, back

    def plan(self) -> list[Job]:
        with self._lock:
            jobs: list[Job] = []
            if self.active:
                jobs += self._plan_session(self.active, self.playhead)
            for s in self.background.values():
                jobs += self._plan_session(s, 0.0)
            return jobs

    def next_job(self) -> Job | None:
        self.scheduler.set_pending(self.plan())
        return self.scheduler.pop()

    def _session(self, vid: str) -> Session | None:
        if self.active and self.active.vid == vid:
            return self.active
        return self.background.get(vid)

    # ------------------------------------------------------------------ 執行
    def execute(self, job: Job):
        """在 GPU 鎖內呼叫（Runner 或模擬器負責）。不持有 self._lock。"""
        with self._lock:
            s = self._session(job.video_id)
            if s is None:
                return None
            path = s.path
            language = s.lang.request_language
            model = None
            if s.lang.use_fallback_asr and self.settings.asr_fallback:
                model = "qwen3-asr-1.7b"
            if job.kind == "mt":
                items = [BatchItem(i, s.by_id[i].text) for i in job.line_ids if i in s.by_id]
                done = s.trans.get(job.lang, {})
                first = s.by_id[job.line_ids[0]] if job.line_ids[0] in s.by_id else None
                ctx = []
                if first:
                    k = s.index_at(first.start - 1e-6)
                    while k >= 0 and len(ctx) < self.settings.mt_context:
                        ln = s.lines[k]
                        tr = done.get(ln.id)
                        if tr and tr[1] in ("ok", "manual"):
                            ctx.insert(0, (ln.text, tr[0]))
                        k -= 1
                gl = [(a, d) for a, _, d in self.cache.glossary(s.series, job.lang)]
                gl += [(a, d) for a, _, d in self.cache.glossary(s.vid, job.lang)]
        if job.kind == "asr":
            return self.asr_engine.transcribe(
                path, job.t0, job.t1, job.overlap, language, self.settings.transcript_mode,
                self.settings.voice_filter, model)

        def count(_n):
            self.stats["mt_calls"] += 1
        self._preempt.clear()
        return translate_batch(self.mt_engine, items, job.lang, gl, ctx,
                               self.settings.taiwan_terms, on_call=count,
                               should_stop=self._preempt.is_set)

    # ------------------------------------------------------------------ 完成
    def complete(self, job: Job, result) -> None:
        if result is not None:
            with self._lock:
                s = self._session(job.video_id)
                if s is not None:
                    if job.kind == "asr":
                        self._complete_asr(s, job, result)
                        self.stats["asr_jobs"] += 1
                    else:
                        self._complete_mt(s, job, result)
                        self.stats["mt_jobs"] += 1
        # 結果真的寫進去之後才歸零失敗計數（寫入失敗時要能累計到上限、跳過這段）
        self._consecutive[job.kind] = 0
        self._attempts.pop(job.key, None)
        if result is not None:
            self._emit(job.video_id, job.kind)

    def _complete_asr(self, s: Session, job: Job, r: dict) -> None:
        segs = [seg for seg in r.get("segments", []) if is_speech_text(seg.get("text", ""))]
        committed = float(r.get("committed_until") or job.t1)
        committed = max(committed, job.t0 + 0.01)
        if r.get("eof"):
            s.duration = s.duration or committed
            if s.duration:
                self.cache.set_duration(s.vid, s.duration)
        model = r.get("model") or getattr(self.asr_engine, "model_name", "asr")

        if job.rerun:
            removed = set(self.cache.delete_range(s.vid, job.t0, job.t1))
            s.lines = [l for l in s.lines if l.id not in removed]
            for d in s.trans.values():
                for i in removed:
                    d.pop(i, None)
            s.rerun.remove(job.t0, job.t1)
            s.reindex()
        else:
            # 語言鎖定前的時間窗：記錄偵測結果，鎖定後語言不同（或整窗沒字）的要重跑
            if not s.lang.locked:
                s.windows.append((job.t0, committed, r.get("language"), len(segs)))
                if s.lang.observe(r.get("language"), float(r.get("language_conf") or 0), segs):
                    self.cache.set_src_lang(s.vid, s.lang.locked, True)
                    # 鎖定前已辨識的段落：全部用鎖定的語言重跑一次（成本很低）
                    for a, b, lg, n in s.windows:
                        s.rerun.add(a, b)
                    s.windows.clear()

        new_lines = build_lines(segs)
        # 和既有的行重疊（例如快轉時從句子中間開始）就丟掉新的
        kept = []
        for ln in new_lines:
            mid = (ln.start + ln.end) / 2
            if ln.start < job.t0 - 0.05 or s.line_at(mid) is not None:
                continue
            kept.append(ln)
        if kept:
            self.cache.add_segments(s.vid, segs, model, self.settings.transcript_mode)
            ids = self.cache.add_lines(s.vid, kept, model)
            for ln, i in zip(kept, ids):
                ln.id = i
                s.lines.append(ln)
        s.asr.add(job.t0, committed)
        s.reindex()
        # 相鄰時間窗交界處：前一行的結束時間不能蓋到下一行
        fixed = []
        for a, b in zip(s.lines, s.lines[1:]):
            if a.end > b.start:
                a.end = max(b.start, a.start + 0.05)
                fixed.append((a.id, a.end))
        if fixed:
            self.cache.update_line_ends(fixed)
        self.cache.save_coverage(s.vid, "asr", s.asr.intervals())

    def _complete_mt(self, s: Session, job: Job, r: dict) -> None:
        model = getattr(self.mt_engine, "model_name", "mt")
        r = {k: v for k, v in r.items() if k in s.by_id}
        self.cache.put_translations(job.lang, r, model)
        d = s.trans.setdefault(job.lang, {})
        for k, v in r.items():
            if d.get(k, ("", ""))[1] == "manual":
                continue
            d[k] = v
            if v[1] == "failed":
                self.stats["failed_lines"] += 1
        s.touch()

    def fail(self, job: Job, exc: BaseException) -> None:
        self.last_error = f"{job.describe()}：{exc}"
        log.warning("job failed: %s", self.last_error)
        n = self._attempts.get(job.key, 0) + 1
        self._attempts[job.key] = n
        self._consecutive[job.kind] += 1
        if n >= 2:   # 已重排一次仍失敗 → 放棄這段，避免卡住整條流程
            self._attempts.pop(job.key, None)
            with self._lock:
                s = self._session(job.video_id)
                if s and job.kind == "asr":
                    if job.rerun:
                        s.rerun.remove(job.t0, job.t1)
                    else:
                        s.asr.add(job.t0, job.t1)
                    s.touch()
                elif s:
                    r = {i: (s.by_id[i].text, "failed") for i in job.line_ids if i in s.by_id}
                    self._complete_mt(s, job, r)
        if self._consecutive[job.kind] >= MAX_CONSECUTIVE_FAILURES:
            self._consecutive[job.kind] = 0
            if self.restart_hook:
                try:
                    self.restart_hook(job.kind)
                except Exception as e:  # noqa: BLE001
                    log.error("restart failed: %s", e)
        self._emit(job.video_id, "error")

    def run_one(self) -> Job | None:
        """同步執行一個工作（測試與 CLI 用）。"""
        job = self.next_job()
        if job is None:
            return None
        with self.scheduler.gpu_lock:
            try:
                res = self.execute(job)
            except Exception as e:  # noqa: BLE001
                self.fail(job, e)
            else:
                try:
                    self.complete(job, res)
                except Exception as e:  # noqa: BLE001 — 例如寫快取失敗：照失敗處理，不要無限重試同一段
                    log.exception("完成工作時出錯")
                    self.fail(job, e)
            finally:
                self.scheduler.done(job)
        return job

    # ------------------------------------------------------------------ 顯示與編輯
    def display(self, t: float) -> tuple[str, str, Line | None]:
        with self._lock:
            s = self.active
            if not s:
                return "", "", None
            ln = s.line_at(t)
            if not ln:
                return "", "", None
            main, sub = s.role_lang("main"), s.role_lang("sub")
            return self._text(s, ln, main, fallback=True), self._text(s, ln, sub, False), ln

    def _text(self, s: Session, ln: Line, lang: str | None, fallback: bool) -> str:
        if not lang:
            return ""
        if lang == SRC:
            return ln.text
        tr = s.trans.get(lang, {}).get(ln.id)
        if tr and tr[1] in ("ok", "manual"):
            return tr[0]
        if tr and tr[1] == "failed":
            return ln.text                   # 翻譯失敗：暫時顯示原文
        if fallback and not self.settings.wait_when_behind:
            return ln.text                   # F3.2 選項：不暫停，有原文先顯示原文
        return ""

    def text_of(self, line_id: int, lang: str) -> str:
        with self._lock:
            s = self.active
            if not s or line_id not in s.by_id:
                return ""
            return self._text(s, s.by_id[line_id], lang, False)

    def set_manual_translation(self, line_id: int, lang: str, text: str):
        with self._lock:
            s = self.active
            if not s:
                return
            if lang == SRC:
                self.cache.update_line_text(line_id, text)
                s.by_id[line_id].text = text
            else:
                self.cache.put_translations(lang, {line_id: (text, "manual")}, "manual")
                s.trans.setdefault(lang, {})[line_id] = (text, "manual")
            s.touch()
        self._emit(s.vid, "edit")

    def retranslate_matching(self, src_term: str, lang: str | None = None) -> int:
        """詞彙表修改後「重翻受影響的行」：刪掉含該詞的行的非人工譯文，交給排程重算。"""
        with self._lock:
            s = self.active
            if not s:
                return 0
            ids = [l.id for l in s.lines if src_term and src_term in l.text]
            langs = [lang] if lang else [l for l in s.tracks if l != SRC]
            for lg in langs:
                self.cache.delete_translations(ids, lg)
                d = s.trans.get(lg, {})
                for i in ids:
                    if d.get(i, ("", ""))[1] != "manual":
                        d.pop(i, None)
            s.touch()
        self._emit(s.vid, "tracks")
        return len(ids)

    def recompute_asr(self):
        """「用新模型重算」：清掉本片辨識結果（保留人工修正），從播放點重新開始。"""
        with self._lock:
            s = self.active
            if not s:
                return
            removed = set(self.cache.delete_range(s.vid, 0, 1e12))
            s.lines = [l for l in s.lines if l.id not in removed]
            for d in s.trans.values():
                for i in removed:
                    d.pop(i, None)
            s.asr.clear()
            s.rerun.clear()
            for l in s.lines:                 # 人工修正的行保留，其時段視為已辨識
                s.asr.add(l.start, l.end)
            s.reindex()
            self.cache.save_coverage(s.vid, "asr", s.asr.intervals())
        self._emit(s.vid, "tracks")

    def flush_coverage(self):
        """把各語言的翻譯覆蓋區間寫進快取（片庫顯示完成度用）。"""
        for s in ([self.active] if self.active else []) + list(self.background.values()):
            for lang in s.tracks:
                if lang != SRC:
                    self.cache.save_coverage(s.vid, f"mt:{lang}", s.mt_coverage(lang).intervals())

    # ------------------------------------------------------------------ 狀態
    def track_status(self) -> list[dict]:
        """側欄底部的字幕軌進度。"""
        with self._lock:
            s = self.active
            if not s:
                return []
            running = self.scheduler.running
            pend = self.scheduler.pending()
            out = [{"lang": SRC, "role": s.tracks.get(SRC, "asr"), "progress": s.progress(SRC),
                    "state": self._state(s, "asr", running, pend, SRC)}]
            for lang, role in s.tracks.items():
                if lang == SRC:
                    continue
                out.append({"lang": lang, "role": role, "progress": s.progress(lang),
                            "state": self._state(s, "mt", running, pend, lang)})
            return out

    @staticmethod
    def _state(s, kind, running, pend, lang):
        p = s.progress(lang)
        if s.duration and p >= 0.995:
            return "完成"
        match = (lambda j: j.video_id == s.vid and j.kind == kind and
                 (kind == "asr" or j.lang == lang))
        if running and match(running):
            return "辨識中" if kind == "asr" else "翻譯中"
        return "排隊" if any(match(j) for j in pend) else "等待"

    def _emit(self, vid: str, what: str):
        for cb in list(self.listeners):
            try:
                cb(vid, what)
            except Exception:  # noqa: BLE001
                log.exception("listener")


class Runner:
    """背景執行緒：持續「規劃 → 取工作 → 在 GPU 鎖內執行 → 完成」。"""

    def __init__(self, orch: Orchestrator, idle_wait: float = 0.25):
        self.orch = orch
        self.idle_wait = idle_wait
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._paused = threading.Event()
        self._thread: threading.Thread | None = None
        orch.listeners.append(lambda vid, what: self._wake.set() if what == "seek" else None)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="polysub-runner", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def pause(self, on: bool):
        """切換模型或重啟子行程時暫停取工作。"""
        if on:
            self._paused.set()
        else:
            self._paused.clear()
            self._wake.set()

    def wake(self):
        self._wake.set()

    def _loop(self):
        while not self._stop.is_set():
            if self._paused.is_set():
                self._wake.wait(self.idle_wait)
                self._wake.clear()
                continue
            try:
                job = self.orch.run_one()
            except Exception:  # noqa: BLE001
                log.exception("runner")
                job = None
                time.sleep(1.0)
            if job is None:
                self._wake.wait(self.idle_wait)
                self._wake.clear()
