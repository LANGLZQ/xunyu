"""v1.7 测试：媒体格式选择 / 字幕 / 播放列表 / 文件名模板 / CLI。

本地假 HTTP 服务真跑：HLS master 变体列举与选定下载、字幕轨与
外挂字幕下载转换、直链信息、m3u 解析入队、模板防穿越。
"""
import io
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import main as cli_main
from app.core.hls import HlsDownloader, parse_media_tracks
from app.core.media_probe import (SubtitleTrack, download_subtitle,
                                  fetch_playlist, parse_m3u_playlist,
                                  parse_playlist_items, probe_media,
                                  select_format, vtt_to_srt)
from app.core.naming import render_output_name, sanitize_output_name

VTT = ("WEBVTT\n\nNOTE 这是注释\n跨行\n\n1\n"
       "00:00:01.000 --> 00:00:03.500 align:start\n你好 <b>世界</b>\n\n"
       "cue-2\n00:00:04.000 --> 00:00:06.000\n第二行\n")
SRT = "1\n00:00:01,000 --> 00:00:03,500\n你好 世界\n\n2\n00:00:04,000 --> 00:00:06,000\n第二行\n"


def _media_playlist(seg_prefix: str) -> bytes:
    return ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
            f"#EXTINF:4.0,\n{seg_prefix}0.ts\n"
            f"#EXTINF:4.0,\n{seg_prefix}1.ts\n#EXT-X-ENDLIST\n").encode()


MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="中文",LANGUAGE="zh",DEFAULT=YES,URI="subs/zh.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="subs/en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="原声",LANGUAGE="zh",URI="aud.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS="avc1.4d401f,mp4a.40.2",SUBTITLES="subs"
360/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2",FRAME-RATE=30.000,SUBTITLES="subs"
1080/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2",SUBTITLES="subs"
720/index.m3u8
"""

ROUTES = {
    "/master.m3u8": (MASTER.encode(), "application/vnd.apple.mpegurl"),
    "/1080/index.m3u8": (_media_playlist("hi"), "application/vnd.apple.mpegurl"),
    "/720/index.m3u8": (_media_playlist("mid"), "application/vnd.apple.mpegurl"),
    "/360/index.m3u8": (_media_playlist("lo"), "application/vnd.apple.mpegurl"),
    "/1080/hi0.ts": (b"HI-SEG0-" * 100, "video/mp2t"),
    "/1080/hi1.ts": (b"HI-SEG1-" * 100, "video/mp2t"),
    "/720/mid0.ts": (b"MID-SEG0-" * 100, "video/mp2t"),
    "/720/mid1.ts": (b"MID-SEG1-" * 100, "video/mp2t"),
    "/360/lo0.ts": (b"LO-SEG0-" * 100, "video/mp2t"),
    "/360/lo1.ts": (b"LO-SEG1-" * 100, "video/mp2t"),
    "/subs/zh.m3u8": (("#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
                       "#EXTINF:6.0,\nzh0.vtt\n#EXT-X-ENDLIST\n").encode(),
                      "application/vnd.apple.mpegurl"),
    "/subs/zh0.vtt": (VTT.encode(), "text/vtt"),
    "/subs/en.m3u8": (("#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
                       "#EXTINF:6.0,\nen0.vtt\n#EXT-X-ENDLIST\n").encode(),
                      "application/vnd.apple.mpegurl"),
    "/subs/en0.vtt": (b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n",
                      "text/vtt"),
    "/movie.mp4": (b"\x00\x00\x00\x18ftypmp42" + b"M" * 5000, "video/mp4"),
    "/movie.srt": (SRT.encode(), "application/x-subrip"),
    "/movie.en.vtt": (VTT.encode(), "text/vtt"),
    "/enc.m3u8": (("#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k.key\"\n"
                   "#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n").encode(),
                  "application/vnd.apple.mpegurl"),
    "/list.m3u": (("#EXTM3U\n#PLAYLIST:我的列表\n"
                   "#EXTINF:-1 tvg-name=\"A\",第一集\n/movie.mp4\n"
                   "#EXTINF:-1,第二集\n/master.m3u8\n"
                   "#EXTINF:-1,重复\n/movie.mp4\n").encode(),
                  "audio/x-mpegurl"),
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静默
        pass

    def _serve(self, head_only=False):
        route = ROUTES.get(self.path.split("?")[0])
        if route is None:
            self.send_response(404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            if not head_only:
                self.wfile.write(b"<html>not found</html>")
            return
        body, ctype = route
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self):
        self._serve()

    def do_HEAD(self):
        self._serve(head_only=True)


class _ServerMixin:
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()


class TemplateTest(unittest.TestCase):
    def test_render_and_pad(self):
        self.assertEqual(
            render_output_name("%(playlist_index)03d - %(title)s.%(ext)s",
                               {"title": "第一集", "ext": "mp4",
                                "playlist_index": 3}),
            "003 - 第一集.mp4")
        self.assertEqual(
            render_output_name("%(title)s [%(resolution)s].%(ext)s",
                               {"title": "片", "ext": "ts",
                                "resolution": "1920x1080"}),
            "片 [1920x1080].ts")
        # 未知占位符清空、%% 字面量、缺扩展名补齐
        self.assertEqual(
            render_output_name("%(title)s%(nope)s%%", {"title": "a"},
                               default_ext="mp4"), "a%.mp4")

    def test_traversal_cleaning(self):
        for evil in ("../../etc/passwd", "..\\..\\win.ini",
                     "/abs/path/x.mp4", "C:\\Windows\\x.mp4",
                     "%(title)s/%(ext)s"):
            name = render_output_name(
                evil if "%(" not in evil else evil,
                {"title": "../../etc", "ext": "mp4"})
            self.assertNotIn("/", name)
            self.assertNotIn("\\", name)
            self.assertNotIn("..", name)
            self.assertFalse(name.startswith("."))
        self.assertTrue(sanitize_output_name("CON.mp4").startswith("_"))
        self.assertEqual(
            render_output_name("%(title)s.%(ext)s",
                               {"title": "a/b:c*d", "ext": "mp4"}),
            "a_b_c_d.mp4")


class SubtitleConvertTest(unittest.TestCase):
    def test_vtt_to_srt(self):
        self.assertEqual(vtt_to_srt(VTT).strip(), SRT.strip())


class ProbeTest(_ServerMixin, unittest.TestCase):
    def test_hls_formats_and_subtitles(self):
        res = probe_media(f"{self.base}/master.m3u8")
        self.assertEqual(res.kind, "hls")
        self.assertEqual(len(res.formats), 3)
        best = res.best_format
        self.assertEqual((best.resolution, best.bandwidth),
                         ("1920x1080", 5000000))
        self.assertIn("avc1.640028", best.codecs)
        self.assertEqual(best.frame_rate, 30.0)
        self.assertEqual(select_format(res.formats, "720p").height, 720)
        self.assertEqual(select_format(res.formats, "worst").height, 360)
        self.assertEqual(select_format(res.formats, "height<=400").height,
                         360)
        with self.assertRaises(Exception):
            select_format(res.formats, "99")
        self.assertEqual([s.language for s in res.subtitles], ["zh", "en"])
        self.assertTrue(res.subtitles[0].is_default)

    def test_media_tracks_parse(self):
        tracks = parse_media_tracks(MASTER, "http://e.com/v/master.m3u8")
        self.assertEqual([t.type for t in tracks],
                         ["SUBTITLES", "SUBTITLES", "AUDIO"])
        self.assertEqual(tracks[0].uri, "http://e.com/v/subs/zh.m3u8")

    def test_direct_info_and_sidecars(self):
        res = probe_media(f"{self.base}/movie.mp4")
        self.assertEqual(res.kind, "direct")
        fmt = res.formats[0]
        self.assertEqual((fmt.ext, fmt.content_type), ("mp4", "video/mp4"))
        self.assertGreater(fmt.size, 5000)
        langs = {(s.ext, s.language) for s in res.subtitles}
        self.assertIn(("srt", ""), langs)
        self.assertIn(("vtt", "en"), langs)

    def test_selected_variant_download(self):
        res = probe_media(f"{self.base}/master.m3u8")
        fmt720 = select_format(res.formats, "720p")
        with tempfile.TemporaryDirectory() as d:
            dl = HlsDownloader(url=f"{self.base}/master.m3u8", save_dir=d,
                               filename="选定720.ts",
                               variant_uri=fmt720.url)
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "completed")
            data = Path(dl.file_path).read_bytes()
            self.assertIn(b"MID-SEG0", data)
            self.assertNotIn(b"HI-SEG", data)

    def test_subtitle_download_convert(self):
        res = probe_media(f"{self.base}/master.m3u8")
        zh = res.subtitles[0]
        with tempfile.TemporaryDirectory() as d:
            dest = download_subtitle(zh, d, "master")
            self.assertEqual(dest.name, "master.zh.srt")
            self.assertEqual(dest.read_text(encoding="utf-8").strip(),
                             SRT.strip())
            # 外挂 vtt 同样转 srt
            side = SubtitleTrack(url=f"{self.base}/movie.en.vtt",
                                 language="en", ext="vtt", source="sidecar")
            dest2 = download_subtitle(side, d, "movie")
            self.assertEqual(dest2.name, "movie.en.srt")
            self.assertIn("你好 世界", dest2.read_text(encoding="utf-8"))


class PlaylistTest(_ServerMixin, unittest.TestCase):
    def test_parse_m3u_dedupe_and_hls_distinguish(self):
        text = ("#EXTM3U\n#EXTINF:-1,甲\nhttps://e.com/a.mp4\n"
                "#EXTINF:120,乙\nhttps://e.com/b.mp4\n"
                "https://e.com/a.mp4\n# 注释\n相对/跳过.mp4\n")
        r = parse_m3u_playlist(text)
        self.assertEqual([e.title for e in r.entries], ["甲", "乙"])
        self.assertEqual(r.duplicates, 1)
        self.assertEqual(r.entries[1].duration, 120)
        capped = parse_m3u_playlist(
            "\n".join(f"https://e.com/{i}.mp4" for i in range(10)), cap=3)
        self.assertEqual((len(capped.entries), capped.truncated), (3, True))
        hls = parse_m3u_playlist(
            "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg0.ts\n")
        self.assertTrue(hls.is_hls)
        self.assertEqual(parse_playlist_items("1-2,4", 5), [0, 1, 3])
        self.assertEqual(parse_playlist_items("", 3), [0, 1, 2])

    def test_fetch_playlist_url_and_file(self):
        r = fetch_playlist(f"{self.base}/list.m3u")
        self.assertEqual(r.title, "我的列表")
        self.assertEqual([e.title for e in r.entries], ["第一集", "第二集"])
        self.assertEqual(r.duplicates, 1)
        self.assertTrue(r.entries[0].url.endswith("/movie.mp4"))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.m3u"
            p.write_text("#EXTM3U\n#EXTINF:-1,本地条目\n"
                         "https://e.com/c.mp4\n", encoding="utf-8")
            r2 = fetch_playlist(str(p))
            self.assertEqual(len(r2.entries), 1)

    def test_manager_enqueue(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6，跳过 manager 入队测试")
        from app.core.db import Database
        from app.core.library import Library
        from app.core.manager import DownloadManager
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            db.set_setting("download_dir", d)
            h = datetime.now().hour
            db.set_setting("download_window",
                           f"{(h + 2) % 24:02d}:00-{(h + 3) % 24:02d}:00")
            mgr = DownloadManager(db, Library(db))
            pl = fetch_playlist(f"{self.base}/list.m3u")
            r = mgr.add_playlist_entries(
                pl.entries,
                template="%(playlist_index)02d-%(title)s.%(ext)s",
                playlist_title=pl.title)
            self.assertEqual(r["added"], 2)
            names = sorted(t["name"] for t in db.list_tasks())
            self.assertEqual(names, ["01-第一集.mp4", "02-第二集.ts"])
            r2 = mgr.add_playlist_entries(pl.entries)
            self.assertEqual((r2["added"], r2["duplicates"]), (0, 2))
            db.close()


class CliTest(_ServerMixin, unittest.TestCase):
    def test_list_formats_and_subs(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli_main(["-F", f"{self.base}/master.m3u8"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("1920x1080", text)
        self.assertIn("最高码率", text)
        self.assertIn("有权下载", text)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli_main(["--list-subs", f"{self.base}/master.m3u8"])
        self.assertEqual(rc, 0)
        self.assertIn("中文", out.getvalue())

    def test_cli_download_selected_with_subs(self):
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["-f", "720p", "-P", d,
                               "-o", "%(title)s-%(resolution)s.%(ext)s",
                               "--write-subs", "--sub-langs", "zh",
                               f"{self.base}/master.m3u8"])
            self.assertEqual(rc, 0, out.getvalue())
            files = sorted(p.name for p in Path(d).iterdir())
            self.assertIn("master-1280x720.ts", files)
            self.assertIn("master-1280x720.zh.srt", files)
            data = (Path(d) / "master-1280x720.ts").read_bytes()
            self.assertIn(b"MID-SEG", data)

    def test_encrypted_probe_marked_and_cli_refuses(self):
        res = probe_media(f"{self.base}/enc.m3u8")
        self.assertEqual(res.encrypted_method, "AES-128")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(
                cli_main(["-f", "best", "-P", d, f"{self.base}/enc.m3u8"]), 1)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_cli_playlist_download_items(self):
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--playlist", "--playlist-items", "1",
                               "-P", d,
                               "-o", "%(playlist_index)02d-%(title)s.%(ext)s",
                               f"{self.base}/list.m3u"])
            self.assertEqual(rc, 0, out.getvalue())
            self.assertTrue((Path(d) / "01-第一集.mp4").exists())

    def test_cli_flat_playlist(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli_main(["--flat-playlist", f"{self.base}/list.m3u"])
        self.assertEqual(rc, 0)
        self.assertIn("第一集", out.getvalue())


if __name__ == "__main__":
    unittest.main()
