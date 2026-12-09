"""HTTP-level tests for hub/routes/camera.py, driven through FastAPI's
TestClient.

TestClient can't exercise rules 3, 4 and 5 from that module's docstring
(never-chunked responses, the connection actually closing, the Date header)
-- those need a real uvicorn socket and live in tests/test_protocol.py
instead. This file covers rule 1 (dedupe), rule 2 (never 4xx a storable
frame), config (including rule 5's registered-but-unseeded {"cfg": 0} case),
config push, telemetry and firmware.
"""
from __future__ import annotations

import json
import time

import pytest

from hub import db as hubdb, settings, store
from hub.routes import camera as camera_routes

from .conftest import (
    FLEET_TOKEN,
    FRAME_JPG,
    fixture_meta_header,
    read_fixture_meta,
)

HEADERS = {"X-Token": FLEET_TOKEN}


def _frames(conn, camera):
    return conn.execute(
        "SELECT * FROM frames WHERE camera = ? ORDER BY id", (camera,)
    ).fetchall()


# ---------------------------------------------------------------------------
# Rule 1: dedupe on body sha256, never on (camera, ts, seq)
# ---------------------------------------------------------------------------


def test_dedupe_same_body_twice_is_one_row(client, registered_camera):
    meta = fixture_meta_header("n6cam-2.2.2-n6-boot.json")
    headers = {**HEADERS, "X-Meta": meta}

    r1 = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=headers)
    r2 = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=headers)

    assert r1.status_code == 200
    assert r2.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    assert len(rows) == 1


def test_dedupe_two_bodies_sharing_ts_and_seq_are_two_rows(client, registered_camera):
    """The regression test the schema's UNIQUE(camera, sha256) exists for:
    two POSTs that carry the exact same X-Meta (so the exact same (ts, seq))
    but different bytes must both be stored. A dedupe keyed on
    (camera, ts, seq) instead of the body hash would incorrectly collapse
    these into one row and silently drop a real frame -- see
    routes/camera.py's module docstring (rule 1) and
    migrations/0001_init.sql's rationale comment.
    """
    meta = fixture_meta_header("xiaocam1-v20260912-000000-interval.json")
    headers = {**HEADERS, "X-Meta": meta}

    r1 = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=headers)
    r2 = client.post(
        f"/blob/{registered_camera}/frame", content=FRAME_JPG + b"\x00", headers=headers
    )

    assert r1.status_code == 200
    assert r2.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    assert len(rows) == 2
    assert {r["sha256"] for r in rows} == {
        r1.text.split("/")[-1],
        r2.text.split("/")[-1],
    }
    # both rows really did carry the same camera-reported (ts, seq) -- the
    # exact scenario a (camera, ts, seq) dedupe key would have collapsed
    assert len({(r["ts"], r["seq"]) for r in rows}) == 1


def test_reboot_seq_wrap_stores_both_real_fixture_frames(client, registered_camera):
    """The real xiaocam1 reboot pair the fixtures were pinned for: seq 110
    right before a reboot, seq 0 right after (tests/fixtures/README.md). ts
    and seq both differ here, unlike the synthetic pair above, so this
    doesn't exercise a literal (camera, ts, seq) collision -- it documents
    the real-world reboot-wrap scenario the schema comment cites, and
    confirms two distinct real metas/bodies land as two distinct rows.
    """
    interval_meta = fixture_meta_header("xiaocam1-v20260912-000000-interval.json")
    boot_meta = fixture_meta_header("xiaocam1-v20260912-000000-boot.json")

    r1 = client.post(
        f"/blob/{registered_camera}/frame",
        content=FRAME_JPG,
        headers={**HEADERS, "X-Meta": interval_meta},
    )
    r2 = client.post(
        f"/blob/{registered_camera}/frame",
        content=FRAME_JPG + b"\x01",
        headers={**HEADERS, "X-Meta": boot_meta},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    assert len(rows) == 2
    assert sorted(r["seq"] for r in rows) == [0, 110]


# ---------------------------------------------------------------------------
# Rule 2: never 4xx a storable frame
# ---------------------------------------------------------------------------


def test_malformed_meta_stored_as_200_with_meta_raw(client, registered_camera):
    raw = read_fixture_meta("synthetic-malformed.json")
    resp = client.post(
        f"/blob/{registered_camera}/frame",
        content=FRAME_JPG,
        headers={**HEADERS, "X-Meta": raw},
    )
    assert resp.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    assert len(rows) == 1
    assert rows[0]["meta"] is None
    assert rows[0]["meta_raw"] == raw


def test_missing_x_meta_is_200(client, registered_camera):
    resp = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=HEADERS)
    assert resp.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    assert len(rows) == 1
    assert rows[0]["meta"] is None
    assert rows[0]["meta_raw"] is None


