"""多线程分片下载引擎（HTTP/HTTPS），支持断点续传、暂停、取消、限速.

文件落盘方式：
  - 每个分片写入独立的 `.xypart{i}` 文件
  - 元数据写入 `.xymeta`（JSON：url / total / chunks）
  - 全部分片完成后按序合并为最终文件，删除临时文件
  - 暂停时保留 part + meta，恢复时按已下载字节数续传
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import requests

from app import config
from app.utils import filename_from_cd, filename_from_url, human_speed, sanitize_filename

CHUNK_READ = 64 * 1024  # 每次读 64KB
CONNECT_TIMEOUT = 15
READ_TIMEOUT = 60
RETRY_MAX = 3


class RateLimiter:
    """简单的令牌桶限速器，rate 为 字节/秒，<=0 表示不限速."""

    def __init__(self, rate_bps: float):
        self.rate = max(0.0, float(rate_bps))
        self._lock = threading.Lock()
        self._allowance = self.rate
        self._last = time.monotonic()

    def set_rate(self, rate_bps: float) -> None:
        """运行中调整限速（v1.6 单任务限速即时生效）。"""
        with self._lock:
            self.rate = max(0.0, float(rate_bps))
            self._allowance = min(self._allowance, self.rate) if self.rate else 0.0
            self._last = time.monotonic()

    def consume(self, n: int) -> None:
        if self.rate <= 0:
            return
        sleep_for = 0.0
        with self._lock:
            now = time.monotonic()
            dt = now - self._last
            self._last = now
            self._allowance = min(self.rate, self._allowance + dt * self.rate)
            if self._allowance < n:
                sleep_for = (n - self._allowance) / self.rate
                self._allowance = 0.0
            else:
                self._allowance -= n
        if sleep_for > 0:
            time.sleep(min(sleep_for, 1.0))


def resolve_output_path(save_dir: str, filename: str, file_path: str = "",
                        resume_markers: tuple = (".xymeta",)) -> Path:
    """决定最终落盘路径（HTTP/HLS/FTP 共用）。

    同名文件已存在、且没有本任务的续传标记（part/meta/分片目录）时
    自动改名 ``名字 (1).ext``，避免覆盖用户已有文件；有续传标记则
    视为本任务续传，沿用原路径。file_path 非空（暂停后恢复）直接用它。
    """
    if file_path:
        p = Path(file_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    Path(save_dir).mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(filename or "未命名文件")
    base = Path(save_dir) / safe
    has_marker = any(Path(str(base) + m).exists() for m in resume_markers)
    if base.exists() and not has_marker:
        stem, suffix = base.stem, base.suffix
        for i in range(1, 1000):
            cand = Path(save_dir) / f"{stem} ({i}){suffix}"
            if not cand.exists() and not any(
                    Path(str(cand) + m).exists() for m in resume_markers):
                return cand
    return base


def sha256_ok(path: Path, expected: str) -> bool:
    """expected 为空视为不校验（True）；否则比对文件 SHA-256。"""
    expected = (expected or "").strip().lower()
    if not expected:
        return True
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(1024 * 1024), b""):
            h.update(buf)
    return h.hexdigest() == expected


class ProbeResult:
    def __init__(self):
        self.ok = False
        self.total = 0
        self.ranges = False
        self.filename = ""
        self.final_url = ""
        self.error = ""


def probe(url: str, headers: dict) -> ProbeResult:
    """探测 URL：总大小 / 是否支持 Range / 文件名."""
    res = ProbeResult()
    res.final_url = url
    try:
        r = requests.get(
            url, headers={**headers, "Range": "bytes=0-0"},
            stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), allow_redirects=True,
        )
    except Exception as e:  # noqa: BLE001
        res.error = f"连接失败：{e}"
        return res
    try:
        res.final_url = r.url or url
        cd = r.headers.get("Content-Disposition", "")
        res.filename = filename_from_cd(cd) or filename_from_url(res.final_url)
        if r.status_code == 206:
            res.ranges = True
            cr = r.headers.get("Content-Range", "")
            # bytes 0-0/12345
            if "/" in cr:
                try:
                    total = int(cr.rsplit("/", 1)[-1])
                    res.total = total
                except ValueError:
                    res.total = 0
            if not res.total:
                try:
                    res.total = int(r.headers.get("Content-Length", 0) or 0)
                except ValueError:
                    res.total = 0
            res.ok = True
        elif r.status_code in (200,):
            res.ranges = False
            try:
                res.total = int(r.headers.get("Content-Length", 0) or 0)
            except ValueError:
                res.total = 0
            res.ok = True
        else:
            hint = {401: "需要登录/授权", 403: "服务器拒绝访问（可能链接已过期或需登录）",
                    404: "文件不存在（链接可能已失效）",
                    410: "链接已过期", 429: "请求太频繁，稍后再试"}.get(
                        r.status_code, "")
            res.error = f"HTTP {r.status_code}" + (f"：{hint}" if hint else "")
    finally:
        r.close()
    return res


class HttpDownloader:
    """单个 HTTP 下载任务。run() 返回最终状态字符串."""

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
    ):
        self.url = url
        self.save_dir = save_dir
        self.filename = filename
        self.file_path = file_path
        self.threads = max(1, int(threads or 8))
        self.headers = headers or {"User-Agent": config.DEFAULT_SETTINGS["ua"]}
        self.limiter = RateLimiter((speed_limit_kbps or 0) * 1024)
        self.expected_sha256 = (expected_sha256 or "").strip().lower()
        self.progress_cb = progress_cb
        self.state_cb = state_cb
        self._lock = threading.Lock()
        self._downloaded = 0
        self._total = 0
        self._meta_path: Optional[Path] = None

    # ---------- helpers ----------
    def _emit_state(self, state: str, msg: str = "") -> None:
        if self.state_cb:
            try:
                self.state_cb(state, msg)
            except Exception:  # noqa: BLE001
                pass

    def _emit_progress(self, speed: float) -> None:
        if self.progress_cb:
            try:
                self.progress_cb(self._downloaded, self._total, speed)
            except Exception:  # noqa: BLE001
                pass

    def _resolve_path(self, name: str) -> Path:
        return resolve_output_path(self.save_dir, name, self.file_path)

    # ---------- single stream fallback ----------
    def _download_single(self, final_path: Path, pause_event, cancel_event) -> str:
        part = Path(str(final_path) + ".xypart")
        self._emit_state("downloading", "服务器不支持分片，使用单线程下载")
        have = part.stat().st_size if part.exists() else 0
        headers = dict(self.headers)
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with requests.get(
                self.url, headers=headers, stream=True,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), allow_redirects=True,
            ) as r:
                if r.status_code not in (200, 206):
                    self._emit_state("failed", f"HTTP {r.status_code}")
                    return "failed"
                if r.status_code == 200:
                    have = 0  # 服务器不支持续传，从头来
                try:
                    cl = int(r.headers.get("Content-Length", 0) or 0)
                except ValueError:
                    cl = 0
                if cl:
                    self._total = have + cl
                done = have
                with open(part, "ab" if have else "wb") as f:
                    last_t, last_b = time.monotonic(), 0
                    for chunk in r.iter_content(CHUNK_READ):
                        if cancel_event.is_set():
                            self._emit_state("canceled")
                            return "canceled"
                        if pause_event.is_set():
                            self._emit_state("paused")
                            return "paused"
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            self._downloaded = done
                            self.limiter.consume(len(chunk))
                            now = time.monotonic()
                            if now - last_t >= 0.4:
                                self._emit_progress((done - last_b) / (now - last_t))
                                last_t, last_b = now, done
                self._downloaded = done
                self._emit_progress(0)
            os.replace(part, final_path)
            return self._verify(final_path)
        except Exception as e:  # noqa: BLE001
            self._emit_state("failed", f"下载失败：{e}")
            return "failed"

    # ---------- multi-thread chunked ----------
    def _chunk_worker(
        self, idx: int, start: int, end: int, part: Path,
        state: dict, pause_event, cancel_event,
    ) -> str:
        want = end - start + 1
        for attempt in range(1, RETRY_MAX + 1):
            if cancel_event.is_set():
                return "canceled"
            if pause_event.is_set():
                return "paused"
            have = part.stat().st_size if part.exists() else 0
            if have >= want:
                return "done"
            cur = start + have
            headers = dict(self.headers)
            headers["Range"] = f"bytes={cur}-{end}"
            try:
                with requests.get(
                    self.url, headers=headers, stream=True,
                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), allow_redirects=True,
                ) as r:
                    if r.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {r.status_code}")
                    # 服务器忽略 Range 返回 200 全文时，只截取本分片需要的字节，
                    # 否则每个分片都会写入整文件，合并后文件损坏（已实测复现）。
                    skip = cur if r.status_code == 200 else 0
                    remaining = want - have
                    with open(part, "ab") as f:
                        for chunk in r.iter_content(CHUNK_READ):
                            if cancel_event.is_set():
                                return "canceled"
                            if pause_event.is_set():
                                return "paused"
                            if not chunk or remaining <= 0:
                                continue
                            if skip:
                                if len(chunk) <= skip:
                                    skip -= len(chunk)
                                    continue
                                chunk = chunk[skip:]
                                skip = 0
                            chunk = chunk[:remaining]
                            f.write(chunk)
                            remaining -= len(chunk)
                            with self._lock:
                                self._downloaded += len(chunk)
                            self.limiter.consume(len(chunk))
                # 一轮结束，校验该片是否完整
                have = part.stat().st_size if part.exists() else 0
                if have >= want:
                    return "done"
                if attempt == RETRY_MAX:
                    return "failed"
                time.sleep(0.8 * attempt)
            except Exception as e:  # noqa: BLE001
                if attempt == RETRY_MAX:
                    self._emit_state("failed", f"分片 {idx} 下载失败：{e}")
                    return "failed"
                time.sleep(0.8 * attempt)
        return "failed"

    def _run_chunked(self, final_path: Path, total: int, pause_event, cancel_event) -> str:
        meta_path = Path(str(final_path) + ".xymeta")
        self._meta_path = meta_path

        # 恢复续传 or 新建分片
        meta = None
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                meta = None
            if meta and (meta.get("url") != self.url or meta.get("total") != total):
                meta = None
                # 元数据不匹配，清掉旧 part
                for p in Path(self.save_dir).glob(final_path.name + ".xypart*"):
                    try:
                        p.unlink()
                    except OSError:
                        pass

        n = min(self.threads, max(1, total // (256 * 1024))) if total else self.threads
        n = max(1, n)
        if meta and meta.get("chunks"):
            chunks = [tuple(c) for c in meta["chunks"]]
        else:
            size = total // n
            chunks = []
            pos = 0
            for i in range(n):
                end = total - 1 if i == n - 1 else pos + size - 1
                if pos > end:
                    break
                chunks.append((pos, end))
                pos = end + 1
            meta_path.write_text(
                json.dumps({"url": self.url, "total": total, "chunks": chunks}),
                encoding="utf-8",
            )

        # 计算已下载
        downloaded = 0
        for i, (s, e) in enumerate(chunks):
            p = Path(f"{final_path}.xypart{i}")
            if p.exists():
                downloaded += min(p.stat().st_size, e - s + 1)
        with self._lock:
            self._downloaded = downloaded
        self._total = total
        self._emit_state("downloading", f"分片下载中（{len(chunks)} 线程）")

        results: list[str] = ["init"] * len(chunks)

        def _wrap(i, s, e, p):
            results[i] = self._chunk_worker(i, s, e, p, None, pause_event, cancel_event)

        threads = []
        for i, (s, e) in enumerate(chunks):
            p = Path(f"{final_path}.xypart{i}")
            t = threading.Thread(target=_wrap, args=(i, s, e, p), daemon=True)
            t.start()
            threads.append(t)

        # 进度 / 速度监控
        last_t, last_b = time.monotonic(), self._downloaded
        while any(t.is_alive() for t in threads):
            if pause_event.is_set() or cancel_event.is_set():
                break
            time.sleep(0.4)
            with self._lock:
                cur = self._downloaded
            now = time.monotonic()
            if now - last_t >= 0.4:
                self._emit_progress((cur - last_b) / (now - last_t))
                last_t, last_b = now, cur
        for t in threads:
            t.join(timeout=10)

        if cancel_event.is_set():
            self._emit_state("canceled")
            return "canceled"
        if pause_event.is_set():
            self._emit_state("paused")
            return "paused"
        if any(r == "failed" for r in results):
            self._emit_state("failed", "部分分片下载失败")
            return "failed"
        if not all(r in ("done",) for r in results):
            self._emit_state("failed", "分片未完成")
            return "failed"

        # 合并分片
        self._emit_state("downloading", "正在合并分片…")
        try:
            tmp_path = Path(str(final_path) + ".xymerge")
            with open(tmp_path, "wb") as out:
                for i in range(len(chunks)):
                    p = Path(f"{final_path}.xypart{i}")
                    if not p.exists():
                        raise RuntimeError(f"缺少分片 {i}")
                    with open(p, "rb") as src:
                        while True:
                            buf = src.read(1024 * 1024)
                            if not buf:
                                break
                            out.write(buf)
            merged = tmp_path.stat().st_size
            if merged != total:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError(f"合并后大小不符：{merged} != {total}")
            os.replace(tmp_path, final_path)
            for i in range(len(chunks)):
                try:
                    Path(f"{final_path}.xypart{i}").unlink()
                except OSError:
                    pass
            try:
                meta_path.unlink()
            except OSError:
                pass
        except Exception as e:  # noqa: BLE001
            self._emit_state("failed", f"合并失败：{e}")
            return "failed"

        self._downloaded = total
        self._total = total
        self._emit_progress(0)
        return self._verify(final_path)

    def _verify(self, final_path: Path) -> str:
        """可选 SHA-256 校验：不符则标记失败（文件保留供排查）。"""
        if not sha256_ok(final_path, self.expected_sha256):
            self._emit_state("failed", "SHA-256 校验不通过，文件可能损坏")
            return "failed"
        self._emit_state("completed", str(final_path))
        return "completed"

    # ---------- entry ----------
    def run(self, pause_event: threading.Event, cancel_event: threading.Event) -> str:
        self._emit_state("starting", "正在探测资源…")
        pr = probe(self.url, self.headers)
        for attempt in range(2):  # 探测失败自动重试（网络抖动）
            if pr.ok or cancel_event.is_set():
                break
            time.sleep(1.0 * (attempt + 1))
            pr = probe(self.url, self.headers)
        if not pr.ok:
            self._emit_state("failed", pr.error or "探测失败")
            return "failed"
        self._total = pr.total
        final_path = self._resolve_path(self.filename or pr.filename)
        self.file_path = str(final_path)

        if cancel_event.is_set():
            return "canceled"
        if pause_event.is_set():
            self._emit_state("paused")
            return "paused"

        if pr.ranges and pr.total > 0:
            return self._run_chunked(final_path, pr.total, pause_event, cancel_event)
        return self._download_single(final_path, pause_event, cancel_event)
