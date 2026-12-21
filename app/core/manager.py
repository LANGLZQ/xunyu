"""下载任务管理器：队列调度、并发控制、暂停/继续/取消、进度信号."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Signal

from app.core.bt_engine import BtDownloader
from app.core.db import Database, now_iso
from app.core.downloader import HttpDownloader
from app.core.ftp_downloader import FtpDownloader
from app.core.hls import HlsDownloader
from app.core.link_parser import suggested_name, task_kind_for_url
from app import config
from app.core import scheduler
from app.core.library import Library
from app.utils import human_size


class DownloadManager(QObject):
    task_updated = Signal(int, dict)
    task_added = Signal(int)
    task_removed = Signal(int)
    log = Signal(str)

    def __init__(self, db: Database, library: Library):
        super().__init__()
        self.db = db
        self.library = library
        self._running: dict[int, dict] = {}  # task_id -> {thread, pause, cancel}
        self._lock = threading.RLock()

    # ---------- settings helpers ----------
    def _max_concurrent(self) -> int:
        try:
            return max(1, int(self.db.get_setting("max_concurrent", "3")))
        except Exception:
            return 3

    def _threads(self) -> int:
        try:
            return max(1, int(self.db.get_setting("threads", "8")))
        except Exception:
            return 8

    def _speed_limit(self) -> int:
        try:
            base = max(0, int(self.db.get_setting("speed_limit", "0")))
            slow = max(0, int(self.db.get_setting("slow_speed_limit", "512")))
        except Exception:
            return 0
        return scheduler.effective_speed_limit(
            base, self.db.get_setting("slow_window", ""), slow)

    def _default_dir(self) -> str:
        d = self.db.get_setting("download_dir")
        Path(d).mkdir(parents=True, exist_ok=True)
        return d

    def _ua(self) -> str:
        return self.db.get_setting("ua", "")

    # ---------- startup ----------
    def startup_recover(self) -> None:
        """上次退出时仍在下载中的任务 → 标记为暂停，等待用户恢复."""
        for t in self.db.list_tasks():
            if t["status"] == "downloading":
                self.db.update_task(t["id"], status="paused", error="")

    # ---------- add ----------
    def add_task(
        self,
        url: str,
        name: str = "",
        kind: str = "http",
        save_dir: str = "",
        total_size: int = 0,
        priority: int = 0,
    ) -> int:
        # 调用方没明确给类型（默认 http）时按链接自动识别：
        # magnet→bt、.m3u8→hls、ftp://→ftp（v1.3），粘贴即建对任务。
        if kind in ("", "http"):
            kind = task_kind_for_url(url)
        if not name:
            # 顺带避免日志回显带密码的 FTP URL
            name = suggested_name(url)
        elif kind == "hls" and name.lower().endswith((".m3u8", ".m3u")):
            name = name.rsplit(".", 1)[0] + ".ts"
        save_dir = save_dir or self._default_dir()
        # 自动按类型分文件夹（学 FDM/IDM）
        if self.db.get_setting("auto_category_dir", "0") == "1" and name:
            cat = config.category_for(Path(name).suffix)
            if cat != "其他":
                save_dir = str(Path(save_dir) / cat)
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        tid = self.db.add_task(
            url=url, name=name, save_dir=save_dir, kind=kind,
            total_size=total_size, status="queued", priority=priority,
        )
        self.task_added.emit(tid)
        self.log.emit(f"新建任务：{name or url[:60]}")
        self.schedule()
        return tid

    # ---------- scheduling ----------
    def schedule(self) -> None:
        # 计划任务：不在下载时段内不启动新任务（学 FDM/XDM）
        if not scheduler.downloads_allowed(
                self.db.get_setting("download_window", "")):
            return
        with self._lock:
            limit = self._max_concurrent()
            free = limit - len(self._running)
            if free <= 0:
                return
            for t in reversed(self.db.list_tasks(status="queued")):
                if free <= 0:
                    break
                if t["id"] in self._running:
                    continue
                self._start(t)
                free -= 1

    def _start(self, task: dict) -> None:
        tid = task["id"]
        pause_event = threading.Event()
        cancel_event = threading.Event()
        entry = {
            "id": tid,
            "pause": pause_event,
            "cancel": cancel_event,
            "thread": None,
            "kind": task["kind"],
        }
        self._running[tid] = entry
        self.db.update_task(tid, status="downloading", error="")

        def _progress(downloaded: int, total: int, speed: float) -> None:
            now = time.monotonic()
            last = entry.get("last_emit", 0.0)
            if now - last < 0.6 and total > 0 and downloaded < total:
                return
            entry["last_emit"] = now
            fields = {"downloaded": int(downloaded), "speed": float(speed)}
            if total:
                fields["total_size"] = int(total)
            self.db.update_task(tid, **fields)
            self.task_updated.emit(tid, fields)

        def _state(state: str, msg: str) -> None:
            if state == "failed" and msg:
                self.db.update_task(tid, error=msg)

        def _run() -> None:
            dl = None
            try:
                # 旧版本排队的任务 kind 可能还是 http，按链接再识别一次
                kind = task["kind"]
                if kind in ("", "http"):
                    kind = task_kind_for_url(task["url"])
                if kind == "hls":
                    dl = HlsDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        threads=self._threads(),
                        headers={"User-Agent": self._ua()},
                        speed_limit_kbps=self._speed_limit(),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                elif kind == "ftp":
                    dl = FtpDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        speed_limit_kbps=self._speed_limit(),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                elif kind == "bt":
                    dl = BtDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        speed_limit_kbps=self._speed_limit(),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                else:
                    dl = HttpDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        threads=self._threads(),
                        headers={"User-Agent": self._ua()},
                        speed_limit_kbps=self._speed_limit(),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                result = dl.run(pause_event, cancel_event)
            except Exception as e:  # noqa: BLE001
                result = "failed"
                self.db.update_task(tid, error=f"内部错误：{e}")

            self._on_finished(tid, result, dl)

        thread = threading.Thread(target=_run, name=f"xy-task-{tid}", daemon=True)
        entry["thread"] = thread
        thread.start()

    def _on_finished(self, tid: int, result: str, dl) -> None:
        with self._lock:
            self._running.pop(tid, None)
        cur = self.db.get_task(tid)
        if not cur:
            return
        if result == "completed":
            file_path = getattr(dl, "file_path", "") or cur.get("file_path", "")
            # 以落盘真实大小为准（HLS 总大小只是码率估算、FTP 可能无 SIZE）
            real_size = 0
            try:
                if file_path and Path(file_path).exists():
                    real_size = Path(file_path).stat().st_size
            except OSError:
                real_size = 0
            final_size = (real_size or cur.get("total_size")
                          or cur.get("downloaded") or 0)
            fields = {
                "status": "completed",
                "downloaded": final_size,
                "total_size": final_size,
                "speed": 0.0,
                "file_path": file_path,
                "completed_at": now_iso(),
                "error": "",
            }
            self.db.update_task(tid, **fields)
            self.task_updated.emit(tid, fields)
            self.log.emit(f"完成：{cur['name'] or cur['url'][:60]}")
            if self.db.get_setting("auto_library", "1") == "1" and file_path:
                try:
                    self.library.import_file(file_path)
                except Exception:  # noqa: BLE001
                    pass
        elif result == "canceled":
            self.db.delete_task(tid)
            self.task_removed.emit(tid)
            self.log.emit(f"已取消：{cur['name'] or cur['url'][:60]}")
        elif result == "paused":
            fields = {"status": "paused", "speed": 0.0}
            if getattr(dl, "file_path", ""):
                fields["file_path"] = dl.file_path
            self.db.update_task(tid, **fields)
            self.task_updated.emit(tid, {"status": "paused", "speed": 0.0})
        else:  # failed：自动重试一次（网络抖动自愈）
            retries = getattr(self, "_retries", None)
            if retries is None:
                retries = self._retries = {}
            if retries.get(tid, 0) < 1:
                retries[tid] = retries.get(tid, 0) + 1
                self.db.update_task(tid, status="queued", speed=0.0,
                                    error="下载失败，自动重试中…")
                self.task_updated.emit(tid, {"status": "queued", "speed": 0.0})
                self.schedule()
                return
            fields = {"status": "failed", "speed": 0.0}
            if getattr(dl, "file_path", ""):
                fields["file_path"] = dl.file_path
            self.db.update_task(tid, **fields)
            self.task_updated.emit(tid, {"status": "failed", "speed": 0.0})
            self.log.emit(f"失败：{cur['name'] or cur['url'][:60]}")
        self._maybe_auto_shutdown()
        self.schedule()

    def _maybe_auto_shutdown(self) -> None:
        """全部任务完成且设置了完成动作 → 关机/休眠（学 FDM/XDM）。"""
        action = self.db.get_setting("auto_shutdown", "none")
        if action not in ("shutdown", "sleep"):
            return
        tasks = self.db.list_tasks()
        if tasks and all(t["status"] in ("completed", "canceled")
                         for t in tasks):
            self.log.emit("全部下载完成，执行完成动作…")
            scheduler.run_shutdown(action)

    # ---------- control ----------
    def pause_task(self, tid: int) -> None:
        with self._lock:
            entry = self._running.get(tid)
        if entry:
            entry["pause"].set()
        else:
            t = self.db.get_task(tid)
            if t and t["status"] == "queued":
                self.db.update_task(tid, status="paused", speed=0.0)
                self.task_updated.emit(tid, {"status": "paused", "speed": 0.0})

    def resume_task(self, tid: int) -> None:
        t = self.db.get_task(tid)
        if not t or t["status"] not in ("paused", "failed"):
            return
        self.db.update_task(tid, status="queued", error="", speed=0.0)
        self.task_updated.emit(tid, {"status": "queued", "speed": 0.0})
        self.schedule()

    def cancel_task(self, tid: int) -> None:
        with self._lock:
            entry = self._running.get(tid)
        if entry:
            entry["cancel"].set()
        else:
            self.db.delete_task(tid)
            self.task_removed.emit(tid)

    def retry_task(self, tid: int) -> None:
        t = self.db.get_task(tid)
        if t and t["status"] == "failed":
            self.resume_task(tid)

    def pause_all(self) -> None:
        for t in self.db.list_tasks():
            if t["status"] in ("downloading", "queued"):
                self.pause_task(t["id"])

    def resume_all(self) -> None:
        for t in self.db.list_tasks():
            if t["status"] in ("paused", "failed"):
                self.resume_task(t["id"])

    def shutdown(self) -> None:
        # 关闭软件时暂停而不是取消：取消会删任务记录，续传信息就没了
        with self._lock:
            for entry in self._running.values():
                entry["pause"].set()
            entries = list(self._running.values())
        for entry in entries:
            th = entry.get("thread")
            if th:
                th.join(timeout=2)
