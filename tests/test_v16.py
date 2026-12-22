"""v1.6 测试：批量/通配符、校验和、去重、排序、限速合成、速度历史、
通知文案、任务清单导出导入、队列调序与单任务限速（manager 需 PySide6）。"""
import hashlib
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.batch import expand_pattern, parse_batch_text
from app.core.checksum import algo_for_hash, compute_hash, verify_file
from app.core.db import Database
from app.core.task_ops import (SpeedHistory, effective_limit_kbps,
                               export_tasks, normalize_url_for_dedupe,
                               notification_text, parse_import,
                               should_notify, sort_tasks)
from app.utils import human_eta

SHA = "a" * 64


def _blocked_window() -> str:
    h = datetime.now().hour
    return f"{(h + 2) % 24:02d}:00-{(h + 3) % 24:02d}:00"


class BatchTest(unittest.TestCase):
    def test_expand_pattern_zero_pad_and_braces(self):
        self.assertEqual(
            expand_pattern("https://e.com/f[001-003].zip"),
            ["https://e.com/f001.zip", "https://e.com/f002.zip",
             "https://e.com/f003.zip"])
        self.assertEqual(len(expand_pattern("https://e.com/f{1..5}.jpg")), 5)
        self.assertEqual(expand_pattern("https://e.com/a.zip"),
                         ["https://e.com/a.zip"])

    def test_parse_batch_mixed(self):
        text = (
            "# 注释\n"
            "https://e.com/a.zip sha256=" + SHA + "\n"
            "https://e.com/file[01-03].bin\n"
            "https://e.com/a.zip\n"                      # 重复
            "分享 https://pan.quark.cn/s/abc 提取码 1234\n"  # 网盘
            "这不是链接\n"
            "magnet:?xt=urn:btih:0123456789abcdef\n")
        r = parse_batch_text(text)
        urls = [i.url for i in r.items]
        self.assertEqual(len(urls), 5)
        self.assertEqual(r.items[0].expected_sha256, SHA)
        self.assertIn("https://e.com/file02.bin", urls)
        self.assertEqual((r.cloud, r.invalid), (1, 1))

    def test_batch_cap(self):
        r = parse_batch_text("https://e.com/f[1-9999].zip", cap=10)
        self.assertEqual(len(r.items), 10)
        self.assertTrue(r.truncated)


