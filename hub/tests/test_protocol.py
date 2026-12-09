"""Protocol-level tests that TestClient cannot catch.

routes/camera.py's module docstring lists five protocol rules. Rules 3, 4
and 5 (never chunk, actually close the connection, always carry a Date on a
200) are about the raw bytes on the wire and how the socket behaves -- an
ASGI TestClient never goes through uvicorn's real HTTP/1.1 protocol
implementation, so it can't add a Date header the way a live server does,
and it has no socket to observe staying open or closing. These tests drive
a REAL uvicorn instance with tests/rawclient.py instead, the same client the
firmware itself uses.
"""
from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn

from hub import db as hubdb
from hub.main import create_app

from .conftest import CAMERA, FLEET_TOKEN, FRAME_JPG, fixture_meta_header
from .rawclient import http_get, post_blob


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _LiveServer:
    """A real uvicorn instance on 127.0.0.1, run in a background thread.

    uvicorn.Server.install_signal_handlers() is a documented no-op outside
    the main thread, which is what makes running it from a pytest thread
    safe -- it does not try to register signal handlers and raise.
    """

    def __init__(self, app, host: str = "127.0.0.1", port: int | None = None):
        self.host = host
        self.port = port if port is not None else _free_port()
        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
            lifespan="on",
            loop="asyncio",
        )
        self.server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self, timeout: float = 5.0) -> None:
        self._thread.start()
        deadline = time.monotonic() + timeout
        last_exc: Exception | None = None
        while time.monotonic() < deadline:
            try:
                resp = http_get(self.host, self.port, "/healthz", token="", timeout=1.0)
                if resp.status == 200:
                    return
                last_exc = AssertionError(f"/healthz returned {resp.status}")
            except OSError as exc:
                last_exc = exc
            time.sleep(0.05)
        raise RuntimeError(f"server never became healthy within {timeout}s: {last_exc!r}")

    def stop(self, timeout: float = 5.0) -> None:
        self.server.should_exit = True
        self._thread.join(timeout=timeout)


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def live_server(data_dir, monkeypatch):
    monkeypatch.setenv("HUB_FLEET_TOKEN", FLEET_TOKEN)
    hubdb.close()  # this thread might be holding a stale connection from a previous test
    app = create_app(data_dir)
    server = _LiveServer(app)
    server.start()
    try:
        yield server
    finally:
        server.stop()
        hubdb.close()


def test_post_blob_real_frame_crude_ok_and_row_lands(live_server):
    meta = fixture_meta_header("n6cam-2.2.2-n6-boot.json")

    resp = post_blob(
        live_server.host,
        live_server.port,
        f"/blob/{CAMERA}/frame",
        FRAME_JPG,
        token=FLEET_TOKEN,
        meta=meta,
    )

    assert resp.crude_ok is True

    conn = hubdb.connect()
    row = conn.execute("SELECT * FROM frames WHERE camera = ?", (CAMERA,)).fetchone()
    assert row is not None
    assert row["bytes"] == len(FRAME_JPG)


def test_get_config_content_length_not_chunked(live_server):
    resp = http_get(live_server.host, live_server.port, f"/config/{CAMERA}", token=FLEET_TOKEN)

    assert resp.status == 200
    declared = resp.assert_content_length_not_chunked()  # rule 3
    assert not resp.is_chunked
    assert declared == len(resp.body)


def test_get_config_date_header_present_exactly_once(live_server):
    resp = http_get(live_server.host, live_server.port, f"/config/{CAMERA}", token=FLEET_TOKEN)

    assert resp.status == 200
    resp.assert_date_within(5)  # rule 5

    # Exactly one Date header: a second one would mean the app set its own
    # in addition to uvicorn's, which the module docstring explicitly warns
    # against ("we assert it rather than set it, so there is exactly one
    # such header"). Scan the head only, not the whole raw read -- the body
    # could coincidentally contain a "date:"-looking line otherwise.
    head, _, _ = resp.raw.partition(b"\r\n\r\n")
    date_lines = [line for line in head.split(b"\r\n") if line[:5].lower() == b"date:"]
    assert len(date_lines) == 1


def test_connection_actually_closes_rule_4(live_server):
    """Rule 4: uplink.py's http_get() never consults Content-Length -- it
    reads until the peer closes the socket, or 15s pass (uplink.py:126-131).
    If the hub (or anything in front of it, e.g. a misconfigured reverse
    proxy) ever kept this connection alive instead of closing it, a real
    camera's GET would hang for the full 15s timeout on every single
    request.

    We deliberately use a much shorter client-side timeout than the real
    15s: a hang should fail this test in ~1s, not make the suite eat 15s to
    prove the same thing. A prompt, complete read is the only evidence, from
    a raw socket, that the server actually closed its end -- there is no
    header or status code that would tell us this instead.
    """
    short_timeout = 1.0
    t0 = time.monotonic()
    resp = http_get(
        live_server.host,
        live_server.port,
        f"/config/{CAMERA}",
        token=FLEET_TOKEN,
        timeout=short_timeout,
    )
    elapsed = time.monotonic() - t0

    assert resp.status == 200
    assert elapsed < short_timeout / 2, (
        f"GET took {elapsed:.3f}s against a {short_timeout}s socket timeout -- "
        f"this only returns this fast if the peer closed the connection; a "
        f"server that kept it open would make _read_until_close's recv() "
        f"loop block until the socket timeout fires instead (rule 4 "
        f"regression)"
    )


def test_unauthorized_crude_ok_false(live_server):
    """A camera must keep (and retry) a file it couldn't deliver. crude_ok
    being False on a 401 is what makes that happen -- see
    gamespool.py:189-190's 5-consecutive-failure stop, cited in
    rawclient.py's module docstring.
    """
    resp = post_blob(
        live_server.host,
        live_server.port,
        f"/blob/{CAMERA}/frame",
        FRAME_JPG,
        token="not-the-fleet-token",
        meta="{}",
    )
    assert resp.crude_ok is False
