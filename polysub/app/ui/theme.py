"""視覺規格（04 §5）。"""

BG_VIDEO = "#000000"
TITLE_BG = "rgba(0,0,0,158)"          # .62
OSC_BG = "rgba(10,12,16,209)"         # .82
PANEL = "#14161C"
DIALOG = "#1B1E26"
BORDER = "#262B36"
BORDER2 = "#343A48"
SEL_MENU = "#2C3550"
SEL_LIST = "#232A3D"
TEXT = "#E8EBF2"
TEXT2 = "#8B93A7"
TIMECODE = "#5D6579"
ACCENT = "#7C95FF"
SUB_COLOR = "#F2E6A6"
TL_PLAYED = "#7C95FF"
TL_TRANSLATED = "#6A76A0"
TL_RECOGNIZED = "#434B5E"
TL_BASE = "#2B303C"

UI_FONT = '"Inter", "Noto Sans TC", "Microsoft JhengHei UI", sans-serif'
MONO_FONT = '"JetBrains Mono", "Cascadia Mono", Consolas, monospace'

QSS = f"""
* {{ font-family: {UI_FONT}; font-size: 12px; color: {TEXT}; }}
QMainWindow, #VideoHost {{ background: {BG_VIDEO}; }}
QToolTip {{ background: {DIALOG}; color: {TEXT}; border: 1px solid {BORDER2}; padding: 4px 6px; }}

QMenu {{ background: {DIALOG}; border: 1px solid {BORDER2}; padding: 4px 0; border-radius: 6px; }}
QMenu::item {{ padding: 5px 28px 5px 22px; }}
QMenu::item:selected {{ background: {SEL_MENU}; }}
QMenu::item:disabled {{ color: {TIMECODE}; }}
QMenu::separator {{ height: 1px; background: {BORDER2}; margin: 4px 8px; }}
QMenu::indicator {{ width: 12px; height: 12px; left: 6px; }}
QMenu::right-arrow {{ width: 8px; height: 8px; }}

QDockWidget {{ color: {TEXT2}; }}
QDockWidget::title {{ background: {PANEL}; padding: 6px 8px; border-bottom: 1px solid {BORDER}; }}
#SidePanel {{ background: {PANEL}; border-left: 1px solid {BORDER}; }}
QTabWidget::pane {{ border: none; background: {PANEL}; }}
QTabBar::tab {{ background: transparent; color: {TEXT2}; padding: 7px 12px; border: none;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}

QListView, QTreeWidget, QTableWidget, QListWidget {{ background: {PANEL}; border: none;
    outline: none; alternate-background-color: {PANEL}; }}
QListView::item:selected, QTreeWidget::item:selected, QTableWidget::item:selected,
QListWidget::item:selected {{ background: {SEL_LIST}; }}
QHeaderView::section {{ background: {PANEL}; color: {TEXT2}; border: none;
    border-bottom: 1px solid {BORDER}; padding: 4px 6px; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {{ background: #10121A;
    border: 1px solid {BORDER2}; border-radius: 4px; padding: 3px 6px;
    selection-background-color: {SEL_MENU}; }}
QComboBox QAbstractItemView {{ background: {DIALOG}; border: 1px solid {BORDER2};
    selection-background-color: {SEL_MENU}; }}
QPushButton {{ background: #262B38; border: 1px solid {BORDER2}; border-radius: 4px;
    padding: 4px 12px; }}
QPushButton:hover {{ background: {SEL_MENU}; }}
QPushButton:default {{ border-color: {ACCENT}; }}
QCheckBox, QRadioButton {{ spacing: 6px; }}
QGroupBox {{ border: 1px solid {BORDER2}; border-radius: 4px; margin-top: 14px;
    padding: 12px 10px 8px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {TEXT2}; }}
QProgressBar {{ background: {TL_BASE}; border: none; border-radius: 2px; height: 4px;
    max-height: 4px; text-align: right; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 2px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: #2E3442; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QDialog {{ background: {DIALOG}; }}

#TitleBar {{ background: {TITLE_BG}; }}
#Osc {{ background: {OSC_BG}; }}
#OscButton, #TitleButton {{ background: transparent; border: none; border-radius: 4px;
    padding: 3px 6px; color: {TEXT}; }}
#OscButton:hover, #TitleButton:hover {{ background: rgba(255,255,255,30); }}
#CloseButton {{ background: transparent; border: none; padding: 3px 10px; }}
#CloseButton:hover {{ background: #C42B1C; }}
#TrackChip {{ background: rgba(255,255,255,18); border: 1px solid {BORDER2}; border-radius: 4px;
    padding: 2px 7px; font-size: 11px; }}
#TrackChip:hover {{ background: {SEL_MENU}; }}
#TimeLabel {{ font-family: {MONO_FONT}; font-size: 11px; color: {TEXT2}; }}
#Secondary {{ color: {TEXT2}; }}
#ModelLabel {{ color: {TEXT2}; font-size: 11px; }}
"""
