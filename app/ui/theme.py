"""迅羽 · 夸克风浅色主题样式（QSS）."""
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


def get_qss() -> str:
    return f"""
* {{
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    color: {TEXT};
    font-size: 13px;
    outline: 0;
}}
QMainWindow, QWidget#Root {{
    background: {BG};
}}
QWidget#Sidebar {{
    background: #FFFFFF;
    border-right: 1px solid {BORDER};
}}
QLabel#Logo {{
    font-size: 22px;
    font-weight: 700;
    color: {TEXT};
    background: transparent;
}}
QLabel#LogoSub {{
    font-size: 11px;
    color: {TEXT_3};
    background: transparent;
}}
QPushButton#NavBtn {{
    text-align: left;
    padding: 11px 14px;
    border-radius: 12px;
    border: none;
    background: transparent;
    color: {TEXT_2};
    font-size: 14px;
}}
QPushButton#NavBtn:hover {{
    background: #F5F7FA;
    color: {TEXT};
}}
QPushButton#NavBtn:checked {{
    background: {ACCENT_SOFT};
    color: {ACCENT};
    font-weight: 600;
}}
QLabel#PageTitle {{
    font-size: 22px;
    font-weight: 700;
    background: transparent;
}}
QLabel#PageSub {{
    font-size: 12px;
    color: {TEXT_2};
    background: transparent;
}}
QLabel#CardTitle {{
    font-size: 14px;
    font-weight: 600;
    background: transparent;
}}
QLabel#Muted {{
    color: {TEXT_2};
    background: transparent;
    font-size: 12px;
}}
QLabel#Hint {{
    color: {TEXT_3};
    background: transparent;
    font-size: 12px;
}}
QPushButton#Primary {{
    background: {ACCENT};
    color: #FFFFFF;
    border: none;
    border-radius: 10px;
    padding: 9px 20px;
    font-weight: 600;
}}
QPushButton#Primary:hover {{ background: #2F6FF0; }}
QPushButton#Primary:disabled {{ background: #A9C3FF; }}
QPushButton#Ghost {{
    background: #FFFFFF;
    color: {TEXT};
    border: 1px solid #E5E8EF;
    border-radius: 10px;
    padding: 8px 16px;
}}
QPushButton#Ghost:hover {{ background: #F5F7FA; }}
QPushButton#SmallGhost {{
    background: #FFFFFF;
    color: {TEXT_2};
    border: 1px solid #E5E8EF;
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
}}
QPushButton#SmallGhost:hover {{ background: #F5F7FA; color: {TEXT}; }}
QPushButton#DangerGhost {{
    background: transparent;
    color: {TEXT_2};
    border: 1px solid #E5E8EF;
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
}}
QPushButton#DangerGhost:hover {{ color: {RED}; border-color: #FFD5D5; background: #FFF5F5; }}
QPushButton#Chip {{
    background: #FFFFFF;
    color: {TEXT_2};
    border: 1px solid {BORDER};
    border-radius: 14px;
    padding: 6px 14px;
    font-size: 12px;
}}
QPushButton#Chip:hover {{ color: {TEXT}; }}
QPushButton#Chip:checked {{
    background: {ACCENT_SOFT};
    color: {ACCENT};
    border-color: #CFDFFF;
    font-weight: 600;
}}
QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox {{
    background: #FFFFFF;
    border: 1px solid #E5E8EF;
    border-radius: 10px;
    padding: 8px 12px;
    selection-background-color: #CFDFFF;
    selection-color: {TEXT};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit#SearchBox {{
    border-radius: 16px;
    padding: 8px 16px;
    background: #FFFFFF;
}}
QFrame#Card {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 16px;
}}
QFrame#TaskCard {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QFrame#TaskCard:hover {{ border: 1px solid #DCE4F2; }}
QFrame#ResourceCard {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 16px;
}}
QFrame#ResourceCard:hover {{ border: 1px solid #CFDFFF; }}
QFrame#Badge {{
    background: {ACCENT_SOFT};
    border-radius: 8px;
}}
QProgressBar {{
    border: none;
    border-radius: 4px;
    background: #EEF1F6;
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
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #D9DEE7;
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{ background: #C2C9D6; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ height: 8px; background: transparent; }}
QScrollBar::handle:horizontal {{ background: #D9DEE7; border-radius: 4px; min-width: 30px; }}
QSplitter::handle {{ background: transparent; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border-radius: 5px;
    border: 1px solid #CBD2DE;
    background: #FFFFFF;
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
    image: none;
}}
QMenu {{
    background: #FFFFFF;
    border: 1px solid {BORDER};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 20px;
    border-radius: 6px;
}}
QMenu::item:selected {{ background: {ACCENT_SOFT}; color: {ACCENT}; }}
QToolTip {{
    background: #1F2329;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 6px 10px;
}}
"""
