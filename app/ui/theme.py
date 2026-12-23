"""迅羽 · 主题样式（QSS）：浅色（夸克风）/ 深色 / 跟随系统（v1.4）。

颜色全部走调色板变量，深浅两套共用同一份 QSS 结构，保证字号/间距/
圆角一致；状态色（成功绿/失败红/暂停橙）两套共用，保证醒目且一致。
"""
from __future__ import annotations

ACCENT = "#3D7EFF"
ACCENT_SOFT = "#EAF1FF"
BG = "#F6F7F9"
CARD = "#FFFFFF"
TEXT = "#1F2329"
TEXT_2 = "#86909C"
TEXT_3 = "#B0B7C3"
BORDER = "#EDF0F5"
GREEN = "#00B578"
RED = "#F53F3F"
ORANGE = "#FF7D00"

LIGHT = dict(
    accent=ACCENT, accent_soft=ACCENT_SOFT, accent_hover="#2F6FF0",
    accent_disabled="#A9C3FF", bg=BG, card=CARD, sidebar="#FFFFFF",
    text=TEXT, text2=TEXT_2, text3=TEXT_3, border=BORDER,
    input_bg="#FFFFFF", input_border="#E5E8EF", hover_bg="#F5F7FA",
    chip_checked_border="#CFDFFF", progress_bg="#EEF1F6",
    scroll_handle="#D9DEE7", scroll_handle_hover="#C2C9D6",
    check_border="#CBD2DE", menu_bg="#FFFFFF", card_hover_border="#DCE4F2",
    danger_hover_bg="#FFF5F5", danger_hover_border="#FFD5D5",
    ext_bg="#F3F5F8", badge_bg=ACCENT_SOFT,
)
DARK = dict(
    accent="#5B93FF", accent_soft="#1E2A44", accent_hover="#7AA8FF",
    accent_disabled="#3A4A66", bg="#17191D", card="#21242A",
    sidebar="#1C1F24", text="#E8EAED", text2="#9AA3B2", text3="#6B7280",
    border="#2E333B", input_bg="#262A31", input_border="#363C46",
    hover_bg="#2A2F37", chip_checked_border="#35507F",
    progress_bg="#2E333B", scroll_handle="#3A4049",
    scroll_handle_hover="#4A515C", check_border="#4A515C",
    menu_bg="#262A31", card_hover_border="#3D5A8F",
    danger_hover_bg="#3A2326", danger_hover_border="#6E343A",
    ext_bg="#2A2F37", badge_bg="#1E2A44",
)
PALETTES = {"light": LIGHT, "dark": DARK}


def resolve_mode(mode: str, system_dark: bool = False) -> str:
    if mode in ("light", "dark"):
        return mode
    return "dark" if system_dark else "light"


def get_qss(mode: str = "light") -> str:
    c = PALETTES.get(mode, LIGHT)
    return _qss(c)


