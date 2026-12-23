"""任务级操作纯逻辑（v1.6）：去重归一、排序、限速合成、速度历史、
通知文案、任务清单导出/导入。纯函数便于单测，UI/manager 共用。"""
from __future__ import annotations

import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.core.vault import split_url_password
from app.utils import human_size

ACTIVE_STATUSES = ("queued", "downloading", "paused")

SORT_KEYS = [
    ("added_desc", "最新添加"),
    ("added_asc", "最早添加"),
    ("name", "名称"),
    ("size_desc", "大小从大到小"),
    ("progress", "进度优先"),
    ("queue", "队列顺序"),
]


def normalize_url_for_dedupe(url: str) -> str:
    """同一链接的等价写法归一：scheme/host 小写、去默认端口、去 fragment；
    磁力按 xt 哈希归一。query 保留（带签名的直链靠它区分）。"""
    url = (url or "").strip()
    if url.lower().startswith("magnet:"):
        for k, v in parse_qsl(urlparse(url).query):
            if k.lower() == "xt":
                return "magnet:" + v.strip().lower()
        return url.lower()
    if url.lower().startswith("ed2k://"):
        return url.lower()
    try:
        p = urlparse(url)
    except ValueError:
        return url
    if not p.scheme or not p.netloc:
        return url
    scheme = p.scheme.lower()
    host = (p.hostname or "").lower()
    port = p.port
    if (scheme, port) in (("http", 80), ("https", 443), ("ftp", 21)):
        port = None
    netloc = host + (f":{port}" if port else "")
    if p.username:
        netloc = p.username + "@" + netloc  # 密码不参与去重（凭据箱剥离后一致）
    return urlunparse((scheme, netloc, p.path, "", p.query, ""))


def sort_tasks(tasks: list[dict], key: str) -> list[dict]:
    tasks = list(tasks)
    if key == "added_asc":
        return sorted(tasks, key=lambda t: int(t.get("id") or 0))
    if key == "name":
        return sorted(tasks, key=lambda t: (t.get("name") or "").lower())
    if key == "size_desc":
        return sorted(tasks, key=lambda t: -int(t.get("total_size") or 0))
    if key == "progress":
        def ratio(t):
            total = int(t.get("total_size") or 0)
            return -(int(t.get("downloaded") or 0) / total) if total else 0.0
        return sorted(tasks, key=ratio)
    if key == "queue":
        return sorted(tasks, key=lambda t: (-int(t.get("priority") or 0),
                                            int(t.get("id") or 0)))
    return sorted(tasks, key=lambda t: -int(t.get("id") or 0))  # added_desc


def effective_limit_kbps(global_kbps: int, per_task_kbps: int) -> int:
    """全局与单任务限速取更严的一个；0=不限。"""
    limits = [x for x in (int(global_kbps or 0), int(per_task_kbps or 0)) if x > 0]
    return min(limits) if limits else 0


