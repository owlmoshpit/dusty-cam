# Ported from sensorhub@7a5e3b7 ingest/test_settings.py.
#
# The apply_form/apply_push/coerce_pushed/render_settings tests below are unchanged --
# those functions are pure (plain dicts in, plain dicts out) in the original, so the port
# didn't touch them. The push_config_* tests at the bottom are new: they exercise the
# DB-backed wrapper in hub/settings.py (get_config/save_config/push_config) against a real
# sqlite `config` table (hub/migrations/0001_init.sql) instead of sensorhub's per-camera
# `<id>.json` file, covering the same conflict/generation semantics apply_push encodes.
import json
import time

import pytest

from hub import db as hubdb
from hub.settings import (
    apply_form, apply_push, coerce_pushed, get_config, push_config,
    render_settings, save_config,
)


SCHEMA = {
    'id': 'n6cam', 'camera': 'openmv_n6', 'generated': '2026-09-13',
    'keys': [
        {'name': 'period_s', 'type': 'int', 'default': 30,
         'help': 'wake interval'},
        {'name': 'gate_pct', 'type': 'float', 'default': 60.0, 'help': ''},
        {'name': 'keep_labels', 'type': 'list',
         'default': ['animal', 'person'], 'help': ''},
        {'name': 'keep_all', 'type': 'bool', 'default': False,
         'help': 'keep frames the model rejects'},
        {'name': 'profile', 'type': 'str', 'default': 'game_lowpower',
         'help': ''},
    ],
}

CURRENT = {
    'period_s': 30, 'gate_pct': 60.0, 'keep_labels': ['animal', 'person'],
    'keep_all': False, 'profile': 'game_lowpower', 'mode': 'live', 'cfg': 5,
}


def full_form(**overrides):
    """A form dict (parse_qs shape: str -> [str]) matching CURRENT exactly,
    with overrides applied. `keep_all` omitted means the checkbox is
    unchecked (absent), matching real browser submissions."""
    form = {
        'period_s': ['30'],
        'gate_pct': ['60.0'],
        'keep_labels': ['animal, person'],
        'profile': ['game_lowpower'],
        'mode': ['live'],
    }
    form.update(overrides)
    return form


# ---- apply_form: types ----

