"""媒体识别 / 未下完预览 / 播放位置记忆（v1.4，学 FDM 未下完音视频预览）。

播放方式（诚实说明）：
- 内嵌播放器依赖 QtMultimedia，它不在 PySide6-Essentials 里、打包时也被
  排除以控制体积；只有用户环境里装了完整 PySide6（含 Addons）时才有内嵌
  播放，见 app/ui/player_dialog.py。
- 默认走系统默认播放器打开。系统播放器里播到哪迅羽拿不到，所以「播放
  位置记忆」只在内嵌播放时能自动记录/续播；系统播放时仅保留已有记录并
  提示，不假装能续播。

未下完预览能播多少，取决于落盘方式：
- 单线程 HTTP / FTP 的 .xypart 是从头顺序写的，可预览已下部分；
- 多线程 HTTP 的 .xypart0 是文件开头第一片，可预览第一片；
- HLS 已下分片在 .xyhls 目录里，可把已连续下载的分片拼成预览文件；
- BT 文件可能稀疏/乱序落盘，只能尽力打开，可能花屏或卡住，如实提示。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts",
              ".m4v", ".webm", ".rmvb", ".mpg", ".mpeg", ".3gp", ".m2ts"}
AUDIO_EXTS = {".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".wma",
              ".ape", ".opus", ".mka"}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS

# 预览至少要有这么多字节才值得打开（太小播放器多半报错）
MIN_PREVIEW_BYTES = 64 * 1024


def media_kind(name_or_path: str) -> str:
    """返回 'video' / 'audio' / ''（按扩展名识别，不读文件头）。"""
    ext = Path(str(name_or_path or "")).suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    return ""


def is_media(name_or_path: str) -> bool:
    return bool(media_kind(name_or_path))


def format_position(seconds: float) -> str:
    s = max(0, int(seconds or 0))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


@dataclass
class PreviewTarget:
    path: str                 # 实际交给播放器打开的路径
    is_partial: bool = False  # 是否未下完预览
    note: str = ""            # 给用户看的说明
    available_bytes: int = 0
    total_bytes: int = 0

    @property
    def percent(self) -> float:
        if self.total_bytes > 0:
            return min(100.0, self.available_bytes * 100.0 / self.total_bytes)
        return 100.0 if not self.is_partial else 0.0


def _size(p: Path) -> int:
    try:
        return p.stat().st_size if p.is_file() else 0
    except OSError:
        return 0


def make_preview_link(part: Path, display_name: str) -> Path:
    """给无扩展名的 .xypart 做一个带正确扩展名的硬链接供播放器识别。

    硬链接不占额外空间、随原文件增长；失败（跨盘/权限）就原样返回 part，
    播放器可能仍能靠文件头识别。已存在的旧预览链接先删再建，避免指向旧任务。
    """
    ext = Path(display_name).suffix
    if not ext or part.suffix.lower() == ext.lower():
        return part
    link = part.with_name(Path(display_name).stem + ".preview" + ext)
    try:
        if link.exists() or link.is_symlink():
            # 已是同一文件的硬链接则直接用
            try:
                if os.path.samefile(link, part):
                    return link
            except OSError:
                pass
            link.unlink()
        os.link(part, link)
        return link
    except OSError:
        return part


def _hls_preview(final: Path, total: int) -> Optional[PreviewTarget]:
    """HLS：把 .xyhls 里从 0 开始连续已下的分片拼成预览文件。"""
    seg_dir = Path(str(final) + ".xyhls")
    if not seg_dir.is_dir():
        return None
    parts: list[Path] = []
    init = seg_dir / "init.part"
    if _size(init) > 0:
        parts.append(init)
    i = 0
    while True:
        seg = seg_dir / f"seg{i:06d}.part"
        if _size(seg) <= 0:
            break
        parts.append(seg)
        i += 1
    avail = sum(_size(p) for p in parts)
    if not parts or avail < MIN_PREVIEW_BYTES:
        return None
    preview = final.with_name(final.stem + ".preview" + (final.suffix or ".ts"))
    try:
        with open(preview, "wb") as out:
            for p in parts:
                with open(p, "rb") as fh:
                    while True:
                        buf = fh.read(1024 * 256)
                        if not buf:
                            break
                        out.write(buf)
    except OSError:
        return None
    return PreviewTarget(
        path=str(preview), is_partial=True,
        note=f"HLS 未下完预览：已拼好前 {i} 个分片，播到拼好的位置会停",
        available_bytes=avail, total_bytes=total)


def preview_candidate(task: dict) -> Optional[PreviewTarget]:
    """由任务记录找可播放文件；找不到/太小返回 None（调用方给提示）。"""
    name = task.get("name") or ""
    if not is_media(name) and not is_media(task.get("file_path") or ""):
        return None
    total = int(task.get("total_size") or 0)
    status = task.get("status") or ""
    final = None
    if task.get("file_path"):
        final = Path(task["file_path"])
    elif task.get("save_dir") and name:
        final = Path(task["save_dir"]) / name
    if final is None:
        return None

    if status == "completed" and _size(final) > 0:
        return PreviewTarget(path=str(final), is_partial=False,
                             available_bytes=_size(final),
                             total_bytes=total or _size(final))

    # 未完成：按落盘形态找可预览部分
    if task.get("kind") == "hls":
        got = _hls_preview(final, total)
        if got:
            return got
    single = Path(str(final) + ".xypart")
    if _size(single) >= MIN_PREVIEW_BYTES:
        link = make_preview_link(single, final.name)
        return PreviewTarget(
            path=str(link), is_partial=True,
            note="未下完预览：只能播已下载的部分，播到下载进度处会停；"
                 "下载继续进行时重新点预览可看更多",
            available_bytes=_size(single), total_bytes=total)
    first_chunk = Path(str(final) + ".xypart0")
    if _size(first_chunk) >= MIN_PREVIEW_BYTES:
        link = make_preview_link(first_chunk, final.name)
        return PreviewTarget(
            path=str(link), is_partial=True,
            note="未下完预览（多线程下载）：只能播文件开头的第一片",
            available_bytes=_size(first_chunk), total_bytes=total)
    # BT 等直接落盘到最终文件名的：尽力打开，如实提示可能不完整
    if _size(final) >= MIN_PREVIEW_BYTES:
        return PreviewTarget(
            path=str(final), is_partial=True,
            note="未下完预览：该文件可能乱序落盘，播放可能花屏/卡住",
            available_bytes=_size(final), total_bytes=total)
    return None


def preview_unavailable_reason(task: dict) -> str:
    name = task.get("name") or ""
    if not is_media(name) and not is_media(task.get("file_path") or ""):
        return "这不是音视频文件，没有可预览的内容"
    if task.get("status") == "queued":
        return "任务还没开始下载，没有可预览的内容"
    return (f"已下载的部分还太小（不足 {MIN_PREVIEW_BYTES // 1024} KB），"
            "等下载多一点再预览")


# ---------- 系统默认播放器 ----------
def system_open_command(path: str, platform: str = "") -> list[str]:
    """各平台用系统默认程序打开文件的命令（Windows 走 os.startfile，返回空）。"""
    plat = platform or sys.platform
    if plat.startswith("win"):
        return []
    if plat == "darwin":
        return ["open", path]
    return ["xdg-open", path]


def open_with_system_player(path: str, runner: Optional[Callable] = None,
                            platform: str = "") -> tuple[bool, str]:
    """用系统默认播放器打开；runner 可注入便于测试。返回 (成功, 错误说明)。"""
    if not Path(path).exists():
        return False, f"文件不存在：{path}"
    plat = platform or sys.platform
    try:
        if runner is not None:
            runner(path)
        elif plat.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(system_open_command(path, plat),
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, f"用系统默认播放器打开失败：{e}"


# ---------- 播放位置记忆 ----------
class PlaybackStore:
    """播放位置存 settings 表的一个 JSON（key=playback_positions）。

    get_setting/set_setting 注入 Database 的同名方法；最多记 200 个文件，
    超了丢最旧的。位置只由内嵌播放器写入（系统播放器拿不到位置）。
    """

    KEY = "playback_positions"
    MAX_ENTRIES = 200

    def __init__(self, get_setting: Callable, set_setting: Callable):
        self._get = get_setting
        self._set = set_setting

    def _load(self) -> dict:
        try:
            data = json.loads(self._get(self.KEY, "") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _save(self, data: dict) -> None:
        if len(data) > self.MAX_ENTRIES:
            items = sorted(data.items(),
                           key=lambda kv: (kv[1] or {}).get("updated", 0))
            data = dict(items[-self.MAX_ENTRIES:])
        self._set(self.KEY, json.dumps(data, ensure_ascii=False))

    @staticmethod
    def _key(path: str) -> str:
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    def save_position(self, path: str, position_s: float,
                      duration_s: float = 0) -> None:
        if not path or position_s is None or position_s < 0:
            return
        data = self._load()
        # 播到结尾附近视为看完，清掉记录下次从头播
        if duration_s and position_s >= duration_s - 10:
            data.pop(self._key(path), None)
        else:
            data[self._key(path)] = {
                "pos": float(position_s), "dur": float(duration_s or 0),
                "updated": time.time(),
            }
        self._save(data)

    def get_position(self, path: str) -> float:
        entry = self._load().get(self._key(path)) or {}
        try:
            return max(0.0, float(entry.get("pos") or 0))
        except (TypeError, ValueError):
            return 0.0

    def resume_position(self, path: str) -> float:
        """值得续播的位置（>5 秒才续，太靠前直接从头更自然）。"""
        pos = self.get_position(path)
        return pos if pos > 5 else 0.0

    def clear(self, path: str) -> None:
        data = self._load()
        if data.pop(self._key(path), None) is not None:
            self._save(data)
