"""v1.4 测试：媒体预览/位置记忆、ed2k 协议（本地假服务器+假 peer）、
网盘解析框架（mock 接口）、本地接口与调度修复、深浅主题。"""
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import cloud, ed2k
from app.core.db import Database
from app.core.link_parser import parse_baidu, parse_link, parse_p123
from app.core.media import (PlaybackStore, format_position, is_media,
                            media_kind, open_with_system_player,
                            preview_candidate, preview_unavailable_reason,
                            system_open_command)


class MediaTest(unittest.TestCase):
    def test_media_kind(self):
        self.assertEqual(media_kind("a.MKV"), "video")
        self.assertEqual(media_kind("b.flac"), "audio")
        self.assertEqual(media_kind("c.zip"), "")
        self.assertTrue(is_media("x.mp4"))
        self.assertEqual(format_position(3661), "1:01:01")
        self.assertEqual(format_position(65), "1:05")

    def test_preview_completed_and_partial(self):
        with tempfile.TemporaryDirectory() as d:
            final = Path(d, "movie.mp4")
            final.write_bytes(b"x" * 1000)
            t = preview_candidate({"name": "movie.mp4", "status": "completed",
                                   "file_path": str(final),
                                   "total_size": 1000})
            self.assertFalse(t.is_partial)
            self.assertEqual(t.path, str(final))
            # 单线程 .xypart 预览：硬链接带正确扩展名
            final.unlink()
            part = Path(str(final) + ".xypart")
            part.write_bytes(b"y" * (200 * 1024))
            t = preview_candidate({"name": "movie.mp4", "status": "downloading",
                                   "save_dir": d, "total_size": 400 * 1024})
            self.assertTrue(t.is_partial)
            self.assertTrue(t.path.endswith(".preview.mp4"))
            self.assertEqual(Path(t.path).stat().st_size, 200 * 1024)
            self.assertAlmostEqual(t.percent, 50.0, places=1)
            # 太小 / 非媒体 / 排队中
            part.write_bytes(b"y" * 10)
            task = {"name": "movie.mp4", "status": "downloading",
                    "save_dir": d, "total_size": 100}
            self.assertIsNone(preview_candidate(task))
            self.assertIn("太小", preview_unavailable_reason(task))
            self.assertIn("不是音视频", preview_unavailable_reason(
                {"name": "a.zip", "status": "completed"}))

    def test_preview_hls_segments(self):
        with tempfile.TemporaryDirectory() as d:
            final = Path(d, "v.ts")
            seg_dir = Path(str(final) + ".xyhls")
            seg_dir.mkdir()
            (seg_dir / "seg000000.part").write_bytes(b"A" * (100 * 1024))
            (seg_dir / "seg000001.part").write_bytes(b"B" * (100 * 1024))
            (seg_dir / "seg000003.part").write_bytes(b"D" * (100 * 1024))
            t = preview_candidate({"name": "v.ts", "status": "downloading",
                                   "kind": "hls", "save_dir": d,
                                   "total_size": 0})
            self.assertTrue(t.is_partial)
            data = Path(t.path).read_bytes()  # 只拼连续的 0、1 段
            self.assertEqual(data, b"A" * (100 * 1024) + b"B" * (100 * 1024))

    def test_playback_store(self):
        settings = {}
        store = PlaybackStore(lambda k, d="": settings.get(k, d),
                              lambda k, v: settings.__setitem__(k, v))
        store.save_position("/tmp/a.mp4", 3, 600)
        self.assertEqual(store.resume_position("/tmp/a.mp4"), 0)  # 太靠前
        store.save_position("/tmp/a.mp4", 123.5, 600)
        self.assertEqual(store.resume_position("/tmp/a.mp4"), 123.5)
        store.save_position("/tmp/a.mp4", 595, 600)  # 看完清记录
        self.assertEqual(store.get_position("/tmp/a.mp4"), 0)
        settings["playback_positions"] = "不是JSON"
        self.assertEqual(store.get_position("/tmp/a.mp4"), 0)  # 坏数据不崩

    def test_system_player_command(self):
        self.assertEqual(system_open_command("/x.mp4", "darwin"),
                         ["open", "/x.mp4"])
        self.assertEqual(system_open_command("/x.mp4", "linux"),
                         ["xdg-open", "/x.mp4"])
        self.assertEqual(system_open_command("C:\\x.mp4", "win32"), [])
        opened = []
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "a.mp4"); f.write_bytes(b"x")
            ok, _ = open_with_system_player(str(f), runner=opened.append)
            self.assertTrue(ok)
            self.assertEqual(opened, [str(f)])
        ok, err = open_with_system_player("/不存在/a.mp4")
        self.assertFalse(ok)
        self.assertIn("不存在", err)


