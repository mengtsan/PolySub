"""mt-server（llama-server，OpenAI 相容）的 client（03 §5.2）。"""
from __future__ import annotations

from ..config import MT_MODELS, MT_PORT, MT_TIMEOUT_S
from .http import get_json, post_json


class MtClient:
    def __init__(self, port: int = MT_PORT, model: str = "hy-mt2-7b", temperature: float = 0.2,
                 timeout: float = MT_TIMEOUT_S):
        self.base = f"http://127.0.0.1:{port}"
        self.model = model
        self.temperature = temperature
        self.timeout = timeout

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def display_name(self) -> str:
        return MT_MODELS.get(self.model, (self.model,))[0].split("·")[0].strip()

    def params(self) -> dict:
        # 依模型卡：7B top_p 0.6 / top_k 20；30B-A3B top_p 1.0、top_k 不限
        if self.model == "hy-mt2-30b-a3b":
            return {"top_p": 1.0, "top_k": 0, "repeat_penalty": 1.05}
        return {"top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05}

    def health(self) -> dict:
        return get_json(self.base + "/health", timeout=3.0)

    def complete(self, prompt: str, max_tokens: int) -> str:
        payload = {
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            **self.params(),
        }
        r = post_json(self.base + "/v1/chat/completions", payload, timeout=self.timeout)
        try:
            return r["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"mt-server 回應格式不符：{str(r)[:200]}") from e
