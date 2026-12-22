"""v1.5 测试：剪贴板链接识别、下载笔记、截图入库、下载凭据箱。

对应小软件功能契合评估：剪贴板历史→只识别下载链接（不记全文）、
笔记→任务备注/标签、截图→剪贴板图片存资源库、密码箱→下载凭据加密。
"""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.clipboard_links import ClipboardLinkTracker, extract_download_links
from app.core.db import Database
from app.core.library import Library, detect_image_ext
from app.core.vault import (CredentialVault, VaultError, inject_url_password,
                            redact_url, split_url_password)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


def _blocked_window() -> str:
    """一个当前不在其中的下载时段，让 manager.add_task 不真启动下载。"""
    h = datetime.now().hour
    return f"{(h + 2) % 24:02d}:00-{(h + 3) % 24:02d}:00"


class ClipboardLinksTest(unittest.TestCase):
    def test_extract_all_kinds_from_share_text(self):
        text = (
            "分享给你：https://example.com/files/movie.mp4?token=abc "
            "磁力 magnet:?xt=urn:btih:0123456789ABCDEF&dn=demo "
            "电驴 ed2k://|file|a.zip|123|0123456789abcdef0123456789abcdef|/ "
            "FTP ftp://user:secret@ftp.example.com/pub/b.iso "
            "流媒体 https://cdn.example.com/live/index.m3u8 "
            "夸克 https://pan.quark.cn/s/abc123 提取码 1234")
        links = extract_download_links(text)
        self.assertEqual([l.kind for l in links],
                         ["direct", "magnet", "ed2k", "ftp", "hls", "quark"])
        self.assertTrue(links[-1].is_cloud)
        # 展示标签永不泄露链接里的密码
        for link in links:
            self.assertNotIn("secret", link.label)

    def test_homepage_and_plain_text_not_prompted(self):
        self.assertEqual(extract_download_links("看看 https://example.com/"), [])
        self.assertEqual(extract_download_links("今天天气不错"), [])
        self.assertEqual(extract_download_links(""), [])

    def test_dedupe_and_tracker(self):
        url = "https://example.com/a.zip"
        links = extract_download_links(f"{url} {url}。")
        self.assertEqual(len(links), 1)
        tracker = ClipboardLinkTracker()
        self.assertEqual(len(tracker.offer(url)), 1)
        self.assertEqual(tracker.offer(url), [])          # 不反复打扰
        self.assertEqual(len(tracker.offer(url, force=True)), 1)  # 手动检测可再提示
        self.assertEqual([h.url for h in tracker.history], [url])


class TaskNoteTest(unittest.TestCase):
    def test_note_tags_search(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            tid = db.add_task("https://e.com/a.zip", name="a.zip",
                              note="给爸妈的照片", tags="家庭,重要")
            db.add_task("https://e.com/b.zip", name="b.zip", note="工作资料")
            self.assertEqual([t["id"] for t in db.list_tasks(keyword="爸妈")], [tid])
            self.assertEqual([t["id"] for t in db.list_tasks(keyword="重要")], [tid])
            self.assertEqual(len(db.list_tasks(keyword="zip")), 2)
            db.update_task(tid, note="改过的备注")
            self.assertEqual(db.get_task(tid)["note"], "改过的备注")
            db.close()

    def test_old_db_migration(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "old.db")
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " url TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',"
                " save_dir TEXT NOT NULL DEFAULT '',"
                " file_path TEXT NOT NULL DEFAULT '',"
                " total_size INTEGER NOT NULL DEFAULT 0,"
                " downloaded INTEGER NOT NULL DEFAULT 0,"
                " status TEXT NOT NULL DEFAULT 'queued',"
                " kind TEXT NOT NULL DEFAULT 'http',"
                " error TEXT NOT NULL DEFAULT '', added_at TEXT NOT NULL,"
                " completed_at TEXT NOT NULL DEFAULT '');"
                "INSERT INTO tasks(url, added_at) VALUES('https://e.com/x','2026-01-01');")
            conn.commit()
            conn.close()
            db = Database(path)  # 旧库自动补 note/tags/credential_host 列
            t = db.list_tasks()[0]
            self.assertEqual((t["note"], t["tags"], t["credential_host"]),
                             ("", "", ""))
            db.close()


