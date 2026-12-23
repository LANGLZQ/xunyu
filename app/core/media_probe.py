"""媒体格式 / 字幕 / 播放列表解析（v1.7，学 yt-dlp 的 -F/--list-subs/
播放列表思路，代码自写，只用标准库 + 已有 requests）。

能力边界（诚实说明，界面与 README 同步）：
- 只解析「直链媒体」与「HLS（.m3u8）主/媒体播放列表」本身公开的
  信息：Content-Type/大小、变体流的分辨率/码率/编码、字幕轨。
- 不解析各视频站的私有接口/网页提取器（那是 yt-dlp 上千个
  extractor 的工作量），不绕 DRM/付费墙/登录限制；加密 HLS
  只列出并明确标注，下载仍由 HLS 引擎报错拒绝。
- 只应下载用户有权下载的内容（自己的文件、公开授权/开放许可内容等）。

字幕：HLS EXT-X-MEDIA TYPE=SUBTITLES 轨 + 直链同目录外挂
.srt/.vtt 发现；下载后 vtt 基础转 srt（去 WEBVTT 头/NOTE 等）。
播放列表：m3u 文件/URL 与 HLS 媒体列表区分，条目去重+上限。
"""
from __future__ import annotations

import mimetypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urljoin, urlparse

import requests

from app import config
from app.core.hls import (is_master_playlist, parse_master_playlist,
                          parse_media_playlist, parse_media_tracks)
from app.utils import filename_from_cd, filename_from_url, human_size

CONNECT_TIMEOUT = 15
READ_TIMEOUT = 30
MAX_PLAYLIST_ENTRIES = 500     # 播放列表入队上限，防误粘贴/超大列表
MAX_PLAYLIST_BYTES = 5 * 1024 * 1024
RIGHTS_NOTICE = ("请只下载你有权下载的内容（自己的文件、公开授权或开放许可"
                 "内容等）；迅羽不绕 DRM、付费墙与登录限制，加密流会明确"
                 "报错。")

# 外挂字幕发现候选：同名 + 常见语言后缀（只探 HEAD，不下载内容）
_SIDECAR_SUFFIXES = (".srt", ".vtt", ".zh.srt", ".zh.vtt", ".zh-CN.srt",
                     ".zh-CN.vtt", ".en.srt", ".en.vtt", ".chs.srt",
                     ".cht.srt")
_LANG_BY_SUFFIX = {"zh": "zh", "zh-cn": "zh-CN", "en": "en",
                   "chs": "zh-CN", "cht": "zh-TW"}


class ProbeError(RuntimeError):
    """解析失败的明确错误（消息可直接展示）。"""


@dataclass
class MediaFormat:
    format_id: str
    url: str
    kind: str = "http"          # http 直链 / hls 变体流
    ext: str = ""
    resolution: str = ""
    width: int = 0
    height: int = 0
    bandwidth: int = 0          # bps，HLS 变体才有
    codecs: str = ""
    frame_rate: float = 0.0
    content_type: str = ""
    size: int = 0               # 直链为真实大小，HLS 为码率×时长估算
    size_estimated: bool = False
    note: str = ""

    @property
    def label(self) -> str:
        bits = [f"[{self.format_id}]"]
        if self.resolution:
            bits.append(self.resolution)
        elif self.height:
            bits.append(f"{self.height}p")
        if self.bandwidth:
            bits.append(f"{self.bandwidth / 1000:.0f} kbps")
        if self.codecs:
            bits.append(self.codecs)
        if self.ext:
            bits.append(self.ext)
        if self.content_type:
            bits.append(self.content_type)
        if self.size:
            bits.append(("约 " if self.size_estimated else "")
                        + human_size(self.size))
        if self.note:
            bits.append(self.note)
        return " · ".join(bits)


@dataclass
class SubtitleTrack:
    url: str
    language: str = ""
    name: str = ""
    ext: str = "vtt"            # vtt / srt（HLS 字幕轨多为 vtt 分片）
    source: str = "hls"         # hls / sidecar
    is_default: bool = False
    forced: bool = False

    @property
    def label(self) -> str:
        who = self.name or self.language or "字幕"
        lang = f"（{self.language}）" if self.language and \
            self.language not in who else ""
        src = "HLS 字幕轨" if self.source == "hls" else "外挂字幕"
        return f"{who}{lang} · {self.ext} · {src}"


