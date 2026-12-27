"""Hy-MT2 批次翻譯：提示詞組裝、輸出解析、行數不符時拆半重試（prompts/hy_mt2_prompts.md）。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Protocol

from ..config import MT_LANGS

LINE_RE = re.compile(r"^\s*\[(\d+)\]\s*(.*)$")
QUOTES = "\"'“”‘’「」『』"


class Completer(Protocol):
    def complete(self, prompt: str, max_tokens: int) -> str: ...


@dataclass
class BatchItem:
    line_id: int
    text: str


def build_prompt(lines: list[str], target: str, glossary: list[tuple[str, str]] = (),
                 context: list[tuple[str, str]] = (), taiwan_terms: bool = True) -> str:
    name = MT_LANGS.get(target, (target, target))[1]
    parts = []
    if glossary:
        parts.append("參考下面的術語對照：\n" +
                     "\n".join(f"{s} → {d}" for s, d in glossary))
    if context:
        parts.append("參考下面的上文翻譯：\n" +
                     "\n".join(f"{s} ||| {d}" for s, d in context[-5:]))
    instr = (f"把下面每一行翻譯成{name}。每行開頭的編號 [n] 要原樣保留，一行輸入對應一行輸出，"
             f"不要合併或拆開，不要加任何解釋。")
    if target == "zh-Hant" and taiwan_terms:
        instr += "使用台灣用語。"
    body = "\n".join(f"[{i}] {' '.join(t.split())}" for i, t in enumerate(lines, 1))
    parts.append(instr + "\n\n" + body)
    return "\n\n".join(parts)


def parse_output(text: str, n: int) -> list[str] | None:
    """編號必須剛好是 1..n 各一次；否則回傳 None。"""
    got: dict[int, str] = {}
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        m = LINE_RE.match(raw)
        if not m:
            continue
        k = int(m.group(1))
        if k in got or not 1 <= k <= n:
            return None
        got[k] = m.group(2).strip().strip(QUOTES).strip()
    if len(got) != n:
        return None
    return [got[i] for i in range(1, n + 1)]


def max_tokens_for(lines: list[str]) -> int:
    return max(64, min(2048, sum(len(t) for t in lines) * 4 + 8 * len(lines)))


def relevant_glossary(glossary: list[tuple[str, str]], lines: list[str]) -> list[tuple[str, str]]:
    joined = "\n".join(lines)
    return [(s, d) for s, d in glossary if s and s in joined]


def translate_batch(engine: Completer, items: list[BatchItem], target: str,
                    glossary: list[tuple[str, str]] = (), context: list[tuple[str, str]] = (),
                    taiwan_terms: bool = True,
                    on_call: Callable[[int], None] | None = None,
                    should_stop: Callable[[], bool] | None = None) -> dict[int, tuple[str, str]]:
    """回傳 {line_id: (譯文, status)}；status 為 ok 或 failed（failed 時譯文是原文）。
    行數對不上就拆半重試；拆到 1 行還失敗就標記 failed。
    should_stop：搶占點。第一次呼叫之後、每次再呼叫前檢查；成立就停下，沒翻到的行不放進結果
    （留給排程器之後重排）。進行中的 GPU 呼叫永遠不會被打斷。"""
    result: dict[int, tuple[str, str]] = {}
    calls = [0]

    def run(chunk: list[BatchItem], ctx: list[tuple[str, str]]):
        if calls[0] > 0 and should_stop and should_stop():
            return
        calls[0] += 1
        texts = [it.text for it in chunk]
        prompt = build_prompt(texts, target, relevant_glossary(list(glossary), texts), ctx,
                              taiwan_terms)
        if on_call:
            on_call(len(chunk))
        out = None
        try:
            out = parse_output(engine.complete(prompt, max_tokens_for(texts)), len(chunk))
        except TimeoutError:
            raise
        except Exception:  # noqa: BLE001 — 單批失敗不影響其他批
            out = None
        if out is not None and all(o for o in out):
            for it, tr in zip(chunk, out):
                result[it.line_id] = (tr, "ok")
            return
        if len(chunk) == 1:
            result[chunk[0].line_id] = (chunk[0].text, "failed")
            return
        mid = len(chunk) // 2
        run(chunk[:mid], ctx)
        left_ctx = list(ctx) + [(it.text, result[it.line_id][0]) for it in chunk[:mid]
                                if it.line_id in result and result[it.line_id][1] == "ok"]
        run(chunk[mid:], left_ctx[-5:])

    if items:
        run(list(items), list(context)[-5:])
    return result
