-- 0001_init: initial dustycam-hub schema.
--
-- Two rules encoded here, both learned from real camera data:
--
--   1. Frames dedupe on the body's sha256, NEVER on (camera, ts, seq). `seq` is per-boot
--      (xiaocam1's newest frame is seq 0, right after seq 110) and `ts` is untrusted whenever
--      the camera's clock is 'est' or 'none'. Cameras delete their local copy on any 2xx, so a
--      false "duplicate -> 200" destroys a real frame.
--   2. `received_at` is hub wall-clock and is what ordering and retention use. `ts` is
--      camera-reported and may be years off. Never ORDER BY or expire on ts.

CREATE TABLE cameras (
    camera          TEXT PRIMARY KEY,
    label           TEXT,
    board           TEXT,
    token_hash      TEXT,                     -- sha256 hex of the per-device token, NULL = none issued
    fleet_token_ok  INTEGER NOT NULL DEFAULT 1,
    auto_registered INTEGER NOT NULL DEFAULT 0,
    expect_s        INTEGER,                  -- expected contact interval; quiet watcher uses 1.5x
    archived        INTEGER NOT NULL DEFAULT 0,
    created         REAL NOT NULL
);

CREATE TABLE frames (
    id          INTEGER PRIMARY KEY,
    camera      TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'frame',
    ts          REAL,                          -- camera-reported, UNTRUSTED
    received_at REAL NOT NULL,                 -- hub clock; use this for ordering/retention
    seq         INTEGER,                       -- per-boot, not unique
    sha256      TEXT NOT NULL,
    bytes       INTEGER NOT NULL,
    w           INTEGER,
    h           INTEGER,
    why         TEXT,
    score       REAL,
    det         TEXT,                          -- on-device detections (JSON)
    det_server  TEXT,                          -- server-side YOLO, kept separate from `det`
    meta        TEXT,                          -- full X-Meta as JSON, when it parsed
    meta_raw    TEXT,                          -- verbatim X-Meta when JSON parsing failed
    state       TEXT NOT NULL DEFAULT 'local', -- local | uploaded | evicted
    objkey      TEXT,                          -- object store key once uploaded
    contract_v  INTEGER,
    reviewed    INTEGER NOT NULL DEFAULT 0,
    review      TEXT,
    UNIQUE (camera, sha256)
);

CREATE INDEX frames_cam_recv ON frames (camera, received_at DESC);
CREATE INDEX frames_cam_ts   ON frames (camera, ts);
CREATE INDEX frames_cam_why  ON frames (camera, why);
CREATE INDEX frames_state    ON frames (state) WHERE state <> 'uploaded';

-- One row per camera. Mirrors sensorhub's per-camera config file semantics exactly, because
-- hub/settings.py is a verbatim port of the code that reads/writes it.
CREATE TABLE config (
    camera      TEXT PRIMARY KEY,
    cfg         INTEGER NOT NULL DEFAULT 0,    -- generation counter; 0 = registered but unseeded
    json        TEXT NOT NULL DEFAULT '{}',
    schema_json TEXT,
    src         TEXT,                          -- who last wrote: admin | camera | import
    updated     REAL NOT NULL
);

CREATE TABLE firmware (
    id        INTEGER PRIMARY KEY,
    camera    TEXT NOT NULL,
    version   TEXT NOT NULL,
    ext       TEXT NOT NULL,                   -- 'py' | 'bin'
    sha256    TEXT NOT NULL,
    bytes     INTEGER NOT NULL,
    objkey    TEXT,
    state     TEXT NOT NULL,                   -- staged | current | withdrawn | bad
    staged_at REAL NOT NULL,
    note      TEXT
);

CREATE INDEX firmware_cam_state ON firmware (camera, state);

CREATE TABLE events (
    id     INTEGER PRIMARY KEY,
    ts     REAL NOT NULL,
    camera TEXT,
    kind   TEXT NOT NULL,
    text   TEXT,
    data   TEXT
);

CREATE INDEX events_ts ON events (ts DESC);

-- One row per camera contact (a radio-on window), built from telemetry/config/blob requests.
CREATE TABLE contacts (
    id           INTEGER PRIMARY KEY,
    camera       TEXT NOT NULL,
    ts           REAL NOT NULL,                -- hub clock
    mode         TEXT,
    ip           TEXT,
    clock_skew_s REAL,                         -- camera ts minus hub clock, when both known
    cfg          INTEGER,
    fw           TEXT,
    n_frames     INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX contacts_cam_ts ON contacts (camera, ts DESC);

-- Numeric telemetry only (bools excluded, keys ^[\w.-]+$). Key sets differ per camera, so this
-- is deliberately key/value rather than columns: xiaocam1 sends debug_pending/crash_n/reset_reason,
-- n6cam wake_n/batt_v/charging, rt1062cam heap_free/focus/diff_*.
CREATE TABLE telemetry (
    camera TEXT NOT NULL,
    ts     REAL NOT NULL,
    key    TEXT NOT NULL,
    value  REAL NOT NULL
);

CREATE INDEX telemetry_cam_key_ts ON telemetry (camera, key, ts DESC);

PRAGMA user_version = 1;
