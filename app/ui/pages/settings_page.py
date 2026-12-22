"""设置页：下载目录、线程、并发、限速、剪贴板监听、自动入库、多网盘 Cookie."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.core.db import Database
from app.core.providers import CLOUD_PROVIDERS
from app.core.vault import CredentialVault, VaultError


class SettingsPage(QWidget):
    theme_changed = Signal(str)

    def __init__(self, db: Database, vault=None, parent=None):
        super().__init__(parent)
        self.db = db
        # 与下载管理器共用同一凭据箱实例（主窗口传入），解锁状态一致
        self.vault = vault if vault is not None else CredentialVault(db)
        self.cookie_edits: dict[str, QLineEdit] = {}
        self._build()
        self._load()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(12)

        title = QLabel("设置")
        title.setObjectName("PageTitle")
        sub = QLabel("修改后点击保存即可生效")
        sub.setObjectName("PageSub")
        root.addWidget(title)
        root.addWidget(sub)

        # 内容放滚动区，Cookie 条目多时也能完整看到
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("ScrollHost")
        host.setStyleSheet("QWidget#ScrollHost { background: transparent; }")
        outer = QVBoxLayout(host)
        outer.setContentsMargins(0, 0, 6, 0)
        outer.setSpacing(14)

        card = QFrame()
        card.setObjectName("Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 20, 20, 20)
        cv.setSpacing(12)

        # 下载目录
        cv.addWidget(self._label("默认下载目录"))
        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit()
        dir_row.addWidget(self.dir_edit, 1)
        btn_browse = QPushButton("选择…")
        btn_browse.setObjectName("Ghost")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(btn_browse)
        cv.addLayout(dir_row)

        # 线程数 / 并发 / 限速
        row2 = QHBoxLayout()
        row2.setSpacing(24)
        col_a = QVBoxLayout()
        col_a.addWidget(self._label("单任务线程数"))
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 32)
        col_a.addWidget(self.threads_spin)
        col_b = QVBoxLayout()
        col_b.addWidget(self._label("最大同时下载数"))
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 10)
        col_b.addWidget(self.concurrent_spin)
        col_c = QVBoxLayout()
        col_c.addWidget(self._label("全局限速（KB/s，0=不限）"))
        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 1048576)
        self.speed_spin.setSingleStep(128)
        col_c.addWidget(self.speed_spin)
        row2.addLayout(col_a)
        row2.addLayout(col_b)
        row2.addLayout(col_c)
        cv.addLayout(row2)

        # v1.2 计划任务/流量模式/本地接口（学 FDM/XDM/IDM）
        cv.addWidget(self._label("下载时段（计划任务，如 23:00-07:00，空=全天）"))
        self.download_window_edit = QLineEdit()
        self.download_window_edit.setPlaceholderText("23:00-07:00")
        cv.addWidget(self.download_window_edit)
        cv.addWidget(self._label("慢速时段 + 限速 KB/s（流量模式，如 09:00-18:00）"))
        slow_row = QHBoxLayout()
        self.slow_window_edit = QLineEdit()
        self.slow_window_edit.setPlaceholderText("09:00-18:00")
        self.slow_speed_spin = QSpinBox()
        self.slow_speed_spin.setRange(0, 1048576)
        slow_row.addWidget(self.slow_window_edit, 1)
        slow_row.addWidget(self.slow_speed_spin)
        cv.addLayout(slow_row)
        self.chk_category_dir = QCheckBox("按文件类型自动分文件夹（视频/音频/文档…）")
        self.chk_local_api = QCheckBox("本地接口接收浏览器下载任务（127.0.0.1:18080，重启生效）")
        cv.addWidget(self.chk_category_dir)
        cv.addWidget(self.chk_local_api)
        cv.addWidget(self._label("全部下载完成后（none=不动作 / shutdown=关机 / sleep=休眠）"))
        self.auto_shutdown_edit = QLineEdit()
        self.auto_shutdown_edit.setPlaceholderText("none")
        cv.addWidget(self.auto_shutdown_edit)

        cv.addWidget(self._label("界面主题"))
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("跟随系统", "system")
        self.theme_combo.addItem("浅色", "light")
        self.theme_combo.addItem("深色", "dark")
        cv.addWidget(self.theme_combo)
        cv.addWidget(self._label(
            "ed2k 服务器（下载电驴链接找源用，每行 ip:port 或 "
            "ed2k://|server|ip|port|/；迅羽不内置服务器列表）"))
        self.ed2k_edit = QLineEdit()
        self.ed2k_edit.setPlaceholderText("例如 1.2.3.4:4661（多个用空格或分号分隔）")
        cv.addWidget(self.ed2k_edit)
        self.chk_notify = QCheckBox("下载完成/失败时系统通知（托盘气泡，不弹窗打扰）")
        self.chk_close_tray = QCheckBox("关闭窗口时最小化到托盘（后台继续下载，托盘菜单可退出）")
        cv.addWidget(self.chk_notify)
        cv.addWidget(self.chk_close_tray)
        self.chk_auto_lib = QCheckBox("下载完成后自动加入资源库")
        self.chk_clip = QCheckBox("监听剪贴板（识别下载链接/截图）")
        cv.addWidget(self.chk_auto_lib)
        cv.addWidget(self.chk_clip)
        cv.addWidget(self._label(
            "剪贴板识别到链接时：提示添加=下载页横幅确认（推荐，不打扰）；"
            "自动=磁力/ed2k 自动建任务、网盘自动跳解析（http/ftp 仍提示，防误下网页）"))
        self.clip_action_combo = QComboBox()
        self.clip_action_combo.addItem("横幅提示，确认后添加（推荐）", "prompt")
        self.clip_action_combo.addItem("自动添加磁力/ed2k、网盘自动跳转", "auto")
        cv.addWidget(self.clip_action_combo)

        # v1.5 下载凭据箱（密码箱的契合变体：只存下载账号密码）
        cv.addSpacing(4)
        cv.addWidget(self._label(
            "下载凭据箱：ftp/http 链接里的密码加密保存（主密码派生密钥），"
            "任务里不再明文存密码；只保护下载凭据，不替代专业密码管理器，"
            "主密码忘了无法恢复"))
        self.vault_status = QLabel("")
        self.vault_status.setObjectName("Hint")
        self.vault_status.setWordWrap(True)
        cv.addWidget(self.vault_status)
        vault_row = QHBoxLayout()
        vault_row.setSpacing(10)
        self.vault_master_edit = QLineEdit()
        self.vault_master_edit.setEchoMode(QLineEdit.Password)
        self.vault_master_edit.setPlaceholderText("主密码（至少 6 位）")
        self.btn_vault_unlock = QPushButton("创建/解锁")
        self.btn_vault_unlock.setObjectName("Ghost")
        self.btn_vault_unlock.setCursor(Qt.PointingHandCursor)
        self.btn_vault_unlock.clicked.connect(self._vault_unlock)
        self.btn_vault_lock = QPushButton("锁定")
        self.btn_vault_lock.setObjectName("Ghost")
        self.btn_vault_lock.setCursor(Qt.PointingHandCursor)
        self.btn_vault_lock.clicked.connect(self._vault_lock)
        vault_row.addWidget(self.vault_master_edit, 1)
        vault_row.addWidget(self.btn_vault_unlock)
        vault_row.addWidget(self.btn_vault_lock)
        cv.addLayout(vault_row)
        cred_row = QHBoxLayout()
        cred_row.setSpacing(10)
        self.cred_host_edit = QLineEdit()
        self.cred_host_edit.setPlaceholderText("主机，如 ftp.example.com")
        self.cred_user_edit = QLineEdit()
        self.cred_user_edit.setPlaceholderText("用户名")
        self.cred_pass_edit = QLineEdit()
        self.cred_pass_edit.setEchoMode(QLineEdit.Password)
        self.cred_pass_edit.setPlaceholderText("密码")
        self.btn_cred_add = QPushButton("添加凭据")
        self.btn_cred_add.setObjectName("Ghost")
        self.btn_cred_add.setCursor(Qt.PointingHandCursor)
        self.btn_cred_add.clicked.connect(self._cred_add)
        cred_row.addWidget(self.cred_host_edit, 2)
        cred_row.addWidget(self.cred_user_edit, 1)
        cred_row.addWidget(self.cred_pass_edit, 1)
        cred_row.addWidget(self.btn_cred_add)
        cv.addLayout(cred_row)
        self.cred_list_host = QWidget()
        self.cred_list_layout = QVBoxLayout(self.cred_list_host)
        self.cred_list_layout.setContentsMargins(0, 0, 0, 0)
        self.cred_list_layout.setSpacing(6)
        cv.addWidget(self.cred_list_host)

        # 多网盘 Cookie
        cv.addSpacing(4)
        cv.addWidget(self._label("网盘 Cookie（可选；解析页按粘贴的链接类型自动匹配并记住填写内容）"))
        for p in CLOUD_PROVIDERS:
            crow = QHBoxLayout()
            crow.setSpacing(10)
            tag = QLabel(p.name)
            tag.setFixedWidth(78)
            tag.setStyleSheet("color:#4E5969;font-size:12px;background:transparent;")
            edit = QLineEdit()
            edit.setPlaceholderText(p.placeholder)
            edit.setToolTip(p.hint)
            crow.addWidget(tag)
            crow.addWidget(edit, 1)
            cv.addLayout(crow)
            self.cookie_edits[p.id] = edit
        # 兼容旧引用：夸克 Cookie 输入框
        self.cookie_edit = self.cookie_edits["quark"]

        save_row = QHBoxLayout()
        self.btn_save = QPushButton("保存设置")
        self.btn_save.setObjectName("Primary")
        self.btn_save.setCursor(Qt.PointingHandCursor)
        self.btn_save.clicked.connect(self._save)
        self.saved_lbl = QLabel("")
        self.saved_lbl.setStyleSheet("color:#00B578;font-size:12px;background:transparent;")
        save_row.addWidget(self.btn_save)
        save_row.addWidget(self.saved_lbl)
        save_row.addStretch(1)
        cv.addLayout(save_row)

        outer.addWidget(card)

        tip = QLabel(
            f"数据文件：{config.DB_PATH}\n"
            "提示：修改线程数/并发对新建任务生效；进行中的任务可在下载页暂停后继续。\n"
            "Cookie 仅保存在本机数据库，不会上传。"
        )
        tip.setObjectName("Hint")
        outer.addWidget(tip)
        outer.addStretch(1)

        scroll.setWidget(host)
        root.addWidget(scroll, 1)

    @staticmethod
    def _label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)  # 长说明在窄窗口换行，不把卡片撑出界
        lbl.setStyleSheet("font-size:12px;color:#86909C;background:transparent;")
        return lbl

    def _int_setting(self, key: str, default: int) -> int:
        try:
            return int(self.db.get_setting(key, str(default)) or default)
        except (TypeError, ValueError):
            return default

    def _load(self) -> None:
        self.dir_edit.setText(self.db.get_setting("download_dir", str(config.DEFAULT_DOWNLOAD_DIR)))
        self.threads_spin.setValue(self._int_setting("threads", 8))
        self.concurrent_spin.setValue(self._int_setting("max_concurrent", 3))
        self.speed_spin.setValue(self._int_setting("speed_limit", 0))
        self.chk_notify.setChecked(self.db.get_setting("notify_on_complete", "1") == "1")
        self.chk_close_tray.setChecked(self.db.get_setting("close_to_tray", "0") == "1")
        self.chk_auto_lib.setChecked(self.db.get_setting("auto_library", "1") == "1")
        self.chk_clip.setChecked(self.db.get_setting("clipboard_watch", "1") == "1")
        idx = self.clip_action_combo.findData(
            self.db.get_setting("clipboard_action", "prompt"))
        self.clip_action_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._refresh_vault()
        self.download_window_edit.setText(self.db.get_setting("download_window", ""))
        self.slow_window_edit.setText(self.db.get_setting("slow_window", ""))
        self.slow_speed_spin.setValue(self._int_setting("slow_speed_limit", 512))
        self.chk_category_dir.setChecked(self.db.get_setting("auto_category_dir", "0") == "1")
        self.chk_local_api.setChecked(self.db.get_setting("local_api", "1") == "1")
        self.auto_shutdown_edit.setText(self.db.get_setting("auto_shutdown", "none"))
        theme = self.db.get_setting("ui_theme", "system")
        idx = self.theme_combo.findData(theme)
        self.theme_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.ed2k_edit.setText(self.db.get_setting("ed2k_servers", ""))
        for p in CLOUD_PROVIDERS:
            self.cookie_edits[p.id].setText(self.db.get_setting(p.cookie_key, ""))

    def _browse_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择下载目录", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _save(self) -> None:
        d = self.dir_edit.text().strip() or str(config.DEFAULT_DOWNLOAD_DIR)
        os.makedirs(d, exist_ok=True)
        self.db.set_setting("download_dir", d)
        self.db.set_setting("threads", self.threads_spin.value())
        self.db.set_setting("max_concurrent", self.concurrent_spin.value())
        self.db.set_setting("speed_limit", self.speed_spin.value())
        self.db.set_setting("notify_on_complete", "1" if self.chk_notify.isChecked() else "0")
        self.db.set_setting("close_to_tray", "1" if self.chk_close_tray.isChecked() else "0")
        self.db.set_setting("auto_library", "1" if self.chk_auto_lib.isChecked() else "0")
        self.db.set_setting("clipboard_watch", "1" if self.chk_clip.isChecked() else "0")
        self.db.set_setting("clipboard_action",
                            self.clip_action_combo.currentData() or "prompt")
        self.db.set_setting("download_window", self.download_window_edit.text().strip())
        self.db.set_setting("slow_window", self.slow_window_edit.text().strip())
        self.db.set_setting("slow_speed_limit", self.slow_speed_spin.value())
        self.db.set_setting("auto_category_dir", "1" if self.chk_category_dir.isChecked() else "0")
        self.db.set_setting("local_api", "1" if self.chk_local_api.isChecked() else "0")
        act = self.auto_shutdown_edit.text().strip().lower()
        self.db.set_setting("auto_shutdown", act if act in ("shutdown", "sleep") else "none")
        for p in CLOUD_PROVIDERS:
            self.db.set_setting(p.cookie_key, self.cookie_edits[p.id].text().strip())
        theme = self.theme_combo.currentData() or "system"
        self.db.set_setting("ui_theme", theme)
        self.db.set_setting("ed2k_servers", self.ed2k_edit.text().strip())
        self.theme_changed.emit(theme)
        # Cookie 格式提醒（只报键名不报值）
        from app.core.cloud import validate_cookie
        warns = []
        for p in CLOUD_PROVIDERS:
            val = self.cookie_edits[p.id].text().strip()
            if val:
                ok, hint = validate_cookie(p.id, val)
                if not ok:
                    warns.append(f"{p.name}：{hint}")
        self.saved_lbl.setText(
            "已保存" + ("；" + "；".join(warns) if warns else ""))


    # ---------- v1.5 凭据箱 ----------
    def _refresh_vault(self) -> None:
        while self.cred_list_layout.count():
            item = self.cred_list_layout.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        if not self.vault.exists():
            self.vault_status.setText(
                "还没有凭据箱：设一个主密码点「创建/解锁」即可。"
                "解锁期间新建带密码的 ftp/http 任务，密码会自动存进凭据箱。")
            self.btn_vault_lock.setEnabled(False)
            return
        if not self.vault.unlocked:
            self.vault_status.setText(
                "凭据箱已锁定：输入主密码解锁后才能查看/添加凭据，"
                "以及下载密码存在箱里的任务。")
            self.btn_vault_lock.setEnabled(False)
            return
        self.btn_vault_lock.setEnabled(True)
        entries = self.vault.list_entries()
        self.vault_status.setText(
            f"凭据箱已解锁，共 {len(entries)} 条凭据（密码永不显示）。"
            "用完可点「锁定」。")
        for e in entries:
            row = QHBoxLayout()
            lbl = QLabel(f"{e['host']} · {e['username']}"
                         + (f" · {e['note']}" if e["note"] else ""))
            lbl.setObjectName("Hint")
            btn = QPushButton("删除")
            btn.setObjectName("DangerGhost")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(
                lambda _=False, h=e["host"], u=e["username"]:
                self._cred_remove(h, u))
            row.addWidget(lbl, 1)
            row.addWidget(btn)
            host_w = QWidget()
            host_w.setLayout(row)
            self.cred_list_layout.addWidget(host_w)

    def _vault_unlock(self) -> None:
        master = self.vault_master_edit.text()
        try:
            if self.vault.exists():
                self.vault.unlock(master)
            else:
                self.vault.create(master)
        except VaultError as e:
            self.vault_status.setText(str(e))
            return
        self.vault_master_edit.clear()
        self._refresh_vault()

    def _vault_lock(self) -> None:
        self.vault.lock()
        self.vault_master_edit.clear()
        self._refresh_vault()

    def _cred_add(self) -> None:
        try:
            self.vault.add_entry(
                self.cred_host_edit.text(), self.cred_user_edit.text().strip(),
                self.cred_pass_edit.text())
        except VaultError as e:
            self.vault_status.setText(str(e))
            return
        self.cred_pass_edit.clear()
        self._refresh_vault()

    def _cred_remove(self, host: str, username: str) -> None:
        try:
            self.vault.remove_entry(host, username)
        except VaultError as e:
            self.vault_status.setText(str(e))
            return
        self._refresh_vault()
