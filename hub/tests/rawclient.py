"""rawclient: CPython port of the MicroPython camera's raw-socket HTTP client.

This ports `firmware/runtime/micropython/uplink.py` faithfully -- including
its *limitations*, not just its happy path. It is not a general HTTP client
and must never grow into one: every shortcut below mirrors something real
dustycam cameras actually do, because the firmware uses raw sockets, not
`requests`/`httpx` (see uplink.py:1-7 for why: the frozen MicroPython
`requests` can't parse the ingest's HTTP/1.0 reply).

Ported functions and their firmware source (file:line):
- `_connect`   <- uplink.py:41-50  (_connect)
- `_head`      <- uplink.py:53-58  (_head)
- `_write_body`<- uplink.py:61-73  (_write_body)
- `_ok`        <- uplink.py:76-78  (_ok)          -> `STATUS_PEEK_BYTES` = 15
- `post_blob`  <- uplink.py:81-96  (post_blob)
- `http_get`   <- uplink.py:118-143 (http_get)
- `parse_http_date` <- firmware/runtime/micropython/contact.py:40-74
  (the MicroPython-has-no-strptime RFC1123 parser that decides whether a
  reply's Date header is trusted enough to set the camera's RTC)

Two different "was this OK" checks exist in the firmware, and BOTH are
reproduced here, kept deliberately separate:

1. `_ok()` (uplink.py:76-78) is what `post_blob`/`post_json` use. It reads
   exactly `STATUS_PEEK_BYTES` (15) bytes off the socket -- not a parsed
   status line, just the first 15 bytes the peer hands back -- and does
   `b' 2' in resp[:13]`: a crude scan for a space followed by '2' anywhere in
   the first `STATUS_PEEK_SCAN` (13) bytes. `gamespool.gs_drain`
   (gamespool.py:134-191) deletes a frame's two files ONLY when this crude
   check is True (gamespool.py:168-175), and stops draining after 5
   consecutive False results (gamespool.py:189-190). So this crude
   substring scan -- not a real status code -- is what actually governs
   delete-on-2xx and the failure-streak cutoff in the field. This port
   reproduces its exact behaviour (`RawResponse.crude_ok`), not a "corrected"
   version of it.

2. `http_get()` (uplink.py:118-143) parses a real status code
   (`int(head.split(b' ', 2)[1])`, uplink.py:137) because contact.py needs
   the literal code (contact.py:159-167) and the Date header for the
   clock-set path.

Both code paths read the raw socket until it closes (the request always
sends `Connection: close` -- uplink.py:55 and uplink.py:124) or a length cap
is hit, and treat everything after the first `b"\\r\\n\\r\\n"` as the body,
VERBATIM. There is no Transfer-Encoding handling anywhere in the firmware.
If the hub ever replies with `Transfer-Encoding: chunked`, both the crude
2xx check and the "body" a camera acts on are wrong -- see
`test_rawclient_selftest.py::test_chunked_response_body_is_garbage` for a
demonstration of exactly how wrong.
"""

from __future__ import annotations

import socket
import ssl
import time
from dataclasses import dataclass

# uplink.py:77 -- `resp = s.read(15)`. The exact number of bytes _ok() reads
# before deciding 2xx/not-2xx. Not a status-line length; just what the
# firmware author picked.
STATUS_PEEK_BYTES = 15

# uplink.py:78 -- `b' 2' in resp[:13]`. Only the first 13 of the 15 peeked
# bytes are actually scanned.
STATUS_PEEK_SCAN = 13

DEFAULT_TIMEOUT = 15       # uplink.py:41 _connect(timeout=15)
DEFAULT_MAX_LEN = 131072   # uplink.py:118 http_get(max_len=131072)


