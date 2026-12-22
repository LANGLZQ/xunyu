"""剪贴板下载链接识别（v1.5，学 Motrix/IDM 的剪贴板监听 + Ditto 的克制）。

与旧行为的区别：
- 不只认磁力/ed2k/网盘：http/https/ftp/ftps 直链、.m3u8 也能识别；
- 默认不自动建任务、不抢焦点、不跳页，只在下载页顶部横幅提示，
  用户点「添加」才下载（设置里可改回旧的自动模式或关闭监听）；
- 只提取链接本身，不保存剪贴板全文（Ditto 式全历史有隐私风险，
  下载工具没必要记用户复制的每一段文字）；
- 链接里带密码（ftp://user:pass@host）时，展示标签永远打码。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from app.core.link_parser import detect_kind, suggested_name
from app.core.vault import redact_url

_LINK_RE = re.compile(
    r"(magnet:\?[^\s，。；、\"'<>]+"
    r"|ed2k://\|[^\s，。；、\"'<>]+"
    r"|ftps?://[^\s，。；、\"'<>]+"
    r"|https?://[^\s，。；、\"'<>]+)",
    re.I,
)

CLOUD_KINDS = ("quark", "baidu", "aliyun", "xunlei", "p123")
DOWNLOAD_KINDS = ("direct", "hls", "ftp", "magnet", "ed2k")
_KIND_LABEL = {
    "direct": "直链", "hls": "HLS", "ftp": "FTP", "magnet": "磁力",
    "ed2k": "ed2k", "quark": "夸克分享", "baidu": "百度分享",
    "aliyun": "阿里分享", "xunlei": "迅雷分享", "p123": "123分享",
}
MAX_LINKS = 20
MAX_TEXT = 20000


@dataclass
class ClipboardLink:
    url: str
    kind: str  # detect_kind 的结果

    @property
    def is_cloud(self) -> bool:
        return self.kind in CLOUD_KINDS

    @property
    def label(self) -> str:
        """横幅里给用户看的短标签：类型 + 文件名/打码后的链接。"""
        kind_label = _KIND_LABEL.get(self.kind, self.kind)
        if self.is_cloud:
            return f"{kind_label}链接"
        name = suggested_name(self.url)
        if name and name not in ("未命名文件", "磁力任务", "ed2k 任务"):
            return f"{kind_label} · {name}"
        return f"{kind_label} · {redact_url(self.url)[:70]}"


def _looks_downloadable(url: str, kind: str) -> bool:
    """过滤明显不是下载目标的 http 链接（如网站首页），减少打扰。

    网盘分享、磁力、ed2k、ftp、.m3u8 一律保留；普通 http(s) 要求
    路径里有具体文件/页面段或带查询串，裸域名首页不提示。
    """
    if kind != "direct":
        return True
    try:
        p = urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    path = (p.path or "").strip("/")
    return bool(path or p.query)


def extract_download_links(text: str) -> list[ClipboardLink]:
    """从任意文本（整段分享文案也行）提取可下载/可解析链接，去重保序。"""
    out: list[ClipboardLink] = []
    seen: set[str] = set()
    for m in _LINK_RE.finditer((text or "")[:MAX_TEXT]):
        url = m.group(1).rstrip(")）]】.,，。；;")
        if not url or url in seen:
            continue
        kind = detect_kind(url)
        if kind not in DOWNLOAD_KINDS + CLOUD_KINDS:
            continue
        if not _looks_downloadable(url, kind):
            continue
        seen.add(url)
        out.append(ClipboardLink(url=url, kind=kind))
        if len(out) >= MAX_LINKS:
            break
    return out


@dataclass
class ClipboardLinkTracker:
    """会话内去重：同一链接提示过/被忽略后不再反复弹横幅。

    只存链接的哈希与链接本身（供「最近识别」），不存剪贴板原文。
    手动点「检测剪贴板」时 force=True 可重新提示。
    """

    _seen: set[str] = field(default_factory=set)
    history: list[ClipboardLink] = field(default_factory=list)

    @staticmethod
    def _key(url: str) -> str:
        return hashlib.sha256(url.encode("utf-8", "ignore")).hexdigest()

    def offer(self, text: str, force: bool = False) -> list[ClipboardLink]:
        links = extract_download_links(text)
        fresh = [l for l in links if force or self._key(l.url) not in self._seen]
        for l in fresh:
            self._seen.add(self._key(l.url))
            if all(h.url != l.url for h in self.history):
                self.history.insert(0, l)
        self.history = self.history[:20]
        return fresh

    def mark_seen(self, links: list[ClipboardLink]) -> None:
        for l in links:
            self._seen.add(self._key(l.url))
