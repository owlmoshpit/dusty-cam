"""Shared fixtures for dustycam-hub's test suite.

Two families of test use these:

- TestClient-driven tests (test_auth.py, test_camera_routes.py) get `app` /
  `client` / `registered_camera` below.
- Real-socket tests (test_protocol.py, and tests/smoke.py separately, since
  it deliberately has no pytest dependency) build their own uvicorn instance
  but still borrow the fixture-reading helpers and constants here.

DB isolation: hub/db.py caches one sqlite3 connection per OS thread in a
threading.local, keyed loosely by the last path db.configure() was pointed
at. connect() already detects a path change and reopens (see db.py's own
docstring), so tests would mostly work without any extra care -- but this
repo's existing tests (tests/test_settings.py's `conn` fixture) close the
*calling thread's* cached connection before and after each test explicitly,
so a stale connection object is never handed back across tests. We follow
that same convention here for every fixture that touches the DB from the
main (pytest) thread.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hub import db as hubdb
from hub.main import create_app

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# A fixed, known fleet token used by every test in this suite (set into
# HUB_FLEET_TOKEN via monkeypatch for the duration of each test that needs
# it -- see the `app` fixture below). Not a secret; it never leaves this
# process.
FLEET_TOKEN = "unit-test-fleet-token"

# The camera id `registered_camera` seeds by default. Most camera-route
# tests that don't care about a specific id use this one.
CAMERA = "testcam1"


# ---------------------------------------------------------------------------
# Fixture-file helpers
# ---------------------------------------------------------------------------


def read_fixture_meta(name: str) -> str:
    """Return tests/fixtures/meta/<name>'s raw file text, byte-for-byte.

    Safe to send directly as an X-Meta header value only for fixtures that
    are already a single line (synthetic-malformed.json is -- it was
    hand-authored as one continuous string, see tests/fixtures/README.md).
    The real/synthetic *.json fixtures are stored pretty-printed (indent=2)
    for readability and contain embedded newlines, which are not legal
    inside an HTTP header value -- use `fixture_meta_header()` for those.
    """
    return (FIXTURES_DIR / "meta" / name).read_text()


def fixture_meta_header(name: str) -> str:
    """Parse a well-formed fixture and re-serialize it compact, on one
    line -- safe to send as a raw X-Meta header value, and closer to what a
    real camera actually sends (uplink.py always builds a single-line JSON
    string; the pretty-printing in the fixture files is purely for the repo,
    from `json.dumps(obj, indent=2, ...)`).

    Not usable on synthetic-malformed.json, which isn't valid JSON at all --
    use `read_fixture_meta()` directly for that one.
    """
    return json.dumps(json.loads(read_fixture_meta(name)))


FRAME_JPG: bytes = (FIXTURES_DIR / "frame.jpg").read_bytes()


@pytest.fixture
def frame_jpg() -> bytes:
    """The real captured frame body from tests/fixtures/frame.jpg."""
    return FRAME_JPG


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def insert_camera(
    conn,
    camera: str,
    *,
    token_hash: str | None = None,
    fleet_token_ok: bool = True,
    auto_registered: bool = False,
) -> None:
    """Insert a `cameras` row directly, bypassing auth._auto_register.

    Used by tests that need a specific pre-registration state (a per-device
    token, fleet_token_ok=0, or -- deliberately -- a `cameras` row with no
    matching `config` row, which is a state auth.py's own auto-register path
    never produces) without driving the normal auth flow to get there.
    """
    conn.execute(
        "INSERT INTO cameras (camera, token_hash, fleet_token_ok, auto_registered, created) "
        "VALUES (?, ?, ?, ?, ?)",
        (camera, token_hash, int(fleet_token_ok), int(auto_registered), time.time()),
    )


# ---------------------------------------------------------------------------
# App / client fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def data_dir(tmp_path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def app(data_dir, monkeypatch):
    """A fresh FastAPI app over an isolated tmp_path data dir, with
    HUB_FLEET_TOKEN pointed at FLEET_TOKEN for the duration of the test.

    The app is not yet "started" -- hub.db.init() / app.state.spool etc. are
    only set up when something drives its lifespan (see `client` below).
    """
    monkeypatch.setenv("HUB_FLEET_TOKEN", FLEET_TOKEN)
    hubdb.close()  # this thread might be holding a stale connection from a previous test
    application = create_app(data_dir)
    yield application
    hubdb.close()


@pytest.fixture
def client(app):
    """A TestClient with the app's lifespan already run (db.init(), spool,
    firmware_store all populated) -- required before any request or direct
    DB helper call against this app.
    """
    with TestClient(app) as c:
        yield c


@pytest.fixture
def registered_camera(client) -> str:
    """CAMERA, pre-registered with the fleet token allowed and no
    per-device token -- so FLEET_TOKEN authenticates it -- and, unlike
    auth._auto_register, WITHOUT a `config` row. Most camera-route tests use
    this as their camera id.
    """
    insert_camera(hubdb.connect(), CAMERA)
    return CAMERA
