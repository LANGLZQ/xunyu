"""网盘服务商注册表：链接类型 → 名称 / Cookie 设置键 / 输入提示.

设置页与解析页共用这份注册表，后续新增网盘只需在这里加一条 + 在 link_parser.py 加解析器。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CloudProvider:
    id: str
    name: str
    cookie_key: str
    placeholder: str
    hint: str


CLOUD_PROVIDERS: tuple[CloudProvider, ...] = (
    CloudProvider(
        id="quark",
        name="夸克网盘",
        cookie_key="quark_cookie",
        placeholder="夸克 Cookie：登录 pan.quark.cn 后从浏览器请求头复制",
        hint="列目录不需要 Cookie；换取下载直链时使用",
    ),
    CloudProvider(
        id="baidu",
        name="百度网盘",
        cookie_key="baidu_cookie",
        placeholder="百度网盘 Cookie：登录 pan.baidu.com 后复制（含 BDUSS / STOKEN）",
        hint="v1.4 起可用自己的 Cookie 解析分享（列文件；直链以接口返回为准）",
    ),
    CloudProvider(
        id="aliyun",
        name="阿里云盘",
        cookie_key="aliyun_cookie",
        placeholder="阿里云盘 Cookie：登录 alipan.com 后从浏览器请求头复制",
        hint="接口需签名，暂为识别+浏览器引导；Cookie 先保存备用",
    ),
    CloudProvider(
        id="xunlei",
        name="迅雷云盘",
        cookie_key="xunlei_cookie",
        placeholder="迅雷云盘 Cookie：登录 pan.xunlei.com 后从浏览器请求头复制",
        hint="接口带验证码，暂为识别+浏览器引导；Cookie 先保存备用",
    ),
    CloudProvider(
        id="p123",
        name="123云盘",
        cookie_key="p123_cookie",
        placeholder="123云盘 Cookie：登录 123pan.com 后从浏览器请求头复制",
        hint="v1.4 起可解析分享并换直链（Cookie 可选）",
    ),
)

# 链接类型 kind（link_parser.detect_kind 的返回值）→ 网盘 id
KIND_TO_PROVIDER_ID = {
    "quark": "quark",
    "baidu": "baidu",
    "aliyun": "aliyun",
    "xunlei": "xunlei",
    "p123": "p123",
}

_BY_ID = {p.id: p for p in CLOUD_PROVIDERS}


def provider_by_id(pid: str) -> Optional[CloudProvider]:
    return _BY_ID.get(pid)


def provider_for_kind(kind: str) -> Optional[CloudProvider]:
    return _BY_ID.get(KIND_TO_PROVIDER_ID.get(kind, ""))
