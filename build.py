#!/usr/bin/env python3
"""打包成双击就能用的软件（PyInstaller）。Windows 产出 dist/xunyu.exe。

v1.2 瘦身：迅羽只用 QtCore/QtGui/QtWidgets，不再 --collect-all PySide6
（那会把 WebEngine/3D/多媒体等几百 MB 无用模块全打进去，成品 257MB）。
依赖改用 PySide6-Essentials 并显式排除无用 Qt 模块。
"""
import subprocess
import sys

EXCLUDE_QT = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtSensors",
    "PySide6.QtPositioning", "PySide6.QtLocation", "PySide6.QtBluetooth",
    "PySide6.QtNfc", "PySide6.QtSerialPort", "PySide6.QtTest",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools",
    "tkinter", "unittest", "pydoc_data",
]


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cmd = [sys.executable, "-m", "PyInstaller", "--onefile", "--windowed",
           "--name", "xunyu", "--strip", "--hidden-import", "libtorrent"]
    for mod in EXCLUDE_QT:
        cmd += ["--exclude-module", mod]
    cmd.append("main.py")
    print("Running:", " ".join(cmd))
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
