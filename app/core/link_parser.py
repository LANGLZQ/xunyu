"""分享链接解析器（可扩展的插件式设计）.

支持：
  - 直链 http(s)：直接作为下载任务
  - HLS 流媒体 .m3u8：识别为 HLS 任务（v1.3，学 Gopeed 2.0）
  - FTP / FTPS 文件链接：识别为 FTP 任务（v1.3，学 Gopeed 2.0）
  - 磁力 magnet: ：识别为 BT 任务
  - 夸克网盘分享：解析文件列表 + 换取下载地址（需要 Cookie，接口可能随官方变动）
  - 百度 / 阿里等：预留接口，返回明确提示
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import parse_qs, urlparse

import requests

from app.utils import human_size
from app.core.providers import provider_for_kind

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
QUARK_API = "https://drive-pc.quark.cn/1/clouddrive/share/sharepage"


@dataclass
class ParsedFile:
    name: str
    size: int = 0
    fid: str = ""
    fid_token: str = ""
    file_type: int = 0  # 兼容字段：0=条目 1=文件夹（以 is_dir 为准）
    is_dir: bool = False
    include_items: int = 0
    download_url: str = ""
    error: str = ""

    @property
    def size_text(self) -> str:
        return human_size(self.size) if self.size else "—"


@dataclass
class ParseResult:
    ok: bool = False
    kind: str = ""  # direct / hls / ftp / magnet / quark / baidu / aliyun / unknown
    title: str = ""
    files: list[ParsedFile] = field(default_factory=list)
    error: str = ""
    need_cookie: bool = False
    extra: dict = field(default_factory=dict)


_QUARK_RE = re.compile(r"pan\.quark\.cn/s/([0-9a-zA-Z]+)")
_BAIDU_RE = re.compile(r"pan\.baidu\.com/s/([0-9a-zA-Z_-]+)")
_ALI_RE = re.compile(r"(?:aliyundrive|alipan)\.com/s/([0-9a-zA-Z]+)")
_XUNLEI_RE = re.compile(r"pan\.xunlei\.com/s/([0-9a-zA-Z_-]+)")
_P123_RE = re.compile(r"(?:www\.)?123pan\.com/s/([0-9a-zA-Z_-]+)")


def _is_m3u8_url(url: str) -> bool:
    """路径以 .m3u8 结尾的 http(s) 链接视为 HLS（query 不影响判断）。"""
    try:
        return urlparse(url).path.lower().endswith(".m3u8")
    except Exception:  # noqa: BLE001
        return False


def detect_kind(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("magnet:"):
        return "magnet"
    if t.startswith("ed2k://"):
        return "ed2k"
    if t.lower().startswith(("ftp://", "ftps://")):
        return "ftp"
    if _QUARK_RE.search(t):
        return "quark"
    if _BAIDU_RE.search(t):
        return "baidu"
    if _ALI_RE.search(t):
        return "aliyun"
    if _XUNLEI_RE.search(t):
        return "xunlei"
    if _P123_RE.search(t):
        return "p123"
    if t.startswith("http://") or t.startswith("https://"):
        return "hls" if _is_m3u8_url(t.split()[0]) else "direct"
    return "unknown"


# detect_kind 的结果 → 任务 kind（manager 落库/调度用）
_TASK_KIND = {"magnet": "bt", "hls": "hls", "ftp": "ftp", "direct": "http"}


def task_kind_for_url(url: str) -> str:
    """由链接推导下载任务类型；无法识别/网盘分享默认 http（由调用方拦截）。"""
    return _TASK_KIND.get(detect_kind(url), "http")


def suggested_name(url: str) -> str:
    """由链接推导任务显示名/落盘文件名（不含 FTP 账号密码）。"""
    kind = detect_kind(url)
    if kind == "hls":
        from app.core.hls import suggested_hls_filename
        return suggested_hls_filename(url.split()[0])
    if kind == "ftp":
        from app.core.ftp_downloader import suggested_ftp_filename
        return suggested_ftp_filename(url)
    if kind == "magnet":
        q = parse_qs(urlparse(url).query)
        return q.get("dn", ["磁力任务"])[0]
    return PathLikeName(url.split()[0]) if url.strip() else "未命名文件"


def _quark_headers(cookie: str) -> dict:
    h = {
        "User-Agent": UA,
        "Origin": "https://pan.quark.cn",
        "Referer": "https://pan.quark.cn/",
        "Accept": "application/json, text/plain, */*",
    }
    if cookie:
        h["Cookie"] = cookie
    return h


def parse_quark(text: str, cookie: str = "") -> ParseResult:
    """夸克分享链接解析：提取 pwd_id → stoken → 文件列表 → 下载地址."""
    res = ParseResult(kind="quark")
    m = _QUARK_RE.search(text)
    if not m:
        res.error = "不是有效的夸克分享链接"
        return res
    pwd_id = m.group(1)
    passcode = ""
    # 提取码：链接里的 ?pwd=xxxx 或文本中的「提取码 xxxx」
    q = parse_qs(urlparse(text).query)
    if q.get("pwd"):
        passcode = q["pwd"][0]
    else:
        pm = re.search(r"(?:提取码|密码|pwd)\s*[:：]?\s*([0-9a-zA-Z]{4})", text)
        if pm:
            passcode = pm.group(1)

    sess = requests.Session()
    sess.headers.update({"User-Agent": UA, "Referer": "https://pan.quark.cn/"})

    # 1) 取 stoken
    try:
        r = sess.post(
            f"{QUARK_API}/token",
            params={"pr": "ucpro", "fr": "pc"},
            json={"pwd_id": pwd_id, "passcode": passcode},
            headers=_quark_headers(cookie),
            timeout=15,
        )
        data = r.json()
    except Exception as e:  # noqa: BLE001
        res.error = f"请求夸克接口失败：{e}"
        return res

    if data.get("status") != 200 or not (data.get("data") or {}).get("stoken"):
        msg = data.get("message") or "获取分享令牌失败"
        if data.get("code") == 41008 or "登录" in str(msg):
            res.need_cookie = True
            res.error = f"{msg}（需要填写夸克 Cookie 后重试）"
        else:
            res.error = f"夸克返回：{msg}（code={data.get('code')}）"
        return res
    stoken = data["data"]["stoken"]
    res.extra = {"pwd_id": pwd_id, "stoken": stoken}
    res.title = (data.get("data") or {}).get("title", "") or ""

    # 2) 列文件
    files: list[ParsedFile] = []
    try:
        page = 1
        while page <= 5:
            r = sess.get(
                f"{QUARK_API}/detail",
                params={
                    "pr": "ucpro", "fr": "pc", "pwd_id": pwd_id,
                    "stoken": stoken, "pdir_fid": "0", "force": "0",
                    "page": page, "size": "50",
                    "_sort": "file_type:asc,file_name:asc",
                },
                headers=_quark_headers(cookie),
                timeout=15,
            )
            d = r.json()
            if d.get("status") != 200:
                res.error = f"读取文件列表失败：{d.get('message') or d.get('code')}"
                return res
            lst = (d.get("data") or {}).get("list") or []
            for it in lst:
                is_dir = bool(it.get("dir"))
                files.append(
                    ParsedFile(
                        name=it.get("file_name", "未命名"),
                        size=int(it.get("size") or 0),
                        fid=str(it.get("fid", "")),
                        fid_token=str(it.get("share_fid_token", "")),
                        file_type=1 if is_dir else 0,
                        is_dir=is_dir,
                        include_items=int(it.get("include_items") or 0),
                    )
                )
            if len(lst) < 50:
                break
            page += 1
    except Exception as e:  # noqa: BLE001
        res.error = f"解析文件列表失败：{e}"
        return res

    res.files = files
    res.ok = True
    if not files:
        res.error = "分享为空或无法读取（可能需要有效 Cookie）"
    return res


def fetch_quark_download_url(pwd_id: str, stoken: str, fid: str, fid_token: str, cookie: str) -> tuple[str, str]:
    """尝试换取单个文件的下载直链，返回 (url, error)."""
    if not cookie:
        return "", "需要夸克 Cookie（登录后从浏览器复制）"
    try:
        r = requests.post(
            f"{QUARK_API}/download",
            params={"pr": "ucpro", "fr": "pc"},
            json={"fids": [fid], "fid_token_list": [fid_token]},
            headers=_quark_headers(cookie),
            timeout=15,
        )
        d = r.json()
        data = d.get("data") or {}
        url = data.get("download_url") or ""
        if not url:
            # 兼容部分版本字段
            lst = data.get("list") or []
            if lst:
                url = lst[0].get("download_url") or ""
        if url:
            return url, ""
        return "", f"夸克未返回下载地址：{d.get('message') or d.get('code')}"
    except Exception as e:  # noqa: BLE001
        return "", f"换取下载地址失败：{e}"


_ED2K_RE = re.compile(r"ed2k://\|file\|([^|]+)\|(\d+)\|([0-9a-fA-F]{32})\|")
_SHARE_RES = {"quark": _QUARK_RE, "baidu": _BAIDU_RE, "aliyun": _ALI_RE,
              "xunlei": _XUNLEI_RE, "p123": _P123_RE}


def extract_passcode(text: str) -> str:
    """从链接或整段分享文案里提取提取码（?pwd= / 提取码：xxxx）。"""
    q = parse_qs(urlparse(text).query)
    if q.get("pwd"):
        return q["pwd"][0]
    m = re.search(r"(?:提取码|密码|pwd)\s*[:：]?\s*([0-9a-zA-Z]{4,8})", text)
    return m.group(1) if m else ""


def extract_share_info(text: str) -> dict:
    """统一提取分享信息：kind / share_id / passcode（五家网盘通用）。"""
    kind = detect_kind(text)
    info = {"kind": kind, "share_id": "", "passcode": extract_passcode(text)}
    rx = _SHARE_RES.get(kind)
    if rx:
        m = rx.search(text)
        if m:
            info["share_id"] = m.group(1)
    return info


def parse_ed2k(text: str) -> ParseResult:
    """ed2k 电驴链接识别（学 Gopeed）：解析文件名/大小/哈希。

    迅羽暂无 ed2k 下载引擎，如实提示，不假装能下。
    """
    from urllib.parse import unquote
    res = ParseResult(kind="ed2k")
    m = _ED2K_RE.search(text)
    if not m:
        res.error = "不是有效的 ed2k 文件链接"
        return res
    name, size, file_hash = unquote(m.group(1)), int(m.group(2)), m.group(3)
    res.title = name
    res.files = [ParsedFile(name=name, size=size, download_url=text.strip())]
    res.extra = {"hash": file_hash.lower()}
    res.error = "已识别 ed2k 链接，迅羽暂不支持电驴下载（后续版本规划）"
    return res


def parse_link(text: str, cookie: str = "") -> ParseResult:
    text = (text or "").strip()
    kind = detect_kind(text)
    if kind == "direct":
        url = text.split()[0]
        name = PathLikeName(url)
        res = ParseResult(ok=True, kind="direct", title=name)
        res.files = [ParsedFile(name=name, download_url=url)]
        return res
    if kind == "hls":
        # 不预先抓播放列表：建任务后由 HLS 引擎解析（选最高码率合并 .ts）。
        # 加密流/直播快照等限制由引擎在下载时明确提示。
        url = text.split()[0]
        name = suggested_name(url)
        res = ParseResult(ok=True, kind="hls", title=name)
        res.files = [ParsedFile(name=name, download_url=url)]
        return res
    if kind == "ftp":
        from app.core.ftp_downloader import parse_ftp_url
        url = text.split()[0]
        target, err = parse_ftp_url(url)
        if err or target is None:
            res = ParseResult(kind="ftp")
            res.error = err or "FTP 链接无效"
            return res
        name = suggested_name(url)
        res = ParseResult(ok=True, kind="ftp", title=name)
        res.files = [ParsedFile(name=name, download_url=url)]
        # extra 只放可展示信息，绝不放密码
        res.extra = {"host": target.host, "port": target.port,
                     "username": target.username, "scheme": target.scheme}
        return res
    if kind == "magnet":
        dn = ""
        q = parse_qs(urlparse(text).query)
        if q.get("dn"):
            dn = q["dn"][0]
        res = ParseResult(ok=True, kind="magnet", title=dn or "磁力任务")
        res.files = [ParsedFile(name=dn or "磁力任务", download_url=text)]
        return res
    if kind == "ed2k":
        return parse_ed2k(text)
    if kind == "quark":
        return parse_quark(text, cookie)
    if kind in ("baidu", "aliyun", "xunlei", "p123"):
        provider = provider_for_kind(kind)
        res = ParseResult(kind=kind)
        who = provider.name if provider else kind
        info = extract_share_info(text)
        res.extra = info
        res.error = (f"暂未内置 {who} 解析器（已识别分享 ID"
                     f"{' 与提取码' if info['passcode'] else ''}；"
                     "Cookie 已可在设置页预先填写）")
        return res
    res = ParseResult(kind="unknown")
    res.error = ("无法识别的链接，请输入 http(s) 直链、.m3u8 流媒体链接、"
                 "ftp:// 文件链接、磁力链接或夸克分享链接")
    return res


def PathLikeName(url: str) -> str:
    from app.utils import filename_from_url
    return filename_from_url(url)
