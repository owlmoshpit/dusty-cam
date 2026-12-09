"""Host tests for meshcore.py (MeshCore group-text packet encode/decode).
Uses the shared boardstubs (no board, no radio) plus the `cryptography`
package as an independent reference for the AES-128-ECB implementation:

    cd firmware && uv run --offline --no-project \
        --with pytest --with cryptography python -m pytest \
        runtime/tests/test_meshcore.py -q
"""
import hmac
import os
import random

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import meshcore

FIPS_KEY = bytes.fromhex('000102030405060708090a0b0c0d0e0f')
FIPS_PLAIN = bytes.fromhex('00112233445566778899aabbccddeeff')
FIPS_CIPHER = bytes.fromhex('69c4e0d86a7b0430d8cdb78070b4c55a')


def _ref_aes_ecb_encrypt(key, data):
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(data) + enc.finalize()


def _ref_aes_ecb_decrypt(key, data):
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(data) + dec.finalize()


# ---------- (1) pure-Python AES-128 vs `cryptography` + FIPS-197 vector ----------

def test_aes_matches_fips197_vector():
    assert meshcore._aes128_ecb_encrypt_py(FIPS_KEY, FIPS_PLAIN) == FIPS_CIPHER
    assert meshcore._aes128_ecb_decrypt_py(FIPS_KEY, FIPS_CIPHER) == FIPS_PLAIN


def test_aes_matches_cryptography_on_random_blocks():
    rng = random.Random(1234)
    for _ in range(8):
        key = bytes(rng.randrange(256) for _ in range(16))
        data = bytes(rng.randrange(256) for _ in range(16 * rng.randint(1, 4)))
        assert meshcore._aes128_ecb_encrypt_py(key, data) == _ref_aes_ecb_encrypt(key, data)
        ct = _ref_aes_ecb_encrypt(key, data)
        assert meshcore._aes128_ecb_decrypt_py(key, ct) == _ref_aes_ecb_decrypt(key, ct)


# ---------- (2) hand-rolled HMAC-SHA256 vs Python's hmac ----------

def test_hmac_sha256_matches_stdlib_hmac():
    rng = random.Random(99)
    for _ in range(5):
        key = os.urandom(rng.choice((10, 32, 64, 100)))
        msg = os.urandom(rng.randrange(0, 200))
        assert meshcore._hmac_sha256(key, msg) == hmac.new(key, msg, 'sha256').digest()


# ---------- (3) Public channel hash + secret ----------

def test_public_channel_hash_and_secret():
    import base64
    import hashlib
    psk = base64.b64decode(meshcore.PUBLIC_CHANNEL_PSK_B64)
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    assert len(secret) == 32
    assert secret[:16] == psk
    assert secret[16:] == b'\x00' * 16
    assert chash == hashlib.sha256(psk).digest()[0]


# ---------- (4) round trip ----------

def test_round_trip_public_channel():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    ts = 1_700_000_000
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'motion detected', ts)

    assert raw[0] == 0x15
    assert raw[1] == 0
    ciphertext = raw[2 + 3:]
    assert len(ciphertext) % 16 == 0
    assert len(raw) <= 2 + 184

    parsed = meshcore.mc_parse(raw, secret, chash)
    assert parsed is not None
    assert parsed['timestamp'] == ts
    assert parsed['flags'] == 0
    assert parsed['sender'] == 'cam1'
    assert parsed['text'] == 'motion detected'
    assert parsed['body'] == 'cam1: motion detected'
    assert parsed['route'] == meshcore.ROUTE_TYPE_FLOOD
    assert parsed['ptype'] == meshcore.PAYLOAD_TYPE_GRP_TXT


# ---------- (5) tampered MAC / wrong channel ----------

def test_tampered_mac_returns_none():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = bytearray(meshcore.mc_group_text(secret, chash, 'cam1', 'hello', 1700000000))
    raw[3] ^= 0xFF   # flip a bit inside the MAC
    assert meshcore.mc_parse(bytes(raw), secret, chash) is None


def test_wrong_channel_returns_none():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'hello', 1700000000)
    other_chash, other_secret = meshcore.mc_channel('AAAAAAAAAAAAAAAAAAAAAA==')
    assert meshcore.mc_parse(raw, other_secret, other_chash) is None
    # right secret, but caller checking against a different channel hash
    assert meshcore.mc_parse(raw, secret, (chash + 1) % 256) is None


# ---------- (6) over-long text is truncated, packet stays in budget ----------

