"""下载任务卡片."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from app.utils import human_size, human_speed

STATUS_TEXT = {
    "queued": "排队中",
    "downloading": "下载中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "canceled": "已取消",
}
STATUS_COLOR = {
    "queued": "#86909C",
    "downloading": "#3D7EFF",
    "paused": "#FF7D00",
    "completed": "#00B578",
    "failed": "#F53F3F",
    "canceled": "#86909C",
}


class TaskCard(QFrame):
    # action: pause / resume / cancel / open
    action = Signal(int, str)

    def __init__(self, task: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("TaskCard")
        self.task = dict(task)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(106)
        self._build()
        self.apply(self.task)

    def _badge_text(self) -> str:
        if self.task.get("kind") == "bt":
            return "BT"
        if self.task.get("kind") == "hls":
            return "HLS"
        if self.task.get("kind") == "ftp":
            return "FTP"
        name = self.task.get("name") or ""
        ext = Path(name).suffix.replace(".", "").upper()[:4]
        return ext or "FILE"

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(14)

        self.badge = QLabel()
        self.badge.setFixedSize(46, 46)
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setStyleSheet(
            "background:#EAF1FF;color:#3D7EFF;border-radius:12px;font-size:11px;font-weight:700;"
        )
        root.addWidget(self.badge, 0, Qt.AlignTop)

        mid = QVBoxLayout()
        mid.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_lbl = QLabel()
        self.name_lbl.setStyleSheet("font-size:14px;font-weight:600;background:transparent;")
        self.name_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.name_lbl.setWordWrap(False)
        self.name_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_lbl = QLabel()
        self.status_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.status_lbl.setStyleSheet("background:transparent;font-size:12px;font-weight:600;")
        top.addWidget(self.name_lbl, 1)
        top.addWidget(self.status_lbl, 0)
        mid.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        mid.addWidget(self.bar)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.meta_lbl = QLabel()
        self.meta_lbl.setStyleSheet("color:#86909C;font-size:12px;background:transparent;")
        bottom.addWidget(self.meta_lbl, 1)
        self.btn_toggle = QPushButton()
        self.btn_toggle.setObjectName("SmallGhost")
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._on_toggle)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.setObjectName("SmallGhost")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(lambda: self.action.emit(self.task["id"], "open"))
        self.btn_cancel = QPushButton("移除")
        self.btn_cancel.setObjectName("DangerGhost")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(lambda: self.action.emit(self.task["id"], "cancel"))
        bottom.addWidget(self.btn_toggle)
        bottom.addWidget(self.btn_open)
        bottom.addWidget(self.btn_cancel)
        mid.addLayout(bottom)

        root.addLayout(mid, 1)

    def _on_toggle(self) -> None:
        st = self.task.get("status")
        if st in ("paused", "failed"):
            self.action.emit(self.task["id"], "resume")
        elif st in ("downloading", "queued"):
            self.action.emit(self.task["id"], "pause")

    def apply(self, fields: dict) -> None:
        self.task.update(fields)
        t = self.task
        name = t.get("name") or t.get("url") or "未命名"
        self.name_lbl.setText(name)
        self.name_lbl.setToolTip(name)
        self.badge.setText(self._badge_text())

        st = t.get("status", "queued")
        color = STATUS_COLOR.get(st, "#86909C")
        self.status_lbl.setText(STATUS_TEXT.get(st, st))
        self.status_lbl.setStyleSheet(f"background:transparent;font-size:12px;font-weight:600;color:{color};")

        total = int(t.get("total_size") or 0)
        downloaded = int(t.get("downloaded") or 0)
        speed = float(t.get("speed") or 0)
        if total > 0:
            # QProgressBar 范围是 32 位整数，大文件按千分比缩放避免溢出
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(min(downloaded, total) * 1000 / total))
        else:
            self.bar.setRange(0, 0 if st == "downloading" else 1)
            self.bar.setValue(0 if st == "downloading" else 1)

        if st == "completed":
            self.meta_lbl.setText(f"共 {human_size(total or downloaded)} · 已完成")
        elif st == "failed":
            self.meta_lbl.setText((t.get("error") or "下载失败")[:90])
        elif st == "paused":
            self.meta_lbl.setText(f"{human_size(downloaded)} / {human_size(total)} · 已暂停")
        elif st == "downloading":
            self.meta_lbl.setText(
                f"{human_size(downloaded)} / {human_size(total)} · {human_speed(speed)}"
            )
        elif st == "queued":
            self.meta_lbl.setText(f"等待开始 · {human_size(total) if total else '大小未知'}")
        else:
            self.meta_lbl.setText("")

        self.btn_toggle.setVisible(st in ("downloading", "queued", "paused", "failed"))
        self.btn_toggle.setText("继续" if st in ("paused", "failed") else "暂停")
        self.btn_open.setVisible(st == "completed" and bool(t.get("file_path")))
        self.btn_cancel.setText("移除" if st in ("completed", "failed", "paused") else "取消")
