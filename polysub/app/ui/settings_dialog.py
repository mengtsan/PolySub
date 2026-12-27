"""偏好設定對話框（04 §3）：900×620，左側分類樹、右側群組框，底部「預設值｜確定、取消、套用」。"""
from __future__ import annotations

import copy
from dataclasses import fields

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog,
                             QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                             QLabel, QLineEdit, QPushButton, QRadioButton, QSpinBox,
                             QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QFontComboBox)

from ..config import ASR_MODELS, MT_LANGS, MT_MODELS, SRC, TRANSCRIBE_LANGS, Settings, lang_display
from ..core.scheduler import PRIORITY_NAMES
from .vram import vram_report


def _page(*groups) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(16, 8, 16, 8)
    for g in groups:
        lay.addWidget(g)
    lay.addStretch(1)
    return w


def _group(title: str) -> tuple[QGroupBox, QFormLayout]:
    g = QGroupBox(title)
    f = QFormLayout(g)
    f.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
    f.setHorizontalSpacing(14)
    f.setVerticalSpacing(8)
    return g, f


class Dot(QLabel):
    def set_state(self, state: str, text: str):
        color = {"running": "#4CC38A", "starting": "#E5B454", "error": "#E5484D"}.get(state,
                                                                                    "#5D6579")
        self.setText(f'<span style="color:{color}">●</span> {text}')


class SubtitlePreview(QWidget):
    def __init__(self, st: Settings):
        super().__init__()
        self.st = st
        self.setMinimumHeight(120)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0B0D12"))
        for text, font, size, color, dy in (
                ("這座橋是一百年前蓋的。", self.st.main_font, self.st.main_size,
                 self.st.main_color, self.st.sub_size + 22),
                ("この橋は百年前に建てられたんです。", self.st.sub_font, self.st.sub_size,
                 self.st.sub_color, 12)):
            f = QFont(font)
            f.setPixelSize(int(size * 0.7))
            f.setBold(True)
            p.setFont(f)
            r = self.rect().adjusted(0, 0, 0, -dy)
            p.setPen(QColor("#000000"))
            for ox, oy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                p.drawText(r.translated(ox, oy), Qt.AlignmentFlag.AlignHCenter |
                           Qt.AlignmentFlag.AlignBottom, text)
            p.setPen(QColor(color))
            p.drawText(r, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, text)
        p.end()


