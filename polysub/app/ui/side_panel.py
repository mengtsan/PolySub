"""可停靠側欄（04 §1）：逐字稿／播放清單／詞彙表，底部是字幕軌進度。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                             QHeaderView, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
                             QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton,
                             QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                             QTabWidget, QVBoxLayout, QWidget)

from ..config import SRC, lang_display
from ..core.util import fmt_time
from . import theme

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".m2ts", ".wmv", ".flv",
             ".mpg", ".mpeg", ".ogv", ".3gp"}


# ------------------------------------------------------------------ 逐字稿
class TranscriptModel(QAbstractListModel):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        self.rows: list = []          # Line 物件
        self.current = -1

    def reload(self):
        self.beginResetModel()
        s = self.ctl.orch.active
        self.rows = list(s.lines) if s else []
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, idx, role=Qt.ItemDataRole.DisplayRole):
        if not idx.isValid():
            return None
        ln = self.rows[idx.row()]
        if role == Qt.ItemDataRole.UserRole:
            return ln
        if role == Qt.ItemDataRole.DisplayRole:
            return ln.text
        return None


class TranscriptDelegate(QStyledItemDelegate):
    PAD = 8

    def __init__(self, ctl, model):
        super().__init__()
        self.ctl = ctl
        self.model = model
        self.mono = QFont("JetBrains Mono")
        self.mono.setStyleHint(QFont.StyleHint.Monospace)
        self.mono.setPixelSize(11)
        self.f = QFont()
        self.f.setPixelSize(12)

    def _texts(self, ln):
        main = self.ctl.main_lang()
        tr = self.ctl.orch.text_of(ln.id, main) if main and main != SRC else ""
        if not tr and main and main != SRC:
            tr = "（翻譯中…）"
        return ln.text, tr

    def sizeHint(self, option, idx):
        ln = idx.data(Qt.ItemDataRole.UserRole)
        src, tr = self._texts(ln)
        w = max(100, option.rect.width() - 64 - self.PAD)
        fm = QFontMetrics(self.f)
        h1 = fm.boundingRect(QRect(0, 0, w, 10000), Qt.TextFlag.TextWordWrap, src).height()
        h2 = fm.boundingRect(QRect(0, 0, w, 10000), Qt.TextFlag.TextWordWrap, tr).height() \
            if tr else 0
        return QSize(option.rect.width(), h1 + h2 + 2 * self.PAD + 2)

    def paint(self, p: QPainter, option, idx):
        ln = idx.data(Qt.ItemDataRole.UserRole)
        r = option.rect
        p.save()
        if idx.row() == self.model.current:
            p.fillRect(r, QColor(theme.SEL_LIST))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.fillRect(r, QColor("#1A1D26"))
        p.setFont(self.mono)
        p.setPen(QColor(theme.TIMECODE))
        p.drawText(QRect(r.left() + 10, r.top() + self.PAD, 50, 16),
                   Qt.AlignmentFlag.AlignLeft, fmt_time(ln.start))
        src, tr = self._texts(ln)
        x = r.left() + 64
        w = r.width() - 64 - self.PAD
        p.setFont(self.f)
        fm = QFontMetrics(self.f)
        h1 = fm.boundingRect(QRect(0, 0, w, 10000), Qt.TextFlag.TextWordWrap, src).height()
        p.setPen(QColor(theme.TEXT2))
        p.drawText(QRect(x, r.top() + self.PAD, w, h1), Qt.TextFlag.TextWordWrap, src)
        if tr:
            p.setPen(QColor(theme.TEXT if not tr.startswith("（") else theme.TIMECODE))
            p.drawText(QRect(x, r.top() + self.PAD + h1 + 2, w, r.height()),
                       Qt.TextFlag.TextWordWrap, tr)
        p.restore()


class TranscriptTab(QWidget):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(10, 6, 10, 6)
        self.caption = QLabel("原文 → 譯文")
        self.caption.setObjectName("Secondary")
        self.follow = QCheckBox("跟隨播放")
        self.follow.setChecked(True)
        head.addWidget(self.caption)
        head.addStretch(1)
        head.addWidget(self.follow)
        lay.addLayout(head)
        self.model = TranscriptModel(ctl)
        self.view = QListView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(TranscriptDelegate(ctl, self.model))
        self.view.setUniformItemSizes(False)
        self.view.setMouseTracking(True)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.doubleClicked.connect(self._jump)
        self.view.verticalScrollBar().sliderPressed.connect(lambda: self.follow.setChecked(False))
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.view, 1)

    def eventFilter(self, obj, ev):
        from PyQt6.QtCore import QEvent
        if ev.type() == QEvent.Type.Wheel:
            self.follow.setChecked(False)           # 手動捲動時暫停跟隨
        elif ev.type() == QEvent.Type.KeyPress and ev.key() == Qt.Key.Key_F2:
            idx = self.view.currentIndex()
            if idx.isValid():
                self.ctl.edit_translation(idx.data(Qt.ItemDataRole.UserRole))
                return True
        return super().eventFilter(obj, ev)

    def _jump(self, idx):
        ln = idx.data(Qt.ItemDataRole.UserRole)
        self.ctl.seek(ln.start)

    def _menu(self, pos):
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return
        ln = idx.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        m.addAction("跳到這句", lambda: self.ctl.seek(ln.start))
        m.addAction("編輯譯文…\tF2", lambda: self.ctl.edit_translation(ln))
        m.addAction("編輯原文…", lambda: self.ctl.edit_translation(ln, SRC))
        m.addAction("加入詞彙表…", lambda: self.ctl.panel.glossary.add_entry(""))
        m.exec(self.view.viewport().mapToGlobal(pos))

    def reload(self):
        s = self.ctl.orch.active
        main = self.ctl.main_lang()
        src = lang_display(s.lang.locked) if s and s.lang.locked else "原文"
        self.caption.setText(f"原文 {src} → {lang_display(main)}")
        cur_ln = self.model.rows[self.model.current] if 0 <= self.model.current < len(
            self.model.rows) else None
        bar = self.view.verticalScrollBar().value()
        self.model.reload()
        if cur_ln is not None:
            self.model.current = next((i for i, l in enumerate(self.model.rows)
                                       if l.id == cur_ln.id), -1)
        if not self.follow.isChecked():
            self.view.verticalScrollBar().setValue(bar)

    def set_time(self, t: float):
        s = self.ctl.orch.active
        if not s or not self.model.rows:
            return
        i = s.index_at(t)
        if i < 0 or i >= len(self.model.rows) or self.model.rows[i] is not s.lines[i]:
            return
        if i != self.model.current:
            old = self.model.current
            self.model.current = i
            for k in (old, i):
                if 0 <= k < len(self.model.rows):
                    ix = self.model.index(k)
                    self.model.dataChanged.emit(ix, ix)
            if self.follow.isChecked():
                self.view.scrollTo(self.model.index(i),
                                   QAbstractItemView.ScrollHint.PositionAtCenter)

    def refresh_visible(self):
        if self.model.rows:
            self.model.dataChanged.emit(self.model.index(0),
                                        self.model.index(len(self.model.rows) - 1))


# ------------------------------------------------------------------ 播放清單
class PlaylistTab(QWidget):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        self.folder: Path | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋檔名或字幕內容…")
        self.search.returnPressed.connect(self._search)
        open_btn = QPushButton("開啟資料夾…")
        open_btn.clicked.connect(self.choose_folder)
        top.addWidget(self.search, 1)
        top.addWidget(open_btn)
        lay.addLayout(top)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._activate)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.list, 1)
        self.setAcceptDrops(True)

    def choose_folder(self):
        # 06 #11：非原生對話框，並顯示影片檔
        dlg = QFileDialog(self, "開啟資料夾")
        dlg.setFileMode(QFileDialog.FileMode.Directory)
        dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dlg.setOption(QFileDialog.Option.ShowDirsOnly, False)
        dlg.setNameFilter("影片 (" + " ".join("*" + e for e in sorted(VIDEO_EXT)) + ")")
        if dlg.exec():
            self.set_folder(Path(dlg.selectedFiles()[0]))

    def set_folder(self, folder: Path):
        self.folder = folder
        self.reload()

    def videos(self) -> list[Path]:
        if not self.folder or not self.folder.exists():
            return []
        return sorted(p for p in self.folder.iterdir() if p.suffix.lower() in VIDEO_EXT)

    def reload(self):
        self.list.clear()
        cache = self.ctl.cache

        for p in self.videos():
            info = cache.find_by_path(str(p))
            dur = info["duration"] if info else None
            line = p.name + f"\n{fmt_time(dur) if dur else '--:--'}"
            if info and dur:
                parts = []
                for lang in [SRC] + [l for l in cache.tracks(info["id"]) if l != SRC]:
                    kind = "asr" if lang == SRC else f"mt:{lang}"
                    cov = sum(b - a for a, b in cache.coverage(info["id"], kind))
                    parts.append(f"{lang_display(lang) if lang != SRC else '辨識'} "
                                 f"{min(100, int(cov / dur * 100))}%")
                line += "  ·  " + "  ".join(parts)
            it = QListWidgetItem(line)
            it.setData(Qt.ItemDataRole.UserRole, str(p))
            if self.ctl.current_path and Path(self.ctl.current_path) == p:
                it.setForeground(QColor(theme.ACCENT))
            self.list.addItem(it)

    def _activate(self, it: QListWidgetItem):
        data = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple):           # 搜尋結果：(path, start)
            self.ctl.open_file(data[0], start=data[1])
        elif data:
            self.ctl.open_file(data)

    def _menu(self, pos):
        it = self.list.itemAt(pos)
        if not it or not isinstance(it.data(Qt.ItemDataRole.UserRole), str):
            return
        path = it.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        m.addAction("播放", lambda: self.ctl.open_file(path))
        m.addAction("先在背景產生字幕", lambda: self.ctl.background_generate(path))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def _search(self):
        q = self.search.text().strip()
        if not q:
            self.reload()
            return
        self.list.clear()
        for p in self.videos():
            if q.lower() in p.name.lower():
                it = QListWidgetItem(p.name)
                it.setData(Qt.ItemDataRole.UserRole, str(p))
                self.list.addItem(it)
        for vid, path, _lid, start, text in self.ctl.cache.search(q):
            it = QListWidgetItem(f"{Path(path).name}  {fmt_time(start)}\n{text}")
            it.setData(Qt.ItemDataRole.UserRole, (path, start))
            self.list.addItem(it)
        if not self.list.count():
            self.list.addItem("沒有符合的結果")

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.ctl.handle_drop(e.mimeData().urls())


# ------------------------------------------------------------------ 詞彙表
class GlossaryTab(QWidget):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItems(["本片", "系列（同資料夾）"])
        self.scope.currentIndexChanged.connect(self.reload)
        top.addWidget(QLabel("範圍"))
        top.addWidget(self.scope, 1)
        lay.addLayout(top)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["原文", "語言", "譯法"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)
        btns = QHBoxLayout()
        add = QPushButton("新增…")
        add.clicked.connect(lambda: self.add_entry(""))
        rm = QPushButton("刪除")
        rm.clicked.connect(self.remove_selected)
        redo = QPushButton("重翻受影響的行")
        redo.clicked.connect(self.retranslate_selected)
        btns.addWidget(add)
        btns.addWidget(rm)
        btns.addStretch(1)
        btns.addWidget(redo)
        lay.addLayout(btns)

    def scope_key(self) -> str | None:
        s = self.ctl.orch.active
        if not s:
            return None
        return s.vid if self.scope.currentIndex() == 0 else s.series

    def reload(self):
        self.table.setRowCount(0)
        key = self.scope_key()
        if not key:
            return
        for src, lang, dst in self.ctl.cache.glossary(key):
            r = self.table.rowCount()
            self.table.insertRow(r)
            for c, v in enumerate((src, lang_display(lang), dst)):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, (src, lang))
                self.table.setItem(r, c, it)

    def add_entry(self, src: str):
        key = self.scope_key()
        if not key:
            return
        src, ok = QInputDialog.getText(self, "詞彙表", "原文（人名、地名、術語）：", text=src)
        if not ok or not src.strip():
            return
        langs = [l for l in self.ctl.orch.active.tracks if l != SRC] or [self.ctl.main_lang()]
        names = [lang_display(l) for l in langs]
        name, ok = QInputDialog.getItem(self, "詞彙表", "目標語言：", names, 0, False)
        if not ok:
            return
        lang = langs[names.index(name)]
        dst, ok = QInputDialog.getText(self, "詞彙表", f"{src} → {name} 譯法：")
        if not ok or not dst.strip():
            return
        self.ctl.cache.set_glossary(key, src.strip(), lang, dst.strip())
        self.reload()
        if QMessageBox.question(self, "詞彙表", "要重翻含有這個詞的行嗎？") == \
                QMessageBox.StandardButton.Yes:
            self.ctl.orch.retranslate_matching(src.strip(), lang)

    def _selected(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        return [self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]

    def remove_selected(self):
        key = self.scope_key()
        for src, lang in self._selected():
            self.ctl.cache.delete_glossary(key, src, lang)
        self.reload()

    def retranslate_selected(self):
        n = 0
        for src, lang in self._selected():
            n += self.ctl.orch.retranslate_matching(src, lang)
        self.ctl.toast(f"已排入重翻 {n} 行")


# ------------------------------------------------------------------ 字幕軌進度
class TrackProgress(QWidget):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(10, 8, 10, 10)
        self.lay.setSpacing(4)
        title = QLabel("字幕軌")
        title.setObjectName("Secondary")
        self.lay.addWidget(title)
        self.rows: dict[str, tuple[QLabel, QProgressBar, QLabel]] = {}

    def update_status(self, items: list[dict]):
        keys = [it["lang"] for it in items]
        for k in list(self.rows):
            if k not in keys:
                for w in self.rows.pop(k):
                    w.deleteLater()
        for it in items:
            lang = it["lang"]
            if lang not in self.rows:
                row = QHBoxLayout()
                name, bar, val = QLabel(), QProgressBar(), QLabel()
                bar.setRange(0, 1000)
                bar.setTextVisible(False)
                name.setFixedWidth(92)
                val.setFixedWidth(44)
                val.setAlignment(Qt.AlignmentFlag.AlignRight)
                val.setObjectName("TimeLabel")
                row.addWidget(name)
                row.addWidget(bar, 1)
                row.addWidget(val)
                self.lay.addLayout(row)
                self.rows[lang] = (name, bar, val)
            name, bar, val = self.rows[lang]
            role = {"main": "主", "sub": "副"}.get(it["role"], "")
            name.setText("辨識" if lang == SRC else f"{lang_display(lang)} {role}".strip())
            bar.setValue(int(it["progress"] * 1000))
            st = it["state"]
            val.setText(f"{int(it['progress'] * 100)}%" if st not in ("排隊", "等待") or
                        it["progress"] > 0 else st)


class SidePanel(QWidget):
    def __init__(self, ctl):
        super().__init__()
        self.setObjectName("SidePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = QTabWidget()
        self.transcript = TranscriptTab(ctl)
        self.playlist = PlaylistTab(ctl)
        self.glossary = GlossaryTab(ctl)
        self.tabs.addTab(self.transcript, "逐字稿")
        self.tabs.addTab(self.playlist, "播放清單")
        self.tabs.addTab(self.glossary, "詞彙表")
        lay.addWidget(self.tabs, 1)
        self.tracks = TrackProgress(ctl)
        lay.addWidget(self.tracks)
