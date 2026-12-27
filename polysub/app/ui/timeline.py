"""三層時間軸（04 §1）：已播放、主字幕已翻譯、已辨識；滑鼠移上去預覽該時間的字幕。"""
from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QToolTip, QWidget

from ..core.util import fmt_time
from . import theme


class Timeline(QWidget):
    seekRequested = pyqtSignal(float)

    BAR_H = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(16)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.duration = 0.0
        self.position = 0.0
        self.recognized: list[tuple[float, float]] = []
        self.translated: list[tuple[float, float]] = []
        self.preview: Callable[[float], str] | None = None
        self._hover: float | None = None
        self._drag = False

    def set_state(self, duration, position, recognized, translated):
        self.duration = duration or 0.0
        self.position = position or 0.0
        self.recognized = recognized
        self.translated = translated
        self.update()

    def _x(self, t: float) -> float:
        return 0 if self.duration <= 0 else t / self.duration * self.width()

    def _t(self, x: float) -> float:
        return max(0.0, min(self.duration, x / max(1, self.width()) * self.duration))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h = self.BAR_H + (2 if self._hover is not None else 0)
        y = (self.height() - h) / 2
        r = QRectF(0, y, self.width(), h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TL_BASE))
        p.drawRoundedRect(r, 2, 2)
        for ivs, color in ((self.recognized, theme.TL_RECOGNIZED),
                           (self.translated, theme.TL_TRANSLATED)):
            p.setBrush(QColor(color))
            for a, b in ivs:
                p.drawRect(QRectF(self._x(a), y, max(1.0, self._x(b) - self._x(a)), h))
        p.setBrush(QColor(theme.TL_PLAYED))
        p.drawRoundedRect(QRectF(0, y, self._x(self.position), h), 2, 2)
        if self._hover is not None or self._drag:
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(QPointF(self._x(self.position), self.height() / 2), 5, 5)
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.duration > 0:
            self._drag = True
            self.position = self._t(e.position().x())
            self.update()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self._hover = self._t(x)
        if self._drag:
            self.position = self._hover
        if self.duration > 0:
            text = fmt_time(self._hover)
            if self.preview:
                sub = self.preview(self._hover)
                if sub:
                    text += "\n" + sub
            QToolTip.showText(e.globalPosition().toPoint(), text, self)
        self.update()

    def mouseReleaseEvent(self, e):
        if self._drag and e.button() == Qt.MouseButton.LeftButton:
            self._drag = False
            self.seekRequested.emit(self._t(e.position().x()))

    def leaveEvent(self, _e):
        self._hover = None
        QToolTip.hideText()
        self.update()

    @property
    def dragging(self) -> bool:
        return self._drag