class SettingsDialog(QDialog):
    PAGES = ["一般", "播放", "字幕外觀", "辨識與翻譯", "字幕軌預設", "詞彙表", "GPU 與佇列",
             "字幕快取與匯出", "快捷鍵"]

    def __init__(self, ctl, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("偏好設定")
        self.resize(900, 620)
        self.setSizeGripEnabled(True)
        self.st = copy.deepcopy(ctl.settings)
        self.binders: list = []

        root = QVBoxLayout(self)
        split = QSplitter()
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setFixedWidth(180)
        self.stack = QStackedWidget()
        split.addWidget(self.tree)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

        builders = {
            "一般": self._general, "播放": self._playback, "字幕外觀": self._appearance,
            "辨識與翻譯": self._engines, "字幕軌預設": self._track_defaults,
            "詞彙表": self._glossary, "GPU 與佇列": self._gpu, "字幕快取與匯出": self._cache,
            "快捷鍵": self._shortcuts}
        engines_item = None
        for name in self.PAGES:
            if name in ("字幕軌預設", "詞彙表"):
                it = QTreeWidgetItem(engines_item, [name])
            else:
                it = QTreeWidgetItem(self.tree, [name])
            if name == "辨識與翻譯":
                engines_item = it
            it.setData(0, Qt.ItemDataRole.UserRole, self.stack.count())
            self.stack.addWidget(builders[name]())
        self.tree.expandAll()
        self.tree.currentItemChanged.connect(
            lambda it, _: it and self.stack.setCurrentIndex(it.data(0, Qt.ItemDataRole.UserRole)))
        self.tree.setCurrentItem(engines_item)

        btns = QHBoxLayout()
        b_def = QPushButton("預設值")
        b_def.clicked.connect(self._defaults)
        b_ok, b_cancel, b_apply = QPushButton("確定"), QPushButton("取消"), QPushButton("套用")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self._ok)
        b_cancel.clicked.connect(self.reject)
        b_apply.clicked.connect(self._apply)
        btns.addWidget(b_def)
        btns.addStretch(1)
        for b in (b_ok, b_cancel, b_apply):
            btns.addWidget(b)
        root.addLayout(btns)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_live)
        self._timer.start(1000)
        self._refresh_live()

    # ---------------------------------------------------------------- 綁定工具
    def _check(self, key, text):
        w = QCheckBox(text)
        w.setChecked(bool(getattr(self.st, key)))
        w.toggled.connect(lambda v: setattr(self.st, key, v))
        self.binders.append(lambda: w.setChecked(bool(getattr(self.st, key))))
        return w

    def _combo(self, key, options: dict):
        w = QComboBox()
        for k, v in options.items():
            w.addItem(v, k)
        w.setCurrentIndex(max(0, w.findData(getattr(self.st, key))))
        w.currentIndexChanged.connect(lambda _: setattr(self.st, key, w.currentData()))
        self.binders.append(lambda: w.setCurrentIndex(max(0, w.findData(getattr(self.st, key)))))
        return w

    def _spin(self, key, lo, hi, step=1, suffix=""):
        w = QDoubleSpinBox() if isinstance(getattr(self.st, key), float) else QSpinBox()
        w.setRange(lo, hi)
        w.setSingleStep(step)
        w.setSuffix(suffix)
        w.setValue(getattr(self.st, key))
        w.valueChanged.connect(lambda v: (setattr(self.st, key, v), self._preview_update()))
        self.binders.append(lambda: w.setValue(getattr(self.st, key)))
        return w

    def _color(self, key):
        b = QPushButton()

        def paint():
            b.setText(getattr(self.st, key))
            b.setStyleSheet(f"background:{getattr(self.st, key)}; color:#000;")

        def pick():
            c = QColorDialog.getColor(QColor(getattr(self.st, key)), self)
            if c.isValid():
                setattr(self.st, key, c.name().upper())
                paint()
                self._preview_update()
        b.clicked.connect(pick)
        paint()
        self.binders.append(paint)
        return b

    def _font(self, key):
        w = QFontComboBox()
        w.setCurrentFont(QFont(getattr(self.st, key)))
        w.currentFontChanged.connect(lambda f: (setattr(self.st, key, f.family()),
                                                self._preview_update()))
        return w

    def _preview_update(self):
        if hasattr(self, "preview"):
            self.preview.update()

    # ---------------------------------------------------------------- 頁面
    def _general(self):
        g, f = _group("一般")
        f.addRow("介面語言", QLabel("繁體中文"))
        f.addRow("快取位置", QLabel(str(self.ctl.cache.path)))
        return _page(g)

    def _playback(self):
        g, f = _group("播放")
        f.addRow("硬體解碼", self._combo("hwdec", {"auto-safe": "自動（建議）", "d3d11va": "D3D11VA",
                                              "nvdec": "NVDEC", "no": "關閉"}))
        f.addRow("全螢幕", self._check("fullscreen_progress_bar", "底部顯示 4 px 細進度條"))
        return _page(g)

    def _appearance(self):
        g1, f1 = _group("主字幕")
        f1.addRow("字體", self._font("main_font"))
        f1.addRow("字級", self._spin("main_size", 12, 96, suffix=" px"))
        f1.addRow("全螢幕字級", self._spin("fs_main_size", 12, 120, suffix=" px"))
        f1.addRow("顏色", self._color("main_color"))
        g2, f2 = _group("副字幕")
        f2.addRow("字體", self._font("sub_font"))
        f2.addRow("字級", self._spin("sub_size", 10, 72, suffix=" px"))
        f2.addRow("全螢幕字級", self._spin("fs_sub_size", 10, 96, suffix=" px"))
        f2.addRow("顏色", self._color("sub_color"))
        g3, f3 = _group("邊框與位置")
        f3.addRow("邊框", self._spin("outline", 0.0, 8.0, 0.5, " px"))
        f3.addRow("距離底部", self._spin("bottom_margin", 0, 300, suffix=" px"))
        f3.addRow("全螢幕距離底部", self._spin("fs_bottom_margin", 0, 400, suffix=" px"))
        self.preview = SubtitlePreview(self.st)
        g4 = QGroupBox("預覽")
        QVBoxLayout(g4).addWidget(self.preview)
        return _page(g1, g2, g3, g4)

    def _engines(self):
        s = self.ctl.orch.active
        g1, f1 = _group("語音辨識（ASR）")
        f1.addRow("模型", self._combo("asr_model", {k: v for k, v in ASR_MODELS.items()
                                                  if k != "qwen3-asr-1.7b"}))
        src_opts = {None: "自動偵測後鎖定"}
        src_opts.update({k: lang_display(k) if k in MT_LANGS else k
                         for k in sorted(TRANSCRIBE_LANGS)})
        row = QHBoxLayout()
        row.addWidget(self._combo("src_lang", src_opts))
        locked = s.lang.locked if s else None
        self.lang_result = QLabel(
            f"本片：{lang_display(locked)}（{'已鎖定' if locked else '偵測中'}）" if s else "")
        self.lang_result.setObjectName("Secondary")
        row.addWidget(self.lang_result)
        row.addStretch(1)
        wrap = QWidget()
        wrap.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        f1.addRow("來源語言", wrap)
        mode = QWidget()
        ml = QHBoxLayout(mode)
        ml.setContentsMargins(0, 0, 0, 0)
        r1, r2 = QRadioButton("逐字（保留語氣詞）"), QRadioButton("clean（去贅詞）")
        (r1 if self.st.transcript_mode == "verbatim" else r2).setChecked(True)
        grp = QButtonGroup(mode)
        grp.addButton(r1)
        grp.addButton(r2)
        r1.toggled.connect(lambda v: setattr(self.st, "transcript_mode",
                                             "verbatim" if v else "clean"))
        ml.addWidget(r1)
        ml.addWidget(r2)
        ml.addStretch(1)
        f1.addRow("輸出模式", mode)
        f1.addRow("前處理", self._check("voice_filter", "人聲強化濾鏡（高低通 + 降噪 + 動態音量）"))
        f1.addRow("備援", self._check("asr_fallback", "來源語言不支援時改用 Qwen3-ASR 1.7B"))
        recompute = QPushButton("用新模型重算本片…")
        recompute.clicked.connect(self.ctl.recompute_asr)
        f1.addRow("", recompute)

        g2, f2 = _group("翻譯（MT）")
        f2.addRow("模型", self._combo("mt_model", {k: v[0] for k, v in MT_MODELS.items()}))
        b = QWidget()
        bl = QHBoxLayout(b)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self._spin("mt_batch", 1, 40))
        hint = QLabel(f"另附前文 {self.st.mt_context} 行作為上下文")
        hint.setObjectName("Secondary")
        bl.addWidget(hint)
        bl.addStretch(1)
        f2.addRow("每批行數", b)
        f2.addRow("溫度", self._spin("mt_temperature", 0.0, 1.5, 0.05))
        f2.addRow("其他語言", self._check("background_other_langs",
                                       "主字幕領先 10 分鐘後，背景補翻其他字幕軌"))
        f2.addRow("繁體中文", self._check("taiwan_terms", "使用台灣用語"))

        g3, f3 = _group("字幕跟不上時")
        beh = QWidget()
        hl = QHBoxLayout(beh)
        hl.setContentsMargins(0, 0, 0, 0)
        w1, w2 = QRadioButton("暫停等待，領先 5 秒後續播"), QRadioButton("不暫停，先顯示原文")
        (w1 if self.st.wait_when_behind else w2).setChecked(True)
        g = QButtonGroup(beh)
        g.addButton(w1)
        g.addButton(w2)
        w1.toggled.connect(lambda v: setattr(self.st, "wait_when_behind", v))
        hl.addWidget(w1)
        hl.addWidget(w2)
        hl.addStretch(1)
        f3.addRow("行為", beh)

        g4 = QGroupBox("子行程")
        h = QHBoxLayout(g4)
        self.dot_asr, self.dot_mt = Dot(), Dot()
        h.addWidget(self.dot_asr)
        h.addSpacing(16)
        h.addWidget(self.dot_mt)
        h.addStretch(1)
        note = QLabel("VRAM 實測值顯示於「GPU 與佇列」")
        note.setObjectName("Secondary")
        h.addWidget(note)
        return _page(g1, g2, g3, g4)

    def _track_defaults(self):
        g, f = _group("新影片的字幕軌")
        langs = {k: v[0] for k, v in MT_LANGS.items()}
        f.addRow("主字幕", self._combo("default_main", langs))
        f.addRow("副字幕", self._combo("default_sub", {SRC: "原文", "": "關閉", **langs}))
        f.addRow("同時最多處理", self._spin("max_active_tracks", 1, 8, suffix=" 條翻譯軌"))
        return _page(g)

    def _glossary(self):
        g = QGroupBox("詞彙表")
        lay = QVBoxLayout(g)
        lay.addWidget(QLabel("詞彙表在側欄的「詞彙表」分頁編輯（Ctrl+L）。\n"
                             "範圍可以是本片，或同一資料夾的整個系列；翻譯時自動注入提示詞。"))
        b = QPushButton("開啟側欄詞彙表")
        b.clicked.connect(lambda: (self.ctl.show_panel_tab(2), self.accept()))
        lay.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        return _page(g)

    def _gpu(self):
        g1 = QGroupBox("VRAM（NVML 實測）")
        v = QVBoxLayout(g1)
        self.vram_label = QLabel("…")
        self.vram_label.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.vram_label)
        g2 = QGroupBox("GPU 工作佇列（同一時間只執行一個）")
        q = QVBoxLayout(g2)
        self.queue = QTableWidget(0, 3)
        self.queue.setHorizontalHeaderLabels(["", "等級", "內容"])
        self.queue.verticalHeader().setVisible(False)
        self.queue.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.queue.setMinimumHeight(220)
        q.addWidget(self.queue)
        g3 = QGroupBox("子行程")
        h = QHBoxLayout(g3)
        self.dot_asr2, self.dot_mt2 = Dot(), Dot()
        ra, rm = QPushButton("重啟 asr-worker"), QPushButton("重啟 mt-server")
        ra.clicked.connect(lambda: self.ctl.restart_proc("asr"))
        rm.clicked.connect(lambda: self.ctl.restart_proc("mt"))
        for w in (self.dot_asr2, ra, self.dot_mt2, rm):
            h.addWidget(w)
        h.addStretch(1)
        self.err = QLabel("")
        self.err.setObjectName("Secondary")
        self.err.setWordWrap(True)
        g3.layout().addWidget(self.err)
        return _page(g1, g2, g3)

    def _cache(self):
        g, f = _group("字幕快取")
        f.addRow("資料庫", QLineEdit(str(self.ctl.cache.path)))
        g2, f2 = _group("匯出")
        f2.addRow("Sidecar", self._check("sidecar_auto", "主字幕完成後，自動在影片旁寫入字幕檔"))
        f2.addRow("格式", self._combo("sidecar_format", {"srt": "SRT", "ass": "ASS（雙語）",
                                                      "vtt": "WebVTT"}))
        b = QPushButton("匯出目前影片的字幕…")
        b.clicked.connect(self.ctl.export_dialog)
        f2.addRow("", b)
        return _page(g, g2)

    def _shortcuts(self):
        g = QGroupBox("快捷鍵")
        lay = QVBoxLayout(g)
        t = QTableWidget(0, 2)
        t.setHorizontalHeaderLabels(["鍵", "動作"])
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rows = [("Space", "播放／暫停"), ("← / →", "倒退／前進 5 秒"),
                ("Shift + ← / →", "上一句／下一句字幕"), ("S", "顯示／隱藏字幕"),
                ("Ctrl + S", "切換副字幕"), ("Ctrl + L", "側欄"), ("F / Enter", "全螢幕"),
                ("Esc", "離開全螢幕"), ("F2", "編輯目前這句的譯文"), ("F5", "偏好設定"),
                ("Tab", "影片資訊"), ("Ctrl + O", "開啟檔案")]
        for k, a in rows:
            r = t.rowCount()
            t.insertRow(r)
            t.setItem(r, 0, QTableWidgetItem(k))
            t.setItem(r, 1, QTableWidgetItem(a))
        t.setMinimumHeight(360)
        lay.addWidget(t)
        return _page(g)

    # ---------------------------------------------------------------- 即時狀態
    def _refresh_live(self):
        procs = self.ctl.procs_state()
        for dot in (getattr(self, "dot_asr", None), getattr(self, "dot_asr2", None)):
            if dot:
                dot.set_state(*procs["asr-worker"])
        for dot in (getattr(self, "dot_mt", None), getattr(self, "dot_mt2", None)):
            if dot:
                dot.set_state(*procs["mt-server"])
        if hasattr(self, "vram_label"):
            self.vram_label.setText(vram_report(self.ctl.proc_pids()))
        if hasattr(self, "queue"):
            sch = self.ctl.orch.scheduler
            rows = ([("▶", sch.running)] if sch.running else []) + \
                [("", j) for j in sch.pending()[:30]]
            self.queue.setRowCount(len(rows))
            for i, (mark, j) in enumerate(rows):
                for c, v in enumerate((mark, PRIORITY_NAMES[j.priority], j.describe())):
                    self.queue.setItem(i, c, QTableWidgetItem(v))
            self.err.setText(self.ctl.orch.last_error and f"最近錯誤：{self.ctl.orch.last_error}")

    # ---------------------------------------------------------------- 按鈕
    def _defaults(self):
        d = Settings()
        for f in fields(Settings):
            if f.name not in ("llama_server", "mt_gguf", "asr_python", "extra"):
                setattr(self.st, f.name, getattr(d, f.name))
        for b in self.binders:
            b()
        self._preview_update()

    def _apply(self):
        self.ctl.apply_settings(copy.deepcopy(self.st))

    def _ok(self):
        self._apply()
        self.accept()