@dataclass
class RawResponse:
    """Shaped for readable asserts against either code path.

    status: best-effort parsed status code.
        - For `http_get`, this is the real thing: `int(head.split(b' ',
          2)[1])`, exactly as uplink.py:137 computes it.
        - For `post_blob`, the firmware NEVER parses a real status code --
          only the crude `_ok()` peek exists (see module docstring). This
          field is then a best-effort guess from that same 15-byte peek,
          provided purely so a failing assertion's message is readable.
          `crude_ok` is the field that means something for post_blob.
    headers: a convenience dict built from every header line. NOT something
        the firmware does -- uplink.py only ever scans for one header
        ('date:', case-insensitively; see `date_header`). Always {} for
        post_blob responses, since the firmware never reads past the peek.
    body: everything after the first b"\\r\\n\\r\\n", verbatim, out to
        however many bytes were actually read. No Transfer-Encoding
        decoding, ever. Always b'' for post_blob responses (the firmware
        closes the socket right after the 15-byte peek and never reads a
        body for POSTs).
    raw: the exact bytes read off the socket for this call -- the full
        response for http_get, or just the 15-byte (or shorter, on an early
        close) peek for post_blob.
    crude_ok: uplink.py's `_ok()` result. True iff b' 2' appears in
        raw[:13]. Only meaningful for post_blob/post_json-shaped calls --
        None for http_get (which never uses `_ok()`).
    date_header: the raw Date header value if present, matched exactly the
        way uplink.py:133-136 matches it (case-insensitively -- see that
        function's citation), or None. Only http_get populates this in the
        firmware.
    """

    status: int | None
    headers: dict[str, str]
    body: bytes
    raw: bytes
    crude_ok: bool | None = None
    date_header: str | None = None

    @property
    def is_chunked(self) -> bool:
        te = self.headers.get("transfer-encoding", "")
        return "chunked" in te.lower()

    def assert_content_length_not_chunked(self) -> int:
        """Assert this response declared Content-Length and was not chunked.
        Returns the declared length as an int. Meant for http_get-shaped
        responses (post_blob's `headers` is always empty, so this will
        correctly fail if misapplied there)."""
        assert not self.is_chunked, (
            f"response used Transfer-Encoding: "
            f"{self.headers.get('transfer-encoding')!r} -- the firmware "
            f"client (uplink.py) never decodes chunked encoding; a camera "
            f"would read this body verbatim, chunk framing included"
        )
        cl = self.headers.get("content-length")
        assert cl is not None, "response carried no Content-Length header"
        assert cl.isdigit(), f"Content-Length not numeric: {cl!r}"
        return int(cl)

    def assert_date_within(self, seconds: float, now: float | None = None) -> float:
        """Assert Date: is present and parses (via `parse_http_date`, the
        same parser contact.py uses) to within `seconds` of now (Unix epoch
        seconds). Returns the parsed epoch value. Mirrors the check
        contact.py performs before trusting a reply's Date enough to set the
        camera's RTC (contact.py:160-167 -- and note it only even looks at
        Date when status == 200, contact.py:160)."""
        assert self.date_header, "response carried no Date header"
        parsed = parse_http_date(self.date_header)
        assert parsed is not None, f"Date header did not parse: {self.date_header!r}"
        now = time.time() if now is None else now
        delta = abs(parsed - now)
        assert delta <= seconds, (
            f"Date header {self.date_header!r} (epoch {parsed}) is "
            f"{delta:.1f}s from now ({now}), outside allowed {seconds}s"
        )
        return parsed


# --------------------------------------------------------------------------
# Socket-level primitives, ported 1:1 from uplink.py.
# --------------------------------------------------------------------------


def _connect(host: str, port: int, tls: bool, timeout: float = DEFAULT_TIMEOUT) -> socket.socket:
    """Port of uplink.py:41-50 _connect()."""
    sock = socket.create_connection((host, port), timeout=timeout)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # uplink.py:48 sets verify_mode = CERT_NONE directly (MicroPython's
        # ssl module has no guard against that). CPython refuses to set
        # verify_mode=CERT_NONE while check_hostname is True, so
        # check_hostname must be turned off first here -- the resulting
        # behaviour (no verification at all) is the same thing uplink.py's
        # comment describes: "TLS ... has no CA bundle on the board, so the
        # server cert is not verified" (uplink.py:5-6).
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        sock = ctx.wrap_socket(sock, server_hostname=host)
    return sock


def _head(method: str, path: str, host: str, ctype: str, length: int, *, token: str = "", extra: str = "") -> bytes:
    """Byte-for-byte port of uplink.py:53-58 _head(). Used by post_blob (and,
    in the firmware, post_json) -- NOT by http_get, which builds its own
    request line inline (uplink.py:123-125), ported separately in
    `http_get` below."""
    return (
        "%s %s HTTP/1.1\r\nHost: %s\r\n%s%sContent-Type: %s\r\n"
        "Content-Length: %d\r\nConnection: close\r\n\r\n"
        % (
            method,
            path,
            host,
            ("X-Token: %s\r\n" % token) if token else "",
            extra,
            ctype,
            length,
        )
    ).encode()


