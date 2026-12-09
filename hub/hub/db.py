"""SQLite access for dustycam-hub.

Single-writer, WAL, 5 s busy timeout. The hub is one uvicorn process with sync route handlers
running in the threadpool, so a connection is held per thread and writes serialize on SQLite's
own lock. Blob bytes are written to the spool *outside* any transaction — a camera is
TLS-handshake-bound at 1.7-2.4 s per file and nothing slow belongs in front of its 200.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"

_local = threading.local()
_db_path: Path | None = None


def configure(path: str | Path) -> None:
    """Point the process at a database file. Call once at startup, before connect()."""
    global _db_path
    _db_path = Path(path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)


def _connect_raw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect() -> sqlite3.Connection:
    """The calling thread's connection, opened on first use.

    If configure() has since been pointed at a different file, the stale connection is closed and
    reopened. Without that, a second init() in the same thread silently keeps serving the first
    database — which makes per-test isolation quietly fail rather than error.
    """
    if _db_path is None:
        raise RuntimeError("db.configure(path) must be called before connect()")
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) != _db_path:
        conn.close()
        conn = None
    if conn is None:
        conn = _local.conn = _connect_raw(_db_path)
        _local.path = _db_path
    return conn


def close() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection | None = None) -> int:
    """Apply any migration whose number is above the DB's user_version.

    Files are hub/migrations/NNNN_name.sql and each one sets its own `PRAGMA user_version`
    as its last statement, so the version and the schema move together inside one script.
    Returns the resulting user_version.
    """
    conn = conn or connect()
    have = _user_version(conn)
    for path in sorted(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        want = int(path.name[:4])
        if want <= have:
            continue
        sql = path.read_text()
        conn.execute("BEGIN")
        try:
            conn.executescript(sql)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        # executescript() commits implicitly; PRAGMA user_version inside the script is what
        # advances the version, so verify rather than assume.
        got = _user_version(conn)
        if got != want:
            raise RuntimeError(f"{path.name} left user_version at {got}, expected {want}")
        have = got
    return have


def init(path: str | Path) -> sqlite3.Connection:
    """configure() + connect() + migrate(), for startup and for tests."""
    configure(path)
    conn = connect()
    migrate(conn)
    return conn
