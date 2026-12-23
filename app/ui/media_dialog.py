"""媒体解析对话框（v1.7，学 yt-dlp -F/--list-subs/播放列表）。

入口在下载页「媒体解析」按钮。流程：粘贴直链/.m3u8 → 解析格式与
字幕轨 → 选一路格式（+勾选字幕）→ 按文件名模板加入下载队列；
或粘贴 m3u 播放列表链接/选本地文件 → 条目勾选批量入队。

只解析直链与 HLS 播放列表公开信息，不解析各视频站私有接口，
不绕 DRM/付费墙/登录限制（对话框里明说）。
"""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.core.db import Database
from app.core.manager import DownloadManager
from app.core.media_probe import (RIGHTS_NOTICE, ProbeError,
                                  download_subtitle, fetch_playlist,
                                  probe_media)
from app.core.naming import DEFAULT_TEMPLATE, render_output_name


class _ProbeThread(QThread):
    done = Signal(object, object)   # (ProbeResult|None, PlaylistResult|None)
    failed = Signal(str)

    def __init__(self, source: str, as_playlist: bool, parent=None):
        super().__init__(parent)
        self._source = source
        self._as_playlist = as_playlist

    def run(self) -> None:
        try:
            if self._as_playlist:
                self.done.emit(None, fetch_playlist(self._source))
            else:
                self.done.emit(probe_media(self._source), None)
        except ProbeError as e:
            self.failed.emit(str(e))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"解析异常：{e}")


