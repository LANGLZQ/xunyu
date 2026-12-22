"""网盘解析框架（v1.4）：用户自备 Cookie 的合法解析路线。

原则（写死在框架里）：
- 只用用户自己账号的 Cookie、只走网盘自己的网页接口列自己能看的分享；
- 不内置任何他人账号/Cookie，不绕验证码/风控：接口要求验证时如实报错，
  引导用户去浏览器里打开分享页处理；
- Cookie 只存本机 settings，报错/日志永不回显 Cookie 内容。

框架提供：Cookie 格式校验（只报缺哪个键名，不报值）、解析器注册表、
统一的「未内置/需验证」引导文案。夸克解析器在 link_parser 里（历史原因），
百度/123 解析器在本模块（接口为各网盘网页端公开调用方式，未用真实账号
验证过——无账号时如实报错，不假装成功）；阿里/迅雷接口需签名/验证码，
暂只做识别+引导，不硬凑。
"""
from __future__ import annotations

import re
from typing import Callable, Optional

# 各网盘 Cookie 里通常应包含的键名（只用于提示用户复制全了没有）
EXPECTED_COOKIE_KEYS = {
    "quark": ("__puus",),
    "baidu": ("BDUSS",),
    "aliyun": (),      # 阿里网页端主要靠 Authorization，Cookie 键不固定
    "xunlei": (),
    "p123": (),
}

# 解析状态：builtin=已内置解析器 / guided=仅识别+浏览器引导
PARSER_STATUS = {
    "quark": "builtin",
    "baidu": "builtin",   # v1.4 新增（需用户自己的 Cookie）
    "p123": "builtin",    # v1.4 新增（分享信息接口）
    "aliyun": "guided",
    "xunlei": "guided",
}

_GUIDANCE = {
    "aliyun": ("阿里云盘分享接口需要请求签名，迅羽暂未内置解析器。"
               "可点「在浏览器打开」登录自己的账号，把文件转存到自己网盘后"
               "用官方客户端下载；Cookie 已可预先保存在设置页"),
    "xunlei": ("迅雷云盘分享接口带验证码/风控，迅羽不绕过、暂未内置解析器。"
               "可点「在浏览器打开」登录自己的账号处理；"
               "Cookie 已可预先保存在设置页"),
}


def parse_cookie_header(cookie: str) -> dict:
    """'a=1; b=2' → {'a': '1', 'b': '2'}；容忍多余空格与无值段。"""
    out = {}
    for part in (cookie or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


def validate_cookie(provider_id: str, cookie: str) -> tuple[bool, str]:
    """校验 Cookie 像不像样。返回 (可用, 提示)；提示永不包含 Cookie 值。"""
    cookie = (cookie or "").strip()
    if not cookie:
        return False, "还没有填写 Cookie（登录网盘网页版后，从浏览器请求头复制）"
    if "\n" in cookie or "\r" in cookie:
        return False, "Cookie 里混进了换行，请只复制 Cookie 那一行的内容"
    pairs = parse_cookie_header(cookie)
    if not pairs:
        return False, "Cookie 格式不对，应是「键=值; 键=值」的样子"
    expected = EXPECTED_COOKIE_KEYS.get(provider_id, ())
    missing = [k for k in expected if k not in pairs]
    if missing:
        return False, (f"Cookie 里没看到 {'、'.join(missing)}，"
                       "可能没复制全（登录后再复制一次）")
    return True, f"Cookie 已填写（{len(pairs)} 个键）"


def guidance_for(provider_id: str) -> str:
    return _GUIDANCE.get(provider_id, "")


# ---------- 解析器注册表 ----------
# 解析器签名：fn(text, cookie, session=None) -> ParseResult（link_parser 定义）
_PARSERS: dict[str, Callable] = {}


def register_parser(kind: str, fn: Callable) -> None:
    _PARSERS[kind] = fn


def get_parser(kind: str) -> Optional[Callable]:
    return _PARSERS.get(kind)


def registered_kinds() -> list[str]:
    return sorted(_PARSERS)


# ---------- 链接提取（从整段分享文案里抠链接） ----------
_LINK_RE = re.compile(
    r"(https?://[^\s，。；、\"'<>]+|magnet:\?[^\s，。；、\"'<>]+"
    r"|ed2k://\|[^\s，。；、\"'<>]+|ftp://[^\s，。；、\"'<>]+)", re.I)


def extract_links(text: str) -> list[str]:
    """从粘贴的整段文案里提取全部链接（去重保序，去掉尾随标点）。"""
    out, seen = [], set()
    for m in _LINK_RE.finditer(text or ""):
        url = m.group(1).rstrip(")）]】.,")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out
