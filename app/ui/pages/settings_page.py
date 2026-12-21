"""设置页：下载目录、线程、并发、限速、剪贴板监听、自动入库、多网盘 Cookie."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.core.db import Database
from app.core.providers import CLOUD_PROVIDERS


class SettingsPage(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.cookie_edits: dict[str, QLineEdit] = {}
        self._build()
        self._load()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(12)

        title = QLabel("设置")
        title.setObjectName("PageTitle")
        sub = QLabel("修改后点击保存即可生效")
        sub.setObjectName("PageSub")
        root.addWidget(title)
        root.addWidget(sub)

        # 内容放滚动区，Cookie 条目多时也能完整看到
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("ScrollHost")
        host.setStyleSheet("QWidget#ScrollHost { background: transparent; }")
        outer = QVBoxLayout(host)
        outer.setContentsMargins(0, 0, 6, 0)
        outer.setSpacing(14)

        card = QFrame()
        card.setObjectName("Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 20, 20, 20)
        cv.setSpacing(12)

        # 下载目录
        cv.addWidget(self._label("默认下载目录"))
        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit()
        dir_row.addWidget(self.dir_edit, 1)
        btn_browse = QPushButton("选择…")
        btn_browse.setObjectName("Ghost")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(btn_browse)
        cv.addLayout(dir_row)

        # 线程数 / 并发 / 限速
        row2 = QHBoxLayout()
        row2.setSpacing(24)
        col_a = QVBoxLayout()
        col_a.addWidget(self._label("单任务线程数"))
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 32)
        col_a.addWidget(self.threads_spin)
        col_b = QVBoxLayout()
        col_b.addWidget(self._label("最大同时下载数"))
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 10)
        col_b.addWidget(self.concurrent_spin)
        col_c = QVBoxLayout()
        col_c.addWidget(self._label("全局限速（KB/s，0=不限）"))
        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 1048576)
        self.speed_spin.setSingleStep(128)
        col_c.addWidget(self.speed_spin)
        row2.addLayout(col_a)
        row2.addLayout(col_b)
        row2.addLayout(col_c)
        cv.addLayout(row2)

        # v1.2 计划任务/流量模式/本地接口（学 FDM/XDM/IDM）
        cv.addWidget(self._label("下载时段（计划任务，如 23:00-07:00，空=全天）"))
        self.download_window_edit = QLineEdit()
        self.download_window_edit.setPlaceholderText("23:00-07:00")
        cv.addWidget(self.download_window_edit)
        cv.addWidget(self._label("慢速时段 + 限速 KB/s（流量模式，如 09:00-18:00）"))
        slow_row = QHBoxLayout()
        self.slow_window_edit = QLineEdit()
        self.slow_window_edit.setPlaceholderText("09:00-18:00")
        self.slow_speed_spin = QSpinBox()
        self.slow_speed_spin.setRange(0, 1048576)
        slow_row.addWidget(self.slow_window_edit, 1)
        slow_row.addWidget(self.slow_speed_spin)
        cv.addLayout(slow_row)
        self.chk_category_dir = QCheckBox("按文件类型自动分文件夹（视频/音频/文档…）")
        self.chk_local_api = QCheckBox("本地接口接收浏览器下载任务（127.0.0.1:18080，重启生效）")
        cv.addWidget(self.chk_category_dir)
        cv.addWidget(self.chk_local_api)
        cv.addWidget(self._label("全部下载完成后（none=不动作 / shutdown=关机 / sleep=休眠）"))
        self.auto_shutdown_edit = QLineEdit()
        self.auto_shutdown_edit.setPlaceholderText("none")
        cv.addWidget(self.auto_shutdown_edit)

        self.chk_auto_lib = QCheckBox("下载完成后自动加入资源库")
        self.chk_clip = QCheckBox("监听剪贴板（复制磁力/网盘分享链接时自动新建或跳转解析）")
        cv.addWidget(self.chk_auto_lib)
        cv.addWidget(self.chk_clip)

        # 多网盘 Cookie
        cv.addSpacing(4)
        cv.addWidget(self._label("网盘 Cookie（可选；解析页按粘贴的链接类型自动匹配并记住填写内容）"))
        for p in CLOUD_PROVIDERS:
            crow = QHBoxLayout()
            crow.setSpacing(10)
            tag = QLabel(p.name)
            tag.setFixedWidth(78)
            tag.setStyleSheet("color:#4E5969;font-size:12px;background:transparent;")
            edit = QLineEdit()
            edit.setPlaceholderText(p.placeholder)
            edit.setToolTip(p.hint)
            crow.addWidget(tag)
            crow.addWidget(edit, 1)
            cv.addLayout(crow)
            self.cookie_edits[p.id] = edit
        # 兼容旧引用：夸克 Cookie 输入框
        self.cookie_edit = self.cookie_edits["quark"]

        save_row = QHBoxLayout()
        self.btn_save = QPushButton("保存设置")
        self.btn_save.setObjectName("Primary")
        self.btn_save.setCursor(Qt.PointingHandCursor)
        self.btn_save.clicked.connect(self._save)
        self.saved_lbl = QLabel("")
        self.saved_lbl.setStyleSheet("color:#00B578;font-size:12px;background:transparent;")
        save_row.addWidget(self.btn_save)
        save_row.addWidget(self.saved_lbl)
        save_row.addStretch(1)
        cv.addLayout(save_row)

        outer.addWidget(card)

        tip = QLabel(
            f"数据文件：{config.DB_PATH}\n"
            "提示：修改线程数/并发对新建任务生效；进行中的任务可在下载页暂停后继续。\n"
            "Cookie 仅保存在本机数据库，不会上传。"
        )
        tip.setObjectName("Hint")
        outer.addWidget(tip)
        outer.addStretch(1)

        scroll.setWidget(host)
        root.addWidget(scroll, 1)

    @staticmethod
    def _label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("font-size:12px;color:#86909C;background:transparent;")
        return lbl

    def _load(self) -> None:
        self.dir_edit.setText(self.db.get_setting("download_dir", str(config.DEFAULT_DOWNLOAD_DIR)))
        self.threads_spin.setValue(int(self.db.get_setting("threads", "8") or 8))
        self.concurrent_spin.setValue(int(self.db.get_setting("max_concurrent", "3") or 3))
        self.speed_spin.setValue(int(self.db.get_setting("speed_limit", "0") or 0))
        self.chk_auto_lib.setChecked(self.db.get_setting("auto_library", "1") == "1")
        self.chk_clip.setChecked(self.db.get_setting("clipboard_watch", "1") == "1")
        self.download_window_edit.setText(self.db.get_setting("download_window", ""))
        self.slow_window_edit.setText(self.db.get_setting("slow_window", ""))
        self.slow_speed_spin.setValue(int(self.db.get_setting("slow_speed_limit", "512") or 512))
        self.chk_category_dir.setChecked(self.db.get_setting("auto_category_dir", "0") == "1")
        self.chk_local_api.setChecked(self.db.get_setting("local_api", "1") == "1")
        self.auto_shutdown_edit.setText(self.db.get_setting("auto_shutdown", "none"))
        for p in CLOUD_PROVIDERS:
            self.cookie_edits[p.id].setText(self.db.get_setting(p.cookie_key, ""))

    def _browse_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择下载目录", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _save(self) -> None:
        d = self.dir_edit.text().strip() or str(config.DEFAULT_DOWNLOAD_DIR)
        os.makedirs(d, exist_ok=True)
        self.db.set_setting("download_dir", d)
        self.db.set_setting("threads", self.threads_spin.value())
        self.db.set_setting("max_concurrent", self.concurrent_spin.value())
        self.db.set_setting("speed_limit", self.speed_spin.value())
        self.db.set_setting("auto_library", "1" if self.chk_auto_lib.isChecked() else "0")
        self.db.set_setting("clipboard_watch", "1" if self.chk_clip.isChecked() else "0")
        self.db.set_setting("download_window", self.download_window_edit.text().strip())
        self.db.set_setting("slow_window", self.slow_window_edit.text().strip())
        self.db.set_setting("slow_speed_limit", self.slow_speed_spin.value())
        self.db.set_setting("auto_category_dir", "1" if self.chk_category_dir.isChecked() else "0")
        self.db.set_setting("local_api", "1" if self.chk_local_api.isChecked() else "0")
        act = self.auto_shutdown_edit.text().strip().lower()
        self.db.set_setting("auto_shutdown", act if act in ("shutdown", "sleep") else "none")
        for p in CLOUD_PROVIDERS:
            self.db.set_setting(p.cookie_key, self.cookie_edits[p.id].text().strip())
        self.saved_lbl.setText("已保存")
