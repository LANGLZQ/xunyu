"""HLS / M3U8 下载引擎（v1.3，学 Gopeed 2.0 的 HLS 下载）。

能力：
  - 解析 master playlist，自动选最高码率（BANDWIDTH 最大）的 variant
  - 解析 media playlist，分片相对/绝对 URL 均可（urljoin 解析）
  - 分片并发下载（上限 8）、单分片自动重试 3 次、按序合并为 .ts
    （fMP4 的 EXT-X-MAP 初始化段会一并合并，输出 .mp4）
  - 支持 EXT-X-BYTERANGE 分片（Range 请求）
  - 暂停/失败保留已下分片（``<文件>.xyhls/`` 目录），恢复时跳过已完成分片
  - 限速、进度/状态回调与 HttpDownloader 完全一致的接口风格

如实标注的限制：
  - 加密流（EXT-X-KEY / EXT-X-SESSION-KEY 的 METHOD 不是 NONE，
    如 AES-128、SAMPLE-AES）明确报错，不假装支持、不尝试解密
  - 直播流（无 EXT-X-ENDLIST）按「快照」处理：只下载抓取播放列表
    那一刻已有的分片，不持续追直播；状态消息会明确提示
  - 默认下载最高码率一路；v1.7 起可在「媒体解析」里选定变体流
    （variant_uri），字幕轨（EXT-X-MEDIA TYPE=SUBTITLES）可单独
    下载为外挂字幕；独立音轨仍不单独抓取/混流（无 ffmpeg 依赖）
  - 总大小未知时进度为不确定状态；master 含 BANDWIDTH 时用
    码率×时长估算总大小（仅供进度显示，完成时以真实大小为准）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

import requests

from app import config
from app.core.downloader import RateLimiter, resolve_output_path, sha256_ok
from app.utils import filename_from_url, sanitize_filename

CONNECT_TIMEOUT = 15
READ_TIMEOUT = 60
RETRY_MAX = 3
MAX_SEGMENT_WORKERS = 8
MAX_PLAYLIST_DEPTH = 3  # master 套 master 的递归上限，防死循环


class HlsError(RuntimeError):
    """HLS 解析/下载的明确错误（消息可直接展示给用户）。"""


@dataclass
class Variant:
    uri: str
    bandwidth: int = 0
    resolution: str = ""
    codecs: str = ""          # v1.7 CODECS，如 avc1.640028,mp4a.40.2
    frame_rate: float = 0.0   # v1.7 FRAME-RATE
    audio_group: str = ""     # v1.7 AUDIO 组 id
    subtitles_group: str = ""  # v1.7 SUBTITLES 组 id
    name: str = ""            # v1.7 NAME（部分源给的档位名）

    @property
    def width(self) -> int:
        try:
            return int(self.resolution.lower().split("x")[0])
        except (ValueError, IndexError):
            return 0

    @property
    def height(self) -> int:
        try:
            return int(self.resolution.lower().split("x")[1])
        except (ValueError, IndexError):
            return 0


@dataclass
class MediaTrack:
    """EXT-X-MEDIA 独立轨（v1.7：字幕/音轨列举，字幕可单独下载）。"""
    type: str = ""            # SUBTITLES / AUDIO / VIDEO / CLOSED-CAPTIONS
    group_id: str = ""
    name: str = ""
    language: str = ""
    uri: str = ""
    default: bool = False
    forced: bool = False
    autoselect: bool = False


@dataclass
class Segment:
    uri: str
    duration: float = 0.0
    byte_range: Optional[tuple[int, int]] = None  # (offset, length)


@dataclass
class MediaPlaylist:
    segments: list[Segment] = field(default_factory=list)
    is_live: bool = True          # 无 EXT-X-ENDLIST 视为直播
    encrypted_method: str = ""    # 非空且 != NONE 表示加密
    init_uri: str = ""            # EXT-X-MAP 初始化段（fMP4）
    init_byte_range: Optional[tuple[int, int]] = None

    @property
    def total_duration(self) -> float:
        return sum(s.duration for s in self.segments)


_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def _parse_attrs(text: str) -> dict:
    """解析 HLS 属性列表，正确处理带引号且含逗号的值（如 CODECS）。"""
    attrs = {}
    for m in _ATTR_RE.finditer(text or ""):
        attrs[m.group(1)] = m.group(2).strip().strip('"')
    return attrs


def _parse_byte_range(value: str, prev_end: int) -> Optional[tuple[int, int]]:
    """EXT-X-BYTERANGE:<length>[@<offset>]，省略 offset 时紧接上一段。"""
    try:
        if "@" in value:
            length_s, offset_s = value.split("@", 1)
            return int(offset_s), int(length_s)
        return prev_end, int(value)
    except ValueError:
        return None


def parse_master_playlist(text: str, base_url: str) -> list[Variant]:
    """从 master playlist 提取 variant 列表（URI 已解析为绝对地址）。"""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    variants: list[Variant] = []
    pending: Optional[dict] = None
    for ln in lines:
        if ln.startswith("#EXT-X-STREAM-INF:"):
            pending = _parse_attrs(ln.split(":", 1)[1])
        elif ln and not ln.startswith("#") and pending is not None:
            try:
                bw = int(pending.get("BANDWIDTH") or
                         pending.get("AVERAGE-BANDWIDTH") or 0)
            except ValueError:
                bw = 0
            try:
                fps = float(pending.get("FRAME-RATE") or 0)
            except ValueError:
                fps = 0.0
            variants.append(Variant(
                uri=urljoin(base_url, ln), bandwidth=bw,
                resolution=pending.get("RESOLUTION", ""),
                codecs=pending.get("CODECS", ""), frame_rate=fps,
                audio_group=pending.get("AUDIO", ""),
                subtitles_group=pending.get("SUBTITLES", ""),
                name=pending.get("NAME", "")))
            pending = None
    return variants


def parse_media_tracks(text: str, base_url: str) -> list[MediaTrack]:
    """从 master playlist 提取 EXT-X-MEDIA 独立轨（字幕/音轨等，v1.7）。"""
    tracks: list[MediaTrack] = []
    for raw in (text or "").splitlines():
        ln = raw.strip()
        if not ln.startswith("#EXT-X-MEDIA:"):
            continue
        attrs = _parse_attrs(ln.split(":", 1)[1])
        uri = attrs.get("URI", "")
        tracks.append(MediaTrack(
            type=(attrs.get("TYPE") or "").upper(),
            group_id=attrs.get("GROUP-ID", ""),
            name=attrs.get("NAME", ""),
            language=attrs.get("LANGUAGE", ""),
            uri=urljoin(base_url, uri) if uri else "",
            default=(attrs.get("DEFAULT") or "").upper() == "YES",
            forced=(attrs.get("FORCED") or "").upper() == "YES",
            autoselect=(attrs.get("AUTOSELECT") or "").upper() == "YES",
        ))
    return tracks


def parse_media_playlist(text: str, base_url: str) -> MediaPlaylist:
    """解析 media playlist：分片、直播/点播、加密、初始化段、字节范围。"""
    pl = MediaPlaylist()
    pending_duration = 0.0
    pending_range: Optional[tuple[int, int]] = None
    prev_range_end = 0
    for raw in (text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("#EXT-X-ENDLIST"):
            pl.is_live = False
        elif ln.startswith("#EXT-X-KEY:") or ln.startswith("#EXT-X-SESSION-KEY:"):
            method = _parse_attrs(ln.split(":", 1)[1]).get("METHOD", "")
            if method and method.upper() != "NONE":
                pl.encrypted_method = method.upper()
        elif ln.startswith("#EXT-X-MAP:"):
            attrs = _parse_attrs(ln.split(":", 1)[1])
            if attrs.get("URI"):
                pl.init_uri = urljoin(base_url, attrs["URI"])
                if attrs.get("BYTERANGE"):
                    pl.init_byte_range = _parse_byte_range(
                        attrs["BYTERANGE"], 0)
        elif ln.startswith("#EXTINF:"):
            try:
                pending_duration = float(
                    ln.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                pending_duration = 0.0
        elif ln.startswith("#EXT-X-BYTERANGE:"):
            pending_range = _parse_byte_range(
                ln.split(":", 1)[1].strip(), prev_range_end)
            if pending_range:
                prev_range_end = pending_range[0] + pending_range[1]
        elif ln.startswith("#"):
            continue
        else:
            pl.segments.append(Segment(
                uri=urljoin(base_url, ln), duration=pending_duration,
                byte_range=pending_range))
            pending_duration = 0.0
            pending_range = None
    return pl


def is_master_playlist(text: str) -> bool:
    return "#EXT-X-STREAM-INF" in (text or "")


def pick_best_variant(variants: list[Variant]) -> Optional[Variant]:
    """选最高码率一路；码率相同/缺失时取先出现的一路。"""
    if not variants:
        return None
    return max(variants, key=lambda v: v.bandwidth)


def suggested_hls_filename(url: str) -> str:
    """由 m3u8 URL 推导输出文件名：xxx.m3u8 → xxx.ts。"""
    name = filename_from_url(url)
    stem = Path(name).stem or "视频"
    return sanitize_filename(f"{stem}.ts")


class HlsDownloader:
    """单个 HLS 下载任务。run() 返回最终状态字符串（与 HttpDownloader 一致）。"""

    def __init__(
        self,
        url: str,
        save_dir: str,
        filename: str = "",
        file_path: str = "",
        threads: int = 8,
        headers: Optional[dict] = None,
        speed_limit_kbps: int = 0,
        expected_sha256: str = "",
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
        state_cb: Optional[Callable[[str, str], None]] = None,
        variant_uri: str = "",
    ):
        self.url = url
        # v1.7 用户选定的变体流地址；空=自动选最高码率（原行为）
        self.variant_uri = (variant_uri or "").strip()
        self.save_dir = save_dir
        self.filename = filename
        self.file_path = file_path
        self.threads = max(1, min(int(threads or 8), MAX_SEGMENT_WORKERS))
        self.headers = headers or {"User-Agent": config.DEFAULT_SETTINGS["ua"]}
        self.limiter = RateLimiter((speed_limit_kbps or 0) * 1024)
        self.expected_sha256 = (expected_sha256 or "").strip().lower()
        self.progress_cb = progress_cb
        self.state_cb = state_cb
        self.downloaded = 0
        self.total = 0
        self._lock = threading.Lock()
        self._last_emit_t = 0.0
        self._last_emit_b = 0

    # ---------- helpers ----------
    def _emit_state(self, state: str, msg: str = "") -> None:
        if self.state_cb:
            try:
                self.state_cb(state, msg)
            except Exception:  # noqa: BLE001
                pass

    def _emit_progress(self, speed: float = 0.0, force: bool = False) -> None:
        if not self.progress_cb:
            return
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last_emit_t < 0.4:
                return
            if speed <= 0 and now > self._last_emit_t:
                speed = ((self.downloaded - self._last_emit_b)
                         / max(now - self._last_emit_t, 0.001))
            self._last_emit_t = now
            self._last_emit_b = self.downloaded
            downloaded, total = self.downloaded, self.total
        try:
            self.progress_cb(downloaded, max(total, downloaded), speed)
        except Exception:  # noqa: BLE001
            pass

    def _fetch_text(self, url: str) -> tuple[str, str]:
        """抓取播放列表，返回 (文本, 重定向后的最终 URL)。失败抛 HlsError。"""
        last_err = ""
        for attempt in range(1, RETRY_MAX + 1):
            try:
                with requests.get(
                        url, headers=self.headers,
                        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                        allow_redirects=True) as r:
                    if r.status_code != 200:
                        raise HlsError(f"播放列表请求失败：HTTP {r.status_code}")
                    text = r.content.decode("utf-8", errors="replace")
                    final_url = r.url or url
                if "#EXTM3U" not in text[:1024]:
                    raise HlsError("该链接不是有效的 M3U8 播放列表")
                return text, final_url
            except HlsError:
                raise
            except Exception as e:  # noqa: BLE001
                last_err = str(e)
                if attempt < RETRY_MAX:
                    time.sleep(0.5 * attempt)
        raise HlsError(f"播放列表请求失败：{last_err}")

    def _resolve_media(self) -> tuple[MediaPlaylist, int]:
        """跟随 master → media，返回 (media playlist, 选中码率 bps)。"""
        url = self.url
        bandwidth = 0
        for _ in range(MAX_PLAYLIST_DEPTH + 1):
            text, final_url = self._fetch_text(url)
            # master 层也可能声明 SESSION-KEY 加密
            head = parse_media_playlist(text, final_url)
            if head.encrypted_method:
                raise HlsError(
                    f"HLS 加密流（{head.encrypted_method}）暂不支持下载，"
                    "迅羽不会尝试解密")
            if not is_master_playlist(text):
                return head, bandwidth
            variants = parse_master_playlist(text, final_url)
            best = None
            if self.variant_uri:
                best = next((v for v in variants
                             if v.uri == self.variant_uri), None)
                if best is None:
                    raise HlsError(
                        "选定的格式已不在播放列表里（源可能已更新），"
                        "请重新解析格式后再下载")
            else:
                best = pick_best_variant(variants)
            if best is None:
                raise HlsError("Master 播放列表里没有可用的码率分支")
            bandwidth = best.bandwidth or bandwidth
            url = best.uri
        raise HlsError("播放列表嵌套层级过深，已放弃")

    def _output_name(self, pl: MediaPlaylist) -> str:
        name = (self.filename or "").strip()
        if not name:
            name = suggested_hls_filename(self.url)
        stem, suffix = Path(name).stem, Path(name).suffix.lower()
        # fMP4（有初始化段）合并结果是 MP4 容器；普通 TS 分片合并为 .ts。
        # 用户明确给了 .mp4/.mkv 等扩展名则尊重，只纠正 .m3u8/无扩展名。
        if suffix in ("", ".m3u8", ".m3u"):
            suffix = ".mp4" if pl.init_uri else ".ts"
        elif pl.init_uri and suffix == ".ts":
            suffix = ".mp4"
        return sanitize_filename(f"{stem or '视频'}{suffix}")

    # ---------- segment download ----------
    def _download_segment(self, seg: Segment, dest: Path,
                          pause_event, cancel_event) -> str:
        """下载单个分片到 dest（先写 .tmp，完整后原子改名）。带重试。"""
        if dest.exists() and dest.stat().st_size > 0:
            with self._lock:
                self.downloaded += dest.stat().st_size
            return "done"
        tmp = Path(str(dest) + ".tmp")
        last_err = ""
        for attempt in range(1, RETRY_MAX + 1):
            if cancel_event.is_set():
                return "canceled"
            if pause_event.is_set():
                return "paused"
            headers = dict(self.headers)
            if seg.byte_range:
                off, length = seg.byte_range
                headers["Range"] = f"bytes={off}-{off + length - 1}"
            try:
                written = 0
                with requests.get(
                        seg.uri, headers=headers, stream=True,
                        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                        allow_redirects=True) as r:
                    if r.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {r.status_code}")
                    if seg.byte_range and r.status_code == 200:
                        # 服务器忽略 Range：跳过 offset 前的字节，只取本段
                        skip = seg.byte_range[0]
                        want = seg.byte_range[1]
                    else:
                        skip, want = 0, None
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(64 * 1024):
                            if cancel_event.is_set() or pause_event.is_set():
                                # 未完成分片作废：扣回已计进度、删临时文件，
                                # 恢复时整片重下（已完成分片不受影响）
                                with self._lock:
                                    self.downloaded = max(
                                        0, self.downloaded - written)
                                try:
                                    tmp.unlink(missing_ok=True)
                                except OSError:
                                    pass  # Windows 上文件仍打开，恢复时覆盖即可
                                return ("canceled" if cancel_event.is_set()
                                        else "paused")
                            if not chunk:
                                continue
                            if skip:
                                if len(chunk) <= skip:
                                    skip -= len(chunk)
                                    continue
                                chunk = chunk[skip:]
                                skip = 0
                            if want is not None:
                                chunk = chunk[:max(0, want - written)]
                                if not chunk:
                                    break
                            f.write(chunk)
                            written += len(chunk)
                            with self._lock:
                                self.downloaded += len(chunk)
                            self.limiter.consume(len(chunk))
                            self._emit_progress()
                if written == 0:
                    raise RuntimeError("分片为空")
                if seg.byte_range and written != seg.byte_range[1]:
                    raise RuntimeError(
                        f"分片字节范围不完整：{written}/{seg.byte_range[1]}")
                os.replace(tmp, dest)
                return "done"
            except Exception as e:  # noqa: BLE001
                last_err = str(e)
                # 本次尝试写入的字节作废，避免进度虚高
                try:
                    bad = tmp.stat().st_size if tmp.exists() else 0
                except OSError:
                    bad = 0
                with self._lock:
                    self.downloaded = max(0, self.downloaded - bad)
                tmp.unlink(missing_ok=True)
                if attempt < RETRY_MAX:
                    time.sleep(0.5 * attempt)
        self._emit_state("failed", f"HLS 分片下载失败（{dest.name}）：{last_err}")
        return "failed"

    # ---------- entry ----------
    def run(self, pause_event: threading.Event,
            cancel_event: threading.Event) -> str:
        self._emit_state("starting", "正在解析 M3U8 播放列表…")
        try:
            pl, bandwidth = self._resolve_media()
        except HlsError as e:
            self._emit_state("failed", str(e))
            return "failed"
        if pl.encrypted_method:
            self._emit_state(
                "failed",
                f"HLS 加密流（{pl.encrypted_method}）暂不支持下载，迅羽不会尝试解密")
            return "failed"
        if not pl.segments:
            self._emit_state("failed", "播放列表里没有分片")
            return "failed"
        if cancel_event.is_set():
            return "canceled"
        if pause_event.is_set():
            self._emit_state("paused")
            return "paused"

        final_path = resolve_output_path(
            self.save_dir, self._output_name(pl), self.file_path,
            resume_markers=(".xyhls",))
        self.file_path = str(final_path)
        seg_dir = Path(str(final_path) + ".xyhls")

        # 续传校验：分片清单变了（直播快照刷新/换源）就丢弃旧分片重下。
        # meta 只存清单哈希，不落盘保存带 token 的分片 URL。
        manifest = hashlib.sha256(json.dumps(
            [[s.uri, s.byte_range] for s in pl.segments] +
            [[pl.init_uri, pl.init_byte_range]],
            ensure_ascii=False).encode("utf-8")).hexdigest()
        meta_path = seg_dir / "meta.json"
        if seg_dir.exists():
            keep = False
            try:
                keep = (json.loads(meta_path.read_text(encoding="utf-8"))
                        .get("manifest") == manifest)
            except Exception:  # noqa: BLE001
                keep = False
            if not keep:
                shutil.rmtree(seg_dir, ignore_errors=True)
        seg_dir.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps({"manifest": manifest}),
                             encoding="utf-8")

        if bandwidth and pl.total_duration:
            self.total = int(bandwidth * pl.total_duration / 8)
        live_note = "（直播流快照：仅下载当前已有分片）" if pl.is_live else ""
        self._emit_state(
            "downloading",
            f"HLS 下载中：{len(pl.segments)} 个分片{live_note}")

        jobs: list[tuple[Segment, Path]] = []
        if pl.init_uri:
            jobs.append((Segment(uri=pl.init_uri,
                                 byte_range=pl.init_byte_range),
                         seg_dir / "init.part"))
        for i, seg in enumerate(pl.segments):
            jobs.append((seg, seg_dir / f"seg{i:06d}.part"))

        results: list[str] = ["init"] * len(jobs)

        def _wrap(idx: int, seg: Segment, dest: Path) -> None:
            results[idx] = self._download_segment(
                seg, dest, pause_event, cancel_event)

        workers = max(1, min(self.threads, len(jobs)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_wrap, i, seg, dest)
                       for i, (seg, dest) in enumerate(jobs)]
            for fut in futures:
                fut.result()

        if cancel_event.is_set():
            shutil.rmtree(seg_dir, ignore_errors=True)
            self._emit_state("canceled")
            return "canceled"
        if pause_event.is_set():
            self._emit_state("paused", "已暂停，已下分片保留，恢复时继续")
            return "paused"
        if any(r != "done" for r in results):
            self._emit_state(
                "failed", "部分 HLS 分片下载失败（已下分片保留，可重试续传）")
            return "failed"

        # 按序合并：初始化段（如有）在最前，其后依次是各分片
        self._emit_state("downloading", "正在合并 HLS 分片…")
        try:
            tmp_path = Path(str(final_path) + ".xymerge")
            with open(tmp_path, "wb") as out:
                for _seg, dest in jobs:
                    with open(dest, "rb") as src:
                        shutil.copyfileobj(src, out, 1024 * 1024)
            merged = tmp_path.stat().st_size
            if merged == 0:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError("合并结果为空")
            os.replace(tmp_path, final_path)
        except Exception as e:  # noqa: BLE001
            self._emit_state("failed", f"HLS 合并失败：{e}")
            return "failed"
        shutil.rmtree(seg_dir, ignore_errors=True)

        self.downloaded = final_path.stat().st_size
        self.total = self.downloaded
        self._emit_progress(0, force=True)
        if not sha256_ok(final_path, self.expected_sha256):
            self._emit_state("failed", "SHA-256 校验不通过，文件可能损坏")
            return "failed"
        self._emit_state("completed", str(final_path))
        return "completed"