def test_overlong_text_is_truncated_and_packet_stays_in_budget():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'x' * 5000, 1700000000)
    payload = raw[2:]
    assert len(payload) <= meshcore.MAX_PACKET_PAYLOAD
    parsed = meshcore.mc_parse(raw, secret, chash)
    assert parsed is not None
    # BaseChatMesh::sendGroupMessage: "<sender>: <text>" <= MAX_TEXT_LEN (160)
    assert parsed['text'] == 'x' * (160 - len('cam1: '))
    assert len(parsed['body'].encode()) == 160


# ---------- (7) exact-multiple-of-16 plaintext adds no extra block ----------

def test_exact_multiple_plaintext_adds_no_padding_block():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    sender = 'cam1'
    # plaintext = 4 (ts) + 1 (flags) + len(sender)+2 (": ") + len(text)
    prefix_len = len(sender) + 2
    text_len = 32 - 5 - prefix_len
    assert text_len > 0
    text = 'y' * text_len
    raw = meshcore.mc_group_text(secret, chash, sender, text, 1700000000)
    ciphertext = raw[2 + 3:]
    assert len(ciphertext) == 32          # no extra 16-byte block appended
    parsed = meshcore.mc_parse(raw, secret, chash)
    assert parsed['text'] == text


# ---------- (8) checks against MeshCore companion-v1.19.0 ----------
#
# Source: github.com/meshcore-dev/MeshCore at tag companion-v1.19.0. The
# reference encoder below is written from that source with `cryptography`
# and the stdlib `hmac`, independent of meshcore.py's own crypto.

import hashlib  # noqa: E402

PUBLIC_PSK = bytes.fromhex('8b3387e9c5cdea6ac9e5edbaa115cd72')   # izOH6cXN6mrJ5e26oRXNcg==


def _b64(b):
    import base64
    return base64.b64encode(b).decode()


def _ref_payload(secret32, chash, plaintext):
    """Mesh::createGroupDatagram + Utils::encryptThenMAC: channel hash (1),
    HMAC-SHA256(secret, 32-byte key)[:2], AES-128-ECB(secret[:16]) zero-padded."""
    padded = plaintext + b'\x00' * (-len(plaintext) % 16)
    ct = _ref_aes_ecb_encrypt(secret32[:16], padded)
    return bytes((chash,)) + hmac.new(secret32, ct, 'sha256').digest()[:2] + ct


def _ref_packet(secret32, chash, plaintext, header=0x15, path_len=0, path=b'', codes=b''):
    return bytes((header,)) + codes + bytes((path_len,)) + path + _ref_payload(secret32, chash, plaintext)


def test_encoder_matches_reference_built_from_source():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    for text in ('', 'a', 'det elk 0.81 x=41 y=22 seq=118', 'y' * 200):
        raw = meshcore.mc_group_text(secret, chash, 'cam1', text, 1765100000)
        body = ('cam1: ' + text).encode()[:160]
        plaintext = (1765100000).to_bytes(4, 'little') + b'\x00' + body
        assert raw == _ref_packet(secret, chash, plaintext)


def test_header_bits():
    # Packet.h: header = route (bits 0-1) | type << 2 | version << 6
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'hi', 1)
    assert raw[0] & 0x03 == 0x01          # ROUTE_TYPE_FLOOD
    assert (raw[0] >> 2) & 0x0F == 0x05   # PAYLOAD_TYPE_GRP_TXT
    assert raw[0] >> 6 == 0x00            # PAYLOAD_VER_1
    assert raw[1] == 0x00                 # path_len: hash size 1, 0 hops


def test_public_channel_hash_is_0x11():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    assert secret == PUBLIC_PSK + b'\x00' * 16
    assert chash == 0x11


def test_32_byte_psk_hashes_and_macs_over_32_bytes():
    psk = bytes(range(1, 33))
    chash, secret = meshcore.mc_channel(_b64(psk))
    assert secret == psk
    assert chash == hashlib.sha256(psk).digest()[0]
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'hello', 1765100000)
    plaintext = (1765100000).to_bytes(4, 'little') + b'\x00' + b'cam1: hello'
    assert raw == _ref_packet(psk, chash, plaintext)
    assert meshcore.mc_parse(raw, secret, chash)['text'] == 'hello'


def test_32_byte_psk_with_zero_tail_hashes_16_bytes():
    # BaseChatMesh::setChannel: a zero second half means a 128-bit key
    psk = bytes(range(1, 17)) + b'\x00' * 16
    chash, secret = meshcore.mc_channel(_b64(psk))
    assert chash == hashlib.sha256(psk[:16]).digest()[0]


