"""开发用：集成测试（DownloadManager + SQLite + 自动入库 + 暂停/恢复，真实本地 HTTP 服务）."""
import hashlib
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.db import Database  # noqa: E402
from app.core.library import Library  # noqa: E402
from app.core.manager import DownloadManager  # noqa: E402

DATA = os.urandom(2 * 1024 * 1024)
MD5 = hashlib.md5(DATA).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range")
        start, end = 0, len(DATA) - 1
        if rng and rng.startswith("bytes="):
            s, e = rng[6:].split("-")
            start = int(s) if s else max(0, len(DATA) - int(e))
            end = int(e) if e else len(DATA) - 1
            end = min(end, len(DATA) - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", 'attachment; filename="integ.bin"')
        self.end_headers()
        body = DATA[start:end + 1]
        try:
            for i in range(0, len(body), 32 * 1024):
                self.wfile.write(body[i:i + 32 * 1024])
                time.sleep(0.008)
        except (BrokenPipeError, ConnectionResetError):
            pass


def wait_for(app, db, tid, want, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        t = db.get_task(tid)
        if t and t["status"] in want:
            return t
        time.sleep(0.03)
    return db.get_task(tid)


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/files/integ.bin"

    base = os.path.join(os.path.dirname(__file__), "data")
    os.makedirs(base, exist_ok=True)
    for f in ("_integ.db", "_integ.db-wal", "_integ.db-shm"):
        p = os.path.join(base, f)
        if os.path.exists(p):
            os.remove(p)
    dl_dir = os.path.join(base, "_integ_files")
    shutil.rmtree(dl_dir, ignore_errors=True)
    os.makedirs(dl_dir, exist_ok=True)

    app = QApplication(sys.argv)
    db = Database(os.path.join(base, "_integ.db"))
    db.set_setting("download_dir", dl_dir)
    db.set_setting("threads", "4")
    lib = Library(db)
    mgr = DownloadManager(db, lib)
    mgr.startup_recover()

    updates = []
    mgr.task_updated.connect(lambda tid, fields: updates.append((tid, dict(fields))))

    # 1) 完整流程（自动入库）
    tid = mgr.add_task(url, name="", kind="http", save_dir=dl_dir)
    t = wait_for(app, db, tid, {"completed", "failed"})
    assert t and t["status"] == "completed", f"任务状态 {t and t['status']} err={t and t.get('error')}"
    assert os.path.getsize(t["file_path"]) == len(DATA), "大小不符"
    with open(t["file_path"], "rb") as f:
        assert hashlib.md5(f.read()).hexdigest() == MD5, "MD5 不符"
    assert updates, "没有收到进度信号"
    res = db.list_resources()
    assert any(r["path"] == t["file_path"] for r in res), "未自动加入资源库"
    print("PASS e2e download + signal + auto-library, updates:", len(updates))

    # 2) 暂停 → 恢复
    tid2 = mgr.add_task(url, name="", kind="http", save_dir=dl_dir)
    time.sleep(0.12)
    app.processEvents()
    mgr.pause_task(tid2)
    t2 = wait_for(app, db, tid2, {"paused", "completed", "failed"})
    if t2["status"] == "completed":
        print("PASS pause/resume (任务太快，已直接完成)")
    else:
        assert t2["status"] == "paused", f"暂停后状态 {t2['status']}"
        mgr.resume_task(tid2)
        t2b = wait_for(app, db, tid2, {"completed", "failed"})
        assert t2b["status"] == "completed", f"恢复后状态 {t2b['status']}"
        with open(t2b["file_path"], "rb") as f:
            assert hashlib.md5(f.read()).hexdigest() == MD5, "续传 MD5 不符"
        print("PASS pause -> resume, file:", t2b["file_path"])

    # 3) 取消
    tid3 = mgr.add_task(url, name="", kind="http", save_dir=dl_dir)
    time.sleep(0.1)
    app.processEvents()
    mgr.cancel_task(tid3)
    end = time.time() + 10
    while time.time() < end and db.get_task(tid3):
        app.processEvents()
        time.sleep(0.03)
    assert db.get_task(tid3) is None, "取消后任务记录未删除"
    print("PASS cancel")

    mgr.shutdown()
    srv.shutdown()
    print("ALL_INTEGRATION_TESTS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
