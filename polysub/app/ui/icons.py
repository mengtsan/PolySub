"""向量播放器圖示（不用 emoji，04 §5）：用 QPainter 畫成 QIcon。"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_cache: dict[str, QIcon] = {}


def icon(name: str, color: str = "#E8EBF2", size: int = 32) -> QIcon:
    key = f"{name}:{color}:{size}"
    if key in _cache:
        return _cache[key]
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(color)
    pen = QPen(c, size / 14, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
               Qt.PenJoinStyle.RoundJoin)
    s = size
    u = s / 16.0

    def tri(x0, y0, x1, y1, x2, y2):
        path = QPainterPath(QPointF(x0 * u, y0 * u))
        path.lineTo(x1 * u, y1 * u)
        path.lineTo(x2 * u, y2 * u)
        path.closeSubpath()
        p.fillPath(path, c)

    def rect(x, y, w, h):
        p.fillRect(QRectF(x * u, y * u, w * u, h * u), c)

    p.setPen(pen)
    if name == "play":
        tri(4.5, 3, 13, 8, 4.5, 13)
    elif name == "pause":
        rect(4, 3, 3, 10)
        rect(9, 3, 3, 10)
    elif name == "stop":
        rect(4, 4, 8, 8)
    elif name == "prev":
        rect(3, 3.5, 1.8, 9)
        tri(13, 3.5, 5.5, 8, 13, 12.5)
    elif name == "next":
        rect(11.2, 3.5, 1.8, 9)
        tri(3, 3.5, 10.5, 8, 3, 12.5)
    elif name == "volume":
        path = QPainterPath(QPointF(2 * u, 6 * u))
        for x, y in ((5, 6), (9, 3), (9, 13), (5, 10), (2, 10)):
            path.lineTo(x * u, y * u)
        path.closeSubpath()
        p.fillPath(path, c)
        p.drawArc(QRectF(7 * u, 5 * u, 5 * u, 6 * u), -60 * 16, 120 * 16)
        p.drawArc(QRectF(7 * u, 3 * u, 7.5 * u, 10 * u), -60 * 16, 120 * 16)
    elif name == "mute":
        path = QPainterPath(QPointF(2 * u, 6 * u))
        for x, y in ((5, 6), (9, 3), (9, 13), (5, 10), (2, 10)):
            path.lineTo(x * u, y * u)
        path.closeSubpath()
        p.fillPath(path, c)
        p.drawLine(QPointF(11 * u, 6 * u), QPointF(14.5 * u, 10 * u))
        p.drawLine(QPointF(14.5 * u, 6 * u), QPointF(11 * u, 10 * u))
    elif name == "settings":
        p.drawEllipse(QPointF(8 * u, 8 * u), 2.2 * u, 2.2 * u)
        import math
        for k in range(8):
            a = k * math.pi / 4
            p.drawLine(QPointF((8 + 4 * math.cos(a)) * u, (8 + 4 * math.sin(a)) * u),
                       QPointF((8 + 5.8 * math.cos(a)) * u, (8 + 5.8 * math.sin(a)) * u))
        p.drawEllipse(QPointF(8 * u, 8 * u), 4.2 * u, 4.2 * u)
    elif name == "panel":
        p.drawRoundedRect(QRectF(2 * u, 3 * u, 12 * u, 10 * u), u, u)
        rect(10, 3, 1.2, 10)
    elif name == "fullscreen":
        for (x0, y0, x1, y1, x2, y2) in ((2, 6, 2, 2, 6, 2), (10, 2, 14, 2, 14, 6),
                                         (14, 10, 14, 14, 10, 14), (6, 14, 2, 14, 2, 10)):
            path = QPainterPath(QPointF(x0 * u, y0 * u))
            path.lineTo(x1 * u, y1 * u)
            path.lineTo(x2 * u, y2 * u)
            p.drawPath(path)
    elif name == "pin":
        p.drawLine(QPointF(8 * u, 10 * u), QPointF(8 * u, 14.5 * u))
        p.drawRoundedRect(QRectF(5 * u, 2 * u, 6 * u, 5 * u), u, u)
        p.drawLine(QPointF(3.5 * u, 10 * u), QPointF(12.5 * u, 10 * u))
        p.drawLine(QPointF(6 * u, 7 * u), QPointF(5 * u, 10 * u))
        p.drawLine(QPointF(10 * u, 7 * u), QPointF(11 * u, 10 * u))
    elif name == "min":
        p.drawLine(QPointF(4 * u, 8.5 * u), QPointF(12 * u, 8.5 * u))
    elif name == "max":
        p.drawRect(QRectF(4 * u, 4 * u, 8 * u, 8 * u))
    elif name == "restore":
        p.drawRect(QRectF(4 * u, 6 * u, 6 * u, 6 * u))
        p.drawPolyline([QPointF(6 * u, 6 * u), QPointF(6 * u, 4 * u), QPointF(12 * u, 4 * u),
                        QPointF(12 * u, 10 * u), QPointF(10 * u, 10 * u)])
    elif name == "close":
        p.drawLine(QPointF(4.5 * u, 4.5 * u), QPointF(11.5 * u, 11.5 * u))
        p.drawLine(QPointF(11.5 * u, 4.5 * u), QPointF(4.5 * u, 11.5 * u))
    p.end()
    ic = QIcon(pm)
    _cache[key] = ic
    return ic
