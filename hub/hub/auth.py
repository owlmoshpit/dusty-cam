"""Device authentication.

Two token kinds, checked in this order:

  1. a per-camera token, stored as a sha256 hex digest in `cameras.token_hash`
  2. the fleet token, shared by every camera that still has `fleet_token_ok = 1`

A token is only ever valid for the camera id in the request path. That is what makes per-device
tokens worth issuing: on a MicroPython board `ssl` runs with CERT_NONE, so the token is the only
thing authenticating the device, and a stolen one should not be able to impersonate the fleet.

Cameras that present the fleet token with an unknown id are auto-registered, up to
`AUTO_REGISTER_CAP`. That keeps provisioning a one-step operation, while bounding what an attacker
holding the fleet token can fill the database with.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import time

AUTO_REGISTER_CAP = 20


class AuthError(Exception):
    """Raised when a request carries no usable token for the camera it names. -> 401."""


class CapacityError(Exception):
    """Auto-register cap reached: a correctly-authenticated camera we are refusing to add.

    Deliberately NOT an AuthError. The camera's token is fine and the operator's limit is what
    stopped it, so answering 401 would tell a good camera it has a bad secret and send whoever
    debugs it down the wrong path. Routes turn this into 503 so the camera retries and the
    condition shows up as a hub problem, which is what it is.
    """


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def fleet_token() -> str | None:
    tok = os.environ.get("HUB_FLEET_TOKEN") or None
    return tok


def extract_token(headers) -> str | None:
    """Pull the token out of `X-Token`, or an `Authorization: Bearer` header.

    MicroPython cameras send `X-Token`; the ESP-IDF client sends the same. Bearer is accepted so
    that admin tooling and curl-based checks can use one convention.
    """
    tok = headers.get("x-token")
    if tok:
        return tok.strip()
    auth = headers.get("authorization") or ""
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return None


def _camera_row(conn: sqlite3.Connection, camera: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM cameras WHERE camera = ?", (camera,)).fetchone()


def _auto_register(conn: sqlite3.Connection, camera: str) -> sqlite3.Row:
    n = conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
    if n >= AUTO_REGISTER_CAP:
        raise CapacityError(f"auto-register cap reached ({AUTO_REGISTER_CAP})")
    now = time.time()
    conn.execute(
        "INSERT INTO cameras (camera, fleet_token_ok, auto_registered, created) VALUES (?, 1, 1, ?)",
        (camera, now),
    )
    # A camera with no config row would get a 404 from GET /config, and a MicroPython board only
    # sets its RTC on a 200 — so it would never learn the time. Seed generation 0 instead.
    conn.execute(
        "INSERT OR IGNORE INTO config (camera, cfg, json, src, updated) VALUES (?, 0, '{}', 'auto', ?)",
        (camera, now),
    )
    conn.execute(
        "INSERT INTO events (ts, camera, kind, text) VALUES (?, ?, 'registered', ?)",
        (now, camera, "auto-registered on first contact with the fleet token"),
    )
    row = _camera_row(conn, camera)
    assert row is not None
    return row


def authenticate(conn: sqlite3.Connection, camera: str, headers) -> sqlite3.Row:
    """Return the camera's row, or raise AuthError.

    Never reveals which of "no such camera" or "wrong token" was the case — both are one 401.
    """
    presented = extract_token(headers)
    if not presented:
        raise AuthError("no token")

    row = _camera_row(conn, camera)

    if row is not None and row["token_hash"]:
        if hmac.compare_digest(row["token_hash"], token_hash(presented)):
            return row
        # A camera that has been issued its own token may not fall back to the fleet token;
        # otherwise issuing one would not reduce the blast radius at all.
        raise AuthError("per-device token mismatch")

    fleet = fleet_token()
    if not fleet or not hmac.compare_digest(fleet, presented):
        raise AuthError("not the fleet token")

    if row is None:
        return _auto_register(conn, camera)
    if not row["fleet_token_ok"]:
        raise AuthError("fleet token no longer accepted for this camera")
    return row