@dataclass
class ProbeResult:
    url: str
    title: str = ""
    kind: str = ""              # hls / direct / playlist
    formats: list[MediaFormat] = field(default_factory=list)
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    is_live: bool = False
    encrypted_method: str = ""
    duration: float = 0.0
    note: str = ""

    @property
    def best_format(self) -> Optional[MediaFormat]:
        return max(self.formats, key=lambda f: (f.bandwidth, f.height),
                   default=None)


@dataclass
class PlaylistEntry:
    url: str
    title: str = ""
    duration: float = 0.0
    index: int = 1              # 1 起的序号（模板 %(playlist_index)s）


@dataclass
class PlaylistResult:
    entries: list[PlaylistEntry] = field(default_factory=list)
    title: str = ""
    duplicates: int = 0
    truncated: bool = False
    is_hls: bool = False        # 实为 HLS 媒体列表（应按单任务下载）
    note: str = ""


def _headers(headers: Optional[dict]) -> dict:
    return headers or {"User-Agent": config.DEFAULT_SETTINGS["ua"]}


def _is_m3u8(url: str, content_type: str = "") -> bool:
    if urlparse(url).path.lower().endswith(".m3u8"):
        return True
    return "mpegurl" in (content_type or "").lower()


def select_format(formats: list[MediaFormat], selector: str) -> MediaFormat:
    """yt-dlp 式基础选择器：best/worst/格式号/720p/height<=720。"""
    if not formats:
        raise ProbeError("没有可选格式")
    sel = (selector or "best").strip().lower()
    ranked = sorted(formats, key=lambda f: (f.bandwidth, f.height, f.size))
    if sel in ("best", "b", ""):
        return ranked[-1]
    if sel in ("worst", "w"):
        return ranked[0]
    m = re.fullmatch(r"(\d+)p", sel) or \
        re.fullmatch(r"height<=(\d+)", sel)
    if m:
        cap = int(m.group(1))
        under = [f for f in ranked if 0 < f.height <= cap]
        if under:
            return under[-1]
        known = [f for f in ranked if f.height]
        return known[0] if known else ranked[-1]
    for f in formats:
        if f.format_id.lower() == sel:
            return f
    raise ProbeError(
        f"没有编号为 {selector} 的格式（可用 best/worst/720p 或列表中的编号）")


# ---------------- HLS / 直链探测 ----------------

def _probe_hls(url: str, text: str, final_url: str) -> ProbeResult:
    title = Path(filename_from_url(final_url)).stem or "视频"
    res = ProbeResult(url=url, title=title, kind="hls")
    head = parse_media_playlist(text, final_url)
    res.encrypted_method = head.encrypted_method
    if is_master_playlist(text):
        variants = parse_master_playlist(text, final_url)
        # 按码率从低到高编号，最高一路标「最高码率」（学 yt-dlp -F 排序）
        variants.sort(key=lambda v: (v.bandwidth, v.height))
        for i, v in enumerate(variants):
            res.formats.append(MediaFormat(
                format_id=str(i), url=v.uri, kind="hls", ext="ts",
                resolution=v.resolution, width=v.width, height=v.height,
                bandwidth=v.bandwidth, codecs=v.codecs,
                frame_rate=v.frame_rate,
                note="最高码率" if i == len(variants) - 1 else ""))
        for t in parse_media_tracks(text, final_url):
            if t.type == "SUBTITLES" and t.uri:
                res.subtitles.append(SubtitleTrack(
                    url=t.uri, language=t.language, name=t.name,
                    ext="vtt", source="hls", is_default=t.default,
                    forced=t.forced))
        if not res.formats:
            raise ProbeError("Master 播放列表里没有可用的变体流")
        res.note = (f"HLS 主播放列表：{len(res.formats)} 路变体流"
                    + (f"，{len(res.subtitles)} 条字幕轨"
                       if res.subtitles else "，无独立字幕轨"))
    else:
        res.is_live = head.is_live
        res.duration = head.total_duration
        res.formats.append(MediaFormat(
            format_id="0", url=final_url, kind="hls", ext="ts",
            note=f"{len(head.segments)} 个分片"
                 + ("，直播快照" if head.is_live else "")))
        res.note = "HLS 媒体播放列表（单路流）"
    if res.encrypted_method:
        res.note += (f"；加密流（{res.encrypted_method}），"
                     "迅羽不解密、下载会明确报错")
    return res


