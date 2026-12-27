"""主視窗（04 §1–2）：無邊框、影片填滿；標題列與控制列疊在影片上（2 秒靜止淡出）；
右鍵選單是主要入口；可停靠側欄；全螢幕。字幕由 libmpv 的 osd-overlay 畫。

疊加層用「跟著主視窗移動的無邊框半透明工具視窗」實作：libmpv 的原生子視窗會蓋掉同一視窗內的
Qt 子元件，頂層的半透明視窗則由 DWM 合成在上面（Phase 0 第 4 項要在實機確認；不行就改成 mpv 內的
ASS 疊加或 v1 的 QGraphicsView 做法，見 02 §5 R5）。
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import fields
from pathlib import Path

from PyQt6.QtCore import (QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect, Qt,
                          QTimer, pyqtSignal)
from PyQt6.QtGui import QActionGroup
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QDockWidget,
                             QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                             QMainWindow, QMenu, QMessageBox, QPushButton, QSlider, QToolButton,
                             QVBoxLayout, QWidget)

from ..config import MT_LANGS, SRC, Settings, lang_display, lang_short
from ..core import export
from ..core.orchestrator import INF
from ..core.osd import SubStyle, badge_event, progress_bar_events, subtitle_events
from ..core.util import BufferPolicy, fmt_time
from ..player.mpv_player import OVERLAY_BADGE, OVERLAY_BAR, OVERLAY_SUBS, MpvWidget
from .icons import icon
from .settings_dialog import SettingsDialog
from .side_panel import VIDEO_EXT, SidePanel
from .timeline import Timeline

log = logging.getLogger("polysub.ui")
IDLE_MS = 2000
EDGE = 6


class Bridge(QObject):
    """Orchestrator 的回呼來自背景執行緒：轉成 Qt 訊號回到 UI 執行緒。"""
    updated = pyqtSignal(str, str)
    procsChanged = pyqtSignal()


# ------------------------------------------------------------------ 疊加層
class Overlay(QWidget):
    """跟著主視窗移動的無邊框半透明視窗（不搶焦點）。"""

    def __init__(self, owner: "MainWindow", object_name: str):
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.NoDropShadowWindowHint |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.inner = QWidget(self)
        self.inner.setObjectName(object_name)
        self.inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.inner)
        self.anim = QPropertyAnimation(self, b"windowOpacity", self)
        self.anim.setDuration(220)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.finished.connect(self._after_anim)
        self._target = 1.0

    def fade(self, visible: bool):
        target = 1.0 if visible else 0.0
        if target == self._target and (visible == self.isVisible()):
            return
        self._target = target
        if visible and not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
        self.anim.stop()
        self.anim.setStartValue(self.windowOpacity())
        self.anim.setEndValue(target)
        self.anim.start()

    def _after_anim(self):
        if self._target == 0.0:
            self.hide()

    def enterEvent(self, e):
        self.owner.poke()
        self.owner.hover_overlay = True

    def leaveEvent(self, e):
        self.owner.hover_overlay = False

    def mouseMoveEvent(self, e):
        self.owner.poke()

    def keyPressEvent(self, e):
        self.owner.keyPressEvent(e)

    def contextMenuEvent(self, e):
        self.owner.show_context_menu(e.globalPos())


class TitleBar(Overlay):
    H = 34

    def __init__(self, owner):
        super().__init__(owner, "TitleBar")
        lay = QHBoxLayout(self.inner)
        lay.setContentsMargins(12, 0, 0, 0)
        lay.setSpacing(8)
        self.name = QLabel("PolySub")
        self.info = QLabel("")
        self.info.setObjectName("Secondary")
        lay.addWidget(self.name)
        lay.addWidget(self.info)
        lay.addStretch(1)
        self.pin = self._btn("pin", "置頂", owner.toggle_on_top)
        self.pin.setCheckable(True)
        self.b_min = self._btn("min", "最小化", owner.showMinimized)
        self.b_max = self._btn("max", "最大化", owner.toggle_maximized)
        self.b_close = self._btn("close", "關閉", owner.close, "CloseButton")
        for b in (self.pin, self.b_min, self.b_max, self.b_close):
            lay.addWidget(b)
        self.setFixedHeight(self.H)

    def _btn(self, ic, tip, slot, name="TitleButton"):
        b = QToolButton()
        b.setObjectName(name)
        b.setIcon(icon(ic))
        b.setToolTip(tip)
        b.setFixedSize(40 if name == "CloseButton" else 34, self.H)
        b.clicked.connect(slot)
        return b

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.owner.windowHandle():
            self.owner.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.owner.toggle_maximized()


class Osc(Overlay):
    H = 74

    def __init__(self, owner: "MainWindow"):
        super().__init__(owner, "Osc")
        v = QVBoxLayout(self.inner)
        v.setContentsMargins(14, 8, 10, 8)
        v.setSpacing(4)
        row1 = QHBoxLayout()
        self.cur = QLabel("00:00")
        self.cur.setObjectName("TimeLabel")
        self.total = QLabel("00:00")
        self.total.setObjectName("TimeLabel")
        self.timeline = Timeline()
        row1.addWidget(self.cur)
        row1.addWidget(self.timeline, 1)
        row1.addWidget(self.total)
        v.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setSpacing(2)
        self.b_play = self._btn("play", "播放／暫停（Space）", owner.toggle_pause)
        self.b_stop = self._btn("stop", "停止", owner.stop)
        self.b_prev = self._btn("prev", "上一句（Shift+←）", lambda: owner.jump_line(-1))
        self.b_next = self._btn("next", "下一句（Shift+→）", lambda: owner.jump_line(1))
        for b in (self.b_play, self.b_stop, self.b_prev, self.b_next):
            row2.addWidget(b)
        row2.addSpacing(10)
        self.chip_main = QPushButton("主 繁中")
        self.chip_sub = QPushButton("副 原文")
        for c in (self.chip_main, self.chip_sub):
            c.setObjectName("TrackChip")
            c.setCursor(Qt.CursorShape.PointingHandCursor)
            c.clicked.connect(lambda _=False, b=c: owner.show_subtitle_menu(
                b.mapToGlobal(QPoint(0, -4)), above=True))
            row2.addWidget(c)
        row2.addStretch(1)
        self.model = QLabel("")
        self.model.setObjectName("ModelLabel")
        row2.addWidget(self.model)
        row2.addSpacing(8)
        self.b_vol = self._btn("volume", "靜音", owner.toggle_mute)
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 130)
        self.vol.setFixedWidth(70)
        self.vol.valueChanged.connect(owner.set_volume)
        row2.addWidget(self.b_vol)
        row2.addWidget(self.vol)
        row2.addWidget(self._btn("settings", "偏好設定（F5）", owner.open_settings))
        row2.addWidget(self._btn("panel", "側欄（Ctrl+L）", owner.toggle_panel))
        row2.addWidget(self._btn("fullscreen", "全螢幕（F）", owner.toggle_fullscreen))
        v.addLayout(row2)
        self.setFixedHeight(self.H)

    def _btn(self, ic, tip, slot):
        b = QToolButton()
        b.setObjectName("OscButton")
        b.setIcon(icon(ic))
        b.setToolTip(tip)
        b.setFixedSize(30, 26)
        b.clicked.connect(slot)
        return b


class VideoHost(QWidget):
    """影片區容器：處理無邊框視窗的邊緣縮放、滑鼠移動、雙擊全螢幕、右鍵選單、Tab 鍵。"""

    def __init__(self, owner: "MainWindow"):
        super().__init__()
        self.owner = owner
        self.setObjectName("VideoHost")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

    def _edges(self, pos: QPoint) -> Qt.Edge:
        if self.owner.isFullScreen() or self.owner.isMaximized():
            return Qt.Edge(0)
        g = self.owner.rect()
        p = self.mapTo(self.owner, pos)
        e = Qt.Edge(0)
        if p.x() <= EDGE:
            e |= Qt.Edge.LeftEdge
        if p.x() >= g.width() - EDGE:
            e |= Qt.Edge.RightEdge
        if p.y() <= EDGE:
            e |= Qt.Edge.TopEdge
        if p.y() >= g.height() - EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def mouseMoveEvent(self, e):
        self.owner.poke()
        ed = self._edges(e.position().toPoint())
        L, R, T, B = (Qt.Edge.LeftEdge, Qt.Edge.RightEdge, Qt.Edge.TopEdge, Qt.Edge.BottomEdge)
        if ed in (L | T, R | B):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif ed in (R | T, L | B):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif ed in (L, R):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif ed in (T, B):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, e):
        self.setFocus()
        if e.button() == Qt.MouseButton.LeftButton:
            ed = self._edges(e.position().toPoint())
            if ed != Qt.Edge(0) and self.owner.windowHandle():
                self.owner.windowHandle().startSystemResize(ed)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.owner.toggle_fullscreen()

    def contextMenuEvent(self, e):
        self.owner.show_context_menu(e.globalPos())

    def wheelEvent(self, e):
        self.owner.set_volume(self.owner.player.volume + (5 if e.angleDelta().y() > 0 else -5))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.owner.place_overlays()

    def event(self, e):
        if e.type() == QEvent.Type.KeyPress and e.key() == Qt.Key.Key_Tab:
            self.owner.show_info()
            return True
        return super().event(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.owner.handle_drop(e.mimeData().urls())


# ------------------------------------------------------------------ 主視窗
class MainWindow(QMainWindow):
    def __init__(self, app_ctx):
        super().__init__()
        self.ctx = app_ctx
        self.settings: Settings = app_ctx.settings
        self.cache = app_ctx.cache
        self.orch = app_ctx.orch
        self.current_path: str | None = None
        self.subs_visible = True
        self.sub_visible = True
        self.hover_overlay = False
        self.auto_paused = False
        self.user_override = False
        self.policy = BufferPolicy(self.settings.wait_when_behind,
                                   resume_at=self.settings.resume_lead_s)
        self._last_t = None
        self._last_tick = time.monotonic()
        self._expect_seek_until = 0.0
        self._sidecar_done: set[str] = set()
        self._pending_start: float | None = None
        self._last_tl = 0.0

        self.setWindowTitle("PolySub")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)
        self.resize(1280, 760)
        self.setMinimumSize(480, 300)

        self.host = VideoHost(self)
        self.player = MpvWidget(self.host, hwdec=self.settings.hwdec)
        self.player.setMouseTracking(True)
        self.host.layout().addWidget(self.player)
        self.setCentralWidget(self.host)

        self.panel = SidePanel(self)
        # 保留細標題列：拖到外面可以變成浮動視窗（04 §1）
        self.dock = QDockWidget("側欄", self)
        self.dock.setObjectName("SideDock")
        self.dock.setWidget(self.panel)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable |
                              QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.resizeDocks([self.dock], [330], Qt.Orientation.Horizontal)
        self.dock.hide()

        self.title = TitleBar(self)
        self.osc = Osc(self)
        self.osc.timeline.seekRequested.connect(self.seek)
        self.osc.timeline.preview = self._preview_at
        self.osc.vol.setValue(int(self.player.volume or 100))

        self.bridge = Bridge()
        self.bridge.updated.connect(self._on_orch_update)
        self.orch.listeners.append(lambda vid, what: self.bridge.updated.emit(vid, what))

        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self._hide_overlays)
        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self.tick)
        self.tick_timer.start(50)
        self.slow_timer = QTimer(self)
        self.slow_timer.timeout.connect(self.slow_tick)
        self.slow_timer.start(500)
        QApplication.instance().installEventFilter(self)
        self._update_model_label()
        self._update_chips()

    # ---------------------------------------------------------------- 疊加層
    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.place_overlays)
        self.poke()

    def moveEvent(self, e):
        super().moveEvent(e)
        self.place_overlays()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.place_overlays()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange:
            self.title.b_max.setIcon(icon("restore" if self.isMaximized() else "max"))
            self.place_overlays()
        elif e.type() == QEvent.Type.ActivationChange and self.isMinimized():
            self.title.hide()
            self.osc.hide()

    def place_overlays(self):
        if not hasattr(self, "osc"):
            return
        r = self.host.rect()
        tl = self.host.mapToGlobal(QPoint(0, 0))
        self.title.setGeometry(QRect(tl.x(), tl.y(), r.width(), TitleBar.H))
        self.osc.setGeometry(QRect(tl.x(), tl.y() + r.height() - Osc.H, r.width(), Osc.H))

    def poke(self):
        """滑鼠動了：顯示標題列與控制列，2 秒後淡出。"""
        if self.isMinimized() or not self.isVisible():
            return
        self.title.fade(True)
        self.osc.fade(True)
        if self.host.cursor().shape() == Qt.CursorShape.BlankCursor:
            self.host.unsetCursor()
        self.idle.start(IDLE_MS)

    def _hide_overlays(self):
        if self.hover_overlay or self.osc.timeline.dragging:
            self.idle.start(IDLE_MS)
            return
        if self.player.paused and not self.isFullScreen() and self.current_path is None:
            return
        self.title.fade(False)
        self.osc.fade(False)
        if self.isFullScreen():
            self.host.setCursor(Qt.CursorShape.BlankCursor)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.MouseMove and isinstance(obj, QWidget) and \
                obj.window() is self:
            self.poke()
        return False

    # ---------------------------------------------------------------- 視窗
    def toggle_maximized(self):
        if self.isFullScreen():
            return
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def toggle_on_top(self):
        on = not bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        self.title.pin.setChecked(on)
        self.show()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            if getattr(self, "_dock_was_visible", False):
                self.dock.show()
        else:
            self._dock_was_visible = self.dock.isVisible()
            self.dock.hide()
            self.showFullScreen()
        self.player.set_overlay(OVERLAY_SUBS, "")   # 強制重畫（解析度改變）
        QTimer.singleShot(50, self.place_overlays)
        self.poke()

    def toggle_panel(self):
        if self.isFullScreen():
            return
        self.dock.setVisible(not self.dock.isVisible())
        if self.dock.isVisible():
            self.resizeDocks([self.dock], [330], Qt.Orientation.Horizontal)
            self.panel.transcript.reload()

    def show_panel_tab(self, i: int):
        if not self.dock.isVisible():
            self.toggle_panel()
        self.panel.tabs.setCurrentIndex(i)

    # ---------------------------------------------------------------- 開檔
    def open_dialog(self):
        exts = " ".join("*" + e for e in sorted(VIDEO_EXT))
        path, _ = QFileDialog.getOpenFileName(self, "開啟檔案", "", f"影片 ({exts});;所有檔案 (*)")
        if path:
            self.open_file(path)

    def open_folder(self):
        self.show_panel_tab(1)
        self.panel.playlist.choose_folder()

    def open_file(self, path: str, start: float | None = None):
        p = Path(path)
        if not p.exists():
            QMessageBox.warning(self, "PolySub", f"找不到檔案：{p}")
            return
        self.current_path = str(p)
        self.player.load(str(p))                  # F1.3：立刻開始播放，不等字幕
        self._pending_start = start
        self.policy = BufferPolicy(self.settings.wait_when_behind,
                                   resume_at=self.settings.resume_lead_s)
        self.auto_paused = self.user_override = False
        self._last_t = None
        self.orch.close()

        def bind():
            # 計算 video_id 要讀檔頭尾各 1 MB，放背景執行緒避免卡住 UI
            self.orch.open(str(p), None)
            self.ctx.runner.wake()
        threading.Thread(target=bind, daemon=True).start()
        self.title.name.setText(p.name)
        self.setWindowTitle(f"{p.name} — PolySub")
        if self.panel.playlist.folder is None:
            self.panel.playlist.set_folder(p.parent)
        self.poke()

    def handle_drop(self, urls):
        paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        for p in paths:
            if p.is_dir():
                self.panel.playlist.set_folder(p)
                self.show_panel_tab(1)
                return
        vids = [p for p in paths if p.suffix.lower() in VIDEO_EXT]
        if vids:
            self.open_file(str(vids[0]))            # F7.2：拖曳進來就開始播放

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.handle_drop(e.mimeData().urls())

    def background_generate(self, path: str):
        threading.Thread(target=lambda: (self.orch.add_background(path), self.ctx.runner.wake()),
                         daemon=True).start()
        self.toast(f"已排入背景產生字幕：{Path(path).name}")

    # ---------------------------------------------------------------- 播放控制
    def toggle_pause(self):
        if self.player.paused and self.policy.waiting:
            self.user_override = True               # 使用者堅持播放：這次不等字幕
            self.auto_paused = False
        self.player.toggle_pause()
        self.poke()

    def stop(self):
        self.player.stop()
        self.orch.close()
        self.current_path = None
        self.title.name.setText("PolySub")
        self.title.info.setText("")

    def seek(self, t: float):
        self._expect_seek_until = time.monotonic() + 1.0
        self.player.seek(t)
        self.orch.seek(t)
        self.ctx.runner.wake()
        self._last_t = t
        self.poke()

    def seek_relative(self, dt: float):
        t = (self.player.time_pos or 0.0) + dt
        self.seek(max(0.0, t))

    def jump_line(self, d: int):
        s = self.orch.active
        t = self.player.time_pos or 0.0
        if not s or not s.lines:
            return
        i = s.index_at(t + 0.05)
        if d < 0:
            cur = s.lines[i] if i >= 0 else None
            # 句子剛開始 1 秒內按「上一句」→ 跳到前一句；否則回到本句開頭
            if cur and t - cur.start > 1.0:
                self.seek(cur.start)
            elif i - 1 >= 0:
                self.seek(s.lines[i - 1].start)
        elif i + 1 < len(s.lines):
            self.seek(s.lines[i + 1].start)

    def toggle_subs(self):
        self.subs_visible = not self.subs_visible
        self.player.show_text("字幕：" + ("顯示" if self.subs_visible else "隱藏"))

    def set_volume(self, v):
        self.player.volume = v
        if self.osc.vol.value() != int(self.player.volume):
            self.osc.vol.blockSignals(True)
            self.osc.vol.setValue(int(self.player.volume))
            self.osc.vol.blockSignals(False)

    def toggle_mute(self):
        self.player.toggle_mute()
        self.osc.b_vol.setIcon(icon("mute" if self.player.m.mute else "volume"))

    # ---------------------------------------------------------------- 快捷鍵（04 §4）
    def keyPressEvent(self, e):
        k, mod = e.key(), e.modifiers()
        ctrl = bool(mod & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mod & Qt.KeyboardModifier.ShiftModifier)
        if k == Qt.Key.Key_Space:
            self.toggle_pause()
        elif k == Qt.Key.Key_Left:
            self.jump_line(-1) if shift else self.seek_relative(-5)
        elif k == Qt.Key.Key_Right:
            self.jump_line(1) if shift else self.seek_relative(5)
        elif k == Qt.Key.Key_S and ctrl:
            self.sub_visible = not self.sub_visible
            self.player.show_text("副字幕：" + ("顯示" if self.sub_visible else "隱藏"))
        elif k == Qt.Key.Key_S:
            self.toggle_subs()
        elif k == Qt.Key.Key_L and ctrl:
            self.toggle_panel()
        elif k == Qt.Key.Key_O and ctrl:
            self.open_dialog()
        elif k in (Qt.Key.Key_F, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle_fullscreen()
        elif k == Qt.Key.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()
        elif k == Qt.Key.Key_F2:
            _, _, ln = self.orch.display(self.player.time_pos or 0.0)
            if ln:
                self.edit_translation(ln)
        elif k == Qt.Key.Key_F5:
            self.open_settings()
        elif k == Qt.Key.Key_Tab:
            self.show_info()
        elif k == Qt.Key.Key_Up:
            self.set_volume(self.player.volume + 5)
        elif k == Qt.Key.Key_Down:
            self.set_volume(self.player.volume - 5)
        else:
            super().keyPressEvent(e)
            return
        e.accept()

    # ---------------------------------------------------------------- 選單
    def show_context_menu(self, pos):
        m = QMenu(self)
        m.addAction("播放" if self.player.paused else "暫停", self.toggle_pause).setShortcut("Space")
        m.addAction("開啟檔案…", self.open_dialog).setShortcut("Ctrl+O")
        m.addAction("開啟資料夾…", self.open_folder)
        m.addSeparator()
        m.addMenu(self._audio_menu(m))
        m.addMenu(self._subtitle_menu(m))
        m.addMenu(self._view_menu(m))
        m.addSeparator()
        m.addAction("偏好設定…", self.open_settings).setShortcut("F5")
        m.addAction("影片資訊", self.show_info).setShortcut("Tab")
        m.exec(pos)

    def show_subtitle_menu(self, pos, above=False):
        m = self._subtitle_menu(self)
        if above:
            pos = QPoint(pos.x(), pos.y() - m.sizeHint().height())
        m.exec(pos)

    def _audio_menu(self, parent):
        m = QMenu("音訊", parent)
        tracks = self.player.audio_tracks()
        g = QActionGroup(m)
        for t in tracks:
            name = t.get("title") or t.get("lang") or f"音軌 {t.get('id')}"
            a = m.addAction(name, lambda tid=t.get("id"): self.player.set_audio_track(tid))
            a.setCheckable(True)
            a.setChecked(bool(t.get("selected")))
            g.addAction(a)
        if not tracks:
            m.addAction("（沒有音軌）").setEnabled(False)
        m.addSeparator()
        m.addAction("音量 +5", lambda: self.set_volume(self.player.volume + 5)).setShortcut("Up")
        m.addAction("音量 -5", lambda: self.set_volume(self.player.volume - 5)).setShortcut("Down")
        m.addAction("靜音", self.toggle_mute)
        return m

    def _view_menu(self, parent):
        m = QMenu("畫面", parent)
        m.addAction("全螢幕", self.toggle_fullscreen).setShortcut("F")
        a = m.addAction("視窗置頂", self.toggle_on_top)
        a.setCheckable(True)
        a.setChecked(bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        a = m.addAction("側欄", self.toggle_panel)
        a.setShortcut("Ctrl+L")
        a.setCheckable(True)
        a.setChecked(self.dock.isVisible())
        return m

    def _subtitle_menu(self, parent):
        m = QMenu("字幕", parent)
        s = self.orch.active
        status = {it["lang"]: it for it in self.orch.track_status()} if s else {}
        m.addSection("主字幕")
        g1 = QActionGroup(m)
        langs = [l for l in (s.tracks if s else {}) if l != SRC]
        for lang in langs:
            pct = int(status.get(lang, {}).get("progress", 0) * 100)
            a = m.addAction(f"{lang_display(lang)}\t{pct}%",
                            lambda l=lang: self.orch.set_role(l, "main"))
            a.setCheckable(True)
            a.setChecked(s.tracks.get(lang) == "main")
            g1.addAction(a)
        m.addSeparator()
        m.addSection("副字幕")
        g2 = QActionGroup(m)
        locked = s.lang.locked if s else None
        src_name = f"{lang_display(locked)}（原文）" if locked and locked in MT_LANGS else "原文"
        a = m.addAction(src_name, lambda: self.orch.set_role(SRC, "sub"))
        a.setCheckable(True)
        a.setChecked(bool(s) and s.tracks.get(SRC) == "sub")
        g2.addAction(a)
        for lang in langs:
            if s.tracks.get(lang) == "main":
                continue
            a = m.addAction(lang_display(lang), lambda l=lang: self.orch.set_role(l, "sub"))
            a.setCheckable(True)
            a.setChecked(s.tracks.get(lang) == "sub")
            g2.addAction(a)
        off = m.addAction("關閉", self._sub_off)
        off.setCheckable(True)
        off.setChecked(bool(s) and not s.role_lang("sub"))
        g2.addAction(off)
        m.addSeparator()
        add = m.addMenu("新增翻譯語言")
        for code, (name, _) in MT_LANGS.items():
            a = add.addAction(name, lambda c=code: self.orch.add_language(c, "hidden"))
            a.setEnabled(bool(s) and code not in s.tracks)
        m.addAction("匯出字幕（SRT / ASS）…", self.export_dialog)
        m.addAction("顯示 / 隱藏字幕", self.toggle_subs).setShortcut("S")
        if not s:
            for a in m.actions():
                if a.text().startswith(("匯出",)):
                    a.setEnabled(False)
        return m

    def _sub_off(self):
        s = self.orch.active
        lang = s.role_lang("sub") if s else None
        if lang:
            self.orch.set_role(lang, "hidden")

    # ---------------------------------------------------------------- 對話框
    def open_settings(self):
        SettingsDialog(self, self).exec()

    def show_info(self):
        s = self.orch.active
        if not s:
            return
        lines = [Path(s.path).name, self.player.video_info(),
                 f"來源語言：{lang_display(s.lang.locked)}（{'已鎖定' if s.lang.locked else '偵測中'}）",
                 f"字幕行：{len(s.lines)}　模型：{self.ctx.model_label()}",
                 f"video_id：{s.vid[:12]}"]
        self.player.show_text("\n".join(l for l in lines if l), 4000)

    def edit_translation(self, ln, lang: str | None = None):
        lang = lang or self.main_lang()
        cur = self.orch.text_of(ln.id, lang) if lang != SRC else ln.text
        text, ok = QInputDialog.getMultiLineText(
            self, "編輯字幕", f"{fmt_time(ln.start)}　{ln.text}\n\n{lang_display(lang)}：", cur)
        if ok and text.strip():
            self.orch.set_manual_translation(ln.id, lang, text.strip())

    def export_dialog(self):
        s = self.orch.active
        if not s:
            return
        d = QDialog(self)
        d.setWindowTitle("匯出字幕")
        f = QFormLayout(d)
        track = QComboBox()
        track.addItem("原文", SRC)
        for l in s.tracks:
            if l != SRC:
                track.addItem(lang_display(l), l)
        track.addItem("雙語（主 + 副）", "__bi__")
        fmt = QComboBox()
        for k in ("srt", "ass", "vtt"):
            fmt.addItem(k.upper(), k)
        f.addRow("字幕軌", track)
        f.addRow("格式", fmt)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        f.addRow(bb)
        track.currentIndexChanged.connect(
            lambda: (fmt.setCurrentIndex(1), fmt.setEnabled(False)) if track.currentData() ==
            "__bi__" else fmt.setEnabled(True))
        if not d.exec():
            return
        lang, kind = track.currentData(), fmt.currentData()
        tag = "bilingual" if lang == "__bi__" else lang
        default = str(Path(s.path).with_suffix(f".{tag}.{kind}"))
        path, _ = QFileDialog.getSaveFileName(self, "匯出字幕", default)
        if path:
            self._export(path, lang, kind)
            self.toast(f"已匯出：{Path(path).name}")

    def _cues(self, lang):
        s = self.orch.active
        return [(l.start, l.end, self.orch.text_of(l.id, lang) if lang != SRC else l.text)
                for l in s.lines]

    def _export(self, path, lang, kind):
        st = self.settings
        style = dict(main_font=st.main_font, main_size=int(st.main_size * 1.5),
                     main_color=st.main_color, sub_font=st.sub_font,
                     sub_size=int(st.sub_size * 1.5), sub_color=st.sub_color, outline=st.outline)
        if lang == "__bi__":
            main = self.main_lang()
            sub = self.orch.active.role_lang("sub") or SRC
            export.write(path, "ass", self._cues(main), self._cues(sub), **style)
        else:
            export.write(path, kind, self._cues(lang), **(style if kind == "ass" else {}))

    def toast(self, text: str):
        self.player.show_text(text, 2500)

    # ---------------------------------------------------------------- 設定
    def apply_settings(self, new: Settings):
        old = Settings(**{f.name: getattr(self.settings, f.name) for f in fields(Settings)})
        for f in fields(Settings):                 # 就地更新：Orchestrator 共用同一個物件
            setattr(self.settings, f.name, getattr(new, f.name))
        self.settings.save()
        self.policy.wait = self.settings.wait_when_behind
        if old.hwdec != new.hwdec:
            self.player.set_hwdec(new.hwdec)
        if old.src_lang != new.src_lang and self.orch.active:
            self.orch.set_source_language(new.src_lang)
        self.ctx.apply_engine_settings(old, self.settings)   # F6.6：保留播放位置與快取
        self.player.set_overlay(OVERLAY_SUBS, "")
        self._update_model_label()
        self.panel.transcript.reload()

    def recompute_asr(self):
        if QMessageBox.question(self, "PolySub", "清除本片的辨識結果並用目前的模型重算？\n"
                                "（人工修正的行會保留）") == QMessageBox.StandardButton.Yes:
            self.orch.recompute_asr()
            self.ctx.runner.wake()

    def restart_proc(self, which: str):
        self.ctx.restart(which)

    def procs_state(self) -> dict:
        return self.ctx.procs_state()

    def proc_pids(self) -> dict:
        return self.ctx.pids()

    # ---------------------------------------------------------------- 狀態更新
    def main_lang(self) -> str:
        s = self.orch.active
        return (s.role_lang("main") if s else None) or self.settings.default_main

    def _preview_at(self, t: float) -> str:
        m, sub, _ = self.orch.display(t)
        return "\n".join(x for x in (m, sub) if x)

    def _on_orch_update(self, vid: str, what: str):
        s = self.orch.active
        if what == "opened" and s:
            if self._pending_start:
                self.seek(self._pending_start)
                self._pending_start = None
            self.panel.glossary.reload()
            self.panel.transcript.reload()
        elif what in ("asr", "tracks", "lang", "edit") and s and vid == s.vid:
            if what == "asr" or what == "tracks":
                self.panel.transcript.reload()
            else:
                self.panel.transcript.refresh_visible()
        elif what == "mt" and s and vid == s.vid:
            self.panel.transcript.refresh_visible()
        self._update_chips()

    def _update_chips(self):
        s = self.orch.active
        main = self.main_lang()
        sub = s.role_lang("sub") if s else self.settings.default_sub
        self.osc.chip_main.setText(f"主 {lang_short(main)}")
        if sub == SRC and s and s.lang.locked:
            self.osc.chip_sub.setText(f"副 {lang_display(s.lang.locked)}")
        else:
            self.osc.chip_sub.setText(f"副 {lang_short(sub) if sub else '關閉'}")

    def _update_model_label(self):
        self.osc.model.setText(self.ctx.model_label())

    def _sub_style(self) -> SubStyle:
        st = self.settings
        fs = self.isFullScreen()
        return SubStyle(st.main_font, st.fs_main_size if fs else st.main_size, st.main_color,
                        st.sub_font, st.fs_sub_size if fs else st.sub_size, st.sub_color,
                        st.outline, st.fs_bottom_margin if fs else st.bottom_margin)

    def tick(self):
        """每 50 ms：同步播放點、緩衝暫停、更新 OSD 字幕。"""
        t = self.player.time_pos
        s = self.orch.active
        if t is None or not s or self.current_path is None:
            return
        now = time.monotonic()
        dur = self.player.duration
        if dur and (not s.duration or abs(s.duration - dur) > 0.5):
            self.orch.set_duration(dur)
            self.title.info.setText(self.player.video_info())
        # 偵測外部跳轉（例如鍵盤以外的 mpv 操作）
        if self._last_t is not None and now > self._expect_seek_until:
            expected = self._last_t + (0 if self.player.paused else (now - self._last_tick) * 4)
            if t < self._last_t - 1.0 or t > expected + 2.0:
                self.orch.seek(t)
                self.ctx.runner.wake()
        self._last_t, self._last_tick = t, now
        self.orch.set_playhead(t)

        lead = self.orch.lead()
        at_end = bool(dur) and t >= dur - 0.5
        waiting = self.policy.update(lead, at_end)
        if self.user_override:
            if not waiting:
                self.user_override = False
            waiting = False
        if waiting and not self.player.paused:
            self.player.set_pause(True)
            self.auto_paused = True
        elif not waiting and self.auto_paused:
            self.auto_paused = False
            self.player.set_pause(False)

        w, h = max(1, self.host.width()), max(1, self.host.height())
        main, sub, _ = self.orch.display(t)
        if not self.subs_visible:
            main = sub = ""
        if not self.sub_visible:
            sub = ""
        push = Osc.H + 4 if (self.osc.isVisible() and not self.isFullScreen()) else 0
        self.player.set_overlay(OVERLAY_SUBS,
                                subtitle_events(main, sub, w, h, self._sub_style(), push))

        if waiting:
            badge = "字幕處理中…"
        else:
            running = self.orch.scheduler.running
            extra = ""
            if running and running.kind == "mt" and running.video_id == s.vid:
                extra = f" · 翻譯 {lang_short(running.lang)}"
            elif running and running.kind == "asr" and running.video_id == s.vid:
                extra = " · 辨識"
            badge = ("字幕已完成" if lead == INF else f"字幕領先 {fmt_time(max(0, lead))}") + extra
        top = (TitleBar.H + 10) if self.title.isVisible() else 14
        alpha = 0.45 if (self.isFullScreen() and not self.osc.isVisible()) else 1.0
        self.player.set_overlay(OVERLAY_BADGE, badge_event(badge, w, top, alpha))

        if self.isFullScreen() and self.settings.fullscreen_progress_bar and \
                not self.osc.isVisible() and dur:
            main_cov = s.mt_coverage(self.main_lang())
            bar = progress_bar_events(t / dur, main_cov.covered_until(t, 0.3) / dur, w, h)
        else:
            bar = ""
        self.player.set_overlay(OVERLAY_BAR, bar)

        if self.dock.isVisible():
            self.panel.transcript.set_time(t)
        if now - self._last_tl > 0.25:
            self._last_tl = now
            tl = self.osc.timeline
            if not tl.dragging:
                tl.set_state(dur or 0, t, s.asr.intervals(),
                             s.mt_coverage(self.main_lang()).intervals())
            self.osc.cur.setText(fmt_time(t, force_hours=bool(dur and dur >= 3600)))
            self.osc.total.setText(fmt_time(dur, force_hours=bool(dur and dur >= 3600)))
            self.osc.b_play.setIcon(icon("play" if self.player.paused else "pause"))

    def slow_tick(self):
        s = self.orch.active
        if not s:
            return
        self.panel.tracks.update_status(self.orch.track_status())
        # F2.5：主字幕完成後自動寫 sidecar
        if self.settings.sidecar_auto and s.vid not in self._sidecar_done and s.duration and \
                s.progress(self.main_lang()) >= 0.995:
            self._sidecar_done.add(s.vid)
            kind = self.settings.sidecar_format
            lang = "__bi__" if kind == "ass" else self.main_lang()
            tag = "bilingual" if lang == "__bi__" else lang
            try:
                self._export(str(Path(s.path).with_suffix(f".{tag}.{kind}")), lang, kind)
            except OSError as e:
                log.warning("sidecar 寫入失敗：%s", e)
        if int(time.monotonic()) % 30 == 0:
            self.orch.flush_coverage()

    # ---------------------------------------------------------------- 結束
    def closeEvent(self, e):
        self.tick_timer.stop()
        self.slow_timer.stop()
        self.title.close()
        self.osc.close()
        try:
            self.orch.close()
        except Exception:  # noqa: BLE001
            pass
        self.player.shutdown()
        self.ctx.shutdown()
        super().closeEvent(e)

