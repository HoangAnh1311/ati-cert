import json
import sqlite3
import threading
import time
from typing import Any, Callable, Optional

from . import config

_lock = threading.RLock()
_conn = sqlite3.connect(config.DATA_DIR / "gskt.db", check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")
_conn.execute("PRAGMA foreign_keys=ON")

_conn.executescript(
    """
    CREATE TABLE IF NOT EXISTS certificates (
        id TEXT PRIMARY KEY,
        data TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        exported_at REAL
    );
    CREATE TABLE IF NOT EXISTS images (
        id TEXT PRIMARY KEY,
        cert_id TEXT NOT NULL REFERENCES certificates(id) ON DELETE CASCADE,
        group_id TEXT NOT NULL,
        unit INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        filename TEXT,
        key_main TEXT,
        key_thumb TEXT,
        key_original TEXT,
        original_size INTEGER,
        taken_at REAL,
        status TEXT NOT NULL DEFAULT 'pending',
        ai TEXT,
        error TEXT,
        purged INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        UNIQUE (cert_id, sha256)
    );
    CREATE INDEX IF NOT EXISTS idx_images_cert ON images(cert_id);
    CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS review_devices (
        digest TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        browser TEXT UNIQUE,
        expires REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS review_device_expiry ON review_devices(expires);
    """
)
_columns = {r["name"] for r in _conn.execute("PRAGMA table_info(images)")}
if "attempt" not in _columns:
    _conn.execute("ALTER TABLE images ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0")
if "taken_src" not in _columns:
    _conn.execute("ALTER TABLE images ADD COLUMN taken_src TEXT")
if "updated_at" not in _columns:
    _conn.execute("ALTER TABLE images ADD COLUMN updated_at REAL")
    _conn.execute("UPDATE images SET updated_at=created_at")
if "content_sha" not in _columns:
    _conn.execute("ALTER TABLE images ADD COLUMN content_sha TEXT")
# cert-level photo pool (app.pool): group_id '' plus the assigned group ('' = not placed, '-' = no group) and its evidence
for _name, _type in (("pool_group", "TEXT"), ("pool_info", "TEXT"), ("pool_path", "TEXT"), ("pool_seq", "REAL")):
    if _name not in _columns:
        _conn.execute(f"ALTER TABLE images ADD COLUMN {_name} {_type}")
NOW_SQL = "((julianday('now') - 2440587.5) * 86400.0)"
# updated_at is maintained by triggers so every UPDATE (status, ai, key_main, purge…) is seen by `since` polling.
_conn.executescript(
    f"""
    CREATE INDEX IF NOT EXISTS idx_images_updated ON images(cert_id, updated_at);
    CREATE INDEX IF NOT EXISTS idx_images_content ON images(cert_id, content_sha);
    CREATE INDEX IF NOT EXISTS idx_images_status ON images(status);
    CREATE TABLE IF NOT EXISTS deleted_images (
        id TEXT PRIMARY KEY,
        cert_id TEXT NOT NULL,
        deleted_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_deleted_cert ON deleted_images(cert_id, deleted_at);
    CREATE TRIGGER IF NOT EXISTS images_touch_insert AFTER INSERT ON images WHEN NEW.updated_at IS NULL
    BEGIN UPDATE images SET updated_at={NOW_SQL} WHERE id=NEW.id; END;
    CREATE TRIGGER IF NOT EXISTS images_touch_update AFTER UPDATE ON images WHEN NEW.updated_at IS OLD.updated_at
    BEGIN UPDATE images SET updated_at={NOW_SQL} WHERE id=NEW.id; END;
    CREATE TRIGGER IF NOT EXISTS images_tombstone AFTER DELETE ON images
    BEGIN INSERT OR REPLACE INTO deleted_images(id, cert_id, deleted_at) VALUES(OLD.id, OLD.cert_id, {NOW_SQL}); END;
    """
)
_conn.commit()


def execute(sql: str, params: tuple = ()) -> int:
    with _lock:
        cursor = _conn.execute(sql, params)
        _conn.commit()
        return cursor.rowcount


def db_now() -> float:
    """SQLite's clock, the one the updated_at triggers use."""
    return query_one(f"SELECT {NOW_SQL} AS t")["t"]


def query(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return _conn.execute(sql, params).fetchall()


def query_one(sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
    with _lock:
        return _conn.execute(sql, params).fetchone()


def kv_get(key: str, default: Any = None) -> Any:
    row = query_one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(row["value"]) if row else default


def kv_set(key: str, value: Any) -> None:
    execute(
        "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def kv_update(key: str, update: Callable[[Any], Any], default: Any = None) -> Any:
    """Read-modify-write one kv entry atomically, also across processes (blue/green overlap during a deploy)."""
    with _lock:
        _conn.commit()
        _conn.execute("BEGIN IMMEDIATE")
        try:
            row = _conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            value = update(json.loads(row["value"]) if row else default)
            _conn.execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, json.dumps(value, ensure_ascii=False)))
            _conn.commit()
        except BaseException:
            _conn.rollback()
            raise
        return value


def image_to_dict(row: sqlite3.Row, lite: bool = False) -> dict:
    from . import verify
    ai = verify.stored_photo(json.loads(row["ai"])) if row["ai"] else None
    if lite and ai:
        ai["has_text"] = bool(ai.pop("text", ""))
    from . import pool

    group_id, ai, pool_view = pool.effective(row, ai)
    out = {
        "id": row["id"],
        "group_id": group_id,
        "unit": row["unit"],
        "sha256": row["sha256"],
        "filename": row["filename"],
        "has_original": bool(row["key_original"]),
        "has_main": bool(row["key_main"]),
        "original_size": row["original_size"],
        "taken_at": row["taken_at"],
        "taken_src": row["taken_src"],
        "status": row["status"],
        "attempt": row["attempt"],
        "ai": ai,
        "error": row["error"],
        "purged": bool(row["purged"]),
        "created_at": row["created_at"],
    }
    if pool_view is not None:
        out["pool"] = pool_view
    return out


def now() -> float:
    return time.time()