# ---------- ed2k 假服务器 / 假 peer ----------
class FakeEd2kPeer(threading.Thread):
    def __init__(self, data: bytes, file_hash: str, hashset=None):
        super().__init__(daemon=True)
        self.data = data
        self.hash_bytes = bytes.fromhex(file_hash)
        self.hashset = hashset or []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]

    def run(self):
        conn, _ = self.sock.accept()
        reader = ed2k.PacketReader(conn.recv)
        try:
            while True:
                _p, op, pl = reader.read_packet()
                if op == ed2k.OP_HELLO:
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_HELLOANSWER, b"\x10" + b"\x00" * 30))
                elif op == ed2k.OP_REQUESTFILENAME:
                    name = b"movie.bin"
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_REQFILENAMEANSWER,
                        self.hash_bytes + struct.pack("<I", len(name)) + name))
                elif op == ed2k.OP_SETREQFILEID:
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_FILESTATUS,
                        self.hash_bytes + struct.pack("<H", 0)))
                elif op == ed2k.OP_HASHSETREQUEST:
                    payload = self.hash_bytes + struct.pack(
                        "<H", len(self.hashset)) + b"".join(self.hashset)
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_HASHSETANSWER, payload))
                elif op == ed2k.OP_STARTUPLOADREQ:
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_ACCEPTUPLOADREQ))
                elif op in (ed2k.OP_REQUESTPARTS, ed2k.OP_REQUESTPARTS_I64):
                    if op == ed2k.OP_REQUESTPARTS_I64:
                        starts = struct.unpack_from("<3Q", pl, 16)
                        ends = struct.unpack_from("<3Q", pl, 40)
                    else:
                        starts = struct.unpack_from("<3I", pl, 16)
                        ends = struct.unpack_from("<3I", pl, 28)
                    for s, e in zip(starts, ends):
                        if e > s:
                            body = self.data[s:e]
                            if op == ed2k.OP_REQUESTPARTS_I64:
                                payload = (self.hash_bytes
                                           + struct.pack("<QQ", s, e) + body)
                                conn.sendall(ed2k.encode_packet(
                                    ed2k.OP_SENDINGPART_I64, payload,
                                    ed2k.PROTO_EMULE))
                            else:
                                payload = (self.hash_bytes
                                           + struct.pack("<II", s, e) + body)
                                conn.sendall(ed2k.encode_packet(
                                    ed2k.OP_SENDINGPART, payload))
                elif op == ed2k.OP_ENDOFDOWNLOAD:
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            conn.close()
            self.sock.close()


class FakeEd2kServer(threading.Thread):
    def __init__(self, peer_port: int, file_hash: str):
        super().__init__(daemon=True)
        self.peer_port = peer_port
        self.hash_bytes = bytes.fromhex(file_hash)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]

    def run(self):
        conn, _ = self.sock.accept()
        reader = ed2k.PacketReader(conn.recv)
        try:
            while True:
                _p, op, _pl = reader.read_packet()
                if op == ed2k.OP_LOGINREQUEST:
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_IDCHANGE, struct.pack("<II", 12345, 0)))
                elif op == ed2k.OP_GETSOURCES:
                    payload = (self.hash_bytes + bytes([1])
                               + socket.inet_aton("127.0.0.1")
                               + struct.pack("<H", self.peer_port))
                    conn.sendall(ed2k.encode_packet(
                        ed2k.OP_FOUNDSOURCES, payload))
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            conn.close()
            self.sock.close()


