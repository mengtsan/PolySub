"""匯出 SRT / ASS / WebVTT / 雙語 ASS（F2.5）。"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .line_builder import wrap

Cue = tuple[float, float, str]          # (start, end, text)


def _ts(t: float, sep: str = ",") -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _ass_ts(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(cues: Iterable[Cue]) -> list[Cue]:
    out = [(float(a), float(b), (t or "").strip()) for a, b, t in cues]
    out = [c for c in out if c[2] and c[1] > c[0]]
    out.sort(key=lambda c: c[0])
    return out


def to_srt(cues: Iterable[Cue]) -> str:
    parts = []
    for i, (a, b, t) in enumerate(_clean(cues), 1):
        parts.append(f"{i}\n{_ts(a)} --> {_ts(b)}\n" + "\n".join(wrap(t)) + "\n")
    return "\n".join(parts)


def to_vtt(cues: Iterable[Cue]) -> str:
    parts = ["WEBVTT\n"]
    for a, b, t in _clean(cues):
        body = "\n".join(wrap(t)).replace("-->", "→")
        parts.append(f"{_ts(a, '.')} --> {_ts(b, '.')}\n{body}\n")
    return "\n".join(parts)


def ass_escape(t: str) -> str:
    return t.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    """#RRGGBB → &HAABBGGRR"""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_header(main_font="Noto Sans TC", main_size=54, main_color="#FFFFFF",
               sub_font="Noto Sans TC", sub_size=32, sub_color="#F2E6A6",
               outline=2.5, margin_v=40, play_res=(1920, 1080)) -> str:
    w, h = play_res
    return (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {w}\nPlayResY: {h}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Main,{main_font},{main_size},{ass_color(main_color)},&H000000FF,&H00000000,"
        f"&H64000000,-1,0,0,0,100,100,0,0,1,{outline},0.5,2,60,60,{margin_v + sub_size + 12},1\n"
        f"Style: Sub,{sub_font},{sub_size},{ass_color(sub_color)},&H000000FF,&H00000000,"
        f"&H64000000,-1,0,0,0,100,100,0,0,1,{max(1.0, outline - 0.8)},0.5,2,60,60,{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def to_ass(cues: Iterable[Cue], **style) -> str:
    out = [ass_header(**style)]
    for a, b, t in _clean(cues):
        out.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Main,,0,0,0,,"
                   f"{ass_escape(chr(10).join(wrap(t)))}\n")
    return "".join(out)


def to_bilingual_ass(main: Iterable[Cue], sub: Iterable[Cue], **style) -> str:
    out = [ass_header(**style)]
    for a, b, t in _clean(main):
        out.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Main,,0,0,0,,"
                   f"{ass_escape(chr(10).join(wrap(t)))}\n")
    for a, b, t in _clean(sub):
        out.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Sub,,0,0,0,,"
                   f"{ass_escape(chr(10).join(wrap(t)))}\n")
    return "".join(out)


def write(path: str | Path, fmt: str, cues: Iterable[Cue], sub: Iterable[Cue] | None = None,
          **style) -> Path:
    fmt = fmt.lower()
    if fmt == "srt":
        text = to_srt(cues)
    elif fmt == "vtt":
        text = to_vtt(cues)
    elif fmt == "ass" and sub is not None:
        text = to_bilingual_ass(cues, sub, **style)
    elif fmt == "ass":
        text = to_ass(cues, **style)
    else:
        raise ValueError(f"不支援的格式：{fmt}")
    p = Path(path)
    # SRT 加 BOM，讓舊版播放器正確判斷 UTF-8
    p.write_text(text, encoding="utf-8-sig" if fmt == "srt" else "utf-8")
    return p
