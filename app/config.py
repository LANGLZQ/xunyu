"""全局配置与路径定义."""
from __future__ import annotations

import sys
from pathlib import Path

# 项目根目录（xunyu/）；PyInstaller 打包后数据放 exe 同目录 data/
if getattr(sys, "frozen", False):
    ROOT_DIR = Path(sys.executable).resolve().parent
else:
    ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "xunyu.db"

# 默认下载目录：用户主目录下 Downloads/XunYu
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / "XunYu"

DEFAULT_SETTINGS = {
    "download_dir": str(DEFAULT_DOWNLOAD_DIR),
    "threads": "32",  # 单任务分片线程数（界面允许上限 32）
    "max_concurrent": "10",  # 最大同时下载任务数（界面允许上限 10）
    "speed_limit": "0",  # KB/s, 0 = 不限速
    "clipboard_watch": "1",
    # v1.5 剪贴板动作：prompt=横幅提示添加（默认，不打扰）/ auto=旧行为
    # （磁力/ed2k 自动建任务、网盘自动跳解析页，http/ftp 仍提示）
    "clipboard_action": "prompt",
    # v1.2 计划任务/流量模式（学 FDM/XDM）
    "download_window": "",        # 如 23:00-07:00，空=全天可下载
    "slow_window": "",            # 慢速时段，如 09:00-18:00
    "slow_speed_limit": "512",    # 慢速时段限速 KB/s
    "auto_shutdown": "none",      # none/shutdown/sleep 全部完成后的动作
    "auto_category_dir": "0",     # 按类型自动分文件夹（学 FDM/IDM）
    # v1.2 本地接口（学 FDM/IDM 浏览器接管，只监听 127.0.0.1）
    "local_api": "1",
    "local_api_port": "18080",
    "local_api_token": "",
    "auto_library": "1",
    # v1.4 界面主题 light/dark/system、ed2k 服务器（用户自备，每行 ip:port）
    "ui_theme": "system",
    # v1.6 托盘与通知（学 Motrix/qBittorrent）：完成/失败系统通知默认开，
    # 关闭窗口最小化到托盘默认关（不改变原有关闭习惯，用户自己开）
    "notify_on_complete": "1",
    "close_to_tray": "0",
    "task_sort": "added_desc",
    # v1.7 输出文件名模板（学 yt-dlp，媒体解析/播放列表入队时用）
    "output_template": "%(title)s.%(ext)s",
    "ed2k_servers": "",
    # 各网盘 Cookie（设置页可维护；解析页按链接类型自动匹配）
    "quark_cookie": "",
    "baidu_cookie": "",
    "aliyun_cookie": "",
    "xunlei_cookie": "",
    "p123_cookie": "",
    "ua": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
}

# 资源库分类（按扩展名）
CATEGORY_MAP = {
    "视频": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts", ".m4v", ".webm", ".rmvb"},
    "音频": {".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".wma", ".ape"},
    "图片": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg", ".psd"},
    "文档": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".epub", ".mobi", ".azw3"},
    "压缩包": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "程序": {".exe", ".msi", ".apk", ".dmg", ".deb", ".rpm", ".appimage"},
}


def category_for(ext: str) -> str:
    ext = ext.lower()
    for cat, exts in CATEGORY_MAP.items():
        if ext in exts:
            return cat
    return "其他"
