"""资源库页：卡片网格、分类筛选、搜索、导入、拖拽."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.library import Library
from app.core.media import PlaybackStore, is_media, open_with_system_player
from app.ui.player_dialog import open_media
from app.ui.widgets.flowlayout import FlowLayout
from app.ui.widgets.resource_card import ResourceCard
from app.utils import human_size

CATEGORIES = ["全部", "视频", "音频", "图片", "文档", "压缩包", "程序", "其他"]


class LibraryPage(QWidget):
    def __init__(self, library: Library, parent=None):
        super().__init__(parent)
        self.library = library
        self.current_cat = "全部"
        self.cards: dict[int, ResourceCard] = {}
        self.setAcceptDrops(True)
        self._build()
        self.refresh()

    # ---------- UI ----------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(16)

        head = QHBoxLayout()
        tbox = QVBoxLayout()
        tbox.setSpacing(2)
        title = QLabel("资源库")
        title.setObjectName("PageTitle")
        self.stat_lbl = QLabel("")
        self.stat_lbl.setObjectName("PageSub")
        tbox.addWidget(title)
        tbox.addWidget(self.stat_lbl)
        head.addLayout(tbox)
        head.addStretch(1)

        self.search = QLineEdit()
        self.search.setObjectName("SearchBox")
        self.search.setPlaceholderText("搜索文件名 / 标签 / 备注")
        self.search.setFixedWidth(190)
        self.search.textChanged.connect(self.refresh)
        head.addWidget(self.search)

        self.btn_import_file = QPushButton("导入文件")
        self.btn_import_file.setObjectName("Ghost")
        self.btn_import_file.setCursor(Qt.PointingHandCursor)
        self.btn_import_file.clicked.connect(self._import_files)
        self.btn_import_dir = QPushButton("导入文件夹")
        self.btn_import_dir.setObjectName("Ghost")
        self.btn_import_dir.setCursor(Qt.PointingHandCursor)
        self.btn_import_dir.clicked.connect(self._import_dir)
        # v1.5 截图/图片收藏：剪贴板截图一键入库、图片文件复制收藏
        self.btn_paste_shot = QPushButton("粘贴截图入库")
        self.btn_paste_shot.setObjectName("Primary")
        self.btn_paste_shot.setCursor(Qt.PointingHandCursor)
        self.btn_paste_shot.setToolTip(
            "把剪贴板里的截图/图片保存到资源库（也可在此页按 Ctrl+V）")
        self.btn_paste_shot.clicked.connect(self.paste_clipboard_image)
        self.btn_import_image = QPushButton("收藏图片")
        self.btn_import_image.setObjectName("Ghost")
        self.btn_import_image.setCursor(Qt.PointingHandCursor)
        self.btn_import_image.setToolTip("把图片文件复制一份进截图收藏目录并登记")
        self.btn_import_image.clicked.connect(self._import_images)
        head.addWidget(self.btn_paste_shot)
        head.addWidget(self.btn_import_image)
        head.addWidget(self.btn_import_file)
        head.addWidget(self.btn_import_dir)
        root.addLayout(head)

        # 分类 chips
        crow = QHBoxLayout()
        crow.setSpacing(8)
        self.cat_btns: dict[str, QPushButton] = {}
        for name in CATEGORIES:
            b = QPushButton(name)
            b.setObjectName("Chip")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=name: self._set_cat(n))
            crow.addWidget(b)
            self.cat_btns[name] = b
        crow.addStretch(1)
        root.addLayout(crow)
        self._update_cat_style()

        # 卡片滚动区
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.host = QWidget()
        self.host.setObjectName("ScrollHost")
        self.host.setStyleSheet("QWidget#ScrollHost { background: transparent; }")
        self.flow = FlowLayout(self.host, margin=0, h_spacing=16, v_spacing=16)
        self.scroll.setWidget(self.host)

        self.empty_lbl = QLabel("资源库是空的\n把文件或文件夹拖进来，或点右上角「导入」")
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.empty_lbl.setStyleSheet("color:#B0B7C3;font-size:13px;background:transparent;")
        self.empty_lbl.setMinimumHeight(220)

        root.addWidget(self.empty_lbl)
        root.addWidget(self.scroll, 1)

    # ---------- filters ----------
    def _set_cat(self, name: str) -> None:
        self.current_cat = name
        self._update_cat_style()
        self.refresh()

    def _update_cat_style(self) -> None:
        for k, b in self.cat_btns.items():
            b.setChecked(k == self.current_cat)

    def refresh(self) -> None:
        self.flow.clear()
        self.cards.clear()
        rows = self.library.search(
            keyword=self.search.text().strip(), category=self.current_cat
        )
        for r in rows:
            card = ResourceCard(r)
            card.open_requested.connect(self._open_resource)
            card.menu_requested.connect(self._show_menu)
            self.flow.addWidget(card)
            self.cards[int(r["id"])] = card

        stats = self.library.stats()
        self.stat_lbl.setText(
            f"共 {stats['count']} 个文件 · {human_size(stats['total_size'])} · 双击打开/播放，右键管理"
        )
        has = bool(rows)
        self.scroll.setVisible(has)
        self.empty_lbl.setVisible(not has)

    # ---------- actions ----------
    def _import_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "选择要导入的文件")
        if files:
            n = self.library.import_paths(files)
            self._notify_import(n)

    def _import_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择要导入的文件夹")
        if d:
            n = self.library.import_paths([d])
            self._notify_import(n)

    # ---------- v1.5 截图/图片收藏 ----------
    def paste_clipboard_image(self) -> bool:
        """剪贴板图片 → PNG 字节 → 资源库。成功返回 True。"""
        clip = QGuiApplication.clipboard()
        try:
            img = clip.image()
        except Exception:  # noqa: BLE001
            img = None
        if img is None or img.isNull():
            QMessageBox.information(
                self, "没有图片",
                "剪贴板里没有图片。先用系统截图（Win+Shift+S）截一张，"
                "或复制一张图片，再点「粘贴截图入库」。")
            return False
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        data = bytes(buf.data())
        buf.close()
        rid = self.library.import_image_bytes(data, tags="截图")
        if rid is None:
            QMessageBox.warning(self, "保存失败", "这张图片没能保存，请重试。")
            return False
        self.current_cat = "图片"
        self._update_cat_style()
        self.refresh()
        self.stat_lbl.setText("截图已保存到资源库（图片分类）· " + self.stat_lbl.text())
        return True

    def _import_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择要收藏的图片", "",
            "图片 (*.png *.jpg *.jpeg *.gif *.bmp *.webp)")
        if not files:
            return
        n = 0
        for f in files:
            if self.library.import_image_file(f) is not None:
                n += 1
        self.current_cat = "图片"
        self._update_cat_style()
        self.refresh()
        self.stat_lbl.setText(
            f"已收藏 {n} 张图片（重复图片只保留一份）· " + self.stat_lbl.text())

    def keyPressEvent(self, event):  # noqa: N802
        from PySide6.QtGui import QKeySequence
        if event.matches(QKeySequence.Paste):
            if self.paste_clipboard_image():
                event.accept()
                return
        super().keyPressEvent(event)

    def _notify_import(self, n: int) -> None:
        self.refresh()
        if n == 0:
            QMessageBox.information(self, "提示", "没有新增文件（可能已在资源库中）。")

    def _open_resource(self, rid: int) -> None:
        row = self.library.db.get_resource(rid)
        if not row:
            return
        p = Path(row["path"])
        if not p.exists():
            QMessageBox.warning(self, "文件不存在", f"找不到文件：\n{p}")
            return
        if is_media(str(p)):
            store = PlaybackStore(self.library.db.get_setting,
                                  self.library.db.set_setting)
            open_media(self, str(p), store)
            return
        ok, err = open_with_system_player(str(p))
        if not ok:
            QMessageBox.warning(self, "打开失败", err)

    def _show_menu(self, rid: int, pos) -> None:
        row = self.library.db.get_resource(rid)
        if not row:
            return
        menu = QMenu(self)
        act_play = (menu.addAction("播放（记住位置）")
                    if is_media(row["path"]) else None)
        act_open = menu.addAction("打开文件")
        act_dir = menu.addAction("打开所在文件夹")
        act_tag = menu.addAction("编辑标签")
        act_note = menu.addAction("编辑备注")
        menu.addSeparator()
        act_del = menu.addAction("从资源库移除")
        chosen = menu.exec(pos)
        if act_play is not None and chosen == act_play:
            self._open_resource(rid)
        elif chosen == act_open:
            self._open_resource(rid)
        elif chosen == act_dir:
            p = Path(row["path"])
            if p.exists():
                open_with_system_player(str(p.parent))
        elif chosen == act_tag:
            text, ok = QInputDialog.getText(
                self, "编辑标签", "多个标签用逗号分隔：", text=row.get("tags", "")
            )
            if ok:
                self.library.set_tags(rid, text)
                self.refresh()
        elif chosen == act_note:
            text, ok = QInputDialog.getText(
                self, "编辑备注", "备注：", text=row.get("note", "")
            )
            if ok:
                self.library.set_note(rid, text)
                self.refresh()
        elif chosen == act_del:
            self.library.delete(rid)
            self.refresh()

    # ---------- drag & drop ----------
    def dragEnterEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        paths = []
        for u in event.mimeData().urls():
            if u.isLocalFile():
                paths.append(u.toLocalFile())
        if paths:
            n = self.library.import_paths(paths)
            self.refresh()
            if n:
                self.stat_lbl.setText(
                    f"已导入 {n} 个文件 · " + self.stat_lbl.text()
                )
