"""开发用：多线程下载引擎测试（本地 Range HTTP 服务，验证完整下载 / 暂停续传 / 取消）."""
import hashlib
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core.downloader import HttpDownloader, probe  # noqa: E402

DATA = os.urandom(3 * 1024 * 1024)
ETAG = hashlib.md5(DATA).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401
        pass

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range")
        start, end = 0, len(DATA) - 1
        if rng and rng.startswith("bytes="):
            spec = rng[6:]
            s, e = spec.split("-")
            start = int(s) if s else max(0, len(DATA) - int(e))
            end = int(e) if e else len(DATA) - 1
            if start >= len(DATA):
                self.send_response(416)
                self.end_headers()
                return
            end = min(end, len(DATA) - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", 'attachment; filename="sample_pack.bin"')
        self.end_headers()
        body = DATA[start:end + 1]
        try:
            for i in range(0, len(body), 32 * 1024):
                self.wfile.write(body[i:i + 32 * 1024])
                time.sleep(0.004)
        except (BrokenPipeError, ConnectionResetError):
            pass


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def cleanup(dirname: str) -> None:
    if os.path.isdir(dirname):
        shutil.rmtree(dirname, ignore_errors=True)
    os.makedirs(dirname, exist_ok=True)


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/download/sample_pack.bin"
    save_dir = os.path.join(os.path.dirname(__file__), "data", "_testdl")
    cleanup(save_dir)
    results = {}

    # 0) probe
    pr = probe(url, {"User-Agent": "xunyu-test"})
    assert pr.ok and pr.ranges and pr.total == len(DATA), f"probe 失败: {pr.ok} {pr.ranges} {pr.total}"
    assert pr.filename == "sample_pack.bin", f"文件名为 {pr.filename}"
    print("PASS probe:", pr.total, pr.filename)

    # 1) 完整多线程下载
    ev_p, ev_c = threading.Event(), threading.Event()
    states = []
    dl = HttpDownloader(
        url, save_dir, threads=4,
        progress_cb=lambda d, t, s: None,
        state_cb=lambda st, m: states.append(st),
    )
    res = dl.run(ev_p, ev_c)
    assert res == "completed", f"下载结果 {res}"
    assert os.path.exists(dl.file_path), "文件不存在"
    assert os.path.getsize(dl.file_path) == len(DATA), "大小不符"
    assert file_md5(dl.file_path) == ETAG, "MD5 不符"
    results["full"] = dl.file_path
    print("PASS full download ->", dl.file_path, os.path.getsize(dl.file_path))

    # 2) 暂停 → 续传
    cleanup(save_dir)
    ev_p, ev_c = threading.Event(), threading.Event()
    dl2 = HttpDownloader(url, save_dir, threads=4)
    holder = {}
    th = threading.Thread(target=lambda: holder.setdefault("res", dl2.run(ev_p, ev_c)))
    th.start()
    time.sleep(0.18)
    ev_p.set()
    th.join(timeout=20)
    assert holder.get("res") == "paused", f"暂停结果 {holder.get('res')}"
    paused_path = dl2.file_path
    parts = [f for f in os.listdir(save_dir) if ".xypart" in f]
    assert parts, "暂停后应保留分片文件"
    print("PASS pause: 保留", len(parts), "个分片")

    ev_p2, ev_c2 = threading.Event(), threading.Event()
    dl3 = HttpDownloader(url, save_dir, threads=4, file_path=paused_path)
    res3 = dl3.run(ev_p2, ev_c2)
    assert res3 == "completed", f"续传结果 {res3}"
    assert file_md5(dl3.file_path) == ETAG, "续传后 MD5 不符"
    assert not [f for f in os.listdir(save_dir) if ".xypart" in f or ".xymeta" in f], "临时文件未清理"
    print("PASS resume ->", dl3.file_path)

    # 3) 取消
    cleanup(save_dir)
    ev_p, ev_c = threading.Event(), threading.Event()
    dl4 = HttpDownloader(url, save_dir, threads=4)
    holder4 = {}
    th4 = threading.Thread(target=lambda: holder4.setdefault("res", dl4.run(ev_p, ev_c)))
    th4.start()
    time.sleep(0.12)
    ev_c.set()
    th4.join(timeout=20)
    assert holder4.get("res") == "canceled", f"取消结果 {holder4.get('res')}"
    print("PASS cancel")

    srv.shutdown()
    print("ALL_DOWNLOAD_TESTS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
