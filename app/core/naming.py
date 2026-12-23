"""输出文件名模板（v1.7，学 yt-dlp / gallery-dl 的命名模板）。

只学「用占位符拼文件名」的思路，代码自写。支持的占位符（基础版）：
  %(title)s 标题、%(ext)s 扩展名（不带点）、%(id)s 标识、
  %(resolution)s 如 1920x1080、%(height)s / %(width)s、
  %(format_id)s 格式编号、%(playlist_index)s 播放列表序号
  （可用 %(playlist_index)03d 补零）、%(playlist_title)s、
  %(date)s 日期（YYYYMMDD）、%(uploader)s 来源/作者（有才填）。
%% 表示字面量 %。未知占位符替换为空，不报错、不留半截占位符。

安全：模板只生成「单个文件名」，不生成目录。渲染结果会清洗掉
路径分隔符与 .. 等穿越片段、Windows 非法字符与保留名，
最终文件永远落在用户选定的下载目录里。
"""
from __future__ import annotations

import re
from pathlib import Path

from app.utils import sanitize_filename

DEFAULT_TEMPLATE = "%(title)s.%(ext)s"
TEMPLATE_FIELDS = ("title", "ext", "id", "resolution", "height", "width",
                   "format_id", "playlist_index", "playlist_title",
                   "date", "uploader")

_FIELD_RE = re.compile(r"%\(([a-zA-Z_][a-zA-Z0-9_]*)\)(0?\d*[ds])")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}


def _format_value(value, spec: str) -> str:
    if value is None or value == "":
        return ""
    if spec.endswith("d"):
        try:
            num = int(value)
        except (TypeError, ValueError):
            return ""
        width = spec[:-1]
        if width.startswith("0") and width[1:].isdigit():
            return str(num).zfill(int(width[1:]))
        if width.isdigit():
            return str(num).rjust(int(width))
        return str(num)
    return str(value)


def render_template(template: str, fields: dict) -> str:
    """把模板渲染成原始字符串（尚未做文件名清洗）。"""
    tpl = (template or "").strip() or DEFAULT_TEMPLATE
    # %% 先占位保护，避免被当成字段解析
    tpl = tpl.replace("%%", "\x00")

    def _sub(m: re.Match) -> str:
        return _format_value((fields or {}).get(m.group(1), ""), m.group(2))

    out = _FIELD_RE.sub(_sub, tpl)
    return out.replace("\x00", "%")


def sanitize_output_name(name: str, default_stem: str = "未命名") -> str:
    """把任意字符串清洗成安全的单个文件名（防路径穿越）。

    - 路径分隔符 / 与 \\ 一律换成 _，.. 片段被拆掉，绝不产生子目录
    - 去掉盘符冒号、控制字符与 Windows 非法字符
    - Windows 保留名（CON/PRN/COM1…）加下划线前缀
    - 长度与首尾点/空格按 sanitize_filename 的既有规则处理
    """
    raw = str(name or "")
    raw = raw.replace("\x00", "")
    # 先按路径切分再拼回：../../etc/passwd → .._.._etc_passwd 再清点
    raw = re.sub(r"[/\\]+", "_", raw)
    raw = re.sub(r"^[a-zA-Z]:", "", raw)          # 盘符 C:
    raw = raw.replace("..", "_")                   # 穿越片段
    cleaned = sanitize_filename(raw, default=default_stem)
    stem = Path(cleaned).stem
    if stem.upper() in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def render_output_name(template: str, fields: dict,
                       default_ext: str = "") -> str:
    """渲染模板并清洗成安全文件名；缺扩展名时补 default_ext。"""
    fields = dict(fields or {})
    ext = str(fields.get("ext") or default_ext or "").strip().lstrip(".")
    if ext:
        fields.setdefault("ext", ext)
    name = sanitize_output_name(render_template(template, fields),
                                default_stem=str(fields.get("title")
                                                 or "未命名")[:60])
    if ext and Path(name).suffix.lower() != f".{ext.lower()}":
        # 模板没写 %(ext)s 或写错：尊重已有真实扩展名，只在无扩展名时补
        if not Path(name).suffix:
            name = f"{name}.{ext}"
    return name
