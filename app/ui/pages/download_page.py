"""下载页：任务列表 + 新建下载 + 筛选."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.clipboard_links import ClipboardLinkTracker
from app.core.db import Database
from app.core.link_parser import detect_kind, suggested_name, task_kind_for_url
from app.core.manager import DownloadManager
from app.core.media import (PlaybackStore, open_with_system_player,
                            preview_candidate, preview_unavailable_reason)
from app.ui.player_dialog import open_media
from app.core.batch import parse_batch_text
from app.core.checksum import compute_hash, verify_file
from app.core.task_ops import SORT_KEYS, export_tasks, sort_tasks
from app.utils import human_speed
from app.ui.widgets.speed_graph import SpeedGraph
from app.ui.widgets.task_card import TaskCard

FILTERS = [("all", "全部"), ("active", "下载中"), ("done", "已完成"), ("paused", "已暂停")]


class DownloadPage(QWidget):
    # 剪贴板横幅里点网盘链接「去解析」/ 图片「保存到资源库」时通知主窗口
    parse_requested = Signal(str)
    image_save_requested = Signal()
    banner_changed = Signal(bool)  # 横幅出现/消失，侧边栏加提醒点
    verify_done = Signal(int, str)  # v1.6 校验线程回主线程显示结果

    def __init__(self, db: Database, manager: DownloadManager, parent=None):
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self.cards: dict[int, TaskCard] = {}
        self.filter_key = "all"
        self.search_text = ""
        self.sort_key = db.get_setting("task_sort", "added_desc") or "added_desc"
        self._clip_tracker = ClipboardLinkTracker()
        self._clip_links = []      # 横幅当前提示的链接
        self._clip_image = False   # 横幅当前提示的是剪贴板图片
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
        sub = QLabel("多线程 · 断点续传 · 磁力/HLS/FTP/ed2k/网盘链接")
        self.sub_lbl = sub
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
        self.btn_clip = QPushButton("检测剪贴板")
        self.btn_clip.setObjectName("Ghost")
        self.btn_clip.setCursor(Qt.PointingHandCursor)
        self.btn_clip.setToolTip(
            "手动检测剪贴板里的下载链接/截图（监听关闭时也能用）")
        self.btn_clip.clicked.connect(self._detect_clipboard_manual)
        head.addWidget(self.btn_clip)
        head.addWidget(self.btn_pause_all)
        head.addWidget(self.btn_resume_all)
        self.speed_graph = SpeedGraph()
        head.addWidget(self.speed_graph)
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
        self.input.setPlaceholderText(
            "粘贴 HTTP(S) 直链、.m3u8、ftp://、磁力或 ed2k 链接，回车即可开始下载")
        self.input.setMinimumHeight(38)
        self.input.returnPressed.connect(self._add_from_input)
        self.btn_add = QPushButton("新建下载")
        self.btn_add.setObjectName("Primary")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_from_input)
        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText("备注（可选，如：给爸妈的）")
        self.note_input.setMinimumHeight(38)
        self.note_input.setFixedWidth(190)
        self.note_input.returnPressed.connect(self._add_from_input)
        add_row.addWidget(self.input, 1)
        add_row.addWidget(self.note_input)
        add_row.addWidget(self.btn_add)
        root.addWidget(add_card)

        # v1.5 剪贴板横幅：非模态提示，不抢焦点、不自动下载
        self.clip_banner = QFrame()
        self.clip_banner.setObjectName("ClipBanner")
        from PySide6.QtWidgets import QSizePolicy as _SP
        self.clip_banner.setSizePolicy(_SP.Expanding, _SP.Fixed)
        brow = QHBoxLayout(self.clip_banner)
        brow.setContentsMargins(14, 10, 14, 10)
        brow.setSpacing(10)
        self.clip_lbl = QLabel()
        self.clip_lbl.setObjectName("ClipBannerText")
        self.clip_lbl.setWordWrap(True)
        brow.addWidget(self.clip_lbl, 1)
        self.btn_clip_add = QPushButton("添加下载")
        self.btn_clip_add.setObjectName("Primary")
        self.btn_clip_add.setCursor(Qt.PointingHandCursor)
        self.btn_clip_add.clicked.connect(self._clip_add)
        self.btn_clip_ignore = QPushButton("忽略")
        self.btn_clip_ignore.setObjectName("Ghost")
        self.btn_clip_ignore.setCursor(Qt.PointingHandCursor)
        self.btn_clip_ignore.clicked.connect(self._clip_ignore)
        brow.addWidget(self.btn_clip_add)
        brow.addWidget(self.btn_clip_ignore)
        self.clip_banner.setVisible(False)
        root.addWidget(self.clip_banner)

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
        self.btn_batch = QPushButton("批量添加")
        self.btn_batch.setObjectName("Ghost")
        self.btn_batch.setCursor(Qt.PointingHandCursor)
        self.btn_batch.setToolTip("一次粘贴多条链接；支持 file[001-010].zip 通配符展开")
        self.btn_batch.clicked.connect(self._batch_dialog)
        self.btn_media = QPushButton("媒体解析")
        self.btn_media.setObjectName("Ghost")
        self.btn_media.setCursor(Qt.PointingHandCursor)
        self.btn_media.setToolTip(
            "解析直链/.m3u8 的可选格式与字幕轨，或 m3u 播放列表批量入队；"
            "只下载你有权下载的内容，不绕 DRM/付费墙")
        self.btn_media.clicked.connect(lambda: self._media_dialog())
        self.btn_export = QPushButton("导出清单")
        self.btn_export.setObjectName("Ghost")
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.setToolTip("把任务清单导出为 JSON（不含密码/Cookie），可备份或换机导入")
        self.btn_export.clicked.connect(self._export_tasks)
        self.btn_import = QPushButton("导入清单")
        self.btn_import.setObjectName("Ghost")
        self.btn_import.setCursor(Qt.PointingHandCursor)
        self.btn_import.setToolTip("导入迅羽导出的任务清单（以暂停状态导入，不擅自下载）")
        self.btn_import.clicked.connect(self._import_tasks)
        frow.addWidget(self.btn_batch)
        frow.addWidget(self.btn_media)
        frow.addWidget(self.btn_export)
        frow.addWidget(self.btn_import)
        frow.addStretch(1)
        self.sort_combo = QComboBox()
        for key, label in SORT_KEYS:
            self.sort_combo.addItem(label, key)
        idx = self.sort_combo.findData(self.sort_key)
        self.sort_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        frow.addWidget(self.sort_combo)
        self.search = QLineEdit()
        self.search.setObjectName("SearchBox")
        self.search.setPlaceholderText("搜索名称 / 备注 / 标签")
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self._on_search)
        frow.addWidget(self.search)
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
        self.verify_done.connect(self._on_verify_done)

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
        for t in sort_tasks(self.db.list_tasks(keyword=self.search_text),
                            self.sort_key):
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

    def _update_stats(self) -> None:
        tasks = self.db.list_tasks()
        active = [t for t in tasks if t["status"] == "downloading"]
        done = sum(1 for t in tasks if t["status"] == "completed")
        speed = sum(float(t.get("speed") or 0) for t in active)
        if hasattr(self, "speed_graph"):
            self.speed_graph.push(speed)
        self.sub_lbl.setText(
            f"共 {len(tasks)} 个任务 · 下载中 {len(active)} · 已完成 {done}"
            + (f" · 总速度 {human_speed(speed)}" if active else ""))

    def _update_empty(self) -> None:
        self._update_stats()
        if self.search_text:
            self.empty_lbl.setText(
                f"没有找到与「{self.search_text}」相关的任务\n"
                "试试搜文件名、备注或标签，或清空搜索框")
        else:
            self.empty_lbl.setText(
                "还没有下载任务\n在上方粘贴链接，或到「链接解析」导入网盘分享")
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
            try:
                t = self.db.get_task(tid)
            except Exception:  # noqa: BLE001  关窗后数据库已关闭，忽略尾随刷新
                return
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
        if text.lower().split("?")[0].endswith(".m3u"):
            # v1.7 m3u 播放列表：去媒体解析里勾选条目批量入队
            self._media_dialog(text)
            return
        kind = detect_kind(text)
        if kind in ("quark", "baidu", "aliyun", "xunlei", "p123"):
            QMessageBox.information(
                self, "提示",
                "这是网盘分享链接，请到「链接解析」页面解析后再下载。")
            return
        if kind in ("magnet", "direct", "hls", "ftp", "ed2k"):
            url = text if kind in ("magnet", "ed2k") else text.split()[0]
            self.manager.add_task(url=url, name=suggested_name(url),
                                  kind=task_kind_for_url(url),
                                  note=self.note_input.text().strip())
        else:
            QMessageBox.information(
                self, "提示",
                "请输入 http(s) 直链、.m3u8 流媒体、ftp:// 文件、magnet: 磁力或 ed2k:// 电驴链接。")
            return
        self.input.clear()
        self.note_input.clear()

    def _on_search(self, text: str) -> None:
        self.search_text = text.strip()
        self.refresh()

    # ---------- v1.5 剪贴板横幅 ----------
    def offer_clipboard_text(self, text: str, force: bool = False) -> bool:
        """剪贴板文本里有下载链接就出横幅提示；返回是否提示了。"""
        links = self._clip_tracker.offer(text, force=force)
        if not links:
            return False
        return self.offer_links(links, force=force)

    def offer_links(self, links, force: bool = False) -> bool:
        """直接提示一组已识别链接（自动档处理完磁力后提示剩下的直链）。"""
        self._clip_tracker.mark_seen(list(links))
        existing = {t["url"] for t in self.db.list_tasks()}
        fresh = [l for l in links if l.url not in existing]
        if not fresh:
            if force:
                self._show_banner("剪贴板里的链接已经在下载任务中了", [])
            return False
        self._show_banner_links(fresh)
        return True

    def _set_banner_visible(self, visible: bool) -> None:
        self.clip_banner.setVisible(visible)
        self.banner_changed.emit(visible)

    def offer_clipboard_image(self) -> None:
        self._clip_links = []
        self._clip_image = True
        self.clip_lbl.setText("检测到剪贴板里有一张图片（截图），要保存到资源库吗？")
        self.btn_clip_add.setText("保存到资源库")
        self.btn_clip_add.setVisible(True)
        self._set_banner_visible(True)

    def _show_banner_links(self, links) -> None:
        self._clip_links = list(links)
        self._clip_image = False
        if len(links) == 1:
            link = links[0]
            self.clip_lbl.setText(f"剪贴板里有下载链接：{link.label}")
            self.btn_clip_add.setText("去解析" if link.is_cloud else "添加下载")
        else:
            labels = "、".join(l.label for l in links[:3])
            more = f" 等 {len(links)} 条" if len(links) > 3 else ""
            self.clip_lbl.setText(f"剪贴板里有 {len(links)} 条链接：{labels}{more}")
            self.btn_clip_add.setText("全部添加")
        self.btn_clip_add.setVisible(True)
        self._set_banner_visible(True)

    def _show_banner(self, text: str, links) -> None:
        self._clip_links = list(links)
        self._clip_image = False
        self.clip_lbl.setText(text)
        self.btn_clip_add.setVisible(False)
        self._set_banner_visible(True)

    def show_clip_message(self, text: str) -> None:
        self._show_banner(text, [])

    def _clip_add(self) -> None:
        if self._clip_image:
            self._clip_image = False
            self._set_banner_visible(False)
            self.image_save_requested.emit()
            return
        links, self._clip_links = self._clip_links, []
        self._set_banner_visible(False)
        existing = {t["url"] for t in self.db.list_tasks()}
        added = 0
        for link in links:
            if link.is_cloud:
                self.parse_requested.emit(link.url)
            elif link.url not in existing:
                self.manager.add_task(
                    url=link.url, name=suggested_name(link.url),
                    kind=task_kind_for_url(link.url),
                    note="剪贴板识别添加")
                added += 1
        if added:
            self.refresh()

    def _clip_ignore(self) -> None:
        self._clip_tracker.mark_seen(self._clip_links)
        self._clip_links = []
        self._clip_image = False
        self._set_banner_visible(False)

    def _detect_clipboard_manual(self) -> None:
        clip = QGuiApplication.clipboard()
        text = (clip.text() or "").strip()
        if text and self.offer_clipboard_text(text, force=True):
            return
        try:
            img = clip.image()
        except Exception:  # noqa: BLE001
            img = None
        if img is not None and not img.isNull():
            self.offer_clipboard_image()
            return
        if text:
            self._show_banner("剪贴板里没有可下载的链接（支持直链/磁力/ed2k/ftp/网盘分享）", [])
        else:
            self._show_banner("剪贴板是空的：先复制一个下载链接或截一张图，再点检测", [])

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
            p = Path(fp) if fp else None
            target = (p.parent if p and p.exists()
                      else Path(t.get("save_dir") or "."))
            ok, err = open_with_system_player(str(target))
            if not ok:
                QMessageBox.warning(self, "打开失败", err)
        elif act == "note":
            self._edit_note(tid)
        elif act in ("up", "down"):
            if self.manager.move_task(tid, act):
                self.sort_key = "queue"
                idx = self.sort_combo.findData("queue")
                self.sort_combo.setCurrentIndex(idx)
                self.refresh()
        elif act == "limit":
            self._edit_limit(tid)
        elif act == "verify":
            self._verify_dialog(tid)
        elif act == "play":
            t = self.db.get_task(tid)
            if not t:
                return
            target = preview_candidate(t)
            if target is None:
                QMessageBox.information(
                    self, "还不能预览", preview_unavailable_reason(t))
                return
            store = PlaybackStore(self.db.get_setting, self.db.set_setting)
            open_media(self, target.path, store, note=target.note)

    def _edit_note(self, tid: int) -> None:
        t = self.db.get_task(tid)
        if not t:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("下载备注")
        dlg.setMinimumWidth(380)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(f"给「{t.get('name') or '这个下载'}」写备注，之后可按备注搜索"))
        note_edit = QLineEdit(t.get("note") or "")
        note_edit.setPlaceholderText("备注，如：给爸妈的 / 工作用 / 已看完")
        tags_edit = QLineEdit(t.get("tags") or "")
        tags_edit.setPlaceholderText("标签，多个用逗号分隔，如：家庭,重要")
        v.addWidget(note_edit)
        v.addWidget(tags_edit)
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Save).setText("保存")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)
        if dlg.exec() == QDialog.Accepted:
            self.manager.set_task_note(tid, note_edit.text().strip(),
                                       tags_edit.text().strip())
            self.refresh()

    def _on_sort_changed(self, _idx: int) -> None:
        self.sort_key = self.sort_combo.currentData() or "added_desc"
        self.db.set_setting("task_sort", self.sort_key)
        self.refresh()

    def _batch_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("批量添加下载")
        dlg.setMinimumSize(560, 420)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            "每行一条链接（直链/.m3u8/ftp/磁力/ed2k），# 开头为注释；\n"
            "支持通配符展开如 file[001-010].zip；行尾可加 sha256=<64位> 完成自动校验；\n"
            "网盘分享链接请到「链接解析」。重复链接会自动跳过。"))
        edit = QPlainTextEdit()
        edit.setPlaceholderText("https://example.com/a.zip\nhttps://example.com/file[001-010].zip")
        v.addWidget(edit, 1)
        note_edit = QLineEdit()
        note_edit.setPlaceholderText("统一备注（可选）")
        v.addWidget(note_edit)
        preview = QLabel("粘贴链接后这里显示可添加条数")
        preview.setObjectName("Hint")
        v.addWidget(preview)

        def _preview() -> None:
            r = parse_batch_text(edit.toPlainText())
            text = f"可添加 {len(r.items)} 条"
            if r.cloud:
                text += f" · 网盘链接 {r.cloud} 条（需去链接解析）"
            if r.invalid:
                text += f" · 无法识别 {r.invalid} 行"
            if r.truncated:
                text += " · 超过上限已截断（最多 500 条）"
            preview.setText(text)

        edit.textChanged.connect(_preview)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("全部添加")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)
        if dlg.exec() == QDialog.Accepted and edit.toPlainText().strip():
            r = self.manager.add_batch(edit.toPlainText(),
                                       note=note_edit.text().strip())
            msg = f"已添加 {r['added']} 条"
            if r["duplicates"]:
                msg += f"，跳过重复 {r['duplicates']} 条"
            if r["cloud"]:
                msg += f"，网盘链接 {r['cloud']} 条请去链接解析"
            if r["invalid"]:
                msg += f"，无法识别 {r['invalid']} 行"
            self.show_clip_message(msg)
            self.refresh()

    def _export_tasks(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出任务清单", "xunyu-tasks.json", "JSON (*.json)")
        if not path:
            return
        data = export_tasks(self.db.list_tasks())
        try:
            Path(path).write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return
        self.show_clip_message(
            f"已导出 {len(data['tasks'])} 条任务（不含密码/Cookie）")

    def _import_tasks(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入任务清单", "", "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            r = self.manager.import_tasks(data)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "导入失败", str(e))
            return
        self.show_clip_message(
            f"已导入 {r['added']} 条（暂停状态，点继续才下载）"
            + (f"，跳过重复 {r['duplicates']} 条" if r["duplicates"] else "")
            + (f"，跳过无效 {r['skipped']} 条" if r["skipped"] else ""))
        self.refresh()

    def _edit_limit(self, tid: int) -> None:
        t = self.db.get_task(tid)
        if not t:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("单任务限速")
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            f"给「{t.get('name') or '这个任务'}」单独限速（KB/s，0=不限）。\n"
            "与全局限速同时存在时取更严的一个；进行中的任务即时生效。"))
        spin = QSpinBox()
        spin.setRange(0, 1048576)
        spin.setSingleStep(128)
        spin.setValue(int(t.get("speed_limit_kbps") or 0))
        v.addWidget(spin)
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Save).setText("保存")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)
        if dlg.exec() == QDialog.Accepted:
            self.manager.set_task_speed_limit(tid, spin.value())
            self.refresh()

    def _verify_dialog(self, tid: int) -> None:
        t = self.db.get_task(tid)
        if not t or not t.get("file_path"):
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("校验文件")
        dlg.setMinimumWidth(460)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            f"文件：{t.get('name') or t['file_path']}\n"
            "粘贴官方公布的哈希（MD5/SHA-1/SHA-256/SHA-512）比对；"
            "留空则只计算 SHA-256 并记录。"))
        edit = QLineEdit(t.get("expected_sha256") or t.get("sha256") or "")
        edit.setPlaceholderText("期望哈希（可留空）")
        v.addWidget(edit)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("开始校验")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)
        if dlg.exec() != QDialog.Accepted:
            return
        expected = edit.text().strip()
        path = t["file_path"]
        self.show_clip_message("正在校验文件哈希，大文件需要一点时间…")

        def _work() -> None:
            try:
                if expected:
                    ok, algo, actual = verify_file(path, expected)
                    if algo == "sha256":
                        self.db.update_task(
                            tid, sha256=actual if ok else "")
                    msg = (f"校验一致（{algo.upper()}）：文件完整"
                           if ok else
                           f"校验不一致（{algo.upper()}）：实际 {actual}，"
                           "文件可能损坏或来源不对，请重新下载")
                else:
                    actual = compute_hash(path, "sha256")
                    self.db.update_task(tid, sha256=actual)
                    msg = f"SHA-256：{actual}（已记录）"
            except (OSError, ValueError) as e:
                msg = f"校验失败：{e}"
            self.verify_done.emit(tid, msg)

        threading.Thread(target=_work, daemon=True,
                         name=f"xy-verify-{tid}").start()

    def _on_verify_done(self, _tid: int, msg: str) -> None:
        self.show_clip_message(msg)
        self.refresh()

    def _media_dialog(self, initial_url: str = "") -> None:
        from app.ui.media_dialog import MediaDialog
        dlg = MediaDialog(self.db, self.manager, self,
                          initial_url=initial_url or self.input.text().strip())
        if dlg.exec() == QDialog.Accepted:
            self.input.clear()
            self.refresh()

    def add_external(self, url: str, name: str = "", kind: str = "http") -> None:
        self.manager.add_task(url=url, name=name, kind=kind)
