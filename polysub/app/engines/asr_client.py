"""asr-worker 的 client（03 §5.1）。"""
from __future__ import annotations

import logging
from typing import Callable

from ..config import ASR_MODELS, ASR_PORT, ASR_TIMEOUT_S, QWEN_MODEL, QWEN_PORT
from .http import get_json, post_json

log = logging.getLogger("polysub.asr")


class AsrClient:
    """主要的 asr-worker（Transcribe 2，venv-asr）＋可選的 Qwen3-ASR 備援 worker（venv-qwen）。

    qwen-asr 套件固定要 transformers 4.57.x，和 Transcribe 2 需要的 transformers main 分支衝突，
    所以備援放在獨立的子行程，只在第一次需要時由 ensure_fallback 啟動。"""

    def __init__(self, port: int = ASR_PORT, model: str = "transcribe2",
                 timeout: float = ASR_TIMEOUT_S, fallback_port: int = QWEN_PORT,
                 ensure_fallback: Callable[[], bool] | None = None):
        self.base = f"http://127.0.0.1:{port}"
        self.fallback_base = f"http://127.0.0.1:{fallback_port}"
        self.model = model
        self.timeout = timeout
        self.ensure_fallback = ensure_fallback
        self._fallback_warned = False

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def display_name(self) -> str:
        return ASR_MODELS.get(self.model, self.model).split("·")[0].replace("Cohere ", "").strip()

    def health(self) -> dict:
        return get_json(self.base + "/health", timeout=3.0)

    def load(self, model: str, dtype: str = "bf16") -> dict:
        r = post_json(self.base + "/load", {"model": model, "dtype": dtype}, timeout=600.0)
        self.model = model
        return r

    def unload(self) -> dict:
        return post_json(self.base + "/unload", {}, timeout=60.0)

    def transcribe(self, path: str, t0: float, t1: float, overlap: float, language: str | None,
                   mode: str, voice_filter: bool, model: str | None = None) -> dict:
        payload = {
            "path": path, "t0": t0, "t1": t1, "overlap": overlap, "language": language,
            "mode": mode, "voice_filter": voice_filter,
            "vad": {"min_speech": 0.25, "min_silence": 0.5, "merge_to": 4.0, "max_seg": 30.0},
        }
        base = self.base
        if model == QWEN_MODEL:
            if self.ensure_fallback and self.ensure_fallback():
                base = self.fallback_base
            else:
                # 沒有 venv-qwen：退回主模型＋自動偵測（品質較差，但不會卡住流程）
                if not self._fallback_warned:
                    log.warning("Qwen3-ASR 備援不可用（沒有 venv-qwen），改用 %s", self.model)
                    self._fallback_warned = True
                model, payload["language"] = None, None
        if model:
            payload["model"] = model
        r = post_json(base + "/transcribe", payload, timeout=self.timeout)
        if "error" in r:
            raise RuntimeError(r["error"])
        r.setdefault("model", model or self.model)
        return r
