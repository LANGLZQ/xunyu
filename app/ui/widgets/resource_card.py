"""资源库卡片."""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from app.utils import human_size

CAT_COLOR = {
    "视频": "#3D7EFF",
    "音频": "#9C6BFF",
    "图片": "#FF7D00",
    "文档": "#00B578",
    "压缩包": "#F53F3F",
    "程序": "#00A6A6",
    "其他": "#86909C",
}


class ResourceCard(QFrame):
    open_requested = Signal(int)
    menu_requested = Signal(int, QPoint)

    def __init__(self, res: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("ResourceCard")
        self.res = dict(res)
        self.setFixedSize(236, 158)
        self.setCursor(Qt.PointingHandCursor)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        cat = self.res.get("category", "其他")
        color = CAT_COLOR.get(cat, "#86909C")
        chip = QLabel(cat)
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        chip.setStyleSheet(
            f"background:rgba({r},{g},{b},0.10);color:{color};"
            "border-radius:7px;padding:3px 8px;font-size:11px;"
            "font-weight:600;")
        ext = self.res.get("ext", "").replace(".", "").upper() or "FILE"
        ext_lbl = QLabel(ext[:6])
        ext_lbl.setObjectName("ExtLabel")
        top.addWidget(chip)
        top.addStretch(1)
        top.addWidget(ext_lbl)
        root.addLayout(top)

        name = QLabel(self.res.get("name", "未命名"))
        name.setWordWrap(True)
        name.setMaximumHeight(42)
        name.setStyleSheet("font-size:13px;font-weight:600;background:transparent;")
        name.setToolTip(self.res.get("path", ""))
        root.addWidget(name)

        root.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        size_lbl = QLabel(human_size(self.res.get("size", 0)))
        size_lbl.setObjectName("MetaLabel")
        date = (self.res.get("created_at") or "")[:10]
        date_lbl = QLabel(date)
        date_lbl.setObjectName("MetaLabel")
        bottom.addWidget(size_lbl)
        bottom.addStretch(1)
        bottom.addWidget(date_lbl)
        root.addLayout(bottom)

        note = (self.res.get("note") or "").strip()
        if note:
            note_lbl = QLabel(f"备注：{note}")
            note_lbl.setObjectName("NoteLabel")
            note_lbl.setToolTip(note)
            root.addWidget(note_lbl)
        tags = (self.res.get("tags") or "").strip()
        if tags:
            tags_lbl = QLabel(" ".join(f"#{t}" for t in tags.split(",")[:3]))
            tags_lbl.setStyleSheet("color:#3D7EFF;font-size:11px;background:transparent;")
            root.addWidget(tags_lbl)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        self.open_requested.emit(int(self.res["id"]))
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        self.menu_requested.emit(int(self.res["id"]), event.globalPos())
        event.accept()
