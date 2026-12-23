r"""迅羽 · 启动入口.

双击 run.bat，或命令行执行：
    .venv\Scripts\python.exe main.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# 保证从任意工作目录启动都能找到 app 包
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _safe_port(value) -> int:
    try:
        port = int(value)
        return port if 0 < port < 65536 else 18080
    except (TypeError, ValueError):
        return 18080


def main() -> None:
    # v1.7 命令行（学 yt-dlp）：带 -F/-f/--playlist 等参数时不启动 GUI，
    # 也不需要 PySide6；无参数双击仍是原来的图形界面。
    if len(sys.argv) > 1:
        from app.cli import is_cli_invocation, main as cli_main
        if is_cli_invocation(sys.argv[1:]):
            sys.exit(cli_main(sys.argv[1:]))
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("缺少依赖 PySide6，请先运行 安装依赖.bat（或执行 pip install -r requirements.txt）")
        sys.exit(1)

    from app.core.db import Database
    from app.core.library import Library
    from app.core.manager import DownloadManager
    from app.ui.main_window import MainWindow
    from app.ui.theme import get_qss, resolve_mode

    app = QApplication(sys.argv)
    app.setApplicationName("迅羽")
    app.setStyle("Fusion")
    app.setStyleSheet(get_qss("light"))  # 主窗口按设置/系统主题再切换

    db = Database()
    library = Library(db)
    manager = DownloadManager(db, library)
    manager.startup_recover()

    # 本地接口（浏览器接管，只监听 127.0.0.1）
    if db.get_setting("local_api", "1") == "1":
        try:
            from app.core.link_parser import task_kind_for_url
            from app.core.local_api import LocalApi
            api = LocalApi(
                add_task=lambda url, name: manager.add_task(
                    url, name=name, kind=task_kind_for_url(url)),
                list_tasks=db.list_tasks,
                port=_safe_port(db.get_setting("local_api_port", "18080")),
                token=db.get_setting("local_api_token", ""),
            )
            print(f"迅羽本地接口已启动：{api.url}（POST /api/add）")
            api.start()
        except Exception as e:  # noqa: BLE001
            print(f"本地接口启动失败（不影响下载）：{e}")

    win = MainWindow(db, library, manager)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
