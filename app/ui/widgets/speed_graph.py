"""总速度曲线小图（v1.6，学 qBittorrent/Motrix 速度图）。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from app.core.task_ops import SpeedHistory
from app.utils import human_speed


class SpeedGraph(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = SpeedHistory(capacity=60)
        self.setFixedSize(168, 34)
        self.setToolTip("最近约 1 分钟总下载速度曲线")

    def push(self, bps: float) -> None:
        self.history.push(bps)
        self.setToolTip(
            f"最近约 1 分钟总速度 · 峰值 {human_speed(self.history.peak)}"
            f" · 平均 {human_speed(self.history.average)}")
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        painter.setPen(QPen(QColor(128, 128, 128, 90), 1))
        painter.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)
        samples = self.history.samples
        if len(samples) < 2 or self.history.peak <= 0:
            painter.setPen(QColor(140, 140, 140))
            painter.drawText(self.rect(), Qt.AlignCenter, "速度曲线")
            return
        peak = self.history.peak
        step = (w - 8) / max(len(samples) - 1, 1)
        painter.setPen(QPen(QColor("#3D7EFF"), 2))
        prev = None
        for i, v in enumerate(samples):
            x = 4 + i * step
            y = h - 4 - (v / peak) * (h - 10)
            if prev is not None:
                painter.drawLine(int(prev[0]), int(prev[1]), int(x), int(y))
            prev = (x, y)