def _qss(c: dict) -> str:
    return f"""
* {{
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    color: {c['text']};
    font-size: 13px;
    outline: 0;
}}
QMainWindow, QWidget#Root {{
    background: {c['bg']};
}}
QWidget#Sidebar {{
    background: {c['sidebar']};
    border-right: 1px solid {c['border']};
}}
QLabel#Logo {{
    font-size: 22px;
    font-weight: 700;
    color: {c['text']};
    background: transparent;
}}
QLabel#LogoSub {{
    font-size: 11px;
    color: {c['text3']};
    background: transparent;
}}
QPushButton#NavBtn {{
    text-align: left;
    padding: 11px 14px;
    border-radius: 12px;
    border: none;
    background: transparent;
    color: {c['text2']};
    font-size: 14px;
}}
QPushButton#NavBtn:hover {{
    background: {c['hover_bg']};
    color: {c['text']};
}}
QPushButton#NavBtn:checked {{
    background: {c['accent_soft']};
    color: {c['accent']};
    font-weight: 600;
}}
QLabel#PageTitle {{
    font-size: 22px;
    font-weight: 700;
    background: transparent;
}}
QLabel#PageSub {{
    font-size: 12px;
    color: {c['text2']};
    background: transparent;
}}
QLabel#CardTitle {{
    font-size: 14px;
    font-weight: 600;
    background: transparent;
}}
QLabel#Muted {{
    color: {c['text2']};
    background: transparent;
    font-size: 12px;
}}
QLabel#Hint {{
    color: {c['text3']};
    background: transparent;
    font-size: 12px;
}}
QPushButton#Primary {{
    background: {c['accent']};
    color: #FFFFFF;
    border: none;
    border-radius: 10px;
    padding: 9px 20px;
    font-weight: 600;
}}
QPushButton#Primary:hover {{ background: {c['accent_hover']}; }}
QPushButton#Primary:disabled {{ background: {c['accent_disabled']}; }}
QPushButton#Ghost {{
    background: {c['input_bg']};
    color: {c['text']};
    border: 1px solid {c['input_border']};
    border-radius: 10px;
    padding: 8px 16px;
}}
QPushButton#Ghost:hover {{ background: {c['hover_bg']}; }}
QPushButton#SmallGhost {{
    background: {c['input_bg']};
    color: {c['text2']};
    border: 1px solid {c['input_border']};
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
}}
QPushButton#SmallGhost:hover {{ background: {c['hover_bg']}; color: {c['text']}; }}
QPushButton#DangerGhost {{
    background: transparent;
    color: {c['text2']};
    border: 1px solid {c['input_border']};
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
}}
QPushButton#DangerGhost:hover {{ color: #F53F3F; border-color: {c['danger_hover_border']}; background: {c['danger_hover_bg']}; }}
QPushButton#Chip {{
    background: {c['input_bg']};
    color: {c['text2']};
    border: 1px solid {c['border']};
    border-radius: 14px;
    padding: 6px 14px;
    font-size: 12px;
}}
QPushButton#Chip:hover {{ color: {c['text']}; }}
QPushButton#Chip:checked {{
    background: {c['accent_soft']};
    color: {c['accent']};
    border-color: {c['chip_checked_border']};
    font-weight: 600;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox {{
    background: {c['input_bg']};
    border: 1px solid {c['input_border']};
    border-radius: 10px;
    padding: 8px 12px;
    selection-background-color: {c['chip_checked_border']};
    selection-color: {c['text']};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {{
    border: 1px solid {c['accent']};
}}
QLineEdit#SearchBox {{
    border-radius: 16px;
    padding: 8px 16px;
    background: {c['input_bg']};
}}
QFrame#Card {{
    background: {c['card']};
    border: 1px solid {c['border']};
    border-radius: 16px;
}}
QFrame#TaskCard {{
    background: {c['card']};
    border: 1px solid {c['border']};
    border-radius: 14px;
}}
QFrame#TaskCard:hover {{ border: 1px solid {c['card_hover_border']}; }}
QFrame#ResourceCard {{
    background: {c['card']};
    border: 1px solid {c['border']};
    border-radius: 16px;
}}
QFrame#ResourceCard:hover {{ border: 1px solid {c['chip_checked_border']}; }}
QFrame#Badge {{
    background: {c['accent_soft']};
    border-radius: 8px;
}}
QProgressBar {{
    border: none;
    border-radius: 4px;
    background: {c['progress_bg']};
    height: 8px;
    text-align: left;
}}
QProgressBar::chunk {{
    border-radius: 4px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5B93FF, stop:1 #3D7EFF);
}}
QListWidget, QScrollArea {{
    background: transparent;
    border: none;
}}
QListWidget::item {{
    background: transparent;
    border: none;
    padding: 0px;
    margin: 0px;
}}
QListWidget::item:selected {{
    background: {c['accent_soft']};
    color: {c['text']};
    border-radius: 6px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {c['scroll_handle']};
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{ background: {c['scroll_handle_hover']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ height: 8px; background: transparent; }}
QScrollBar::handle:horizontal {{ background: {c['scroll_handle']}; border-radius: 4px; min-width: 30px; }}
QSplitter::handle {{ background: transparent; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border-radius: 5px;
    border: 1px solid {c['check_border']};
    background: {c['input_bg']};
}}
QCheckBox::indicator:checked {{
    background: {c['accent']};
    border-color: {c['accent']};
    image: none;
}}
QMenu {{
    background: {c['input_bg']};
    border: 1px solid {c['border']};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 20px;
    border-radius: 6px;
}}
QMenu::item:selected {{ background: {c['accent_soft']}; color: {c['accent']}; }}
QToolTip {{
    background: #1F2329;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 6px 10px;
}}

QLabel#MetaLabel {{ color: {c['text2']}; font-size: 12px; background: transparent; }}
QLabel#BadgeLabel {{ background: {c['badge_bg']}; color: {c['accent']};
    border-radius: 12px; font-size: 11px; font-weight: 700; }}
QLabel#ExtLabel {{ background: {c['ext_bg']}; color: {c['text2']};
    border-radius: 7px; padding: 3px 8px; font-size: 11px; }}
QLabel#StatusPill {{ border-radius: 8px; padding: 2px 8px;
    font-size: 11px; font-weight: 600; background: transparent; }}
QLabel#ErrorLabel {{ color: #F53F3F; font-size: 12px; background: transparent; }}
QFrame#ClipBanner {{
    background: {c['accent_soft']};
    border: 1px solid {c['chip_checked_border']};
    border-radius: 14px;
}}
QLabel#ClipBannerText {{ color: {c['text']}; font-size: 13px;
    font-weight: 600; background: transparent; }}
QLabel#NoteLabel {{ color: {c['text2']}; font-size: 12px; background: transparent; }}
QComboBox {{ background: {c['input_bg']}; border: 1px solid {c['input_border']};
    border-radius: 10px; padding: 8px 12px; }}
QComboBox:focus {{ border: 1px solid {c['accent']}; }}
QComboBox QAbstractItemView {{ background: {c['menu_bg']}; color: {c['text']};
    border: 1px solid {c['border']}; selection-background-color: {c['accent_soft']}; }}
QDialog {{ background: {c['bg']}; }}
QMessageBox {{ background: {c['card']}; }}
"""