def _write_body(sock: socket.socket, data) -> None:
    """Port of uplink.py:61-73 _write_body(). MicroPython's `s.write()` is
    used there; CPython's `sendall()` is the equivalent "block until it is
    all sent" call, so this uses `sendall()` per 4 kB chunk instead of a bare
    `send()`. Accepts bytes-like data, or a file-like object with `.read()`
    (mirroring the "a full-res frame from SD never lands in the heap"
    streaming path, uplink.py:62-63)."""
    if hasattr(data, "read"):
        while True:
            chunk = data.read(4096)
            if not chunk:
                break
            sock.sendall(chunk)
    else:
        mv = memoryview(data)
        for i in range(0, len(data), 4096):
            sock.sendall(mv[i : i + 4096])


def _read_ok(sock: socket.socket) -> tuple[bool, bytes]:
    """Port of uplink.py:76-78 _ok(): reads exactly STATUS_PEEK_BYTES (15)
    bytes and returns (b' 2' in resp[:13], resp).

    Fidelity note: MicroPython's `s.read(n)` on a stream blocks until either
    `n` bytes are available or the peer closes, whereas CPython's
    `socket.recv(n)` returns as soon as ANY data is available, which over a
    real network can be fewer than `n` bytes even mid-response. This loops
    `recv()` until it has 15 bytes or the peer closes, to reproduce
    MicroPython's blocking read rather than CPython's short-read-prone one
    -- that is the actual byte count and behaviour being tested, not an
    artifact of using sockets from Python."""
    resp = b""
    while len(resp) < STATUS_PEEK_BYTES:
        chunk = sock.recv(STATUS_PEEK_BYTES - len(resp))
        if not chunk:
            break
        resp += chunk
    return (b" 2" in resp[:STATUS_PEEK_SCAN]), resp


def _read_until_close(sock: socket.socket, max_len: int) -> bytes:
    """Port of uplink.py:126-131's http_get read loop: 4 kB `recv()` calls
    until the peer closes (empty recv) or `max_len` bytes have accumulated.
    Never looks at Content-Length to know when the body is done -- the
    firmware relies entirely on the peer closing the socket after
    `Connection: close`. A keep-alive reply that never closes hangs this
    exact loop until the socket timeout fires, just like it would on a real
    camera."""
    resp = b""
    while len(resp) < max_len:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    return resp


def _parse_headers(head: bytes) -> dict[str, str]:
    """Best-effort header dict, for test convenience only. NOT what the
    firmware does -- uplink.py only ever scans for a 'date:'-prefixed line
    (see `_extract_date_firmware_style`). This exists so a test can assert
    on other headers (e.g. Content-Length, Transfer-Encoding) without
    re-deriving the firmware's much narrower scan."""
    headers: dict[str, str] = {}
    for line in head.split(b"\r\n")[1:]:
        if b":" not in line:
            continue
        k, _, v = line.partition(b":")
        try:
            headers[k.decode().strip().lower()] = v.decode().strip()
        except UnicodeDecodeError:
            continue
    return headers


def _extract_date_firmware_style(head: bytes) -> str | None:
    """Exact port of uplink.py:133-136's Date-header scan, including both of
    its quirks:

    1. `line[:5].lower() == b'date:'` -- the header name comparison is
       case-INSENSITIVE (uplink.py:134 explicitly lowercases before
       comparing to the lowercase literal b'date:'), even though it reads at
       a glance like it might require an exact-case "date:".
    2. It `break`s on the first matching line (uplink.py:136), so if a
       response somehow carried more than one Date-ish header, only the
       first one found is ever seen.
    """
    for line in head.split(b"\r\n")[1:]:
        if line[:5].lower() == b"date:":
            return line[5:].strip().decode()
    return None


