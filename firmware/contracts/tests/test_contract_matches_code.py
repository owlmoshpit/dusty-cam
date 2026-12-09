"""The contract must describe the firmware that exists today.

The firmware's side of it only. The contract itself is ../contracts/ (the
top-level contracts/ of this repo). Since contracts v1 the C source includes
the generated header instead of restating its numbers, so the compiler
enforces the values and what is left to check here is that no literal has crept
back in, and that the firmware's copy of the header still carries what the
generator emitted.

The cross-language check — that the C and the Java both derive from the same
contract — is ../../contracts/tests/test_contract_matches_code.py.

    uv run --no-project --with pytest python -m pytest contracts/tests -q    # from firmware/
"""
import re
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]          # firmware/
CONTRACTS = ROOT.parent / 'contracts'               # the repo's one contract
sys.path.insert(0, str(CONTRACTS / 'gen' / 'python'))

import dusty_contract as C  # noqa: E402

BLE_FRAME_H = ROOT / 'runtime/espidf/components/dusty_ble/include/ble_frame.h'
CONTRACT_H = ROOT / 'runtime/espidf/components/dusty_contract/include/dusty_contract.h'
APP_PY = ROOT / 'runtime/micropython/app.py'


def need(*paths):
    """Every path here is in this repo, so a miss means a rename, not a split."""
    missing = [q for q in paths if not q.exists()]
    if missing:
        pytest.skip('moved or renamed in this repo: %s' % missing[0])


META_TESTS = [
    ROOT / 'cameras/rt1062cam/tests/test_rt1062_app.py',
    ROOT / 'cameras/n6cam/tests/test_n6_app.py',
    ROOT / 'runtime/tests/test_game.py',
]


def defines(path):
    """#define NAME VALUE -> {NAME: int}, for the numeric ones."""
    out = {}
    for m in re.finditer(r'^#define\s+(\w+)\s+(.+)$', path.read_text(), re.M):
        name, raw = m.group(1), m.group(2).strip()
        raw = re.sub(r'/\*.*?\*/', '', raw).strip().rstrip('u')
        # (4u * 1024u) style
        expr = raw.strip('()').replace('u', '')
        if re.fullmatch(r'[\d\sxXa-fA-F*+]+', expr):
            try:
                out[name] = eval(expr)  # noqa: S307 - our own header, digits only
            except Exception:
                pass
    return out


# ---------- C: runtime/espidf/components/dusty_ble ----------

def test_c_ble_frame_derives_from_the_contract():
    """ble_frame.h used to restate the eight numbers the phone also carries;
    since contracts v1 it includes dusty_contract.h and defines each
    BLE_FRAME_* as the matching DUSTY_BLE_*. That is stronger than this test
    comparing values -- the compiler now enforces it -- so what is checked here
    is that no literal has crept back in."""
    need(BLE_FRAME_H)
    src = BLE_FRAME_H.read_text()
    assert '#include "dusty_contract.h"' in src

    pairs = {
        'BLE_FRAME_HDR_LEN': 'DUSTY_BLE_HDR_LEN',
        'BLE_FRAME_FLAG_LAST': 'DUSTY_BLE_FLAG_LAST',
        'BLE_FRAME_FLAG_BIN': 'DUSTY_BLE_FLAG_BIN',
        'BLE_FRAME_FLAG_ERR': 'DUSTY_BLE_FLAG_ERR',
        'BLE_FRAME_LIMIT_REQUEST': 'DUSTY_BLE_LIMIT_REQUEST',
        'BLE_FRAME_LIMIT_RESPONSE': 'DUSTY_BLE_LIMIT_RESPONSE',
        'BLE_FRAME_LIMIT_DATA': 'DUSTY_BLE_LIMIT_DATA',
        'BLE_FRAME_BIN_PREFIX_LEN': 'DUSTY_BLE_BIN_PREFIX_LEN',
    }
    for name, want in pairs.items():
        m = re.search(r'^#define\s+%s\s+(\S+)' % name, src, re.M)
        assert m, name
        assert m.group(1) == want, (
            '%s is %r; it must be %s so the contract stays the only place the '
            'value is written' % (name, m.group(1), want))


def test_the_contract_header_still_carries_the_values():
    """...and the header those symbols come from is the vendored contract."""
    need(CONTRACT_H)
    d = defines(CONTRACT_H)
    assert d['DUSTY_BLE_HDR_LEN'] == C.BLE_HEADER_LEN
    assert d['DUSTY_BLE_FLAG_LAST'] == C.BLE_FLAG_LAST
    assert d['DUSTY_BLE_LIMIT_REQUEST'] == C.BLE_LIMIT_REQUEST
    assert d['DUSTY_BLE_LIMIT_RESPONSE'] == C.BLE_LIMIT_RESPONSE
    assert d['DUSTY_BLE_LIMIT_DATA'] == C.BLE_LIMIT_DATA
    assert d['DUSTY_BLE_BIN_PREFIX_LEN'] == C.BLE_BIN_PREFIX_LEN


# ---------- MicroPython: the meta keys ----------

def test_standard_meta_sets_match_contract():
    """STANDARD_META is copy-pasted into three test files."""
    for p in META_TESTS:
        m = re.search(r'STANDARD_META = \{([^}]+)\}', p.read_text())
        assert m, p
        keys = set(re.findall(r"'(\w+)'", m.group(1)))
        assert keys == set(C.META_KEYS), p


def test_build_meta_emits_the_contract_keys_in_order():
    """app.py hand-formats the meta JSON with a % string, so the key ORDER is
    part of the wire format."""
    src = APP_PY.read_text()
    # from `return (` so the docstring (which contains an escaped apostrophe)
    # cannot derail the string-literal scan, up to the `% (` that ends the
    # format and begins its arguments.
    body = src.split('def build_meta(', 1)[1].split('return (', 1)[1]
    fmt = ''.join(re.findall(r"'([^']*)'", body.split('% (', 1)[0]))
    assert re.findall(r'"(\w+)":', fmt) == list(C.META_ORDER)


# ---------- the mesh grammar parses its own examples ----------

def test_mesh_patterns_match_their_examples():
    mesh = tomllib.loads((CONTRACTS / 'mesh/lines.toml').read_text())
    for name, u in mesh['uplink'].items():
        assert re.match(u['pattern'], u['example']), name
