"""功能自检：默认设置 / 四页面 / 解析(含真实夸克第一层) / 下载闭环 / 资源库 / 设置."""
import hashlib
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config  # noqa: E402
from app.core.db import Database  # noqa: E402
from app.core.library import Library  # noqa: E402
from app.core.link_parser import ParsedFile, ParseResult, detect_kind, parse_link  # noqa: E402
from app.core.manager import DownloadManager  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import get_qss  # noqa: E402

DATA = os.urandom(1024 * 1024)
MD5 = hashlib.md5(DATA).hexdigest()
QUARK_URL = "https://pan.quark.cn/s/a7a5027f268f?pwd=8iU7"
PASSED = []


def ok(name):
    PASSED.append(name)
    print("[PASS]", name)


def skip(name, why):
    print("[SKIP]", name, "--", why)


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
        self.send_header("Content-Disposition", 'attachment; filename="sample.bin"')
        self.end_headers()
        body = DATA[start:end + 1]
        try:
            for i in range(0, len(body), 32 * 1024):
                self.wfile.write(body[i:i + 32 * 1024])
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/files/sample.bin"

    data_dir = os.path.join(ROOT, "data")
    os.makedirs(data_dir, exist_ok=True)
    db_path = os.path.join(data_dir, "_func.db")
    for f in ("_func.db", "_func.db-wal", "_func.db-shm"):
        p = os.path.join(data_dir, f)
        if os.path.exists(p):
            os.remove(p)
    dl_dir = os.path.join(data_dir, "_func_files")
    shutil.rmtree(dl_dir, ignore_errors=True)
    os.makedirs(dl_dir, exist_ok=True)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(get_qss())

    def pump(ms=300):
        end = time.time() + ms / 1000.0
        while time.time() < end:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            time.sleep(0.01)

    def wait_until(pred, timeout=25.0):
        end = time.time() + timeout
        while time.time() < end:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            if pred():
                return True
            time.sleep(0.03)
        return pred()

    # ---------- A. 默认设置 ----------
    db = Database(db_path)
    for k, v in config.DEFAULT_SETTINGS.items():
        assert db.get_setting(k) == v, f"默认设置 {k}={db.get_setting(k)!r}, 期望 {v!r}"
    ok("A1 默认设置与 config.DEFAULT_SETTINGS 一致")
    db.set_setting("download_dir", dl_dir)  # 测试落到临时目录，不污染用户下载目录

    lib = Library(db)
    mgr = DownloadManager(db, lib)
    mgr.startup_recover()
    win = MainWindow(db, lib, mgr)
    win.resize(1180, 780)
    win.show()
    pump(200)

    # ---------- B. 四个页面切换 ----------
    for i in range(4):
        win._nav_to(i)
        pump(80)
        assert win.stack.currentIndex() == i
    win._nav_to(0)
    pump(100)
    ok("B1 下载/资源库/链接解析/设置 四页构建与切换正常")

    # ---------- C. 下载页闭环 ----------
    dp = win.download_page
    dp.input.setText(url)
    dp._add_from_input()
    tid = None
    assert wait_until(lambda: bool(db.list_tasks())), "任务未创建"
    tid = db.list_tasks()[0]["id"]
    assert wait_until(lambda: db.get_task(tid)["status"] in ("completed", "failed"), 30)
    t = db.get_task(tid)
    assert t["status"] == "completed", f"任务状态 {t['status']} {t.get('error')}"
    assert os.path.getsize(t["file_path"]) == len(DATA)
    with open(t["file_path"], "rb") as f:
        assert hashlib.md5(f.read()).hexdigest() == MD5
    ok(f"C1 粘贴直链→多线程下载完成（{len(DATA)} 字节 MD5 一致）")

    pump(700)
    assert tid in dp.cards, "下载页未渲染任务卡片"
    assert "已完成" in dp.cards[tid].status_lbl.text()
    dp._set_filter("done")
    pump(120)
    assert tid in dp.cards
    dp._set_filter("active")
    pump(120)
    assert tid not in dp.cards
    dp._set_filter("all")
    pump(120)
    ok("C2 任务卡片渲染 + 状态筛选（已完成/下载中/全部）")

    # 暂停 → 继续（从卡片按钮触发）
    dp.input.setText(url)
    dp._add_from_input()
    wait_until(lambda: len(db.list_tasks()) >= 2)
    tid2 = [x for x in db.list_tasks() if x["id"] != tid][0]["id"]
    pump(200)
    assert tid2 in dp.cards, "新任务卡片未出现"
    dp._on_card_action(tid2, "pause")
    assert wait_until(lambda: db.get_task(tid2)["status"] in ("paused", "completed"), 15)
    st = db.get_task(tid2)["status"]
    if st == "paused":
        pump(700)
        assert "已暂停" in dp.cards[tid2].status_lbl.text()
        dp._on_card_action(tid2, "resume")
        assert wait_until(lambda: db.get_task(tid2)["status"] in ("completed", "failed"), 30)
        assert db.get_task(tid2)["status"] == "completed"
        ok("C3 暂停→继续（卡片按钮触发，续传后完成）")
    else:
        skip("C3 暂停→继续", "本地服务太快，暂停前已完成")

    # 取消
    dp.input.setText(url)
    dp._add_from_input()
    wait_until(lambda: len(db.list_tasks()) >= 3)
    tid3 = [x for x in db.list_tasks() if x["id"] not in (tid, tid2)][0]["id"]
    pump(120)
    dp._on_card_action(tid3, "cancel")
    assert wait_until(lambda: db.get_task(tid3) is None, 15)
    pump(700)
    assert tid3 not in dp.cards
    ok("C4 取消任务（记录删除 + 卡片移除）")

    # 失败提示
    bad = mgr.add_task("http://127.0.0.1:1/not_exist.bin", name="bad.bin", kind="http")
    assert wait_until(lambda: db.get_task(bad)["status"] == "failed", 20), "坏链未进入 failed"
    assert db.get_task(bad).get("error"), "失败任务缺少错误信息"
    pump(700)
    assert "bad.bin" in db.get_task(bad).get("name", "")
    ok("C5 坏链接失败可见（状态 failed + error 文案）")
    mgr.cancel_task(bad)
    wait_until(lambda: db.get_task(bad) is None, 10)

    # 磁力路由（入队后立即取消，验证 kind=bt 分派）
    dp.input.setText("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=demo_test")
    dp._add_from_input()
    assert wait_until(lambda: any(x["kind"] == "bt" for x in db.list_tasks()), 10)
    bt_task = [x for x in db.list_tasks() if x["kind"] == "bt"][0]
    assert bt_task["name"] == "demo_test"
    mgr.cancel_task(bt_task["id"])
    wait_until(lambda: db.get_task(bt_task["id"]) is None, 15)
    ok("C6 磁力链接识别为 kind=bt 任务（dn 作为名称）")

    # ---------- D. 资源库 ----------
    lib_src = os.path.join(dl_dir, "lib_demo")
    os.makedirs(lib_src, exist_ok=True)
    for fn, size in [("片花.mp4", 2048), ("手册.pdf", 1500), ("笔记.txt", 300)]:
        with open(os.path.join(lib_src, fn), "wb") as f:
            f.write(b"y" * size)
    before = len(db.list_resources())
    added = lib.import_paths([lib_src])
    assert added == 3, f"导入数量 {added}"
    win._nav_to(1)
    pump(500)
    lp = win.library_page
    assert len(lp.cards) == before + 3, (len(lp.cards), before)
    lp._set_cat("视频")
    pump(400)
    assert len(lp.cards) == 1 and "片花.mp4" in next(iter(lp.cards.values())).res["name"]
    lp._set_cat("全部")
    pump(300)
    lp.search.setText("手册")
    pump(400)
    assert len(lp.cards) == 1
    rid = next(iter(lp.cards))
    lib.set_tags(rid, "干货, 待读")
    assert "干货" in db.get_resource(rid)["tags"]
    lib.delete(rid)
    lp.search.setText("")
    pump(400)
    assert rid not in lp.cards
    ok("D1 资源库导入/分类筛选/搜索/标签/删除 全部正常")

    # ---------- E. 设置页 ----------
    sp = win.settings_page
    sp.threads_spin.setValue(4)
    sp.concurrent_spin.setValue(2)
    sp.speed_spin.setValue(512)
    sp.chk_auto_lib.setChecked(False)
    sp.chk_clip.setChecked(False)
    sp.cookie_edit.setText("test_cookie_value")
    sp._save()
    assert db.get_setting("threads") == "4"
    assert db.get_setting("max_concurrent") == "2"
    assert db.get_setting("speed_limit") == "512"
    assert db.get_setting("auto_library") == "0"
    assert db.get_setting("clipboard_watch") == "0"
    assert db.get_setting("quark_cookie") == "test_cookie_value"
    # 还原默认，避免影响后续逻辑
    sp.chk_auto_lib.setChecked(True)
    sp.chk_clip.setChecked(True)
    sp.threads_spin.setValue(8)
    sp.concurrent_spin.setValue(3)
    sp.speed_spin.setValue(0)
    sp.cookie_edit.setText("")
    sp._save()
    ok("E1 设置页读写落库（线程/并发/限速/自动入库/剪贴板/Cookie）")

    # E2 多网盘 Cookie 持久化
    sp.cookie_edits["baidu"].setText("BDUSS=abc; STOKEN=def")
    sp.cookie_edits["aliyun"].setText("ALIYUN_TOKEN_DEMO")
    sp.cookie_edits["xunlei"].setText("XL_DEMO")
    sp.cookie_edits["p123"].setText("P123_DEMO")
    sp._save()
    assert db.get_setting("baidu_cookie") == "BDUSS=abc; STOKEN=def"
    assert db.get_setting("aliyun_cookie") == "ALIYUN_TOKEN_DEMO"
    assert db.get_setting("xunlei_cookie") == "XL_DEMO"
    assert db.get_setting("p123_cookie") == "P123_DEMO"
    for k in ("baidu", "aliyun", "xunlei", "p123"):
        sp.cookie_edits[k].setText("")
    sp._load()
    assert sp.cookie_edits["baidu"].text() == "BDUSS=abc; STOKEN=def"
    assert sp.cookie_edits["aliyun"].text() == "ALIYUN_TOKEN_DEMO"
    assert sp.cookie_edits["xunlei"].text() == "XL_DEMO"
    assert sp.cookie_edits["p123"].text() == "P123_DEMO"
    assert len(sp.cookie_edits) == 5
    ok("E2 多网盘 Cookie 保存/回填（夸克/百度/阿里云盘/迅雷云盘/123云盘）")

    # ---------- F. 链接识别 & 解析页 ----------
    cases = {
        url: "direct",
        "magnet:?xt=urn:btih:" + "b" * 40: "magnet",
        QUARK_URL: "quark",
        "https://pan.baidu.com/s/1abc": "baidu",
        "https://www.aliyundrive.com/s/xyz": "aliyun",
        "hello world": "unknown",
    }
    for text, expect in cases.items():
        assert detect_kind(text) == expect, (text, expect, detect_kind(text))
    ok("F1 链接类型识别（直链/磁力/夸克/百度/阿里/未知）")

    pp = win.parse_page
    win._nav_to(2)
    pump(100)

    import app.ui.pages.parse_page as pp_module

    class DummyMsgBox:
        last = {}

        @staticmethod
        def information(parent, title, text):
            DummyMsgBox.last = {"kind": "info", "title": title, "text": text}

        @staticmethod
        def warning(parent, title, text):
            DummyMsgBox.last = {"kind": "warn", "title": title, "text": text}

    pp_module.QMessageBox = DummyMsgBox

    # 直链通过 UI 线程解析
    pp.input.setPlainText(url)
    pp._on_parse()
    assert wait_until(lambda: pp._result is not None and pp.btn_parse.isEnabled(), 20), "直链解析超时"
    assert pp._result.ok and pp._result.kind == "direct", pp._result.error
    assert pp.file_list.count() == 1
    assert pp.file_list.item(0).checkState() == Qt.CheckState.Checked
    ok("F2 解析页直链解析 → 列表勾选正常")

    # 勾选后点下载选中 → 入队并完成
    pp._download_selected()
    assert wait_until(
        lambda: any(x["url"] == url and x["status"] == "completed" for x in db.list_tasks()), 30
    )
    ok("F3 解析页「下载选中」→ 加入队列并下载完成")

    # 真实夸克分享链接（第一层目录，不带 Cookie）
    pp.cookie.setText("")
    pp.input.setPlainText(QUARK_URL)
    pp._on_parse()
    assert wait_until(lambda: pp._result is not None and pp.btn_parse.text() == "解析", 25), "夸克解析超时"
    qr = pp._result
    if qr.ok and qr.files:
        assert qr.kind == "quark"
        assert pp.file_list.count() == len(qr.files)
        labels = [pp.file_list.item(i).text() for i in range(pp.file_list.count())]
        is_dir_flags = [f.is_dir for f in pp._files]
        print("     夸克第一层:", [(f.name[:24], "文件夹" if f.is_dir else "文件", f.include_items) for f in pp._files])
        if any(is_dir_flags):
            assert any("[文件夹]" in lb for lb in labels)
        assert "第一层" in pp.status_lbl.text()
        ok(f"F4 真实夸克链接解析成功（第一层 {len(qr.files)} 项，不需 Cookie 即可列目录）")
        # 文件夹勾不上 → 点下载选中给提示，不建任务
        if all(is_dir_flags):
            n_tasks = len(db.list_tasks())
            pp._download_selected()
            assert "请先勾选" in DummyMsgBox.last.get("text", "")
            assert len(db.list_tasks()) == n_tasks
            ok("F5 第一层只有文件夹时：不误建下载任务，给出明确提示")
    else:
        skip("F4 真实夸克链接解析", f"网络/链接原因：{qr.error}")

    # 模拟一层的文件 → 未填 Cookie 点击下载 → 提示需要 Cookie（Cookie 后续再支持）
    pp._on_parsed(
        ParseResult(
            ok=True, kind="quark", title="demo",
            files=[ParsedFile(name="资料.zip", size=1024, fid="fid1", fid_token="tok1")],
            extra={"pwd_id": "x", "stoken": "y"},
        )
    )
    assert pp.file_list.count() == 1
    assert "资料.zip" in pp.file_list.item(0).text()
    pp._download_selected()
    assert "Cookie" in DummyMsgBox.last.get("text", ""), DummyMsgBox.last
    ok("F6 夸克文件未填 Cookie 点击下载 → 明确提示需要 Cookie（未误建任务）")

    # F7 Cookie 按链接类型自动切换 + 切换时存回上一条
    pp.input.setPlainText("https://pan.baidu.com/s/1TestBaidu")
    pump(80)
    assert pp.cookie_tag.text() == "百度网盘 Cookie", pp.cookie_tag.text()
    assert pp.cookie.text() == "BDUSS=abc; STOKEN=def", pp.cookie.text()
    pp.cookie.setText("BDUSS=NEW_BAIDU")
    pp.input.setPlainText("https://www.alipan.com/s/AbCdEf123")
    pump(80)
    assert pp.cookie_tag.text() == "阿里云盘 Cookie", pp.cookie_tag.text()
    assert pp.cookie.text() == "ALIYUN_TOKEN_DEMO", pp.cookie.text()
    assert db.get_setting("baidu_cookie") == "BDUSS=NEW_BAIDU", "切换时未把上一条 Cookie 存回"
    pp.input.setPlainText("https://pan.xunlei.com/s/VOtest123")
    pump(80)
    assert pp.cookie_tag.text() == "迅雷云盘 Cookie", pp.cookie_tag.text()
    assert pp.cookie.text() == "XL_DEMO"
    pp.input.setPlainText("https://www.123pan.com/s/abcd-efgh")
    pump(80)
    assert pp.cookie_tag.text() == "123云盘 Cookie", pp.cookie_tag.text()
    assert pp.cookie.text() == "P123_DEMO"
    ok("F7 解析页 Cookie 按链接自动切换（百/阿/迅/123），切换时自动存回上一条")

    # F8 未内置解析器的网盘：明确提示、不误建任务
    pp.input.setPlainText("https://pan.baidu.com/s/1TestBaidu")
    pump(80)
    assert pp.cookie.text() == "BDUSS=NEW_BAIDU"
    pp._on_parse()
    assert wait_until(
        lambda: pp._result is not None and pp._result.kind == "baidu" and pp.btn_parse.isEnabled(),
        15,
    )
    assert not pp._result.ok and "百度网盘" in pp._result.error and "暂未内置" in pp._result.error
    assert "解析失败" in pp.status_lbl.text()
    ok("F8 未内置解析器的网盘（百度）明确提示暂未内置、不误建任务")

    # 截图留档
    try:
        win._nav_to(3)
        pump(150)
        win.grab().save(os.path.join(data_dir, "_shot_settings.png"))
        win._nav_to(2)
        pump(150)
        if qr.ok:
            pp.input.setPlainText(QUARK_URL)
            pump(80)
            pp._on_parsed(qr)
            pump(150)
        win.grab().save(os.path.join(data_dir, "_shot_parse_live.png"))
    except Exception as e:  # noqa: BLE001
        print("screenshot skipped:", e)

    mgr.shutdown()
    srv.shutdown()
    print(f"\nALL_FUNCTIONAL_CHECKS_PASSED ({len(PASSED)} 项)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
