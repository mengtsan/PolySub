"""libmpv 包裝（python-mpv + libmpv-2.dll）：嵌入 Qt、播放控制、time-pos、osd-overlay 字幕。

- mpv 只負責影片與 OSD 字幕；所有 UI（控制列、時間軸）都是 Qt 畫的（mpv 的 OSC 關閉）。
- `input-cursor=no`：滑鼠事件穿過 mpv 的子視窗交給 Qt（右鍵選單、雙擊全螢幕、滑鼠移動顯示控制列）。
- 字幕用 `osd-overlay`（ASS events）每 50 ms 依 time-pos 更新；內容沒變就不送（03 §4.5）。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

from ..config import TOOLS

log = logging.getLogger("polysub.mpv")


def _ensure_libmpv_on_path():
    d = TOOLS / "mpv"
    if d.exists():
        os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(str(d))
            except OSError:
                pass


_ensure_libmpv_on_path()
import mpv  # noqa: E402  python-mpv

OVERLAY_SUBS = 1
OVERLAY_BADGE = 2
OVERLAY_BAR = 3


class MpvWidget(QWidget):
    def __init__(self, parent=None, hwdec: str = "auto-safe"):
        super().__init__(parent)
        self.setObjectName("VideoHost")
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.setStyleSheet("background:#000;")
        self._last_overlay: dict[int, str] = {}
        self.m = mpv.MPV(
            wid=str(int(self.winId())),
            vo="gpu-next", hwdec=hwdec, keep_open="yes", idle="yes",
            osc=False, osd_level=0, input_default_bindings=False, input_vo_keyboard=False,
            input_cursor=False, cursor_autohide=False, sub_auto="no", sid="no",
            terminal=False, log_handler=self._mpv_log, loglevel="warn")

    @staticmethod
    def _mpv_log(level, prefix, text):
        log.log(logging.WARNING if level in ("warn", "error", "fatal") else logging.DEBUG,
                "[%s] %s", prefix, text.strip())

    # ---------------------------------------------------------------- 播放
    def load(self, path: str):
        self._last_overlay.clear()
        self.m.play(str(Path(path)))
        self.m.pause = False

    def stop(self):
        self.m.command("stop")
        self.clear_overlays()

    def toggle_pause(self):
        self.m.pause = not self.m.pause

    def set_pause(self, on: bool):
        self.m.pause = bool(on)

    @property
    def paused(self) -> bool:
        return bool(self.m.pause)

    @property
    def time_pos(self) -> float | None:
        try:
            return self.m.time_pos
        except Exception:  # noqa: BLE001
            return None

    @property
    def duration(self) -> float | None:
        try:
            return self.m.duration
        except Exception:  # noqa: BLE001
            return None

    @property
    def idle(self) -> bool:
        try:
            return bool(self.m.idle_active)
        except Exception:  # noqa: BLE001
            return True

    def seek(self, t: float, exact: bool = False):
        try:
            self.m.seek(max(0.0, t), reference="absolute", precision="exact" if exact else "keyframes")
        except Exception as e:  # noqa: BLE001
            log.warning("seek 失敗：%s", e)

    def seek_relative(self, dt: float):
        try:
            self.m.seek(dt, reference="relative")
        except Exception:  # noqa: BLE001
            pass

    @property
    def volume(self) -> float:
        return float(self.m.volume or 0)

    @volume.setter
    def volume(self, v: float):
        self.m.volume = max(0.0, min(130.0, v))

    def toggle_mute(self):
        self.m.mute = not self.m.mute

    def video_info(self) -> str:
        try:
            w, h = self.m.width, self.m.height
            vc = (self.m.video_codec or "").split(" ")[0]
            ac = (self.m.audio_codec_name or "").upper()
            if not w:
                return ""
            return f"{w}×{h} · {vc.upper()}" + (f" · {ac}" if ac else "")
        except Exception:  # noqa: BLE001
            return ""

    def audio_tracks(self) -> list[dict]:
        try:
            return [t for t in (self.m.track_list or []) if t.get("type") == "audio"]
        except Exception:  # noqa: BLE001
            return []

    def set_audio_track(self, aid):
        self.m.aid = aid

    def set_hwdec(self, v: str):
        self.m.hwdec = v

    # ---------------------------------------------------------------- OSD
    def set_overlay(self, oid: int, ass: str, res: tuple[int, int] | None = None):
        if self._last_overlay.get(oid) == ass:
            return
        self._last_overlay[oid] = ass
        w, h = res or (max(1, self.width()), max(1, self.height()))
        try:
            if ass:
                self.m.command("osd-overlay", oid, "ass-events", ass, w, h, oid, "no")
            else:
                self.m.command("osd-overlay", oid, "none", "")
        except Exception as e:  # noqa: BLE001
            log.debug("osd-overlay 失敗：%s", e)

    def clear_overlays(self):
        for oid in (OVERLAY_SUBS, OVERLAY_BADGE, OVERLAY_BAR):
            self.set_overlay(oid, "")

    def show_text(self, text: str, ms: int = 2500):
        try:
            self.m.command("show-text", text, ms)
        except Exception:  # noqa: BLE001
            pass

    def shutdown(self):
        try:
            self.m.terminate()
        except Exception:  # noqa: BLE001
            pass