def _best_effort_status(peek: bytes) -> int | None:
    """NOT part of the firmware: a best-effort guess at the numeric status
    from the same 15-byte peek `_ok()` uses, purely so a failing assertion's
    message is readable. The firmware itself never computes this for
    post_blob/post_json -- only `crude_ok` (uplink.py:78) governs its
    behaviour."""
    try:
        return int(peek.split(b" ")[1][:3])
    except (IndexError, ValueError):
        return None


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def post_blob(
    host: str,
    port: int,
    path: str,
    body,
    token: str,
    meta: str,
    tls: bool = False,
    *,
    length: int | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> RawResponse:
    """Port of uplink.py:81-96 post_blob().

    `body` may be bytes/str, or a file-like object with `.read()` (then
    `length` is required -- the firmware always has it up front, e.g.
    gamespool.py:164-165 passing `os.stat(base + '.jpg')[6]`).

    Returns a RawResponse whose `crude_ok` is the field that matches the
    firmware's actual behaviour (see module docstring); `status` is only a
    best-effort guess for readable failure messages, and `headers`/`body`
    are always empty/b'' because the real client never reads that far for a
    POST reply.
    """
    if isinstance(body, str):
        body = body.encode()
    if length is None:
        if hasattr(body, "read"):
            raise ValueError(
                "length is required when body is file-like -- uplink.py "
                "never guesses it (gamespool.py:165 always passes os.stat()[6])"
            )
        length = len(body)

    sock = _connect(host, port, tls, timeout)
    try:
        extra = "X-Meta: %s\r\n" % meta  # uplink.py:87 -- always sent, unlike token
        head = _head("POST", path, host, "image/jpeg", length, token=token, extra=extra)
        sock.sendall(head)
        _write_body(sock, body)
        crude_ok, peek = _read_ok(sock)
    finally:
        sock.close()

    return RawResponse(
        status=_best_effort_status(peek),
        headers={},
        body=b"",
        raw=peek,
        crude_ok=crude_ok,
        date_header=None,
    )


def http_get(
    host: str,
    port: int,
    path: str,
    token: str,
    tls: bool = False,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_len: int = DEFAULT_MAX_LEN,
) -> RawResponse:
    """Port of uplink.py:118-143 http_get().

    Deliberate deviation from the firmware: uplink.py:138-140 swallows
    `(OSError, ValueError, IndexError)` into `(0, b'')` on any failure --
    including a malformed status line at uplink.py:137,
    `int(head.split(b' ', 2)[1].decode())`. This port does NOT swallow those
    exceptions; a test client that hides its own parsing failures behind a
    fake "status 0" is worse than useless. A malformed response here raises
    IndexError/ValueError so the test failure is visible.
    """
    sock = _connect(host, port, tls, timeout)
    try:
        req = (
            "GET %s HTTP/1.1\r\nHost: %s\r\n%sConnection: close\r\n\r\n"
            % (path, host, ("X-Token: %s\r\n" % token) if token else "")
        ).encode()
        sock.sendall(req)
        resp = _read_until_close(sock, max_len)
    finally:
        sock.close()

    head, _, body = resp.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1].decode())  # uplink.py:137, verbatim
    headers = _parse_headers(head)
    date_header = _extract_date_firmware_style(head)

    return RawResponse(
        status=status,
        headers=headers,
        body=body,
        raw=resp,
        crude_ok=None,
        date_header=date_header,
    )


# --------------------------------------------------------------------------
# contact.py's RFC1123 Date parser, ported so `assert_date_within` reasons
# about the header exactly the way the camera's clock-set path does.
# --------------------------------------------------------------------------

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
_MDAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _is_leap(y: int) -> bool:
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


def _epoch_1970(year: int, month: int, day: int, hh: int, mm: int, ss: int) -> int:
    days = 0
    for y in range(1970, year):
        days += 366 if _is_leap(y) else 365
    for m in range(1, month):
        days += _MDAYS[m - 1] + (1 if m == 2 and _is_leap(year) else 0)
    days += day - 1
    return days * 86400 + hh * 3600 + mm * 60 + ss


def parse_http_date(s: str) -> int | None:
    """Exact port of contact.py:59-74 parse_http_date(). RFC 1123
    'Sun, 06 Nov 1994 08:49:37 GMT' -> Unix epoch seconds, or None on any
    parse failure. This is what decides whether the camera trusts a reply
    enough to set its RTC (contact.py:160-167 -- note it's only even
    consulted when the GET's status == 200, contact.py:160), so a hub that
    returns a Date the firmware can't parse silently loses clock sync
    rather than erroring loudly.
    """
    try:
        parts = s.strip().split()
        if len(parts) < 5:
            return None
        day = int(parts[1])
        mon = _MONTHS.get(parts[2])
        year = int(parts[3])
        hh, mm, ss = (int(x) for x in parts[4].split(":"))
        if mon is None or not 1 <= day <= 31:
            return None
        return _epoch_1970(year, mon, day, hh, mm, ss)
    except (ValueError, IndexError, TypeError):
        return None
