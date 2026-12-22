"""链接解析页：直链 / 磁力 / 夸克分享链接 → 文件列表 → 一键下载."""
from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.db import Database
from app.core import cloud
from app.core.link_parser import (
    ParseResult,
    ParsedFile,
    detect_kind,
    fetch_p123_download_url,
    fetch_quark_download_url,
    parse_link,
)
from app.core.manager import DownloadManager
from app.core.providers import provider_by_id, provider_for_kind
from app.utils import human_size


class ParseThread(QThread):
    done = Signal(object)

    def __init__(self, text: str, cookie: str, parent=None):
        super().__init__(parent)
        self._text = text
        self._cookie = cookie

    def run(self) -> None:
        try:
            res = parse_link(self._text, self._cookie)
        except Exception as e:  # noqa: BLE001
            res = ParseResult(error=f"解析异常：{e}")
        self.done.emit(res)


class ParsePage(QWidget):
    def __init__(self, db: Database, manager: DownloadManager, parent=None):
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self._result: ParseResult | None = None
        self._files: list[ParsedFile] = []
        self._worker: ParseThread | None = None
        self._cookie_provider = "quark"
        self._build()
        self._load_cookie_for("quark")

    def _load_cookie_for(self, pid: str) -> None:
        prov = provider_by_id(pid)
        if prov is None:
            return
        self._cookie_provider = pid
        self.cookie_tag.setText(f"{prov.name} Cookie")
        self.cookie.setPlaceholderText(prov.placeholder)
        self.cookie.setToolTip(prov.hint)
        self.cookie.setText(self.db.get_setting(prov.cookie_key, ""))

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(16)

        title = QLabel("链接解析")
        title.setObjectName("PageTitle")
        sub = QLabel("支持直链、.m3u8、ftp://、magnet、ed2k、夸克/百度/123 分享；阿里/迅雷为识别+浏览器引导；Cookie 按链接自动匹配")
        sub.setObjectName("PageSub")
        root.addWidget(title)
        root.addWidget(sub)

        # 输入卡片
        card = QFrame()
        card.setObjectName("Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 16, 16, 16)
        cv.setSpacing(10)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText(
            "粘贴链接或整段分享文案，例如：\nhttps://pan.quark.cn/s/xxxx  提取码：1234\n或 https://example.com/file.zip / video.m3u8 / ftp://host/file.zip\n或 magnet:?xt=urn:btih:... / ed2k://|file|...|/"
        )
        self.input.setFixedHeight(74)
        self.input.textChanged.connect(self._on_input_changed)
        cv.addWidget(self.input)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.cookie_tag = QLabel("夸克网盘 Cookie")
        self.cookie_tag.setObjectName("Muted")
        self.cookie_tag.setFixedWidth(96)
        row.addWidget(self.cookie_tag)
        self.cookie = QLineEdit()
        self.cookie.setPlaceholderText("夸克 Cookie：登录 pan.quark.cn 后从浏览器请求头复制")
        self.cookie.setText(self.db.get_setting("quark_cookie", ""))
        row.addWidget(self.cookie, 1)
        self.btn_parse = QPushButton("解析")
        self.btn_parse.setObjectName("Primary")
        self.btn_parse.setCursor(Qt.PointingHandCursor)
        self.btn_parse.clicked.connect(self._on_parse)
        row.addWidget(self.btn_parse)
        self.btn_browser = QPushButton("在浏览器打开")
        self.btn_browser.setObjectName("Ghost")
        self.btn_browser.setCursor(Qt.PointingHandCursor)
        self.btn_browser.setToolTip("网盘分享在浏览器里登录自己的账号打开/转存")
        self.btn_browser.clicked.connect(self._open_in_browser)
        row.addWidget(self.btn_browser)
        cv.addLayout(row)
        root.addWidget(card)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("Muted")
        root.addWidget(self.status_lbl)

        # 结果区
        self.result_box = QFrame()
        self.result_box.setObjectName("Card")
        rv = QVBoxLayout(self.result_box)
        rv.setContentsMargins(16, 14, 16, 14)
        rv.setSpacing(10)
        self.result_title = QLabel("解析结果")
        self.result_title.setObjectName("CardTitle")
        rv.addWidget(self.result_title)

        self.file_list = QListWidget()
        self.file_list.setMinimumHeight(160)
        self.file_list.setStyleSheet(
            "QListWidget{background:transparent;border:none;}"
            "QListWidget::item{padding:8px 6px;border-bottom:1px solid #F2F4F8;}"
        )
        rv.addWidget(self.file_list, 1)

        brow = QHBoxLayout()
        self.btn_select_all = QPushButton("全选")
        self.btn_select_all.setObjectName("SmallGhost")
        self.btn_select_all.setCursor(Qt.PointingHandCursor)
        self.btn_select_all.clicked.connect(self._toggle_all)
        self.btn_download = QPushButton("下载选中")
        self.btn_download.setObjectName("Primary")
        self.btn_download.setCursor(Qt.PointingHandCursor)
        self.btn_download.clicked.connect(self._download_selected)
        brow.addWidget(self.btn_select_all)
        brow.addStretch(1)
        brow.addWidget(self.btn_download)
        rv.addLayout(brow)
        self.result_box.setVisible(False)
        root.addWidget(self.result_box, 1)

        self.empty_lbl = QLabel("解析后会在这里列出文件，勾选后点「下载选中」")
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.empty_lbl.setStyleSheet("color:#B0B7C3;font-size:13px;background:transparent;")
        self.empty_lbl.setMinimumHeight(140)
        root.addWidget(self.empty_lbl)
        root.addStretch(1)

    # ---------- parse ----------
    def set_link(self, text: str) -> None:
        self.input.setPlainText(text)

    def _on_input_changed(self) -> None:
        """粘贴链接后自动切换到对应网盘的 Cookie 输入框."""
        kind = detect_kind(self.input.toPlainText())
        prov = provider_for_kind(kind)
        if prov is None or prov.id == self._cookie_provider:
            return
        # 切换前把当前框里的 Cookie 存回原网盘
        old = provider_by_id(self._cookie_provider)
        if old is not None:
            self.db.set_setting(old.cookie_key, self.cookie.text().strip())
        self._load_cookie_for(prov.id)

    def _open_in_browser(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        links = cloud.extract_links(self.input.toPlainText())
        http_links = [u for u in links if u.startswith(("http://", "https://"))]
        if not http_links:
            QMessageBox.information(self, "提示", "输入框里没有可打开的 http(s) 链接。")
            return
        QDesktopServices.openUrl(QUrl(http_links[0]))

    def _on_parse(self) -> None:
        text = self.input.toPlainText().strip()
        if not text:
            self.status_lbl.setText("请先粘贴链接")
            return
        kind = detect_kind(text)
        prov = provider_for_kind(kind)
        cookie = self.cookie.text().strip()
        if prov is not None:
            if prov.id != self._cookie_provider:
                cookie = self.db.get_setting(prov.cookie_key, "") or cookie
                self._load_cookie_for(prov.id)
            if not cookie:
                cookie = self.db.get_setting(prov.cookie_key, "")
                if cookie:
                    self.cookie.setText(cookie)
            self.db.set_setting(prov.cookie_key, cookie)
        self.btn_parse.setEnabled(False)
        self.btn_parse.setText("解析中…")
        self.status_lbl.setText("正在解析，请稍候…")
        self._worker = ParseThread(text, cookie, self)
        self._worker.done.connect(self._on_parsed)
        self._worker.start()

    def _on_parsed(self, res: ParseResult) -> None:
        self.btn_parse.setEnabled(True)
        self.btn_parse.setText("解析")
        self._result = res
        self._files = list(res.files or [])
        self.file_list.clear()

        if not res.ok or not res.files:
            self.result_box.setVisible(False)
            self.empty_lbl.setVisible(True)
            msg = res.error or "解析失败"
            self.status_lbl.setText(f"解析失败：{msg}")
            return

        layer = "第一层条目" if res.kind == "quark" else "条目"
        self.status_lbl.setText(
            f"解析成功 · 类型：{res.kind} · {layer}：{len(res.files)} 个"
            + (f" · 标题：{res.title}" if res.title else "")
            + (f"\n{res.extra.get('note')}" if res.extra.get("note") else "")
        )
        self.result_box.setVisible(True)
        self.empty_lbl.setVisible(False)
        suffix = "（第一层目录）" if res.kind == "quark" else ""
        self.result_title.setText(f"解析结果{suffix} · {res.kind} · 共 {len(res.files)} 项")

        for f in self._files:
            if f.is_dir:
                label = f"[文件夹]  {f.name}    （含 {f.include_items} 项 · 当前仅展示第一层）"
            else:
                size_txt = human_size(f.size) if f.size else "—"
                label = f"[文件]  {f.name}    （{size_txt}）"
            item = QListWidgetItem(label)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if f.is_dir else Qt.Checked)
            item.setData(Qt.UserRole, f)
            self.file_list.addItem(item)

    def _toggle_all(self) -> None:
        items = [self.file_list.item(i) for i in range(self.file_list.count())]
        all_checked = all(
            it.checkState() == Qt.Checked for it in items if not it.data(Qt.UserRole).is_dir
        )
        for it in items:
            f: ParsedFile = it.data(Qt.UserRole)
            if f.is_dir:
                continue
            it.setCheckState(Qt.Unchecked if all_checked else Qt.Checked)

    # ---------- download ----------
    def _download_selected(self) -> None:
        if not self._result:
            return
        res = self._result
        cookie = self.cookie.text().strip()
        prov = provider_for_kind(res.kind)
        if prov is not None and prov.id != self._cookie_provider:
            cookie = self.db.get_setting(prov.cookie_key, "") or cookie
        checked: list[ParsedFile] = []
        for i in range(self.file_list.count()):
            it = self.file_list.item(i)
            if it.checkState() == Qt.Checked:
                checked.append(it.data(Qt.UserRole))
        if not checked:
            QMessageBox.information(self, "提示", "请先勾选要下载的文件。")
            return

        ok_count = 0
        errors: list[str] = []
        for f in checked:
            if f.is_dir:
                errors.append(f"{f.name}：文件夹（当前仅解析第一层目录，子目录后续开放）")
                continue
            if res.kind in ("direct", "hls", "ftp"):
                self.manager.add_task(url=f.download_url or res.files[0].download_url,
                                      name=f.name, kind=res.kind
                                      if res.kind != "direct" else "http")
                ok_count += 1
            elif res.kind == "magnet":
                self.manager.add_task(url=f.download_url, name=f.name, kind="bt")
                ok_count += 1
            elif res.kind == "ed2k":
                self.manager.add_task(url=f.download_url, name=f.name,
                                      kind="ed2k", total_size=f.size)
                ok_count += 1
            elif res.kind == "baidu":
                if f.download_url:
                    self.manager.add_task(url=f.download_url, name=f.name,
                                          kind="http")
                    ok_count += 1
                else:
                    errors.append(
                        f"{f.name}：百度未返回直链，请点「在浏览器打开」"
                        "用自己的账号下载/转存")
            elif res.kind == "p123":
                url, err = fetch_p123_download_url(
                    res.extra.get("share_key", ""), f, cookie)
                if url:
                    self.manager.add_task(url=url, name=f.name, kind="http")
                    ok_count += 1
                else:
                    errors.append(f"{f.name}：{err}")
            elif res.kind == "quark":
                url, err = fetch_quark_download_url(
                    res.extra.get("pwd_id", ""),
                    res.extra.get("stoken", ""),
                    f.fid,
                    f.fid_token,
                    cookie,
                )
                if url:
                    self.manager.add_task(url=url, name=f.name, kind="http")
                    ok_count += 1
                else:
                    errors.append(f"{f.name}：{err}")
            else:
                errors.append(f"{f.name}：暂不支持该网盘直接下载")

        msg = f"已加入下载队列：{ok_count} 个"
        if errors:
            msg += "\n未成功：" + "；".join(errors[:3])
            if len(errors) > 3:
                msg += f" 等 {len(errors)} 项"
            QMessageBox.warning(self, "部分未加入", msg)
        else:
            QMessageBox.information(self, "已加入下载", msg)
