"""v1.8：下载归档（学 yt-dlp --download-archive）+ 批量输入文件
（学 aria2 -i input file）+ 编号批量重命名（学 Motrix 2.7）。

归档是纯文本：一行一条 ``xunyu <归一化链接>``，下载成功才写入，
下次同链接直接跳过（改名/移动文件也不重下）；删掉一行即可重下。
批量文件：一行一个链接，``#`` 注释，其下缩进行是该条选项
（out=/dir=/sha256=，aria2 风格）；制表符分隔的多个链接视为镜像，
迅羽只下第一个并如实标注，不假装多源。
"""
from __future__ import annotations

from pathlib import Path

from app.core.task_ops import normalize_url_for_dedupe

MAX_BATCH = 500


class DownloadArchive:
    def __init__(self, path):
        self.path = Path(path).expanduser() if path else None
        self.keys: set[str] = set()
        if self.path and self.path.is_file():
            for line in self.path.read_text(encoding="utf-8",
                                            errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                # yt-dlp 风格 "extractor id"；也接受裸链接行
                key = line.split(None, 1)[1] if line.startswith("xunyu ") else line
                self.keys.add(normalize_url_for_dedupe(key))

    @staticmethod
    def key_for(url: str) -> str:
        return normalize_url_for_dedupe(url)

    def contains(self, url: str) -> bool:
        return self.key_for(url) in self.keys

    def add(self, url: str) -> bool:
        """记录一条已完成下载；已存在返回 False。失败不调用（下次重试）。"""
        key = self.key_for(url)
        if key in self.keys:
            return False
        self.keys.add(key)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(f"xunyu {key}\n")
        return True

    def __len__(self):
        return len(self.keys)


def parse_batch_text(text: str) -> tuple[list[dict], int]:
    """解析 aria2 风格批量文件，返回 (条目, 跳过数)。
    条目: {url, out, dir, sha256, mirrors}。上限 500 条防误粘贴。"""
    entries: list[dict] = []
    skipped = 0
    current = None
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t" and current is not None and "=" in raw:
            key, _, value = raw.strip().partition("=")
            key, value = key.strip().lower(), value.strip()
            if key in ("out", "dir"):
                current[key] = value
            elif key in ("sha256", "checksum"):
                sha = value.lower().removeprefix("sha-256=").removeprefix("sha256=")
                if len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
                    current["sha256"] = sha
                else:
                    skipped += 1  # 校验和写错如实计数，不静默当没有
            continue
        parts = [p.strip() for p in raw.strip().split("\t") if p.strip()]
        url = parts[0] if parts else ""
        if not url.lower().startswith(("http://", "https://")):
            skipped += 1
            current = None
            continue
        if len(entries) >= MAX_BATCH:
            skipped += 1
            current = None
            continue
        current = {"url": url, "out": "", "dir": "", "sha256": "",
                   "mirrors": len(parts) - 1}
        entries.append(current)
    return entries, skipped


def parse_batch_file(path) -> tuple[list[dict], int]:
    p = Path(path).expanduser()
    if not p.is_file():
        raise ValueError(f"批量文件不存在：{p}")
    return parse_batch_text(p.read_text(encoding="utf-8", errors="replace"))


def numbered_filename(name: str, index: int, total: int = 0) -> str:
    """编号批量重命名（Motrix 2.7）：001-原名，位数随总数（至少 3 位）。"""
    width = max(3, len(str(max(total, index))))
    return f"{index:0{width}d}-{name}"
