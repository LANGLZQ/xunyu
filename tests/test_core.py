import hashlib, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.downloader import HttpDownloader
from app.core.db import Database
from app.core.link_parser import detect_kind, parse_link
from app.utils import sanitize_filename, human_size

DATA = os.urandom(2_000_000)
class RangeIgnoringHandler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.headers.get("Range") == "bytes=0-0":
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-0/{len(DATA)}")
            self.send_header("Content-Length", "1"); self.end_headers()
            self.wfile.write(DATA[:1])
        else:  # ignore Range, return full body
            self.send_response(200)
            self.send_header("Content-Length", str(len(DATA))); self.end_headers()
            self.wfile.write(DATA)

class CoreTest(unittest.TestCase):
    def test_range_ignored_not_corrupt(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeIgnoringHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as d:
            dl = HttpDownloader(f"http://127.0.0.1:{srv.server_port}/f.bin", d, threads=4)
            self.assertEqual(dl.run(threading.Event(), threading.Event()), "completed")
            got = Path(d, "f.bin").read_bytes()
            self.assertEqual(hashlib.md5(got).hexdigest(), hashlib.md5(DATA).hexdigest())
        srv.shutdown()
    def test_detect_kind(self):
        self.assertEqual(detect_kind("magnet:?xt=urn:btih:abc"), "magnet")
        self.assertEqual(detect_kind("https://pan.quark.cn/s/abc123"), "quark")
        self.assertEqual(detect_kind("https://example.com/a.zip"), "direct")
        self.assertFalse(parse_link("hello").ok)
    def test_db_whitelist_and_search(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            tid = db.add_task("https://example.com/a.zip", name="a.zip")
            db.update_task(tid, status="paused", evil_column="x")
            self.assertEqual(db.get_task(tid)["status"], "paused")
            db.add_resource("/tmp/100%_a.zip", "100%_a.zip", ".zip", "压缩包", 10)
            self.assertEqual(len(db.list_resources(keyword="100%")), 1)
            db.close()
    def test_utils(self):
        self.assertEqual(sanitize_filename('a/b:c*.txt'), "a_b_c_.txt")
        self.assertEqual(human_size(1536), "1.5 KB")

class V12Test(unittest.TestCase):
    def test_scheduler_windows(self):
        from datetime import datetime
        from app.core import scheduler
        night = datetime(2026, 12, 21, 23, 30)
        noon = datetime(2026, 12, 21, 12, 0)
        self.assertTrue(scheduler.in_window("23:00-07:00", night))   # 跨夜
        self.assertFalse(scheduler.in_window("23:00-07:00", noon))
        self.assertTrue(scheduler.in_window("", noon))               # 全天
        self.assertEqual(
            scheduler.effective_speed_limit(0, "09:00-18:00", 512, noon), 512)
        self.assertEqual(
            scheduler.effective_speed_limit(0, "09:00-18:00", 512, night), 0)
        self.assertFalse(scheduler.downloads_allowed("23:00-07:00", noon))
        calls = []
        self.assertTrue(scheduler.run_shutdown(
            "shutdown", runner=lambda c, check=False: calls.append(c)))
        self.assertFalse(scheduler.run_shutdown("none"))

    def test_local_api(self):
        import json as _json
        import urllib.request
        from app.core.local_api import LocalApi
        added = []
        api = LocalApi(add_task=lambda u, n: added.append((u, n)) or 7,
                       list_tasks=lambda: [{"id": 1, "name": "a", "status": "queued",
                                            "downloaded": 0, "total_size": 0}],
                       port=0, token="sekret")
        api.start()
        try:
            req = urllib.request.Request(
                api.url + "/api/add",
                data=_json.dumps({"url": "https://e.com/a.zip", "name": "a.zip"}).encode(),
                headers={"Content-Type": "application/json",
                         "X-XunYu-Token": "sekret"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(_json.load(r)["task_id"], 7)
            self.assertEqual(added, [("https://e.com/a.zip", "a.zip")])
            bad = urllib.request.Request(api.url + "/api/health")
            try:
                urllib.request.urlopen(bad, timeout=5)
                self.fail("无 token 应 401")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 401)
        finally:
            api.stop()

    def test_ed2k_and_share_info(self):
        from app.core.link_parser import extract_share_info, parse_link
        link = ("ed2k://|file|Movie%202026.mkv|123456789|"
                "0123456789abcdef0123456789abcdef|/")
        self.assertEqual(detect_kind(link), "ed2k")
        res = parse_link(link)
        self.assertEqual(res.files[0].size, 123456789)
        self.assertTrue(res.ok)  # v1.4 起 ed2k 可建任务下载
        info = extract_share_info(
            "链接 https://pan.baidu.com/s/1abcDEF 提取码：x9y8")
        self.assertEqual(info, {"kind": "baidu", "share_id": "1abcDEF",
                                "passcode": "x9y8"})

    def test_priority_and_library_batch(self):
        from app.core.library import Library
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            low = db.add_task("https://e.com/low", priority=0)
            high = db.add_task("https://e.com/high", priority=9)
            queued = db.list_tasks(status="queued")
            self.assertEqual(queued[0]["id"], high)  # 高优先级先调度
            lib = Library(db)
            f1 = Path(d, "a.mp4"); f1.write_bytes(b"x")
            f2 = Path(d, "b.mp4"); f2.write_bytes(b"y")
            r1, r2 = lib.import_file(f1), lib.import_file(f2)
            self.assertEqual(lib.batch_set_tags([r1, r2], "电影, 2026"), 2)
            self.assertEqual(lib.batch_delete([r1, r2, 99999]), 2)
            db.close()

    def test_sha256_verify(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeIgnoringHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                good = hashlib.sha256(DATA).hexdigest()
                dl = HttpDownloader(f"http://127.0.0.1:{srv.server_port}/f.bin",
                                    d, threads=2, expected_sha256=good)
                self.assertEqual(
                    dl.run(threading.Event(), threading.Event()), "completed")
            with tempfile.TemporaryDirectory() as d:
                dl = HttpDownloader(f"http://127.0.0.1:{srv.server_port}/f.bin",
                                    d, threads=2, expected_sha256="0" * 64)
                self.assertEqual(
                    dl.run(threading.Event(), threading.Event()), "failed")
        finally:
            srv.shutdown()

# ---------------- v1.3：HLS / FTP（学 Gopeed 2.0） ----------------

HLS_SEGMENTS = {
    "/hi/a.ts": b"AAAA" * 100,
    "/shared/b.ts": b"BBBB" * 100,
    "/c.ts": b"CCCC" * 100,
    "/hi/d.ts": b"DDDD" * 100,
    "/lo/x.ts": b"XXXX" * 100,
    "/live/s1.ts": b"LIVE1" * 50,
    "/live/s2.ts": b"LIVE2" * 50,
}

class HlsHandler(BaseHTTPRequestHandler):
    flaky_hits = 0
    def log_message(self, *a): pass
    def _send(self, body, ctype="application/vnd.apple.mpegurl"):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/master.m3u8":
            self._send(
                "#EXTM3U\n"
                '#EXT-X-STREAM-INF:BANDWIDTH=400000,CODECS="avc1.4d401f,mp4a.40.2",RESOLUTION=640x360\n'
                "lo/index.m3u8\n"
                '#EXT-X-STREAM-INF:BANDWIDTH=2500000,CODECS="avc1.640028,mp4a.40.2",RESOLUTION=1920x1080\n'
                "hi/index.m3u8\n")
        elif path == "/hi/index.m3u8":
            self._send(
                "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
                "#EXTINF:4.0,\na.ts\n"
                "#EXTINF:4.0,\n../shared/b.ts\n"
                "#EXTINF:4.0,\n/c.ts\n"
                "#EXTINF:4.0,\nd.ts?token=abc\n"
                "#EXT-X-ENDLIST\n")
        elif path == "/lo/index.m3u8":
            self._send("#EXTM3U\n#EXTINF:4.0,\nx.ts\n#EXT-X-ENDLIST\n")
        elif path == "/enc.m3u8":
            self._send(
                "#EXTM3U\n"
                '#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
                "#EXTINF:4.0,\na.ts\n#EXT-X-ENDLIST\n")
        elif path == "/live.m3u8":
            self._send(
                "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
                "#EXTINF:4.0,\nlive/s1.ts\n"
                "#EXTINF:4.0,\nlive/s2.ts\n")  # 无 ENDLIST = 直播
        elif path in HLS_SEGMENTS:
            if path == "/hi/d.ts":
                HlsHandler.flaky_hits += 1
                if HlsHandler.flaky_hits == 1:
                    self.send_response(500); self.end_headers(); return
            self._send(HLS_SEGMENTS[path], "video/mp2t")
        else:
            self.send_response(404); self.end_headers()


class V13HlsTest(unittest.TestCase):
    def setUp(self):
        HlsHandler.flaky_hits = 0
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), HlsHandler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()

    def test_master_picks_highest_and_merges_in_order(self):
        from app.core.hls import HlsDownloader
        with tempfile.TemporaryDirectory() as d:
            dl = HlsDownloader(f"{self.base}/master.m3u8", d, threads=4)
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "completed")
            out = Path(d, "master.ts")
            self.assertTrue(out.exists())
            expected = (HLS_SEGMENTS["/hi/a.ts"] + HLS_SEGMENTS["/shared/b.ts"]
                        + HLS_SEGMENTS["/c.ts"] + HLS_SEGMENTS["/hi/d.ts"])
            self.assertEqual(out.read_bytes(), expected)  # 最高码率、相对URL、顺序
            self.assertGreaterEqual(HlsHandler.flaky_hits, 2)  # 分片重试生效
            self.assertFalse(Path(str(out) + ".xyhls").exists())  # 临时分片已清

    def test_encrypted_hls_fails_clearly(self):
        from app.core.hls import HlsDownloader
        states = []
        with tempfile.TemporaryDirectory() as d:
            dl = HlsDownloader(f"{self.base}/enc.m3u8", d,
                               state_cb=lambda s, m: states.append((s, m)))
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "failed")
            self.assertTrue(any("加密" in m and "AES-128" in m
                                for _s, m in states))
            self.assertEqual(list(Path(d).glob("*.ts")), [])  # 不假装下出文件

    def test_live_hls_snapshot(self):
        from app.core.hls import HlsDownloader
        states = []
        with tempfile.TemporaryDirectory() as d:
            dl = HlsDownloader(f"{self.base}/live.m3u8", d,
                               state_cb=lambda s, m: states.append((s, m)))
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "completed")
            self.assertEqual(
                Path(d, "live.ts").read_bytes(),
                HLS_SEGMENTS["/live/s1.ts"] + HLS_SEGMENTS["/live/s2.ts"])
            self.assertTrue(any("直播" in m and "快照" in m
                                for _s, m in states))

    def test_playlist_parsing_units(self):
        from app.core.hls import (parse_master_playlist, parse_media_playlist,
                                  pick_best_variant)
        vs = parse_master_playlist(
            '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100,CODECS="a,b"\nlo.m3u8\n'
            '#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=900\nhi.m3u8\n',
            "http://e.com/v/master.m3u8")
        self.assertEqual(pick_best_variant(vs).uri, "http://e.com/v/hi.m3u8")
        pl = parse_media_playlist(
            '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n'
            '#EXTINF:2,\n#EXT-X-BYTERANGE:100@0\nseg.m4s\n'
            '#EXTINF:2,\n#EXT-X-BYTERANGE:50\nseg.m4s\n#EXT-X-ENDLIST\n',
            "http://e.com/v/index.m3u8")
        self.assertFalse(pl.is_live)
        self.assertEqual(pl.init_uri, "http://e.com/v/init.mp4")
        self.assertEqual([s.byte_range for s in pl.segments],
                         [(0, 100), (100, 50)])
        none_key = parse_media_playlist(
            "#EXTM3U\n#EXT-X-KEY:METHOD=NONE\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n",
            "http://e.com/")
        self.assertEqual(none_key.encrypted_method, "")


