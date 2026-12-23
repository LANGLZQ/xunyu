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

from app.core.media import is_media
from app.core.task_ops import task_file_state
from app.utils import human_eta, human_size, human_speed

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
    # action: pause/resume/cancel/open/play/note/up/down/limit/verify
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
        if self.task.get("kind") == "ed2k":
            return "ED2K"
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
        self.badge.setObjectName("BadgeLabel")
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
        self.status_lbl.setObjectName("StatusPill")
        top.addWidget(self.name_lbl, 1)
        top.addWidget(self.status_lbl, 0)
        mid.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        mid.addWidget(self.bar)

        # v1.5 下载笔记：备注/标签一行（没写就不占地方）
        self.note_lbl = QLabel()
        self.note_lbl.setObjectName("NoteLabel")
        self.note_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.note_lbl.setWordWrap(False)
        mid.addWidget(self.note_lbl)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.meta_lbl = QLabel()
        self.meta_lbl.setObjectName("MetaLabel")
        # 长报错不能把右侧按钮挤出卡片
        self.meta_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.meta_lbl.setWordWrap(False)
        bottom.addWidget(self.meta_lbl, 1)
        self.btn_toggle = QPushButton()
        self.btn_toggle.setObjectName("SmallGhost")
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._on_toggle)
        self.btn_play = QPushButton("播放")
        self.btn_play.setObjectName("SmallGhost")
        self.btn_play.setCursor(Qt.PointingHandCursor)
        self.btn_play.setToolTip("播放已下载的音视频；未下完也可预览已下部分")
        self.btn_play.clicked.connect(
            lambda: self.action.emit(self.task["id"], "play"))
        self.btn_note = QPushButton("备注")
        self.btn_note.setObjectName("SmallGhost")
        self.btn_note.setCursor(Qt.PointingHandCursor)
        self.btn_note.setToolTip("给这个下载写备注/标签，之后能按备注搜索")
        self.btn_note.clicked.connect(
            lambda: self.action.emit(self.task["id"], "note"))
        self.btn_open = QPushButton("打开目录")
        self.btn_open.setObjectName("SmallGhost")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(lambda: self.action.emit(self.task["id"], "open"))
        self.btn_up = QPushButton("↑")
        self.btn_up.setObjectName("SmallGhost")
        self.btn_up.setCursor(Qt.PointingHandCursor)
        self.btn_up.setToolTip("队列上移（更早下载）")
        self.btn_up.clicked.connect(lambda: self.action.emit(self.task["id"], "up"))
        self.btn_down = QPushButton("↓")
        self.btn_down.setObjectName("SmallGhost")
        self.btn_down.setCursor(Qt.PointingHandCursor)
        self.btn_down.setToolTip("队列下移（更晚下载）")
        self.btn_down.clicked.connect(lambda: self.action.emit(self.task["id"], "down"))
        self.btn_limit = QPushButton("限速")
        self.btn_limit.setObjectName("SmallGhost")
        self.btn_limit.setCursor(Qt.PointingHandCursor)
        self.btn_limit.setToolTip("给这个任务单独限速（0=不限，进行中即时生效）")
        self.btn_limit.clicked.connect(lambda: self.action.emit(self.task["id"], "limit"))
        self.btn_verify = QPushButton("校验")
        self.btn_verify.setObjectName("SmallGhost")
        self.btn_verify.setCursor(Qt.PointingHandCursor)
        self.btn_verify.setToolTip("计算文件哈希并与期望值比对（MD5/SHA-1/SHA-256/SHA-512）")
        self.btn_verify.clicked.connect(lambda: self.action.emit(self.task["id"], "verify"))
        self.btn_cancel = QPushButton("移除")
        self.btn_cancel.setObjectName("DangerGhost")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(lambda: self.action.emit(self.task["id"], "cancel"))
        bottom.addWidget(self.btn_toggle)
        bottom.addWidget(self.btn_up)
        bottom.addWidget(self.btn_down)
        bottom.addWidget(self.btn_limit)
        bottom.addWidget(self.btn_verify)
        bottom.addWidget(self.btn_play)
        bottom.addWidget(self.btn_note)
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
        # v1.8 学 Motrix 2.6：已完成但成品被移走/删除时标注「文件缺失」，
        # 任务记录保留，文件放回原路径自动恢复「已完成」
        missing = task_file_state(t) == "missing"
        color = "#FF7D00" if missing else STATUS_COLOR.get(st, "#86909C")
        self.status_lbl.setText("文件缺失" if missing
                                else STATUS_TEXT.get(st, st))
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        self.status_lbl.setStyleSheet(
            f"background:rgba({r},{g},{b},0.12);color:{color};"
            "border-radius:8px;padding:2px 8px;font-size:11px;"
            "font-weight:600;")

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

        limit_kbps = int(t.get("speed_limit_kbps") or 0)
        limit_text = f" · 限速 {limit_kbps} KB/s" if limit_kbps else ""
        if st == "completed" and missing:
            self.meta_lbl.setText(
                f"成品文件不在原位置了：{t.get('file_path') or ''}"
                "（放回原路径自动恢复，或移除任务重新下载）")
            self.meta_lbl.setToolTip(t.get("file_path") or "")
        elif st == "completed":
            sha_text = " · SHA-256 已验证" if t.get("sha256") else ""
            self.meta_lbl.setText(
                f"共 {human_size(total or downloaded)} · 已完成{sha_text}")
        elif st == "failed":
            err = t.get("error") or "下载失败"
            self.meta_lbl.setText(err[:90])
            self.meta_lbl.setToolTip(err)
        elif st == "paused":
            pct = f" · {downloaded * 100 // total}%" if total else ""
            self.meta_lbl.setText(
                f"{human_size(downloaded)} / {human_size(total)}{pct} · 已暂停{limit_text}")
        elif st == "downloading":
            pct = f" · {downloaded * 100 // total}%" if total else ""
            eta = human_eta(total, downloaded, speed)
            eta_text = f" · 剩余{eta}" if eta else ""
            self.meta_lbl.setText(
                f"{human_size(downloaded)} / {human_size(total)}{pct}"
                f" · {human_speed(speed)}{eta_text}{limit_text}")
        elif st == "queued":
            self.meta_lbl.setText(
                f"等待开始 · {human_size(total) if total else '大小未知'}{limit_text}")
        else:
            self.meta_lbl.setText("")

        self.meta_lbl.setObjectName(
            "ErrorLabel" if st == "failed" else "MetaLabel")
        self.meta_lbl.style().unpolish(self.meta_lbl)
        self.meta_lbl.style().polish(self.meta_lbl)
        self.btn_toggle.setVisible(st in ("downloading", "queued", "paused", "failed"))
        self.btn_toggle.setText("继续" if st in ("paused", "failed") else "暂停")
        media = is_media(t.get("name") or "") or is_media(t.get("file_path") or "")
        self.btn_play.setVisible(
            media and st in ("downloading", "paused", "completed", "failed"))
        self.btn_play.setText("播放" if st == "completed" else "预览")
        note = (t.get("note") or "").strip()
        tags = [x for x in (t.get("tags") or "").split(",") if x.strip()]
        note_text = "  ".join(
            ([f"备注：{note}"] if note else [])
            + ([" ".join(f"#{x.strip()}" for x in tags)] if tags else []))
        self.note_lbl.setText(note_text)
        self.note_lbl.setToolTip(note_text)
        self.note_lbl.setVisible(bool(note_text))
        self.setFixedHeight(128 if note_text else 106)
        self.btn_note.setText("改备注" if note_text else "备注")
        self.btn_open.setVisible(bool(t.get("file_path") or t.get("save_dir")))
        reorderable = st in ("queued", "paused", "failed")
        self.btn_up.setVisible(reorderable)
        self.btn_down.setVisible(reorderable)
        self.btn_limit.setVisible(st != "completed")
        self.btn_limit.setText(f"限速{limit_kbps}K" if limit_kbps else "限速")
        self.btn_verify.setVisible(st == "completed" and bool(t.get("file_path")) and not missing)
        self.btn_cancel.setText("移除" if st in ("completed", "failed", "paused") else "取消")
