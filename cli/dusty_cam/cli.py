#!/usr/bin/env python3
"""dusty cam (dustygen): one generator for every camera's configuration.
firmware/docs/camera_standard.md §5 (three tiers).

    dusty cam <camera-dir> [--public] [--lan] [--stage] [--no-bundle] [--reset-config]
    dusty-cam <camera-dir> ...      (the same, without the dusty core installed)

Reads ~/.dusty/config.toml + ~/.dusty/secrets.toml and the camera's
camera.toml, then, for `runtime = "micropython"`:

  1. secrets   -> <camera>/software/app/secrets.py   (identity + credentials;
                  flashed over USB, never OTA; format per runtime)
  2. tuning    -> stamps `TUNING = {...}` in software/app/board.py (defaults
                  compiled into the firmware) from camera.toml [tuning]
                  overridden by config.toml [camera.<id>] keys
  3. server    -> $SENSORHUB_DIR/config/<id>.json, SEEDED (not overwritten)
                  from this tuning: the device page's settings form is now
                  the source of truth for a running board. If the file does
                  not exist yet, it is written from the workstation tuning
                  (`cfg: 1`). If it exists, only keys missing from it are
                  added from the workstation tuning; a key already present
                  (including one edited from the device page) is never
                  changed; a key that belongs to neither the workstation
                  tuning nor the reserved set (`cfg`, `mode`) is dropped. Any
                  key present in both where the values differ is reported as
                  `drift` (a phone edit the operator should see). `cfg`
                  increments only when the resulting file differs from what
                  was there. `--reset-config` restores the old overwrite
                  behaviour: the server file is replaced by the workstation
                  tuning outright (still only bumping `cfg` when it changed).
  3b. schema   -> $SENSORHUB_DIR/config/<id>.schema.json, overwritten every
                  run: `{name, type, default, help}` per tuning key, in
                  camera.toml order, for the sensorhub to render a settings
                  form from. See `tuning_schema()`.
  4. bundle    -> software/build/app.py via runtime/micropython/bundle.py
  --stage      -> copies build/app.py to $SENSORHUB_DIR/firmware/<id>.py and
                  writes <id>.version = APP_VERSION, so boards pull it

or, for `runtime = "espidf"`:

  1. secrets   -> <camera>/software/app/sdkconfig.secrets (CONFIG_DUSTY_*);
                  WiFi comes from secrets.toml [hotspot] when the manifest's
                  `capabilities` include "hotspot" (the phone-hotspot
                  cameras), else from [wifi]. Also stamps
                  CONFIG_DUSTY_BLE_KEY from secrets.toml [ble] key (a 64-hex
                  owner key; generated with `secrets.token_hex(32)` and
                  written back into secrets.toml the first time it is
                  needed). `--blank` builds a fleet image instead: identity
                  (CONFIG_DUSTY_DEVICE/WIFI_SSID/WIFI_PASS/SERVER_HOST/
                  BLOB_TOKEN/BLE_KEY) is written empty so the same .bin can
                  be flashed to any board and given identity later over BLE
                  by the phone app (NVS `ident`, firmware/docs/camera_standard.md §5);
                  SERVER_PORT/SERVER_TLS are unaffected. Every time
                  sdkconfig.secrets is (re)written (blank OR normal), any
                  stale `sdkconfig`/`sdkconfig.old` next to it is deleted:
                  ESP-IDF's kconfgen loads SDKCONFIG_DEFAULTS first and then
                  an existing `sdkconfig` with replace=False, so a stale one
                  wins over freshly generated secrets -- a `--blank` build
                  could otherwise ship the owner's real ble_key/creds.
                  `--verify-blank <camera>` re-checks this after a build:
                  fails (naming the item, never the value) if
                  build/<id>.bin contains the ble_key, wifi/hotspot
                  password, blob token or SSID bytes.
  2. tuning    -> <camera>/software/app/main/tuning_defaults.h, one
                  `#define DUSTY_DEF_<KEY>` per tuning key (GENERATED header)
  2b. schema   -> <camera>/software/app/main/tuning_schema.h, the same
                  schema object as <id>.schema.json (see 3b below) minified
                  and C-escaped into `static const char TUNING_SCHEMA_JSON[]`
                  (<= 4 KB), so the phone app's settings form is data-driven
                  off-grid with nothing pre-seeded on sensorhub.
  3. server    -> same seeding + schema as micropython, from software/app/version.txt
  --stage      -> copies software/app/build/<id>.bin to
                  $SENSORHUB_DIR/firmware/<id>.bin + <id>.version
                  (no bundling step: the .bin is the ESP-IDF build output)

--public selects [server].public_host/public_port + TLS (the hub's public,
TLS-terminated address) instead of [server].host + gate_port. For a camera
whose `capabilities` include "hotspot", --public is the default; pass --lan to force the LAN
gate instead. This also decides where WIFI_SSID/WIFI_PASS come from for a
micropython camera (secrets.toml [hotspot] vs [wifi]), same as espidf.
cpython (.env) is TODO.

    dusty cam --phone-json

writes ~/.dusty/dusty_phone.json (mode 0600): `{"v":1,"server":{host,port,
tls,token},"hotspot":{ssid,pass},"ble_key":"<hex>","cameras":[{"id":...},
...]}` — the file the Android app (`phone/`) imports once via the
system file picker. `server`/`hotspot`/`ble_key` come from ~/.dusty
(public host always, since a field camera has no LAN); `cameras` is
every `runtime = "espidf"` camera.toml under `firmware/cameras/` (BLE is an ESP-IDF
component; no camera positional is given or needed). Prints only the path.

Where things live:

  DUSTY_DIR           ~/.dusty (config.toml, secrets.toml, dusty_phone.json)
  SENSORHUB_DIR       the hub's data directory (config/, firmware/). No
                      default: set it, or `[sensorhub] dir = "..."` in
                      ~/.dusty/config.toml. Only the steps that write to the
                      hub need it.
  DUSTY_RUNTIME_DIR   firmware/runtime (the MicroPython bundler); default: the
                      runtime next to the camera dir, else this checkout's
  DUSTY_CAMERAS_DIR   firmware/cameras, for the --phone-json scan
"""
import argparse
import datetime
import json
import os
import re
import secrets
import subprocess
import sys
import tomllib
from pathlib import Path