def test_int_type():
    form = full_form(period_s=['45'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['period_s'] == 45
    assert isinstance(new_config['period_s'], int)


def test_float_type():
    form = full_form(gate_pct=['72.5'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['gate_pct'] == 72.5
    assert isinstance(new_config['gate_pct'], float)


def test_str_type():
    form = full_form(profile=['game_hipower'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['profile'] == 'game_hipower'


def test_list_type_parses_comma_separated():
    form = full_form(keep_labels=['animal, person, vehicle'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['keep_labels'] == ['animal', 'person', 'vehicle']


def test_list_type_drops_empties_and_strips():
    form = full_form(keep_labels=[' animal ,, person ,  '])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['keep_labels'] == ['animal', 'person']


# ---- apply_form: bool ----

def test_bool_absent_is_false():
    form = full_form()               # keep_all not in the form
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['keep_all'] is False


def test_bool_present_is_true():
    form = full_form(keep_all=['on'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['keep_all'] is True


# ---- apply_form: cfg bump behavior ----

def test_unchanged_keeps_cfg_and_equals_current():
    form = full_form()               # exactly matches CURRENT
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config == CURRENT
    assert new_config['cfg'] == 5


def test_changed_bumps_cfg():
    form = full_form(period_s=['45'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['cfg'] == 6
    assert new_config != CURRENT


# ---- apply_form: error handling ----

def test_bad_int_reports_error_and_keeps_old_value():
    form = full_form(period_s=['not-a-number'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert len(errors) == 1
    assert 'period_s' in errors[0]
    assert new_config['period_s'] == 30          # old value kept
    # cfg does not bump on a field that failed to parse and nothing else
    # changed
    assert new_config['cfg'] == 5


def test_bad_float_reports_error_and_keeps_old_value():
    form = full_form(gate_pct=['??'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert len(errors) == 1
    assert new_config['gate_pct'] == 60.0


# ---- apply_form: unknown keys / mode ----

def test_unknown_key_in_form_is_ignored():
    form = full_form()
    form['not_a_real_key'] = ['danger']
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert 'not_a_real_key' not in new_config


def test_mode_valid_setup():
    form = full_form(mode=['setup'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['mode'] == 'setup'
    assert new_config['cfg'] == 6


def test_mode_invalid_kept_old_and_errors():
    form = full_form(mode=['bogus'])
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert any('mode' in e for e in errors)
    assert new_config['mode'] == 'live'


def test_key_missing_from_form_keeps_old_value():
    form = full_form()
    del form['profile']
    new_config, errors = apply_form(SCHEMA, CURRENT, form)
    assert errors == []
    assert new_config['profile'] == 'game_lowpower'


def test_missing_current_falls_back_to_schema_default():
    form = full_form()
    new_config, errors = apply_form(SCHEMA, {}, form)
    assert errors == []
    assert new_config['cfg'] == 1                 # first config ever written: a camera starts at cfg 0
    assert new_config['keep_labels'] == ['animal', 'person']


# ---- render_settings: smoke test ----

def test_render_contains_every_key_and_cfg():
    html = render_settings('n6cam', SCHEMA, CURRENT)
    assert 'n6cam settings' in html
    for key in SCHEMA['keys']:
        assert key['name'] in html
    assert 'cfg 5' in html
    assert '/d/n6cam/settings' in html
    assert '/d/n6cam' in html                     # back link


def test_render_saved_banner():
    html = render_settings('n6cam', SCHEMA, CURRENT, saved=True)
    assert 'saved as cfg 5' in html


def test_render_no_saved_banner_by_default():
    html = render_settings('n6cam', SCHEMA, CURRENT)
    assert 'saved as cfg' not in html


def test_render_prefills_values():
    html = render_settings('n6cam', SCHEMA, CURRENT)
    assert 'value="30"' in html                   # period_s
    assert 'animal, person' in html                # keep_labels
    assert 'selected' in html                      # mode select


def test_render_handles_empty_current():
    html = render_settings('n6cam', SCHEMA, {})
    assert 'cfg 0' in html
    for key in SCHEMA['keys']:
        assert key['name'] in html


# ---- coerce_pushed ----

def test_coerce_pushed_int_from_string():
    assert coerce_pushed('int', '45') == 45


def test_coerce_pushed_float_from_int():
    assert coerce_pushed('float', 60) == 60.0


def test_coerce_pushed_bool_rejected_for_int():
    with pytest.raises(TypeError):
        coerce_pushed('int', True)


def test_coerce_pushed_list_passthrough():
    assert coerce_pushed('list', ['animal', 'person']) == ['animal', 'person']


def test_coerce_pushed_list_from_comma_string():
    assert coerce_pushed('list', 'animal, person') == ['animal', 'person']


def test_coerce_pushed_str_stringifies_non_str():
    assert coerce_pushed('str', 5) == '5'


# ---- apply_push: base-checked config push (POST /config/<device>) ----

PUSH_SCHEMA = SCHEMA
PUSH_CURRENT = dict(CURRENT)   # cfg 5


def push_body(**overrides):
    body = {
        'base': 5,
        'config': {
            'period_s': 45, 'gate_pct': 60.0,
            'keep_labels': ['animal', 'person'], 'keep_all': False,
            'profile': 'game_lowpower', 'mode': 'live', 'cfg': 6,
        },
        'schema': None,
    }
    body.update(overrides)
    return body


def test_push_accept_when_base_matches():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body())
    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 6
    assert result['config']['cfg_src'] == 'ble'
    assert result['config']['period_s'] == 45
    assert result['schema'] is None            # no schema was pushed


def test_push_accept_on_first_push_no_file():
    # no file yet: current is {} (cfg treated as 0), base 0 matches
    body = push_body(base=0, config={
        'period_s': 30, 'gate_pct': 60.0,
        'keep_labels': ['animal', 'person'], 'keep_all': False,
        'profile': 'game_lowpower', 'cfg': 1,
    })
    result = apply_push(PUSH_SCHEMA, {}, body)
    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 1
    assert result['config']['cfg_src'] == 'ble'


def test_push_conflict_on_base_mismatch_returns_current():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(base=3))
    assert result['status'] == 'conflict'
    assert result['current'] == PUSH_CURRENT
    assert result['current']['cfg'] == 5


def test_push_camera_cfg_wins_over_base_plus_one():
    # camera already bumped cfg past base+1 (e.g. multiple offline edits)
    body = push_body(config={**push_body()['config'], 'cfg': 9})
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, body)
    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 9


def test_push_schema_written_when_new():
    result = apply_push(None, PUSH_CURRENT, push_body(schema=PUSH_SCHEMA))
    assert result['status'] == 'ok'
    assert result['schema'] == PUSH_SCHEMA


def test_push_schema_written_when_different():
    old_schema = {**PUSH_SCHEMA, 'generated': '2026-01-01'}
    new_schema = {**PUSH_SCHEMA, 'generated': '2026-09-15'}
    result = apply_push(old_schema, PUSH_CURRENT, push_body(schema=new_schema))
    assert result['status'] == 'ok'
    assert result['schema'] == new_schema


def test_push_schema_not_rewritten_when_identical():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(schema=PUSH_SCHEMA))
    assert result['status'] == 'ok'
    assert result['schema'] is None            # nothing to write


def test_push_coerces_values_by_schema_type():
    body = push_body(config={**push_body()['config'], 'period_s': '45'})
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, body)
    assert result['status'] == 'ok'
    assert result['config']['period_s'] == 45
    assert isinstance(result['config']['period_s'], int)


def test_push_bad_coercion_keeps_camera_value_without_failing():
    body = push_body(config={**push_body()['config'], 'period_s': 'nope'})
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, body)
    assert result['status'] == 'ok'
    assert result['config']['period_s'] == 'nope'   # left as sent


# ---- apply_push: malformed body -> bad_request ----

def test_push_bad_request_not_an_object():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, ['not', 'an', 'object'])
    assert result['status'] == 'bad_request'


def test_push_bad_request_missing_base():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, {'config': {}})
    assert result['status'] == 'bad_request'


def test_push_bad_request_base_not_int():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(base='5'))
    assert result['status'] == 'bad_request'


def test_push_bad_request_base_is_bool():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(base=True))
    assert result['status'] == 'bad_request'


def test_push_bad_request_missing_config():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, {'base': 5})
    assert result['status'] == 'bad_request'


def test_push_bad_request_config_not_object():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(config=['x']))
    assert result['status'] == 'bad_request'


def test_push_bad_request_schema_not_object_or_null():
    result = apply_push(PUSH_SCHEMA, PUSH_CURRENT, push_body(schema='bad'))
    assert result['status'] == 'bad_request'


# ---- push_config: DB-backed wrapper around apply_push, against a real
# `config` table instead of sensorhub's per-camera file. ----

@pytest.fixture
def conn(tmp_path):
    # hub.db keeps a thread-local cached connection, so close() first --
    # otherwise init() with a new tmp_path would silently hand back the
    # previous test's connection/file.
    hubdb.close()
    c = hubdb.init(tmp_path / 'hub.db')
    yield c
    hubdb.close()


def test_push_config_matching_base_applies_and_increments_generation(conn):
    save_config(conn, 'n6cam', PUSH_CURRENT, PUSH_SCHEMA, src='import')  # seeds cfg 5

    result = push_config(conn, 'n6cam', push_body())  # base=5

    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 6
    assert result['config']['cfg_src'] == 'ble'

    stored, stored_schema = get_config(conn, 'n6cam')
    assert stored == result['config']
    row = conn.execute('SELECT cfg FROM config WHERE camera = ?',
                        ('n6cam',)).fetchone()
    assert row['cfg'] == 6                     # denormalized column stays in sync
    assert stored_schema == PUSH_SCHEMA        # untouched (push carried no schema)


def test_push_config_stale_base_returns_conflict_with_current(conn):
    save_config(conn, 'n6cam', PUSH_CURRENT, PUSH_SCHEMA, src='import')  # cfg 5

    result = push_config(conn, 'n6cam', push_body(base=3))

    assert result['status'] == 'conflict'
    assert result['current'] == PUSH_CURRENT
    assert result['current']['cfg'] == 5

    # a conflict must not write anything
    stored, _ = get_config(conn, 'n6cam')
    assert stored == PUSH_CURRENT
    row = conn.execute('SELECT cfg FROM config WHERE camera = ?',
                        ('n6cam',)).fetchone()
    assert row['cfg'] == 5


def test_push_config_first_push_no_row_at_all(conn):
    # camera has never been registered: no row in `config` at all, the
    # table analogue of sensorhub's "no file yet" (current == {}, cfg 0)
    body = push_body(base=0, config={
        'period_s': 30, 'gate_pct': 60.0,
        'keep_labels': ['animal', 'person'], 'keep_all': False,
        'profile': 'game_lowpower', 'cfg': 1,
    })

    result = push_config(conn, 'brandnewcam', body)

    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 1
    row = conn.execute('SELECT cfg, json FROM config WHERE camera = ?',
                        ('brandnewcam',)).fetchone()
    assert row['cfg'] == 1
    assert json.loads(row['json'])['cfg'] == 1


def test_push_config_first_push_row_seeded_at_cfg_zero(conn):
    # camera already has a row (registered) but has never been sent a
    # config: cfg = 0, json = '{}' -- the schema's own default
    conn.execute(
        "INSERT INTO config (camera, cfg, json, updated) VALUES (?, 0, '{}', ?)",
        ('freshcam', time.time()),
    )

    body = push_body(base=0, config={
        'period_s': 30, 'gate_pct': 60.0,
        'keep_labels': ['animal', 'person'], 'keep_all': False,
        'profile': 'game_lowpower', 'cfg': 1,
    })
    result = push_config(conn, 'freshcam', body)

    assert result['status'] == 'ok'
    assert result['config']['cfg'] == 1
    row = conn.execute('SELECT cfg, json FROM config WHERE camera = ?',
                        ('freshcam',)).fetchone()
    assert row['cfg'] == 1
    assert json.loads(row['json'])['cfg'] == 1
