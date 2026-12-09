"""Tests for hub/auth.py: fleet-token vs per-device-token authentication,
auto-registration, and the auto-register cap.

Driven through the real HTTP surface (GET /config/<camera>) rather than
calling hub.auth.authenticate() directly: that route does nothing before
authenticating, so it's a thin, honest window onto auth.py's behaviour, and
using it also proves routes/camera.py actually wires auth.AuthError to a 401
the way its module docstring promises (rule 2: "401 = auth only").
"""
from __future__ import annotations

from hub import auth, db as hubdb

from .conftest import FLEET_TOKEN, insert_camera


def _get_config(client, camera, token=None):
    headers = {"X-Token": token} if token else {}
    return client.get(f"/config/{camera}", headers=headers)


def test_no_token_401(client, registered_camera):
    resp = _get_config(client, registered_camera)
    assert resp.status_code == 401


def test_wrong_fleet_token_401(client, registered_camera):
    resp = _get_config(client, registered_camera, token="not-the-fleet-token")
    assert resp.status_code == 401


def test_correct_fleet_token_known_camera_accepted(client, registered_camera):
    resp = _get_config(client, registered_camera, token=FLEET_TOKEN)
    assert resp.status_code == 200


def test_unknown_camera_auto_registered(client):
    camera = "brand-new-cam"

    resp = _get_config(client, camera, token=FLEET_TOKEN)

    assert resp.status_code == 200
    assert resp.json() == {"cfg": 0}

    conn = hubdb.connect()

    cam_row = conn.execute("SELECT * FROM cameras WHERE camera = ?", (camera,)).fetchone()
    assert cam_row is not None
    assert cam_row["auto_registered"] == 1
    assert cam_row["fleet_token_ok"] == 1

    cfg_row = conn.execute("SELECT * FROM config WHERE camera = ?", (camera,)).fetchone()
    assert cfg_row is not None
    assert cfg_row["cfg"] == 0

    event = conn.execute(
        "SELECT * FROM events WHERE camera = ? AND kind = 'registered'", (camera,)
    ).fetchone()
    assert event is not None


def test_auto_register_cap(client):
    for i in range(auth.AUTO_REGISTER_CAP):
        resp = _get_config(client, f"autocam{i}", token=FLEET_TOKEN)
        assert resp.status_code == 200, f"camera #{i} should have auto-registered"

    conn = hubdb.connect()
    n = conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
    assert n == auth.AUTO_REGISTER_CAP

    # The cap-th + 1st distinct, never-seen camera must be refused, not silently registered past
    # the cap -- but with 503, not 401. Its token was correct and our own limit is what stopped it,
    # so a 401 would tell a good camera its secret is wrong and misdirect whoever debugs it.
    resp = _get_config(client, "one-too-many", token=FLEET_TOKEN)
    assert resp.status_code == 503

    # and the cap itself must not have moved
    n_after = conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
    assert n_after == auth.AUTO_REGISTER_CAP


def test_per_device_token_works_and_fleet_token_no_longer_does(client):
    camera = "pinned-cam"
    secret = "device-secret-123"
    insert_camera(hubdb.connect(), camera, token_hash=auth.token_hash(secret))

    ok = _get_config(client, camera, token=secret)
    assert ok.status_code == 200

    # This is the entire point of issuing a per-device token: once a camera
    # has one, the shared fleet token must no longer authenticate it. A
    # stolen fleet token must not be able to impersonate a pinned device
    # (auth.py's module docstring).
    fleet_fails = _get_config(client, camera, token=FLEET_TOKEN)
    assert fleet_fails.status_code == 401


def test_token_for_one_camera_does_not_authenticate_another(client):
    conn = hubdb.connect()
    insert_camera(conn, "cam-a", token_hash=auth.token_hash("secret-a"))
    insert_camera(conn, "cam-b", token_hash=auth.token_hash("secret-b"))

    # cam-a's own token must not work when presented for cam-b, even though
    # both cameras are known and both use per-device tokens.
    resp = _get_config(client, "cam-b", token="secret-a")
    assert resp.status_code == 401

    # sanity: cam-b's own token still works for cam-b
    resp_ok = _get_config(client, "cam-b", token="secret-b")
    assert resp_ok.status_code == 200
