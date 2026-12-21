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
