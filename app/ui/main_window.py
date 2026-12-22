"""主窗口：侧边导航 + 页面栈 + 剪贴板监听."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.ui.theme import get_qss, resolve_mode
from app.core.db import Database
from app.core.library import Library
from app.core.clipboard_links import extract_download_links
from app.core.manager import DownloadManager
from app.core.task_ops import notification_text, should_notify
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
        self.settings_page = SettingsPage(db, vault=manager.vault)
        for page in (
            self.download_page,
            self.library_page,
            self.parse_page,
            self.settings_page,
        ):
            self.stack.addWidget(page)
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.settings_page.theme_changed.connect(self.apply_theme)
        self.download_page.parse_requested.connect(self._on_parse_requested)
        self.download_page.image_save_requested.connect(
            self._on_image_save_requested)
        self.download_page.banner_changed.connect(self._on_banner_changed)
        self.apply_theme(self.db.get_setting("ui_theme", "system"))
        self._nav_to(0)
        self._init_clipboard()
        self._quitting = False
        self._init_tray()
        self.manager.task_finished.connect(self._on_task_finished)

    def apply_theme(self, mode: str) -> None:
        system_dark = False
        try:
            hints = QGuiApplication.styleHints()
            system_dark = hints.colorScheme() == Qt.ColorScheme.Dark
        except Exception:  # noqa: BLE001
            pass
        QApplication.instance().setStyleSheet(
            get_qss(resolve_mode(mode or "system", system_dark)))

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
        self.btn_theme = QPushButton("切换深/浅色")
        self.btn_theme.setObjectName("NavBtn")
        self.btn_theme.setCursor(Qt.PointingHandCursor)
        self.btn_theme.clicked.connect(self._toggle_theme)
        v.addWidget(self.btn_theme)
        tip = QLabel(f"v{__version__}\n本地单机版 · 数据存于本机")
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        v.addWidget(tip)
        return sb

    def _toggle_theme(self) -> None:
        cur = self.db.get_setting("ui_theme", "system")
        system_dark = False
        try:
            system_dark = (QGuiApplication.styleHints().colorScheme()
                           == Qt.ColorScheme.Dark)
        except Exception:  # noqa: BLE001
            pass
        now = resolve_mode(cur, system_dark)
        new = "light" if now == "dark" else "dark"
        self.db.set_setting("ui_theme", new)
        self.apply_theme(new)
        self.settings_page._load()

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
        self._last_clip_image_key = ""

    def _on_banner_changed(self, visible: bool) -> None:
        """横幅在下载页等用户确认时，侧边栏「下载」加提醒点（不跳页打扰）。"""
        buttons = self._nav_group.buttons()
        if buttons:
            buttons[0].setText("下载 ●" if visible else "下载")

    def _on_parse_requested(self, url: str) -> None:
        self.parse_page.set_link(url)
        self._nav_to(2)

    def _on_image_save_requested(self) -> None:
        if self.library_page.paste_clipboard_image():
            self._nav_to(1)

    def _on_clipboard_changed(self) -> None:
        """v1.5：默认只在下载页横幅提示，不自动下载、不抢焦点。

        设置「自动」档保留旧行为（磁力/ed2k 自动建任务、网盘自动跳
        解析页）；http/ftp 直链在任何档位都只提示，避免复制网页链接
        就误下载。剪贴板图片只提示保存到资源库，绝不自动落盘。
        """
        try:
            if self.db.get_setting("clipboard_watch", "1") != "1":
                return
            text = (self._clip.text() or "").strip()
        except Exception:  # noqa: BLE001
            return
        if text and text != self._last_clip and len(text) <= 20000:
            self._last_clip = text
            if self._handle_clipboard_text(text):
                return
        # 没有链接文本时，再看是不是图片（截图）
        if not text:
            try:
                img = self._clip.image()
            except Exception:  # noqa: BLE001
                img = None
            if img is not None and not img.isNull():
                import hashlib
                raw = bytes(img.bits())
                sample = raw[:65536] + raw[len(raw) // 2:len(raw) // 2 + 65536] + raw[-65536:]
                key = (f"{img.width()}x{img.height()}:"
                       + hashlib.sha256(sample).hexdigest()[:16])
                if key != self._last_clip_image_key:
                    self._last_clip_image_key = key
                    self.download_page.offer_clipboard_image()

    def _handle_clipboard_text(self, text: str) -> bool:
        links = extract_download_links(text)
        if not links:
            return False
        action = self.db.get_setting("clipboard_action", "prompt")
        if action == "auto":
            existing = {t["url"] for t in self.db.list_tasks()}
            handled = False
            for link in links:
                if link.is_cloud:
                    self._on_parse_requested(link.url)
                    handled = True
                elif link.kind in ("magnet", "ed2k") and link.url not in existing:
                    self.manager.add_task(
                        url=link.url,
                        kind="bt" if link.kind == "magnet" else "ed2k")
                    handled = True
            if handled:
                # http/ftp 等剩下的仍走横幅提示
                rest = [l for l in links
                        if not l.is_cloud and l.kind not in ("magnet", "ed2k")]
                if rest:
                    self.download_page.offer_links(rest)
                return True
        # prompt 档（默认）：只出横幅，用户确认才添加
        return self.download_page.offer_clipboard_text(text)

    # ---------- v1.6 托盘与完成通知（学 Motrix/qBittorrent） ----------
    def _init_tray(self) -> None:
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = self.style().standardIcon(QStyle.SP_ArrowDown)
        self.setWindowIcon(icon)
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip("迅羽 · 下载与资源库")
        menu = QMenu()
        menu.addAction("打开迅羽", self._show_from_tray)
        menu.addAction("全部暂停", self.manager.pause_all)
        menu.addAction("全部继续", self.manager.resume_all)
        menu.addSeparator()
        menu.addAction("退出", self._quit_from_tray)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: self._show_from_tray()
            if reason == QSystemTrayIcon.DoubleClick else None)
        tray.show()
        self.tray = tray

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        self._quitting = True
        self.close()

    def _on_task_finished(self, tid: int, status: str, name: str) -> None:
        if not should_notify(
                self.db.get_setting("notify_on_complete", "1"), status):
            return
        if self.tray is None or not self.tray.supportsMessages():
            return
        task = self.db.get_task(tid) or {}
        title, body = notification_text(
            status, name, int(task.get("total_size") or 0))
        self.tray.showMessage(
            title, body,
            QSystemTrayIcon.Information if status == "completed"
            else QSystemTrayIcon.Warning, 6000)

    # ---------- close ----------
    def closeEvent(self, event):  # noqa: N802
        # v1.6 可选：关闭最小化到托盘后台继续下（默认关，不改原习惯）
        if (not self._quitting and self.tray is not None
                and self.db.get_setting("close_to_tray", "0") == "1"):
            event.ignore()
            self.hide()
            if self.tray.supportsMessages():
                self.tray.showMessage(
                    "迅羽", "已最小化到托盘，下载在后台继续；托盘菜单可退出",
                    QSystemTrayIcon.Information, 4000)
            return
        try:
            self.manager.shutdown()
            self.db.close()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
