"""逐詞時間戳 → 字幕行（03 §4.2），以及幻覺過濾（06 #7）。純 CPU、無外部依賴。"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

SENT_END = set("。！？!?.…")
PAUSE_S = 0.5
CJK_MAX = 22          # 每行字數
LATIN_MAX = 42        # 每行字元數
MAX_ROWS = 2
MAX_DUR = 6.0
MIN_DUR = 1.0
TAIL = 0.6


@dataclass
class Line:
    start: float
    end: float
    text: str
    id: int | None = None
    words: list = field(default_factory=list, repr=False)


# --- 字元分類 --------------------------------------------------------------
def is_cjk_char(ch: str) -> bool:
    o = ord(ch)
    return (0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF
            or 0xF900 <= o <= 0xFAFF or 0xFF66 <= o <= 0xFF9F or 0x1100 <= o <= 0x11FF
            or 0x3130 <= o <= 0x318F or 0x20000 <= o <= 0x2FFFF)


def is_cjk_text(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    return sum(is_cjk_char(c) for c in letters) / len(letters) >= 0.5


def uses_spaces(text: str) -> bool:
    """韓文雖是 CJK 區段但用空白分詞。"""
    if any(0xAC00 <= ord(c) <= 0xD7AF for c in text):
        return True
    return not is_cjk_text(text)


def display_len(text: str) -> int:
    return len(text.strip())


def max_chars(text: str) -> int:
    return CJK_MAX if (is_cjk_text(text) and not uses_spaces(text)) else LATIN_MAX


# --- 幻覺過濾 --------------------------------------------------------------
def _is_punct_or_symbol(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat[0] in "PSZC"


def is_speech_text(text: str) -> bool:
    """只有標點或符號、或同一個字元重複的輸出視為幻覺（沿用 v1 的 is_speech_text）。
    注意：「うん」「あ」這類短語氣詞必須保留（06 #6）。"""
    core = "".join(c for c in (text or "") if not _is_punct_or_symbol(c))
    if not core:
        return False
    if len(core) >= 4 and len(set(core)) == 1:
        return False
    return True


# --- 組字 ------------------------------------------------------------------
def join_words(words: list[str]) -> str:
    out = ""
    for w in words:
        w = w if out else w.lstrip()
        if not out:
            out = w
            continue
        if w[:1].isspace():
            out += w
            continue
        prev, nxt = out[-1:], w[:1]
        hangul = any(0xAC00 <= ord(c) <= 0xD7AF for c in prev + nxt)
        need_space = hangul or not (is_cjk_char(prev) or is_cjk_char(nxt))
        if _is_punct_or_symbol(nxt) and nxt not in "([{":
            need_space = False          # 標點黏在前一個詞後面
        out += (" " if need_space else "") + w
    return " ".join(out.split()) if uses_spaces(out) else out.strip()


def wrap(text: str, limit: int | None = None, rows: int = MAX_ROWS) -> list[str]:
    """把一條字幕切成最多 rows 行顯示。"""
    text = text.strip()
    limit = limit or max_chars(text)
    if len(text) <= limit:
        return [text]
    if uses_spaces(text):
        words, cur, out = text.split(), "", []
        for w in words:
            cand = (cur + " " + w).strip()
            if len(cand) > limit and cur:
                out.append(cur)
                cur = w
            else:
                cur = cand
        out.append(cur)
    else:
        # 盡量在中間附近的標點斷行
        out, rest = [], text
        while len(rest) > limit:
            cut = limit
            for k in range(limit, max(limit // 2, 1), -1):
                if rest[k - 1] in "、，,。！？!?…　 ":
                    cut = k
                    break
            out.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        if rest:
            out.append(rest)
    if len(out) > rows:
        out = out[: rows - 1] + ["".join(out[rows - 1:]) if not uses_spaces(text)
                                 else " ".join(out[rows - 1:])]
    return out


# --- 斷句 ------------------------------------------------------------------
def build_lines(segments: list[dict]) -> list[Line]:
    """segments: [{start, end, text, words: [{w, s, e}]}]（影片絕對秒數，已排序）。"""
    lines: list[Line] = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not is_speech_text(text):
            continue
        words = [w for w in (seg.get("words") or []) if (w.get("w") or "").strip()]
        if not words:
            lines.extend(_split_plain(seg["start"], seg["end"], text))
            continue
        cur: list[dict] = []

        def flush():
            if cur:
                t = join_words([w["w"] for w in cur])
                if is_speech_text(t):
                    lines.append(Line(cur[0]["s"], cur[-1]["e"], t, words=list(cur)))
                cur.clear()

        for w in words:
            if cur:
                gap = w["s"] - cur[-1]["e"]
                cand = join_words([x["w"] for x in cur] + [w["w"]])
                limit = max_chars(cand) * MAX_ROWS
                if gap > PAUSE_S or len(cand) > limit or w["e"] - cur[0]["s"] > MAX_DUR:
                    flush()
            cur.append(w)
            if w["w"].strip()[-1:] in SENT_END:
                flush()
        flush()
    lines.sort(key=lambda l: l.start)
    _finalize_times(lines)
    return lines


def _split_plain(start: float, end: float, text: str) -> list[Line]:
    """沒有逐詞時間戳時：依長度均分。"""
    limit = max_chars(text) * MAX_ROWS
    if len(text) <= limit:
        return [Line(start, end, text)]
    parts = wrap(text, limit, rows=10 ** 6)
    total = sum(len(p) for p in parts) or 1
    out, t = [], start
    for p in parts:
        d = (end - start) * len(p) / total
        out.append(Line(t, t + d, p))
        t += d
    return out


def _finalize_times(lines: list[Line]) -> None:
    for i, ln in enumerate(lines):
        nxt = lines[i + 1].start if i + 1 < len(lines) else None
        end = max(ln.end + TAIL, ln.start + MIN_DUR)
        if nxt is not None:
            end = min(end, nxt)
        ln.end = max(end, ln.start + 0.05)
