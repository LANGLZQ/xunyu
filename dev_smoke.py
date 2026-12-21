"""开发用冒烟测试：离屏渲染主窗口并截图，验证各页面能正常构建。"""
import os
import shutil
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.db import Database  # noqa: E402
from app.core.library import Library  # noqa: E402
from app.core.manager import DownloadManager  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import get_qss  # noqa: E402

app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setStyleSheet(get_qss())

db_path = os.path.join("data", "_smoke.db")
if os.path.exists(db_path):
    os.remove(db_path)
db = Database(db_path)
lib = Library(db)
mgr = DownloadManager(db, lib)
mgr.startup_recover()

# ---- 造点演示数据用于截图 ----
t1 = db.add_task("https://example.com/流浪地球3.2160p.HDR.mkv", name="流浪地球3.2160p.HDR.mkv",
                 save_dir="data", total_size=8_589_934_592, status="downloading")
db.update_task(t1, downloaded=3_435_973_836, speed=13_107_200)
t2 = db.add_task("https://example.com/深入理解计算机系统.pdf", name="深入理解计算机系统.pdf",
                 save_dir="data", total_size=26_214_400, status="completed")
db.update_task(t2, downloaded=26_214_400, file_path="data/深入理解计算机系统.pdf")
t3 = db.add_task("https://example.com/资料合集.zip", name="资料合集.zip",
                 save_dir="data", total_size=1_288_490_189, status="paused")
db.update_task(t3, downloaded=322_122_547)

demo_dir = os.path.join("data", "_demo_files")
shutil.rmtree(demo_dir, ignore_errors=True)
os.makedirs(demo_dir, exist_ok=True)
for fn, size in [
    ("流浪地球3.2160p.HDR.mkv", 22000),
    ("深入理解计算机系统.pdf", 16000),
    ("背景音乐合集.mp3", 9000),
    ("封面壁纸.png", 4000),
    ("资料合集.zip", 18000),
    ("读书笔记.txt", 800),
]:
    with open(os.path.join(demo_dir, fn), "wb") as f:
        f.write(b"x" * size)
lib.import_paths([demo_dir])

def pump(ms=450):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        time.sleep(0.02)


win = MainWindow(db, lib, mgr)
win.resize(1180, 780)
win.show()
pump()

names = ["download", "library", "parse", "settings"]
for i, name in enumerate(names):
    win._nav_to(i)
    pump()
    if name == "download":
        for cid, c in win.download_page.cards.items():
            print("card", cid, "geo", c.geometry().getRect(), "hint", c.sizeHint().height())
    if name == "library":
        lp = win.library_page
        print("flow count", lp.flow.count(), "cards", len(lp.cards))
        for cid, c in lp.cards.items():
            print("  res", c.res["name"], c.isVisible(), c.geometry().getRect())
        lp.flow.activate()
        lp.host.updateGeometry()
        pump(300)
        for cid, c in lp.cards.items():
            print("  after-activate", c.res["name"], c.geometry().getRect())
    ok = win.grab().save(f"data/_shot_{name}.png")
    print("shot", name, ok)

print("SMOKE_OK")
win.close()
app.processEvents()
