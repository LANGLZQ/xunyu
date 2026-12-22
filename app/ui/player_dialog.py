"""媒体播放：优先内嵌 QtMultimedia，没有就用系统默认播放器（v1.4）。

QtMultimedia 在 PySide6-Addons 里，不在 Essentials（迅羽打包用的就是
Essentials 以控制体积），所以默认安装下走系统播放器；用户环境装了完整
PySide6 时自动用内嵌播放，并支持播放位置记忆/续播。系统播放器播到哪
迅羽拿不到，不假装能续播，只提示已有记录。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, \
    QPushButton, QSlider, QVBoxLayout
from PySide6.QtCore import Qt, QUrl

from app.core.media import PlaybackStore, format_position, \
    open_with_system_player

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAS_EMBEDDED = True
except Exception:  # noqa: BLE001  Essentials 无此模块，属预期
    HAS_EMBEDDED = False


def embedded_available() -> bool:
    return HAS_EMBEDDED


class PlayerDialog(QDialog):
    """内嵌播放器（仅 HAS_EMBEDDED 时构造）。"""

    def __init__(self, path: str, store: PlaybackStore, parent=None,
                 note: str = ""):
        super().__init__(parent)
        self._path = path
        self._store = store
        self._pending_seek = store.resume_position(path)
        self.setWindowTitle(Path(path).name)
        self.resize(880, 560)

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._video = QVideoWidget(self)
        self._player.setVideoOutput(self._video)
        self._player.setSource(QUrl.fromLocalFile(path))

        self._slider = QSlider(Qt.Horizontal, self)
        self._slider.setRange(0, 0)
        self._slider.sliderMoved.connect(
            lambda v: self._player.setPosition(v))
        self._time_lbl = QLabel("0:00 / 0:00", self)
        self._btn = QPushButton("暂停", self)
        self._btn.clicked.connect(self._toggle)
        self._err_lbl = QLabel("", self)
        self._err_lbl.setWordWrap(True)

        row = QHBoxLayout()
        row.addWidget(self._btn)
        row.addWidget(self._slider, 1)
        row.addWidget(self._time_lbl)
        root = QVBoxLayout(self)
        if note:
            note_lbl = QLabel(note, self)
            note_lbl.setWordWrap(True)
            note_lbl.setObjectName("Muted")
            root.addWidget(note_lbl)
        root.addWidget(self._video, 1)
        root.addLayout(row)
        root.addWidget(self._err_lbl)

        self._player.positionChanged.connect(self._on_position)
        self._player.durationChanged.connect(self._on_duration)
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.errorOccurred.connect(
            lambda _e, msg: self._err_lbl.setText(
                f"播放出错：{msg}（可关掉后用系统播放器打开）"))
        self._player.play()

    def _toggle(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _on_state(self, state) -> None:
        self._btn.setText(
            "暂停" if state == QMediaPlayer.PlayingState else "播放")

    def _on_duration(self, duration_ms: int) -> None:
        self._slider.setRange(0, max(0, duration_ms))
        if self._pending_seek and duration_ms:
            self._player.setPosition(int(self._pending_seek * 1000))
            self._err_lbl.setText(
                f"已从上次位置 {format_position(self._pending_seek)} 续播")
            self._pending_seek = 0

    def _on_position(self, pos_ms: int) -> None:
        if not self._slider.isSliderDown():
            self._slider.setValue(pos_ms)
        dur = self._player.duration()
        self._time_lbl.setText(
            f"{format_position(pos_ms / 1000)} / {format_position(dur / 1000)}")

    def _save(self) -> None:
        try:
            self._store.save_position(
                self._path, self._player.position() / 1000,
                self._player.duration() / 1000)
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event):  # noqa: N802
        self._save()
        self._player.stop()
        super().closeEvent(event)


def open_media(parent, path: str, store: PlaybackStore,
               note: str = "") -> bool:
    """打开媒体：有内嵌用内嵌（可续播），否则系统默认播放器。"""
    if HAS_EMBEDDED:
        dlg = PlayerDialog(path, store, parent, note=note)
        dlg.exec()
        return True
    ok, err = open_with_system_player(path)
    if not ok:
        QMessageBox.warning(parent, "打开失败", err)
        return False
    resume = store.resume_position(path)
    tips = []
    if note:
        tips.append(note)
    if resume:
        tips.append(
            f"上次内嵌播放到 {format_position(resume)}；当前是系统播放器，"
            "迅羽无法替它续播，请手动拖到该位置")
    if tips:
        QMessageBox.information(parent, "已用系统默认播放器打开",
                                "\n".join(tips))
    return True
