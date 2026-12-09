"""The contract must describe the code the consumers ship.

This is the cross-language check: the C (firmware/) and the Java (phone/)
have to derive their BLE numbers from the same generated files. Since v1 both
do, so their compilers enforce the values and what is asserted here is that no
literal has crept back in, that each consumer's copy of gen/ is byte-identical
to it, plus the things no compiler can catch, like the meta key order that
`build_meta()`'s format string bakes into the wire.

Both consumers live in this repo, so a missing file is a failure, not a skip.
The firmware keeps its own narrower copy of this check in
firmware/contracts/tests/.

    uv run --no-project --with pytest python -m pytest tests -q      # from contracts/
"""
import os
import re
import sys
import tomllib
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]          # contracts/
sys.path.insert(0, str(HERE / 'gen' / 'python'))

import dusty_contract as C  # noqa: E402

# The consumers are firmware/ and phone/ beside contracts/ in this repo. The
# env overrides exist only to point the check at another checkout.
def sibling(name, env):
    p = os.environ.get(env)
    if p:
        return Path(p)
    return HERE.parent / name

FIRMWARE = sibling('firmware', 'DUSTYCAM_FIRMWARE')
PHONE = sibling('phone', 'DUSTYCAM_PHONE')

BLE_FRAME_H = FIRMWARE / 'runtime/espidf/components/dusty_ble/include/ble_frame.h'
CONTRACT_H = FIRMWARE / 'runtime/espidf/components/dusty_contract/include/dusty_contract.h'
APP_PY = FIRMWARE / 'runtime/micropython/app.py'
FRAMER_JAVA = PHONE / 'src/com/dustycam/phone/ble/Framer.java'
DUSTYLINK_JAVA = PHONE / 'src/com/dustycam/phone/ble/DustyLink.java'
META_TESTS = [
    FIRMWARE / 'cameras/rt1062cam/tests/test_rt1062_app.py',
    FIRMWARE / 'cameras/n6cam/tests/test_n6_app.py',
    FIRMWARE / 'runtime/tests/test_game.py',
]


def need(*paths):
    missing = [p for p in paths if not p.exists()]
    if missing:
        pytest.fail('consumer file missing (moved or renamed?): %s' % missing[0])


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


# ---------- cross-language: the C and the Java must agree ----------

def test_c_and_java_both_derive_from_the_vendored_contract():
    """Since v1 both consumers include the generated constants instead of
    restating them: ble_frame.h defines BLE_FRAME_* as DUSTY_BLE_*, and
    Framer.java assigns Contract.BLE_*. Their compilers enforce the values, so
    what is checked here is that no literal has crept back in."""
    need(BLE_FRAME_H, FRAMER_JAVA)
    c = BLE_FRAME_H.read_text()
    assert '#include "dusty_contract.h"' in c
    for name, want in {
            'BLE_FRAME_HDR_LEN': 'DUSTY_BLE_HDR_LEN',
            'BLE_FRAME_FLAG_LAST': 'DUSTY_BLE_FLAG_LAST',
            'BLE_FRAME_LIMIT_REQUEST': 'DUSTY_BLE_LIMIT_REQUEST',
            'BLE_FRAME_LIMIT_DATA': 'DUSTY_BLE_LIMIT_DATA'}.items():
        m = re.search(r'^#define\s+%s\s+(\S+)' % name, c, re.M)
        assert m and m.group(1) == want, name

    j = FRAMER_JAVA.read_text()
    for name, want in {'HEADER_LEN': 'Contract.BLE_HEADER_LEN',
                       'FLAG_LAST': 'Contract.BLE_FLAG_LAST',
                       'REQ_MAX': 'Contract.BLE_LIMIT_REQUEST',
                       'DATA_MAX': 'Contract.BLE_LIMIT_DATA'}.items():
        m = re.search(r'static final int %s\s*=\s*([^;]+);' % name, j)
        assert m and m.group(1).strip() == want, name


def test_the_vendored_headers_carry_what_the_generator_emitted():
    """...and both vendored copies still equal this repo's gen/."""
    need(CONTRACT_H)
    d = defines(CONTRACT_H)
    assert d['DUSTY_BLE_HDR_LEN'] == C.BLE_HEADER_LEN
    assert d['DUSTY_BLE_LIMIT_REQUEST'] == C.BLE_LIMIT_REQUEST
    assert d['DUSTY_BLE_LIMIT_RESPONSE'] == C.BLE_LIMIT_RESPONSE
    assert d['DUSTY_BLE_LIMIT_DATA'] == C.BLE_LIMIT_DATA


# ---------- the consumers' copies are the generator's output ----------

def test_consumer_copies_are_byte_identical_to_gen():
    """firmware and phone compile/bundle in-place copies of gen/ (the xiaocam1
    container mounts only firmware/). contracts/tools/contractgen writes them;
    this fails if one was hand-edited or not regenerated."""
    copies = {
        'python/dusty_contract.py': FIRMWARE / 'runtime/micropython/contract.py',
        'c/dusty_contract.h': CONTRACT_H,
        'java/Contract.java': PHONE / 'src/com/dustycam/phone/Contract.java',
    }
    need(*copies.values())
    for rel, copy in copies.items():
        assert copy.read_bytes() == (HERE / 'gen' / rel).read_bytes(), (
            '%s differs from contracts/gen/%s: run contracts/tools/contractgen' % (copy, rel))


# ---------- Java: phone/ ----------

def test_uuid_base_matches_contract():
    need(DUSTYLINK_JAVA)
    src = DUSTYLINK_JAVA.read_text()
    m = re.search(r'BASE_FMT\s*=\s*([^;]+);', src)
    assert m, 'BASE_FMT not found in DustyLink.java'
    assert m.group(1).strip() == 'Contract.BLE_UUID_BASE_FMT', (
        'DustyLink hardcodes the UUID base again: %s' % m.group(1))

    chars = dict(re.findall(r'(\w+)_UUID\s*=\s*uuid\(0x([0-9a-fA-F]+)\)', src))
    for name, xx in chars.items():
        key = 'service' if name == 'SVC' else name.lower()
        if key in C.BLE_CHARS:
            assert C.BLE_CHARS[key] == int(xx, 16), name


# ---------- MicroPython: the meta keys ----------

def test_standard_meta_sets_match_contract():
    """STANDARD_META is copy-pasted into three test files."""
    need(*META_TESTS)
    for p in META_TESTS:
        m = re.search(r'STANDARD_META = \{([^}]+)\}', p.read_text())
        assert m, p
        keys = set(re.findall(r"'(\w+)'", m.group(1)))
        assert keys == set(C.META_KEYS), p


def test_build_meta_emits_the_contract_keys_in_order():
    """app.py hand-formats the meta JSON with a % string, so the key ORDER is
    part of the wire format."""
    need(APP_PY)
    src = APP_PY.read_text()
    # from `return (` so the docstring (which contains an escaped apostrophe)
    # cannot derail the string-literal scan, up to the `% (` that ends the
    # format and begins its arguments.
    body = src.split('def build_meta(', 1)[1].split('return (', 1)[1]
    fmt = ''.join(re.findall(r"'([^']*)'", body.split('% (', 1)[0]))
    assert re.findall(r'"(\w+)":', fmt) == list(C.META_ORDER)


# ---------- the mesh grammar parses its own examples ----------

def test_mesh_patterns_match_their_examples():
    mesh = tomllib.loads((HERE / 'mesh/lines.toml').read_text())
    for name, u in mesh['uplink'].items():
        assert re.match(u['pattern'], u['example']), name
