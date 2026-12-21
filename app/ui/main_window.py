"""主窗口：侧边导航 + 页面栈 + 剪贴板监听."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.core.db import Database
from app.core.library import Library
from app.core.link_parser import detect_kind
from app.core.manager import DownloadManager
from app.ui.pages.download_page import DownloadPage
from app.ui.pages.library_page import LibraryPage
from app.ui.pages.parse_page import ParsePage
from app.ui.pages.settings_page import SettingsPage


class MainWindow(QMainWindow):
    def __init__(self, db: Database, library: Library, manager: DownloadManager):
        super().__init__()
        self.db = db
        self.library = library
        self.manager = manager
        self.setWindowTitle("迅羽 · 下载与资源库")
        self.resize(1180, 780)
        self.setMinimumSize(980, 640)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        central = QWidget()
        central.setObjectName("Root")
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        h.addWidget(self._build_sidebar())

        self.stack = QStackedWidget()
        self.download_page = DownloadPage(db, manager)
        self.library_page = LibraryPage(library)
        self.parse_page = ParsePage(db, manager)
        self.settings_page = SettingsPage(db)
        for page in (
            self.download_page,
            self.library_page,
            self.parse_page,
            self.settings_page,
        ):
            self.stack.addWidget(page)
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self._nav_to(0)
        self._init_clipboard()

    # ---------- sidebar ----------
    def _build_sidebar(self) -> QWidget:
        sb = QWidget()
        sb.setObjectName("Sidebar")
        sb.setFixedWidth(196)
        v = QVBoxLayout(sb)
        v.setContentsMargins(14, 22, 14, 16)
        v.setSpacing(6)

        logo = QLabel("迅羽")
        logo.setObjectName("Logo")
        logo.setAlignment(Qt.AlignLeft)
        sub = QLabel("XunYu · 下载与资源库")
        sub.setObjectName("LogoSub")
        v.addWidget(logo)
        v.addWidget(sub)
        v.addSpacing(18)

        items = [
            ("下载", 0),
            ("资源库", 1),
            ("链接解析", 2),
            ("设置", 3),
        ]
        for label, idx in items:
            btn = QPushButton(label)
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._nav_to(i))
            v.addWidget(btn)
            self._nav_group.addButton(btn)
            if idx == 0:
                self._first_nav = btn

        v.addStretch(1)
        tip = QLabel(f"v{__version__}\n本地单机版 · 数据存于本机")
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        v.addWidget(tip)
        return sb

    def _nav_to(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        if idx == 1:
            self.library_page.refresh()
        elif idx == 0:
            self.download_page.refresh()
        buttons = self._nav_group.buttons()
        if 0 <= idx < len(buttons):
            buttons[idx].setChecked(True)

    # ---------- clipboard ----------
    def _init_clipboard(self) -> None:
        self._clip = QGuiApplication.clipboard()
        self._clip.dataChanged.connect(self._on_clipboard_changed)
        self._last_clip = ""

    def _on_clipboard_changed(self) -> None:
        try:
            if self.db.get_setting("clipboard_watch", "1") != "1":
                return
            text = (self._clip.text() or "").strip()
        except Exception:  # noqa: BLE001
            return
        if not text or text == self._last_clip or len(text) > 2048:
            return
        self._last_clip = text

        kind = detect_kind(text)
        if kind in ("quark", "baidu", "aliyun", "xunlei", "p123"):
            self.parse_page.set_link(text)
            self._nav_to(2)
        elif text.startswith("magnet:"):
            q = parse_qs(urlparse(text).query)
            name = q.get("dn", ["磁力任务"])[0]
            # 避免重复建任务
            exists = any(
                t["url"] == text for t in self.db.list_tasks()
            )
            if not exists:
                self.manager.add_task(url=text, name=name, kind="bt")
                self._nav_to(0)

    # ---------- close ----------
    def closeEvent(self, event):  # noqa: N802
        try:
            self.manager.shutdown()
            self.db.close()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