class ChecksumTest(unittest.TestCase):
    def test_verify_all_algos_and_bad_format(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.bin"
            p.write_bytes(b"xunyu" * 1000)
            for algo in ("md5", "sha1", "sha256", "sha512"):
                digest = hashlib.new(algo, p.read_bytes()).hexdigest()
                ok, got_algo, actual = verify_file(p, digest.upper())
                self.assertTrue(ok)
                self.assertEqual((got_algo, actual), (algo, digest))
            ok, _, _ = verify_file(p, "b" * 64)
            self.assertFalse(ok)
            self.assertEqual(compute_hash(p), hashlib.sha256(
                p.read_bytes()).hexdigest())
            with self.assertRaises(ValueError):
                verify_file(p, "不是哈希")
            self.assertEqual(algo_for_hash("zz" * 32), "")


class TaskOpsTest(unittest.TestCase):
    def test_normalize_dedupe(self):
        self.assertEqual(
            normalize_url_for_dedupe("HTTPS://E.COM:443/a.zip#frag"),
            normalize_url_for_dedupe("https://e.com/a.zip"))
        self.assertNotEqual(
            normalize_url_for_dedupe("https://e.com/a.zip?t=1"),
            normalize_url_for_dedupe("https://e.com/a.zip?t=2"))
        self.assertEqual(
            normalize_url_for_dedupe("magnet:?dn=x&xt=urn:btih:ABCDEF"),
            normalize_url_for_dedupe("magnet:?xt=urn:btih:abcdef&dn=y"))
        self.assertEqual(
            normalize_url_for_dedupe("ftp://user:pw@ftp.e.com:21/f.iso"),
            "ftp://user@ftp.e.com/f.iso")

    def test_sort_and_limit_and_eta(self):
        tasks = [{"id": 1, "name": "b", "total_size": 10, "downloaded": 5,
                  "priority": 0},
                 {"id": 2, "name": "a", "total_size": 100, "downloaded": 10,
                  "priority": 9}]
        self.assertEqual([t["id"] for t in sort_tasks(tasks, "name")], [2, 1])
        self.assertEqual([t["id"] for t in sort_tasks(tasks, "size_desc")],
                         [2, 1])
        self.assertEqual([t["id"] for t in sort_tasks(tasks, "queue")], [2, 1])
        self.assertEqual([t["id"] for t in sort_tasks(tasks, "added_asc")],
                         [1, 2])
        self.assertEqual(effective_limit_kbps(0, 0), 0)
        self.assertEqual(effective_limit_kbps(1024, 0), 1024)
        self.assertEqual(effective_limit_kbps(1024, 256), 256)
        self.assertEqual(effective_limit_kbps(0, 256), 256)
        self.assertIn("秒", human_eta(1000, 0, 100))
        self.assertIn("小时", human_eta(7200, 0, 1))
        self.assertEqual(human_eta(100, 100, 10), "")
        self.assertEqual(human_eta(0, 0, 10), "")

    def test_speed_history(self):
        h = SpeedHistory(capacity=3, min_interval=0.9)
        h.push(100, now=0)
        h.push(300, now=0.5)   # 间隔内更新末点
        self.assertEqual(h.samples, [300])
        h.push(200, now=2)
        h.push(50, now=4)
        h.push(10, now=6)
        self.assertEqual(h.samples, [200, 50, 10])
        self.assertEqual(h.peak, 200)

    def test_notify(self):
        self.assertTrue(should_notify("1", "completed"))
        self.assertFalse(should_notify("0", "completed"))
        self.assertFalse(should_notify("1", "paused"))
        title, body = notification_text("completed", "a.zip", 2048)
        self.assertIn("完成", title)
        self.assertIn("a.zip", body)

    def test_export_import_strips_password(self):
        data = export_tasks([{
            "url": "ftp://user:secret@ftp.e.com/f.iso", "name": "f.iso",
            "kind": "ftp", "note": "备注", "tags": "重要",
            "expected_sha256": SHA, "speed_limit_kbps": 256}])
        self.assertNotIn("secret", str(data))
        items, skipped = parse_import(data)
        self.assertEqual((len(items), skipped), (1, 0))
        self.assertEqual(items[0]["speed_limit_kbps"], 256)
        items, skipped = parse_import(
            {"schema": "xunyu-tasks", "tasks": [{"url": "javascript:x"}, 42]})
        self.assertEqual((len(items), skipped), (0, 2))
        with self.assertRaises(ValueError):
            parse_import({"schema": "other", "tasks": []})


class ManagerV16Test(unittest.TestCase):
    def _manager(self, d):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6，跳过 manager 集成测试")
        from app.core.library import Library
        from app.core.manager import DownloadManager
        db = Database(str(Path(d) / "t.db"))
        db.set_setting("download_dir", d)
        db.set_setting("download_window", _blocked_window())
        return db, DownloadManager(db, Library(db))

    def test_dedupe_batch_import_move_limit(self):
        with tempfile.TemporaryDirectory() as d:
            db, mgr = self._manager(d)
            a = mgr.add_task(url="https://e.com/a.zip")
            again = mgr.add_task(url="HTTPS://E.COM:443/a.zip")
            self.assertEqual(a, again)  # 未完成同链接不重复建
            self.assertEqual(len(db.list_tasks()), 1)
            db.update_task(a, status="completed")
            b = mgr.add_task(url="https://e.com/a.zip")
            self.assertNotEqual(a, b)   # 已完成允许重新下载

            r = mgr.add_batch(
                "https://e.com/x[01-03].zip\nhttps://e.com/a.zip\n"
                "https://pan.quark.cn/s/abc")
            self.assertEqual((r["added"], r["duplicates"], r["cloud"]),
                             (3, 1, 1))

            data = export_tasks(db.list_tasks())
            r2 = mgr.import_tasks(data)
            self.assertEqual(r2["added"], 0)  # 全部已存在（未完成）或重复
            fresh = {"schema": "xunyu-tasks", "tasks": [
                {"url": "https://e.com/new.zip", "name": "new.zip",
                 "speed_limit_kbps": 128}]}
            r3 = mgr.import_tasks(fresh)
            self.assertEqual(r3["added"], 1)
            imported = [t for t in db.list_tasks()
                        if t["name"] == "new.zip"][0]
            self.assertEqual(imported["status"], "paused")  # 导入不擅自下载
            self.assertEqual(imported["speed_limit_kbps"], 128)

            # 队列调序：把 imported 置顶后优先级最高
            self.assertTrue(mgr.move_task(imported["id"], "top"))
            top = max(db.list_tasks(), key=lambda t: t["priority"])
            self.assertEqual(top["id"], imported["id"])
            self.assertTrue(mgr.move_task(imported["id"], "down"))

            mgr.set_task_speed_limit(imported["id"], 512)
            self.assertEqual(
                db.get_task(imported["id"])["speed_limit_kbps"], 512)
            with self.assertRaises(ValueError):
                mgr.add_task(url="https://e.com/bad.zip",
                             expected_sha256="xyz")
            db.close()

    def test_db_migration_v16_columns(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            tid = db.add_task("https://e.com/a.zip",
                              speed_limit_kbps=64, expected_sha256=SHA)
            t = db.get_task(tid)
            self.assertEqual((t["speed_limit_kbps"], t["expected_sha256"],
                              t["sha256"]), (64, SHA, ""))
            db.close()


if __name__ == "__main__":
    unittest.main()