@pytest.mark.parametrize('n', [0, 8, 15, 17, 24, 31, 33, 64])
def test_bad_psk_length_raises(n):
    with pytest.raises(ValueError):
        meshcore.mc_channel(_b64(bytes(n)))


def test_text_cap_is_max_text_len_160():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    assert meshcore.MAX_TEXT_LEN == 160
    for sender in ('c', 'cam1', 'a-longer-sender-name'):
        room = 160 - len(sender) - 2
        exact = meshcore.mc_group_text(secret, chash, sender, 'z' * room, 1)
        over = meshcore.mc_group_text(secret, chash, sender, 'z' * (room + 1), 1)
        assert exact == over                      # one byte over is cut
        p = meshcore.mc_parse(exact, secret, chash)
        assert len(p['body'].encode()) == 160
        assert len(exact) - 2 <= meshcore.MAX_PACKET_PAYLOAD


def test_cut_never_splits_a_utf8_character():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    # 'cam12: ' is 7 bytes, so 153 bytes remain: an odd count of 2-byte chars
    raw = meshcore.mc_group_text(secret, chash, 'cam12', 'é' * 100, 1)
    p = meshcore.mc_parse(raw, secret, chash)
    assert p['text'] == 'é' * 76
    assert len(p['body'].encode()) == 159


def test_sender_longer_than_max_text_len_raises():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    with pytest.raises(ValueError):
        meshcore.mc_group_text(secret, chash, 's' * 159, 'x', 1)
    raw = meshcore.mc_group_text(secret, chash, 's' * 158, 'x', 1)   # prefix 160
    assert meshcore.mc_parse(raw, secret, chash)['text'] == ''


def test_preamble_and_sync_word():
    # RadioLibWrappers.h preambleLengthForSF; RadioLib SYNC_WORD_PRIVATE
    assert [meshcore.mc_preamble_len(sf) for sf in range(5, 13)] == [32] * 4 + [16] * 4
    assert meshcore.LORA_SYNC_WORD == 0x12


# ----- parse: accept what a stock receiver accepts -----

def _plain(ts, flags, body):
    return ts.to_bytes(4, 'little') + bytes((flags,)) + body


def test_parse_skips_transport_codes_and_multibyte_paths():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    pt = _plain(1765100000, 0, b'cam1: hi')
    cases = [
        _ref_packet(secret, chash, pt, header=0x14, codes=b'\x01\x02\x00\x00'),   # TRANSPORT_FLOOD
        _ref_packet(secret, chash, pt, path_len=0x42, path=b'\xaa\xbb\xcc\xdd'),  # 2 hops x 2 bytes
        _ref_packet(secret, chash, pt, path_len=0x81, path=b'\xaa\xbb\xcc'),      # 1 hop x 3 bytes
        _ref_packet(secret, chash, pt, path_len=0x40),                            # size 2, 0 hops
        _ref_packet(secret, chash, pt, header=0x16),                              # DIRECT, zero hop
    ]
    for raw in cases:
        p = meshcore.mc_parse(raw, secret, chash)
        assert p is not None and p['text'] == 'hi' and p['timestamp'] == 1765100000


def test_parse_accepts_attempt_bits():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = _ref_packet(secret, chash, _plain(5, 0x03, b'cam1: hi'))
    p = meshcore.mc_parse(raw, secret, chash)
    assert p['flags'] == 0x03 and p['text'] == 'hi'


def test_parse_empty_text_with_small_timestamp():
    # the old trailing-zero strip ate the flags byte here
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = _ref_packet(secret, chash, _plain(1, 0, b''))
    p = meshcore.mc_parse(raw, secret, chash)
    assert p is not None and p['timestamp'] == 1 and p['body'] == ''


def test_parse_text_ends_at_first_nul():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = _ref_packet(secret, chash, _plain(5, 0, b'cam1: hi\x00junk'))
    assert meshcore.mc_parse(raw, secret, chash)['text'] == 'hi'


# ----- parse: drop what a stock receiver drops -----

