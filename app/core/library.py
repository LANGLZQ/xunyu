"""本地资源库：扫描/导入文件、自动分类、标签、检索."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from app.config import category_for
from app.core.db import Database

SCAN_EXT_IGNORE = {".tmp", ".part", ".xypart", ".xymeta", ".crdownload", ".download", ".xy"}

# v1.5 截图/图片收藏：按文件头识别图片类型，不信扩展名
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}


def detect_image_ext(data: bytes) -> str:
    """按魔数判断图片格式，返回扩展名；不是图片返回空串。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:2] == b"BM":
        return ".bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


class Library:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _scan_one(p: Path) -> Optional[dict]:
        try:
            st = p.stat()
        except OSError:
            return None
        ext = p.suffix.lower()
        return {
            "path": str(p.resolve()),
            "name": p.name,
            "ext": ext,
            "category": category_for(ext),
            "size": int(st.st_size),
        }

    def import_file(self, path: str | Path, note: str = "",
                    tags: str = "") -> Optional[int]:
        """登记一个文件进资源库（原地引用，不复制）。

        已登记时返回 None（供批量导入计数），但会把传入的备注/标签
        补写进去——下载任务完成自动入库时，任务笔记由此流入资源库。
        """
        p = Path(path)
        if not p.is_file():
            return None
        info = self._scan_one(p)
        if not info:
            return None
        rid = self.db.add_resource(
            info["path"], info["name"], info["ext"], info["category"],
            info["size"], tags=tags, note=note)
        if rid is None and (note or tags):
            row = self.db.get_resource_by_path(info["path"])
            if row:
                fields = {}
                if note:
                    fields["note"] = note
                if tags:
                    fields["tags"] = tags
                self.db.update_resource(row["id"], **fields)
        return rid

    # ---------- v1.5 截图/图片收藏 ----------
    def screenshot_dir(self) -> Path:
        """截图收藏目录：下载目录下的「截图收藏」，用户找得到、能备份。"""
        base = self.db.get_setting("download_dir", "") or str(Path.home())
        d = Path(base) / "截图收藏"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def import_image_bytes(self, data: bytes, note: str = "",
                           tags: str = "截图",
                           name_hint: str = "") -> Optional[int]:
        """把图片字节（剪贴板截图等）存成文件并登记进资源库。

        同一张图（内容哈希相同）重复粘贴只保留一份，返回已有条目 id。
        不是图片数据返回 None，不落盘。
        """
        ext = detect_image_ext(data or b"")
        if not ext:
            return None
        digest = hashlib.sha256(data).hexdigest()[:8]
        dest_dir = self.screenshot_dir()
        for old in dest_dir.glob(f"*_{digest}{ext}"):
            row = self.db.get_resource_by_path(str(old.resolve()))
            if row:
                return int(row["id"])
            return self.import_file(old, note=note, tags=tags)
        stem = re.sub(r'[\\/:*?"<>|]', "_", Path(name_hint).stem).strip()[:40]
        if not stem:
            stem = "截图_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = dest_dir / f"{stem}_{digest}{ext}"
        dest.write_bytes(data)
        rid = self.import_file(dest, note=note, tags=tags)
        if rid is None:  # 极小概率同名已登记
            row = self.db.get_resource_by_path(str(dest.resolve()))
            return int(row["id"]) if row else None
        return rid

    def import_image_file(self, path: str | Path, note: str = "",
                          tags: str = "图片收藏") -> Optional[int]:
        """把一张图片文件复制进截图收藏目录并登记（原文件不动）。"""
        p = Path(path)
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            return None
        try:
            data = p.read_bytes()
        except OSError:
            return None
        return self.import_image_bytes(data, note=note, tags=tags,
                                       name_hint=p.name)

    def import_paths(self, paths: Iterable[str | Path]) -> int:
        """导入文件或递归导入目录，返回新增条数."""
        count = 0
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                for child in p.rglob("*"):
                    if child.is_file() and child.suffix.lower() not in SCAN_EXT_IGNORE:
                        if self.import_file(child) is not None:
                            count += 1
            elif p.is_file():
                if self.import_file(p) is not None:
                    count += 1
        return count

    def rescan(self) -> int:
        """重新扫描已登记路径：更新缺失文件、补全新文件."""
        added = 0
        for row in self.db.list_resources():
            p = Path(row["path"])
            if not p.is_file():
                self.db.delete_resource(row["id"])  # 清理已不存在的登记
                added += 1
                continue
            if p.is_file():
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if size != row["size"]:
                    self.db.update_resource(row["id"], size=size)
        return added

    def search(self, keyword: str = "", category: str = "", tag: str = "") -> list[dict]:
        return self.db.list_resources(keyword=keyword, category=category, tag=tag)

    def set_tags(self, rid: int, tags: str) -> None:
        tags = ",".join(t.strip() for t in tags.replace("，", ",").split(",") if t.strip())
        self.db.update_resource(rid, tags=tags)

    def set_note(self, rid: int, note: str) -> None:
        self.db.update_resource(rid, note=note)

    def batch_delete(self, rids: Iterable[int]) -> int:
        """批量删除登记（不删源文件），返回删除条数。"""
        n = 0
        for rid in rids:
            if self.db.get_resource(rid):
                self.db.delete_resource(rid)
                n += 1
        return n

    def batch_set_tags(self, rids: Iterable[int], tags: str) -> int:
        n = 0
        for rid in rids:
            if self.db.get_resource(rid):
                self.set_tags(rid, tags)
                n += 1
        return n

    def delete(self, rid: int) -> None:
        self.db.delete_resource(rid)

    def stats(self) -> dict:
        rows = self.db.list_resources()
        total_size = sum(r["size"] or 0 for r in rows)
        by_cat: dict[str, int] = {}
        for r in rows:
            by_cat[r["category"]] = by_cat.get(r["category"], 0) + 1
        return {"count": len(rows), "total_size": total_size, "by_category": by_cat}