def discover_sidecar_subtitles(url: str,
                               headers: Optional[dict] = None,
                               session=None) -> list[SubtitleTrack]:
    """探直链同目录的同名外挂字幕（HEAD 探测，200 且非 HTML 才算）。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return []
    path = parsed.path
    stem_path = path.rsplit(".", 1)[0] if "." in Path(path).name else path
    if not stem_path or stem_path == path:
        return []
    sess = session or requests
    found: list[SubtitleTrack] = []
    for suffix in _SIDECAR_SUFFIXES:
        cand = parsed._replace(path=stem_path + suffix, query="",
                               fragment="").geturl()
        try:
            r = sess.head(cand, headers=_headers(headers),
                          timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                          allow_redirects=True)
        except Exception:  # noqa: BLE001  探不到就当没有，不打扰主流程
            continue
        ctype = (r.headers.get("Content-Type") or "").lower()
        if r.status_code != 200 or "text/html" in ctype:
            continue
        parts = suffix.strip(".").split(".")
        ext = parts[-1]
        lang = _LANG_BY_SUFFIX.get(parts[0].lower(), "") \
            if len(parts) > 1 else ""
        found.append(SubtitleTrack(
            url=cand, language=lang, name=Path(unquote(stem_path)).name,
            ext=ext, source="sidecar"))
    return found


def probe_media(url: str, headers: Optional[dict] = None,
                with_sidecars: bool = True) -> ProbeResult:
    """解析直链媒体或 HLS：返回可选格式与字幕轨（不下载媒体本身）。"""
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ProbeError("媒体解析只支持 http(s) 直链或 .m3u8 链接")
    hdrs = _headers(headers)
    if _is_m3u8(url):
        try:
            with requests.get(url, headers=hdrs,
                              timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                              allow_redirects=True) as r:
                if r.status_code != 200:
                    raise ProbeError(f"播放列表请求失败：HTTP {r.status_code}")
                text = r.content.decode("utf-8", errors="replace")
                final_url = r.url or url
        except ProbeError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ProbeError(f"播放列表请求失败：{e}") from e
        if "#EXTM3U" not in text[:1024]:
            raise ProbeError("该链接不是有效的 M3U8 播放列表")
        return _probe_hls(url, text, final_url)

    # 直链：HEAD 探 Content-Type/大小/文件名，HEAD 不行再 Range 探一字节
    info = {}
    final_url = url
    try:
        r = requests.head(url, headers=hdrs,
                          timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                          allow_redirects=True)
        if r.status_code == 200:
            info, final_url = dict(r.headers), r.url or url
        else:
            raise ProbeError(f"直链探测失败：HTTP {r.status_code}")
    except ProbeError:
        raise
    except Exception:  # noqa: BLE001  部分服务器不支持 HEAD，降级探测
        info = {}
    if not info:
        try:
            with requests.get(url, headers={**hdrs, "Range": "bytes=0-0"},
                              stream=True,
                              timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                              allow_redirects=True) as r:
                if r.status_code not in (200, 206):
                    raise ProbeError(f"直链探测失败：HTTP {r.status_code}")
                info, final_url = dict(r.headers), r.url or url
        except ProbeError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ProbeError(f"直链探测失败：{e}") from e
    ctype = (info.get("Content-Type") or "").split(";")[0].strip().lower()
    if _is_m3u8(final_url, ctype):
        return probe_media(final_url, headers=headers,
                           with_sidecars=with_sidecars)
    name = filename_from_cd(info.get("Content-Disposition") or "") or \
        filename_from_url(final_url)
    ext = Path(name).suffix.lstrip(".").lower()
    if not ext and ctype:
        guessed = mimetypes.guess_extension(ctype) or ""
        ext = guessed.lstrip(".")
        if ext:
            name = f"{Path(name).stem or '媒体'}.{ext}"
    size = 0
    crange = info.get("Content-Range") or ""
    m = re.search(r"/(\d+)\s*$", crange)
    if m:
        size = int(m.group(1))
    elif (info.get("Content-Length") or "").isdigit():
        size = int(info["Content-Length"])
    res = ProbeResult(url=url, title=Path(name).stem or "媒体",
                      kind="direct")
    res.formats.append(MediaFormat(
        format_id="0", url=final_url, kind="http", ext=ext,
        content_type=ctype, size=size))
    res.note = "直链媒体（单格式）"
    if with_sidecars:
        res.subtitles = discover_sidecar_subtitles(final_url, headers)
        if res.subtitles:
            res.note += f"，发现 {len(res.subtitles)} 条外挂字幕"
    return res


# ---------------- 字幕下载与转换 ----------------

_TS_RE = re.compile(
    r"(\d{1,2}:\d{2}:\d{2})[.,](\d{1,3})\s*-->\s*"
    r"(\d{1,2}:\d{2}:\d{2})[.,](\d{1,3})")


def vtt_to_srt(text: str) -> str:
    """WebVTT → SRT 基础转换：去头/NOTE/STYLE/REGION/ cue 设置，改时间戳。"""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[tuple[str, list[str]]] = []
    i = 0
    # 跳过 WEBVTT 头与其元信息行（到第一个空行）
    while i < len(lines) and lines[i].strip():
        i += 1
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            continue
        if line.startswith(("NOTE", "STYLE", "REGION")):
            while i < len(lines) and lines[i].strip():
                i += 1
            continue
        if "-->" not in line:
            # cue 标识行，下一行应是时间轴
            if i < len(lines) and "-->" in lines[i]:
                line = lines[i].strip()
                i += 1
            else:
                continue
        m = _TS_RE.search(line)
        if not m:
            continue
        start = f"{m.group(1)},{m.group(2).ljust(3, '0')}"
        end = f"{m.group(3)},{m.group(4).ljust(3, '0')}"
        body = []
        while i < len(lines) and lines[i].strip():
            body.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
            i += 1
        if body:
            cues.append((f"{start} --> {end}", body))
    out = []
    for idx, (ts, body) in enumerate(cues, 1):
        out.append(str(idx))
        out.append(ts)
        out.extend(body)
        out.append("")
    return "\n".join(out)


def _fetch_text(url: str, headers: Optional[dict]) -> str:
    with requests.get(url, headers=_headers(headers),
                      timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                      allow_redirects=True) as r:
        if r.status_code != 200:
            raise ProbeError(f"字幕下载失败：HTTP {r.status_code}")
        raw = r.content
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def fetch_subtitle_text(track: SubtitleTrack,
                        headers: Optional[dict] = None) -> str:
    """取字幕全文：直链文件直接取；HLS 字幕轨逐分片拼接（去重复头）。"""
    text = _fetch_text(track.url, headers)
    if "#EXTM3U" not in text[:1024]:
        return text
    pl = parse_media_playlist(text, track.url)
    if pl.encrypted_method:
        raise ProbeError(
            f"字幕轨是加密流（{pl.encrypted_method}），迅羽不解密")
    if not pl.segments:
        raise ProbeError("字幕播放列表里没有分片")
    parts = []
    for seg in pl.segments:
        seg_text = _fetch_text(seg.uri, headers)
        if parts:
            # 后续分片去掉 WEBVTT 头与 X-TIMESTAMP-MAP 行再拼
            seg_lines = [ln for ln in seg_text.splitlines()
                         if not ln.startswith(("WEBVTT", "X-TIMESTAMP-MAP"))]
            seg_text = "\n".join(seg_lines)
        parts.append(seg_text.strip())
    return "\n\n".join(parts) + "\n"


def subtitle_filename(stem: str, track: SubtitleTrack,
                      convert_to_srt: bool = True) -> str:
    from app.core.naming import sanitize_output_name
    ext = "srt" if convert_to_srt else (track.ext or "vtt")
    lang = re.sub(r"[^A-Za-z0-9-]", "", track.language or "")
    base = sanitize_output_name(stem or "字幕")
    base = Path(base).stem or "字幕"
    return f"{base}.{lang}.{ext}" if lang else f"{base}.{ext}"


def download_subtitle(track: SubtitleTrack, save_dir: str, stem: str,
                      headers: Optional[dict] = None,
                      convert_to_srt: bool = True) -> Path:
    """下载一条字幕到 save_dir，vtt 默认转 srt；同名不覆盖（加序号）。"""
    text = fetch_subtitle_text(track, headers)
    is_vtt = text.lstrip().startswith("WEBVTT") or track.ext == "vtt"
    if convert_to_srt and is_vtt:
        converted = vtt_to_srt(text)
        if converted.strip():
            text = converted
    dest_dir = Path(save_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = subtitle_filename(stem, track, convert_to_srt)
    dest = dest_dir / name
    n = 1
    while dest.exists() and dest.read_text(
            encoding="utf-8", errors="ignore") != text:
        dest = dest_dir / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    dest.write_text(text, encoding="utf-8")
    return dest


# ---------------- m3u 播放列表 ----------------

def is_hls_text(text: str) -> bool:
    """HLS（主/媒体）播放列表特征，与普通 m3u 条目列表区分。"""
    head = text or ""
    return ("#EXT-X-STREAM-INF" in head or "#EXT-X-TARGETDURATION" in head
            or "#EXT-X-MEDIA-SEQUENCE" in head)


_EXTINF_RE = re.compile(r"#EXTINF:\s*(-?[\d.]+)\s*(?:,[^\n]*)?$", re.M)


def parse_m3u_playlist(text: str, base_url: str = "",
                       cap: int = MAX_PLAYLIST_ENTRIES) -> PlaylistResult:
    """解析 m3u 条目列表：#EXTINF 标题/时长、相对地址、去重、上限。"""
    res = PlaylistResult()
    if is_hls_text(text):
        res.is_hls = True
        res.note = "这是 HLS 播放列表（单路/多路流），请按媒体格式下载，"
        res.note += "不要按条目批量入队"
        return res
    seen: set[str] = set()
    title, duration = "", 0.0
    group = ""
    for raw in (text or "").splitlines():
        line = raw.strip().strip("\ufeff")
        if not line:
            continue
        if line.startswith("#EXTINF"):
            m = re.match(r"#EXTINF:\s*(-?[\d.]+)[^,]*,(.*)$", line)
            if m:
                try:
                    duration = max(0.0, float(m.group(1)))
                except ValueError:
                    duration = 0.0
                title = m.group(2).strip()
                gm = re.search(r'group-title="([^"]*)"', line)
                group = gm.group(1) if gm else group
            continue
        if line.startswith("#EXTGRP:"):
            group = line.split(":", 1)[1].strip()
            continue
        if line.startswith("#PLAYLIST:"):
            res.title = line.split(":", 1)[1].strip()
            continue
        if line.startswith("#"):
            continue
        url = urljoin(base_url, line) if base_url else line
        if not url.lower().startswith(("http://", "https://", "ftp://",
                                       "ftps://", "magnet:", "ed2k://")):
            title, duration = "", 0.0
            continue
        if url in seen:
            res.duplicates += 1
            title, duration = "", 0.0
            continue
        seen.add(url)
        if len(res.entries) >= cap:
            res.truncated = True
            break
        entry_title = title or Path(
            unquote(urlparse(url).path)).stem or "未命名"
        res.entries.append(PlaylistEntry(
            url=url, title=entry_title, duration=duration,
            index=len(res.entries) + 1))
        title, duration = "", 0.0
    if res.truncated:
        res.note = f"条目超过上限 {cap}，已截断"
    return res


