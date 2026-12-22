"""SQLite 数据访问层（线程安全，单连接 + 全局锁）."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from typing import Any, Optional

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    url         TEXT    NOT NULL,
    name        TEXT    NOT NULL DEFAULT '',
    save_dir    TEXT    NOT NULL DEFAULT '',
    file_path   TEXT    NOT NULL DEFAULT '',
    total_size  INTEGER NOT NULL DEFAULT 0,
    downloaded  INTEGER NOT NULL DEFAULT 0,
    status      TEXT    NOT NULL DEFAULT 'queued',
    kind        TEXT    NOT NULL DEFAULT 'http',
    error       TEXT    NOT NULL DEFAULT '',
    speed       REAL    NOT NULL DEFAULT 0,
    added_at    TEXT    NOT NULL,
    completed_at TEXT   NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS resources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    ext         TEXT    NOT NULL DEFAULT '',
    category    TEXT    NOT NULL DEFAULT '其他',
    size        INTEGER NOT NULL DEFAULT 0,
    tags        TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Optional[str] = None):
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.path = str(path or config.DB_PATH)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()
            self._seed_settings()

    def _migrate(self) -> None:
        """轻量迁移：为旧库补齐新增列."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tasks)")}
        if "speed" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN speed REAL NOT NULL DEFAULT 0")
        if "priority" not in cols:  # v1.2 任务优先级（学 FDM/IDM）
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
        # v1.5 下载笔记：任务备注/标签 + 凭据箱引用（密码本身不进任务表）
        if "note" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if "tags" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
        if "credential_host" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN credential_host TEXT NOT NULL DEFAULT ''")
        # v1.6 单任务限速 + 校验和（期望值/已验证实际值）
        if "speed_limit_kbps" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN speed_limit_kbps INTEGER NOT NULL DEFAULT 0")
        if "expected_sha256" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN expected_sha256 TEXT NOT NULL DEFAULT ''")
        if "sha256" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN sha256 TEXT NOT NULL DEFAULT ''")

    # ---------- settings ----------
    def _seed_settings(self) -> None:
        cur = self._conn.execute("SELECT key FROM settings")
        have = {r["key"] for r in cur.fetchall()}
        for k, v in config.DEFAULT_SETTINGS.items():
            if k not in have:
                self._conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?)", (k, v)
                )
        self._conn.commit()

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def all_settings(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}

    # ---------- tasks ----------
    def add_task(
        self,
        url: str,
        name: str = "",
        save_dir: str = "",
        kind: str = "http",
        total_size: int = 0,
        status: str = "queued",
        priority: int = 0,
        note: str = "",
        tags: str = "",
        credential_host: str = "",
        speed_limit_kbps: int = 0,
        expected_sha256: str = "",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO tasks(url, name, save_dir, kind, total_size, status, added_at, priority, note, tags, credential_host, speed_limit_kbps, expected_sha256) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (url, name, save_dir, kind, total_size, status, now_iso(),
                 int(priority), note, tags, credential_host,
                 max(0, int(speed_limit_kbps)), expected_sha256),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    _TASK_COLS = {"url", "name", "save_dir", "file_path", "total_size",
                  "downloaded", "status", "kind", "error", "speed", "priority",
                  "added_at", "completed_at", "note", "tags", "credential_host",
                  "speed_limit_kbps", "expected_sha256", "sha256"}
    _RES_COLS = {"path", "name", "ext", "category", "size", "tags", "note"}

    def update_task(self, task_id: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in self._TASK_COLS}
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [task_id]
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", vals)
            self._conn.commit()

    def get_task(self, task_id: int) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_tasks(self, status: Optional[str] = None,
                   keyword: str = "") -> list[dict]:
        """任务列表；keyword 匹配名称/链接/备注/标签（v1.5 下载笔记搜索）。"""
        sql = "SELECT * FROM tasks WHERE 1=1"
        args: list[Any] = []
        if status:
            sql += " AND status=?"
            args.append(status)
        if keyword:
            like = "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            sql += (" AND (name LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\'"
                    " OR note LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')")
            args += [like, like, like, like]
        sql += " ORDER BY priority DESC, id DESC" if status else " ORDER BY id DESC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def delete_task(self, task_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            self._conn.commit()

    # ---------- resources ----------
    def add_resource(
        self,
        path: str,
        name: str,
        ext: str,
        category: str,
        size: int,
        tags: str = "",
        note: str = "",
    ) -> Optional[int]:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "INSERT INTO resources(path, name, ext, category, size, tags, note, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                    (path, name, ext, category, size, tags, note, now_iso()),
                )
                self._conn.commit()
                return int(cur.lastrowid)
            except sqlite3.IntegrityError:
                return None

    def list_resources(
        self,
        keyword: str = "",
        category: str = "",
        tag: str = "",
    ) -> list[dict]:
        sql = "SELECT * FROM resources WHERE 1=1"
        args: list[Any] = []
        if category and category != "全部":
            sql += " AND category=?"
            args.append(category)
        if keyword:
            sql += " AND (name LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\' OR note LIKE ? ESCAPE '\\')"
            like = "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like, like, like]
        if tag:
            sql += " AND tags LIKE ?"
            args.append(f"%{tag}%")
        sql += " ORDER BY id DESC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def get_resource(self, rid: int) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resources WHERE id=?", (rid,)
            ).fetchone()
        return dict(row) if row else None

    def update_resource(self, rid: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in self._RES_COLS}
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [rid]
        with self._lock:
            self._conn.execute(f"UPDATE resources SET {cols} WHERE id=?", vals)
            self._conn.commit()

    def delete_resource(self, rid: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM resources WHERE id=?", (rid,))
            self._conn.commit()

    def get_resource_by_path(self, path: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resources WHERE path=?", (path,)
            ).fetchone()
        return dict(row) if row else None

    def resource_paths(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT path FROM resources").fetchall()
        return {r["path"] for r in rows}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
