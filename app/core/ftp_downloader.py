"""FTP 下载引擎（v1.3，学 Gopeed 2.0 的 FTP 下载），只用标准库 ftplib。

能力：
  - ftp:// 链接下载，支持匿名登录与 URL 内账号
    （ftp://user:pass@host:port/path/file.zip，账号密码支持 URL 编码）
  - ftps:// 显式 FTPS（FTP_TLS + prot_p 加密数据通道）
  - 断点续传：本地保留 ``<文件>.xypart``，用 REST 从已有字节续传；
    服务器不支持 REST 时自动从头重下（不会拼出损坏文件）
  - 连接中断自动重连续传（最多 3 次），暂停保留 part、恢复续传
  - 限速、进度/状态回调与 HttpDownloader 完全一致的接口风格

如实标注的限制：
  - ftp:// 是明文协议，账号密码与文件内容都不加密；能用 ftps://
    就优先用 ftps://。URL 里的密码会随任务保存在本机数据库中，
    错误提示与日志不会回显密码。
  - 只下载单个文件；链接指向目录时明确报错，不做整目录递归下载。
  - 部分服务器不提供 SIZE，总大小显示为未知，进度为不确定状态。
"""
from __future__ import annotations

import ftplib
import hashlib
import json
import os
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

from app.core.downloader import RateLimiter, resolve_output_path, sha256_ok
from app.utils import sanitize_filename

CONNECT_TIMEOUT = 30
RETRY_MAX = 3
BLOCK_SIZE = 64 * 1024


@dataclass
class FtpTarget:
    scheme: str = "ftp"          # ftp / ftps
    host: str = ""
    port: int = 21
    username: str = "anonymous"
    password: str = ""
    remote_dir: str = ""         # 文件所在目录（已 URL 解码，可为空）
    filename: str = ""           # 文件名（已 URL 解码）

    @property
    def is_anonymous(self) -> bool:
        return self.username.lower() == "anonymous"


def parse_ftp_url(url: str) -> tuple[Optional[FtpTarget], str]:
    """解析 ftp(s):// URL，返回 (target, error)。error 非空时 target 为 None。

    密码只放在 target 里供登录使用，error 消息绝不回显账号密码。
    """
    text = (url or "").strip().split()[0] if (url or "").strip() else ""
    try:
        p = urlparse(text)
    except Exception:  # noqa: BLE001
        return None, "FTP 链接格式无效"
    scheme = p.scheme.lower()
    if scheme not in ("ftp", "ftps"):
        return None, "不是 FTP 链接（应以 ftp:// 或 ftps:// 开头）"
    if not p.hostname:
        return None, "FTP 链接缺少服务器地址"
    try:
        port = p.port or (990 if scheme == "ftps" else 21)
    except ValueError:
        return None, "FTP 链接端口无效"
    path = unquote(p.path or "")
    if not path or path.endswith("/"):
        return None, "FTP 链接指向目录，迅羽暂不支持整目录下载，请提供具体文件链接"
    remote_dir, _, filename = path.rpartition("/")
    if not filename:
        return None, "FTP 链接缺少文件名"
    username = unquote(p.username) if p.username else "anonymous"
    password = unquote(p.password) if p.password else ""
    if username.lower() == "anonymous" and not password:
        password = "anonymous@"  # 匿名登录惯例：邮箱格式占位
    return FtpTarget(
        scheme=scheme, host=p.hostname, port=port, username=username,
        password=password, remote_dir=remote_dir, filename=filename), ""


def suggested_ftp_filename(url: str) -> str:
    target, err = parse_ftp_url(url)
    if err or target is None:
        return "未命名文件"
    return sanitize_filename(target.filename)


class _AbortDownload(Exception):
    """暂停/取消时从 retrbinary 回调里抛出，中止传输。"""

    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


