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
from app.core.ed2k import Ed2kDownloader, parse_server_list
from app.core.ftp_downloader import FtpDownloader
from app.core.hls import HlsDownloader
from app.core.link_parser import suggested_name, task_kind_for_url
from app import config
from app.core import scheduler
from app.core.library import Library
from app.core.vault import (CredentialVault, inject_url_password,
                            split_url_password, url_host_key)
from app.core.batch import parse_batch_text
from app.core.checksum import is_valid_sha256
from app.core.task_ops import (ACTIVE_STATUSES, effective_limit_kbps,
                               normalize_url_for_dedupe, parse_import)
from app.utils import human_size


class DownloadManager(QObject):
    task_updated = Signal(int, dict)
    task_added = Signal(int)
    task_removed = Signal(int)
    task_finished = Signal(int, str, str)  # v1.6 tid, completed/failed, name（托盘通知用）
    log = Signal(str)

    def __init__(self, db: Database, library: Library):
        super().__init__()
        self.db = db
        self.library = library
        self._running: dict[int, dict] = {}  # task_id -> {thread, pause, cancel}
        self._lock = threading.RLock()
        # v1.5 下载凭据箱（与设置页共用同一实例，解锁状态才一致）
        self.vault = CredentialVault(db)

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

    def _speed_limit_for(self, task: dict) -> int:
        return effective_limit_kbps(
            self._speed_limit(), int(task.get("speed_limit_kbps") or 0))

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
        note: str = "",
        tags: str = "",
        expected_sha256: str = "",
        speed_limit_kbps: int = 0,
        paused: bool = False,
        allow_duplicate: bool = False,
    ) -> int:
        expected_sha256 = (expected_sha256 or "").strip().lower()
        if expected_sha256 and not is_valid_sha256(expected_sha256):
            raise ValueError("SHA-256 格式不对（应为 64 位十六进制）")
        # v1.6 重复检测：同一链接已有未完成任务时不重复建（学 IDM），
        # 已完成/失败的允许重新下载
        if not allow_duplicate:
            dup = self.find_duplicate(url)
            if dup is not None:
                self.log.emit(f"已存在相同任务，未重复添加：{dup.get('name') or url[:60]}")
                return int(dup["id"])
        # 调用方没明确给类型（默认 http）时按链接自动识别：
        # magnet→bt、.m3u8→hls、ftp://→ftp（v1.3），粘贴即建对任务。
        if kind in ("", "http"):
            kind = task_kind_for_url(url)
        if not name:
            # 顺带避免日志回显带密码的 FTP URL
            name = suggested_name(url)
        elif kind == "hls" and name.lower().endswith((".m3u8", ".m3u")):
            name = name.rsplit(".", 1)[0] + ".ts"
        if kind == "ed2k" and not total_size:
            from app.core.ed2k import parse_ed2k_link
            _link = parse_ed2k_link(url)
            if _link:
                total_size = _link.size
        save_dir = save_dir or self._default_dir()
        # 自动按类型分文件夹（学 FDM/IDM）
        if self.db.get_setting("auto_category_dir", "0") == "1" and name:
            cat = config.category_for(Path(name).suffix)
            if cat != "其他":
                save_dir = str(Path(save_dir) / cat)
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        # v1.5 凭据箱解锁时：链接里的密码剥离进凭据箱，任务表不存明文密码
        credential_host = ""
        if kind in ("http", "hls", "ftp") and self.vault.unlocked:
            clean, host_key, user, password = split_url_password(url)
            if password and host_key:
                try:
                    self.vault.add_entry(host_key, user, password)
                    url, credential_host = clean, host_key
                    self.log.emit("链接密码已存入凭据箱，任务里不再明文保存")
                except Exception:  # noqa: BLE001  存不进去就保持原链接，不丢任务
                    credential_host = ""
        tid = self.db.add_task(
            url=url, name=name, save_dir=save_dir, kind=kind,
            total_size=total_size,
            status="paused" if paused else "queued", priority=priority,
            note=note, tags=tags, credential_host=credential_host,
            speed_limit_kbps=max(0, int(speed_limit_kbps or 0)),
            expected_sha256=expected_sha256,
        )
        self.task_added.emit(tid)
        self.log.emit(f"新建任务：{name or url[:60]}")
        if not paused:
            self.schedule()
        return tid

    def find_duplicate(self, url: str):
        key = normalize_url_for_dedupe(url)
        for t in self.db.list_tasks():
            if (t.get("status") in ACTIVE_STATUSES
                    and normalize_url_for_dedupe(t.get("url") or "") == key):
                return t
        return None

    def add_batch(self, text: str, note: str = "") -> dict:
        """批量添加（v1.6）：返回 added/duplicates/cloud/invalid/truncated。"""
        parsed = parse_batch_text(text)
        added = duplicates = 0
        for item in parsed.items:
            if self.find_duplicate(item.url) is not None:
                duplicates += 1
                continue
            self.add_task(url=item.url, note=note,
                          expected_sha256=item.expected_sha256)
            added += 1
        return {"added": added, "duplicates": duplicates,
                "cloud": parsed.cloud, "invalid": parsed.invalid,
                "truncated": parsed.truncated, "total": len(parsed.items)}

    def add_playlist_entries(self, entries, template: str = "",
                             playlist_title: str = "",
                             note: str = "") -> dict:
        """播放列表条目批量入队（v1.7，学 yt-dlp 播放列表）。

        entries 为 PlaylistEntry 列表（已去重/限条数）；这里再走
        add_task 的重复检测，文件名按模板渲染并清洗防穿越。
        """
        from pathlib import Path as _P

        from app.core.media_probe import MAX_PLAYLIST_ENTRIES
        from app.core.naming import render_output_name
        from app.utils import filename_from_url
        added = duplicates = 0
        truncated = len(entries) > MAX_PLAYLIST_ENTRIES
        for e in list(entries)[:MAX_PLAYLIST_ENTRIES]:
            if self.find_duplicate(e.url) is not None:
                duplicates += 1
                continue
            kind = task_kind_for_url(e.url)
            ext = _P(filename_from_url(e.url)).suffix.lstrip(".")
            if kind == "hls":
                ext = "ts"
            name = render_output_name(template, {
                "title": e.title, "ext": ext,
                "playlist_index": e.index,
                "playlist_title": playlist_title})
            self.add_task(url=e.url, name=name, kind=kind,
                          note=note or "播放列表入队")
            added += 1
        return {"added": added, "duplicates": duplicates,
                "truncated": truncated,
                "total": min(len(entries), MAX_PLAYLIST_ENTRIES)}

    def import_tasks(self, data) -> dict:
        """导入任务清单：默认暂停状态导入，不擅自开始下载。"""
        items, skipped = parse_import(data)
        added = duplicates = 0
        # 导入去重看全部已有任务（含已完成/失败）：同机重复导入不堆副本，
        # 换机新库则全部导入
        existing = {normalize_url_for_dedupe(t.get("url") or "")
                    for t in self.db.list_tasks()}
        for it in items:
            if normalize_url_for_dedupe(it["url"]) in existing:
                duplicates += 1
                continue
            self.add_task(url=it["url"], name=it["name"], kind=it["kind"],
                          note=it["note"], tags=it["tags"],
                          expected_sha256=it["expected_sha256"],
                          speed_limit_kbps=it["speed_limit_kbps"],
                          paused=True)
            existing.add(normalize_url_for_dedupe(it["url"]))
            added += 1
        return {"added": added, "duplicates": duplicates, "skipped": skipped}

    def move_task(self, tid: int, direction) -> bool:
        """队列调序（v1.6 学 XDM/qBittorrent）：direction 为
        'up'/'down'/'top'/'bottom'。在未完成任务间重排优先级。"""
        tasks = [t for t in self.db.list_tasks()
                 if t.get("status") in ACTIVE_STATUSES + ("failed",)]
        tasks.sort(key=lambda t: (-int(t.get("priority") or 0), int(t["id"])))
        ids = [int(t["id"]) for t in tasks]
        if tid not in ids:
            return False
        i = ids.index(tid)
        if direction == "up" and i > 0:
            ids[i - 1], ids[i] = ids[i], ids[i - 1]
        elif direction == "down" and i < len(ids) - 1:
            ids[i + 1], ids[i] = ids[i], ids[i + 1]
        elif direction == "top":
            ids.insert(0, ids.pop(i))
        elif direction == "bottom":
            ids.append(ids.pop(i))
        else:
            return False
        for idx, task_id in enumerate(ids):
            self.db.update_task(task_id, priority=(len(ids) - idx) * 10)
        self.task_updated.emit(tid, {})
        self.schedule()
        return True

    def set_task_speed_limit(self, tid: int, kbps: int) -> None:
        """单任务限速（v1.6，0=不限）；进行中的任务即时生效。"""
        kbps = max(0, int(kbps or 0))
        self.db.update_task(tid, speed_limit_kbps=kbps)
        self.task_updated.emit(tid, {"speed_limit_kbps": kbps})
        with self._lock:
            entry = self._running.get(tid)
        dl = (entry or {}).get("dl")
        if dl is not None:
            eff = effective_limit_kbps(self._speed_limit(), kbps)
            limiter = getattr(dl, "limiter", None)
            if limiter is not None and hasattr(limiter, "set_rate"):
                limiter.set_rate(eff * 1024)
            elif hasattr(dl, "speed_limit_kbps"):
                dl.speed_limit_kbps = eff  # BT/ed2k 下一轮读取

    def set_task_note(self, tid: int, note: str, tags: str = "") -> None:
        """编辑下载笔记（备注+标签），并同步到已入库的资源条目。"""
        tags = ",".join(t.strip() for t in tags.replace("，", ",").split(",")
                        if t.strip())
        self.db.update_task(tid, note=note, tags=tags)
        self.task_updated.emit(tid, {"note": note, "tags": tags})
        t = self.db.get_task(tid)
        if t and t.get("file_path"):
            row = self.library.db.get_resource_by_path(
                str(Path(t["file_path"]).resolve()))
            if row:
                self.library.db.update_resource(row["id"], note=note, tags=tags)

    def _effective_url(self, task: dict) -> tuple[str, str]:
        """下载前拼回凭据。返回 (url, error)；error 非空表示不能开下。"""
        url = task["url"]
        _clean, _host, user, password = split_url_password(url)
        if password:
            return url, ""  # 旧任务/凭据箱未解锁时建的任务，链接自带密码
        cred_host = task.get("credential_host") or ""
        if cred_host:
            if not self.vault.unlocked:
                return url, ("这个任务的密码在凭据箱里，请先到「设置」"
                             "解锁凭据箱，再点继续下载")
            entry = self.vault.find(cred_host, user)
            if not entry:
                return url, ("凭据箱里找不到这个任务的密码（可能已被删除），"
                             "请在设置里重新添加该主机的凭据后继续")
            return inject_url_password(url, entry["username"],
                                       entry["password"]), ""
        # 没剥离过、但凭据箱里有该主机条目（用户手动添加的）也自动用
        if self.vault.unlocked and task.get("kind") in ("http", "hls", "ftp"):
            entry = self.vault.find(url_host_key(url), user)
            if entry:
                return inject_url_password(url, entry["username"],
                                           entry["password"]), ""
        return url, ""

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
            queued = sorted(self.db.list_tasks(status="queued"),
                              key=lambda t: (-int(t.get("priority") or 0),
                                             int(t["id"])))
            for t in queued:
                if free <= 0:
                    break
                if t["id"] in self._running:
                    continue
                self._start(t)
                free -= 1

    def _start(self, task: dict) -> None:
        tid = task["id"]
        effective_url, cred_error = self._effective_url(task)
        if cred_error:
            self.db.update_task(tid, status="failed", speed=0.0,
                                error=cred_error)
            self.task_updated.emit(tid, {"status": "failed", "speed": 0.0})
            self.log.emit(f"等待凭据：{task.get('name') or tid}")
            return
        task = dict(task, url=effective_url)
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
                        speed_limit_kbps=self._speed_limit_for(task),
                        expected_sha256=task.get("expected_sha256", ""),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                elif kind == "ftp":
                    dl = FtpDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        speed_limit_kbps=self._speed_limit_for(task),
                        expected_sha256=task.get("expected_sha256", ""),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                elif kind == "ed2k":
                    dl = Ed2kDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        servers=parse_server_list(
                            self.db.get_setting("ed2k_servers", "")),
                        speed_limit_kbps=self._speed_limit_for(task),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                elif kind == "bt":
                    dl = BtDownloader(
                        url=task["url"],
                        save_dir=task["save_dir"],
                        filename=task.get("name", ""),
                        file_path=task.get("file_path", ""),
                        speed_limit_kbps=self._speed_limit_for(task),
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
                        speed_limit_kbps=self._speed_limit_for(task),
                        expected_sha256=task.get("expected_sha256", ""),
                        progress_cb=_progress,
                        state_cb=_state,
                    )
                entry["dl"] = dl  # v1.6 运行中调整单任务限速用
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
            getattr(self, "_retries", {}).pop(tid, None)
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
            if cur.get("expected_sha256"):
                # 引擎已校验通过才走到 completed，记录已验证哈希
                fields["sha256"] = cur["expected_sha256"]
            self.db.update_task(tid, **fields)
            self.task_updated.emit(tid, fields)
            self.log.emit(f"完成：{cur['name'] or cur['url'][:60]}")
            self.task_finished.emit(tid, "completed", cur.get("name") or "")
            if self.db.get_setting("auto_library", "1") == "1" and file_path:
                try:
                    # 下载笔记随文件一起进资源库，之后在资源库也能搜到
                    self.library.import_file(
                        file_path, note=cur.get("note", ""),
                        tags=cur.get("tags", ""))
                except Exception:  # noqa: BLE001
                    pass
        elif result == "canceled":
            self._cleanup_temp_files(cur)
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
            self.task_finished.emit(tid, "failed", cur.get("name") or "")
        self._maybe_auto_shutdown()
        self.schedule()

    @staticmethod
    def _cleanup_temp_files(task: dict) -> None:
        """取消任务时清掉临时文件，避免 .xypart 等孤儿文件占磁盘。

        只删迅羽自己的临时后缀，不删最终文件（BT 已由引擎处理）。
        """
        import shutil
        bases = []
        if task.get("file_path"):
            bases.append(Path(task["file_path"]))
        if task.get("save_dir") and task.get("name"):
            bases.append(Path(task["save_dir"]) / task["name"])
        for base in bases:
            try:
                entries = list(base.parent.iterdir())
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith(base.stem + ".preview."):
                    try:
                        entry.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                if not entry.name.startswith(base.name):
                    continue
                rest = entry.name[len(base.name):]
                if rest.startswith((".xypart", ".xymeta", ".xymerge",
                                    ".xyed2k.json")) or ".preview." in rest:
                    try:
                        entry.unlink(missing_ok=True)
                    except OSError:
                        pass
                elif rest == ".xyhls" and entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)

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
        getattr(self, "_retries", {}).pop(tid, None)
        self.db.update_task(tid, status="queued", error="", speed=0.0)
        self.task_updated.emit(tid, {"status": "queued", "speed": 0.0})
        self.schedule()

    def cancel_task(self, tid: int) -> None:
        with self._lock:
            entry = self._running.get(tid)
        if entry:
            entry["cancel"].set()
        else:
            t = self.db.get_task(tid)
            if t:
                self._cleanup_temp_files(t)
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
