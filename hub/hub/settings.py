# Ported verbatim from sensorhub@7a5e3b7 ingest/settings.py.
# Only the storage boundary changed: per-camera config file -> `config` table (see
# hub/migrations/0001_init.sql). All conflict/generation logic is unchanged.
"""Phone-facing settings form for a camera's tuning config.

Pure functions only -- no I/O, no globals from the route handlers. The
`config` table (see hub/migrations/0001_init.sql) owns persistence now,
instead of sensorhub's per-camera config file; the DB-backed wrapper
functions at the bottom of this module do the reading/writing, and
everything above them just renders the HTML form and coerces a submitted
form (or a base-checked JSON push) back into a config dict.

Schema shape (written by dustygen, stored as `config.schema_json`):

    {"id": "n6cam", "camera": "openmv_n6", "generated": "2026-09-13",
     "keys": [{"name": "period_s", "type": "int", "default": 30,
               "help": "wake interval"},
              {"name": "keep_labels", "type": "list",
               "default": ["animal", "person"], "help": ""},
              {"name": "keep_all", "type": "bool", "default": false,
               "help": "keep frames the model rejects"}]}

types: int, float, bool, str, list (list of str, edited comma-separated).

Config shape (`config.json`, the live config the camera pulls at `GET
/config/<id>`): the schema keys' values, plus an integer `cfg` version that
increments whenever a value actually changes, plus an optional `mode`
('live' or 'setup'). `cfg` is duplicated into the `config.cfg` column so it
can be queried/indexed without parsing JSON; the two must always agree --
`save_config()` below is the only writer of either.
"""
import html as _html

MODES = ('live', 'setup')


def _fmt_value(typ, val):
    """String form of a value for an <input value=...>."""
    if val is None:
        return ''
    if typ == 'list':
        return ', '.join(str(x) for x in val)
    if typ == 'bool':
        return ''            # checkboxes don't use value=
    return str(val)


def _row_html(key, current, defaults_ok=True):
    name = key['name']
    typ = key.get('type', 'str')
    help_text = key.get('help') or ''
    default = key.get('default')
    val = current[name] if name in current else default
    label = _html.escape(name)
    help_html = f'<div class="help">{_html.escape(help_text)}</div>' \
        if help_text else ''
    if typ == 'bool':
        checked = ' checked' if val else ''
        field = (f'<label class="chk"><input type="checkbox" name="{label}"'
                  f'{checked}> {label}</label>')
        return f'<div class="row">{field}{help_html}</div>'
    if typ in ('int', 'float'):
        step = '1' if typ == 'int' else 'any'
        v = _html.escape(_fmt_value(typ, val))
        field = (f'<input type="number" step="{step}" inputmode="decimal" '
                  f'name="{label}" id="{label}" value="{v}">')
    else:                     # str or list
        v = _html.escape(_fmt_value(typ, val))
        field = (f'<input type="text" name="{label}" id="{label}" '
                  f'value="{v}">')
    return (f'<div class="row"><label for="{label}">{label}</label>'
            f'{field}{help_html}</div>')


_STYLE = """
body{background:#111;color:#eee;font-family:system-ui,-apple-system,
  sans-serif;margin:0;padding:18px 20px 48px;max-width:480px}
h1{font-size:1.25em;margin:0 0 2px}
.cfg{color:#8ab0c9;margin:0 0 18px;font-size:0.9em}
.saved{background:#173417;border:1px solid #3a7a3a;color:#bdf0bd;
  padding:10px 14px;border-radius:8px;margin-bottom:18px;font-size:0.95em}
.errors{background:#3a1717;border:1px solid #a34;color:#fbb;
  padding:10px 14px;border-radius:8px;margin-bottom:18px;font-size:0.9em}
.errors ul{margin:4px 0 0;padding-left:1.2em}
form{display:flex;flex-direction:column;gap:16px}
.row{display:flex;flex-direction:column;gap:5px}
.row label{font-weight:600}
.help{color:#999;font-size:0.82em;font-weight:400}
input[type=text],input[type=number],select{background:#1c1c1c;
  border:1px solid #444;color:#eee;padding:10px;border-radius:8px;
  font-size:1em;width:100%;box-sizing:border-box}
label.chk{display:flex;align-items:center;gap:10px;font-weight:600}
input[type=checkbox]{width:20px;height:20px}
button{background:#2a7a4a;border:none;color:#fff;padding:13px;
  border-radius:8px;font-size:1.05em;margin-top:4px}
a{color:#8ab0c9}
.back{display:block;margin-top:20px}
"""


def render_settings(did, schema, current, saved=False):
    """Render the phone-friendly settings page for device `did`.

    `schema` is the parsed schema dict (`config.schema_json`), `current`
    the parsed config dict (`config.json`) (or {} if the camera has never
    had a config written).
    """
    current = current or {}
    keys = schema.get('keys', [])
    cfg = current.get('cfg', 0)
    mode = current.get('mode', 'live')
    if mode not in MODES:
        mode = 'live'

    rows = ''.join(_row_html(k, current) for k in keys)
    opts = ''.join(
        f'<option value="{m}"{" selected" if m == mode else ""}>{m}</option>'
        for m in MODES)
    banner = (f'<p class="saved">saved as cfg {cfg} &mdash; hold the '
               "camera's button to apply</p>") if saved else ''
    did_e = _html.escape(str(did))

    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{did_e} settings</title>
