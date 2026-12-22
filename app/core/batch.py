"""批量添加解析（v1.6，学 IDM/AB/XDM 批量 + AB 通配符展开）。

支持粘贴一整段文本：
- 每行一条链接（http/https/ftp/ftps/磁力/ed2k/.m3u8），# 开头为注释
- 整段分享文案里混着链接也能抠出来（复用剪贴板识别）
- 通配符展开：file[001-010].zip / file{1..20}.jpg（补零按起始宽度）
- 行尾可带 sha256=<64位十六进制>，下载完成自动校验
- 网盘分享链接不直接建任务，单独计数提示去「链接解析」
- 去重（同一链接只留一条）、总量上限防误粘贴爆量
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.clipboard_links import extract_download_links
from app.core.link_parser import detect_kind

_CLOUD_KINDS = ("quark", "baidu", "aliyun", "xunlei", "p123")

MAX_BATCH = 500
_PATTERN_RE = re.compile(r"[\[{](\d+)\s*(?:-|\.\.)\s*(\d+)[\]}]")
_SHA_RE = re.compile(r"sha256=([0-9a-fA-F]{64})")
_DIRECT_PREFIXES = ("http://", "https://", "ftp://", "ftps://",
                    "magnet:", "ed2k://")


@dataclass
class BatchItem:
    url: str
    expected_sha256: str = ""


@dataclass
class BatchResult:
    items: list[BatchItem] = field(default_factory=list)
    cloud: int = 0        # 网盘分享链接条数（需去链接解析）
    invalid: int = 0      # 无法识别的行数
    truncated: bool = False


def expand_pattern(url: str, cap: int = MAX_BATCH) -> list[str]:
    """展开一个通配符区间；无通配符返回 [url]；区间过大截断到 cap。"""
    m = _PATTERN_RE.search(url)
    if not m:
        return [url]
    start_s, end_s = m.group(1), m.group(2)
    start, end = int(start_s), int(end_s)
    if end < start:
        start, end = end, start
    width = max(len(start_s), len(end_s))
    out = []
    for n in range(start, end + 1):
        out.append(url[:m.start()] + str(n).zfill(width) + url[m.end():])
        if len(out) >= cap:
            break
    return out


def parse_batch_text(text: str, cap: int = MAX_BATCH) -> BatchResult:
    result = BatchResult()
    seen: set[str] = set()

    def add(url: str, sha: str = "") -> None:
        if url in seen:
            return
        if len(result.items) >= cap:
            result.truncated = True
            return
        seen.add(url)
        result.items.append(BatchItem(url=url, expected_sha256=sha.lower()))

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        sha_m = _SHA_RE.search(line)
        sha = sha_m.group(1) if sha_m else ""
        first = line.split()[0]
        if detect_kind(first) in _CLOUD_KINDS:
            result.cloud += 1
            continue
        if first.lower().startswith(_DIRECT_PREFIXES):
            # 通配符行：展开后逐条加（sha 只对单文件有意义，展开时不带）
            urls = expand_pattern(first, cap=cap)
            for u in urls:
                add(u, sha if len(urls) == 1 else "")
            if len(urls) >= cap and _PATTERN_RE.search(first):
                result.truncated = True
            continue
        # 不是裸链接：当整段文案抠链接（分享文案/多链接一行）
        links = extract_download_links(line)
        if not links:
            result.invalid += 1
            continue
        for link in links:
            if link.is_cloud:
                result.cloud += 1
            else:
                add(link.url, sha if len(links) == 1 else "")
    return result