class FakeFtp:
    """假 FTP 对象：记录登录/续传偏移，按 rest 偏移供数据。"""
    def __init__(self, data, rest_ok=True, login_error=None):
        self.data = data
        self.rest_ok = rest_ok
        self.login_error = login_error
        self.login_args = None
        self.cwd_args = []
        self.rest_seen = []
    def connect(self, host, port, timeout=None):
        self.host, self.port = host, port
        return "220 fake"
    def login(self, user="", passwd=""):
        self.login_args = (user, passwd)
        if self.login_error:
            raise self.login_error
        return "230 ok"
    def set_pasv(self, val): pass
    def voidcmd(self, cmd): return "200 ok"
    def cwd(self, path): self.cwd_args.append(path); return "250 ok"
    def size(self, name): return len(self.data)
    def retrbinary(self, cmd, callback, blocksize=8192, rest=None):
        self.rest_seen.append(rest)
        if rest and not self.rest_ok:
            import ftplib as _f
            raise _f.error_perm("504 REST not supported")
        body = self.data[rest or 0:]
        for i in range(0, len(body), 1000):
            callback(body[i:i + 1000])
        return "226 done"
    def quit(self): pass
    def close(self): pass


class V13FtpTest(unittest.TestCase):
    def test_parse_ftp_url(self):
        from app.core.ftp_downloader import parse_ftp_url
        t, err = parse_ftp_url("ftp://ftp.example.com/pub/file.zip")
        self.assertEqual(err, "")
        self.assertEqual((t.host, t.port, t.username, t.remote_dir, t.filename),
                         ("ftp.example.com", 21, "anonymous", "/pub", "file.zip"))
        t, err = parse_ftp_url(
            "ftp://user%40corp:p%40ss@host.example:2121/a%20b/%E6%96%87%E4%BB%B6.iso")
        self.assertEqual(err, "")
        self.assertEqual((t.username, t.password, t.port, t.filename),
                         ("user@corp", "p@ss", 2121, "文件.iso"))
        for bad in ("ftp://host.example/dir/", "ftp:///file.zip",
                    "http://host.example/file.zip"):
            t, err = parse_ftp_url(bad)
            self.assertIsNone(t); self.assertTrue(err)

    def test_ftp_download_and_resume(self):
        from app.core.ftp_downloader import FtpDownloader
        data = os.urandom(5000)
        fake = FakeFtp(data)
        with tempfile.TemporaryDirectory() as d:
            final = Path(d, "file.zip")
            Path(str(final) + ".xypart").write_bytes(data[:2000])  # 已下 2000
            dl = FtpDownloader(
                "ftp://alice:secret@ftp.example.com/pub/file.zip", d,
                file_path=str(final), ftp_factory=lambda target: fake)
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "completed")
            self.assertEqual(final.read_bytes(), data)
            self.assertEqual(fake.login_args, ("alice", "secret"))
            self.assertEqual(fake.cwd_args, ["/pub"])
            self.assertEqual(fake.rest_seen, [2000])  # 真用了 REST 续传

    def test_ftp_rest_unsupported_restarts_cleanly(self):
        from app.core.ftp_downloader import FtpDownloader
        data = os.urandom(3000)
        fake = FakeFtp(data, rest_ok=False)
        with tempfile.TemporaryDirectory() as d:
            final = Path(d, "file.zip")
            Path(str(final) + ".xypart").write_bytes(b"GARBAGE" * 100)
            dl = FtpDownloader("ftp://ftp.example.com/file.zip", d,
                               file_path=str(final),
                               ftp_factory=lambda target: fake)
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "completed")
            self.assertEqual(final.read_bytes(), data)  # 从头下，不拼垃圾
            self.assertEqual(fake.rest_seen, [700, None])
            self.assertEqual(fake.login_args[0], "anonymous")

    def test_ftp_login_failure_no_password_leak(self):
        import ftplib as _f
        from app.core.ftp_downloader import FtpDownloader
        fake = FakeFtp(b"x", login_error=_f.error_perm("530 Login incorrect"))
        states = []
        with tempfile.TemporaryDirectory() as d:
            dl = FtpDownloader(
                "ftp://alice:topsecret@ftp.example.com/file.zip", d,
                state_cb=lambda s, m: states.append((s, m)),
                ftp_factory=lambda target: fake)
            self.assertEqual(
                dl.run(threading.Event(), threading.Event()), "failed")
            joined = " ".join(m for _s, m in states)
            self.assertIn("登录失败", joined)
            self.assertNotIn("topsecret", joined)

    def test_detect_and_parse_hls_ftp(self):
        from app.core.link_parser import suggested_name, task_kind_for_url
        self.assertEqual(detect_kind("https://e.com/v.m3u8?token=1"), "hls")
        self.assertEqual(detect_kind("https://e.com/V.M3U8"), "hls")
        self.assertEqual(detect_kind("ftp://h/f.zip"), "ftp")
        self.assertEqual(detect_kind("ftps://h/f.zip"), "ftp")
        self.assertEqual(task_kind_for_url("https://e.com/v.m3u8"), "hls")
        self.assertEqual(task_kind_for_url("ftp://h/f.zip"), "ftp")
        self.assertEqual(task_kind_for_url("magnet:?xt=urn:btih:x"), "bt")
        self.assertEqual(suggested_name("https://e.com/movie.m3u8"), "movie.ts")
        res = parse_link("https://e.com/movie.m3u8")
        self.assertTrue(res.ok); self.assertEqual(res.files[0].name, "movie.ts")
        res = parse_link("ftp://alice:secret@h.example/pub/a.zip")
        self.assertTrue(res.ok); self.assertEqual(res.files[0].name, "a.zip")
        self.assertNotIn("secret", str(res.extra))
        self.assertFalse(parse_link("ftp://h.example/pub/").ok)


