"""The device contract: the only routes exposed on the public internet.

Four rules govern this file. Each one exists because the camera client is a hand-rolled raw-socket
HTTP client with no library behind it, and each failure is silent — the camera deletes data and
moves on. They are asserted by tests/rawclient.py, not by TestClient, because an HTTP library
papers over exactly the things that break real cameras.

  1. Dedupe on the body sha256. `seq` is per-boot and `ts` is untrusted, so `(camera, ts, seq)`
     collides across reboots and a false duplicate destroys a frame.
  2. Never answer 4xx for a frame we could store. A camera keeps a file on non-2xx and gives up
     after 5 consecutive failures, so one 400 on a malformed X-Meta becomes a permanent poison pill
     at the head of the drain. Malformed meta -> store the raw text, return 200.
     401 = auth only. 413 = oversize. 503 = spool full or unwritable.
  3. Always send Content-Length, never chunk. The client takes everything after the first blank
     line as the body, verbatim, and does not understand chunked encoding. So: Response /
     JSONResponse / PlainTextResponse only, never StreamingResponse — and no `encode` in Caddy.
  4. Every reply must actually close the connection. `uplink.py:126-131` recvs until the socket
     closes or 128 KiB, and never consults Content-Length to decide it is done. A keep-alive reply
     therefore hangs the camera until its 15 s timeout (`uplink.py:41`) on every GET — so rule 3 is
     necessary but not sufficient, and neither uvicorn nor Caddy may hold the socket open.
  5. `Date` must be present on a 200. MicroPython sets its RTC only from a 200 reply, so a camera
     whose config lookup 404s never learns the time. A registered camera with no config therefore
     gets 200 {"cfg": 0}, and 404 is reserved for genuinely unknown ids.
     (Starlette/uvicorn emits `date` on every response; we assert it rather than set it, so there
     is exactly one such header. The firmware's match is case-insensitive and stops at the first
     Date-shaped header — `uplink.py:134-136` — so emitting exactly one matters.)
     In this phase that 404 is unreachable over HTTP: anything that clears auth either had a
     `cameras` row already or was just auto-registered, and auto-registration seeds `config` at
     generation 0 in the same call. The branch stays because the admin and sensorhub-import paths
     (Phases 3-4) create `cameras` rows without seeding `config`, which makes it live, and because
     a config lookup must never 500 on a missing row. Its test monkeypatches auth to reach it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from .. import auth, store

router = APIRouter()

TELEMETRY_KEY_RE = re.compile(r"^[\w.-]+$")


def _spool(request: Request) -> store.Spool:
    return request.app.state.spool


def _db(request: Request) -> sqlite3.Connection:
    from .. import db

    return db.connect()


def _unauthorized() -> Response:
    return PlainTextResponse("unauthorized", status_code=401)


def _auth_or_denied(conn: sqlite3.Connection, camera: str, headers) -> Response | None:
    """None when the camera is authenticated, otherwise the response to return.

    A capacity refusal becomes 503, not 401: the token was good and our own cap stopped it, so the
    camera should retry rather than be told its secret is wrong.
    """
    try:
        auth.authenticate(conn, camera, headers)
    except auth.AuthError:
        return _unauthorized()
    except auth.CapacityError:
        return PlainTextResponse("at camera capacity", status_code=503)
    return None


def _parse_meta(raw: str | None) -> tuple[dict | None, str | None]:
    """Return (meta_dict, raw_text_if_unusable).

    Rule 2: a meta we cannot parse is not a client error. We keep the bytes and move on, so the
    frame is never lost and the camera never wedges on it.
    """
    if not raw:
        return None, None
    try:
        m = json.loads(raw)
    except (ValueError, TypeError):
        return None, raw
    if not isinstance(m, dict):
        return None, raw
    return m, None


def _note_contact(
    conn: sqlite3.Connection,
    camera: str,
    meta: dict | None,
    ip: str | None,
    now: float,
) -> None:
    """Record the contact, including clock skew when the camera told us its own time.

    Skew is (camera ts - hub now). It is the only way to see a camera whose RTC never got set, and
    it is why we store `received_at` separately from `ts` on every frame.
    """
    m = meta or {}
    cam_ts = m.get("ts")
    skew = None
    if isinstance(cam_ts, (int, float)) and not isinstance(cam_ts, bool) and cam_ts > 0:
        skew = float(cam_ts) - now
    conn.execute(
        """
        INSERT INTO contacts (camera, ts, mode, ip, clock_skew_s, cfg, fw, n_frames)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            camera,
            now,
            m.get("mode") if isinstance(m.get("mode"), str) else None,
            ip,
            skew,
            m.get("cfg") if isinstance(m.get("cfg"), int) else None,
            m.get("v") if isinstance(m.get("v"), str) else None,
        ),
    )


