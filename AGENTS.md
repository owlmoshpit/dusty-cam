# dusty-cam: notes for agents

Camera firmware, phone app, camera contracts, the `dusty cam` CLI plugin, an
experimental hub, and the camera web pages. Read `README.md` first, then the
README (and `AGENTS.md`, where there is one) of the part you touch:
`cameras/n6cam/AGENTS.md` has the N6 bench notes.

## Repo map

| Path | Notes |
|---|---|
| `firmware/cameras/<id>/` | `camera.toml` (manifest), `software/app/`, `tests/`, README with the standard mapping |
| `firmware/runtime/micropython/` | shared MicroPython modules; `contract.py` is generated |
| `firmware/runtime/espidf/` | shared ESP-IDF components; `dusty_contract.h` is generated; host tests in `runtime/espidf/tests` |
| `firmware/docs/` | the camera standard, recipe, phone-app plan and status |
| `phone/` | Android app; `src/com/dustycam/phone/Contract.java` is generated |
| `contracts/` | TOML sources, `gen/`, `tools/contractgen`; `mesh/lines.toml` is vendored from dusty core |
| `cli/dusty_cam/` | `cli.py` (all logic, also runs as a script), `plugin.py` (`register(subparsers)`) |
| `hub/` | experimental FastAPI hub with its own `uv`-managed `.venv` |
| `site/` | static pages, vendored esp-web-tools, pinned firmware `release.json` |

## Test commands

```sh
make test          # firmware + contracts + hub + cli
make test-phone    # optional, JDK 17
make site-check
make privacy       # before every push; must print 0 findings
```

Never edit a generated file (`contract.py`, `dusty_contract.h`,
`Contract.java`, anything in `contracts/gen/`): edit the TOML and run
`make contracts`. `make test-contracts` fails if a copy is stale.

## Rules

1. **Contracts follow the N-1 rule.** A receiver must accept a new value
   before any sender emits it: ship dusty core, then the hub, then firmware,
   then the phone, then the site. Changes are additive by default; removing
   or renaming a field needs a version bump and a release in which both are
   accepted.
2. **Never open a serial port** from tests or tools you run unattended. The
   bench scripts that do (`software/host/*`, `logs/safecap.py`) are for a
   person at the bench.
3. **Do not build the xiaocam1 firmware as part of tests.** It needs the
   `espressif/idf:release-v5.5` image (podman or docker) and network for the
   first pull; the host tests cover the components.
4. **Servers bind `127.0.0.1`** (the hub's `make run`, the site's
   `make serve`).
5. **No identifying details** in files or commit messages: no real node or
   camera names beyond the ids above, people's names (say "the owner"), host
   names, tailnet or LAN addresses (use `hub.example.org`, `127.0.0.1`,
   `192.0.2.x`), MACs, USB serials (use `/dev/serial/by-id/usb-EXAMPLE-if00`),
   home locations, or machine paths. `make privacy` checks this; a justified
   exception goes in `tools/privacy_allow.txt` with its reason.
6. Docs are `AGENTS.md`, never `CLAUDE.md`.

Comments that cite `sarg` refer to the author's private lab notebook; the
lesson is restated where it is used, so nothing here depends on it.
