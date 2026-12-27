"""Phase 0-4：libmpv 嵌入 PyQt6 的手動檢查。

    python tests\\phase0\\mpv_check.py samples\\_ui_test\\testsrc_3min.mkv

會依序：播放 → 顯示兩行 ASS（osd-overlay）→ 3 秒後全螢幕 → 6 秒後回到視窗 → 印出 hwdec 狀態。
請目視確認：硬體解碼（hwdec-current 不是 no）、全螢幕前後字幕都在、高 DPI 下字幕大小正確、
頂層半透明疊加視窗（測試用的灰色條）有蓋在影片上面。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow, QWidget  # noqa: E402

from app.core.osd import SubStyle, subtitle_events  # noqa: E402
from app.player.mpv_player import OVERLAY_SUBS, MpvWidget  # noqa: E402


def main():
    import locale
    app = QApplication(sys.argv)
    locale.setlocale(locale.LC_NUMERIC, "C")
    win = QMainWindow()
    win.resize(1280, 720)
    player = MpvWidget(win)
    win.setCentralWidget(player)
    overlay = QWidget(win, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    overlay.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    lab = QLabel("疊加層測試（應該看得到、半透明）", overlay)
    lab.setStyleSheet("background: rgba(10,12,16,200); color: white; padding: 8px;")
    lab.adjustSize()
    win.show()
    player.load(sys.argv[1])

    def subs():
        ass = subtitle_events("這座橋是一百年前蓋的。", "この橋は百年前に建てられたんです。",
                              player.width(), player.height(), SubStyle())
        player.set_overlay(OVERLAY_SUBS, ass)
        g = win.geometry()
        overlay.setGeometry(g.x(), g.y() + g.height() - 60, g.width(), 60)
        overlay.show()

    def report():
        m = player.m
        print("hwdec-current:", m.hwdec_current, "vo:", m.current_vo, "dpr:",
              win.devicePixelRatioF(), "size:", player.width(), player.height())

    t = QTimer()
    t.timeout.connect(subs)
    t.start(200)
    QTimer.singleShot(3000, win.showFullScreen)
    QTimer.singleShot(6000, win.showNormal)
    QTimer.singleShot(7000, report)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
