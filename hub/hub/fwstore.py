"""Firmware artifact bytes.

Phase 0 keeps images on local disk, keyed by sha256. Phase 1 adds an object-store backend with the
same `read(row)` interface and a local cache, so nothing in the routes changes.
"""

from __future__ import annotations

from pathlib import Path


class LocalFirmwareStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, sha: str, ext: str) -> Path:
        return self.root / f"{sha}.{ext}"

    def put(self, sha: str, ext: str, blob: bytes) -> Path:
        p = self.path_for(sha, ext)
        p.write_bytes(blob)
        return p

    def read(self, row) -> bytes | None:
        """Bytes for a `firmware` row, or None if the artifact is missing.

        Missing bytes are a 503 in the route, not a 404: the row says the image exists, so this is
        a hub-side fault and the camera should retry rather than conclude there is no update.
        """
        p = self.path_for(row["sha256"], row["ext"])
        if not p.exists():
            return None
        return p.read_bytes()
