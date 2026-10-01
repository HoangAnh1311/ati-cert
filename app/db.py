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
    """
)
