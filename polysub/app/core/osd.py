"""組出 mpv osd-overlay 用的 ASS events（主字幕、副字幕、狀態角標、全螢幕細進度條）。純函式。"""
from __future__ import annotations

from dataclasses import dataclass

from .export import ass_escape
from .line_builder import wrap


@dataclass
class SubStyle:
    main_font: str = "Noto Sans TC"
    main_size: int = 36
    main_color: str = "#FFFFFF"
    sub_font: str = "Noto Sans TC"
    sub_size: int = 21
    sub_color: str = "#F2E6A6"
    outline: float = 2.5
    bottom: int = 40


def _block(text: str, font: str, size: int, color: str, outline: float, x: int, y: int) -> str:
    rows = wrap(text)
    body = ass_escape("\n".join(rows))
    return (f"{{\\an2\\pos({x},{y})\\fn{font}\\fs{size}\\b1\\bord{outline:g}\\shad0.6"
            f"\\1c{_bgr(color)}\\3c&H000000&}}{body}")


def _bgr(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def subtitle_events(main: str, sub: str, w: int, h: int, st: SubStyle, push_up: int = 0) -> str:
    """副字幕在最下方、主字幕在副字幕上方；控制列出現時整組往上推 push_up px。"""
    x = w // 2
    y = h - st.bottom - push_up
    out = []
    if sub:
        out.append(_block(sub, st.sub_font, st.sub_size, st.sub_color,
                          max(1.0, st.outline - 0.8), x, y))
        y -= int(st.sub_size * 1.25 * len(wrap(sub))) + 6
    if main:
        out.append(_block(main, st.main_font, st.main_size, st.main_color, st.outline, x, y))
    return "\n".join(out)


def badge_event(text: str, w: int, top: int = 44, alpha: float = 1.0) -> str:
    """右上角處理狀態（半透明小字）。alpha 1.0 = 完全不透明。"""
    if not text:
        return ""
    a = int(255 * (1 - 0.75 * alpha))     # 本來就是半透明
    return (f"{{\\an9\\pos({w - 14},{top})\\fs13\\bord0\\shad0\\1c&HE8EBF2&\\alpha&H{a:02X}&"
            f"\\3a&HFF&}}{ass_escape(text)}")


def progress_bar_events(frac_played: float, frac_translated: float, w: int, h: int,
                        height: int = 4) -> str:
    """全螢幕底部 4 px 細進度條（ASS 向量圖）。"""
    def rect(x0, x1, color, alpha="00"):
        if x1 <= x0:
            return ""
        return (f"{{\\an7\\pos(0,{h - height})\\bord0\\shad0\\1c{color}\\alpha&H{alpha}&\\p1}}"
                f"m {x0} 0 l {x1} 0 l {x1} {height} l {x0} {height}{{\\p0}}")
    parts = [rect(0, w, "&H3C302B&", "40"),
             rect(0, int(w * frac_translated), "&HA0766A&", "20"),
             rect(0, int(w * frac_played), "&HFF957C&")]
    return "\n".join(p for p in parts if p)