class SpeedHistory:
    """总速度采样（学 qBittorrent/Motrix 速度图）：保留最近 N 个点。"""

    def __init__(self, capacity: int = 60, min_interval: float = 0.9):
        self.capacity = max(2, capacity)
        self.min_interval = min_interval
        self.samples: list[float] = []
        self._last_at = 0.0

    def push(self, bps: float, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.samples and now - self._last_at < self.min_interval:
            # 间隔内只更新最后一个点，不把曲线挤成一团
            self.samples[-1] = max(0.0, float(bps))
            return False
        self._last_at = now
        self.samples.append(max(0.0, float(bps)))
        del self.samples[:-self.capacity]
        return True

    @property
    def peak(self) -> float:
        return max(self.samples, default=0.0)

    @property
    def average(self) -> float:
        return sum(self.samples) / len(self.samples) if self.samples else 0.0


def should_notify(setting: str, status: str) -> bool:
    return setting == "1" and status in ("completed", "failed")


def notification_text(status: str, name: str, size: int = 0) -> tuple[str, str]:
    name = (name or "下载任务")[:60]
    if status == "completed":
        body = f"{name} 已下载完成"
        if size:
            body += f"（{human_size(size)}）"
        return "迅羽 · 下载完成", body
    return "迅羽 · 下载失败", f"{name} 下载失败，打开迅羽可查看原因并重试"


# ---------- 任务清单导出/导入（学 aria2 输入文件，做备份/换机迁移） ----------

EXPORT_SCHEMA = "xunyu-tasks"
EXPORT_VERSION = 1
MAX_IMPORT = 1000
_IMPORT_KINDS = ("http", "hls", "ftp", "bt", "ed2k")


def export_tasks(tasks: list[dict]) -> dict:
    """导出可迁移的任务清单：链接里的密码一律剥离，凭据/Cookie 不导出。"""
    out = []
    for t in tasks:
        clean_url, _host, _user, _pw = split_url_password(t.get("url") or "")
        out.append({
            "url": clean_url,
            "name": t.get("name") or "",
            "kind": t.get("kind") or "http",
            "note": t.get("note") or "",
            "tags": t.get("tags") or "",
            "expected_sha256": t.get("expected_sha256") or "",
            "speed_limit_kbps": int(t.get("speed_limit_kbps") or 0),
        })
    return {"schema": EXPORT_SCHEMA, "version": EXPORT_VERSION, "tasks": out}


def parse_import(data) -> tuple[list[dict], int]:
    """校验导入数据，返回 (合法条目, 跳过条数)。不信任文件内容。"""
    if not isinstance(data, dict) or data.get("schema") != EXPORT_SCHEMA:
        raise ValueError("不是迅羽导出的任务清单文件")
    raw = data.get("tasks")
    if not isinstance(raw, list):
        raise ValueError("任务清单格式不对：缺少 tasks 列表")
    items, skipped = [], 0
    for entry in raw[:MAX_IMPORT]:
        if not isinstance(entry, dict):
            skipped += 1
            continue
        url = str(entry.get("url") or "").strip()
        if not url.lower().startswith(
                ("http://", "https://", "ftp://", "ftps://",
                 "magnet:", "ed2k://")):
            skipped += 1
            continue
        kind = str(entry.get("kind") or "http")
        sha = str(entry.get("expected_sha256") or "").strip().lower()
        if sha and not (len(sha) == 64 and all(
                c in "0123456789abcdef" for c in sha)):
            sha = ""
        try:
            limit = max(0, int(entry.get("speed_limit_kbps") or 0))
        except (TypeError, ValueError):
            limit = 0
        items.append({
            "url": url,
            "name": str(entry.get("name") or "")[:200],
            "kind": kind if kind in _IMPORT_KINDS else "http",
            "note": str(entry.get("note") or "")[:500],
            "tags": str(entry.get("tags") or "")[:200],
            "expected_sha256": sha,
            "speed_limit_kbps": limit,
        })
    skipped += max(0, len(raw) - MAX_IMPORT)
    return items, skipped


# ---------- 已完成文件缺失检测（学 Motrix 2.6） ----------
def task_file_state(task: dict) -> str:
    """已完成任务的成品文件状态：ok / missing / unknown。
    权限错误不算缺失（Motrix 2.6 同款取舍）；非已完成或无路径为 unknown。
    文件恢复到原路径后自动变回 ok，不改任务记录本身。"""
    import os
    if task.get("status") != "completed":
        return "unknown"
    path = task.get("file_path") or ""
    if not path:
        return "unknown"
    try:
        os.stat(path)
        return "ok"
    except FileNotFoundError:
        return "missing"
    except OSError:  # 权限/网络盘抖动等：不能证明文件没了
        return "unknown"


def annotate_missing(tasks: list[dict]) -> list[dict]:
    """给任务 dict 标注 file_missing（仅已完成且确证缺失时 True）。"""
    for t in tasks:
        t["file_missing"] = task_file_state(t) == "missing"
    return tasks
