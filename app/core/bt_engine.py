"""BT / 磁力下载引擎（依赖 libtorrent，未安装时优雅降级）.

设计：与 HttpDownloader 使用同样的回调契约
  - progress_cb(downloaded, total, speed)
  - state_cb(state, message)
  - run(pause_event, cancel_event) -> final state
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

try:
    import libtorrent as lt  # type: ignore
    HAS_LIBTORRENT = True
except Exception:  # noqa: BLE001
    lt = None  # type: ignore
    HAS_LIBTORRENT = False


def libtorrent_available() -> bool:
    return HAS_LIBTORRENT


class BtDownloader:
    def __init__(
        self,
        url: str,
        save_dir: str,
        filename: str = "",
        file_path: str = "",
        speed_limit_kbps: int = 0,
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
        state_cb: Optional[Callable[[str, str], None]] = None,
    ):
        self.url = url
        self.save_dir = save_dir
        self.filename = filename
        self.file_path = file_path
        self.speed_limit_kbps = speed_limit_kbps
        self.progress_cb = progress_cb
        self.state_cb = state_cb

    def _emit_state(self, state: str, msg: str = "") -> None:
        if self.state_cb:
            try:
                self.state_cb(state, msg)
            except Exception:  # noqa: BLE001
                pass

    def _emit_progress(self, downloaded: int, total: int, speed: float) -> None:
        if self.progress_cb:
            try:
                self.progress_cb(downloaded, total, speed)
            except Exception:  # noqa: BLE001
                pass

    def run(self, pause_event: threading.Event, cancel_event: threading.Event) -> str:
        if not HAS_LIBTORRENT:
            self._emit_state(
                "failed",
                "BT 引擎未安装：请执行 pip install libtorrent 后重试（HTTP 下载不受影响）",
            )
            return "failed"
        try:
            return self._run_lt(pause_event, cancel_event)
        except Exception as e:  # noqa: BLE001
            self._emit_state("failed", f"BT 下载失败：{e}")
            return "failed"

    def _run_lt(self, pause_event: threading.Event, cancel_event: threading.Event) -> str:
        session = lt.session()
        session.listen_on(6881, 6891)
        if self.speed_limit_kbps > 0:
            try:
                session.apply_settings(
                    {"download_rate_limit": self.speed_limit_kbps * 1024}
                )
            except Exception:  # noqa: BLE001
                pass

        self._emit_state("downloading", "正在解析磁力/种子…")
        params = lt.parse_magnet_uri(self.url) if self.url.startswith("magnet:") else None
        if params is None:
            # 本地 .torrent 文件或 http
            if self.file_path and Path(self.file_path).exists():
                params = lt.add_torrent_params()
                params.ti = lt.torrent_info(self.file_path)
            else:
                self._emit_state("failed", "仅支持 magnet: 链接与已有 .torrent 文件")
                return "failed"
        params.save_path = str(self.save_dir)
        Path(self.save_dir).mkdir(parents=True, exist_ok=True)
        handle = session.add_torrent(params)

        last_t, last_b = time.monotonic(), 0
        while True:
            if cancel_event.is_set():
                try:
                    session.remove_torrent(handle, lt.session.delete_files)
                except Exception:  # noqa: BLE001
                    pass
                self._emit_state("canceled")
                return "canceled"
            if pause_event.is_set():
                self._emit_state("paused")
                return "paused"

            s = handle.status()
            downloaded = int(s.total_done)
            total = int(s.total_wanted)
            now = time.monotonic()
            speed = (downloaded - last_b) / (now - last_t) if now - last_t > 0 else 0
            if now - last_t >= 0.4:
                self._emit_progress(downloaded, total, speed)
                last_t, last_b = now, downloaded

            if s.is_seeding or (total > 0 and downloaded >= total):
                self._emit_progress(downloaded, total, 0)
                try:
                    name = handle.name()
                except Exception:  # noqa: BLE001
                    name = self.filename
                if name:
                    self.file_path = str(Path(self.save_dir) / name)
                self._emit_state("completed", self.file_path or str(self.save_dir))
                return "completed"
            if s.state == lt.torrent_status.error:
                self._emit_state("failed", f"BT 错误：{s.error}")
                return "failed"
            time.sleep(0.3)
