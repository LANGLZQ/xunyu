"""v1.8 测试：下载归档 / 批量输入文件 / 编号重命名 / 文件缺失检测。

本地假 HTTP 服务真跑 CLI 批量下载与归档跳过，不碰外部网络/BT。
"""
import hashlib
import io
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import main as cli_main
from app.core.archive import (DownloadArchive, numbered_filename,
                              parse_batch_text)
from app.core.task_ops import annotate_missing, task_file_state

BODY = b"hello xunyu v18 " * 200


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/file"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(BODY)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(BODY)
        else:
            self.send_response(404); self.end_headers()

    def do_HEAD(self):
        self.do_GET()


class TestArchiveUnit(unittest.TestCase):
    def test_archive_roundtrip_and_normalize(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "archive.txt")
            arc = DownloadArchive(path)
            self.assertTrue(arc.add("HTTP://Example.COM:80/a.bin#frag"))
            self.assertFalse(arc.add("http://example.com/a.bin"))
            arc2 = DownloadArchive(path)  # 重读文件仍认得
            self.assertTrue(arc2.contains("http://example.com/a.bin"))
            self.assertFalse(arc2.contains("http://example.com/b.bin"))
            # 密码不进归档
            arc.add("http://user:secret@example.com/c.bin")
            self.assertNotIn("secret", path.read_text(encoding="utf-8"))

    def test_parse_batch_aria2_style(self):
        sha = "a" * 64
        text = (f"# 注释\nhttp://x.test/a.bin\n  out=renamed.bin\n"
                f"  sha256={sha}\nhttp://x.test/b.bin\thttp://mirror.test/b.bin\n"
                "ftp://not-http.test/c.bin\nhttp://x.test/d.bin\n  sha256=bad\n")
        entries, skipped = parse_batch_text(text)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["out"], "renamed.bin")
        self.assertEqual(entries[0]["sha256"], sha)
        self.assertEqual(entries[1]["mirrors"], 1)
        self.assertEqual(skipped, 2)  # ftp 行 + 写错的 sha256

    def test_numbered_filename(self):
        self.assertEqual(numbered_filename("a.bin", 1, 9), "001-a.bin")
        self.assertEqual(numbered_filename("a.bin", 1234, 2000), "1234-a.bin")


class TestMissing(unittest.TestCase):
    def test_missing_ok_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "done.bin"); f.write_bytes(b"x")
            ok = {"status": "completed", "file_path": str(f)}
            gone = {"status": "completed", "file_path": str(Path(d, "gone.bin"))}
            self.assertEqual(task_file_state(ok), "ok")
            self.assertEqual(task_file_state(gone), "missing")
            self.assertEqual(task_file_state({"status": "downloading",
                                              "file_path": str(gone)}), "unknown")
            annotate_missing([ok, gone])
            self.assertFalse(ok["file_missing"]); self.assertTrue(gone["file_missing"])
            # 文件放回原路径自动恢复
            Path(d, "gone.bin").write_bytes(b"x")
            self.assertEqual(task_file_state(gone), "ok")

    def test_permission_error_not_missing(self):
        task = {"status": "completed", "file_path": "/whatever/x.bin"}
        with patch("os.stat", side_effect=PermissionError("denied")):
            self.assertEqual(task_file_state(task), "unknown")


class TestCliBatchArchive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(argv)
        return rc, buf.getvalue()

    def test_batch_download_archive_skip_dry_run(self):
        base = f"http://127.0.0.1:{self.port}"
        sha = hashlib.sha256(BODY).hexdigest()
        with tempfile.TemporaryDirectory() as d:
            batch = Path(d, "urls.txt")
            batch.write_text(f"{base}/file1.bin\n  sha256={sha}\n"
                             f"{base}/file2.bin\n", encoding="utf-8")
            archive = Path(d, "archive.txt")
            out = Path(d, "out")
            # 试运行：不落盘、不写归档
            rc, text = self._run(["--batch-file", str(batch), "-P", str(out),
                                  "--download-archive", str(archive),
                                  "--numbered", "--dry-run"])
            self.assertEqual(rc, 0, text)
            self.assertIn("001-file1.bin", text)
            self.assertFalse(out.exists()); self.assertFalse(archive.exists())
            # 真下载：编号命名 + sha 校验 + 记归档
            rc, text = self._run(["--batch-file", str(batch), "-P", str(out),
                                  "--download-archive", str(archive),
                                  "--numbered"])
            self.assertEqual(rc, 0, text)
            self.assertEqual((out / "001-file1.bin").read_bytes(), BODY)
            self.assertTrue((out / "002-file2.bin").exists())
            self.assertEqual(len(DownloadArchive(archive)), 2)
            # 再跑：全部归档跳过
            rc, text = self._run(["--batch-file", str(batch), "-P", str(out),
                                  "--download-archive", str(archive)])
            self.assertEqual(rc, 0, text)
            self.assertIn("已在归档，跳过", text)

    def test_break_on_existing(self):
        base = f"http://127.0.0.1:{self.port}"
        with tempfile.TemporaryDirectory() as d:
            archive = Path(d, "archive.txt")
            DownloadArchive(archive).add(f"{base}/file1.bin")
            batch = Path(d, "urls.txt")
            batch.write_text(f"{base}/file1.bin\n{base}/file2.bin\n",
                             encoding="utf-8")
            out = Path(d, "out")
            rc, text = self._run(["--batch-file", str(batch), "-P", str(out),
                                  "--download-archive", str(archive),
                                  "--break-on-existing"])
            self.assertEqual(rc, 0, text)
            self.assertFalse((out / "file2.bin").exists())  # 停在已归档条目


if __name__ == "__main__":
    unittest.main()
