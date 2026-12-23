"""命令行入口（v1.7，学 yt-dlp 的 -F/-f/-o/--write-subs/播放列表）。

用法：
  python main.py -F URL                 列出可选格式（直链/HLS 变体流）
  python main.py --list-subs URL        列出字幕轨（HLS 轨/外挂字幕）
  python main.py -f best|worst|720p|编号 URL [-o 模板] [-P 目录]
                                        [--write-subs] [--sub-langs zh,en]
  python main.py --playlist URL或文件.m3u [--playlist-items 1-5,8]
                                        [-o 模板] [-P 目录] [--flat-playlist]

只解析直链与 HLS 播放列表公开信息，不解析各视频站私有接口，
不绕 DRM/付费墙/登录限制；请只下载你有权下载的内容。
"""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from app import __version__
from app.core.media_probe import (RIGHTS_NOTICE, ProbeError,
                                  download_subtitle, fetch_playlist,
                                  parse_playlist_items, probe_media,
                                  select_format)
from app.core.archive import (DownloadArchive, numbered_filename,
                              parse_batch_file)
from app.core.checksum import compute_hash
from app.core.naming import DEFAULT_TEMPLATE, render_output_name
from app.utils import filename_from_url

CLI_FLAGS = ("-F", "--list-formats", "--list-subs", "-f", "--format",
             "--playlist", "--flat-playlist", "--write-subs", "-o",
             "--output", "-P", "--paths", "--version", "-h", "--help",
             "--batch-file", "-a", "--download-archive", "--dry-run",
             "--numbered", "--break-on-existing")


def is_cli_invocation(argv: list[str]) -> bool:
    return bool(argv) and argv[0] in CLI_FLAGS


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xunyu",
        description="迅羽命令行：媒体格式选择 / 字幕 / 播放列表（v1.7）\n"
                    + RIGHTS_NOTICE)
    p.add_argument("url", nargs="?", help="直链、.m3u8 或 m3u 播放列表链接/文件")
    p.add_argument("-F", "--list-formats", action="store_true",
                   help="列出可选格式后退出")
    p.add_argument("--list-subs", action="store_true",
                   help="列出字幕轨后退出")
    p.add_argument("-f", "--format", default="best",
                   help="选格式：best/worst/720p/height<=720/格式编号")
    p.add_argument("-o", "--output", default=DEFAULT_TEMPLATE,
                   help="输出文件名模板，如 %%(title)s.%%(ext)s")
    p.add_argument("-P", "--paths", default=".",
                   help="保存目录（默认当前目录）")
    p.add_argument("--write-subs", action="store_true",
                   help="同时下载字幕（vtt 自动转 srt）")
    p.add_argument("--sub-langs", default="",
                   help="字幕语言过滤，逗号分隔，如 zh,en（空=全部）")
    p.add_argument("--playlist", action="store_true",
                   help="把 URL/文件当 m3u 播放列表，逐条下载")
    p.add_argument("--flat-playlist", action="store_true",
                   help="只列播放列表条目，不下载")
    p.add_argument("--playlist-items", default="",
                   help="只下指定条目，如 1-5,8")
    p.add_argument("--batch-file", "-a", default="",
                   help="aria2 风格批量文件：一行一链接，缩进 out=/dir=/sha256=")
    p.add_argument("--download-archive", default="",
                   help="下载归档文件：已下过的链接跳过（学 yt-dlp）")
    p.add_argument("--break-on-existing", action="store_true",
                   help="播放列表/批量遇到已归档条目即停（学 yt-dlp）")
    p.add_argument("--numbered", action="store_true",
                   help="编号批量重命名 001-原名（学 Motrix）")
    p.add_argument("--dry-run", action="store_true",
                   help="只列计划（文件名/跳过原因），不真下载（学 aria2）")
    p.add_argument("--version", action="store_true", help="显示版本")
    return p


def _download_one(url: str, kind: str, save_dir: str, name: str) -> str:
    """用现有引擎同步下载一条，返回最终状态。"""
    if kind == "hls":
        from app.core.hls import HlsDownloader
        dl = HlsDownloader(url=url, save_dir=save_dir, filename=name)
    else:
        from app.core.downloader import HttpDownloader
        dl = HttpDownloader(url=url, save_dir=save_dir, filename=name)
    result = dl.run(threading.Event(), threading.Event())
    if result == "completed":
        print(f"完成：{dl.file_path}")
    else:
        print(f"下载未完成（{result}）：{name}", file=sys.stderr)
    return result


def _wanted_subs(subs, langs_spec: str):
    langs = [s.strip().lower() for s in (langs_spec or "").split(",")
             if s.strip()]
    if not langs:
        return list(subs)
    return [s for s in subs
            if (s.language or "").lower() in langs
            or any((s.language or "").lower().startswith(x + "-")
                   for x in langs)]


