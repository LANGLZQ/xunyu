"""下载页：任务列表 + 新建下载 + 筛选."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.db import Database
from app.core.manager import DownloadManager
from app.ui.widgets.task_card import TaskCard
from app.utils import filename_from_url

FILTERS = [("all", "全部"), ("active", "下载中"), ("done", "已完成"), ("paused", "已暂停")]


class DownloadPage(QWidget):
    def __init__(self, db: Database, manager: DownloadManager, parent=None):
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self.cards: dict[int, TaskCard] = {}
        self.filter_key = "all"
        self._pending: set[int] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._flush_pending)
        self._timer.start()
        self._build()
        self._connect()
        self.refresh()

    # ---------- UI ----------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(16)

        head = QHBoxLayout()
        tbox = QVBoxLayout()
        tbox.setSpacing(2)
        title = QLabel("下载")
        title.setObjectName("PageTitle")
        sub = QLabel("多线程 · 断点续传 · 磁力/网盘链接")
        sub.setObjectName("PageSub")
        tbox.addWidget(title)
        tbox.addWidget(sub)
        head.addLayout(tbox)
        head.addStretch(1)

        self.btn_pause_all = QPushButton("全部暂停")
        self.btn_pause_all.setObjectName("Ghost")
        self.btn_pause_all.setCursor(Qt.PointingHandCursor)
        self.btn_pause_all.clicked.connect(self.manager.pause_all)
        self.btn_resume_all = QPushButton("全部继续")
        self.btn_resume_all.setObjectName("Ghost")
        self.btn_resume_all.setCursor(Qt.PointingHandCursor)
        self.btn_resume_all.clicked.connect(self.manager.resume_all)
        head.addWidget(self.btn_pause_all)
        head.addWidget(self.btn_resume_all)
        root.addLayout(head)

        # 添加栏
        add_card = QFrame()
        add_card.setObjectName("Card")
        from PySide6.QtWidgets import QSizePolicy
        add_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        add_row = QHBoxLayout(add_card)
        add_row.setContentsMargins(12, 12, 12, 12)
        add_row.setSpacing(10)
        self.input = QLineEdit()
        self.input.setPlaceholderText("粘贴 HTTP(S) 直链或磁力链接，回车即可开始下载")
        self.input.setMinimumHeight(38)
        self.input.returnPressed.connect(self._add_from_input)
        self.btn_add = QPushButton("新建下载")
        self.btn_add.setObjectName("Primary")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_from_input)
        add_row.addWidget(self.input, 1)
        add_row.addWidget(self.btn_add)
        root.addWidget(add_card)

        # 筛选
        frow = QHBoxLayout()
        frow.setSpacing(8)
        self.filter_btns: dict[str, QPushButton] = {}
        for key, label in FILTERS:
            b = QPushButton(label)
            b.setObjectName("Chip")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            frow.addWidget(b)
            self.filter_btns[key] = b
        frow.addStretch(1)
        root.addLayout(frow)

        # 列表
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_host = QWidget()
        self.list_host.setObjectName("ScrollHost")
        self.list_host.setStyleSheet("QWidget#ScrollHost { background: transparent; }")
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(10)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(self.list_host)

        self.empty_lbl = QLabel("还没有下载任务\n在上方粘贴链接，或到「链接解析」导入网盘分享")
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.empty_lbl.setStyleSheet("color:#B0B7C3;font-size:13px;background:transparent;")
        self.empty_lbl.setMinimumHeight(220)

        root.addWidget(self.empty_lbl)
        root.addWidget(self.scroll, 1)
        self._update_filter_style()

    def _connect(self) -> None:
        self.manager.task_added.connect(self._on_added)
        self.manager.task_updated.connect(self._on_updated)
        self.manager.task_removed.connect(self._on_removed)

    # ---------- filters ----------
    def _set_filter(self, key: str) -> None:
        self.filter_key = key
        self._update_filter_style()
        self.refresh()

    def _update_filter_style(self) -> None:
        for k, b in self.filter_btns.items():
            b.setChecked(k == self.filter_key)

    def _match(self, task: dict) -> bool:
        st = task.get("status")
        if self.filter_key == "all":
            return True
        if self.filter_key == "active":
            return st in ("downloading", "queued")
        if self.filter_key == "done":
            return st == "completed"
        if self.filter_key == "paused":
            return st in ("paused", "failed")
        return True

    # ---------- list management ----------
    def refresh(self) -> None:
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.cards.clear()
        for t in self.db.list_tasks():
            if self._match(t):
                self._insert_card(t, at_end=True)
        self._update_empty()

    def _insert_card(self, task: dict, at_end: bool = True) -> TaskCard:
        card = TaskCard(task)
        card.action.connect(self._on_card_action)
        if at_end:
            idx = max(0, self.list_layout.count() - 1)
            self.list_layout.insertWidget(idx, card)
        else:
            # 顶部插入：index 0 在 stretch 之前
            self.list_layout.insertWidget(0, card)
        self.cards[int(task["id"])] = card
        return card

    def _update_empty(self) -> None:
        has = bool(self.cards)
        self.scroll.setVisible(has)
        self.empty_lbl.setVisible(not has)

    def _rebuild_if_needed(self) -> None:
        # 状态变化可能让任务进出筛选结果，简单起见按需整表刷新
        self.refresh()

    # ---------- events ----------
    def _on_added(self, tid: int) -> None:
        self._pending.discard(tid)
        self.refresh()

    def _on_updated(self, tid: int, fields: dict) -> None:
        self._pending.add(tid)

    def _flush_pending(self) -> None:
        if not self._pending:
            return
        ids = list(self._pending)
        self._pending.clear()
        need_refresh = False
        for tid in ids:
            t = self.db.get_task(tid)
            if not t:
                continue
            card = self.cards.get(tid)
            if card is None:
                if self._match(t):
                    need_refresh = True
            else:
                if not self._match(t):
                    need_refresh = True
                else:
                    card.apply(t)
        self._update_empty()
        if need_refresh:
            self.refresh()

    def _on_removed(self, tid: int) -> None:
        self._pending.discard(tid)
        self.refresh()

    # ---------- actions ----------
    def _add_from_input(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        if "pan.quark.cn" in text:
            QMessageBox.information(self, "提示", "这是夸克分享链接，请到「链接解析」页面解析后再下载。")
            return
        if text.startswith("magnet:"):
            q = parse_qs(urlparse(text).query)
            display = q.get("dn", ["磁力任务"])[0]
            self.manager.add_task(url=text, name=display, kind="bt")
        elif text.startswith(("http://", "https://")):
            name = filename_from_url(text.split()[0])
            self.manager.add_task(url=text.split()[0], name=name, kind="http")
        else:
            QMessageBox.information(self, "提示", "请输入 http(s) 链接或 magnet: 磁力链接。")
            return
        self.input.clear()

    def _on_card_action(self, tid: int, act: str) -> None:
        if act == "pause":
            self.manager.pause_task(tid)
        elif act == "resume":
            self.manager.resume_task(tid)
        elif act == "cancel":
            self.manager.cancel_task(tid)
        elif act == "open":
            t = self.db.get_task(tid)
            if not t:
                return
            fp = t.get("file_path") or ""
            if fp:
                p = Path(fp)
                target = p.parent if p.exists() else Path(t.get("save_dir") or ".")
                try:
                    os.startfile(str(target))  # type: ignore[attr-defined]
                except Exception:
                    pass

    def add_external(self, url: str, name: str = "", kind: str = "http") -> None:
        self.manager.add_task(url=url, name=name, kind=kind)