DUSTY = Path(os.environ.get('DUSTY_DIR', str(Path.home() / '.dusty')))
# The dusty-cam checkout this module runs from (cli/dusty_cam/cli.py -> repo
# root). Only a fallback: an installed copy lives in site-packages, where the
# camera dir itself is the better guide (see bundle_script).
REPO = Path(__file__).resolve().parents[2]
FIRMWARE = REPO / 'firmware'

# The newest camera.toml layout this tool understands. A manifest declares
# `manifest = <n>`; anything newer is refused rather than half-read.
MANIFEST_VERSION = 1

# Where `--stage-release` looks for published releases. Releases are cut from
# this repo by .github/workflows/release-xiaocam1.yml on `<id>-v*` tags.
RELEASE_REPO = 'owlmoshpit/dusty-cam'

DESCRIPTION = ('Camera config, secrets, tuning, MicroPython bundling and OTA staging '
               'for the dusty-cam cameras. Reads ~/.dusty/config.toml and secrets.toml.')

_sensorhub = None


def sensorhub_dir():
    """The hub's data directory: config/<id>.json, firmware/<id>.*.

    SENSORHUB_DIR wins, then `[sensorhub] dir` in ~/.dusty/config.toml. There
    is deliberately no default: a guess would quietly seed config into, or
    stage firmware for, a directory no hub reads. Resolved on first use, so
    commands that never touch the hub (--phone-json) do not need it."""
    global _sensorhub
    if _sensorhub is None:
        env = os.environ.get('SENSORHUB_DIR')
        if env:
            _sensorhub = Path(env).expanduser()
        else:
            conf_path = DUSTY / 'config.toml'
            conf = tomllib.loads(conf_path.read_text()) if conf_path.is_file() else {}
            d = (conf.get('sensorhub') or {}).get('dir')
            if not d:
                sys.exit('dusty cam: where is the hub data directory? Set SENSORHUB_DIR, or add\n'
                         '[sensorhub]\ndir = "/path/to/hub-data"\nto %s' % conf_path)
            _sensorhub = Path(d).expanduser()
    return _sensorhub


def bundle_script(camera_dir=None):
    """Path to the MicroPython bundler.

    DUSTY_RUNTIME_DIR overrides it. Otherwise use the runtime beside the
    camera (<firmware>/cameras/<id> -> <firmware>/runtime), so an installed
    `dusty cam` works on any checkout; failing that, this checkout's.
    """
    env = os.environ.get('DUSTY_RUNTIME_DIR')
    if env:
        return Path(env) / 'micropython' / 'bundle.py'
    parents = Path(camera_dir).resolve().parents if camera_dir is not None else ()
    if len(parents) > 1:
        beside = parents[1] / 'runtime' / 'micropython' / 'bundle.py'
        if beside.is_file():
            return beside
    return FIRMWARE / 'runtime' / 'micropython' / 'bundle.py'


def rel(p: Path):
    """Path for a print(): relative to REPO when possible, else absolute
    (camera_dir is not under REPO in tests, which use a temp copy)."""
    try:
        return p.relative_to(REPO)
    except ValueError:
        return p


def load(camera_dir: Path):
    conf = tomllib.loads((DUSTY / 'config.toml').read_text())
    sec = tomllib.loads((DUSTY / 'secrets.toml').read_text())
    manifest = tomllib.loads((camera_dir / 'camera.toml').read_text())
    v = manifest.get('manifest', 1)
    if v > MANIFEST_VERSION:
        sys.exit('%s: manifest = %s, but this dustygen understands %s. Update the tool.'
                 % (camera_dir / 'camera.toml', v, MANIFEST_VERSION))
    return conf, sec, manifest