def test_unknown_meta_keys_survive_in_stored_json(client, registered_camera):
    meta = fixture_meta_header("synthetic-v2-unknown-keys.json")
    resp = client.post(
        f"/blob/{registered_camera}/frame",
        content=FRAME_JPG,
        headers={**HEADERS, "X-Meta": meta},
    )
    assert resp.status_code == 200

    rows = _frames(hubdb.connect(), registered_camera)
    stored = json.loads(rows[0]["meta"])
    for key, expected in (
        ("battery_mv", 4123),
        ("wifi_rssi", -61),
        ("experimental_flag", True),
        ("sensor_pack", {"humidity": 38, "tempC": 21.4}),
    ):
        assert stored[key] == expected


def test_body_over_max_body_is_413(client, registered_camera, monkeypatch):
    monkeypatch.setattr(store, "MAX_BODY", 10)
    resp = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=HEADERS)
    assert resp.status_code == 413
    assert len(_frames(hubdb.connect(), registered_camera)) == 0


def test_spool_over_cap_with_nothing_evictable_is_503(client, registered_camera, monkeypatch):
    monkeypatch.setattr(store, "SPOOL_CAP_BYTES", -1)
    resp = client.post(f"/blob/{registered_camera}/frame", content=FRAME_JPG, headers=HEADERS)
    assert resp.status_code == 503
    assert len(_frames(hubdb.connect(), registered_camera)) == 0


# ---------------------------------------------------------------------------
# Rule 5 / GET config
# ---------------------------------------------------------------------------


