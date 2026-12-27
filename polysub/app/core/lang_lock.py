"""來源語言偵測投票與鎖定（03 §4.3）。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ..config import TRANSCRIBE_LANGS

MIN_SEG_S = 4.0        # < 4 秒的段落不參與投票（官方提醒短句偵測不準）
NEED_SPEECH_S = 60.0
NEED_SEGMENTS = 8
MIN_SHARE = 0.8


@dataclass
class LangLock:
    locked: str | None = None
    manual: bool = False
    votes: dict = field(default_factory=lambda: defaultdict(float))   # lang -> 秒數×信心
    speech_s: float = 0.0
    n_segments: int = 0

    @property
    def request_language(self) -> str | None:
        """送給 asr-worker 的 language 參數；None = 自動偵測。"""
        return self.locked

    def set_manual(self, lang: str) -> None:
        self.locked, self.manual = lang, True

    def observe(self, language: str | None, conf: float, segments: list[dict]) -> bool:
        """加入一個時間窗的偵測結果；剛好在這次鎖定時回傳 True。"""
        if self.locked or not language:
            return False
        for s in segments:
            dur = float(s["end"]) - float(s["start"])
            if dur < MIN_SEG_S:
                continue
            self.votes[language] += dur * max(0.0, min(1.0, conf if conf else 1.0))
            self.speech_s += dur
            self.n_segments += 1
        if self.speech_s >= NEED_SPEECH_S or self.n_segments >= NEED_SEGMENTS:
            total = sum(self.votes.values())
            if total <= 0:
                return False
            lang, w = max(self.votes.items(), key=lambda kv: kv[1])
            if w / total >= MIN_SHARE:
                self.locked = lang
                return True
        return False

    @property
    def use_fallback_asr(self) -> bool:
        """偵測到的語言不在 Transcribe 的 14 種 → 改用 Qwen3-ASR。"""
        return bool(self.locked) and self.locked not in TRANSCRIBE_LANGS