@router.post("/blob/{camera}/{kind}")
async def post_blob(camera: str, kind: str, request: Request) -> Response:
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied

    spool = _spool(request)
    try:
        spool.check_capacity(conn)
    except store.SpoolFull:
        # Deliberately 503, not 4xx: the camera must keep its copy and retry later.
        return PlainTextResponse("spool full", status_code=503)

    meta, meta_raw = _parse_meta(request.headers.get("x-meta"))

    try:
        sha, nbytes, _path = spool.write_stream(camera, [c async for c in request.stream()])
    except store.TooLarge:
        return PlainTextResponse("too large", status_code=413)
    except OSError:
        return PlainTextResponse("cannot write", status_code=503)

    now = time.time()
    row_id, dup = store.record_frame(conn, camera, kind, sha, nbytes, meta, meta_raw, now)
    if not dup:
        _note_contact(conn, camera, meta, request.client.host if request.client else None, now)

    # 200 on a duplicate too: the camera needs a 2xx to release the file, and the bytes are
    # already safely stored under this sha.
    return PlainTextResponse(f"{camera}/{sha}", status_code=200)


@router.post("/telemetry/{camera}")
async def post_telemetry(camera: str, request: Request) -> Response:
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied

    raw = await request.body()
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None

    if not isinstance(payload, dict):
        # Nothing storable, but still not the camera's fault in a way retrying fixes.
        return PlainTextResponse("ok", status_code=200)

    now = time.time()
    kept = 0
    for key, value in payload.items():
        if not isinstance(key, str) or not TELEMETRY_KEY_RE.match(key):
            continue
        # bool is an int subclass; exclude it explicitly, matching blobgate.py:207-209.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        conn.execute(
            "INSERT INTO telemetry (camera, ts, key, value) VALUES (?, ?, ?, ?)",
            (camera, now, key, float(value)),
        )
        kept += 1

    _note_contact(conn, camera, payload, request.client.host if request.client else None, now)
    return PlainTextResponse(f"ok {kept}", status_code=200)


@router.get("/config/{camera}")
def get_config(camera: str, request: Request) -> Response:
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied

    row = conn.execute("SELECT * FROM config WHERE camera = ?", (camera,)).fetchone()
    if row is None:
        known = conn.execute("SELECT 1 FROM cameras WHERE camera = ?", (camera,)).fetchone()
        if known is None:
            return PlainTextResponse("unknown camera", status_code=404)
        # Rule 4: registered but unseeded still gets a 200, so the RTC sync happens.
        return JSONResponse({"cfg": 0})

    try:
        body = json.loads(row["json"]) if row["json"] else {}
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    body["cfg"] = row["cfg"]
    return JSONResponse(body)


@router.post("/config/{camera}")
async def post_config(camera: str, request: Request) -> Response:
    """Camera-originated config push.

    The conflict rule lives in hub/settings.py, ported verbatim from sensorhub: if the pushed
    `base` matches the current generation the camera wins and the generation increments; otherwise
    409 carrying the current config so the camera can reconcile.
    """
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied

    raw = await request.body()
    if len(raw) > 16 * 1024:
        return PlainTextResponse("config too large", status_code=413)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return PlainTextResponse("bad json", status_code=400)
    if not isinstance(payload, dict):
        return PlainTextResponse("bad json", status_code=400)

    from .. import settings

    result = settings.push_config(conn, camera, payload)
    if result["status"] == "conflict":
        # 409 carries the *current* config, unwritten, so the camera can reconcile.
        return JSONResponse(result["current"], status_code=409)
    return JSONResponse(result["config"], status_code=200)


def _firmware_row(conn: sqlite3.Connection, camera: str, ext: str | None = None):
    sql = (
        "SELECT * FROM firmware WHERE camera = ? AND state IN ('staged', 'current')"
        + (" AND ext = ?" if ext else "")
        + " ORDER BY staged_at DESC LIMIT 1"
    )
    args = (camera, ext) if ext else (camera,)
    return conn.execute(sql, args).fetchone()


@router.get("/firmware/{camera}/version")
def get_firmware_version(camera: str, request: Request) -> Response:
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied
    row = _firmware_row(conn, camera)
    if row is None:
        return PlainTextResponse("", status_code=404)
    # PlainTextResponse sets Content-Length; the ESP-IDF and MicroPython clients both need it.
    return PlainTextResponse(row["version"], status_code=200)


@router.get("/firmware/{camera}.{ext}")
def get_firmware_image(camera: str, ext: str, request: Request) -> Response:
    conn = _db(request)
    denied = _auth_or_denied(conn, camera, request.headers)
    if denied is not None:
        return denied
    # Checked after auth so no unauthenticated caller gets a route-shape answer from a public host.
    if ext not in ("py", "bin"):
        return PlainTextResponse("not found", status_code=404)

    row = _firmware_row(conn, camera, ext)
    if row is None:
        return PlainTextResponse("not found", status_code=404)

    blob = request.app.state.firmware_store.read(row)
    if blob is None:
        return PlainTextResponse("unavailable", status_code=503)
    # Plain Response, never StreamingResponse: rule 3.
    return Response(
        content=blob,
        media_type="application/octet-stream",
        headers={"X-Firmware-Version": row["version"]},
    )
