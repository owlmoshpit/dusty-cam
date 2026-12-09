"""Self-tests for tests/rawclient.py -- the CPython port of the firmware's
raw-socket HTTP client (firmware/runtime/micropython/uplink.py).

These exercise the CLIENT ITSELF against a throwaway stdlib http.server
bound to 127.0.0.1:0, not against the hub (which does not exist yet in this
repo). See tests/rawclient.py's module docstring for the firmware citations
this port is built from.
"""

from __future__ import annotations

import contextlib
import http.server
import threading

import pytest

from tests.rawclient import http_get, post_blob


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # required for Transfer-Encoding: chunked

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass  # keep test output quiet


def _make_handler(routes):
    """routes: dict[(method, path)] -> callable(handler) that sends the
    whole response itself (status line, headers, body)."""

    class Handler(_QuietHandler):
        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def _dispatch(self, method):
            # Drain any request body so the connection doesn't wedge.
            length = int(self.headers.get("Content-Length", 0) or 0)
            if length:
                self.rfile.read(length)
            fn = routes.get((method, self.path))
            if fn is None:
                self.send_response(404)
                self.end_headers()
                return
            fn(self)

    return Handler


@contextlib.contextmanager
def run_server(routes):
    """Start a throwaway HTTP server on 127.0.0.1:0 and yield (host, port)."""
    handler_cls = _make_handler(routes)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address  # (host, port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _send_plain(handler, status, body: bytes, extra_headers=None):
    """Send a normal, non-chunked response with an explicit Content-Length.

    Uses send_response_only (not send_response) so we control every header
    ourselves -- send_response() auto-injects its own Server/Date headers,
    which would fight with tests that want a specific, known Date value.
    """
    handler.send_response_only(status)
    headers = {"Content-Type": "text/plain", "Content-Length": str(len(body))}
    headers.update(extra_headers or {})
    for k, v in headers.items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(body)


def _send_chunked(handler, status, payload: bytes, chunk_size=5):
    """Send `payload` HTTP/1.1-chunk-encoded, deliberately, to prove the
    client's contract is broken by it (see the key test below)."""
    handler.send_response_only(status)
    handler.send_header("Content-Type", "text/plain")
    handler.send_header("Transfer-Encoding", "chunked")
    handler.end_headers()
    for i in range(0, len(payload), chunk_size):
        chunk = payload[i : i + chunk_size]
        handler.wfile.write(("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n")
    handler.wfile.write(b"0\r\n\r\n")


def test_http_get_reads_200():
    """The client parses a normal 200 reply's status, Date header and body
    the way uplink.py:118-143 / contact.py's clock-set path expect."""
    body = b'{"device": "n6cam-01", "upload_cap": 1000}'

    def handle(h):
        _send_plain(h, 200, body, {"Date": "Sun, 06 Nov 1994 08:49:37 GMT"})

    with run_server({("GET", "/config/n6cam-01"): handle}) as (host, port):
        resp = http_get(host, port, "/config/n6cam-01", token="tok123")

    assert resp.status == 200
    assert resp.body == body
    resp.assert_content_length_not_chunked()
    assert resp.date_header == "Sun, 06 Nov 1994 08:49:37 GMT"


def test_http_get_reports_401():
    def handle(h):
        _send_plain(h, 401, b"nope")

    with run_server({("GET", "/config/x"): handle}) as (host, port):
        resp = http_get(host, port, "/config/x", token="bad-token")

    assert resp.status == 401


def test_post_blob_crude_ok_true_on_200():
    """post_blob's entire contract with gamespool.gs_drain is `crude_ok`
    (uplink.py:78) -- that's what decides whether the frame's two files get
    deleted (gamespool.py:168-175). A plain 200 must read as crude_ok=True."""

    def handle(h):
        _send_plain(h, 200, b"ok")

    with run_server({("POST", "/blob/n6cam-01/frame"): handle}) as (host, port):
        resp = post_blob(
            host, port, "/blob/n6cam-01/frame", b"\xff\xd8fakejpeg",
            token="tok123", meta='{"v": "1.2.3"}',
        )

    assert resp.crude_ok is True


def test_post_blob_crude_ok_false_on_401():
    """A 401 must NOT look like a 2xx to _ok()'s crude b' 2' scan, or an
    unauthorized/rejected camera would delete frames it never actually
    delivered (gamespool.py:189-190's 5-consecutive-failure stop also
    depends on this being False)."""

    def handle(h):
        _send_plain(h, 401, b"bad token")

    with run_server({("POST", "/blob/n6cam-01/frame"): handle}) as (host, port):
        resp = post_blob(
            host, port, "/blob/n6cam-01/frame", b"\xff\xd8fakejpeg",
            token="bad", meta="{}",
        )

    assert resp.crude_ok is False


def test_chunked_response_body_is_garbage():
    """THE KEY TEST -- this asserts a BUG, deliberately, to document why the
    hub must never chunk a response.

    uplink.py's http_get() (uplink.py:118-143) has no Transfer-Encoding
    handling at all. It reads raw bytes until the socket closes and slices
    the body as "everything after the first \\r\\n\\r\\n", verbatim
    (uplink.py:132). If the hub ever replies with
    `Transfer-Encoding: chunked`, a real camera in the field gets the
    chunk-size lines and CRLF framing baked into what it thinks is the
    body/config JSON -- not the payload itself, and not an error either:
    silent corruption. This test proves that failure mode against this port
    so nobody "fixes" it by having the hub start chunking responses -- the
    hub must always send Content-Length and never
    Transfer-Encoding: chunked, or every camera in the field breaks quietly.
    """
    intended_payload = b'{"upload_cap": 1000, "telemetry_s": 60}'

    def handle(h):
        _send_chunked(h, 200, intended_payload)

    with run_server({("GET", "/config/n6cam-01"): handle}) as (host, port):
        resp = http_get(host, port, "/config/n6cam-01", token="tok123")

    # The bug: the client has no idea this was chunked, and the "body" it
    # hands back is NOT the intended payload -- it's still wrapped in
    # chunk-size/CRLF framing (and may even include a trailing "0\r\n\r\n").
    assert resp.body != intended_payload
    assert resp.is_chunked
    with pytest.raises(AssertionError):
        resp.assert_content_length_not_chunked()
