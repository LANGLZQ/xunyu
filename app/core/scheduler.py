"""计划任务/流量模式（学 FDM/XDM）：下载时段、限速时段、完成自动关机.

纯逻辑模块，不依赖 Qt，可单测。时间窗格式 "HH:MM-HH:MM"，支持跨夜
（如 23:00-07:00）；空字符串表示全天。
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, time

_WINDOW_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")


def parse_window(text: str):
    """解析 "23:00-07:00" → (time, time)；无效/空返回 None（全天）。"""
    m = _WINDOW_RE.match((text or "").strip())
    if not m:
        return None
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        return None
    return time(h1, m1), time(h2, m2)


def in_window(window_text: str, now: datetime | None = None) -> bool:
    """当前时刻是否在时间窗内；空/无效窗 = 全天 True。"""
    win = parse_window(window_text)
    if win is None:
        return True
    start, end = win
    cur = (now or datetime.now()).time()
    if start == end:
        return True
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end  # 跨夜


def effective_speed_limit(base_kbps: int, slow_window: str,
                          slow_kbps: int, now: datetime | None = None) -> int:
    """流量模式：慢速时段内用 slow_kbps，否则用基础限速。"""
    if slow_window and parse_window(slow_window) and in_window(slow_window, now):
        return max(0, int(slow_kbps))
    return max(0, int(base_kbps))


def downloads_allowed(download_window: str, now: datetime | None = None) -> bool:
    """计划任务：只在下载时段内启动新任务。"""
    return in_window(download_window, now)


def shutdown_command(action: str) -> list[str] | None:
    """完成自动关机/休眠的系统命令；action: shutdown/sleep/none。"""
    if action not in ("shutdown", "sleep"):
        return None
    if sys.platform.startswith("win"):
        return (["shutdown", "/s", "/t", "60"] if action == "shutdown"
                else ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
    if sys.platform == "darwin":
        return (["osascript", "-e", 'tell app "System Events" to shut down']
                if action == "shutdown" else ["pmset", "sleepnow"])
    return (["systemctl", "poweroff"] if action == "shutdown"
            else ["systemctl", "suspend"])


def run_shutdown(action: str, runner=subprocess.run) -> bool:
    cmd = shutdown_command(action)
    if not cmd:
        return False
    runner(cmd, check=False)
    return True