def gen_secrets_micropython(camera_dir, conf, sec, manifest, public):
    name = manifest['id']
    cam = conf['camera'].get(name, {})
    csec = sec.get('camera', {}).get(name, {})
    srv = conf['server']
    ssid, password = wifi_creds(sec, manifest)
    # The home LAN network + gate, carried alongside WIFI_*/SERVER_* so the
    # board can pick either at a contact (contact.py scans first): secrets.
    # toml [wifi] is the LAN SSID/password (the same section a non-hotspot
    # camera already uses for WIFI_SSID/WIFI_PASS, so its LAN_* keys come out
    # equal to its WIFI_*/SERVER_* -- harmless); config.toml [server] host +
    # gate_port is always the LAN gate (never the public host, TLS off).
    lan = sec.get('wifi', {})
    vals = {
        'DEVICE': manifest['id'],
        'MQTT_USER': sec['mqtt']['user'], 'MQTT_PASS': sec['mqtt']['password'], 'MQTT_TOPIC': manifest['id'],
        'OTA_PORT': cam.get('ota_port', 8266), 'OTA_TOKEN': csec.get('ota_token', ''),
        'SERVER_HOST': srv['public_host'] if public else srv['host'],
        'SERVER_PORT': srv['public_port'] if public else srv.get('gate_port', 8089),
        'SERVER_TLS': bool(public), 'BLOB_TOKEN': sec['sensorhub']['blob_token'],
        'WIFI_SSID': ssid, 'WIFI_PASS': password,
        'LAN_SSID': lan.get('ssid', ''), 'LAN_PASS': lan.get('password', ''),
        'LAN_HOST': srv['host'], 'LAN_PORT': srv.get('gate_port', 8089), 'LAN_TLS': False,
    }
    out = ['# GENERATED by dusty cam from ~/.dusty/ — do not edit; not OTA-managed (USB copy to /flash).',
           '# camera: %s  path: %s' % (name, 'public (TLS)' if public else 'LAN (gate)'),
           '# Tuning is NOT here: it is stamped into board.py and served at /config/%s.' % manifest['id'], '']
    out += ['%s = %r' % (k, v) for k, v in vals.items()]
    p = camera_dir / 'software' / 'app' / 'secrets.py'
    p.write_text('\n'.join(out) + '\n')
    print('secrets ->', rel(p), vals['SERVER_HOST'], vals['SERVER_PORT'], 'tls' if public else 'plain')


def tuning_for(camera_dir, conf, manifest):
    """camera.toml [tuning] defaults, overridden by config.toml [camera.<id>]
    for keys the manifest knows (others in config.toml are not tuning).

    Keyed by the manifest's `id`, never by the camera's directory name: the
    directory is a repo detail that gets renamed (openmv_n6 -> n6cam), while
    the id is what sensorhub, the firmware and the phone all use. Keying on
    the directory meant a rename silently stamped camera.toml defaults over
    the workstation tuning."""
    t = dict(manifest.get('tuning', {}))
    cam = conf['camera'].get(manifest['id'], {})
    for k in t:
        if k in cam:
            t[k] = cam[k]
    # legacy key name from the 1.x apps
    if 'setup_secs' in t and 'focus_secs' in cam and 'setup_secs' not in cam:
        t['setup_secs'] = cam['focus_secs']
    return t


def stamp_tuning(camera_dir, tuning):
    p = camera_dir / 'software' / 'app' / 'board.py'
    src = p.read_text()
    new = re.sub(r'^TUNING = \{.*\}$', 'TUNING = %r' % tuning, src, count=1, flags=re.M)
    if new == src and 'TUNING = %r' % tuning not in src:
        sys.exit('%s: TUNING line not found' % p)
    p.write_text(new)
    print('tuning  ->', rel(p), tuning)
    m = re.search(r"^APP_VERSION = '([^']+)'", new, re.M)
    return m.group(1) if m else None


RESERVED_CONFIG_KEYS = {'cfg', 'mode'}


def write_server_config(manifest, tuning, reset=False):
    """SEED, not overwrite (unless `reset`): firmware/docs/camera_operation.md §1 —
    the device page's settings form is the live source of truth once a
    board has pulled its first config. If <id>.json does not exist yet (or
    `reset`), it is written straight from the workstation `tuning` (`cfg`
    bumps only if that changed anything). Otherwise: start from what is
    already there; add any `tuning` key missing from it; drop any key that
    is neither a known tuning key nor in RESERVED_CONFIG_KEYS (`cfg`,
    `mode` — keys the board or the setup page writes outside of tuning);
    never touch a value already present. `cfg` bumps only if the result
    (minus `cfg`) differs from what was there. Any key present in both
    where the value differs is printed as a `drift` line — a phone/field
    edit the operator should see."""
    p = sensorhub_dir() / 'config' / ('%s.json' % manifest['id'])
    p.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    if p.is_file():
        try:
            old = json.loads(p.read_text())
        except ValueError:
            pass

    if reset or not old:
        body = dict(tuning)
    else:
        body = {k: v for k, v in old.items() if k in tuning or k in RESERVED_CONFIG_KEYS}
        for k, v in tuning.items():
            if k not in body:
                body[k] = v
            elif old[k] != v:
                print('drift   %s: server=%s workstation=%s' % (k, old[k], v))

    old_body = {k: v for k, v in old.items() if k != 'cfg'}
    new_body = {k: v for k, v in body.items() if k != 'cfg'}
    if new_body == old_body:
        body['cfg'] = int(old.get('cfg', 1))
        print('server  ->', p, 'unchanged (cfg %d)' % body['cfg'])
    else:
        body['cfg'] = int(old.get('cfg', 0)) + 1
        p.write_text(json.dumps(body) + '\n')
        print('server  ->', p, 'cfg %d' % body['cfg'])