def _run_batch(args, archive) -> int:
    """批量文件模式（aria2 -i）：逐条下载，归档跳过/编号/试运行/sha256 校验。"""
    entries, skipped = parse_batch_file(args.batch_file)
    print(f"批量文件：{len(entries)} 条"
          + (f"，跳过不合法 {skipped} 条" if skipped else ""))
    ok = done = 0
    for i, e in enumerate(entries, 1):
        name = e["out"] or filename_from_url(e["url"]) or f"download-{i}"
        if args.numbered:
            name = numbered_filename(name, i, len(entries))
        save_dir = e["dir"] or args.paths
        mirror = f"（含 {e['mirrors']} 个镜像，只下第一个）" if e["mirrors"] else ""
        if archive is not None and archive.contains(e["url"]):
            print(f"  {i}. 已在归档，跳过：{name}")
            if args.break_on_existing:
                print("  遇到已归档条目，按 --break-on-existing 停止")
                break
            continue
        if args.dry_run:
            print(f"  {i}. [试运行] {e['url']} -> {save_dir}/{name}{mirror}")
            continue
        kind = "hls" if e["url"].lower().split("?")[0].endswith(".m3u8") else "http"
        result = _download_one(e["url"], kind, save_dir, name)
        done += 1
        if result != "completed":
            continue
        if e["sha256"]:
            dest = Path(save_dir) / name
            actual = compute_hash(dest, "sha256") if dest.is_file() else ""
            if actual != e["sha256"]:
                print(f"  SHA-256 校验不符：{name}（期望 {e['sha256'][:12]}…"
                      f"实际 {actual[:12]}…），不记入归档", file=sys.stderr)
                continue
            print(f"  SHA-256 校验通过：{name}")
        ok += 1
        if archive is not None:
            archive.add(e["url"])
    if args.dry_run:
        print("试运行结束，未下载任何文件")
        return 0
    print(f"批量下载完成 {ok}/{done} 条（共 {len(entries)} 条）")
    return 0 if ok == done else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.version:
        print(f"迅羽 xunyu {__version__}")
        return 0
    if not args.url and not args.batch_file:
        _parser().print_help()
        return 2
    print(RIGHTS_NOTICE)
    archive = (DownloadArchive(args.download_archive)
               if args.download_archive else None)
    try:
        if args.batch_file:
            return _run_batch(args, archive)
        if args.playlist or args.flat_playlist:
            pl = fetch_playlist(args.url)
            if pl.is_hls:
                print(pl.note, file=sys.stderr)
                return 1
            print(f"播放列表：{len(pl.entries)} 条"
                  + (f"，跳过重复 {pl.duplicates} 条" if pl.duplicates else "")
                  + (f"（{pl.note}）" if pl.note else ""))
            for e in pl.entries:
                print(f"  {e.index}. {e.title}  {e.url}")
            if args.flat_playlist:
                return 0
            picked = parse_playlist_items(args.playlist_items,
                                          len(pl.entries))
            ok = done = 0
            for seq, i in enumerate(picked, 1):
                e = pl.entries[i]
                ext = Path(filename_from_url(e.url)).suffix.lstrip(".")
                kind = "hls" if e.url.lower().split("?")[0].endswith(
                    ".m3u8") else "http"
                if kind == "hls" and not ext:
                    ext = "ts"
                name = render_output_name(args.output, {
                    "title": e.title, "ext": "ts" if kind == "hls" else ext,
                    "playlist_index": e.index,
                    "playlist_title": pl.title})
                if args.numbered:
                    name = numbered_filename(name, seq, len(picked))
                if archive is not None and archive.contains(e.url):
                    print(f"  已在归档，跳过：{name}")
                    if args.break_on_existing:
                        print("  遇到已归档条目，按 --break-on-existing 停止")
                        break
                    continue
                if args.dry_run:
                    print(f"  [试运行] {e.url} -> {args.paths}/{name}")
                    continue
                done += 1
                if _download_one(e.url, kind, args.paths, name) == "completed":
                    ok += 1
                    if archive is not None:
                        archive.add(e.url)
            if args.dry_run:
                print("试运行结束，未下载任何文件")
                return 0
            print(f"播放列表下载完成 {ok}/{done} 条（选中 {len(picked)} 条）")
            return 0 if ok == done else 1

        if archive is not None and archive.contains(args.url) and not args.list_formats:
            print("已在下载归档中，跳过（删掉归档里对应一行即可重下）")
            return 0
        res = probe_media(args.url)
        print(f"{res.title} · {res.note}")
        if args.list_formats or args.list_subs:
            if args.list_formats:
                for f in res.formats:
                    print(f"  {f.label}")
            if args.list_subs:
                if res.subtitles:
                    for s in res.subtitles:
                        print(f"  {s.label}")
                else:
                    print("  （没有发现字幕轨）")
            return 0
        if res.encrypted_method:
            print(f"加密流（{res.encrypted_method}），迅羽不解密，已拒绝下载",
                  file=sys.stderr)
            return 1
        fmt = select_format(res.formats, args.format)
        print(f"选定格式：{fmt.label}")
        name = render_output_name(args.output, {
            "title": res.title, "ext": fmt.ext or "ts",
            "resolution": fmt.resolution, "height": fmt.height,
            "width": fmt.width, "format_id": fmt.format_id})
        if args.dry_run:
            print(f"[试运行] {fmt.url} -> {args.paths}/{name}（未下载）")
            return 0
        result = _download_one(fmt.url, fmt.kind, args.paths, name)
        if result != "completed":
            return 1
        if archive is not None:
            archive.add(args.url)
        if args.write_subs:
            subs = _wanted_subs(res.subtitles, args.sub_langs)
            if not subs:
                print("没有可下载的字幕轨")
            for s in subs:
                dest = download_subtitle(s, args.paths, Path(name).stem)
                print(f"字幕：{dest}")
        return 0
    except ProbeError as e:
        print(f"解析失败：{e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
