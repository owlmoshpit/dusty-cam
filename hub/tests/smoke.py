#!/usr/bin/env python3
"""Standalone smoke test for dustycam-hub. No pytest.

Default mode starts a real uvicorn instance on 127.0.0.1 (an ephemeral data
dir, an ephemeral fleet token) and drives it with tests/rawclient.py -- the
same raw-socket client the camera firmware itself uses. `make smoke` calls
this with no arguments.

Phase 1 re-points this same script at the live hub instead:

    python3 tests/smoke.py --host hub.example.org --tls --token <fleet-or-device-token>

Prints one line per step; exits non-zero on the first failure.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

# When run as `python3 tests/smoke.py`, Python already puts this script's
# own directory on sys.path[0], which is enough for `import rawclient`
# below. The explicit inserts here are just defensive -- e.g. running this
# via a symlink, or `python3 -m` -- and cheap no-ops otherwise.
_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
for _p in (_HERE, _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import uvicorn  # noqa: E402

from rawclient import _connect, http_get, post_blob  # noqa: E402

FIXTURES_DIR = _HERE / "fixtures"


# ---------------------------------------------------------------------------
# Tiny local-only helpers (kept out of rawclient.py on purpose -- that
# module is scoped to reproducing the firmware's client, "not a general HTTP
# client" per its own docstring, and this admin/testing script needs one).
# ---------------------------------------------------------------------------


def _fixture_meta_header(name: str) -> str:
    """A fixture's meta, parsed and re-serialized compact onto one line --
    safe as a raw X-Meta value. See tests/conftest.py's fixture_meta_header
    for the same helper used by the pytest suite (duplicated here rather
    than imported, so this script stays pytest-free).
    """
    obj = json.loads((FIXTURES_DIR / "meta" / name).read_text())
    return json.dumps(obj)


def _post_json(host: str, port: int, path: str, payload: dict, token: str, tls: bool = False,
               timeout: float = 15.0) -> tuple[int, bytes]:
    """Minimal raw POST that reads the REAL status code and body.

    Unlike rawclient.post_blob (which deliberately mirrors uplink.py's
    fire-and-forget 15-byte peek and never reads past it -- see that
    module's docstring), some of these checks need to see the actual
    response, the way an admin tool or contact.py's GET path does. Reuses
    rawclient._connect so TLS handling is identical to the real client.
    """
    body = json.dumps(payload).encode()
    sock = _connect(host, port, tls, timeout)
    try:
        req = (
            "POST %s HTTP/1.1\r\nHost: %s\r\n%sContent-Type: application/json\r\n"
            "Content-Length: %d\r\nConnection: close\r\n\r\n"
            % (path, host, ("X-Token: %s\r\n" % token) if token else "", len(body))
        ).encode() + body
        sock.sendall(req)
        resp = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            resp += chunk
    finally:
        sock.close()
    head, _, rbody = resp.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, rbody


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _LocalServer:
    def __init__(self, app, host: str, port: int):
        config = uvicorn.Config(
            app, host=host, port=port, log_level="warning", lifespan="on", loop="asyncio"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=timeout)


def wait_healthy(host: str, port: int, tls: bool, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    last_exc: Exception | None = None
    while time.time() < deadline:
        try:
            resp = http_get(host, port, "/healthz", token="", tls=tls, timeout=2.0)
            if resp.status == 200:
                return
            last_exc = AssertionError(f"/healthz returned {resp.status}")
        except OSError as exc:
            last_exc = exc
        time.sleep(0.1)
    raise RuntimeError(f"server never became healthy within {timeout}s: {last_exc!r}")


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def check_register(host, port, tls, token, camera) -> None:
    resp = http_get(host, port, f"/config/{camera}", token=token, tls=tls)
    assert resp.status == 200, f"expected 200 registering {camera!r}, got {resp.status}"


def check_post_frame(host, port, tls, token, camera) -> None:
    frame = (FIXTURES_DIR / "frame.jpg").read_bytes()
    meta = _fixture_meta_header("n6cam-2.2.2-n6-boot.json")
    resp = post_blob(host, port, f"/blob/{camera}/frame", frame, token=token, meta=meta, tls=tls)
    assert resp.crude_ok, "post_blob did not read back as a 2xx (crude_ok is False)"


def check_post_telemetry(host, port, tls, token, camera) -> None:
    status, _ = _post_json(
        host, port, f"/telemetry/{camera}", {"batt_v": 3.9, "smoke_check": 1}, token, tls
    )
    assert status == 200, f"expected 200 posting telemetry, got {status}"


def check_get_config_date(host, port, tls, token, camera) -> None:
    resp = http_get(host, port, f"/config/{camera}", token=token, tls=tls)
    assert resp.status == 200, f"expected 200 getting config, got {resp.status}"
    resp.assert_date_within(5)


def check_config_push_stale_base(host, port, tls, token, camera) -> None:
    status, body = _post_json(
        host,
        port,
        f"/config/{camera}",
        {"base": 999999, "config": {"period_s": 1}, "schema": None},
        token,
        tls,
    )
    assert status == 409, f"expected 409 on a stale config push, got {status}: {body!r}"


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def step(name: str, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - top-level CLI script; any failure is fatal
        print(f"FAIL: {name}: {exc}")
        sys.exit(1)
    print(f"ok:   {name}")


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--host",
        default=None,
        help="hub host to test (default: start a local uvicorn instance on 127.0.0.1)",
    )
    ap.add_argument("--port", type=int, default=None, help="default: ephemeral locally, 443/80 remotely")
    ap.add_argument("--tls", action="store_true", help="use https/TLS (CERT_NONE, like the firmware)")
    ap.add_argument("--token", default=None, help="fleet or per-device token (required with --host)")
    ap.add_argument("--camera", default="smoketest-cam", help="camera id to exercise")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    server = None
    data_dir = None
    try:
        if args.host is None:
            host = "127.0.0.1"
            port = args.port or _free_port()
            tls = False
            token = args.token or secrets.token_hex(16)
            data_dir = Path(tempfile.mkdtemp(prefix="dustycam-hub-smoke-"))
            os.environ["HUB_FLEET_TOKEN"] = token

            # Imported late, after sys.path is set up above, and only in
            # this branch: the remote-target path has no need for the `hub`
            # package to be importable at all.
            from hub.main import create_app

            app = create_app(data_dir)
            server = _LocalServer(app, host, port)
            server.start()
            print(f"ok:   started local hub on {host}:{port} (data dir {data_dir})")
        else:
            host = args.host
            port = args.port if args.port is not None else (443 if args.tls else 80)
            tls = args.tls
            token = args.token
            if not token:
                print("--token is required when --host is given", file=sys.stderr)
                return 2

        step("healthz", lambda: wait_healthy(host, port, tls))
        step(
            "register camera (auto-register via token)",
            lambda: check_register(host, port, tls, token, args.camera),
        )
        step("post frame", lambda: check_post_frame(host, port, tls, token, args.camera))
        step("post telemetry", lambda: check_post_telemetry(host, port, tls, token, args.camera))
        step(
            "get config / Date header within 5s",
            lambda: check_get_config_date(host, port, tls, token, args.camera),
        )
        step(
            "config push with a stale base -> 409",
            lambda: check_config_push_stale_base(host, port, tls, token, args.camera),
        )
    finally:
        if server is not None:
            server.stop()

    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