def tuning_schema(camera_dir, manifest):
    """Pure function: camera.toml's [tuning] table -> the schema dict
    written to <id>.schema.json, for the sensorhub to render a settings
    form from. `type` is derived from the Python type of each camera.toml
    default (bool checked before int, since bool is an int subclass);
    `default` is that camera.toml value (the firmware default, NOT any
    config.toml override); `help` is the trailing `# comment` on that key's
    line in camera.toml, parsed from the raw text, or "" if none. Keys are
    in the order they appear in camera.toml (dict order from tomllib, which
    matches file order)."""
    raw = (camera_dir / 'camera.toml').read_text()
    help_by_key = {}
    for line in raw.splitlines():
        m = re.match(r'^(\w+)\s*=\s*(.*)$', line)
        if not m:
            continue
        key, rest = m.group(1), m.group(2)
        if '#' in rest:
            help_by_key[key] = rest.split('#', 1)[1].strip()

    keys = []
    for name, default in manifest.get('tuning', {}).items():
        if isinstance(default, bool):
            t = 'bool'
        elif isinstance(default, int):
            t = 'int'
        elif isinstance(default, float):
            t = 'float'
        elif isinstance(default, list):
            t = 'list'
        else:
            t = 'str'
        keys.append({'name': name, 'type': t, 'default': default, 'help': help_by_key.get(name, '')})

    return {
        'id': manifest['id'],
        'camera': manifest['id'],
        'generated': datetime.date.today().isoformat(),
        'keys': keys,
    }


def write_tuning_schema(camera_dir, manifest):
    p = sensorhub_dir() / 'config' / ('%s.schema.json' % manifest['id'])
    p.parent.mkdir(parents=True, exist_ok=True)
    schema = tuning_schema(camera_dir, manifest)
    p.write_text(json.dumps(schema, indent=2) + '\n')
    print('schema  ->', p)
    return schema


def _c_escape(s):
    """Escape a string for embedding as the contents of a C string literal
    (backslash and double-quote only; the JSON text has no other bytes a C
    compiler would choke on since json.dumps defaults to ensure_ascii)."""
    return s.replace('\\', '\\\\').replace('"', '\\"')


def stamp_tuning_schema_header(camera_dir, schema):
    """firmware/docs/phone_app_plan.md decision 8: ship the schema in the firmware,
    next to tuning_defaults.h, as the exact same object write_tuning_schema
    wrote to <id>.schema.json (minified + C-escaped), so `cfg.schema` over
    BLE and the sensorhub settings form describe identical keys. Adds
    TUNING_SCHEMA_CFG only if the schema itself carries a `cfg`/`version`
    field (it does not today)."""
    minified = json.dumps(schema, separators=(',', ':'))
    if len(minified) > 4096:
        sys.exit('dustygen: tuning_schema.h JSON is %d bytes, over the 4 KB budget' % len(minified))
    p = camera_dir / 'software' / 'app' / 'main' / 'tuning_schema.h'
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '/* GENERATED by dusty cam from camera.toml — do not edit. */',
        '#ifndef DUSTY_TUNING_SCHEMA_H',
        '#define DUSTY_TUNING_SCHEMA_H',
        '',
        'static const char TUNING_SCHEMA_JSON[] = "%s";' % _c_escape(minified),
    ]
    cfg_val = schema.get('cfg', schema.get('version'))
    if cfg_val is not None:
        lines.append('static const int TUNING_SCHEMA_CFG = %d;' % int(cfg_val))
    lines += ['', '#endif /* DUSTY_TUNING_SCHEMA_H */', '']
    p.write_text('\n'.join(lines))
    print('schema  ->', rel(p), '(%d bytes)' % len(minified))
    return p


def bundle(camera_dir):
    out = camera_dir / 'software' / 'build' / 'app.py'
    subprocess.run([sys.executable, str(bundle_script(camera_dir)), str(camera_dir), '-o', str(out)], check=True)
    return out


def stage(manifest, app_py, version):
    if not version:
        sys.exit('APP_VERSION not found in board.py; cannot stage')
    d = sensorhub_dir() / 'firmware'
    d.mkdir(parents=True, exist_ok=True)
    (d / ('%s.py' % manifest['id'])).write_text(app_py.read_text())
    (d / ('%s.version' % manifest['id'])).write_text(version + '\n')
    print('staged  ->', d / ('%s.py' % manifest['id']), 'version', version)


# shared by both runtimes ----------------------------------------------

