"""通用工具函数."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n]+')


def human_size(n: float) -> str:
    """字节数转为可读字符串."""
    if n is None:
        return "—"
    n = float(n)
    if n < 0:
        return "—"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    return f"{n:.1f} {units[i]}" if i else f"{int(n)} B"


def human_speed(bps: float) -> str:
    if not bps or bps <= 0:
        return "0 B/s"
    return human_size(bps) + "/s"


def sanitize_filename(name: str, default: str = "未命名") -> str:
    name = (name or "").strip().strip('"').strip()
    name = _ILLEGAL.sub("_", name)
    name = name.strip(" .")
    if not name:
        name = default
    # Windows 文件名长度保护
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 10:
        stem = stem[:120]
        name = f"{stem}.{ext}"
    else:
        name = name[:120]
    return name


def filename_from_url(url: str) -> str:
    """尽量从 URL 提取文件名."""
    try:
        p = urlparse(url)
        base = Path(unquote(p.path)).name
        if base:
            return sanitize_filename(base)
    except Exception:
        pass
    return "未命名文件"


def filename_from_cd(header: str) -> str:
    """从 Content-Disposition 解析文件名."""
    if not header:
        return ""
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", header, re.I)
    if m:
        return sanitize_filename(unquote(m.group(1).strip().strip('"')))
    m = re.search(r'filename\s*=\s*"([^"]+)"', header, re.I)
    if m:
        return sanitize_filename(m.group(1))
    m = re.search(r"filename\s*=\s*([^;]+)", header, re.I)
    if m:
        return sanitize_filename(m.group(1).strip().strip('"'))
    return ""


def pretty_time(iso: str) -> str:
    if not iso:
        return ""
    return iso.replace("T", " ")[:19]