class Ed2kTest(unittest.TestCase):
    def test_md4_vectors(self):
        self.assertEqual(ed2k.md4(b"").hex(),
                         "31d6cfe0d16ae931b73c59d7e0c089c0")
        self.assertEqual(ed2k.md4(b"abc").hex(),
                         "a448017aaf21d8525fc10ae87aa6729d")
        self.assertEqual(ed2k.md4(b"abcdefghijklmnopqrstuvwxyz").hex(),
                         "d79e1c308aa5bbcdeea8ed63df412da9")

    def test_parse_link_and_servers(self):
        link = ed2k.parse_ed2k_link(
            "ed2k://|file|Movie%202026.mkv|123|"
            "0123456789ABCDEF0123456789abcdef|sources,1.2.3.4:4662|h=XYZ|/")
        self.assertEqual(link.name, "Movie 2026.mkv")
        self.assertEqual(link.sources, [("1.2.3.4", 4662)])
        self.assertEqual(link.aich, "XYZ")
        self.assertIsNone(ed2k.parse_ed2k_link("ed2k://|file|a|1|xyz|/"))
        self.assertEqual(
            ed2k.parse_server_list("1.2.3.4:4661\ned2k://|server|5.6.7.8|4661|/"),
            [("1.2.3.4", 4661), ("5.6.7.8", 4661)])
        res = parse_link("ed2k://|file|a.bin|10|"
                         "0123456789abcdef0123456789abcdef|/")
        self.assertTrue(res.ok)  # v1.4 起可建任务

    def test_download_via_server_and_peer(self):
        data = os.urandom(300_000)
        file_hash = ed2k.md4(data).hex()
        peer = FakeEd2kPeer(data, file_hash)
        peer.start()
        server = FakeEd2kServer(peer.port, file_hash)
        server.start()
        url = f"ed2k://|file|movie.bin|{len(data)}|{file_hash}|/"
        with tempfile.TemporaryDirectory() as d:
            dl = ed2k.Ed2kDownloader(url, d, servers=[("127.0.0.1", server.port)])
            result = dl.run(threading.Event(), threading.Event())
            self.assertEqual(result, "completed")
            got = Path(d, "movie.bin").read_bytes()
            self.assertEqual(hashlib.sha256(got).hexdigest(),
                             hashlib.sha256(data).hexdigest())
            self.assertFalse(Path(d, "movie.bin.xypart").exists())

    def test_download_direct_source_and_resume_meta(self):
        data = os.urandom(50_000)
        file_hash = ed2k.md4(data).hex()
        peer = FakeEd2kPeer(data, file_hash)
        peer.start()
        url = (f"ed2k://|file|a.bin|{len(data)}|{file_hash}"
               f"|sources,127.0.0.1:{peer.port}|/")
        with tempfile.TemporaryDirectory() as d:
            dl = ed2k.Ed2kDownloader(url, d)  # 无服务器，靠链接自带源
            self.assertEqual(dl.run(threading.Event(), threading.Event()),
                             "completed")
            self.assertEqual(Path(d, "a.bin").read_bytes(), data)

    def test_no_server_no_source_fails_clearly(self):
        states = []
        url = ("ed2k://|file|a.bin|10|"
               "0123456789abcdef0123456789abcdef|/")
        with tempfile.TemporaryDirectory() as d:
            dl = ed2k.Ed2kDownloader(
                url, d, state_cb=lambda s, m: states.append((s, m)))
            self.assertEqual(dl.run(threading.Event(), threading.Event()),
                             "failed")
            self.assertTrue(any("服务器" in m for _s, m in states))
            self.assertEqual(list(Path(d).iterdir()), [])  # 不假装下出文件

    def test_multichunk_hashset_verify(self):
        old = ed2k.CHUNK_SIZE
        ed2k.CHUNK_SIZE = 100_000
        try:
            data = os.urandom(250_000)
            chunks = [data[i:i + 100_000] for i in range(0, len(data), 100_000)]
            hashset = [ed2k.md4(c) for c in chunks]
            file_hash = ed2k.md4(b"".join(hashset)).hex()
            peer = FakeEd2kPeer(data, file_hash, hashset=hashset)
            peer.start()
            url = (f"ed2k://|file|big.bin|{len(data)}|{file_hash}"
                   f"|sources,127.0.0.1:{peer.port}|/")
            with tempfile.TemporaryDirectory() as d:
                dl = ed2k.Ed2kDownloader(url, d)
                self.assertEqual(dl.run(threading.Event(), threading.Event()),
                                 "completed")
                self.assertEqual(Path(d, "big.bin").read_bytes(), data)
        finally:
            ed2k.CHUNK_SIZE = old


# ---------- 网盘框架 ----------
class _Resp:
    def __init__(self, data=None, text=""):
        self._data = data or {}
        self.text = text

    def json(self):
        return self._data


class FakeBaiduSession:
    def post(self, url, **kw):
        return _Resp({"errno": 0})

    def get(self, url, **kw):
        if "/s/" in url:
            return _Resp(text='{"shareid": 111, "uk": 222}')
        return _Resp({"errno": 0, "list": [
            {"server_filename": "电影.mp4", "size": 12345, "isdir": "0",
             "fs_id": 9, "dlink": "https://d.example/movie.mp4"},
            {"server_filename": "文件夹", "size": 0, "isdir": "1",
             "fs_id": 10},
        ]})


class Fake123Session:
    def get(self, url, **kw):
        return _Resp({"code": 0, "data": {"ShareName": "分享", "InfoList": [
            {"FileName": "a.zip", "Size": 999, "Type": 0, "FileId": 7,
             "Etag": "etag1", "S3keyFlag": "flag1"}]}})

    def post(self, url, **kw):
        return _Resp({"code": 0, "data": {
            "DownloadURL": "https://d.example/a.zip"}})