def ensure_ble_key(sec_path: Path, sec: dict):
    """secrets.toml [ble] key: the one owner HMAC key used to authenticate
    the phone app over BLE (firmware/docs/phone_app_plan.md decisions 5, 7). Returns
    (key, generated). If secrets.toml has no [ble] key yet, generates one
    with `secrets.token_hex(32)` (64 hex chars) and writes it back into the
    file: under an existing `[ble]` header if there is one (e.g. the section
    exists but is missing `key`), else as a new `[ble]` section appended at
    the end. Never overwrites an existing key."""
    ble = sec.get('ble', {})
    key = ble.get('key')
    if key:
        return key, False
    new_key = secrets.token_hex(32)
    text = sec_path.read_text()
    if re.search(r'^\[ble\]\s*$', text, re.M):
        text = re.sub(r'(^\[ble\]\s*\n)', r'\1key = "%s"\n' % new_key, text, count=1, flags=re.M)
    else:
        if text and not text.endswith('\n'):
            text += '\n'
        text += '\n[ble]\nkey = "%s"\n' % new_key
    sec_path.write_text(text)
    return new_key, True


def wifi_creds(sec, manifest):
    """[hotspot] ssid/password when the manifest needs a phone hotspot,
    else [wifi]. Shared by the micropython and espidf paths. Exits with a
    clear message if [hotspot] is required but missing (or incomplete) in
    secrets.toml."""
    if 'hotspot' in manifest.get('capabilities', []):
        hotspot = sec.get('hotspot') or {}
        if not hotspot.get('ssid') or not hotspot.get('password'):
            sys.exit(
                "dustygen: %r needs a phone hotspot (capabilities include "
                "\"hotspot\") but ~/.dusty/secrets.toml has no [hotspot].\n"
                "Add to ~/.dusty/secrets.toml:\n"
                "[hotspot]\nssid = \"...\"\npassword = \"...\"\n" % manifest['id']
            )
        return hotspot['ssid'], hotspot['password']
    wifi = sec['wifi']
    return wifi['ssid'], wifi['password']


# ---------------------------------------------------------------- espidf ---

def remove_stale_sdkconfig(app_dir: Path):
    """ESP-IDF's kconfgen loads SDKCONFIG_DEFAULTS (sdkconfig.defaults,
    sdkconfig.secrets) first and then any existing `sdkconfig`/
    `sdkconfig.old` with replace=False -- so a stale `sdkconfig` WINS over
    a freshly generated `sdkconfig.secrets`. Left alone, a `--blank` fleet
    image build would ship whatever identity/ble_key/credentials happened
    to be in the last `sdkconfig` (review finding: this shipped the owner's
    ble_key and Wi-Fi/token in a "blank" .bin). Delete both generated
    build-tree files (never `sdkconfig.defaults` or `sdkconfig.secrets`
    themselves) so the next `idf.py build` regenerates `sdkconfig` from the
    defaults alone. Generic on `app_dir` (the project's software/app/), so
    it applies to any espidf camera dustygen targets, not just xiaocam1."""
    removed = [name for name in ('sdkconfig', 'sdkconfig.old') if (app_dir / name).is_file()]
    for name in removed:
        (app_dir / name).unlink()
    if removed:
        print('sdkconfig -> removed stale %s in %s (rebuild regenerates from defaults)'
              % (', '.join(removed), rel(app_dir)))


def gen_secrets_espidf(camera_dir, conf, sec, manifest, public, blank=False, ble_key=''):
    """blank=True builds the fleet image (firmware/docs/phone_app_plan.md decision
    7): identity and credentials are written empty so one .bin can be
    flashed to any board, then given identity later over BLE by the phone
    app (NVS `ident`; NVS wins over these compiled-in `CONFIG_DUSTY_*`
    fallbacks). SERVER_PORT/SERVER_TLS are not identity and stay as
    computed either way. `ble_key` (secrets.toml [ble] key, see
    ensure_ble_key) is always stamped in the non-blank case; blank leaves
    it empty too, since an unprovisioned board must not carry the owner
    key until `prov.set` writes it into NVS."""
    srv = conf['server']
    port = int(srv['public_port'] if public else srv.get('gate_port', 8089))
    tls = bool(public)
    if blank:
        device, ssid, password, host, blob_token, ble_key_out = '', '', '', '', '', ''
    else:
        device = manifest['id']
        ssid, password = wifi_creds(sec, manifest)
        host = srv['public_host'] if public else srv['host']
        blob_token = sec['sensorhub']['blob_token']
        ble_key_out = ble_key
    out = [
        '# GENERATED by dusty cam from ~/.dusty/ — do not edit; not OTA-managed (flashed via sdkconfig, USB only).',
        '# camera: %s  path: %s%s' % (manifest['id'], 'public (TLS)' if public else 'LAN (gate)',
                                       '  (BLANK fleet image: identity empty)' if blank else ''),
        '# Tuning is NOT here: it is stamped into main/tuning_defaults.h and served at /config/%s.' % manifest['id'],
        '',
        'CONFIG_DUSTY_DEVICE="%s"' % device,
        'CONFIG_DUSTY_WIFI_SSID="%s"' % ssid,
        'CONFIG_DUSTY_WIFI_PASS="%s"' % password,
        'CONFIG_DUSTY_SERVER_HOST="%s"' % host,
        'CONFIG_DUSTY_SERVER_PORT=%d' % port,
        'CONFIG_DUSTY_SERVER_TLS=%s' % ('y' if tls else 'n'),
        'CONFIG_DUSTY_BLOB_TOKEN="%s"' % blob_token,
        'CONFIG_DUSTY_BLE_KEY="%s"' % ble_key_out,
    ]
    p = camera_dir / 'software' / 'app' / 'sdkconfig.secrets'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('\n'.join(out) + '\n')
    print('secrets ->', rel(p), host or '(blank)', port, 'tls' if tls else 'plain')
    remove_stale_sdkconfig(p.parent)
    if blank:
        print('secrets  -> after building, verify with: dusty cam %s --verify-blank' % rel(camera_dir))


