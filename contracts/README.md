# dusty-cam contracts

The single source of truth for every format that crosses a boundary in the
camera system: camera ↔ hub, camera ↔ phone, camera ↔ mesh, build ↔ flasher.

Both in-repo consumers, `firmware/` and `phone/`, build from committed copies of
`gen/` that `tools/contractgen` writes (real copies, because the xiaocam1
container build mounts only `firmware/`). `tools/contractgen --check` and
`tests/` fail if a copy drifts from `gen/`.

`mesh/lines.toml` is the exception: it is canonical in the dusty core
(`dusty/contracts/mesh/lines.toml`) and vendored here by
`../tools/sync-mesh-contract.sh`. Do not edit it here.

External consumers (a hub that parses camera meta or mesh lines) vendor
`gen/python/dusty_contract.py` and the TOML sources from a tagged release of
this repo.

## Why this exists

Each of these formats used to be defined in prose in the old monorepo's
`docs/*.md` and then re-typed by hand in every language. The duplications that
motivated the extraction:

| Contract | Was hand-copied in |
|---|---|
| frame meta keys | `STANDARD_META` in three test files, `app.py` `build_meta()`'s format string, `dc_meta_t` in C, the hub's meta reader |
| BLE frame header, flags, size limits | `ble_frame.h` (`BLE_FRAME_*`) and `Framer.java` (`HEADER_LEN`, `FLAG_*`, `REQ_MAX`/`RSP_MAX`/`DATA_MAX`) — byte for byte the same numbers |
| GATT UUIDs | `dusty_ble.c` (a comment) and `DustyLink.java` (`BASE_FMT`) |
| mesh line grammar | the N6 LoRa hat's design notes only — nothing parsed it |

Since v1 the BLE numbers are gone from both consumers: `ble_frame.h` defines
each `BLE_FRAME_*` as the matching `DUSTY_BLE_*`, and `Framer.java` assigns
`Contract.BLE_*`, so the two compilers enforce what this repo says.
`tests/test_contract_matches_code.py` checks that no literal creeps back.

`build_meta()` still does not use a JSON library — it formats the frame meta
with `'{"ts": %d, "seq": %d, ...}' % (...)`, which makes the key *order* part of
the wire format. That order is asserted against `META_ORDER` here.

## Layout

```
VERSION              one integer, bumped on any change here
meta.toml            frame meta keys, their types and who sets them
ble/gatt.toml        UUIDs, frame header, flags, size limits, protocol version
mesh/lines.toml      LoRa uplink line grammar and the downlink command set
                     (vendored from the dusty core: ../tools/sync-mesh-contract.sh)
gen/                 GENERATED constants — do not edit
  python/dusty_contract.py   -> firmware/runtime/micropython/contract.py
  c/dusty_contract.h         -> firmware/runtime/espidf/components/dusty_contract/include/
  java/Contract.java         -> phone/src/com/dustycam/phone/Contract.java
tools/contractgen    regenerates gen/ and writes the three copies above
tests/               the contract still describes the code the consumers ship
```

## Regenerating

```
tools/contractgen            # rewrite gen/ and the consumers' copies
tools/contractgen --check    # fail if gen/ or a copy is stale (make test runs it)
```

`gen/` and the copies are committed so that a firmware or APK build never needs
the generator.

## Rules

1. **Receivers before senders; every receiver tolerates N-1.** When a contract
   changes, the merge order is dusty core contracts → hub → firmware → phone →
   site. Field cameras update slowly over OTA, so the hub must accept both the
   old and the new shape, and the phone talks to whatever firmware is actually
   in the field.
2. **Additive by default.** Adding a key bumps `VERSION` only. Removing or
   renaming one also bumps that surface's own protocol integer (`ble.proto`
   here, `release.json`'s `schema`, `dusty_phone.json`'s `v`).
