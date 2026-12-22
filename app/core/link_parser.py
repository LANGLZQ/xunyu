"""分享链接解析器（可扩展的插件式设计）.

支持：
  - 直链 http(s)：直接作为下载任务
  - HLS 流媒体 .m3u8：识别为 HLS 任务（v1.3，学 Gopeed 2.0）
  - FTP / FTPS 文件链接：识别为 FTP 任务（v1.3，学 Gopeed 2.0）
  - 磁力 magnet: ：识别为 BT 任务
  - 夸克网盘分享：解析文件列表 + 换取下载地址（需要 Cookie，接口可能随官方变动）
  - 百度 / 123 网盘（v1.4）：用户自备 Cookie 走网页接口列分享文件
  - 阿里 / 迅雷：接口需签名/验证码，只识别 + 浏览器引导，不绕风控
  - ed2k（v1.4）：解析后可直接建任务下载（引擎在 app/core/ed2k.py）
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import parse_qs, urlparse

import requests

from app.utils import human_size
from app.core import cloud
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
_TASK_KIND = {"magnet": "bt", "hls": "hls", "ftp": "ftp", "direct": "http",
              "ed2k": "ed2k"}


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
    if kind == "ed2k":
        from app.core.ed2k import parse_ed2k_link
        link = parse_ed2k_link(url)
        return link.name if link else "ed2k 任务"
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
    """ed2k 电驴链接解析（v1.4 起可直接建任务下载，学 Gopeed）。"""
    from app.core.ed2k import parse_ed2k_link
    res = ParseResult(kind="ed2k")
    link = parse_ed2k_link(text)
    if link is None:
        res.error = "不是有效的 ed2k 文件链接（应为 ed2k://|file|文件名|大小|哈希|/）"
        return res
    res.ok = True
    res.title = link.name
    res.files = [ParsedFile(name=link.name, size=link.size,
                            download_url=text.strip())]
    res.extra = {"hash": link.file_hash, "sources": link.sources,
                 "aich": link.aich}
    if not link.sources:
        res.extra["note"] = ("链接未自带源，下载时需在「设置」里配置 "
                             "ed2k 服务器找源")
    return res


def parse_link(text: str, cookie: str = "") -> ParseResult:
    text = (text or "").strip()
    kind = detect_kind(text)
    if kind == "unknown":
        # 整段分享文案里抠出链接（保留提取码信息）
        links = cloud.extract_links(text)
        if links:
            passcode = extract_passcode(text)
            text = links[0] + (f" 提取码：{passcode}" if passcode else "")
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
    parser = cloud.get_parser(kind)
    if parser is not None:
        return parser(text, cookie)
    if kind in ("baidu", "aliyun", "xunlei", "p123", "quark"):
        provider = provider_for_kind(kind)
        res = ParseResult(kind=kind)
        who = provider.name if provider else kind
        info = extract_share_info(text)
        res.extra = info
        guide = cloud.guidance_for(kind)
        res.error = guide or (
            f"暂未内置 {who} 解析器（已识别分享 ID"
            f"{' 与提取码' if info['passcode'] else ''}）")
        return res
    res = ParseResult(kind="unknown")
    res.error = ("无法识别的链接，请输入 http(s) 直链、.m3u8 流媒体链接、"
                 "ftp:// 文件链接、magnet: 磁力、ed2k:// 电驴链接，"
                 "或夸克/百度/123 等网盘分享链接")
    return res


def PathLikeName(url: str) -> str:
    from app.utils import filename_from_url
    return filename_from_url(url)


# ---------- 百度网盘（v1.4：用户自备 Cookie，走网页接口） ----------
def parse_baidu(text: str, cookie: str = "", session=None) -> ParseResult:
    """百度分享解析：验提取码 → 分享页取 shareid/uk → 列第一层文件。

    只用用户自己的 Cookie；接口要求验证码时如实报错引导去浏览器，
    不尝试绕过。下载直链（dlink）接口若未返回，文件只列出不假装能下，
    解析页会引导在浏览器打开。未用真实账号验证过，失败时报错带原因。
    """
    res = ParseResult(kind="baidu")
    info = extract_share_info(text)
    share_id, passcode = info["share_id"], info["passcode"]
    if not share_id:
        res.error = "不是有效的百度网盘分享链接"
        return res
    ok_cookie, cookie_hint = cloud.validate_cookie("baidu", cookie)
    if not ok_cookie:
        res.need_cookie = True
        res.error = f"百度解析需要你自己的 Cookie：{cookie_hint}"
        res.extra = info
        return res
    sess = session or requests.Session()
    headers = {"User-Agent": UA, "Referer": "https://pan.baidu.com/",
               "Cookie": cookie}
    surl = share_id[1:] if share_id.startswith("1") else share_id
    try:
        if passcode:
            r = sess.post(
                "https://pan.baidu.com/share/verify",
                params={"surl": surl, "channel": "chunlei", "web": "1",
                        "app_id": "250528", "clienttype": "0"},
                data={"pwd": passcode, "vcode": "", "vcode_str": ""},
                headers=headers, timeout=15)
            d = r.json()
            if d.get("errno") not in (0, None):
                res.error = (f"百度提取码校验失败（errno={d.get('errno')}）："
                             "提取码不对，或接口要求验证码——"
                             "请点「在浏览器打开」登录后处理，迅羽不绕验证码")
                return res
        page = sess.get(f"https://pan.baidu.com/s/{share_id}",
                        headers=headers, timeout=15)
        html = page.text or ""
        m_sid = re.search(r'"shareid"\s*:\s*(\d+)', html)
        m_uk = re.search(r'"uk"\s*:\s*(\d+)', html)
        if not (m_sid and m_uk):
            res.error = ("百度分享页没取到 shareid/uk：分享可能已失效，"
                         "或 Cookie 已过期（重新登录复制），"
                         "也可点「在浏览器打开」确认")
            return res
        r = sess.get(
            "https://pan.baidu.com/share/list",
            params={"uk": m_uk.group(1), "shareid": m_sid.group(1),
                    "order": "other", "desc": "1", "showempty": "0",
                    "web": "1", "page": "1", "num": "100", "dir": "/",
                    "channel": "chunlei", "app_id": "250528",
                    "clienttype": "0"},
            headers=headers, timeout=15)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        res.error = f"请求百度接口失败：{e}"
        return res
    if d.get("errno") not in (0, None):
        res.error = (f"百度返回错误 errno={d.get('errno')}"
                     f"（{d.get('errmsg') or d.get('show_msg') or ''}）")
        return res
    files = []
    for it in d.get("list") or []:
        is_dir = str(it.get("isdir")) == "1"
        files.append(ParsedFile(
            name=it.get("server_filename") or "未命名",
            size=int(it.get("size") or 0),
            fid=str(it.get("fs_id") or ""),
            is_dir=is_dir,
            download_url=it.get("dlink") or "",
        ))
    res.files = files
    res.ok = bool(files)
    res.extra = {**info, "shareid": m_sid.group(1), "uk": m_uk.group(1)}
    if not files:
        res.error = "分享为空或无法读取第一层文件"
    elif not any(f.download_url for f in files if not f.is_dir):
        res.extra["note"] = ("已列出文件，但百度未返回下载直链："
                             "请点「在浏览器打开」用自己的账号下载/转存")
    return res


# ---------- 123云盘（v1.4：分享信息接口） ----------
def parse_p123(text: str, cookie: str = "", session=None) -> ParseResult:
    """123云盘分享解析：share/info 列文件，share/download/info 换直链。

    Cookie 可选（部分分享免登录可列）；换直链失败时文件仍列出并如实提示。
    未用真实账号验证过。
    """
    res = ParseResult(kind="p123")
    info = extract_share_info(text)
    share_key = info["share_id"]
    if not share_key:
        res.error = "不是有效的 123云盘分享链接"
        return res
    sess = session or requests.Session()
    headers = {"User-Agent": UA, "Referer": "https://www.123pan.com/",
               "platform": "web", "App-Version": "3"}
    if cookie:
        headers["Cookie"] = cookie
    try:
        r = sess.get("https://www.123pan.com/api/share/info",
                     params={"shareKey": share_key,
                             "SharePwd": info["passcode"]},
                     headers=headers, timeout=15)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        res.error = f"请求 123云盘接口失败：{e}"
        return res
    if d.get("code") not in (0, 200, None):
        msg = d.get("message") or d.get("msg") or ""
        res.need_cookie = not bool(cookie)
        res.error = (f"123云盘返回：{msg}（code={d.get('code')}）"
                     + ("；可填自己的 Cookie 后重试" if not cookie else ""))
        return res
    data = d.get("data") or {}
    res.title = data.get("ShareName") or ""
    files = []
    for it in data.get("InfoList") or []:
        is_dir = int(it.get("Type") or 0) == 1
        f = ParsedFile(
            name=it.get("FileName") or "未命名",
            size=int(it.get("Size") or 0),
            fid=str(it.get("FileId") or ""),
            is_dir=is_dir,
        )
        f.error = "" if is_dir else json.dumps(
            {"Etag": it.get("Etag", ""), "S3keyFlag": it.get("S3keyFlag", "")},
            ensure_ascii=False)
        files.append(f)
    res.files = files
    res.ok = bool(files)
    res.extra = {**info, "share_key": share_key}
    if not files:
        res.error = "分享为空或无法读取（可能需要提取码/Cookie）"
    return res


def fetch_p123_download_url(share_key: str, parsed: ParsedFile,
                            cookie: str = "", session=None) -> tuple[str, str]:
    """123 单文件换直链，返回 (url, error)。"""
    try:
        meta = json.loads(parsed.error or "{}")
    except ValueError:
        meta = {}
    sess = session or requests.Session()
    headers = {"User-Agent": UA, "Referer": "https://www.123pan.com/",
               "platform": "web", "App-Version": "3"}
    if cookie:
        headers["Cookie"] = cookie
    try:
        r = sess.post("https://www.123pan.com/api/share/download/info",
                      json={"ShareKey": share_key,
                            "FileID": int(parsed.fid or 0),
                            "Etag": meta.get("Etag", ""),
                            "S3keyFlag": meta.get("S3keyFlag", ""),
                            "Size": parsed.size},
                      headers=headers, timeout=15)
        d = r.json()
        url = (d.get("data") or {}).get("DownloadURL") or ""
        if url:
            return url, ""
        return "", f"123云盘未返回下载地址：{d.get('message') or d.get('code')}"
    except Exception as e:  # noqa: BLE001
        return "", f"换取 123 下载地址失败：{e}"


cloud.register_parser("quark", parse_quark)
cloud.register_parser("baidu", parse_baidu)
cloud.register_parser("p123", parse_p123)