class MediaDialog(QDialog):
    """格式 / 字幕 / 播放列表三合一入口（深浅色走全局 QSS，不写死颜色）。"""

    def __init__(self, db: Database, manager: DownloadManager,
                 parent=None, initial_url: str = ""):
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self._probe = None
        self._playlist = None
        self._worker: _ProbeThread | None = None
        self.setWindowTitle("媒体解析 · 格式 / 字幕 / 播放列表")
        self.setMinimumSize(640, 560)
        self._build()
        if initial_url:
            self.input.setText(initial_url)

    def _build(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        v.addWidget(QLabel(
            "粘贴直链媒体或 .m3u8：解析可选格式（分辨率/码率/编码）与字幕轨；\n"
            "或粘贴 m3u 播放列表链接 / 选择本地 .m3u 文件，条目批量入队。"))
        rights = QLabel(RIGHTS_NOTICE)
        rights.setObjectName("Hint")
        rights.setWordWrap(True)
        v.addWidget(rights)

        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(
            "https://example.com/video.m3u8 或直链 .mp4，或播放列表 .m3u")
        self.input.returnPressed.connect(lambda: self._parse(False))
        row.addWidget(self.input, 1)
        self.btn_file = QPushButton("选 .m3u 文件")
        self.btn_file.setObjectName("Ghost")
        self.btn_file.setCursor(Qt.PointingHandCursor)
        self.btn_file.clicked.connect(self._pick_file)
        row.addWidget(self.btn_file)
        v.addLayout(row)

        brow = QHBoxLayout()
        self.btn_probe = QPushButton("解析格式 / 字幕")
        self.btn_probe.setObjectName("Primary")
        self.btn_probe.setCursor(Qt.PointingHandCursor)
        self.btn_probe.clicked.connect(lambda: self._parse(False))
        self.btn_playlist = QPushButton("解析播放列表")
        self.btn_playlist.setObjectName("Ghost")
        self.btn_playlist.setCursor(Qt.PointingHandCursor)
        self.btn_playlist.clicked.connect(lambda: self._parse(True))
        brow.addWidget(self.btn_probe)
        brow.addWidget(self.btn_playlist)
        brow.addStretch(1)
        v.addLayout(brow)

        self.status = QLabel("解析后在这里选择格式、字幕或播放列表条目")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        v.addWidget(QLabel("可选格式（单选，默认最高码率）/ 播放列表条目（可多选）"))
        self.format_list = QListWidget()
        self.format_list.setMinimumHeight(130)
        v.addWidget(self.format_list, 1)

        v.addWidget(QLabel("字幕轨（勾选后随所选格式一起下载，vtt 自动转 srt）"))
        self.sub_list = QListWidget()
        self.sub_list.setMaximumHeight(96)
        v.addWidget(self.sub_list)

        trow = QHBoxLayout()
        trow.addWidget(QLabel("文件名模板"))
        self.template_edit = QLineEdit(
            self.db.get_setting("output_template", DEFAULT_TEMPLATE)
            or DEFAULT_TEMPLATE)
        self.template_edit.setToolTip(
            "占位符：%(title)s %(ext)s %(resolution)s %(format_id)s "
            "%(playlist_index)03d %(playlist_title)s；只生成文件名，"
            "路径分隔符会被清洗")
        self.template_edit.textChanged.connect(self._update_preview)
        trow.addWidget(self.template_edit, 1)
        v.addLayout(trow)
        self.preview = QLabel("")
        self.preview.setObjectName("Hint")
        v.addWidget(self.preview)

        arow = QHBoxLayout()
        arow.addStretch(1)
        self.btn_download = QPushButton("下载所选格式")
        self.btn_download.setObjectName("Primary")
        self.btn_download.setCursor(Qt.PointingHandCursor)
        self.btn_download.clicked.connect(self._download_selected)
        self.btn_enqueue = QPushButton("播放列表入队")
        self.btn_enqueue.setObjectName("Ghost")
        self.btn_enqueue.setCursor(Qt.PointingHandCursor)
        self.btn_enqueue.clicked.connect(self._enqueue_playlist)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setObjectName("Ghost")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.reject)
        arow.addWidget(self.btn_enqueue)
        arow.addWidget(self.btn_download)
        arow.addWidget(self.btn_close)
        v.addLayout(arow)
        self._update_preview()

    # ---------- 解析 ----------
    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 m3u 播放列表", "", "播放列表 (*.m3u *.m3u8);;所有文件 (*)")
        if path:
            self.input.setText(path)
            self._parse(True)

    def _parse(self, as_playlist: bool) -> None:
        source = self.input.text().strip()
        if not source:
            self.status.setText("请先粘贴链接或选择 .m3u 文件")
            return
        # .m3u（非 .m3u8）链接默认按播放列表解析
        if not as_playlist and source.lower().split("?")[0].endswith(".m3u"):
            as_playlist = True
        self.btn_probe.setEnabled(False)
        self.btn_playlist.setEnabled(False)
        self.status.setText("正在解析，请稍候…")
        self._worker = _ProbeThread(source, as_playlist, self)
        self._worker.done.connect(self._on_parsed)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_failed(self, msg: str) -> None:
        self.btn_probe.setEnabled(True)
        self.btn_playlist.setEnabled(True)
        self.status.setText(f"解析失败：{msg}")

    def _on_parsed(self, probe, playlist) -> None:
        self.btn_probe.setEnabled(True)
        self.btn_playlist.setEnabled(True)
        self._probe, self._playlist = probe, playlist
        self.format_list.clear()
        self.sub_list.clear()
        if playlist is not None:
            if playlist.is_hls:
                self.status.setText(playlist.note
                                    + "；请点「解析格式 / 字幕」")
                return
            self.status.setText(
                f"播放列表：{len(playlist.entries)} 条"
                + (f"，跳过重复 {playlist.duplicates} 条"
                   if playlist.duplicates else "")
                + (f"（{playlist.note}）" if playlist.note else "")
                + "；勾选后点「播放列表入队」")
            for e in playlist.entries:
                item = QListWidgetItem(f"{e.index}. {e.title}  {e.url}")
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                item.setData(Qt.UserRole, e)
                self.format_list.addItem(item)
            self._update_preview()
            return
        self.status.setText(f"{probe.title} · {probe.note}")
        best = probe.best_format
        for f in probe.formats:
            item = QListWidgetItem(f.label)
            item.setData(Qt.UserRole, f)
            self.format_list.addItem(item)
            if best is not None and f.format_id == best.format_id:
                self.format_list.setCurrentItem(item)
        for s in probe.subtitles:
            item = QListWidgetItem(s.label)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if s.is_default else Qt.Unchecked)
            item.setData(Qt.UserRole, s)
            self.sub_list.addItem(item)
        if not probe.subtitles:
            item = QListWidgetItem("（没有发现字幕轨）")
            item.setFlags(Qt.NoItemFlags)
            self.sub_list.addItem(item)
        self.format_list.currentItemChanged.connect(
            lambda *_: self._update_preview())
        self._update_preview()

    # ---------- 模板预览 / 下载 ----------
    def _selected_format(self):
        item = self.format_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _update_preview(self) -> None:
        template = self.template_edit.text().strip() or DEFAULT_TEMPLATE
        if self._playlist is not None and self._playlist.entries:
            e = self._playlist.entries[0]
            name = render_output_name(template, {
                "title": e.title, "ext": "mp4",
                "playlist_index": e.index,
                "playlist_title": self._playlist.title})
            self.preview.setText(f"文件名预览（第 1 条）：{name}")
        elif self._probe is not None:
            f = self._selected_format()
            name = render_output_name(template, {
                "title": self._probe.title,
                "ext": (f.ext if f else "ts"),
                "resolution": f.resolution if f else "",
                "height": f.height if f else 0,
                "format_id": f.format_id if f else ""})
            self.preview.setText(f"文件名预览：{name}")
        else:
            self.preview.setText(
                "文件名预览：" + render_output_name(
                    template, {"title": "示例标题", "ext": "mp4",
                               "resolution": "1920x1080",
                               "playlist_index": 1}))

    def _download_selected(self) -> None:
        if self._probe is None:
            QMessageBox.information(
                self, "提示", "请先点「解析格式 / 字幕」解析直链或 .m3u8。")
            return
        fmt = self._selected_format()
        if fmt is None:
            QMessageBox.information(self, "提示", "请先选择一路格式。")
            return
        if self._probe.encrypted_method:
            QMessageBox.warning(
                self, "加密流",
                f"这是加密流（{self._probe.encrypted_method}），"
                "迅羽不解密、不会下载。")
            return
        template = self.template_edit.text().strip() or DEFAULT_TEMPLATE
        self.db.set_setting("output_template", template)
        name = render_output_name(template, {
            "title": self._probe.title, "ext": fmt.ext or "ts",
            "resolution": fmt.resolution, "height": fmt.height,
            "width": fmt.width, "format_id": fmt.format_id})
        self.manager.add_task(url=fmt.url, name=name, kind=fmt.kind,
                              total_size=fmt.size if not fmt.size_estimated
                              else 0, note="媒体解析选定格式")
        subs = []
        for i in range(self.sub_list.count()):
            item = self.sub_list.item(i)
            if item.checkState() == Qt.Checked:
                track = item.data(Qt.UserRole)
                if track is not None:
                    subs.append(track)
        msg = f"已加入下载队列：{name}（格式 {fmt.format_id}）"
        if subs:
            save_dir = self.db.get_setting("download_dir")
            stem = Path(name).stem

            def _fetch_subs() -> None:
                for track in subs:
                    try:
                        download_subtitle(track, save_dir, stem)
                    except Exception:  # noqa: BLE001 字幕失败不影响主任务
                        pass

            threading.Thread(target=_fetch_subs, daemon=True,
                             name="xy-subs").start()
            msg += f"；{len(subs)} 条字幕下载中（存到下载目录，vtt 转 srt）"
        QMessageBox.information(self, "已加入下载", msg)
        self.accept()

    def _enqueue_playlist(self) -> None:
        if self._playlist is None or not self._playlist.entries:
            QMessageBox.information(
                self, "提示", "请先点「解析播放列表」解析 m3u 链接或文件。")
            return
        entries = []
        for i in range(self.format_list.count()):
            item = self.format_list.item(i)
            if item.checkState() == Qt.Checked:
                entries.append(item.data(Qt.UserRole))
        if not entries:
            QMessageBox.information(self, "提示", "请先勾选要入队的条目。")
            return
        template = self.template_edit.text().strip() or DEFAULT_TEMPLATE
        self.db.set_setting("output_template", template)
        r = self.manager.add_playlist_entries(
            entries, template=template,
            playlist_title=self._playlist.title)
        msg = f"已入队 {r['added']} 条"
        if r["duplicates"]:
            msg += f"，跳过重复 {r['duplicates']} 条"
        if r["truncated"]:
            msg += "，超过上限已截断"
        QMessageBox.information(self, "播放列表入队", msg)
        self.accept()
