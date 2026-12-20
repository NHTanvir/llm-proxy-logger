"""SQLite in WAL mode behind a writer thread. A full queue, a locked file or a bad row is counted, never raised into a request."""

from __future__ import annotations

import os
import queue
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, upstream TEXT, method TEXT, path TEXT, model TEXT, status INTEGER,
  stream INTEGER, ms INTEGER, ttfb_ms INTEGER, in_tokens INTEGER, out_tokens INTEGER, cached_tokens INTEGER, cost_usd REAL,
  session TEXT, tags_json TEXT, req_body TEXT, res_body TEXT, truncated INTEGER DEFAULT 0, error TEXT);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS idx_requests_model ON requests(model);
CREATE INDEX IF NOT EXISTS idx_requests_session ON requests(session);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
INSERT OR IGNORE INTO meta VALUES ('schema_version', '1');
"""
COLUMNS = (
    "ts",
    "upstream",
    "method",
    "path",
    "model",
    "status",
    "stream",
    "ms",
    "ttfb_ms",
    "in_tokens",
    "out_tokens",
    "cached_tokens",
    "cost_usd",
    "session",
    "tags_json",
    "req_body",
    "res_body",
    "truncated",
    "error",
)


def secure_create(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    if sys.platform != "win32":
        os.chmod(path, 0o600)


def connect(path: Path, read_only: bool = False) -> sqlite3.Connection:
    uri = f"file:{path}?mode=ro" if read_only else str(path)
    conn = sqlite3.connect(uri, uri=read_only, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


class Store:
    def __init__(self, path: Path, retain_days: int | None = None, maxsize: int = 10_000) -> None:
        self.path = path
        self.retain_days = retain_days
        self.q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize)
        self.errors = 0
        self.dropped = 0
        self.written = 0
        secure_create(path)
        init = connect(path)
        init.execute("PRAGMA journal_mode=WAL")
        init.executescript(SCHEMA)
        init.commit()
        init.close()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def add(self, row: dict[str, Any]) -> None:
        """Never blocks the caller: a full queue drops the record and counts it."""
        try:
            self.q.put_nowait(row)
        except queue.Full:
            self.dropped += 1

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        last_prune = 0.0
        while True:
            row = self.q.get()
            if row is None:
                break
            try:
                conn = conn or connect(self.path)
                conn.execute(
                    f"INSERT INTO requests ({','.join(COLUMNS)}) VALUES ({','.join('?' * len(COLUMNS))})",
                    [row.get(c) for c in COLUMNS],
                )
                conn.commit()
                self.written += 1
                if self.retain_days and time.time() - last_prune > 3600:
                    last_prune = time.time()
                    prune(conn, self.retain_days)
            except Exception:
                self.errors += 1
                conn = None
            finally:
                self.q.task_done()

    def flush(self, timeout: float = 5.0) -> None:
        end = time.time() + timeout
        while self.q.unfinished_tasks and time.time() < end:
            time.sleep(0.01)

    def close(self) -> None:
        self.flush()
        self.q.put(None)
        self.thread.join(timeout=5)


def prune(conn: sqlite3.Connection, retain_days: int, vacuum: bool = False) -> int:
    cur = conn.execute("DELETE FROM requests WHERE ts < ?", (time.time() - retain_days * 86400,))
    conn.commit()
    if vacuum:
        conn.execute("VACUUM")
    return cur.rowcount