def _c_string(s):
    return '"%s"' % str(s).replace('\\', '\\\\').replace('"', '\\"')


def _c_float(v):
    s = repr(float(v))
    if '.' not in s and 'e' not in s and 'E' not in s:
        s += '.0'
    return s


def _espidf_define(key, value):
    """One tuning key -> a list of `#define DUSTY_DEF_<KEY> ...` lines."""
    ident = 'DUSTY_DEF_' + key.upper()
    if key == 'keep_labels':
        items = ','.join(_c_string(v) for v in value)
        return ['#define %s {%s}' % (ident, items),
                '#define %s_N %d' % (ident, len(value))]
    if isinstance(value, bool):
        return ['#define %s %d' % (ident, 1 if value else 0)]
    if isinstance(value, float):
        return ['#define %s %s' % (ident, _c_float(value))]
    if isinstance(value, int):
        return ['#define %s %d' % (ident, value)]
    if isinstance(value, str):
        return ['#define %s %s' % (ident, _c_string(value))]
    sys.exit('dustygen: tuning key %r has an unsupported type for espidf: %r' % (key, value))


def stamp_tuning_espidf(camera_dir, tuning):
    p = camera_dir / 'software' / 'app' / 'main' / 'tuning_defaults.h'
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '/* GENERATED by dusty cam from ~/.dusty/ and camera.toml — do not edit. */',
        '#ifndef DUSTY_TUNING_DEFAULTS_H',
        '#define DUSTY_TUNING_DEFAULTS_H',
        '',
    ]
    for k, v in tuning.items():
        lines += _espidf_define(k, v)
    lines += ['', '#endif /* DUSTY_TUNING_DEFAULTS_H */', '']
    p.write_text('\n'.join(lines))
    print('tuning  ->', rel(p), tuning)


def version_espidf(camera_dir):
    p = camera_dir / 'software' / 'app' / 'version.txt'
    if not p.is_file():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('0.1.0-xiao\n')
        print('version ->', rel(p), '0.1.0-xiao (created)')
    return p.read_text().strip()


def stage_espidf(camera_dir, manifest, version):
    b = camera_dir / 'software' / 'app' / 'build' / ('%s.bin' % manifest['id'])
    if not b.is_file():
        sys.exit('dustygen: %s not found; build the app first (`make -C %s build`)'
                  % (rel(b), rel(camera_dir / 'software' / 'app')))
    d = sensorhub_dir() / 'firmware'
    d.mkdir(parents=True, exist_ok=True)
    (d / ('%s.bin' % manifest['id'])).write_bytes(b.read_bytes())
    (d / ('%s.version' % manifest['id'])).write_text(version + '\n')
    print('staged  ->', d / ('%s.bin' % manifest['id']), 'version', version)


def cmd_verify_blank(camera_dir, conf, sec, manifest):
    """`dustygen --verify-blank <camera>`: after building a --blank fleet
    image (`idf.py build`), check that `build/<id>.bin` embeds none of the
    owner's secrets -- the review finding this closes (a stale `sdkconfig`
    could win over `sdkconfig.secrets` and ship real identity/credentials
    in a "blank" binary; see remove_stale_sdkconfig). Byte-searches the
    raw .bin for each secret's UTF-8 bytes (no `strings` dependency).
    Never prints a secret value: on failure, only the offending item's
    name is reported."""
    b = camera_dir / 'software' / 'app' / 'build' / ('%s.bin' % manifest['id'])
    if not b.is_file():
        sys.exit('dustygen: %s not found; build the blank image first (`idf.py build`)' % rel(b))
    data = b.read_bytes()
    ble_key, _generated = ensure_ble_key(DUSTY / 'secrets.toml', sec)
    ssid, password = wifi_creds(sec, manifest)
    token = sec['sensorhub']['blob_token']
    checks = [
        ('ble_key', ble_key),
        ('wifi_pass', password),
        ('token', token),
        ('ssid', ssid),
    ]
    for name, secret in checks:
        if secret and secret.encode('utf-8') in data:
            sys.exit('dustygen: --verify-blank FAILED: %s embeds %s (value withheld; '
                      'check for a stale sdkconfig -- see remove_stale_sdkconfig)' % (rel(b), name))
    print('verify-blank -> OK:', rel(b), '(%d bytes, no ble_key/wifi_pass/token/ssid bytes found)' % len(data))



