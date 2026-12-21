from __future__ import annotations

import contextlib
import datetime as dt
import os
import sqlite3
import threading
from pathlib import Path
from typing import Iterator

from .domain import today_date


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    week_start_day INTEGER NOT NULL DEFAULT 1,
    auto_shelve_workdays INTEGER NOT NULL DEFAULT 7,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    notes_md TEXT NOT NULL DEFAULT '',
    links_json TEXT NOT NULL DEFAULT '[]',
    parent_id TEXT NULL REFERENCES items(id),
    color TEXT NULL,
    status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'done', 'shelved', 'deleted')),
    is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
    pool_sort_order REAL NOT NULL DEFAULT 0,
    tree_sort_order REAL NOT NULL DEFAULT 0,
    last_active_at TEXT NOT NULL,
    completed_date TEXT NULL,
    shelve_reason TEXT NULL CHECK (shelve_reason IS NULL OR shelve_reason IN ('manual', 'auto_7wd')),
    deleted_at TEXT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    plan_date TEXT NOT NULL,
    is_done INTEGER NOT NULL DEFAULT 0 CHECK (is_done IN (0, 1)),
    sort_order REAL NOT NULL DEFAULT 0,
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_schedules_unique_active
    ON schedules(item_id, plan_date)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_schedules_plan_date
    ON schedules(plan_date)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_schedules_item_id
    ON schedules(item_id);

CREATE INDEX IF NOT EXISTS idx_items_status_pin_sort
    ON items(status, is_pinned DESC, pool_sort_order DESC);

CREATE INDEX IF NOT EXISTS idx_items_parent_tree_sort
    ON items(parent_id, tree_sort_order ASC);

CREATE TABLE IF NOT EXISTS tags (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_unique_active_name
    ON tags(LOWER(name))
    WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS item_tags (
    item_id TEXT NOT NULL REFERENCES items(id),
    tag_id TEXT NOT NULL REFERENCES tags(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY (item_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_item_tags_tag_id
    ON item_tags(tag_id);

CREATE TABLE IF NOT EXISTS weekly_goals (
    week_start_date TEXT PRIMARY KEY,
    content TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, db_path: Path, snapshots_dir: Path, snapshot_keep_days: int = 14):
        self.db_path = Path(db_path)
        self.snapshots_dir = Path(snapshots_dir)
        self.snapshot_keep_days = max(1, snapshot_keep_days)
        self._lock = threading.RLock()
        self._last_snapshot_day: str | None = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
                # Idempotent migration for existing SQLite databases missing schedules.sort_order
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(schedules)").fetchall()}
                if "sort_order" not in cols:
                    conn.execute("ALTER TABLE schedules ADD COLUMN sort_order REAL NOT NULL DEFAULT 0;")
                now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
                conn.execute(
                    """
                    INSERT OR IGNORE INTO settings (id, timezone, week_start_day, auto_shelve_workdays, updated_at)
                    VALUES (1, 'Asia/Shanghai', 1, 7, ?)
                    """,
                    (now,),
                )
            finally:
                conn.close()

    @contextlib.contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
            finally:
                conn.close()

    @contextlib.contextmanager
    def write_transaction(self, tz_name: str = "Asia/Shanghai", create_snapshot: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if create_snapshot:
                self.ensure_daily_snapshot(tz_name=tz_name)
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def ensure_daily_snapshot(self, tz_name: str = "Asia/Shanghai", force: bool = False) -> Path | None:
        """Create one hot SQLite backup per local day on first write, pruning old snapshots."""
        with self._lock:
            day_str = today_date(tz_name).isoformat()
            target = self.snapshots_dir / f"calendar_{day_str}.sqlite"
            if not force and (self._last_snapshot_day == day_str or target.exists()):
                self._last_snapshot_day = day_str
                return target if target.exists() else None
            if not self.db_path.exists():
                return None

            tmp_target = self.snapshots_dir / f".calendar_{day_str}.sqlite.tmp"
            src = self._connect()
            dst = sqlite3.connect(str(tmp_target))
            try:
                src.backup(dst)
                dst.commit()
            finally:
                dst.close()
                src.close()

            os.replace(tmp_target, target)
            self._last_snapshot_day = day_str
            self._prune_old_snapshots()
            return target

    def _prune_old_snapshots(self) -> None:
        files = sorted(self.snapshots_dir.glob("calendar_*.sqlite"))
        excess = len(files) - self.snapshot_keep_days
        for old in files[: max(0, excess)]:
            try:
                old.unlink()
            except OSError:
                pass

    def list_snapshots(self) -> list[dict[str, object]]:
        with self._lock:
            files = sorted(self.snapshots_dir.glob("calendar_*.sqlite"), reverse=True)
            result: list[dict[str, object]] = []
            for p in files:
                stat = p.stat()
                date_part = p.stem.replace("calendar_", "")
                result.append(
                    {
                        "filename": p.name,
                        "date": date_part,
                        "size_bytes": stat.st_size,
                        "modified_at": dt.datetime.fromtimestamp(stat.st_mtime, tz=dt.timezone.utc)
                        .replace(microsecond=0)
                        .isoformat(),
                    }
                )
            return result