def test_get_config_registered_no_row_is_200_cfg_zero(client, registered_camera):
    resp = client.get(f"/config/{registered_camera}", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json() == {"cfg": 0}


def test_get_config_unknown_camera_is_404(client, monkeypatch):
    """routes/camera.py's own docstring says 404 is "reserved for genuinely
    unknown ids", and get_config() does have a real `known is None` -> 404
    branch. But it is UNREACHABLE through the real public HTTP surface:
    auth.authenticate() only ever returns successfully for a camera id once
    a `cameras` row exists for it, and the only inserter of `cameras` rows
    in Phase 0 -- auth._auto_register -- always inserts the matching
    `config` row in the very same call (auth.py:71-74, `INSERT OR IGNORE
    INTO config ...`). So by the time get_config's handler runs, `row` can
    never be None while `known` is also None: there is no token/camera
    combination this test could send over real HTTP that reaches this
    branch honestly. See the test-writer's report for the same point --
    this looks like dead code, or a docstring promise the implementation
    cannot currently keep.

    This test monkeypatches auth.authenticate() to force exactly the state
    the branch checks for, purely to verify the branch's own logic in
    isolation.
    """
    monkeypatch.setattr(camera_routes.auth, "authenticate", lambda conn, camera, headers: None)
    resp = client.get("/config/never-seen-anywhere", headers={"X-Token": "irrelevant"})
    assert resp.status_code == 404


def test_get_config_after_seeding_returns_cfg_generation(client, registered_camera):
    settings.save_config(
        hubdb.connect(),
        registered_camera,
        {"period_s": 30, "cfg": 7},
        schema=None,
        src="import",
    )
    resp = client.get(f"/config/{registered_camera}", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["cfg"] == 7
    assert body["period_s"] == 30


# ---------------------------------------------------------------------------
# POST /config/<camera> -- push. Conflict/generation semantics are owned by
# hub/settings.py (already covered by tests/test_settings.py); these tests
# only check that the route wires those semantics to the right HTTP status.
# ---------------------------------------------------------------------------


def _seed_config(conn, camera, cfg, **extra):
    config = {"period_s": 30, "cfg": cfg, **extra}
    settings.save_config(conn, camera, config, schema=None, src="import")
    return config


def test_config_push_matching_base_ok(client, registered_camera):
    _seed_config(hubdb.connect(), registered_camera, cfg=5)

    resp = client.post(
        f"/config/{registered_camera}",
        json={"base": 5, "config": {"period_s": 45, "cfg": 6}, "schema": None},
        headers=HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["cfg"] == 6
    assert body["cfg_src"] == "ble"

    stored, _ = settings.get_config(hubdb.connect(), registered_camera)
    assert stored["cfg"] == 6


def test_config_push_stale_base_is_409_with_current(client, registered_camera):
    current = _seed_config(hubdb.connect(), registered_camera, cfg=5)

    resp = client.post(
        f"/config/{registered_camera}",
        json={"base": 1, "config": {"period_s": 99, "cfg": 2}, "schema": None},
        headers=HEADERS,
    )
    assert resp.status_code == 409
    assert resp.json() == current

    # a conflict must not write anything
    stored, _ = settings.get_config(hubdb.connect(), registered_camera)
    assert stored == current


def test_config_push_over_16kib_is_413(client, registered_camera):
    huge_config = {"blob": "x" * (17 * 1024)}
    body = json.dumps({"base": 0, "config": huge_config, "schema": None}).encode()
    assert len(body) > 16 * 1024

    resp = client.post(
        f"/config/{registered_camera}",
        content=body,
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert resp.status_code == 413


def test_config_push_non_json_is_400(client, registered_camera):
    resp = client.post(
        f"/config/{registered_camera}",
        content=b"not json at all {",
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert resp.status_code == 400


def test_config_push_non_object_json_is_400(client, registered_camera):
    resp = client.post(
        f"/config/{registered_camera}",
        content=b"[1, 2, 3]",
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------


def _telemetry_rows(conn, camera):
    return conn.execute(
        "SELECT key, value FROM telemetry WHERE camera = ? ORDER BY key", (camera,)
    ).fetchall()


def test_telemetry_numeric_kept_bools_excluded_bad_keys_dropped(client, registered_camera):
    payload = {
        "batt_v": 3.7,
        "wake_n": 5,
        "charging": True,  # bool -- must be excluded even though bool is an int subclass
        "asleep": False,
        "bad key!": 1,  # fails ^[\w.-]+$ (space, '!')
        "ok.key-name": 2.5,  # allowed: word chars, dot, hyphen
        "label": "not-numeric",  # right shape key, wrong value type
    }
    resp = client.post(f"/telemetry/{registered_camera}", json=payload, headers=HEADERS)
    assert resp.status_code == 200

    rows = {r["key"]: r["value"] for r in _telemetry_rows(hubdb.connect(), registered_camera)}
    assert rows == {"batt_v": 3.7, "wake_n": 5.0, "ok.key-name": 2.5}
    assert "charging" not in rows
    assert "asleep" not in rows
    assert "bad key!" not in rows
    assert "label" not in rows

    # explicit, per the route's own comment: bool is an int subclass, so a
    # naive `isinstance(value, (int, float))` check alone would have kept
    # these two.
    for key in ("charging", "asleep"):
        assert isinstance(payload[key], bool)
        assert isinstance(payload[key], int)

    assert resp.text == "ok 3"


def test_telemetry_non_object_body_stores_nothing(client, registered_camera):
    resp = client.post(f"/telemetry/{registered_camera}", json=[1, 2, 3], headers=HEADERS)
    assert resp.status_code == 200
    assert _telemetry_rows(hubdb.connect(), registered_camera) == []


@pytest.mark.parametrize(
    "camera_style_keys",
    [
        {"debug_pending": 1, "crash_n": 0, "reset_reason": 4},  # xiaocam1-style
        {"wake_n": 12, "batt_v": 3.85, "charging": True},  # n6cam-style (charging excluded)
        {"heap_free": 98304, "focus": 512, "diff_max": 0.42},  # rt1062cam-style
    ],
)
def test_telemetry_per_camera_key_sets_differ(client, registered_camera, camera_style_keys):
    """The `telemetry` table is key/value specifically because each camera
    reports a different key set (migrations/0001_init.sql's comment: e.g.
    xiaocam1's debug_pending/crash_n/reset_reason vs n6cam's
    wake_n/batt_v/charging vs rt1062cam's heap_free/focus/diff_*). Assert on
    the keys actually present in each payload, never a fixed list.
    """
    resp = client.post(f"/telemetry/{registered_camera}", json=camera_style_keys, headers=HEADERS)
    assert resp.status_code == 200

    rows = {r["key"]: r["value"] for r in _telemetry_rows(hubdb.connect(), registered_camera)}
    expected_numeric = {k: float(v) for k, v in camera_style_keys.items() if not isinstance(v, bool)}
    assert rows == expected_numeric


# ---------------------------------------------------------------------------
# Firmware
# ---------------------------------------------------------------------------


def _insert_firmware(conn, camera, version, ext, sha, nbytes, state="staged"):
    conn.execute(
        """
        INSERT INTO firmware (camera, version, ext, sha256, bytes, state, staged_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (camera, version, ext, sha, nbytes, state, time.time()),
    )


def test_firmware_version_nothing_staged_is_404(client, registered_camera):
    resp = client.get(f"/firmware/{registered_camera}/version", headers=HEADERS)
    assert resp.status_code == 404


def test_firmware_version_staged_returns_version_string(client, registered_camera, app):
    blob = b"\x00binary-firmware-bytes"
    sha = "deadbeef" * 8
    app.state.firmware_store.put(sha, "bin", blob)
    _insert_firmware(hubdb.connect(), registered_camera, "9.9.9-test", "bin", sha, len(blob))

    resp = client.get(f"/firmware/{registered_camera}/version", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.text == "9.9.9-test"


def test_firmware_image_returns_bytes_and_octet_stream(client, registered_camera, app):
    blob = b"\x01\x02\x03firmware-image-bytes"
    sha = "cafebabe" * 8
    app.state.firmware_store.put(sha, "bin", blob)
    _insert_firmware(hubdb.connect(), registered_camera, "9.9.9-test", "bin", sha, len(blob))

    resp = client.get(f"/firmware/{registered_camera}.bin", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.content == blob
    assert resp.headers["content-type"] == "application/octet-stream"


def test_firmware_row_with_missing_file_is_503_not_404(client, registered_camera):
    # A row exists claiming an artifact, but nothing was ever written to the
    # firmware store for it (e.g. a hub disk problem). fwstore.py's own
    # docstring says this must be 503 (hub fault, camera should retry), not
    # 404 (which the camera would read as "no update, stop asking").
    _insert_firmware(hubdb.connect(), registered_camera, "9.9.9-missing", "bin", "0" * 64, 123)
    resp = client.get(f"/firmware/{registered_camera}.bin", headers=HEADERS)
    assert resp.status_code == 503


def test_firmware_bad_extension_is_404(client, registered_camera):
    resp = client.get(f"/firmware/{registered_camera}.exe", headers=HEADERS)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


def test_healthz_ok(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