class CloudTest(unittest.TestCase):
    def test_cookie_validation_no_leak(self):
        ok, hint = cloud.validate_cookie("baidu", "BDUSS=secretvalue; STOKEN=x")
        self.assertTrue(ok)
        self.assertNotIn("secretvalue", hint)
        ok, hint = cloud.validate_cookie("baidu", "OTHER=1")
        self.assertFalse(ok)
        self.assertIn("BDUSS", hint)
        self.assertFalse(cloud.validate_cookie("quark", "")[0])
        self.assertFalse(cloud.validate_cookie("quark", "a=1\nb=2")[0])

    def test_extract_links_from_text(self):
        links = cloud.extract_links(
            "链接：https://pan.baidu.com/s/1abc 提取码：x9y8，"
            "还有 magnet:?xt=urn:btih:abc 和 https://e.com/a.zip。")
        self.assertEqual(len(links), 3)
        self.assertTrue(links[2].endswith("a.zip"))

    def test_baidu_parse_mock(self):
        res = parse_baidu("https://pan.baidu.com/s/1abcDEF 提取码：x9y8",
                          cookie="BDUSS=x", session=FakeBaiduSession())
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.files[0].name, "电影.mp4")
        self.assertEqual(res.files[0].download_url,
                         "https://d.example/movie.mp4")
        self.assertTrue(res.files[1].is_dir)
        res = parse_baidu("https://pan.baidu.com/s/1abcDEF", cookie="")
        self.assertFalse(res.ok)
        self.assertTrue(res.need_cookie)

    def test_p123_parse_and_download_url_mock(self):
        from app.core.link_parser import fetch_p123_download_url
        res = parse_p123("https://www.123pan.com/s/abc123",
                         session=Fake123Session())
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.files[0].name, "a.zip")
        url, err = fetch_p123_download_url(
            "abc123", res.files[0], session=Fake123Session())
        self.assertEqual(url, "https://d.example/a.zip")
        self.assertEqual(err, "")

    def test_guided_providers(self):
        for url in ("https://www.alipan.com/s/abc",
                    "https://pan.xunlei.com/s/abc"):
            res = parse_link(url)
            self.assertFalse(res.ok)
            self.assertIn("浏览器", res.error)


class FixesTest(unittest.TestCase):
    def test_local_api_ed2k_ftp_and_query(self):
        from app.core.local_api import LocalApi
        added = []
        api = LocalApi(add_task=lambda u, n: added.append(u) or 3,
                       list_tasks=lambda: [], port=0)
        api.start()
        try:
            with urllib.request.urlopen(api.url + "/api/health?x=1",
                                        timeout=5) as r:
                self.assertTrue(json.load(r)["ok"])
            for url in ("ed2k://|file|a|1|0123456789abcdef0123456789abcdef|/",
                        "ftp://h/a.zip"):
                req = urllib.request.Request(
                    api.url + "/api/add",
                    data=json.dumps({"url": url}).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(json.load(r)["task_id"], 3)
            self.assertEqual(len(added), 2)
            req = urllib.request.Request(
                api.url + "/api/add", data=b"[1,2]",
                headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=5)
                self.fail("非 dict JSON 应 400")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 400)
        finally:
            api.stop()

    def test_manager_priority_order(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6")
        from app.core.library import Library
        from app.core.manager import DownloadManager
        with tempfile.TemporaryDirectory() as d:
            db = Database(str(Path(d) / "t.db"))
            db.set_setting("max_concurrent", "2")
            mgr = DownloadManager(db, Library(db))
            started = []
            mgr._start = lambda t: started.append(t["id"])
            low = db.add_task("https://e.com/low", priority=0)
            high = db.add_task("https://e.com/high", priority=9)
            mid = db.add_task("https://e.com/mid", priority=5)
            mgr.schedule()
            self.assertEqual(started, [high, mid])  # 高优先级先、并发上限 2
            db.close()

    def test_cancel_cleanup_temp_files(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("无 PySide6")
        from app.core.manager import DownloadManager
        with tempfile.TemporaryDirectory() as d:
            base = Path(d, "movie.mp4")
            for name in ("movie.mp4.xypart0", "movie.mp4.xymeta",
                         "movie.preview.mp4"):
                Path(d, name).write_bytes(b"x")
            Path(str(base) + ".xyhls").mkdir()
            Path(str(base) + ".xyhls", "seg000000.part").write_bytes(b"x")
            base.write_bytes(b"keep")  # 最终文件不删
            DownloadManager._cleanup_temp_files(
                {"file_path": str(base), "save_dir": d, "name": "movie.mp4"})
            self.assertEqual([p.name for p in Path(d).iterdir()], ["movie.mp4"])

    def test_theme_palettes(self):
        from app.ui.theme import get_qss, resolve_mode
        light, dark = get_qss("light"), get_qss("dark")
        self.assertIn("#F6F7F9", light)
        self.assertIn("#17191D", dark)
        self.assertEqual(resolve_mode("system", True), "dark")
        self.assertEqual(resolve_mode("system", False), "light")
        self.assertEqual(resolve_mode("dark", False), "dark")


if __name__ == "__main__":
    unittest.main()