class V13ManagerTest(unittest.TestCase):
    def test_manager_runs_hls_task(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6，跳过 manager 集成测试")
        import time as _time
        from app.core.library import Library
        from app.core.manager import DownloadManager
        srv = ThreadingHTTPServer(("127.0.0.1", 0), HlsHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                db = Database(str(Path(d) / "t.db"))
                db.set_setting("download_dir", d)
                db.set_setting("auto_library", "0")
                mgr = DownloadManager(db, Library(db))
                # 粘贴链接建任务：不给 kind/name，manager 应自动识别为 hls
                tid = mgr.add_task(
                    url=f"http://127.0.0.1:{srv.server_port}/live.m3u8")
                self.assertEqual(db.get_task(tid)["kind"], "hls")
                deadline = _time.time() + 15
                while _time.time() < deadline:
                    if db.get_task(tid)["status"] in ("completed", "failed"):
                        break
                    _time.sleep(0.1)
                task = db.get_task(tid)
                self.assertEqual(task["status"], "completed", task["error"])
                self.assertTrue(Path(task["file_path"]).exists())
                self.assertEqual(task["total_size"],
                                 Path(task["file_path"]).stat().st_size)
                db.close()
        finally:
            srv.shutdown(); srv.server_close()


if __name__ == "__main__":
    unittest.main()
