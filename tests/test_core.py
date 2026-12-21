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

if __name__ == "__main__":
    unittest.main()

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
        self.assertIn("暂不支持", res.error)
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
