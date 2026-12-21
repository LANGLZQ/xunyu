"""本地资源库：扫描/导入文件、自动分类、标签、检索."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from app.config import category_for
from app.core.db import Database

SCAN_EXT_IGNORE = {".tmp", ".part", ".xypart", ".xymeta", ".crdownload", ".download", ".xy"}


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

    def import_file(self, path: str | Path) -> Optional[int]:
        p = Path(path)
        if not p.is_file():
            return None
        info = self._scan_one(p)
        if not info:
            return None
        return self.db.add_resource(
            info["path"], info["name"], info["ext"], info["category"], info["size"]
        )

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