def cmd_stage_release(camera_dir: Path, tag: str, repo: str):
    """Stage the exact bytes a published release shipped, for pull OTA.

    `--stage` publishes whatever is in the local build directory, which is the
    right thing while developing on the LAN. For a camera in the field the
    firmware it pulls should be the artifact a tag produced and the browser
    flasher hands out, not a rebuild that merely ought to match -- OCCT, IDF and
    toolchain versions all drift. This downloads the release asset, checks it
    against the release's own SHA256SUMS, and only then writes it into
    $SENSORHUB_DIR/firmware.
    """
    import hashlib
    import tempfile

    manifest = tomllib.loads((camera_dir / 'camera.toml').read_text())
    dev_id = manifest['id']
    rel = manifest.get('release') or {}
    kind = rel.get('ota')
    if kind not in ('bin', 'py'):
        sys.exit('%s: [release] ota must be "bin" or "py", not %r' % (dev_id, kind))

    version = tag.split('-', 1)[1] if '-' in tag else tag
    want = '%s-%s.%s' % (rel.get('artifact', dev_id), version, kind)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        r = subprocess.run(['gh', 'release', 'download', tag, '--repo', repo,
                            '--dir', str(tmp), '--pattern', want,
                            '--pattern', 'SHA256SUMS', '--clobber'],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit('gh release download %s failed: %s' % (tag, r.stderr.strip()))
        asset = tmp / want
        if not asset.is_file():
            sys.exit('release %s has no asset named %s' % (tag, want))

        sums = (tmp / 'SHA256SUMS')
        if sums.is_file():
            expected = {}
            for line in sums.read_text().split('\n'):
                if '  ' in line:
                    digest, name = line.split('  ', 1)
                    expected[name.strip()] = digest.strip()
            have = hashlib.sha256(asset.read_bytes()).hexdigest()
            if want in expected and expected[want] != have:
                sys.exit('%s does not match the release SHA256SUMS\n'
                         '  release: %s\n  download: %s' % (want, expected[want], have))
        else:
            print('warning: release %s ships no SHA256SUMS; staging unverified' % tag)

        d = sensorhub_dir() / 'firmware'
        d.mkdir(parents=True, exist_ok=True)
        out = d / ('%s.%s' % (dev_id, kind))
        out.write_bytes(asset.read_bytes())
        (d / ('%s.version' % dev_id)).write_text(version + '\n')
        print('staged  ->', out, 'version', version, '(from %s %s)' % (repo, tag))


def cmd_phone_json():
    """firmware/docs/phone_app_plan.md decision 7: write ~/.dusty/dusty_phone.json,
    the one file the Android app imports (system file picker) to learn the
    server, hotspot creds, the owner's ble_key and the known camera ids.
    Always the public server path: a field camera has no LAN to
    reach a LAN gate on. `cameras` is every `runtime = "espidf"` manifest
    under cameras/ — BLE (and so the phone app) is an ESP-IDF component;
    no micropython/cpython camera has it. Prints only the path (mode 0600)."""
    conf = tomllib.loads((DUSTY / 'config.toml').read_text())
    sec = tomllib.loads((DUSTY / 'secrets.toml').read_text())
    srv = conf['server']
    hotspot = sec.get('hotspot') or {}
    if not hotspot.get('ssid') or not hotspot.get('password'):
        sys.exit(
            "dustygen: --phone-json needs ~/.dusty/secrets.toml [hotspot] (ssid, password).\n"
            "Add to ~/.dusty/secrets.toml:\n[hotspot]\nssid = \"...\"\npassword = \"...\"\n"
        )
    ble_key, _generated = ensure_ble_key(DUSTY / 'secrets.toml', sec)

    # The fleet the phone should know about. `[phone] cameras = [...]` in
    # config.toml is authoritative when present, so this tool can run outside a
    # firmware checkout. Without it, fall back to scanning the
    # repo for BLE-capable cameras -- the runtime is a manifest fact, and
    # config.toml does not carry it.
    listed = (conf.get('phone') or {}).get('cameras')
    if listed:
        cameras = [{'id': i} for i in listed]
    else:
        # DUSTY_CAMERAS_DIR points the scan at a firmware checkout; without it
        # the guess is firmware/cameras/ in the checkout this module runs from.
        cams = Path(os.environ.get('DUSTY_CAMERAS_DIR', str(FIRMWARE / 'cameras')))
        cameras = []
        for manifest_path in sorted(cams.glob('*/camera.toml')):
            m = tomllib.loads(manifest_path.read_text())
            if m.get('runtime') == 'espidf':
                cameras.append({'id': m['id']})

    doc = {
        'v': 1,
        'server': {
            'host': srv['public_host'],
            'port': srv['public_port'],
            'tls': True,
            'token': sec['sensorhub']['blob_token'],
        },
        'hotspot': {'ssid': hotspot['ssid'], 'pass': hotspot['password']},
        'ble_key': ble_key,
        'cameras': cameras,
    }
    p = DUSTY / 'dusty_phone.json'
    p.write_text(json.dumps(doc, indent=2) + '\n')
    os.chmod(p, 0o600)
    print(p)


def add_arguments(ap):
    """The flags, shared by `dusty-cam` and the `dusty cam` plugin parser."""
    ap.add_argument('camera', type=Path, nargs='?', default=None,
                     help='camera directory (not needed with --phone-json)')
    ap.add_argument('--public', action='store_true')
    ap.add_argument('--lan', action='store_true',
                     help='force the LAN gate (overrides the --public default for hotspot cameras)')
    ap.add_argument('--stage', action='store_true', help='copy the build to $SENSORHUB_DIR/firmware for pull OTA')
    ap.add_argument('--stage-release', metavar='TAG',
                     help='stage the artifact a published release shipped, verified against\n                          its SHA256SUMS, instead of the local build')
    ap.add_argument('--release-repo', default=RELEASE_REPO,
                     help='repo holding the release (with --stage-release; default %(default)s)')
    ap.add_argument('--no-bundle', action='store_true')
    ap.add_argument('--reset-config', action='store_true',
                     help="overwrite <id>.json from the workstation tuning instead of seeding "
                          "(today's old behaviour); discards any value edited from the device page")
    ap.add_argument('--blank', action='store_true',
                     help='espidf only: build a fleet image with identity/credentials empty, '
                          'for NVS provisioning over BLE by the phone app')
    ap.add_argument('--verify-blank', action='store_true',
                     help="espidf only: after building a --blank image, check that "
                          "build/<id>.bin embeds none of ble_key/wifi_pass/token/ssid "
                          "(a stale sdkconfig can otherwise ship them; see remove_stale_sdkconfig)")
    ap.add_argument('--phone-json', action='store_true',
                     help='write ~/.dusty/dusty_phone.json for the Android app; no camera argument')
    return ap


def build_parser(prog='dusty-cam'):
    ap = argparse.ArgumentParser(prog=prog, description=DESCRIPTION)
    return add_arguments(ap)


def run(a, ap=None):
    """Run one parsed command line. `ap` is only used for its error()."""
    if a.phone_json:
        cmd_phone_json()
        return 0

    if a.camera is None:
        if ap is not None:
            ap.error('the following arguments are required: camera')
        sys.exit('dusty cam: the following arguments are required: camera')
    camera_dir = a.camera.resolve()

    # Every path below except --verify-blank writes into the hub directory;
    # resolve it now so a missing setting fails before anything is written.
    if not a.verify_blank:
        sensorhub_dir()

    # Staging a published release needs only the manifest -- no workstation
    # config, no secrets, no local build. It is the one path that works on a
    # machine that has never built this camera.
    if a.stage_release:
        cmd_stage_release(camera_dir, a.stage_release, a.release_repo)
        return 0

    conf, sec, manifest = load(camera_dir)
    runtime = manifest.get('runtime')

    if a.verify_blank:
        if runtime != 'espidf':
            sys.exit('dustygen: --verify-blank is only implemented for espidf cameras')
        cmd_verify_blank(camera_dir, conf, sec, manifest)
        return 0

    if a.public and a.lan:
        sys.exit('dustygen: --public and --lan are mutually exclusive')
    # --public is the default for any camera whose capabilities include
    # "hotspot" (it has no LAN to reach the gate on); --lan forces it off.
    public = a.public or (not a.lan and 'hotspot' in manifest.get('capabilities', []))

    if a.blank and runtime != 'espidf':
        sys.exit('dustygen: --blank is only implemented for espidf cameras')

    if runtime == 'micropython':
        gen_secrets_micropython(camera_dir, conf, sec, manifest, public)
        tuning = tuning_for(camera_dir, conf, manifest)
        version = stamp_tuning(camera_dir, tuning)
        write_server_config(manifest, tuning, reset=a.reset_config)
        write_tuning_schema(camera_dir, manifest)
        if not a.no_bundle:
            out = bundle(camera_dir)
            if a.stage:
                stage(manifest, out, version)
    elif runtime == 'espidf':
        # A public fleet image must not depend on, read into its generated
        # config, or create an owner's BLE key. Non-blank builds keep the
        # existing generate-once behavior.
        if a.blank:
            ble_key, ble_generated = '', False
        else:
            ble_key, ble_generated = ensure_ble_key(DUSTY / 'secrets.toml', sec)
        gen_secrets_espidf(camera_dir, conf, sec, manifest, public, blank=a.blank, ble_key=ble_key)
        if ble_generated:
            print('ble_key ->', DUSTY / 'secrets.toml', '(generated new [ble] key)')
        tuning = tuning_for(camera_dir, conf, manifest)
        stamp_tuning_espidf(camera_dir, tuning)
        write_server_config(manifest, tuning, reset=a.reset_config)
        schema = write_tuning_schema(camera_dir, manifest)
        stamp_tuning_schema_header(camera_dir, schema)
        version = version_espidf(camera_dir)
        if a.stage:
            stage_espidf(camera_dir, manifest, version)
    else:
        sys.exit('dustygen: runtime %r not implemented yet (micropython, espidf)' % runtime)
    return 0


def main(argv=None):
    ap = build_parser()
    return run(ap.parse_args(argv), ap)


if __name__ == '__main__':
    sys.exit(main())