def fetch_playlist(source: str, headers: Optional[dict] = None,
                   cap: int = MAX_PLAYLIST_ENTRIES) -> PlaylistResult:
    """从 m3u URL 或本地文件读播放列表（大小上限防超大文件）。"""
    source = (source or "").strip()
    if source.lower().startswith(("http://", "https://")):
        try:
            with requests.get(source, headers=_headers(headers),
                              timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                              allow_redirects=True) as r:
                if r.status_code != 200:
                    raise ProbeError(f"播放列表请求失败：HTTP {r.status_code}")
                raw = r.content[:MAX_PLAYLIST_BYTES + 1]
                final_url = r.url or source
        except ProbeError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ProbeError(f"播放列表请求失败：{e}") from e
        if len(raw) > MAX_PLAYLIST_BYTES:
            raise ProbeError("播放列表文件过大（超过 5 MB），已拒绝解析")
        text = raw.decode("utf-8-sig", errors="replace")
        return parse_m3u_playlist(text, base_url=final_url, cap=cap)
    path = Path(os.path.expanduser(source))
    if not path.is_file():
        raise ProbeError("请输入 m3u 播放列表的 http(s) 链接或本地文件路径")
    if path.stat().st_size > MAX_PLAYLIST_BYTES:
        raise ProbeError("播放列表文件过大（超过 5 MB），已拒绝解析")
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    # 本地相对条目按文件所在目录拼成 file 路径条目会被协议过滤，
    # 因此只保留绝对链接条目（相对本地文件不在本版范围，如实过滤）
    return parse_m3u_playlist(text, base_url="", cap=cap)


def parse_playlist_items(spec: str, total: int) -> list[int]:
    """yt-dlp --playlist-items 基础版：'1-5,8' → 0 起下标列表。"""
    spec = (spec or "").strip()
    if not spec:
        return list(range(total))
    picked: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            rng = range(lo, hi + 1) if lo <= hi else range(lo, hi - 1, -1)
            picked.extend(i - 1 for i in rng)
        elif part.isdigit():
            picked.append(int(part) - 1)
        else:
            raise ProbeError(f"播放列表条目选择写法不对：{part}（如 1-5,8）")
    out, seen = [], set()
    for i in picked:
        if 0 <= i < total and i not in seen:
            seen.add(i)
            out.append(i)
    return out