<style>{_STYLE}</style>
</head><body>
<h1>{did_e} settings</h1>
<p class="cfg">current cfg {cfg}</p>
{banner}
<form method="post" action="/d/{did_e}/settings">
{rows}
<div class="row">
<label for="mode">mode</label>
<select name="mode" id="mode">{opts}</select>
<div class="help">live = normal operation, setup = stay reachable for tuning</div>
</div>
<button type="submit">Save</button>
</form>
<a class="back" href="/d/{did_e}">&larr; back to device page</a>
</body></html>"""


def coerce_pushed(typ, val):
    """Coerce one schema-typed value from a JSON config push to its declared
    type. Unlike `_coerce` (which parses a form's raw strings), a JSON push
    already carries typed values -- this just tolerates the sloppy cases
    (a number sent as a string, a list sent as a comma string) and rejects
    the rest. Raises ValueError/TypeError on a value that doesn't fit."""
    if typ == 'bool':
        return bool(val)
    if typ == 'int':
        if isinstance(val, bool):
            raise TypeError('bool is not int')
        return int(val)
    if typ == 'float':
        if isinstance(val, bool):
            raise TypeError('bool is not float')
        return float(val)
    if typ == 'list':
        if isinstance(val, list):
            return [str(x) for x in val]
        if isinstance(val, str):
            return [x.strip() for x in val.split(',') if x.strip()]
        raise TypeError(f'cannot coerce {val!r} to list')
    return val if isinstance(val, str) else str(val)   # str + unknown types


def apply_push(schema, current, body):
    """Decide the outcome of a base-checked `POST /config/<device>` push
    (dustyphone plan §1 decision 6 / §4 "Config push"): a camera that edited
    tuning off-grid (BLE) syncs back at its next contact.

    `schema` is the existing schema dict or None, `current` the existing
    config dict (`{}` if the camera has never had a config written), `body`
    the parsed JSON request body: `{"base": int, "config": {...tuning keys,
    including the camera's own bumped "cfg"...}, "schema": {...} | null}`.

    Returns one of:
      {"status": "bad_request", "error": "..."}
      {"status": "conflict", "current": current}       -- base != current cfg
      {"status": "ok", "config": new_config, "schema": schema_to_write_or_None}

    On "ok" the camera's cfg wins (it is stored as-is, plus `cfg_src:
    "ble"`); `schema` is the schema dict to write to `config.schema_json`
    only when the push supplied one that is new or different, else None.
    Pure function: no I/O, so the DB-backed wrapper below owns
    reading/writing the row.
    """
    if not isinstance(body, dict):
        return {'status': 'bad_request', 'error': 'body must be a JSON object'}
    base = body.get('base')
    if not isinstance(base, int) or isinstance(base, bool):
        return {'status': 'bad_request', 'error': 'base must be an int'}
    config = body.get('config')
    if not isinstance(config, dict):
        return {'status': 'bad_request', 'error': 'config must be an object'}
    pushed_schema = body.get('schema')
    if pushed_schema is not None and not isinstance(pushed_schema, dict):
        return {'status': 'bad_request',
                'error': 'schema must be an object or null'}

    current = current or {}
    current_cfg = int(current.get('cfg') or 0)
    if base != current_cfg:
        return {'status': 'conflict', 'current': current}

    schema_for_coerce = pushed_schema if pushed_schema is not None else schema
    new_config = dict(config)
    if schema_for_coerce:
        for key in schema_for_coerce.get('keys', []):
            name = key.get('name')
            if name in new_config:
                try:
                    new_config[name] = coerce_pushed(
                        key.get('type', 'str'), new_config[name])
                except (ValueError, TypeError):
                    pass    # keep the camera's own value; don't fail the sync
    new_config['cfg_src'] = 'ble'
    if 'cfg' not in new_config:
        new_config['cfg'] = base + 1     # camera should always send its own

    write_schema = pushed_schema if (pushed_schema is not None
                                      and pushed_schema != schema) else None
    return {'status': 'ok', 'config': new_config, 'schema': write_schema}


def _coerce(typ, raw):
    """Coerce one submitted string value by schema type. Raises ValueError
    on a bad int/float; never raises for str/list."""
    if typ == 'int':
        return int(raw)
    if typ == 'float':
        return float(raw)
    if typ == 'list':
        return [x.strip() for x in raw.split(',') if x.strip()]
    return raw               # str (and any unknown type: pass through)


def _first(form_value):
    """form values from urllib.parse.parse_qs are lists; also accept plain
    strings so callers can pass either."""
    if isinstance(form_value, list):
        return form_value[0] if form_value else None
    return form_value


def apply_form(schema, current, form):
    """Coerce a submitted settings form into a new config dict.

    Returns (new_config, errors). On success errors is [] and new_config is
    ready to write as-is (including a bumped `cfg` if anything changed, or
    the unchanged `cfg` and an unchanged dict otherwise -- callers can test
    `new_config == current` to detect "nothing changed").
    """
    current = current or {}
    errors = []
    new_config = {}
    changed = False

    for key in schema.get('keys', []):
        name = key['name']
        typ = key.get('type', 'str')
        default = key.get('default')
        old = current[name] if name in current else default
        if typ == 'bool':
            new_val = bool(form.get(name))
        elif name not in form:
            new_val = old                # not submitted: keep unchanged
        else:
            raw = _first(form.get(name))
            raw = '' if raw is None else raw
            try:
                new_val = _coerce(typ, raw)
            except (ValueError, TypeError):
                errors.append(f"{name}: can't parse {raw!r} as {typ}")
                new_val = old
        new_config[name] = new_val
        if new_val != old:
            changed = True

    old_mode = current.get('mode')
    mode_raw = _first(form.get('mode'))
    if mode_raw in MODES:
        new_mode = mode_raw
    else:
        if mode_raw is not None and mode_raw != '':
            errors.append(f"mode: invalid value {mode_raw!r}")
        new_mode = old_mode
    # 'live' is the implied default: a config without a mode key and a form
    # that submits mode=live are the same thing, not a change
    if new_mode is not None and (old_mode is not None or new_mode != 'live'):
        new_config['mode'] = new_mode
    if (new_mode or 'live') != (old_mode or 'live'):
        changed = True

    old_cfg = int(current.get('cfg', 0))
    # a camera starts at cfg 0, so the first config ever written must be >= 1
    new_config['cfg'] = max(1, old_cfg + 1 if (changed or 'cfg' not in current) else old_cfg)

    return new_config, errors


# ---------------------------------------------------------------------------
# DB-backed I/O boundary.
#
# This is the one thing that changed in the port: sensorhub's ingest.py read
# and wrote a per-camera `<id>.json` / `<id>.schema.json` file pair around
# calls to apply_push()/apply_form() above; dustycam-hub has no ingest.py
# equivalent in scope yet, so the read/decide/write shape lives here instead,
# against the `config` table (hub/migrations/0001_init.sql). Nothing above
# this line changed: apply_push()/apply_form()/coerce_pushed() are unchanged
# pure functions operating on plain dicts, exactly as in sensorhub.
# ---------------------------------------------------------------------------
import json as _json
import time as _time


def get_config(conn, camera):
    """Read `camera`'s current (config, schema) dicts from the `config`
    table. Returns ({}, None) when the camera has no row yet -- the table
    analogue of sensorhub's "config file doesn't exist yet"."""
    row = conn.execute(
        'SELECT json, schema_json FROM config WHERE camera = ?', (camera,)
    ).fetchone()
    if row is None:
        return {}, None
    current = _json.loads(row['json']) if row['json'] else {}
    schema = _json.loads(row['schema_json']) if row['schema_json'] else None
    return current, schema


def save_config(conn, camera, config, schema, src):
    """Write `config` (and `schema`, when given) for `camera`.

    `config['cfg']` is duplicated into the `cfg` column so callers can query
    a camera's generation without parsing JSON (see the module docstring).
    `schema=None` means "leave the stored schema alone" -- the table
    equivalent of apply_push()'s "None == nothing to write" contract for
    `<id>.schema.json` in sensorhub, so a push that didn't carry a schema
    never clobbers the one already on file.
    """
    cfg = int(config.get('cfg') or 0)
    config_json = _json.dumps(config)
    now = _time.time()
    if schema is not None:
        conn.execute(
            'INSERT INTO config (camera, cfg, json, schema_json, src, updated) '
            'VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(camera) DO UPDATE SET '
            'cfg = excluded.cfg, json = excluded.json, '
            'schema_json = excluded.schema_json, src = excluded.src, '
            'updated = excluded.updated',
            (camera, cfg, config_json, _json.dumps(schema), src, now),
        )
    else:
        conn.execute(
            'INSERT INTO config (camera, cfg, json, schema_json, src, updated) '
            'VALUES (?, ?, ?, NULL, ?, ?) '
            'ON CONFLICT(camera) DO UPDATE SET '
            'cfg = excluded.cfg, json = excluded.json, '
            'src = excluded.src, updated = excluded.updated',
            (camera, cfg, config_json, src, now),
        )


def push_config(conn, camera, body):
    """DB-backed wrapper for `apply_push()`: read `camera`'s current
    (config, schema), apply the base-checked conflict/generation decision
    unchanged, persist the result on "ok", and return the same result dict
    `apply_push()` does. The decision logic (what "camera wins" means, the
    conflict/409 case, generation increment) is untouched here -- only where
    "current" comes from and where a new row gets written.
    """
    current, schema = get_config(conn, camera)
    result = apply_push(schema, current, body)
    if result['status'] == 'ok':
        save_config(conn, camera, result['config'], result['schema'], src='camera')
    return result