class FtpDownloader:
    """单个 FTP 下载任务。run() 返回最终状态字符串（与 HttpDownloader 一致）。

    ftp_factory 可注入假 FTP 对象做单元测试；默认按 scheme 创建
    ftplib.FTP / ftplib.FTP_TLS。
    """

    def __init__(
        self,
        url: str,
        save_dir: str,
        filename: str = "",
        file_path: str = "",
        speed_limit_kbps: int = 0,
        expected_sha256: str = "",
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
        state_cb: Optional[Callable[[str, str], None]] = None,
        ftp_factory: Optional[Callable[[FtpTarget], object]] = None,
    ):
        self.url = url
        self.save_dir = save_dir
        self.filename = filename
        self.file_path = file_path
        self.limiter = RateLimiter((speed_limit_kbps or 0) * 1024)
        self.expected_sha256 = (expected_sha256 or "").strip().lower()
        self.progress_cb = progress_cb
        self.state_cb = state_cb
        self.ftp_factory = ftp_factory
        self.downloaded = 0
        self.total = 0
        self._last_emit_t = 0.0
        self._last_emit_b = 0

    # ---------- helpers ----------
    def _emit_state(self, state: str, msg: str = "") -> None:
        if self.state_cb:
            try:
                self.state_cb(state, msg)
            except Exception:  # noqa: BLE001
                pass

    def _emit_progress(self, force: bool = False) -> None:
        if not self.progress_cb:
            return
        now = time.monotonic()
        if not force and now - self._last_emit_t < 0.4:
            return
        speed = 0.0
        if now > self._last_emit_t:
            speed = ((self.downloaded - self._last_emit_b)
                     / max(now - self._last_emit_t, 0.001))
        self._last_emit_t = now
        self._last_emit_b = self.downloaded
        try:
            self.progress_cb(self.downloaded,
                             max(self.total, self.downloaded), speed)
        except Exception:  # noqa: BLE001
            pass

    def _connect(self, target: FtpTarget):
        """连接 + 登录 + 切目录，返回已就绪的 FTP 对象。"""
        if self.ftp_factory is not None:
            ftp = self.ftp_factory(target)
        elif target.scheme == "ftps":
            ftp = ftplib.FTP_TLS(timeout=CONNECT_TIMEOUT)
        else:
            ftp = ftplib.FTP(timeout=CONNECT_TIMEOUT)
        ftp.connect(target.host, target.port, timeout=CONNECT_TIMEOUT)
        ftp.login(target.username, target.password)
        if target.scheme == "ftps" and isinstance(ftp, ftplib.FTP_TLS):
            ftp.prot_p()  # 数据通道也加密
        try:
            ftp.set_pasv(True)  # 被动模式对 NAT/防火墙更友好
        except Exception:  # noqa: BLE001
            pass
        try:
            ftp.voidcmd("TYPE I")  # 二进制模式，SIZE/REST 才可靠
        except Exception:  # noqa: BLE001
            pass
        if target.remote_dir:
            ftp.cwd(target.remote_dir)
        return ftp

    @staticmethod
    def _close(ftp) -> None:
        if ftp is None:
            return
        try:
            ftp.quit()
        except Exception:  # noqa: BLE001
            try:
                ftp.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _friendly_error(e: Exception, target: FtpTarget) -> str:
        """把 ftplib/socket 异常翻成用户能懂的话，绝不回显密码。"""
        if isinstance(e, ftplib.error_perm):
            msg = str(e)
            if msg.startswith("530"):
                return "FTP 登录失败：账号或密码不正确（或服务器不允许匿名登录）"
            if msg.startswith("550"):
                return "FTP 文件不存在或无权访问（550）"
            return f"FTP 服务器拒绝请求：{msg}"
        if isinstance(e, ftplib.error_temp):
            return f"FTP 服务器暂时不可用：{e}"
        if isinstance(e, socket.gaierror):
            return f"FTP 服务器地址解析失败：{target.host}"
        if isinstance(e, (TimeoutError, socket.timeout)):
            return "FTP 连接超时，请检查网络或服务器地址"
        if isinstance(e, ConnectionRefusedError):
            return f"FTP 连接被拒绝（{target.host}:{target.port}），端口可能不对"
        return f"FTP 下载失败：{e}"

    # ---------- entry ----------
    def run(self, pause_event: threading.Event,
            cancel_event: threading.Event) -> str:
        target, err = parse_ftp_url(self.url)
        if err or target is None:
            self._emit_state("failed", err or "FTP 链接无效")
            return "failed"

        final_path = resolve_output_path(
            self.save_dir,
            self.filename or sanitize_filename(target.filename),
            self.file_path, resume_markers=(".xypart",))
        self.file_path = str(final_path)
        part = Path(str(final_path) + ".xypart")
        # meta 只存 URL 哈希（不落盘明文密码），用于识别 part 是不是
        # 这个链接的续传残留；对不上就丢弃 part 从头下，避免拼错文件。
        meta = Path(str(final_path) + ".xyftpmeta")
        url_hash = hashlib.sha256(self.url.encode("utf-8")).hexdigest()
        if part.exists() and meta.exists():
            try:
                same = (json.loads(meta.read_text(encoding="utf-8"))
                        .get("url_hash") == url_hash)
            except Exception:  # noqa: BLE001
                same = False
            if not same:
                part.unlink(missing_ok=True)
        try:
            meta.write_text(json.dumps({"url_hash": url_hash}),
                            encoding="utf-8")
        except OSError:
            pass

        self._emit_state(
            "starting",
            f"正在连接 FTP 服务器 {target.host}:{target.port}…"
            + ("（匿名登录）" if target.is_anonymous else ""))

        last_error = ""
        for attempt in range(1, RETRY_MAX + 1):
            if cancel_event.is_set():
                part.unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
                self._emit_state("canceled")
                return "canceled"
            if pause_event.is_set():
                self._emit_state("paused")
                return "paused"
            ftp = None
            try:
                ftp = self._connect(target)
                # 总大小（部分服务器不支持 SIZE → total 保持 0）
                try:
                    size = ftp.size(target.filename)
                    if size:
                        self.total = int(size)
                except Exception:  # noqa: BLE001
                    pass
                have = part.stat().st_size if part.exists() else 0
                if self.total and have > self.total:
                    part.unlink(missing_ok=True)  # 残留比源文件还大，不可信
                    have = 0
                if self.total and have == self.total:
                    os.replace(part, final_path)  # 上次已下完，只差改名
                    meta.unlink(missing_ok=True)
                    return self._finish(final_path)
                self.downloaded = have
                self._last_emit_t = time.monotonic()
                self._last_emit_b = have
                self._emit_progress(force=True)
                self._emit_state(
                    "downloading",
                    f"FTP 下载中{('（断点续传）' if have else '')}")

                state = self._transfer(
                    ftp, target, part, have, pause_event, cancel_event)
                if state == "done":
                    os.replace(part, final_path)
                    meta.unlink(missing_ok=True)
                    return self._finish(final_path)
                if state == "canceled":
                    part.unlink(missing_ok=True)
                    meta.unlink(missing_ok=True)
                    self._emit_state("canceled")
                    return "canceled"
                if state == "paused":
                    self._emit_state("paused", "已暂停，恢复时断点续传")
                    return "paused"
                # state == "retry"：连接中断等可恢复错误，走重连续传
                last_error = "连接中断"
            except _AbortDownload as ab:  # 理论上 _transfer 已处理，兜底
                if ab.state == "canceled":
                    part.unlink(missing_ok=True)
                    meta.unlink(missing_ok=True)
                self._emit_state(ab.state)
                return ab.state
            except Exception as e:  # noqa: BLE001
                # 登录失败/文件不存在等确定性错误重试也没用，直接失败；
                # 网络类错误（超时/断开）重连续传。
                if isinstance(e, ftplib.error_perm):
                    self._emit_state("failed",
                                     self._friendly_error(e, target))
                    return "failed"
                last_error = self._friendly_error(e, target)
            finally:
                self._close(ftp)
            if attempt < RETRY_MAX:
                time.sleep(0.8 * attempt)
        self._emit_state(
            "failed",
            f"{last_error or 'FTP 下载失败'}（已重试 {RETRY_MAX} 次；"
            "如有已下载部分会保留，可再次重试续传）")
        return "failed"

    def _transfer(self, ftp, target: FtpTarget, part: Path, have: int,
                  pause_event, cancel_event) -> str:
        """执行一次 RETR 传输。返回 done/paused/canceled/retry。"""
        offset = have
        while True:
            mode = "ab" if offset else "wb"
            fh = open(part, mode)

            def _cb(data: bytes) -> None:
                if cancel_event.is_set():
                    raise _AbortDownload("canceled")
                if pause_event.is_set():
                    raise _AbortDownload("paused")
                fh.write(data)
                self.downloaded += len(data)
                self.limiter.consume(len(data))
                self._emit_progress()

            try:
                ftp.retrbinary(f"RETR {target.filename}", _cb,
                               blocksize=BLOCK_SIZE,
                               rest=offset if offset else None)
                fh.close()
                return "done"
            except _AbortDownload as ab:
                fh.close()
                return ab.state
            except ftplib.error_perm:
                fh.close()
                if offset:
                    # 服务器不支持 REST 续传：截断 part 从头重下，
                    # 绝不把新数据拼到旧残留后面
                    self._emit_state(
                        "downloading", "服务器不支持断点续传，改为从头下载")
                    offset = 0
                    self.downloaded = 0
                    part.unlink(missing_ok=True)
                    continue
                raise
            except Exception:  # noqa: BLE001
                fh.close()
                return "retry"  # 网络中断：外层重连后按 part 大小续传

    def _finish(self, final_path: Path) -> str:
        self.downloaded = final_path.stat().st_size
        self.total = self.downloaded
        self._emit_progress(force=True)
        if not sha256_ok(final_path, self.expected_sha256):
            self._emit_state("failed", "SHA-256 校验不通过，文件可能损坏")
            return "failed"
        self._emit_state("completed", str(final_path))
        return "completed"
