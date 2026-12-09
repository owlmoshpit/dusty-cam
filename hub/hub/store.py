"""Frame spool: the local disk staging area between a camera's POST and the object store.

Design constraint that drives everything here: the camera is at-least-once and deletes its only
copy of a frame the moment it sees a 2xx (`gamespool.py:134-190`). So

  * a 2xx must mean the bytes are durably on hub disk, and
  * a duplicate must be reported as success, or the camera keeps retrying forever, but
  * "duplicate" must be decided on the **body hash**, never on `(camera, ts, seq)` — `seq` is
    per-boot and `ts` is untrusted, so two different frames can share both.

The upload to object storage happens on a background thread (Phase 1). Nothing slow sits in front
of the camera's 200: it is TLS-handshake-bound at 1.7-2.4 s per file already.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
from pathlib import Path

MAX_BODY = 25 * 1024 * 1024        # matches the Caddy request_body cap
SPOOL_CAP_BYTES = 1 * 1024 * 1024 * 1024   # hosts can be short of disk; stay bounded
HOT_KEEP_PER_CAMERA = 200          # newest N kept on local disk as a UI cache after upload


class SpoolFull(Exception):
    """Local spool is over cap and nothing is evictable yet -> answer 503, never 4xx."""


class TooLarge(Exception):
    """Body exceeded MAX_BODY -> 413."""


class Spool:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def camera_dir(self, camera: str) -> Path:
        d = self.root / camera
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path_for(self, camera: str, sha: str) -> Path:
        return self.camera_dir(camera) / f"{sha}.jpg"

    def usage_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def write_stream(self, camera: str, chunks) -> tuple[str, int, Path]:
        """Stream `chunks` to a temp file, hashing as we go; then move into place under its sha.

        Returns (sha256_hex, nbytes, final_path). Hashing costs nothing next to the TLS handshake
        the camera already paid for, and it is what makes dedupe correct.
        """
        d = self.camera_dir(camera)
        h = hashlib.sha256()
        n = 0
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                for chunk in chunks:
                    if not chunk:
                        continue
                    n += len(chunk)
                    if n > MAX_BODY:
                        raise TooLarge(f"{n} bytes")
                    h.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            sha = h.hexdigest()
            final = self.path_for(camera, sha)
            os.replace(tmp, final)
            return sha, n, final
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def evict(self, conn: sqlite3.Connection) -> int:
        """Drop local copies of already-uploaded frames, oldest first, past the hot-cache window.

        Only ever removes files whose rows say `state = 'uploaded'`, so a frame that has not
        reached object storage is never lost to eviction.
        """
        freed = 0
        rows = conn.execute(
            """
            SELECT id, camera, sha256 FROM frames
             WHERE state = 'uploaded'
               AND id NOT IN (
                   SELECT id FROM (
                       SELECT id, ROW_NUMBER() OVER (
                           PARTITION BY camera ORDER BY received_at DESC
                       ) AS rn FROM frames WHERE state = 'uploaded'
                   ) WHERE rn <= ?
               )
             ORDER BY received_at ASC
            """,
            (HOT_KEEP_PER_CAMERA,),
        ).fetchall()
        for r in rows:
            p = self.path_for(r["camera"], r["sha256"])
            if p.exists():
                freed += p.stat().st_size
                p.unlink()
                conn.execute("UPDATE frames SET state = 'evicted' WHERE id = ?", (r["id"],))
        return freed

    def check_capacity(self, conn: sqlite3.Connection) -> None:
        """Raise SpoolFull if we are over cap and eviction cannot help."""
        if self.usage_bytes() <= SPOOL_CAP_BYTES:
            return
        self.evict(conn)
        if self.usage_bytes() > SPOOL_CAP_BYTES:
            raise SpoolFull(f"{self.usage_bytes()} > {SPOOL_CAP_BYTES}")


def record_frame(
    conn: sqlite3.Connection,
    camera: str,
    kind: str,
    sha: str,
    nbytes: int,
    meta: dict | None,
    meta_raw: str | None,
    received_at: float | None = None,
) -> tuple[int, bool]:
    """Insert a frame row. Returns (row_id, is_duplicate).

    A duplicate is NOT an error: the camera is at-least-once by design, and it needs a 2xx to free
    the file. We simply do not store a second row.
    """
    received_at = received_at if received_at is not None else time.time()
    existing = conn.execute(
        "SELECT id FROM frames WHERE camera = ? AND sha256 = ?", (camera, sha)
    ).fetchone()
    if existing:
        return existing["id"], True

    m = meta or {}

    def num(key):
        v = m.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    import json as _json

    cur = conn.execute(
        """
        INSERT INTO frames (camera, kind, ts, received_at, seq, sha256, bytes, w, h, why, score,
                            det, meta, meta_raw, state, contract_v)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'local', ?)
        """,
        (
            camera,
            kind,
            num("ts"),
            received_at,
            num("seq"),
            sha,
            nbytes,
            num("w"),
            num("h"),
            m.get("why") if isinstance(m.get("why"), str) else None,
            num("score"),
            _json.dumps(m["det"]) if isinstance(m.get("det"), (list, dict)) else None,
            _json.dumps(m, sort_keys=True) if meta is not None else None,
            meta_raw,
            2 if "score" in m or "clock" in m else 1,
        ),
    )
    return int(cur.lastrowid), False
