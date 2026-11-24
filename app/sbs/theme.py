"""Steam 风格深色主题：配色 + QSS。

与 SteamPatchHelper 保持同一套视觉语言（#171a21 / #1b2838 / #66c0f4），
但控件集合按本程序的页面重新组织。
"""

from __future__ import annotations

from . import paths

_CHECK_ICON = paths.asset("check.svg").as_posix()

BASE = "#1b2838"
BASE_DARK = "#16202d"
TOPBAR = "#171a21"
CARD = "#22354a"
CARD_SOFT = "#1e2c3d"
BORDER = "#2f4a63"
TEXT = "#c7d5e0"
TEXT_BRIGHT = "#ffffff"
MUTED = "#8f98a0"
ACCENT = "#66c0f4"
ACCENT_DEEP = "#1a9fff"
GREEN = "#75b022"
RED = "#d3423b"
GOLD = "#e5b84b"

QSS = f"""
* {{
    font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
    font-size: 12px;
    color: {TEXT};
}}
QWidget#root, QMainWindow, QStackedWidget#pages {{ background-color: {BASE}; }}
QWidget {{ background-color: transparent; }}

/* ---------- 侧栏 ---------- */
QWidget#sidebar {{ background-color: {BASE_DARK}; border-right: 1px solid #0e1218; }}
QLabel#brandName {{ color: {TEXT_BRIGHT}; font-size: 15px; font-weight: 700; letter-spacing: 2px; }}
QLabel#brandSub {{ color: {MUTED}; font-size: 10px; letter-spacing: 3px; }}
QPushButton#navButton {{
    background: transparent; border: none; border-radius: 4px;
    text-align: left; padding: 9px 12px; color: {MUTED}; font-size: 13px;
}}
QPushButton#navButton:hover {{ background-color: #22303f; color: {TEXT}; }}
QPushButton#navButton:checked {{
    background-color: #24405a; color: {TEXT_BRIGHT};
    border-left: 3px solid {ACCENT}; padding-left: 9px;
}}
QLabel#sideFoot {{ color: #6d7883; font-size: 11px; }}
QLabel#sideVersion {{ color: #5d6771; font-size: 10px; }}

/* 侧栏「插件」分组：一个标题 + 缩进的二级入口 */
QLabel#navGroup {{
    color: #7d8b96; font-size: 10px; letter-spacing: 2px;
    padding: 12px 12px 3px 12px;
}}
QPushButton#navSub {{
    background: transparent; border: none; border-radius: 4px;
    text-align: left; padding: 7px 12px 7px 24px; color: {MUTED}; font-size: 12px;
}}
QPushButton#navSub:hover {{ background-color: #22303f; color: {TEXT}; }}
QPushButton#navSub:checked {{
    background-color: #24405a; color: {TEXT_BRIGHT};
    border-left: 3px solid {ACCENT}; padding-left: 21px;
}}

/* ---------- 页面 ---------- */
QLabel#pageTitle {{ color: {TEXT_BRIGHT}; font-size: 20px; font-weight: 600; }}
QLabel#pageSub {{ color: {MUTED}; font-size: 12px; }}
QLabel#muted {{ color: {MUTED}; font-size: 11px; }}
QLabel#hint {{ color: #9fb6c9; font-size: 11px; }}
QLabel#mono {{ color: #9fb6c9; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11px; }}
/* 状态圆点：默认灰，运行中变绿。页面用 setProperty("state", ...) 切换。 */
QLabel#stateDot {{ color: #6d7883; font-size: 13px; }}
QLabel#stateDot[state="on"] {{ color: #8dc153; }}
QLabel#stateDot[state="warn"] {{ color: {GOLD}; }}

QFrame#card {{ background-color: {CARD_SOFT}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#card[expanded="true"] {{ border: 1px solid {ACCENT_DEEP}; }}
/* 展开后的设置区：另起一行、铺满两列，用蓝边和上面的卡片连起来。 */
QFrame#cardDetail {{
    background-color: #17232f; border: 1px solid {ACCENT_DEEP}; border-radius: 10px;
}}
QLabel#cardTitle {{ color: {TEXT_BRIGHT}; font-size: 13px; font-weight: 600; }}

QFrame#statTile {{ background-color: {CARD}; border: 1px solid {BORDER}; border-radius: 6px; }}
QLabel#statValue {{ color: {TEXT_BRIGHT}; font-size: 18px; font-weight: 600; }}
QLabel#statLabel {{ color: {MUTED}; font-size: 11px; }}

QLabel#warnBar {{
    background-color: #3a2d18; border: 1px solid #6b5122; border-radius: 4px;
    color: {GOLD}; padding: 9px 12px; font-size: 12px;
}}
QLabel#okText {{ color: #8dc153; font-size: 11px; }}
QLabel#badText {{ color: #e07b6f; font-size: 11px; }}

/* ---------- 按钮 ---------- */
QPushButton#primary {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #6fc7f8, stop:1 #1a9fff);
    color: #08131c; font-weight: 600; border: none; border-radius: 4px; padding: 8px 18px;
}}
QPushButton#primary:hover {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #8ed3fb, stop:1 #33a9ff);
}}
QPushButton#primary:pressed {{ background-color: #1580cc; }}
QPushButton#primary:disabled {{ background-color: #2b3d4e; color: #62727e; }}

QPushButton#ghost {{
    background-color: #2a475e; color: {TEXT}; border: 1px solid #3f6585;
    border-radius: 4px; padding: 7px 14px;
}}
QPushButton#ghost:hover {{ background-color: #3b6383; color: {TEXT_BRIGHT}; }}
QPushButton#ghost:disabled {{ background-color: #243543; color: #62727e; border-color: #33485a; }}

QPushButton#linkButton {{
    background: transparent; border: none; color: {ACCENT}; text-decoration: underline;
    padding: 2px; text-align: left;
}}
QPushButton#linkButton:hover {{ color: {TEXT_BRIGHT}; }}

/* AI 卡片的 Easy / Pro 开关（分段按钮，当前项高亮） */
QFrame#modeSwitch {{
    background-color: #101822; border: 1px solid #26394d;
    border-radius: 14px; padding: 2px;
}}
QPushButton#switchSeg {{
    background: transparent; border: none; border-radius: 11px;
    color: {MUTED}; padding: 3px 14px; font-size: 11px;
}}
QPushButton#switchSeg:hover {{ color: {TEXT_BRIGHT}; }}
QPushButton#switchSeg:checked {{
    background-color: {ACCENT_DEEP}; color: #08131c; font-weight: 600;
}}

/* 卡片右上角的图标按钮：折叠与删除 */
QToolButton#collapseBtn, QToolButton#trashBtn {{
    background: transparent; border: 1px solid transparent; border-radius: 4px;
    color: {MUTED}; padding: 0;
}}
QToolButton#collapseBtn {{
    font-size: 13px; font-weight: 600;
}}
QToolButton#collapseBtn:hover {{
    background-color: #2a475e; border-color: #3f6585; color: {TEXT_BRIGHT};
}}
QToolButton#trashBtn:hover {{
    background-color: #3a2126; border-color: #6d2f33; color: {RED};
}}
/* 分享（📤）与导入分享（📥）：图标本身是纯白的，底色与幽灵按钮一致 */
QToolButton#shareBtn, QToolButton#importShareBtn {{
    background-color: #2a475e; border: 1px solid #3f6585; border-radius: 4px;
    padding: 4px; color: {TEXT_BRIGHT};
}}
QToolButton#shareBtn:hover, QToolButton#importShareBtn:hover {{
    background-color: #3b6383; border-color: {ACCENT};
}}

/* ---------- 输入控件 ---------- */
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
    background-color: #101822; border: 1px solid #26394d; border-radius: 4px;
    padding: 6px 9px; color: {TEXT}; selection-background-color: {ACCENT_DEEP};
}}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QSpinBox:focus {{ border-color: {ACCENT_DEEP}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{
    background-color: #16222f; border: 1px solid {BORDER}; selection-background-color: #2a475e;
}}
QPlainTextEdit {{ font-family: "Cascadia Mono", "Consolas", monospace; font-size: 11px; }}

/* Easy 模式：输出框（灰底只读）与导入框（蓝框可编辑）要一眼分得清 */
QPlainTextEdit#aiOutputBox {{
    background-color: #0e1620; border: 1px solid #2b4258; border-left: 3px solid #5b7286;
    border-radius: 4px; padding: 8px 10px; color: {TEXT};
}}
QPlainTextEdit#aiImportBox {{
    background-color: #12263a; border: 1px dashed {ACCENT}; border-radius: 4px;
    padding: 8px 10px; color: {TEXT_BRIGHT}; selection-background-color: {ACCENT_DEEP};
}}
QPlainTextEdit#aiImportBox:focus {{ border: 1px solid {ACCENT}; background-color: #162f48; }}
QLabel#aiOutputTitle {{ color: {MUTED}; font-weight: 600; }}
QLabel#aiImportTitle {{ color: {ACCENT}; font-weight: 600; }}

QCheckBox {{ color: {TEXT}; spacing: 7px; }}
QCheckBox::indicator {{
    width: 14px; height: 14px; border: 1px solid #4a6a86; border-radius: 3px; background: #101822;
}}
QCheckBox::indicator:checked {{
    background-color: {ACCENT_DEEP}; border-color: {ACCENT_DEEP};
    image: url("{_CHECK_ICON}");
}}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}

/* 单选：默认指示器在深色底上几乎看不见选中态，这里自己画一个 */
QRadioButton {{ color: {TEXT}; spacing: 7px; }}
QRadioButton::indicator {{
    width: 14px; height: 14px; border: 1px solid #4a6a86; border-radius: 7px;
    background: #101822;
}}
QRadioButton::indicator:checked {{
    border: 4px solid {ACCENT_DEEP}; background: {TEXT_BRIGHT};
}}
QRadioButton::indicator:hover {{ border-color: {ACCENT}; }}

/* ---------- 表格 ---------- */
QTableView {{
    background-color: #101822; alternate-background-color: #131e29;
    border: 1px solid #26394d; border-radius: 4px; gridline-color: #1d2c3a;
    selection-background-color: #2a475e; selection-color: {TEXT_BRIGHT};
}}
QHeaderView::section {{
    background-color: #16222f; color: {MUTED}; border: none;
    border-bottom: 1px solid #26394d; padding: 6px 8px; font-size: 11px;
}}
QTableView::item {{ padding: 3px 6px; }}

QScrollBar:vertical {{ background: #101822; width: 9px; margin: 0; border: none; }}
QScrollBar::handle:vertical {{ background: #3a5670; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #4d7292; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ height: 9px; background: #101822; border: none; }}
QScrollBar::handle:horizontal {{ background: #3a5670; border-radius: 4px; min-width: 40px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

QScrollArea {{ border: none; }}
QToolTip {{ background-color: #2a475e; color: white; border: 1px solid {ACCENT}; padding: 4px; }}
QMessageBox {{ background-color: {BASE}; }}
QMenu {{ background-color: #16222f; border: 1px solid {BORDER}; }}
QMenu::item {{ padding: 6px 22px; }}
QMenu::item:selected {{ background-color: #2a475e; }}

QFrame#divider {{ background-color: #2a3d50; max-height: 1px; border: none; }}
QFrame#featRow {{ background-color: {CARD}; border: 1px solid {BORDER}; border-radius: 5px; }}
QFrame#featRow[on="true"] {{ border-color: #2f6189; background-color: #1d3348; }}
QFrame#featRow[locked="true"] {{ background-color: #191f28; border: 1px dashed #34485c; }}
QLabel#featName {{ color: {TEXT_BRIGHT}; font-size: 13px; }}
QLabel#featNameMuted {{ color: {MUTED}; font-size: 13px; }}
QLabel#chip {{
    background-color: #1d2a36; color: #7fb3e0; border: 1px solid #2c4a63;
    border-radius: 8px; padding: 2px 8px; font-size: 10px;
}}
/* 状态色：只给需要区分的语义用，普通 chip 保持蓝色。 */
QLabel#chip[state="ok"] {{ background-color: #16301f; color: #8dc153; border-color: #2f5b34; }}
QLabel#chip[state="warn"] {{ background-color: #33270f; color: {GOLD}; border-color: #5a4520; }}
QLabel#chip[state="bad"] {{ background-color: #3a1d1d; color: #e06c75; border-color: #6a3030; }}
QLabel#chip[state="muted"] {{ background-color: #1d2a36; color: {MUTED}; border-color: #2c4a63; }}
QLabel#gameName {{ color: {TEXT_BRIGHT}; font-size: 15px; font-weight: 600; }}
/* 游戏卡片：收起态就是封面 + 名字，整条标题可点 */
QFrame#gameCardHeader {{ border-radius: 10px; }}
QFrame#gameCardHeader:hover {{ background-color: rgba(102, 192, 244, 7%); }}
QLabel#gameCover {{
    background-color: #101822; border: 1px solid {BORDER}; border-radius: 8px;
}}
QLabel#aiRobotIcon {{ margin-right: 2px; }}
QLabel#badge {{
    background-color: #1c3b55; color: {ACCENT}; border-radius: 3px;
    padding: 1px 6px; font-size: 10px;
}}
QCheckBox#pluginSwitch {{ color: {TEXT_BRIGHT}; font-size: 15px; font-weight: 600; spacing: 8px; }}
QLabel#heroName {{ color: {TEXT_BRIGHT}; font-size: 24px; font-weight: 600; }}
QLabel#qrCaption {{ color: {MUTED}; font-size: 11px; }}
"""
