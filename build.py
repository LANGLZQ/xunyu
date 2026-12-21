#!/usr/bin/env python3
"""打包成双击就能用的软件（PyInstaller）。Windows 产出 dist/xunyu.exe。"""
import subprocess, sys
def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cmd = [sys.executable, "-m", "PyInstaller", "--onefile", "--windowed",
           "--name", "xunyu", "--collect-all", "PySide6",
           "--hidden-import", "libtorrent", "main.py"]
    print("Running:", " ".join(cmd))
    return subprocess.call(cmd)
if __name__ == "__main__":
    raise SystemExit(main())