class ScreenshotLibraryTest(unittest.TestCase):
    def _lib(self, d):
        db = Database(str(Path(d) / "t.db"))
        db.set_setting("download_dir", d)
        return db, Library(db)

    def test_image_bytes_import_and_dedupe(self):
        with tempfile.TemporaryDirectory() as d:
            db, lib = self._lib(d)
            rid = lib.import_image_bytes(PNG, note="会议截图")
            self.assertIsNotNone(rid)
            row = db.get_resource(rid)
            self.assertEqual(row["category"], "图片")
            self.assertEqual(row["tags"], "截图")
            self.assertEqual(row["note"], "会议截图")
            self.assertTrue(Path(row["path"]).is_file())
            self.assertIn("截图收藏", row["path"])
            # 同一张图重复粘贴只保留一份
            self.assertEqual(lib.import_image_bytes(PNG), rid)
            self.assertEqual(len(db.list_resources()), 1)
            # 备注可搜
            self.assertEqual(len(lib.search(keyword="会议")), 1)
            db.close()

    def test_non_image_rejected_and_file_copy(self):
        self.assertEqual(detect_image_ext(b"not an image"), "")
        self.assertEqual(detect_image_ext(JPG), ".jpg")
        with tempfile.TemporaryDirectory() as d:
            db, lib = self._lib(d)
            self.assertIsNone(lib.import_image_bytes(b"hello world"))
            src = Path(d) / "photo.jpg"
            src.write_bytes(JPG)
            rid = lib.import_image_file(src)
            self.assertIsNotNone(rid)
            row = db.get_resource(rid)
            self.assertNotEqual(row["path"], str(src.resolve()))  # 复制收藏
            self.assertTrue(src.is_file())                        # 原文件不动
            txt = Path(d) / "a.txt"
            txt.write_text("x")
            self.assertIsNone(lib.import_image_file(txt))
            db.close()

    def test_import_file_note_flows_to_existing(self):
        with tempfile.TemporaryDirectory() as d:
            db, lib = self._lib(d)
            f = Path(d) / "movie.mp4"
            f.write_bytes(b"x" * 10)
            self.assertIsNotNone(lib.import_file(f))
            # 下载完成自动入库时任务笔记补写到已有条目
            self.assertIsNone(lib.import_file(f, note="已看完", tags="电影"))
            row = db.list_resources()[0]
            self.assertEqual((row["note"], row["tags"]), ("已看完", "电影"))
            db.close()


class VaultTest(unittest.TestCase):
    def _vault(self, d):
        db = Database(str(Path(d) / "t.db"))
        return db, CredentialVault(db, iterations=1000)  # 测试降迭代提速

    def test_create_unlock_wrong_password_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            db, vault = self._vault(d)
            self.assertFalse(vault.exists())
            with self.assertRaises(VaultError):
                vault.create("123")  # 太短
            vault.create("master-pass")
            vault.add_entry("ftp.example.com", "alice", "s3cret!")
            blob = db.get_setting("credential_vault", "")
            self.assertNotIn("s3cret", blob)       # 落库无明文
            self.assertNotIn("alice", blob)
            entries = vault.list_entries()
            self.assertEqual(entries[0]["host"], "ftp.example.com")
            self.assertNotIn("password", entries[0])  # 列表永不带密码
            vault.lock()
            with self.assertRaises(VaultError):
                vault.unlock("wrong-pass")
            vault.unlock("master-pass")
            self.assertEqual(vault.find("ftp.example.com", "alice")["password"],
                             "s3cret!")
            # 篡改密文后解不开
            vault.lock()
            db.set_setting("credential_vault", blob.replace('"ct": "', '"ct": "AA'))
            with self.assertRaises(VaultError):
                vault.unlock("master-pass")
            db.close()

    def test_url_password_split_inject_redact(self):
        url = "ftp://alice:p%40ss@ftp.example.com:2121/pub/a.zip"
        clean, host, user, password = split_url_password(url)
        self.assertEqual((host, user, password),
                         ("ftp.example.com:2121", "alice", "p@ss"))
        self.assertNotIn("p%40ss", clean)
        self.assertIn("alice@", clean)
        back = inject_url_password(clean, user, password)
        self.assertEqual(split_url_password(back)[3], "p@ss")
        self.assertNotIn("p@ss", redact_url(url))
        self.assertIn("***", redact_url(url))
        plain = "https://example.com/a.zip"
        self.assertEqual(split_url_password(plain), (plain, "example.com", "", ""))


class ManagerVaultNoteTest(unittest.TestCase):
    def test_strip_password_and_locked_error(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6")
        from app.core.manager import DownloadManager
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            db.set_setting("download_dir", d)
            db.set_setting("download_window", _blocked_window())
            mgr = DownloadManager(db, Library(db))
            mgr.vault.iterations = 1000
            mgr.vault.create("master-pass")
            tid = mgr.add_task(
                url="ftp://alice:s3cret@ftp.example.com/pub/a.zip",
                note="公司服务器", tags="工作")
            t = db.get_task(tid)
            self.assertNotIn("s3cret", t["url"])          # 任务表无明文密码
            self.assertEqual(t["credential_host"], "ftp.example.com")
            self.assertEqual((t["note"], t["tags"]), ("公司服务器", "工作"))
            # 解锁时能拼回；锁定后明确报错而不是匿名硬试
            eff, err = mgr._effective_url(t)
            self.assertEqual(err, "")
            self.assertIn("s3cret", eff)
            mgr.vault.lock()
            _eff, err = mgr._effective_url(t)
            self.assertIn("解锁凭据箱", err)
            # 笔记编辑同步
            mgr.set_task_note(tid, "新备注", "工作，重要")
            t = db.get_task(tid)
            self.assertEqual((t["note"], t["tags"]), ("新备注", "工作,重要"))
            db.close()


if __name__ == "__main__":
    unittest.main()
