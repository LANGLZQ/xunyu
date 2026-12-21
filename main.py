r"""迅羽 · 启动入口.

双击 run.bat，或命令行执行：
    .venv\Scripts\python.exe main.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# 保证从任意工作目录启动都能找到 app 包
sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> None:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("缺少依赖 PySide6，请先运行 安装依赖.bat（或执行 pip install -r requirements.txt）")
        sys.exit(1)

    from app.core.db import Database
    from app.core.library import Library
    from app.core.manager import DownloadManager
    from app.ui.main_window import MainWindow
    from app.ui.theme import get_qss

    app = QApplication(sys.argv)
    app.setApplicationName("迅羽")
    app.setStyle("Fusion")
    app.setStyleSheet(get_qss())

    db = Database()
    library = Library(db)
    manager = DownloadManager(db, library)
    manager.startup_recover()

    win = MainWindow(db, library, manager)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