def test_parse_rejects():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    pt = _plain(5, 0, b'cam1: hi')
    good = _ref_packet(secret, chash, pt)
    assert meshcore.mc_parse(good, secret, chash) is not None
    bad = {
        'GRP_DATA type': _ref_packet(secret, chash, pt, header=0x19),
        'payload version 1': _ref_packet(secret, chash, pt, header=0x55),
        'path hash size 3': _ref_packet(secret, chash, pt, path_len=0xC1, path=b'\x00' * 4),
        'path over 64 bytes': _ref_packet(secret, chash, pt, path_len=0x61, path=b'\x00' * 66),
        'path past the end': bytes((0x15, 0x3F)) + b'\x00' * 10,
        'DIRECT with hops left': _ref_packet(secret, chash, pt, header=0x16, path_len=0x01, path=b'\xaa'),
        'TRANSPORT_DIRECT with hops left': _ref_packet(secret, chash, pt, header=0x17, codes=b'\x01\x02\x00\x00',
                                                       path_len=0x01, path=b'\xaa'),
        'txt_type 1 (CLI data)': _ref_packet(secret, chash, _plain(5, 1 << 2, b'cam1: hi')),
        'txt_type 2 (signed)': _ref_packet(secret, chash, _plain(5, 2 << 2, b'cam1: hi')),
        'invalid UTF-8': _ref_packet(secret, chash, _plain(5, 0, b'cam1: \xc3')),
        'no ciphertext': bytes((0x15, 0x00, chash, 0x00, 0x00)),
        'short block': good[:-1],
        'payload over 184': _ref_packet(secret, chash, _plain(5, 0, b'x' * 180)),
        'too short': b'\x15',
    }
    for why, raw in bad.items():
        assert meshcore.mc_parse(raw, secret, chash) is None, why


# ----- dedup: Packet::calculatePacketHash -----

def test_packet_hash_is_type_plus_payload():
    chash, secret = meshcore.mc_channel(meshcore.PUBLIC_CHANNEL_PSK_B64)
    raw = meshcore.mc_group_text(secret, chash, 'cam1', 'det elk 0.81 x=41 y=22 seq=118', 1765100000)
    h = meshcore.mc_packet_hash(raw)
    assert h == hashlib.sha256(b'\x05' + raw[2:]).digest()[:8]
    # a relayed copy (path appended) or a scoped copy (transport codes) is the same packet
    relayed = bytes((0x15, 0x02, 0xAA, 0xBB)) + raw[2:]
    scoped = bytes((0x14, 1, 2, 3, 4, 0x00)) + raw[2:]
    assert meshcore.mc_packet_hash(relayed) == h
    assert meshcore.mc_packet_hash(scoped) == h
    # the same text one second later is a new packet
    later = meshcore.mc_group_text(secret, chash, 'cam1', 'det elk 0.81 x=41 y=22 seq=118', 1765100001)
    assert meshcore.mc_packet_hash(later) != h


# ----- real packets heard on air -----
#
# From michaelhart/meshcore-decoder (MIT), tests/grouptext-decryption.test.ts at
# commit 819242d: captured group texts with their channel keys. The second
# key is the "#bot" hashtag channel: sha256("#bot")[:16].

AIR_VECTORS = [
    # (hex, channel psk, timestamp, path_len)
    ('150011C3C1354D619BAE9590E4D177DB7EEAF982F5BDCF78005D75157D9535FA90178F785D',
     PUBLIC_PSK, 1758484279, 0x00),
    ('15833fa002860ccae0eed9ca78b9ab0775d477c1f6490a398bf4edc75240',
     hashlib.sha256(b'#bot').digest()[:16], 1772919297, 0x83),
    ('1540cab3b15626481a5ba64247ab25766e410b026e0678a32da9f0c3946fae5b714cab170f',
     hashlib.sha256(b'#bot').digest()[:16], 1772918551, 0x40),
]


@pytest.mark.parametrize('hexdata,psk,ts,path_len', AIR_VECTORS)
def test_real_air_packets_decode_and_reencode_byte_for_byte(hexdata, psk, ts, path_len):
    raw = bytes.fromhex(hexdata)
    chash, secret = meshcore.mc_channel(_b64(psk))
    assert raw[1] == path_len
    p = meshcore.mc_parse(raw, secret, chash)
    assert p is not None
    assert p['timestamp'] == ts and p['flags'] == 0
    assert p['sender'] and p['text']
    path_bytes = (path_len & 63) * ((path_len >> 6) + 1)
    payload = raw[2 + path_bytes:]
    assert payload[0] == chash
    again = meshcore.mc_group_text(secret, chash, p['sender'], p['text'], p['timestamp'])
    assert again[2:] == payload                      # same channel hash, MAC, ciphertext
    assert meshcore.mc_packet_hash(again) == meshcore.mc_packet_hash(raw)
    if path_len == 0:
        assert again == raw                          # the whole packet, header included
