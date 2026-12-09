# dustycam-hub (experimental)

**Experimental.** A small FastAPI hub that speaks the camera side of the
device contract (`../firmware/docs/camera_standard.md`): it accepts frames and
telemetry, serves per-camera config with the conflict rule the cameras expect,
and serves firmware for pull OTA. It is the "phase 0" of a camera-specific hub:
local disk only, no object store, no owner UI yet. Nothing here is deployed;
the API and storage layout may change without notice.

| Route | |
|---|---|
| `POST /blob/{camera}/{kind}` | a frame (body) with its `X-Meta` JSON header |
| `POST /telemetry/{camera}` | a telemetry JSON document |
| `GET/POST /config/{camera}` | the camera's tuning; a push that conflicts with a newer server edit gets 409 |
| `GET /firmware/{camera}/version`, `GET /firmware/{camera}.{ext}` | pull OTA |

Unknown meta keys are stored, malformed meta is kept raw and still answered
200 (a 400 would wedge a camera's upload queue), and frames are deduplicated by
body sha256, not by `(camera, ts, seq)`, because `seq` restarts on reboot.

## Run

```sh
uv sync --extra dev                  # .venv from pyproject.toml + uv.lock
.venv/bin/python -m pytest           # unit + protocol tests
.venv/bin/python tests/smoke.py      # a real uvicorn on 127.0.0.1, driven by the raw camera client
HUB_DATA=./data HUB_FLEET_TOKEN=... make run    # serve on 127.0.0.1:8200
```

`HUB_DATA` is the data directory (SQLite `hub.db`, `spool/`, `firmware/`);
`HUB_FLEET_TOKEN` is the shared token cameras present. Both stay out of git
(`data/`, `*.db`, `.env` are ignored).

The test fixtures are real camera payloads with their `ip` scrubbed; see
`tests/fixtures/README.md`.
